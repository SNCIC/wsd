# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesWorkReportQtyBudget(TransactionCase):
    """Order quantity budget of the shopfloor work report (口径 B).

    A report on a terminal batch report node of the order route consumes the
    order quantity budget (good + scrap, the exact scope the ERP sync posts
    to stock, capped at the order qty). Over-reporting is blocked on the
    form (onchange), on confirm, and on any write of a confirmed report.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.wc_uniq = 'QB' + uuid4().hex[:6].upper()
        cls.fg_product = cls.env['product.product'].create({
            'name': 'Qty Budget Meter',
            'type': 'consu',
            'is_storable': True,
        })
        cls.component = cls.env['product.product'].create({
            'name': 'Qty Budget Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.fg_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.component.id,
                    'product_qty': 2.0,
                }),
            ],
        })
        cls.wc_up = cls.env['mrp.workcenter'].create({
            'name': 'Qty Budget Upstream Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-UP-01',
        })
        cls.wc_end = cls.env['mrp.workcenter'].create({
            'name': 'Qty Budget Final Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-END-01',
        })
        # Route: B1 (upstream batch report) -> PACK (terminal batch report),
        # mirroring the pure batch route shape of test_13 in test_mes_core.
        cls.route = cls.env['mes.route'].create({
            'name': 'Qty Budget Batch Route',
            'code': f'RT-QB-{cls.wc_uniq[-4:]}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node_up = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'QB-UP',
            'name': 'Batch Molding',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_up.id])],
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'QB-END',
            'name': 'Batch Trim & Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_end.id])],
        })
        cls.env['mes.route.edge'].create([
            {
                'route_id': cls.route.id,
                'from_node_id': cls.node_up.id,
                'to_node_id': cls.node_end.id,
                'condition_type': 'pass',
            },
        ])
        cls.route.action_activate()

    def _create_mo(self, qty=10.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()
        return mo

    def _report(self, mo, good=0.0, ng=0.0, scrap=0.0, node=None, **extra):
        return self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': (node or self.node_end).id,
            'workcenter_id': self.wc_end.id,
            'report_type': 'normal',
            'qty_good': good,
            'qty_ng': ng,
            'qty_scrap': scrap,
            **extra,
        })

    def test_01_display_total_stocked_and_remaining(self):
        mo = self._create_mo(qty=10.0)
        rep = self._report(mo, good=8.0)
        self.assertEqual(rep.mo_product_qty, 10.0)
        self.assertEqual(rep.mo_qty_stocked, 0.0)
        self.assertTrue(rep.qty_budget_applies)
        self.assertEqual(rep.remaining_report_qty, 10.0)
        rep.action_confirm()
        self.assertEqual(rep.remaining_report_qty, 2.0)

    def test_02_over_report_blocked_exact_fill_allowed(self):
        mo = self._create_mo(qty=10.0)
        self._report(mo, good=8.0).action_confirm()
        rep = self._report(mo, good=3.0)
        with self.assertRaises(UserError):
            rep.action_confirm()
        rep.write({'qty_good': 2.0})
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')
        self.assertEqual(rep.remaining_report_qty, 0.0)

    def test_03_scrap_counts_in_budget(self):
        mo = self._create_mo(qty=10.0)
        self._report(mo, good=6.0, scrap=4.0).action_confirm()
        with self.assertRaises(UserError):
            self._report(mo, good=1.0).action_confirm()

    def test_04_upstream_batch_node_not_budgeted(self):
        """Upstream batch reports describe the same physical pass again: they
        never post to ERP (see the sync collection scope) and must not
        consume the order quantity budget."""
        mo = self._create_mo(qty=10.0)
        rep_up = self._report(mo, good=10.0, node=self.node_up)
        self.assertFalse(rep_up.qty_budget_applies)
        rep_up.action_confirm()
        rep_end = self._report(mo, good=10.0)
        rep_end.action_confirm()
        self.assertEqual(rep_end.state, 'confirmed')

    def test_05_rework_over_budget_blocked(self):
        """Rework good qty posts to ERP too, so it consumes the same budget
        as normal reports (only bounded by the pending NG pool until now)."""
        mo = self._create_mo(qty=10.0)
        norm = self._report(mo, good=9.0, ng=2.0)
        norm.action_confirm()
        rep = self._report(mo, good=2.0, report_type='rework', origin_report_id=norm.id)
        with self.assertRaisesRegex(UserError, 'exceeds the order quantity'):
            rep.action_confirm()
        rep.write({'qty_good': 1.0})
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')

    def test_06_aggregated_report_bypasses_check_but_consumes_budget(self):
        """Pass-log aggregated reports carry shopfloor facts, not typed
        quantities: they confirm as-is (the ERP sync caps the posting), but
        their qty still consumes the budget for the next manual report."""
        mo = self._create_mo(qty=10.0)
        rep = self._report(mo, good=15.0, is_aggregated_from_pass=True)
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')
        self.assertEqual(rep.remaining_report_qty, 0.0)
        with self.assertRaises(UserError):
            self._report(mo, good=1.0).action_confirm()

    def test_07_cancelled_report_releases_budget(self):
        mo = self._create_mo(qty=10.0)
        rep = self._report(mo, good=8.0)
        rep.action_confirm()
        rep.action_cancel()
        self._report(mo, good=10.0).action_confirm()

    def test_08_confirmed_report_write_constrained(self):
        """Direct writes (API / import) cannot push a confirmed report past
        the budget; lowering the qty stays allowed."""
        mo = self._create_mo(qty=10.0)
        rep = self._report(mo, good=8.0)
        rep.action_confirm()
        with self.assertRaises(ValidationError):
            rep.write({'qty_good': 12.0})
        rep.write({'qty_good': 5.0})
        self.assertEqual(rep.qty_good, 5.0)

    def test_09_form_onchange_blocks_overfill(self):
        mo = self._create_mo(qty=10.0)
        form = Form(self.env['mes.work.report'])
        form.mo_id = mo
        form.node_id = self.node_end
        with self.assertRaises(UserError):
            form.qty_good = 15.0
        form.qty_good = 10.0
        rep = form.save()
        self.assertEqual(rep.qty_good, 10.0)
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')
