# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesWorkReportQtyBudget(TransactionCase):
    """Work report quantity budget: the confirmed good + scrap total of all
    reports of an order plus the report being confirmed may not exceed the
    order quantity."""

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
        cls.wc_end = cls.env['mrp.workcenter'].create({
            'name': 'Qty Budget Final Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-END-01',
        })
        cls.wc_first = cls.env['mrp.workcenter'].create({
            'name': 'Qty Budget First Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-FST-01',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Qty Budget Batch Route',
            'code': f'RT-QB-{cls.wc_uniq[-4:]}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node_first = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 5,
            'code': 'QB-FIRST',
            'name': 'Batch First Op',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_first.id])],
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'QB-END',
            'name': 'Batch Trim & Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_end.id])],
        })
        cls.route.action_activate()

    def _create_mo(self, qty=10.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _report(self, mo, good=0.0, ng=0.0, scrap=0.0, node=None, wc=None):
        return self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': (node or self.node_end).id,
            'workcenter_id': (wc or self.wc_end).id,
            'report_type': 'normal',
            'qty_good': good,
            'qty_ng': ng,
            'qty_scrap': scrap,
        })

    def test_01_over_report_blocked(self):
        mo = self._create_mo(qty=10.0)
        self._report(mo, good=8.0).action_confirm()
        rep = self._report(mo, good=3.0)
        with self.assertRaises(UserError):
            rep.action_confirm()
        rep.write({'qty_good': 2.0})
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')
        self.assertEqual(rep.remaining_report_qty, 0.0)

    def test_02_cancel_releases_budget(self):
        mo = self._create_mo(qty=10.0)
        rep = self._report(mo, good=8.0)
        rep.action_confirm()
        rep.action_cancel()
        self._report(mo, good=10.0).action_confirm()

    def test_03_budget_per_operation(self):
        """A report on the second operation is not blocked by the first
        operation's already-confirmed reports: each node has its own budget
        equal to the order quantity."""
        mo = self._create_mo(qty=10.0)
        self._report(mo, good=10.0, node=self.node_first, wc=self.wc_first).action_confirm()
        rep = self._report(mo, good=10.0)
        rep.action_confirm()
        self.assertEqual(rep.state, 'confirmed')
        self.assertEqual(rep.remaining_report_qty, 0.0)

    def test_04_over_report_blocked_per_operation(self):
        mo = self._create_mo(qty=10.0)
        self._report(mo, good=6.0, node=self.node_first, wc=self.wc_first).action_confirm()
        rep = self._report(mo, good=5.0, node=self.node_first, wc=self.wc_first)
        with self.assertRaises(UserError):
            rep.action_confirm()
