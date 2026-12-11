# -*- coding: utf-8 -*-
"""Reproduce the UI error: batch report wizard, empty employee allocation,
click/pick the default team, save fails with
"Missing required value for the field '向导' (wizard_id)" on
mes.batch.work.report.employee.

The web client saves an existing transient wizard with the x2many diff
computed from the onchange (NEW records). This test replays that write()
payload and checks the resulting employee rows.
"""
from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestWizardTeamRepro(TransactionCase):

    def _setup_base_data(self):
        env = self.env
        warehouse = env['stock.warehouse'].search([], limit=1)
        component = env['product.product'].create({
            'name': 'Repro Component', 'type': 'consu', 'is_storable': True})
        product = env['product.product'].create({
            'name': 'Repro Product', 'type': 'consu', 'is_storable': True})
        bom = env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id, 'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': component.id, 'product_qty': 1.0})]})
        wc = env['mrp.workcenter'].create({'name': 'Repro WC'})
        route = env['mes.route'].create({
            'name': 'Repro Route', 'code': 'RT-RP', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        node = env['mes.route.node'].create({
            'route_id': route.id, 'sequence': 10, 'code': 'ASM',
            'name': 'Assembly', 'node_type': 'start',
            'workcenter_ids': [Command.set([wc.id])],
            'track_mode': 'batch_report', 'piece_unit_price': 10.0})
        route.action_activate()
        env['stock.quant']._update_available_quantity(
            component, warehouse.lot_stock_id, 10)
        mo = env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 5, 'bom_id': bom.id,
            'mes_route_id': route.id,
            'picking_type_id': warehouse.manu_type_id.id})
        mo.action_confirm()
        employees = env['hr.employee'].create([
            {'name': 'Repro Emp 1'}, {'name': 'Repro Emp 2'}])
        team = env['mes.team'].create({
            'code': 'RT-TEAM', 'name': 'Repro Team', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[1].id,
                                'weight': 50.0, 'weight_fixed': True})]})
        return mo, team

    def test_pick_team_after_empty_employees(self):
        """Direct writes on a saved wizard work fine (regression guard)."""
        mo, team = self._setup_base_data()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({'mo_ids': [Command.set(mo.ids)]})
        wizard._onchange_mo_ids()
        self.assertFalse(wizard.employee_line_ids)

        wizard.write({'team_id': team.id})
        wizard._onchange_team_id()
        self.env.flush_all()

        rows = wizard.employee_line_ids
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row.wizard_id, wizard)
            self.assertTrue(row.line_id)

        wizard.line_ids[0].qty_good = 5
        action = wizard.action_submit()
        self.assertTrue(action)

    def test_onchange_team_on_virtual_record(self):
        """Regression: the web client runs onchange(team_id) on a virtual
        (new) record carrying the full form state. `_mes_rebuild_employees`
        used to create real employee rows with wizard_id = NewId -> NULL,
        raising NOT NULL on mes_batch_work_report_employee.wizard_id."""
        mo, team = self._setup_base_data()

        wizard = self.env['mes.batch.work.report.wizard'].create({})
        wizard.write({'mo_ids': [Command.set(mo.ids)]})
        wizard._onchange_mo_ids()
        self.env.flush_all()
        self.assertFalse(wizard.employee_line_ids)

        # virtual record with the full form state, like the web client
        vals = wizard.copy_data()[0]
        vals['line_ids'] = [(6, 0, wizard.line_ids.ids)]
        vals['employee_line_ids'] = [(6, 0, wizard.employee_line_ids.ids)]
        virtual = self.env['mes.batch.work.report.wizard'].new(vals)
        virtual.team_id = team

        # must not raise, and must not leave orphan rows behind
        with self.env.cr.savepoint():
            virtual._onchange_team_id()
            self.env.flush_all()
        orphans = self.env['mes.batch.work.report.employee'].search([
            ('wizard_id', '=', False)])
        self.assertFalse(orphans)
        # and the wizard still works end-to-end afterwards
        wizard.write({'team_id': team.id})
        wizard._onchange_team_id()
        self.assertTrue(wizard.employee_line_ids)
