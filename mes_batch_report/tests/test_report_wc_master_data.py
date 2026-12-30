# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Report work-center attribution under the station master-data rule:

- a station scan is the truth: pass logs hand their actual work center to
  the report line, even when another station is first in the operation's
  master-data list;
- office backfill without scans defaults to the first station of the
  operation's master-data list.
"""
from uuid import uuid4

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestReportWorkcenterMasterData(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        mtso_rule.procure_method = 'mts_else_mto'
        cls.component = cls.env['product.product'].create({
            'name': 'WC Component', 'type': 'consu', 'is_storable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'WC Product', 'type': 'consu', 'is_storable': True})
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id, 'product_qty': 1.0})],
        })
        # two stations run operation A: master-data order A1 then A2
        cls.wc_a1 = cls.env['mrp.workcenter'].create({
            'name': 'Station A1', 'wc_type': 'station'})
        cls.wc_a2 = cls.env['mrp.workcenter'].create({
            'name': 'Station A2', 'wc_type': 'station'})
        cls.uniq = 'WCM' + uuid4().hex[:6].upper()
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'OPA-{cls.uniq}', 'name': 'Operation A',
            'node_type': 'start', 'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([cls.wc_a1.id, cls.wc_a2.id])]})
        cls.route = cls.env['mes.route'].create({
            'name': 'WC Master Route', 'code': f'RT-WCM-{cls.uniq}',
            'version': '1.0', 'default_track_mode': 'sn_pass'})
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10,
            'template_id': cls.tpl.id, 'code': 'OPA', 'name': 'Operation A',
            'node_type': 'start', 'track_mode': 'sn_pass',
            'piece_unit_price': 5.0})
        activate_routes(cls.route)
        # office backfill leg: a batch-report operation on the same two
        # stations (no pass logs involved, quantity is typed in)
        cls.route_batch = cls.env['mes.route'].create({
            'name': 'WC Batch Route', 'code': f'RT-WCB-{cls.uniq}',
            'version': '1.0', 'default_track_mode': 'batch_report'})
        cls.node_batch = cls.env['mes.route.node'].create({
            'route_id': cls.route_batch.id, 'sequence': 10,
            'template_id': cls.tpl.id, 'code': 'OPB',
            'name': 'Operation A (batch)', 'node_type': 'start',
            'track_mode': 'batch_report', 'piece_unit_price': 5.0})
        activate_routes(cls.route_batch)

    def _mo(self, qty=10.0):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': qty,
            'bom_id': self.bom.id, 'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        return mo

    def _wizard(self, mo):
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)]})
        wizard._onchange_mo_ids()
        return wizard

    def test_scan_station_wins_over_master_data_order(self):
        """Passes done on A2 put A2 on the report line even though A1 is
        first in the operation's master-data station list."""
        mo = self._mo(2.0)
        units = self.env['mes.unit'].create([{
            'sn': f'WCM-SN-{mo.id}-{idx}',
            'mo_id': mo.id, 'product_id': self.product.id,
            'route_id': self.route.id, 'unit_type': 'pcba',
            'allowed_next_node_ids': [
                Command.set(self.route._get_start_nodes().ids)],
        } for idx in (1, 2)])
        for unit in units:
            unit.action_pass(self.node, self.wc_a2)

        wizard = self._wizard(mo)
        line = wizard.line_ids.filtered(lambda l: l.node_id == self.node)
        self.assertEqual(line.workcenter_id, self.wc_a2)
        wizard.action_submit()
        report = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', self.node.id)])
        self.assertEqual(report.workcenter_id, self.wc_a2)

    def test_backfill_defaults_to_first_master_data_station(self):
        """Office backfill on a batch-report operation (no pass log at all)
        defaults to the first station of the operation's master-data
        list."""
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, 5.0)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': 5.0,
            'bom_id': self.bom.id, 'mes_route_id': self.route_batch.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        wizard = self._wizard(mo)
        line = wizard.line_ids.filtered(
            lambda l: l.node_id == self.node_batch)
        self.assertEqual(line.workcenter_id, self.wc_a1)
        line.write({'qty_good': 5.0})
        wizard.action_submit()
        report = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', self.node_batch.id)])
        self.assertEqual(report.workcenter_id, self.wc_a1)

    def test_report_onchange_defaults_to_master_data(self):
        """A stand-alone work report defaults its work center from the
        node's operation (first master-data station)."""
        mo = self._mo(1.0)
        report = self.env['mes.work.report'].new({
            'mo_id': mo.id, 'node_id': self.node.id})
        report._onchange_node_id()
        self.assertEqual(report.workcenter_id, self.wc_a1)
