# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""End-to-end wage flow of the batch work report wizard in weight mode.

One terminal process at unit price 2.0, an MO planned for 100, a crew of
two sharing 70% / 30%. The whole chain is asserted on one settled batch:

wizard (weight mode) -> confirmed work report lines -> wage detail rows.

Amounts everywhere = good qty x unit price x weight%: the pay ratio
concept is gone, nothing blocks the submit when no ratio is maintained.
"""

from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestWeightModeWageE2E(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        mtso_rule.procure_method = 'mts_else_mto'
        cls.component = cls.env['product.product'].create({
            'name': 'Wage E2E Component', 'type': 'consu',
            'is_storable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Wage E2E Product', 'type': 'consu', 'is_storable': True})
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id, 'product_qty': 1.0})],
        })
        cls.wc = cls.env['mrp.workcenter'].create({'name': 'Wage E2E WC'})
        cls.uniq = 'WGE2E' + uuid4().hex[:6].upper()
        cls.route = cls.env['mes.route'].create({
            'name': 'Wage E2E Route', 'code': 'RT-WAGE-E2E',
            'version': '1.0', 'default_track_mode': 'batch_report'})
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'ASSY-{cls.uniq}', 'name': 'Wage E2E Assembly',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc.id])]})
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10, 'template_id': cls.tpl.id,
            'code': 'ASSY',
            'name': 'Wage E2E Assembly', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 2.0})
        activate_routes(cls.route)
        cls.a, cls.b = cls.env['hr.employee'].create([
            {'name': 'Wage E2E Op A'}, {'name': 'Wage E2E Op B'}])
        cls.team = cls.env['mes.team'].create({
            'code': 'WAGE-E2E-TEAM', 'name': 'Wage E2E Team',
            'shift': 'day', 'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': cls.a.id,
                                'weight': 70.0, 'weight_fixed': True}),
                Command.create({'employee_id': cls.b.id,
                                'weight': 30.0, 'weight_fixed': True}),
            ]})

    def _mo(self):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, 100.0)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': 100.0,
            'bom_id': self.bom.id, 'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        return mo

    def test_weight_mode_from_wizard_to_wage(self):
        mo = self._mo()
        # 1. the wizard: batch report, crew loaded, split by weight
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': self.team.id,
            'qty_calc_mode': 'weight',
        })
        wizard._onchange_mo_ids()
        self.assertEqual(
            wizard.employee_line_ids.mapped('weight'), [70.0, 30.0])
        # 2. report the whole plan: 100 good x 2.0 = 200 to share
        wizard.line_ids.write({'qty_good': 100.0})
        wizard._onchange_line_qty_good()
        # preview on the wizard rows: 200 x 70% / 200 x 30%
        self.assertEqual(
            wizard.employee_line_ids.mapped('piece_amount'),
            [140.0, 60.0])
        # 3. submit: no pay-ratio block, the batch settles
        wizard.action_submit()
        report = self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id)])
        self.assertEqual(report.state, 'confirmed')
        # 4. the settled lines: weight mode keeps the whole qty on every
        #    row, the weights share the process amount
        self.assertEqual(
            report.line_ids.mapped('employee_id.display_name'),
            ['Wage E2E Op A', 'Wage E2E Op B'])
        self.assertEqual(report.line_ids.mapped('piece_qty'),
                         [100.0, 100.0])
        self.assertEqual(report.line_ids.mapped('piece_unit_price'),
                         [2.0, 2.0])
        self.assertEqual(report.line_ids.mapped('piece_amount'),
                         [140.0, 60.0])
        # 5. the wage side: the flat detail the wage report builds on
        #    pays each operator his share
        self.env['mes.work.report'].flush_model()
        self.env['mes.work.report.line'].flush_model()
        details = self.env['mes.work.report.detail'].search(
            [('report_id', '=', report.id)])
        self.assertEqual(len(details), 2)
        by_employee = {d.employee_id: d for d in details}
        self.assertAlmostEqual(by_employee[self.a].piece_amount, 140.0,
                               places=2)
        self.assertAlmostEqual(by_employee[self.b].piece_amount, 60.0,
                               places=2)
        self.assertAlmostEqual(
            sum(details.mapped('piece_amount')), 200.0, places=2)
        # 6. weights off 100% still block the submit
        mo2 = self._mo()
        wizard2 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo2.ids)],
            'team_id': self.team.id,
            'qty_calc_mode': 'weight',
        })
        wizard2._onchange_mo_ids()
        wizard2.line_ids.write({'qty_good': 100.0})
        wizard2._onchange_line_qty_good()
        wizard2.employee_line_ids[0].weight = 75.0  # 75 + 30, off 100
        with self.assertRaises(UserError):
            wizard2.action_submit()

    def test_weight_mode_hand_added_operators(self):
        """Crew rows added by hand in the OWL console (no team picked)
        arrive with qty 0: the server pays them from the line good
        quantity anyway, never a zero amount."""
        mo = self._mo()
        node = self.node
        state = {
            'mo_ids': [mo.id], 'qty_calc_mode': 'weight', 'shift': 'day',
            'report_type': 'normal', 'start_time': False, 'end_time': False,
            'lines': [{
                'mo_id': mo.id, 'node_id': node.id,
                'workcenter_id': self.wc.id, 'team_id': False,
                'qty_calc_mode': 'weight',
                'qty_good': 100.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
                'employees': [
                    {'employee_id': self.a.id, 'qty': 0.0,
                     'weight': 50.0, 'weight_fixed': False,
                     'qty_hand_fixed': False, 'work_hours': 0.0,
                     'wage_type': 'piece'},
                    {'employee_id': self.b.id, 'qty': 0.0,
                     'weight': 50.0, 'weight_fixed': False,
                     'qty_hand_fixed': False, 'work_hours': 0.0,
                     'wage_type': 'piece'},
                ],
            }],
        }
        Wizard = self.env['mes.batch.work.report.wizard']
        preview = Wizard.mes_wizard_preview(state)
        line = preview['lines'][0]
        self.assertEqual(line['total_amount'], 200.0)  # 100 x 2.0 x 100%
        self.assertEqual([e['amount'] for e in line['employees']],
                         [100.0, 100.0])
        # the submit settles the same amounts on real report lines
        Wizard.mes_wizard_submit(state)
        report = self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id)])
        self.assertEqual(report.line_ids.mapped('piece_qty'), [100.0, 100.0])
        self.assertEqual(report.line_ids.mapped('piece_amount'),
                         [100.0, 100.0])
