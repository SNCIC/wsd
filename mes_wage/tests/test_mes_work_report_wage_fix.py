# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesWorkReportWageFixWizard(TransactionCase):
    """Controlled wage correction on confirmed work reports: only the
    piece-rate fields move (weight / unit price / hours), the before/after
    diff lands in the chatter, and drafts are refused (they are edited
    directly)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WF' + uuid4().hex[:6].upper()
        cls.emp = cls.env['hr.employee'].create({'name': 'Wage Fix Operator'})
        cls.emp2 = cls.env['hr.employee'].create({'name': 'Wage Fix Operator B'})
        cls.team = cls.env['mes.team'].create({
            'code': f'{cls.uniq}-TEAM',
            'name': 'Wage Fix Crew',
            'default_allocation_mode': 'weight',
            'member_ids': [
                # percentage weights: 60% / 40% of the piece-rate
                fields.Command.create({'employee_id': cls.emp.id, 'weight': 60.0}),
                fields.Command.create({'employee_id': cls.emp2.id, 'weight': 40.0}),
            ],
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Wage Fix Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST',
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Wage Fix Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Wage Fix Route',
            'code': f'RT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product.id])],
        })
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'OP-WF-{cls.uniq}',
            'name': 'Wage Fix Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc.id])],
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl.id,
            'code': 'OP-WF',
            'name': 'Wage Fix Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'piece_unit_price': 0.30,
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 30.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()

    def _confirmed_report(self, qty_good=30.0):
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'team_id': self.team.id,
            'qty_good': qty_good,
        })
        # load members + allocation, then confirm (no guards block: batch node)
        rep.action_load_team_members()
        # Every operator carries the quantity he actually did (the piece amount
        # is qty x unit price x rate factor now, the weight stays the crew
        # allocation reference).
        rep.line_ids.filtered(
            lambda l: l.employee_id == self.emp).piece_qty = 10.0
        rep.line_ids.filtered(
            lambda l: l.employee_id == self.emp2).piece_qty = 20.0
        rep.action_confirm()
        return rep

    def _wizard(self, rep):
        # default_get copies the reported values onto the correction lines
        return self.env['mes.work.report.wage.fix.wizard'].create({
            'report_id': rep.id,
        })

    def test_01_fix_weight_and_unit_price(self):
        """Wrong weight / price on a confirmed report is corrected, the stored
        amount recomputes from the operator qty x unit price x rate factor
        (the weight stays the crew allocation reference), and the chatter gets
        the before/after trail."""
        rep = self._confirmed_report()
        line = rep.line_ids.filtered(lambda l: l.employee_id == self.emp)
        # 10 units done by this operator at 0.30 -> 3.00
        self.assertAlmostEqual(line.piece_amount, 10.0 * 0.30, places=4)
        self.assertAlmostEqual(line.piece_qty, 10.0, places=4)

        wizard = self._wizard(rep)
        wline = wizard.line_ids.filtered(lambda l: l.employee_id == self.emp)
        self.assertAlmostEqual(wline.piece_unit_price, 0.30, places=4)
        self.assertAlmostEqual(wline.weight, 60.0, places=4)
        wline.piece_unit_price = 0.50
        wline.weight = 70.0
        # rebalance the other line so the weights still cover 100%
        wizard.line_ids.filtered(lambda l: l.employee_id == self.emp2).weight = 30.0
        self.assertAlmostEqual(wline.piece_amount_new, 10.0 * 0.50, places=4)

        wizard.action_apply()
        self.assertAlmostEqual(line.piece_unit_price, 0.50, places=4)
        self.assertAlmostEqual(line.weight, 70.0, places=4)
        self.assertAlmostEqual(line.piece_amount, 10.0 * 0.50, places=4)
        # chatter trail
        self.assertTrue(rep.message_ids.filtered(
            lambda m: 'Wage correction' in (m.body or '')))

    def test_02_draft_report_refused(self):
        """Drafts are edited directly: both the button and the wizard refuse."""
        rep = self._confirmed_report()
        rep.action_cancel()
        rep.action_reset_draft()
        with self.assertRaisesRegex(UserError, 'still a draft'):
            rep.action_open_wage_fix_wizard()
        with self.assertRaisesRegex(UserError, 'still a draft'):
            self.env['mes.work.report.wage.fix.wizard'].create({
                'report_id': rep.id,
            })

    def test_03_works_after_erp_sync(self):
        """Wages stay correctable after the report synced to ERP (piece-rate
        data never posts to ERP; only quantities do)."""
        rep = self._confirmed_report()
        rep.write({'synced_to_erp': True})
        wizard = self._wizard(rep)
        wline = wizard.line_ids[0]
        wline.work_hours = 8.0
        wizard.action_apply()
        self.assertEqual(rep.line_ids.mapped('work_hours')[0], 8.0)

    def test_04_refresh_node_price_prefills(self):
        """The node price refresh checkbox pre-fills every line with the
        node's current unit price."""
        rep = self._confirmed_report()
        self.node.with_context(mes_skip_route_lock=True).write({
            'piece_unit_price': 0.80,
        })
        wizard = self._wizard(rep)
        wizard.refresh_node_price = True
        wizard._onchange_refresh_node_price()
        for wline in wizard.line_ids:
            self.assertAlmostEqual(wline.piece_unit_price, 0.80, places=4)
        wizard.action_apply()
        for line in rep.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 0.80, places=4)

    def test_05_reallocate_after_fix(self):
        """Re-running the allocation re-propagates the machine hours to the
        operator lines (piece quantities are computed and never realloc'd)."""
        t0 = datetime(2026, 12, 4, 8, 0, 0)
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'team_id': self.team.id,
            'qty_good': 30.0,
            'start_time': t0,
            'end_time': t0 + timedelta(hours=4),
        })
        rep.action_load_team_members()
        rep.action_confirm()
        rep.line_ids.write({'work_hours': 0.0})
        wizard = self._wizard(rep)
        wizard.reallocate = True
        wizard.action_apply()
        for line in rep.line_ids:
            self.assertAlmostEqual(line.work_hours, 4.0, places=4)

    def test_06_no_change_no_write(self):
        """Applying without any change nor reallocation is an explicit error,
        not a silent no-op."""
        rep = self._confirmed_report()
        wizard = self._wizard(rep)
        with self.assertRaisesRegex(UserError, 'Nothing to correct'):
            wizard.action_apply()

    def test_07_weight_sum_must_be_100(self):
        """The corrected weights are percentages: they must keep covering the
        full 100% of the report, otherwise the correction is refused before
        anything is written."""
        rep = self._confirmed_report()
        wizard = self._wizard(rep)
        wline = wizard.line_ids.filtered(lambda l: l.employee_id == self.emp)
        wline.weight = 55.0  # 55 + 40 = 95
        with self.assertRaisesRegex(UserError, 'must add up to 100'):
            wizard.action_apply()
        # nothing was written: the report lines keep their original weights
        self.assertAlmostEqual(
            rep.line_ids.filtered(lambda l: l.employee_id == self.emp).weight,
            60.0, places=4)
