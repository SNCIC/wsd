# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesOutputQty(TransactionCase):
    """Requirement: MO output qty aggregates done MES units AND the throughput
    of the batch-report chain (smallest confirmed good qty along each reported
    chain, terminal nodes included); both sources add up in mixed mode."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'OQ' + uuid4().hex[:6].upper()
        cls.fg_product = cls.env['product.product'].create({
            'name': 'Output Qty Meter',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_first = cls.env['mrp.workcenter'].create({
            'name': 'Output Qty First Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-FST',
        })
        cls.wc_end = cls.env['mrp.workcenter'].create({
            'name': 'Output Qty Final Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-END',
        })
        cls.tpl_first = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-FIRST', 'name': 'Output Qty First Op', 'node_type': 'normal',
        })
        cls.tpl_end = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-END', 'name': 'Output Qty Trim & Pack', 'node_type': 'pack',
        })
        cls.wc_first.write({'operation_template_ids': [fields.Command.link(cls.tpl_first.id)]})
        cls.wc_end.write({'operation_template_ids': [fields.Command.link(cls.tpl_end.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Output Qty Batch Route',
            'code': f'RT-OQ-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node_first = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_first.id,
            'code': 'OQ-FIRST',
            'name': 'Output Qty First Op',
            'node_type': 'normal',
            'track_mode': 'batch_report',
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_end.id,
            'code': 'OQ-END',
            'name': 'Output Qty Trim & Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_first.id,
            'to_node_id': cls.node_end.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

        # Mixed route: sn_pass front, batch_report tail. The SMT operation
        # gets its own station (one station runs one operation).
        cls.wc_mixed = cls.env['mrp.workcenter'].create({
            'name': 'Output Qty SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-SMT',
        })
        cls.tpl_mixed_smt = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-SMT', 'name': 'Output Qty SMT Placement', 'node_type': 'start',
        })
        cls.wc_mixed.write({'operation_template_ids': [fields.Command.link(cls.tpl_mixed_smt.id)]})
        cls.mixed_route = cls.env['mes.route'].create({
            'name': 'Output Qty Mixed Route',
            'code': f'RT-OQM-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.mixed_node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.mixed_route.id,
            'sequence': 10,
            'template_id': cls.tpl_mixed_smt.id,
            'code': 'OQM-SMT',
            'name': 'Output Qty SMT Placement',
            'node_type': 'start',
            'track_mode': 'sn_pass',
        })
        cls.mixed_node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.mixed_route.id,
            'sequence': 20,
            'template_id': cls.tpl_end.id,
            'code': 'OQM-PACK',
            'name': 'Output Qty Batch Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.mixed_route.id,
            'from_node_id': cls.mixed_node_smt.id,
            'to_node_id': cls.mixed_node_pack.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.mixed_route)

    def _create_mo(self, qty=5000.0, route=None):
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': qty,
            'mes_route_id': (route or self.route).id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _report(self, mo, good, node, wc):
        rep = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node.id,
            'workcenter_id': wc.id,
            'report_type': 'normal',
            'qty_good': good,
        })
        rep.action_confirm()
        return rep

    def _output_qty(self, mo):
        mo.invalidate_recordset(['mes_output_qty'])
        return mo.mes_output_qty

    def test_01_batch_only_chain(self):
        """Pure batch-report MO: chain throughput is the output qty."""
        mo = self._create_mo(qty=5000.0)
        self.assertEqual(self._output_qty(mo), 0.0)
        self._report(mo, 1000.0, self.node_first, self.wc_first)
        # Terminal node not reported yet: no finished output.
        self.assertEqual(self._output_qty(mo), 0.0)
        self._report(mo, 1000.0, self.node_end, self.wc_end)
        self.assertEqual(self._output_qty(mo), 1000.0)

    def test_02_upstream_shortage_caps_chain(self):
        """An early operation reporting less than a later one caps the output."""
        mo = self._create_mo(qty=5000.0)
        self._report(mo, 800.0, self.node_first, self.wc_first)
        self._report(mo, 1000.0, self.node_end, self.wc_end)
        self.assertEqual(self._output_qty(mo), 800.0)

    def test_03_draft_reports_do_not_count(self):
        """Only confirmed reports enter the chain."""
        mo = self._create_mo(qty=5000.0)
        rep = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_end.id,
            'workcenter_id': self.wc_end.id,
            'report_type': 'normal',
            'qty_good': 1000.0,
        })
        self.assertEqual(rep.state, 'draft')
        self.assertEqual(self._output_qty(mo), 0.0)

    def test_04_mixed_units_plus_batch_chain(self):
        """Mixed mode: done units and the batch chain add up."""
        mo = self._create_mo(qty=5000.0, route=self.mixed_route)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=3.0)
        units.write({'state': 'done'})
        self.assertEqual(self._output_qty(mo), 3.0)
        self._report(mo, 1000.0, self.mixed_node_pack, self.wc_end)
        self.assertEqual(self._output_qty(mo), 1003.0)

    def test_05_pass_node_reports_do_not_double_count(self):
        """Reports aggregated from pass logs never enter the chain part."""
        mo = self._create_mo(qty=10.0, route=self.mixed_route)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=4.0)
        units[:2].write({'state': 'done'})
        # A pass-log aggregate report on the sn_pass node mimics the batch
        # wizard converting pass logs into work reports.
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.mixed_node_smt.id,
            'workcenter_id': self.wc_mixed.id,
            'report_type': 'normal',
            'qty_good': 2.0,
            'is_aggregated_from_pass': True,
        }).action_confirm()
        self.assertEqual(self._output_qty(mo), 2.0)

    def test_06_cancelled_report_leaves_chain(self):
        """Cancelling a report releases its contribution to the output."""
        mo = self._create_mo(qty=5000.0)
        rep_first = self._report(mo, 1000.0, self.node_first, self.wc_first)
        rep_end = self._report(mo, 1000.0, self.node_end, self.wc_end)
        self.assertEqual(self._output_qty(mo), 1000.0)
        rep_end.action_cancel()
        self.assertEqual(self._output_qty(mo), 0.0)
        rep_first.action_cancel()
        self.assertEqual(self._output_qty(mo), 0.0)
