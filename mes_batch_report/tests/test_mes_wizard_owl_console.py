# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Read-only wizard helpers and the submit protocol of the OWL batch work
report console (client action).

The console drives the same server logic as the native wizard form: the
lines and the employee allocations come from ``mes_wizard_load`` /
``_mes_wizard_line_employees`` / ``_mes_wizard_qty_clamp`` (read-only,
virtual records), and the submit saves the wizard with nested one2many
commands (line creates carrying ``employee_line_ids`` creates) before
calling ``action_submit``. These tests pin that server contract.

Cross-route batches are supported: every order carries its own route (the
same-route restriction only ever rejected mixed routes: it now only guards
the company)."""
from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesWizardOwlConsole(TransactionCase):

    def _setup_base_data(self):
        env = self.env
        uniq = 'OWL' + uuid4().hex[:6].upper()
        warehouse = env['stock.warehouse'].search([], limit=1)
        component = env['product.product'].create({
            'name': 'Owl Component', 'type': 'consu', 'is_storable': True})
        product = env['product.product'].create({
            'name': 'Owl Product', 'type': 'consu', 'is_storable': True})
        bom = env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id, 'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': component.id, 'product_qty': 1.0})]})
        # one station per operation (a station runs a single operation)
        wc_10 = env['mrp.workcenter'].create({'name': 'Owl WC 10'})
        wc_20 = env['mrp.workcenter'].create({'name': 'Owl WC 20'})
        route = env['mes.route'].create({
            'name': 'Owl Route', 'code': 'RT-OWL', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        tpl_10 = env['mes.operation.template'].create({
            'code': f'OP10-{uniq}', 'name': 'Assembly', 'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([wc_10.id])]})
        node_10 = env['mes.route.node'].create({
            'route_id': route.id, 'sequence': 10, 'template_id': tpl_10.id,
            'code': 'OP10',
            'name': 'Assembly', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 10.0})
        tpl_20 = env['mes.operation.template'].create({
            'code': f'OP20-{uniq}', 'name': 'Packing', 'node_type': 'pack',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([wc_20.id])]})
        node_20 = env['mes.route.node'].create({
            'route_id': route.id, 'sequence': 20, 'template_id': tpl_20.id,
            'code': 'OP20',
            'name': 'Packing', 'node_type': 'pack',
            'track_mode': 'batch_report', 'piece_unit_price': 5.0})
        env['mes.route.edge'].create({
            'route_id': route.id,
            'from_node_id': node_10.id,
            'to_node_id': node_20.id,
            'condition_type': 'pass',
        })
        activate_routes(route)
        # rate versions (seeded by the node creation) at the node prices:
        # both modes share qty x price
        mo = env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 10, 'bom_id': bom.id,
            'mes_route_id': route.id,
            'picking_type_id': warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        employees = env['hr.employee'].create([
            {'name': 'Owl Emp 1'}, {'name': 'Owl Emp 2'}])
        team = env['mes.team'].create({
            'code': 'RT-OWL-TEAM', 'name': 'Owl Team', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[1].id,
                                'weight': 50.0, 'weight_fixed': True})]})
        # the default team of the station of the FIRST node (the loader and
        # the native onchange both pick it up from that work center)
        wc_10.current_team_id = team.id
        return mo, route, node_10, node_20, wc_10, wc_20, employees, team

    def _setup_second_route(self, route_prefix='RT-OWL-ALT'):
        """A second route with its own terminal process, for cross-route
        batches."""
        env = self.env
        product = env['product.product'].search([('name', '=', 'Owl Product')], limit=1)
        bom = env['mrp.bom'].search([
            ('product_tmpl_id', '=', product.product_tmpl_id.id)], limit=1)
        wc_alt = env['mrp.workcenter'].create({'name': 'Owl WC ALT'})
        warehouse = env['stock.warehouse'].search([], limit=1)
        route_alt = env['mes.route'].create({
            'name': 'Owl Alt Route', 'code': route_prefix, 'version': '1.0',
            'default_track_mode': 'batch_report'})
        tpl_alt = env['mes.operation.template'].create({
            'code': 'ALT10-' + uuid4().hex[:6].upper(),
            'name': 'Alt Assembly', 'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([wc_alt.id])]})
        env['mes.route.node'].create({
            'route_id': route_alt.id, 'sequence': 10, 'template_id': tpl_alt.id,
            'code': 'ALT10',
            'name': 'Alt Assembly', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 8.0})
        activate_routes(route_alt)
        mo_alt = env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 10, 'bom_id': bom.id,
            'mes_route_id': route_alt.id,
            'picking_type_id': warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo_alt.action_confirm()
        return mo_alt, route_alt, wc_alt

    def test_wizard_load_defaults(self):
        """The console loader builds the same defaults as the native
        onchange: one line per (order, node), quantities from the remaining
        budget, and the employee allocation from the team."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        stored_before = len(self.env['mes.batch.work.report.line'].search([]))
        data = Wizard.mes_wizard_load(mo.ids)
        self.assertEqual(data['route_id'], route.id)
        self.assertEqual(data['route_name'], route.display_name)
        self.assertEqual(data['team_id'], team.id)
        self.assertEqual(data['shift'], 'day')
        self.assertEqual(len(data['lines']), 2)

        line_10, line_20 = data['lines']
        self.assertEqual(line_10['mo_id'], mo.id)
        self.assertEqual(line_10['route_name'], route.display_name)
        self.assertEqual(line_10['node_name'], 'Assembly')
        self.assertEqual(line_10['qty_good'], 10.0)
        self.assertEqual(line_10['remaining_qty'], 10.0)
        self.assertEqual(line_20['node_name'], 'Packing')
        self.assertEqual(line_20['qty_good'], 10.0)

        # the tree status light: both processes can be reported (the
        # upstream of the packing node produced its budget)
        self.assertTrue(line_10['upstream_ready'])
        self.assertTrue(line_20['upstream_ready'])

        # the team rebuild prices one row per active member
        self.assertEqual(
            [row['employee_name'] for row in line_10['employees']],
            ['Owl Emp 1', 'Owl Emp 2'])
        self.assertEqual(
            [row['weight'] for row in line_10['employees']], [50.0, 50.0])
        # by quantity: the good qty is split by weight (10 -> 5 / 5), so
        # the amounts add up to qty x price (weight ignored per row)
        self.assertEqual(
            [row['qty'] for row in line_10['employees']], [5.0, 5.0])
        self.assertEqual(
            [row['piece_unit_price'] for row in line_10['employees']],
            [10.0, 10.0])
        self.assertEqual(
            [row['piece_amount'] for row in line_10['employees']],
            [50.0, 50.0])
        # nothing is stored: the loader is read-only
        self.assertEqual(
            len(self.env['mes.batch.work.report.line'].search([])),
            stored_before)

    def test_wizard_load_cross_route_orders(self):
        """Cross-route batches are supported: every order carries its own
        route, the lines are built per (order, route, node)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        mo_alt, route_alt, wc_alt = self._setup_second_route()
        Wizard = self.env['mes.batch.work.report.wizard']

        data = Wizard.mes_wizard_load((mo + mo_alt).ids)
        self.assertEqual(len(data['lines']), 3)
        self.assertFalse(data['route_id'])
        self.assertIn(route.display_name, data['route_name'])
        self.assertIn(route_alt.display_name, data['route_name'])

        line_10 = data['lines'][0]
        alt_line = data['lines'][2]
        self.assertEqual(line_10['route_id'], route.id)
        self.assertEqual(alt_line['route_id'], route_alt.id)
        self.assertEqual(alt_line['mo_id'], mo_alt.id)
        self.assertEqual(alt_line['route_name'], route_alt.display_name)
        self.assertEqual(alt_line['qty_good'], 10.0)

    def test_native_onchange_cross_route_orders(self):
        """The native wizard onchange also builds cross-route batches: one
        line per (order, node of its own route)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        mo_alt, route_alt, wc_alt = self._setup_second_route()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({'mo_ids': [Command.set((mo + mo_alt).ids)]})
        wizard._onchange_mo_ids()
        self.assertEqual(len(wizard.line_ids), 3)
        self.assertEqual(
            wizard.line_ids.mapped('node_id.route_id'), route + route_alt)
        # no single route on the wizard: the field stays empty (display only)
        self.assertFalse(wizard.route_id)

    def test_wizard_load_preserves_typed_quantities(self):
        """With ``current_lines`` the typed quantities are kept (the native
        team onchange of the console keeps them too)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        data = Wizard.mes_wizard_load(
            mo.ids,
            current_lines=[{
                'mo_id': mo.id, 'node_id': node_10.id,
                'workcenter_id': wc_10.id,
                'qty_good': 4.0, 'qty_ng': 1.0, 'qty_scrap': 0.0,
            }])
        self.assertEqual(len(data['lines']), 2)
        line_10 = data['lines'][0]
        self.assertEqual(line_10['qty_good'], 4.0)
        self.assertEqual(line_10['qty_ng'], 1.0)
        # the employee rows share the current line quantity by weight
        self.assertEqual(
            [row['qty'] for row in line_10['employees']], [2.0, 2.0])

    def test_wizard_qty_clamp_trims_to_upstream_output(self):
        """The instant clamp of the console: a downstream line may not carry
        more than its reported upstream ancestors produced."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        clamped = Wizard._mes_wizard_qty_clamp([
            {'mo_id': mo.id, 'node_id': node_10.id,
             'qty_good': 10.0, 'qty_ng': 0.0, 'qty_scrap': 0.0},
            {'mo_id': mo.id, 'node_id': node_20.id,
             'qty_good': 999.0, 'qty_ng': 0.0, 'qty_scrap': 0.0},
        ], report_type='normal')
        self.assertEqual(
            [(l['node_id'], l['qty_good']) for l in clamped],
            [(node_10.id, 10.0), (node_20.id, 10.0)])

    def test_wizard_line_employees_rebuild_from_team(self):
        """Per-line team change: the employee rows are rebuilt from the team
        members, priced by the node rate (native line onchange)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        rows = Wizard._mes_wizard_line_employees({
            'mo_id': mo.id, 'node_id': node_20.id, 'workcenter_id': wc_20.id,
            'qty_good': 3.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
            'team_id': team.id, 'qty_calc_mode': 'weight', 'shift': 'day',
            'start_time': fields.Datetime.now(),
        })
        self.assertEqual([row['employee_name'] for row in rows],
                         ['Owl Emp 1', 'Owl Emp 2'])
        # the packing node price (not the assembly one) prices the rows
        self.assertEqual([row['piece_unit_price'] for row in rows], [5.0, 5.0])
        # split by weight: amount = qty x price x weight% = 3 x 5 x 50%
        self.assertEqual([row['piece_amount'] for row in rows], [7.5, 7.5])

    def test_submit_cross_route_orders(self):
        """Cross-route mixed batches submit fine: one report per (order,
        process), each order priced from its own route."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        mo_alt, route_alt, wc_alt = self._setup_second_route()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({
            'mo_ids': [Command.set((mo + mo_alt).ids)],
            'qty_calc_mode': 'qty',
            'shift': 'day',
            'report_type': 'normal',
            'start_time': fields.Datetime.now(),
            'end_time': fields.Datetime.now(),
            'line_ids': [
                (0, 0, {
                    'mo_id': mo.id, 'node_id': node_10.id,
                    'workcenter_id': wc_10.id,
                    'qty_good': 10.0, 'team_id': team.id,
                    'qty_calc_mode': 'qty', 'shift': 'day',
                }),
                (0, 0, {
                    'mo_id': mo.id, 'node_id': node_20.id,
                    'workcenter_id': wc_20.id,
                    'qty_good': 10.0, 'team_id': team.id,
                    'qty_calc_mode': 'qty', 'shift': 'day',
                }),
                (0, 0, {
                    'mo_id': mo_alt.id, 'node_id': route_alt.node_ids[0].id,
                    'workcenter_id': wc_alt.id,
                    'qty_good': 10.0, 'team_id': team.id,
                    'qty_calc_mode': 'qty', 'shift': 'day',
                }),
            ],
        })
        self.env.flush_all()

        action = wizard.action_submit()
        self.assertTrue(action)

        report_owl = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', node_10.id)])
        report_alt = self.env['mes.work.report'].search([
            ('mo_id', '=', mo_alt.id)])
        self.assertEqual(report_owl.state, 'confirmed')
        self.assertEqual(report_alt.state, 'confirmed')
        # each order is priced from its own route
        self.assertEqual(report_owl.piece_unit_price, 10.0)
        self.assertEqual(report_alt.piece_unit_price, 8.0)

    def test_submit_rejects_cross_company_orders(self):
        """Mixed companies stay rejected: a batch is one company."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        company_2 = self.env['res.company'].search([
            ('id', '!=', mo.company_id.id)], limit=1)
        if not company_2:
            self.skipTest('no second company available for the negative case')
        warehouse_2 = self.env['stock.warehouse'].search([
            ('company_id', '=', company_2.id)], limit=1)
        if not warehouse_2:
            self.skipTest('no warehouse on the second company')
        # a full second-company setup: the company crossover guard of the MO
        # itself needs product / bom / route of the same company
        product_2 = self.env['product.product'].create({
            'name': 'Owl Product 2', 'type': 'consu', 'is_storable': True,
            'company_id': company_2.id})
        component_2 = self.env['product.product'].create({
            'name': 'Owl Component 2', 'type': 'consu', 'is_storable': True,
            'company_id': company_2.id})
        bom_2 = self.env['mrp.bom'].create({
            'product_tmpl_id': product_2.product_tmpl_id.id,
            'product_qty': 1.0, 'company_id': company_2.id,
            'bom_line_ids': [Command.create({
                'product_id': component_2.id, 'product_qty': 1.0})]})
        calendar_2 = self.env['resource.calendar'].search([
            ('company_id', '=', company_2.id)], limit=1)
        wc_vals = {'name': 'Owl WC 2', 'company_id': company_2.id}
        if calendar_2:
            wc_vals['resource_calendar_id'] = calendar_2.id
        wc_2 = self.env['mrp.workcenter'].create(wc_vals)
        route_2 = self.env['mes.route'].create({
            'name': 'Owl Route Co 2', 'code': 'RT-OWL-2', 'version': '1.0',
            'default_track_mode': 'batch_report', 'company_id': company_2.id})
        env = self.env
        tpl_2 = env['mes.operation.template'].create({
            'code': 'OP10-' + uuid4().hex[:6].upper(),
            'name': 'Assembly 2', 'node_type': 'start',
            'track_mode': 'batch_report', 'company_id': company_2.id,
            'workcenter_ids': [Command.set([wc_2.id])]})
        node2 = env['mes.route.node'].create({
            'route_id': route_2.id, 'sequence': 10, 'template_id': tpl_2.id,
            'code': 'OP10',
            'name': 'Assembly 2', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 10.0})
        activate_routes(route_2)
        mo_2 = self.env['mrp.production'].create({
            'product_id': product_2.id, 'product_qty': 10, 'bom_id': bom_2.id,
            'mes_route_id': route_2.id,
            'picking_type_id': warehouse_2.manu_type_id.id,
            'location_src_id': warehouse_2.lot_stock_id.id,
            'location_dest_id': warehouse_2.lot_stock_id.id,
            'company_id': company_2.id,
            'date_start': fields.Datetime.now()})
        mo_2.action_confirm()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({
            'mo_ids': [Command.set((mo + mo_2).ids)],
            'qty_calc_mode': 'qty', 'shift': 'day',
            'report_type': 'normal',
        })
        with self.assertRaisesRegex(UserError, 'same company'):
            wizard.action_submit()

    def test_submit_protocol_nested_employee_commands(self):
        """The console submits exactly like the native form save: the wizard
        is written with the line creates carrying the employee rows as
        nested one2many commands, then action_submit runs the native
        validation and creation."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
            'qty_calc_mode': 'qty',
            'shift': 'day',
            'report_type': 'normal',
            'start_time': fields.Datetime.now(),
            'end_time': fields.Datetime.now(),
            'line_ids': [
                (0, 0, {
                    'mo_id': mo.id,
                    'node_id': node_10.id,
                    'workcenter_id': wc_10.id,
                    'qty_good': 10.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
                    'team_id': team.id,
                    'qty_calc_mode': 'qty',
                    'shift': 'day',
                    'employee_line_ids': [
                        # by quantity: the operators share the good qty
                        # (10) by weight -> 60% -> 6, 40% -> 4
                        (0, 0, {
                            'wizard_id': wizard.id,
                            'employee_id': employees[0].id,
                            'qty': 6.0, 'weight': 60.0,
                            'weight_fixed': True, 'work_hours': 0.0,
                            'wage_type': 'piece',
                            'piece_unit_price': 10.0,
                        }),
                        (0, 0, {
                            'wizard_id': wizard.id,
                            'employee_id': employees[1].id,
                            'qty': 4.0, 'weight': 40.0,
                            'weight_fixed': True, 'work_hours': 0.0,
                            'wage_type': 'piece',
                            'piece_unit_price': 10.0,
                        }),
                    ],
                }),
                (0, 0, {
                    'mo_id': mo.id,
                    'node_id': node_20.id,
                    'workcenter_id': wc_20.id,
                    'qty_good': 10.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
                    'team_id': team.id,
                    'qty_calc_mode': 'qty',
                    'shift': 'day',
                }),
            ],
        })

        action = wizard.action_submit()
        report = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', node_10.id)])
        self.assertTrue(report)
        self.assertEqual(report.state, 'confirmed')

        # the nested employee commands materialized as report lines with
        # both parents (wizard_id / line_id) filled
        report_lines = report.line_ids
        self.assertEqual(
            report_lines.mapped('employee_id.name'),
            ['Owl Emp 1', 'Owl Emp 2'])
        self.assertEqual(report.mapped('team_id'), team)
        # by quantity: the operators share the good qty (10) by weight
        # -> qty 6 / 4, amount = qty x price = 60 / 40
        self.assertEqual(report_lines.mapped('piece_amount'), [60.0, 40.0])

        # the downstream report line carried no explicit employee row, so the
        # native confirm auto-populates it from its team (mes_team semantics:
        # one line per member, weights carried from the team = 50 / 50)
        report_20 = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', node_20.id)])
        self.assertTrue(report_20)
        self.assertEqual(
            report_20.line_ids.mapped('employee_id.name'),
            ['Owl Emp 1', 'Owl Emp 2'])
        self.assertEqual(
            report_20.line_ids.mapped('weight'), [50.0, 50.0])

        # the terminal report auto-receipts, and the submit returns the
        # receipt action (a display notification + the picking window)
        self.assertEqual(action['res_model'], 'stock.picking')
        receipt = self.env['stock.picking'].search([
            ('origin', '=', mo.name)], limit=1)
        self.assertTrue(receipt)
    # ------------------------------------------------------------------
    # The list button opens the workbench (scenario 26, cross route)
    # ------------------------------------------------------------------
    def test_list_button_opens_workbench_cross_route(self):
        """The production order list button no longer rejects mixed routes:
        it opens the OWL workbench with exactly the selected orders, which
        then load one line per (order, node of its own route)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        mo_alt, route_alt, wc_alt = self._setup_second_route()
        action = (mo + mo_alt).action_open_batch_work_report_wizard()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'mes_batch_report.workbench')
        self.assertEqual(sorted(action['params']['mo_ids']),
                         sorted((mo + mo_alt).ids))
        data = self.env['mes.batch.work.report.wizard'].mes_wizard_load(
            action['params']['mo_ids'])
        self.assertEqual(len(data['lines']), 3)
        self.assertEqual(
            [line['mo_id'] for line in data['lines']],
            [mo.id, mo.id, mo_alt.id])

    # ------------------------------------------------------------------
    # Preview / submit protocol of the workbench
    # ------------------------------------------------------------------
    def _workbench_state(self, mo, route, node_10, node_20, wc_10, wc_20,
                         team, employees, **over):
        state = {
            'mo_ids': [mo.id],
            'team_id': team.id,
            'qty_calc_mode': 'qty',
            'shift': 'day',
            'report_type': 'normal',
            'start_time': fields.Datetime.now(),
            'end_time': fields.Datetime.now(),
            'lines': [
                {
                    'mo_id': mo.id, 'node_id': node_10.id,
                    'workcenter_id': wc_10.id,
                    'qty_good': 10.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
                    'employees': [
                        {'employee_id': employees[0].id, 'qty': 6.0,
                         'qty_hand_fixed': True, 'weight': 60.0,
                         'weight_fixed': True},
                        {'employee_id': employees[1].id, 'qty': 4.0,
                         'qty_hand_fixed': True, 'weight': 40.0,
                         'weight_fixed': True},
                    ],
                },
                {
                    'mo_id': mo.id, 'node_id': node_20.id,
                    'workcenter_id': wc_20.id,
                    'qty_good': 10.0, 'qty_ng': 0.0, 'qty_scrap': 0.0,
                    'employees': [],
                },
            ],
        }
        state.update(over)
        return state

    def test_workbench_preview_amounts_and_errors(self):
        """The preview recomputes the crew amounts server side (largest
        remainder cents), flags a pending quantity and a chain over-report
        without raising, and never stores anything."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        stored_before = len(Wizard.search([]))
        state = self._workbench_state(mo, route, node_10, node_20, wc_10, wc_20, team, employees)
        result = Wizard.mes_wizard_preview(state)
        self.assertEqual(len(result['lines']), 2)
        line_10 = result['lines'][0]
        self.assertEqual(line_10['error'], '')
        self.assertEqual(
            [row['amount'] for row in line_10['employees']], [60.0, 40.0])
        self.assertAlmostEqual(line_10['total_amount'], 100.0)
        # the first process has no upstream cap; the packing one is capped
        # by the assembly good quantity of the same batch
        self.assertIsNone(line_10['max_good'])
        line_20 = result['lines'][1]
        self.assertAlmostEqual(line_20['max_good'], 10.0)
        self.assertEqual(line_20['error'], '')
        # nothing stored by the preview
        self.assertEqual(len(Wizard.search([])), stored_before)

        # pending quantity flagged (5 + 4 = 9 of 10)
        state['lines'][0]['employees'][0]['qty'] = 5.0
        result = Wizard.mes_wizard_preview(state)
        self.assertIn('pending allocation', result['lines'][0]['error'])

        # chain over-report flagged (assembly 20 of 10: beyond the plan)
        state['lines'][0]['qty_good'] = 20.0
        state['lines'][0]['employees'][0]['qty'] = 12.0
        state['lines'][0]['employees'][1]['qty'] = 8.0
        result = Wizard.mes_wizard_preview(state)
        self.assertIn('Exceeds the remaining plan quantity', result['lines'][0]['error'])

    def test_workbench_submit_runs_the_native_checks(self):
        """The submit materializes the console state on a transient wizard
        and runs the strict native checks: a pending quantity rejects the
        whole batch (no report, no receipt), the fixed state submits and
        receipts once."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']

        state = self._workbench_state(mo, route, node_10, node_20, wc_10, wc_20, team, employees)
        state['lines'][0]['employees'][1]['qty'] = 3.0  # 6 + 3 = 9 of 10
        with self.assertRaisesRegex(UserError, 'pending allocation'):
            Wizard.mes_wizard_submit(state)
        self.assertFalse(self.env['mes.work.report'].search([('mo_id', '=', mo.id)]))

        state['lines'][0]['employees'][1]['qty'] = 4.0
        action = Wizard.mes_wizard_submit(state)
        report = self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id), ('node_id', '=', node_10.id)])
        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [60.0, 40.0])
        self.assertEqual(action['res_model'], 'stock.picking')

    def test_workbench_submit_weight_mode_cents(self):
        """Weight mode submit: the weights share the qty x price process
        amount and the cents land 33.33 / 33.33 / 33.34 on the report lines
        (weights 33.333 / 33.333 / 33.334)."""
        mo, route, node_10, node_20, wc_10, wc_20, employees, team = self._setup_base_data()
        Wizard = self.env['mes.batch.work.report.wizard']
        crew = self.env['hr.employee'].create([{'name': 'WB Ratio C'}])
        team_ratio = self.env['mes.team'].create({
            'code': 'WB-RATIO', 'name': 'WB Ratio Team', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id,
                                'weight': 33.333, 'weight_fixed': False}),
                Command.create({'employee_id': employees[1].id,
                                'weight': 33.333, 'weight_fixed': False}),
                Command.create({'employee_id': crew.id,
                                'weight': 33.334, 'weight_fixed': False}),
            ]})
        # 10 x 10 pays 100 over three rows
        state = self._workbench_state(
            mo, route, node_10, node_20, wc_10, wc_20, team_ratio, employees,
            qty_calc_mode='weight')
        state['lines'][0]['employees'] = [
            {'employee_id': employees[0].id, 'qty': 10.0,
             'qty_hand_fixed': False, 'weight': 33.333, 'weight_fixed': False},
            {'employee_id': employees[1].id, 'qty': 10.0,
             'qty_hand_fixed': False, 'weight': 33.333, 'weight_fixed': False},
            {'employee_id': crew.id, 'qty': 10.0,
             'qty_hand_fixed': False, 'weight': 33.334, 'weight_fixed': False},
        ]
        Wizard.mes_wizard_submit(state)
        report = self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id), ('node_id', '=', node_10.id)])
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [33.33, 33.33, 33.34])
        for line in report.line_ids:
            self.assertEqual(line.qty_calc_mode, 'weight')
