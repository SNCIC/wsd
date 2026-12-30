# Part of Odoo. See LICENSE file for full copyright and licensing details.
from datetime import datetime
from uuid import uuid4

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestWorkReportDetailFlow(TransactionCase):
    """End-to-end flows of mes.work.report.detail: 报工单确认后，按操作工在
    明细界面核对总工价、工价快照与金蝶列。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WRDF' + uuid4().hex[:6].upper()
        cls.emp1, cls.emp2 = cls.env['hr.employee'].create([
            {'name': 'Flow Detail Op 1'}, {'name': 'Flow Detail Op 2'}])
        cls.workshop = cls.env['stock.picking.type'].create({
            'name': 'Flow Detail Workshop', 'code': 'internal',
            'sequence_code': cls.uniq})
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Flow Detail Station', 'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST'})
        cls.product = cls.env['product.product'].create({
            'name': 'Flow Detail Product', 'type': 'consu',
            'is_storable': True})
        cls.route = cls.env['mes.route'].create({
            'name': 'Flow Detail Route', 'code': f'RT-{cls.uniq}',
            'version': '1.0', 'default_track_mode': 'batch_report',
            'product_ids': [Command.set([cls.product.id])]})
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'OP-FLOW-{cls.uniq}', 'name': 'Flow Detail Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc.id])]})
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10, 'template_id': cls.tpl.id,
            'code': 'OP-FLOW',
            'name': 'Flow Detail Operation', 'node_type': 'start',
            'track_mode': 'batch_report',
            'piece_unit_price': 10.0})
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 200.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'picking_type_id': cls.workshop.id,
            'mes_route_id': cls.route.id})
        cls.mo.action_confirm()
        cls.team = cls.env['mes.team'].create({
            'code': f'{cls.uniq}-TEAM', 'name': 'Flow Detail Team',
            'shift': 'day', 'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': cls.emp1.id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': cls.emp2.id,
                                'weight': 50.0, 'weight_fixed': True}),
            ]})

    def _flush(self):
        self.env['mes.work.report'].flush_model()
        self.env['mes.work.report.line'].flush_model()

    def _detail_rows(self, report):
        self._flush()
        return self.env['mes.work.report.detail'].search(
            [('report_id', '=', report.id)], order='id')

    def _detail_report(self, qty_good=10.0, state='confirmed', price=10.0,
                       employees=None):
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'qty_good': qty_good,
            'start_time': datetime(2026, 12, 4, 9, 0, 0),
            'end_time': datetime(2026, 12, 4, 17, 0, 0)})
        employees = employees or [self.emp1]
        report.line_ids = [Command.create({
            'employee_id': emp.id,
            'weight': 100.0 / len(employees),
            'weight_fixed': True,
            'piece_qty': qty_good / len(employees),
            'piece_unit_price': price,
        }) for emp in employees]
        if state in ('confirmed', 'cancelled'):
            report.action_confirm()
        if state == 'cancelled':
            report.action_cancel()
        return report

    def test_flow_12_report_confirm_detail_per_employee_total(self):
        """Work report form: load the team, enter each operator's quantity,
        confirm, then read each operator's total piece amount from the flat
        detail view (must match his quantity x node unit price)."""
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'team_id': self.team.id,
            'qty_good': 100.0,
            'start_time': datetime(2026, 12, 4, 8, 0, 0),
            'end_time': datetime(2026, 12, 4, 16, 0, 0)})
        report.action_load_team_members()
        line1 = report.line_ids.filtered(lambda l: l.employee_id == self.emp1)
        line2 = report.line_ids.filtered(lambda l: l.employee_id == self.emp2)
        line1.piece_qty = 60.0
        line2.piece_qty = 40.0
        report.action_confirm()
        self.assertEqual(report.state, 'confirmed')

        rows = self._detail_rows(report)
        self.assertEqual(len(rows), 2)
        totals = {}
        qty_by_employee = {}
        for row in rows:
            self.assertAlmostEqual(row.piece_unit_price, 10.0)
            # the detail qty is the operator qty (piece_qty), not the
            # report-level good quantity repeated on every row
            qty_by_employee[row.employee_id] = (
                qty_by_employee.get(row.employee_id, 0.0) + row.qty_good)
            totals[row.employee_id] = (
                totals.get(row.employee_id, 0.0) + row.piece_amount)
        self.assertAlmostEqual(qty_by_employee[self.emp1], 60.0)
        self.assertAlmostEqual(qty_by_employee[self.emp2], 40.0)
        self.assertAlmostEqual(totals[self.emp1], 600.0, places=2)
        self.assertAlmostEqual(totals[self.emp2], 400.0, places=2)
        self.assertAlmostEqual(sum(totals.values()), 1000.0, places=2)

    def test_flow_13_detail_all_states_and_kingdee_columns(self):
        """The flat detail lists draft / confirmed / cancelled reports with
        workshop, process number, order, unit and price columns."""
        draft = self._detail_report(5.0, 'draft')
        confirmed = self._detail_report(10.0, 'confirmed')
        cancelled = self._detail_report(7.0, 'cancelled')
        self._flush()
        rows = self.env['mes.work.report.detail'].search(
            [('report_id', 'in', (draft | confirmed | cancelled).ids)])
        self.assertEqual(set(rows.mapped('state')),
                         {'draft', 'confirmed', 'cancelled'})
        row = rows.filtered(lambda r: r.report_id == confirmed)
        self.assertEqual(len(row), 1)
        self.assertEqual(row.name, confirmed.name)
        self.assertEqual(row.workshop_id, self.workshop)
        self.assertEqual(row.workshop_name, self.workshop.name)
        self.assertEqual(row.workcenter_id, self.wc)
        self.assertEqual(row.node_sequence, 10)
        self.assertEqual(row.mo_id, self.mo)
        self.assertEqual(row.company_id, confirmed.company_id)
        self.assertEqual(row.product_uom_id, self.product.uom_id)
        self.assertEqual(row.employee_id, self.emp1)
        self.assertAlmostEqual(row.piece_unit_price, 10.0)

    def test_flow_14_detail_operator_total_across_reports(self):
        """One operator's total piece amount is the sum of all his confirmed
        detail rows, across several reports."""
        first = self._detail_report(10.0, 'confirmed')
        second = self._detail_report(5.0, 'confirmed')
        self._flush()
        rows = self.env['mes.work.report.detail'].search([
            ('report_id', 'in', (first | second).ids),
            ('employee_id', '=', self.emp1.id)])
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')), 150.0, places=2)
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')),
            (first.qty_good + second.qty_good) * 10.0, places=2)

    def test_flow_15_detail_keeps_price_snapshot(self):
        """After the node price changes, the detail keeps the old report's
        unit price snapshot while a new report uses the new price."""
        old_report = self._detail_report(10.0, 'confirmed')
        self.node.with_context(mes_skip_route_lock=True).write({
            'piece_unit_price': 20.0})
        new_report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id, 'node_id': self.node.id,
            'workcenter_id': self.wc.id, 'team_id': self.team.id,
            'qty_good': 5.0,
            'start_time': datetime(2026, 12, 5, 8, 0, 0),
            'end_time': datetime(2026, 12, 5, 16, 0, 0)})
        new_report.action_load_team_members()
        new_report.action_confirm()
        self._flush()

        old_rows = self._detail_rows(old_report)
        new_rows = self._detail_rows(new_report)
        self.assertTrue(old_rows)
        self.assertTrue(new_rows)
        self.assertTrue(all(
            row.piece_unit_price == 10.0 for row in old_rows))
        self.assertTrue(all(
            row.piece_unit_price == 20.0 for row in new_rows))
