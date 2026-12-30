# Part of Odoo. See LICENSE file for full copyright and licensing details.
from unittest import mock
from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestWorkReportFlow(TransactionCase):
    """End-to-end 报工 flows: batch wizard -> work report -> receipt."""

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
            'name': 'Flow Component', 'type': 'consu', 'is_storable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Flow Product', 'type': 'consu', 'is_storable': True})
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id, 'product_qty': 1.0})],
        })
        cls.wc = cls.env['mrp.workcenter'].create({'name': 'Flow WC'})
        cls.uniq = 'FLOW' + uuid4().hex[:6].upper()

        cls.route = cls.env['mes.route'].create({
            'name': 'Flow Route', 'code': 'RT-FLOW', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'ASM-{cls.uniq}', 'name': 'Final Assembly',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc.id])]})
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10, 'template_id': cls.tpl.id,
            'code': 'ASM',
            'name': 'Final Assembly', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 10.0})
        activate_routes(cls.route)
        # rate version of the node (seeded by the node creation) at the
        # node price 10: both modes share qty x price

        cls.route_chain = cls.env['mes.route'].create({
            'name': 'Flow Chain Route', 'code': 'RT-FLOW2', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        # one station per operation (a station runs a single operation)
        cls.wc_smt = cls.env['mrp.workcenter'].create({'name': 'Flow WC SMT'})
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': f'SMT-{cls.uniq}', 'name': 'SMT', 'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc_smt.id])]})
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route_chain.id, 'sequence': 10,
            'template_id': cls.tpl_smt.id, 'code': 'SMT',
            'name': 'SMT', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 4.0})
        cls.wc_asm = cls.env['mrp.workcenter'].create({'name': 'Flow WC ASM'})
        cls.tpl_asm = cls.env['mes.operation.template'].create({
            'code': f'ASM2-{cls.uniq}', 'name': 'Assembly', 'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc_asm.id])]})
        cls.node_asm = cls.env['mes.route.node'].create({
            'route_id': cls.route_chain.id, 'sequence': 20,
            'template_id': cls.tpl_asm.id, 'code': 'ASM2',
            'name': 'Assembly', 'node_type': 'normal',
            'track_mode': 'batch_report', 'piece_unit_price': 10.0})
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_chain.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_asm.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route_chain)

        cls.route_pass = cls.env['mes.route'].create({
            'name': 'Flow Pass Route', 'code': 'RT-FLOW3', 'version': '1.0',
            'default_track_mode': 'sn_pass'})
        cls.wc_pass = cls.env['mrp.workcenter'].create({'name': 'Flow WC Pass'})
        cls.tpl_pass = cls.env['mes.operation.template'].create({
            'code': f'SNP-{cls.uniq}', 'name': 'SN Pass', 'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([cls.wc_pass.id])]})
        cls.pass_node = cls.env['mes.route.node'].create({
            'route_id': cls.route_pass.id, 'sequence': 10,
            'template_id': cls.tpl_pass.id, 'code': 'SNP',
            'name': 'SN Pass', 'node_type': 'start',
            'track_mode': 'sn_pass',
            'piece_unit_price': 10.0})
        activate_routes(cls.route_pass)

        cls.emp1, cls.emp2 = cls.env['hr.employee'].create([
            {'name': 'Flow Op 1'}, {'name': 'Flow Op 2'}])
        cls.team = cls.env['mes.team'].create({
            'code': 'FLOW-TEAM', 'name': 'Flow Team', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': cls.emp1.id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': cls.emp2.id,
                                'weight': 50.0, 'weight_fixed': True}),
            ]})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _mo(self, qty=10.0, route=None):
        route = route or self.route
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': qty,
            'bom_id': self.bom.id, 'mes_route_id': route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        return mo

    def _wizard(self, mos, **vals):
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mos.ids)], **vals})
        wizard._onchange_mo_ids()
        return wizard

    def _reports(self, mo, node=None, report_type=None):
        domain = [('mo_id', '=', mo.id)]
        if node:
            domain.append(('node_id', '=', node.id))
        if report_type:
            domain.append(('report_type', '=', report_type))
        return self.env['mes.work.report'].search(domain)

    def _per_employee_totals(self, reports):
        totals = {}
        for line in reports.line_ids:
            totals[line.employee_id] = (
                totals.get(line.employee_id, 0.0) + line.piece_amount)
        return totals

    def _picking_qty(self, action):
        self.assertEqual(action['res_model'], 'stock.picking')
        picking = self.env['stock.picking'].browse(action['res_id'])
        return sum(picking.move_ids.mapped('product_uom_qty'))

    # ------------------------------------------------------------------
    # Flows
    # ------------------------------------------------------------------
    def test_flow_01_batch_report_to_receipt(self):
        """Batch wizard -> confirmed report with node price -> receipt -> MO done."""
        mo = self._mo(10.0)
        action = self._wizard(mo).action_submit()
        report = self._reports(mo)
        self.assertEqual(len(report), 1)
        self.assertEqual(report.state, 'confirmed')
        self.assertAlmostEqual(report.qty_good, 10.0)
        self.assertAlmostEqual(report.piece_unit_price, 10.0)
        self.assertAlmostEqual(self._picking_qty(action), 10.0)
        self.assertAlmostEqual(mo.qty_produced, 10.0)
        self.assertEqual(mo.state, 'done')

    def test_flow_02_crew_weight_split_per_employee_total(self):
        """Crew report (split by weight): each operator's total piece amount
        is his weight share of qty x unit price."""
        mo = self._mo(10.0)
        wizard = self._wizard(mo, team_id=self.team.id, qty_calc_mode='weight')
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.state, 'confirmed')
        totals = self._per_employee_totals(report)
        self.assertEqual(set(totals), {self.emp1, self.emp2})
        self.assertAlmostEqual(totals[self.emp1], 50.0, places=2)
        self.assertAlmostEqual(totals[self.emp2], 50.0, places=2)
        self.assertAlmostEqual(sum(totals.values()), 100.0, places=2)

    def test_flow_03_new_operator_does_not_take_whole_amount(self):
        """Adding an operator by hand must not default him to the whole line
        quantity / amount: the crew totals must stay qty x unit price."""
        mo = self._mo(10.0)
        wizard = self._wizard(mo, team_id=self.team.id)
        line = wizard.line_ids[0]
        crew_rows = wizard.employee_line_ids.filtered(
            lambda row: row.line_id == line)
        self.assertTrue(crew_rows)
        self.assertAlmostEqual(
            sum(crew_rows.mapped('piece_amount')), 100.0, places=2,
            msg='crew rows must add up to qty_good x unit price (100)')

        extra = self.env['hr.employee'].create({'name': 'Flow Extra Op'})
        newest = self.env['mes.batch.work.report.employee'].with_context(
            default_line_id=line.id).create({
                'wizard_id': wizard.id,
                'line_id': line.id,
                'employee_id': extra.id})
        self.assertLess(
            newest.piece_amount, 100.0,
            'the newest operator must not default to the whole line amount')
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.state, 'confirmed')
        self.assertAlmostEqual(
            sum(self._per_employee_totals(report).values()), 100.0, places=2)

    def test_flow_04_chain_caps_downstream_and_receipt(self):
        """Upstream short report caps the downstream operation and receipt."""
        mo = self._mo(10.0, route=self.route_chain)
        wizard = self._wizard(mo)
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt).write({
                'qty_good': 7.0, 'qty_ng': 3.0})
        # the assembly line is trimmed to what its upstream produced (the
        # same batch counts)
        wizard._mes_chain_trim_lines()
        action = wizard.action_submit()
        smt = self._reports(mo, self.node_smt)
        asm = self._reports(mo, self.node_asm)
        self.assertAlmostEqual(smt.qty_good, 7.0)
        self.assertAlmostEqual(smt.qty_ng, 3.0)
        self.assertAlmostEqual(asm.qty_good, 7.0)
        self.assertAlmostEqual(smt.piece_unit_price, 4.0)
        self.assertAlmostEqual(asm.piece_unit_price, 10.0)
        self.assertAlmostEqual(self._picking_qty(action), 7.0)
        self.assertAlmostEqual(mo.qty_produced, 7.0)

    def test_flow_05_skip_operation_rejected(self):
        """Reporting a downstream quantity with zero upstream good output is
        rejected and creates no report."""
        mo = self._mo(10.0, route=self.route_chain)
        wizard = self._wizard(mo)
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt).write({
                'qty_good': 0.0, 'qty_ng': 0.0, 'qty_scrap': 0.0})
        with self.assertRaises(UserError):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))

    def test_flow_06_pass_node_fifo_and_cancel_release(self):
        """Pass node reports consume pass logs FIFO, never over-report them,
        and cancelling the report releases the logs."""
        mo = self._mo(5.0, route=self.route_pass)
        units = self.env['mes.unit'].create([{
            'sn': f'FLOW-SN-{mo.id}-{idx}',
            'mo_id': mo.id, 'product_id': self.product.id,
            'route_id': self.route_pass.id, 'unit_type': 'pcba',
            'allowed_next_node_ids': [
                Command.set(self.route_pass._get_start_nodes().ids)],
        } for idx in range(1, 4)])
        for unit in units:
            unit.action_pass(self.pass_node, self.wc_pass)

        wizard = self._wizard(mo)
        line = wizard.line_ids[0]
        self.assertAlmostEqual(line.qty_good, 3.0)
        line.write({'qty_good': 4.0})
        with self.assertRaises(UserError):
            wizard.action_submit()
        line.write({'qty_good': 2.0})
        wizard.action_submit()

        report = self._reports(mo)
        self.assertEqual(len(report), 1)
        self.assertTrue(report.is_aggregated_from_pass)
        logs = self.env['mes.pass.log'].search(
            [('mo_id', '=', mo.id)], order='pass_time asc, id asc')
        self.assertEqual(len(logs.filtered('reported')), 2)

        self.assertAlmostEqual(self._wizard(mo).line_ids[0].qty_good, 1.0)
        report.action_cancel()
        self.assertTrue(all(not log.reported for log in logs))
        self.assertAlmostEqual(self._wizard(mo).line_ids[0].qty_good, 3.0)

    def test_flow_07_rework_pool_and_piece_rate(self):
        """Rework report cannot exceed the pending NG pool and pays the normal
        node price."""
        mo = self._mo(10.0)
        normal_wizard = self._wizard(mo, team_id=self.team.id)
        normal_wizard.line_ids.write({'qty_good': 8.0, 'qty_ng': 2.0})
        # the crew shares the 8 good pieces (4 / 4)
        normal_wizard.employee_line_ids.write({'qty': 4.0})
        normal_wizard.action_submit()

        rework_wizard = self._wizard(
            mo, team_id=self.team.id, report_type='rework')
        rework_line = rework_wizard.line_ids[0]
        rework_line.write({'qty_good': 3.0, 'qty_ng': 0.0, 'qty_scrap': 0.0})
        rework_wizard.employee_line_ids.write({'qty': 3.0})
        with self.assertRaises(UserError):
            rework_wizard.action_submit()
        self.assertFalse(self._reports(mo, report_type='rework'))

        rework_line.write({'qty_good': 1.0, 'qty_scrap': 1.0})
        rework_wizard.employee_line_ids.write({'qty': 0.5})
        rework_wizard.action_submit()
        rework = self._reports(mo, report_type='rework')
        self.assertEqual(rework.state, 'confirmed')
        for line in rework.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 10.0)
        self.assertAlmostEqual(
            self.env['mes.work.report']._get_pending_ng_qty(
                mo, self.node), 0.0)

    def test_flow_08_budget_and_cancel_release(self):
        """Over-reporting the order quantity is rejected; cancelling a report
        releases its quantity budget."""
        mo = self._mo(10.0)
        Report = self.env['mes.work.report']
        first = Report.create({
            'mo_id': mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'qty_good': 8.0})
        first.action_confirm()

        over = Report.create({
            'mo_id': mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'qty_good': 3.0})
        with self.assertRaises(UserError):
            over.action_confirm()
        over.write({'qty_good': 2.0})
        over.action_confirm()
        self.assertAlmostEqual(over.remaining_report_qty, 0.0)

        first.action_cancel()
        over.action_cancel()
        full = Report.create({
            'mo_id': mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'qty_good': 10.0})
        full.action_confirm()
        self.assertEqual(full.state, 'confirmed')
        self.assertAlmostEqual(full.remaining_report_qty, 0.0)

    def test_flow_09_route_and_node_constraints(self):
        """Work report nodes must belong to the MO route; an MO without an
        MES route cannot be reported."""
        other_route = self.env['mes.route'].create({
            'name': 'Flow Other Route', 'code': 'RT-FLOWB', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        other_tpl = self.env['mes.operation.template'].create({
            'code': f'OTHER-{self.uniq}', 'name': 'Other Operation',
            'node_type': 'start',
            'track_mode': 'batch_report'})
        other_node = self.env['mes.route.node'].create({
            'route_id': other_route.id, 'sequence': 10,
            'template_id': other_tpl.id, 'code': 'OTHER',
            'name': 'Other Operation', 'node_type': 'start',
            'track_mode': 'batch_report'})
        activate_routes(other_route)
        mo = self._mo(10.0)
        Report = self.env['mes.work.report']
        with self.assertRaisesRegex(ValidationError, 'does not belong to route'):
            Report.create({
                'mo_id': mo.id, 'node_id': other_node.id,
                'workcenter_id': self.wc.id, 'qty_good': 1.0})

        mods = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': 5.0,
            'bom_id': self.bom.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mods.action_confirm()
        self.assertFalse(mods.mes_route_id)
        with self.assertRaisesRegex(ValidationError, 'has no MES Route'):
            Report.create({
                'mo_id': mods.id, 'node_id': self.node.id,
                'workcenter_id': self.wc.id, 'qty_good': 1.0})

    def test_flow_10_split_order_receipts(self):
        """Each split sibling order reported gets its own finished receipt."""
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, 30.0)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': 30.0,
            'bom_id': self.bom.id, 'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        result = mo.with_context(
            split_keep_original=True, ignore_mo_ids=mo.ids,
        )._split_productions({mo: [20.0, 10.0]})
        self.env.flush_all()
        child = result[1]
        if not child.date_start:
            child.date_start = fields.Datetime.now()
        action = self.env['mes.work.report'].create({
            'mo_id': child.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'qty_good': 10.0,
        }).with_context(mes_auto_receipt=True).action_confirm()
        self.assertAlmostEqual(self._picking_qty(action), 10.0)
        self.assertAlmostEqual(child.qty_produced, 10.0)

    def test_flow_11_console_load_keeps_team_and_price(self):
        """The OWL console loader (报工向导) must return the line with its
        team, employees and node unit price, exactly like the native form."""
        mo = self._mo(10.0)
        data = self.env['mes.batch.work.report.wizard'].mes_wizard_load(
            mo.ids, team_id=self.team.id, qty_calc_mode='weight')
        self.assertEqual(len(data['lines']), 1)
        line = data['lines'][0]
        self.assertEqual(line['team_id'], self.team.id)
        self.assertEqual(line['qty_calc_mode'], 'weight')
        self.assertAlmostEqual(line['piece_unit_price'], 10.0)
        self.assertEqual(
            [row['employee_name'] for row in line['employees']],
            ['Flow Op 1', 'Flow Op 2'])
        self.assertEqual(
            [row['piece_amount'] for row in line['employees']], [50.0, 50.0])

    # ------------------------------------------------------------------
    # Scenario 8: the upstream budget counts the downstream history
    # ------------------------------------------------------------------
    def test_flow_12_chain_budget_counts_downstream_history(self):
        """Scenario 8: upstream 600 confirmed, downstream 400 confirmed in
        history -> the downstream may only report 200 this time. Filling
        300 is rejected with the 100 excess; reporting 100 more upstream in
        the same batch lifts the budget and the 300 goes through."""
        mo = self._mo(1000.0, route=self.route_chain)
        wizard = self._wizard(mo)
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt).write({'qty_good': 600.0})
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_asm).write({'qty_good': 400.0})
        wizard.action_submit()

        wizard = self._wizard(mo)
        asm_line = wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_asm)
        self.assertAlmostEqual(asm_line.qty_good, 200.0)
        # reporting the downstream alone (no upstream in the batch)
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt).write({
                'qty_good': 0.0, 'qty_ng': 0.0, 'qty_scrap': 0.0})
        asm_line.write({'qty_good': 300.0})
        with self.assertRaisesRegex(UserError, 'exceeds the reportable quantity by 100'):
            wizard.action_submit()
        self.assertFalse(self._reports(mo, self.node_asm).filtered(
            lambda r: r.qty_good == 300.0))

        # same batch: 100 more upstream -> the downstream 300 fits
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt).write({'qty_good': 100.0})
        action = wizard.action_submit()
        self.assertAlmostEqual(self._picking_qty(action), 300.0)
        self.assertAlmostEqual(mo.qty_produced, 700.0)

    # ------------------------------------------------------------------
    # Scenario 23: one order without its receipt rolls the batch back
    # ------------------------------------------------------------------
    def test_flow_13_missing_receipt_rolls_back_whole_batch(self):
        """Two orders reported in one batch: when the receipt of the second
        order never lands, the WHOLE batch is rolled back (no report, no
        wage line and no receipt for the first order either). The console
        state survives; after the fix, resubmitting receipts each order
        exactly once."""
        mo1 = self._mo(10.0)
        mo2 = self._mo(10.0)
        wizard = self._wizard(mo1 + mo2)

        WorkReport = self.env['mes.work.report']
        original = WorkReport._mes_auto_post_receipts

        def partial_receipts(reports):
            eligible = reports.filtered(lambda rep: rep.mo_id == mo1)
            return eligible.mapped('mo_id')._mes_post_receipts_for_mos(
                reports=eligible)

        with mock.patch.object(WorkReport.__class__, '_mes_auto_post_receipts',
                               partial_receipts):
            with self.assertRaisesRegex(UserError, 'Batch rolled back'):
                wizard.action_submit()
        self.assertFalse(self._reports(mo1))
        self.assertFalse(self._reports(mo2))
        self.assertAlmostEqual(mo1.qty_produced, 0.0)
        self.assertAlmostEqual(mo2.qty_produced, 0.0)

        # fix and resubmit: one receipt per order, one report per order
        action = wizard.action_submit()
        self.assertAlmostEqual(self._picking_qty(action), 20.0)
        self.assertEqual(len(self._reports(mo1)), 1)
        self.assertEqual(len(self._reports(mo2)), 1)
        self.assertAlmostEqual(mo1.qty_produced, 10.0)
        self.assertAlmostEqual(mo2.qty_produced, 10.0)
