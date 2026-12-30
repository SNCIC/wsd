from odoo import fields
from odoo.tests import TransactionCase

from odoo.addons.mes_core.tests.common import activate_routes


class TestNqiGeneration(TransactionCase):
    """Birth pipeline: enqueue on event, dequeue via the worker.

    Events are written straight onto the lean MES kernel (mes.pass.log,
    mes.unit.component) exactly like the kernel write paths do, so the
    create hooks fire on the hot path under test.
    """

    def setUp(self):
        super().setUp()
        self.wc_asm = self.env['mrp.workcenter'].create({
            'name': 'NQI Gen Assembly Station',
            'wc_type': 'station',
            'station_code': 'NQI-ST-GEN-ASM',
        })
        self.wc_fct = self.env['mrp.workcenter'].create({
            'name': 'NQI Gen Final Test Station',
            'wc_type': 'station',
            'station_code': 'NQI-ST-GEN-FCT',
        })
        self.route = self.env['mes.route'].create({
            'name': 'NQI Gen Route',
            'code': 'NQI-RT-GEN',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        # operation templates carry the station pass rights (master data):
        # one operation, one dedicated station
        self.tpl_asm = self.env['mes.operation.template'].create({
            'code': 'NQI-GEN-ASM', 'name': 'Assembly', 'node_type': 'start',
        })
        self.tpl_fct = self.env['mes.operation.template'].create({
            'code': 'NQI-GEN-FCT', 'name': 'Final Test',
            'node_type': 'inspect',
        })
        self.wc_asm.write({'operation_template_ids': [
            fields.Command.set([self.tpl_asm.id])]})
        self.wc_fct.write({'operation_template_ids': [
            fields.Command.set([self.tpl_fct.id])]})
        node_vals = [
            {
                'route_id': self.route.id,
                'sequence': 10,
                'code': 'ASM',
                'name': 'Assembly',
                'node_type': 'start',
                'template_id': self.tpl_asm.id,
            },
            {
                'route_id': self.route.id,
                'sequence': 20,
                'code': 'FCT',
                'name': 'Final Test',
                'node_type': 'inspect',
                'template_id': self.tpl_fct.id,
            },
        ]
        self.node_asm, self.node_fct = self.env['mes.route.node'].create(
            node_vals)
        self.env['mes.route.edge'].create({
            'route_id': self.route.id,
            'from_node_id': self.node_asm.id,
            'to_node_id': self.node_fct.id,
            'condition_type': 'pass',
        })
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(self.route)

    def _product(self, kind):
        return self.env['product.template'].create({
            'name': 'NQI-T-GEN-%s' % kind,
            'default_code': 'NQI-T-GEN-%s' % kind,
            'nqi_product_kind': kind,
        }).product_variant_id

    def _mo(self, product):
        return self.env['mrp.production'].create({
            'product_id': product.id,
            'product_qty': 10,
            'mes_route_id': self.route.id,
        })

    def _unit(self, mo, sn):
        return self.env['mes.unit'].create({
            'sn': sn,
            'unit_type': 'fg',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [
                fields.Command.set([self.node_asm.id])],
        })

    def _pass(self, unit, node, result='pass', enqueue=True):
        # the station that actually scanned the unit: the node operation's
        # own station (one operation, one station)
        workcenter = self.wc_fct if node == self.node_fct else self.wc_asm
        PassLog = self.env['mes.pass.log']
        if not enqueue:
            PassLog = PassLog.with_context(nqi_skip_birth=True)
        PassLog.create({
            'unit_id': unit.id,
            'mo_id': unit.mo_id.id,
            'node_id': node.id,
            'workcenter_id': workcenter.id,
            'result': result,
            'pass_time': '2026-11-23 10:01:00',
        })

    def _drain(self):
        self.env['sn.wsd.nqi.worker'].run_birth_queue()

    def test_output_pass_births_asset_once(self):
        mo = self._mo(self._product('machine'))
        unit = self._unit(mo, '126110003901')
        # terminal node: the machine completes its route
        self._pass(unit, self.node_fct)
        self._pass(unit, self.node_fct)  # replay: another event, same SN
        self._drain()
        assets = self.env['sn.wsd.nqi.fit.meter.info'].search([
            ('serial_no', '=', '126110003901')])
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets.status, '1')
        self.assertTrue(assets.pass_log_id)
        self.assertEqual(assets.unit_id, unit)

    def test_in_progress_pass_births_no_asset(self):
        mo = self._mo(self._product('machine'))
        unit = self._unit(mo, '126110003905')
        # a non-terminal pass of a machine-kind SN is not an output pass
        self._pass(unit, self.node_asm)
        self._drain()
        self.assertFalse(self.env['sn.wsd.nqi.fit.meter.info'].search([
            ('serial_no', '=', '126110003905')]))

    def test_mounting_rows_follow_product_axis(self):
        mo = self._mo(self._product('board'))
        unit = self._unit(mo, '226110003902')
        self._pass(unit, self.node_asm)
        self._drain()
        board_rows = self.env['sn.wsd.nqi.fit.pcb.mounting'].search([
            ('pcb_code', '=', '226110003902')])
        machine_rows = self.env['sn.wsd.nqi.fit.meter.mounting'].search([
            ('serial_no', '=', '226110003902')])
        self.assertEqual(len(board_rows), 1)
        self.assertEqual(len(machine_rows), 0)
        self.assertEqual(board_rows.device_code, 'NQI-ST-GEN-ASM')
        self.assertEqual(board_rows.para_index, '10')

    def test_mounting_row_reads_the_interlocked_equipment(self):
        equipment = self.env['maintenance.equipment'].create({
            'name': 'NQI Bench',
            'equipment_code': 'NQI-EQ-01',
            'workcenter_id': self.wc_asm.id,
        })
        mo = self._mo(self._product('board'))
        unit = self._unit(mo, '226110003906')
        self._pass(unit, self.node_asm)
        self._drain()
        row = self.env['sn.wsd.nqi.fit.pcb.mounting'].search([
            ('pcb_code', '=', '226110003906')])
        self.assertEqual(row.device_code, 'NQI-EQ-01')
        self.assertEqual(row.operator_code, self.env.user.login)

    def test_binding_births_bridge_row(self):
        machine_mo = self._mo(self._product('machine'))
        board_mo = self._mo(self._product('board'))
        board = self._unit(board_mo, '226110003903')
        machine = self._unit(machine_mo, '126110003903')
        self.env['mes.unit.component'].create({
            'parent_unit_id': machine.id,
            'child_unit_id': board.id,
            'product_id': board.product_id.id,
        })
        self._drain()
        bridges = self.env['sn.wsd.nqi.fit.pcb.serial.bind'].search([
            ('serial_no', '=', '126110003903'),
            ('pcb_code', '=', '226110003903')])
        self.assertEqual(len(bridges), 1)
        self.assertTrue(bridges.component_id)
        # a board assembly is not a keyed component binding
        self.assertFalse(self.env['sn.wsd.nqi.fit.component.bind'].search([
            ('pcb_code', '=', '126110003903')]))

    def test_component_sn_births_component_bind_row(self):
        mo = self._mo(self._product('machine'))
        parent = self._unit(mo, '126110003904')
        component = self._product('board')
        self.env['mes.unit.component'].create({
            'parent_unit_id': parent.id,
            'product_id': component.id,
            'component_sn': 'ESAM-226110003904',
        })
        self._drain()
        rows = self.env['sn.wsd.nqi.fit.component.bind'].search([
            ('pcb_code', '=', '126110003904')])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows.component_id)
        # a keyed component is not a board bridge
        self.assertFalse(self.env['sn.wsd.nqi.fit.pcb.serial.bind'].search([
            ('serial_no', '=', '126110003904')]))
