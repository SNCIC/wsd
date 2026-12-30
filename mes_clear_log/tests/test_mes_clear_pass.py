# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesClearPass(TransactionCase):
    """mes_clear_log: wiping a unit's execution trace must delete every lock
    data source of _get_executed_node_ids_by_mo (pass logs, test records,
    repair orders incl. their trigger/return nodes, unit current/return node),
    while reported / ERP-synced / held / frozen units stay untouched."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wc_uniq = 'CPL' + uuid4().hex[:6].upper()
        cls.pcba_product = cls.env['product.product'].create({
            'name': 'Clear Log PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'CPL SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-SMT',
        })
        cls.wc_aoi = cls.env['mrp.workcenter'].create({
            'name': 'CPL AOI Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-AOI',
        })
        # operation templates carry the station pass rights (master data);
        # codes are uniq-prefixed so they never collide with the seeded library
        Template = cls.env['mes.operation.template']
        cls.tpl_smt = Template.create({
            'code': f'{cls.wc_uniq}-SMT', 'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.tpl_aoi = Template.create({
            'code': f'{cls.wc_uniq}-AOI', 'name': 'AOI Inspection',
            'node_type': 'inspect',
        })
        cls.tpl_repair = Template.create({
            'code': f'{cls.wc_uniq}-REPAIR', 'name': 'Repair',
            'node_type': 'repair',
        })
        cls.tpl_dip = Template.create({
            'code': f'{cls.wc_uniq}-DIP', 'name': 'DIP Wave',
            'node_type': 'normal',
        })
        cls.wc_smt.write({'operation_template_ids': [
            fields.Command.set([cls.tpl_smt.id])]})
        cls.wc_aoi.write({'operation_template_ids': [
            fields.Command.set([cls.tpl_aoi.id])]})
        cls.defect = cls.env['mes.defect.code'].create({
            'code': f'{cls.wc_uniq}-01',
            'name': 'Clear Log Defect',
            'category': 'smt',
        })

        # SMT -> AOI -> DIP ; AOI fail -> REPAIR
        cls.route = cls.env['mes.route'].create({
            'name': 'Clear Log Route',
            'code': f'RT-CPL-{cls.wc_uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'template_id': cls.tpl_smt.id,
        })
        cls.node_aoi = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'AOI',
            'name': 'AOI Inspection',
            'node_type': 'inspect',
            'max_rework_count': 3,
            'template_id': cls.tpl_aoi.id,
        })
        cls.node_repair = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 25,
            'code': 'REPAIR',
            'name': 'Repair',
            'node_type': 'repair',
            'template_id': cls.tpl_repair.id,
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'code': 'DIP',
            'name': 'DIP Wave',
            'node_type': 'normal',
            'template_id': cls.tpl_dip.id,
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_aoi.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_dip.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_repair.id, 'condition_type': 'fail'},
        ])
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(cls.route)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _create_mo(self, qty=1.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.pcba_product.id,
            'product_qty': qty,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()
        return mo

    def _fork_mo_route(self, mo):
        """Fork the standard route into an MO-private override so node locking
        is driven by execution records (is_mo_override path)."""
        mo.action_customize_mes_route()
        nodes = mo.mes_route_id.node_ids
        return (
            nodes.filtered(lambda n: n.code == 'SMT'),
            nodes.filtered(lambda n: n.code == 'AOI'),
        )

    def _new_unit(self, mo, sn):
        return mo.action_generate_mes_units(unit_type='pcba', prefix=sn, qty=1)

    def _pass_with_test_items(self, unit, node, workcenter):
        return unit.action_pass(
            node,
            workcenter,
            result='pass',
            test_items=[{
                'code': 'V5V',
                'name': '5V Rail Voltage',
                'standard_val': 5.0,
                'lower': 4.8,
                'upper': 5.2,
                'value': 5.01,
                'uom': 'V',
                'result': 'pass',
            }],
            equipment_code=f'{self.wc_uniq}-ICT-01',
            channel_no='1',
        )

    def _node_is_locked(self, node):
        node.invalidate_recordset(['is_locked'])
        return node.is_locked

    def _counts_for(self, units):
        return {
            'pass_log': self.env['mes.pass.log'].search_count([('unit_id', 'in', units.ids)]),
            'test_record': self.env['mes.test.record'].search_count([('unit_id', 'in', units.ids)]),
            'test_item': self.env['mes.test.item'].search_count([
                ('test_record_id.unit_id', 'in', units.ids)]),
            'repair': self.env['mes.repair.order'].search_count([('unit_id', 'in', units.ids)]),
        }

    # ------------------------------------------------------------------
    # tests
    # ------------------------------------------------------------------

    def test_01_clear_ok_and_ng_units(self):
        """A PASS unit (with test record) and an NG unit (with repair order)
        are both fully wiped: pass logs, test records, test items, repair
        orders, node pointers; state reset to new."""
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit_ok = self._new_unit(mo, 'CPL-OK')
        unit_ng = self._new_unit(mo, 'CPL-NG')

        self._pass_with_test_items(unit_ok, node_smt, self.wc_smt)
        self._pass_with_test_items(unit_ng, node_smt, self.wc_smt)
        res_ng = unit_ng.action_pass(node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        self.assertTrue(res_ng['repair_order_id'])
        self.assertEqual(unit_ng.state, 'ng')
        self.assertEqual(unit_ng.return_node_id, node_aoi)

        result = (unit_ok + unit_ng).action_clear_pass_records()
        self.assertCountEqual(result['cleared'], [unit_ok.sn, unit_ng.sn])
        self.assertFalse(result['skipped'])

        self.assertEqual(self._counts_for(unit_ok + unit_ng), {
            'pass_log': 0, 'test_record': 0, 'test_item': 0, 'repair': 0,
        })
        for unit in (unit_ok, unit_ng):
            self.assertEqual(unit.state, 'new')
            self.assertFalse(unit.current_node_id)
            self.assertFalse(unit.return_node_id)
        # repair_count is deliberately preserved
        self.assertEqual(unit_ng.repair_count, 0)

    def test_02_repair_return_node_lock_regression(self):
        """Pit #1/#2 regression: after a repair-order round trip the node stays
        locked through unit.return_node_id + repair order trigger/return nodes
        + test records; a full clear unlocks it and inline_retest_limit becomes
        writable again without mes_skip_route_lock."""
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit = self._new_unit(mo, 'CPL-REG')

        self._pass_with_test_items(unit, node_smt, self.wc_smt)
        res = unit.action_pass(node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        self.assertTrue(res['repair_order_id'])
        repair = self.env['mes.repair.order'].browse(res['repair_order_id'])
        self.assertTrue(unit.return_node_id)

        self.assertTrue(self._node_is_locked(node_aoi))

        # repair round trip: the unit is routed back to the AOI return node
        repair.action_start_repair()
        repair.action_complete_repair()
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.repair_count, 1)
        self.assertTrue(self._node_is_locked(node_aoi))

        unit.action_clear_pass_records()
        self.assertEqual(self._counts_for(unit)['repair'], 0)
        self.assertFalse(unit.return_node_id)
        self.assertFalse(unit.current_node_id)
        self.assertEqual(unit.repair_count, 1)

        self.assertFalse(self._node_is_locked(node_aoi))
        node_aoi.write({'inline_retest_limit': 15})
        self.assertEqual(node_aoi.inline_retest_limit, 15)

    def test_03_partial_clear_keeps_node_locked(self):
        """Clearing only one of two units that passed a node leaves the node
        execution-locked (the other unit's current_node_id still references
        it): the operation identity stays frozen while configuration items
        (retest limit, piece rate, ...) remain writable (lock releases the
        structure, keeps the identity)."""
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit1 = self._new_unit(mo, 'CPL-P1')
        unit2 = self._new_unit(mo, 'CPL-P2')
        unit1.action_pass(node_smt, self.wc_smt, result='pass')
        unit2.action_pass(node_smt, self.wc_smt, result='pass')

        self.assertTrue(self._node_is_locked(node_smt))

        result = unit1.action_clear_pass_records()
        self.assertEqual(result['cleared'], [unit1.sn])
        self.assertTrue(self._node_is_locked(node_smt))
        # execution lock freezes the operation identity only: swapping the
        # template of a node with execution records is refused, while the
        # inline retest limit stays a writable configuration item
        other_tpl = self.env['mes.operation.template'].create({
            'code': f'{self.wc_uniq}-SMT-B', 'name': 'SMT Placement B',
            'node_type': 'start',
        })
        with self.assertRaises(UserError):
            node_smt.write({'template_id': other_tpl.id})
        node_smt.write({'inline_retest_limit': 15})
        self.assertEqual(node_smt.inline_retest_limit, 15)

        # after the second unit is cleared too, the node finally unlocks
        unit2.action_clear_pass_records()
        self.assertFalse(self._node_is_locked(node_smt))

    def test_04_guards(self):
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit = self._new_unit(mo, 'CPL-GRD')
        self._pass_with_test_items(unit, node_smt, self.wc_smt)

        # no active MO (cancelled order)
        self.assertEqual(mo.state, 'confirmed')
        mo.write({'state': 'cancel'})
        with self.assertRaisesRegex(UserError, 'No active manufacturing order'):
            unit.action_clear_pass_records()
        mo.write({'state': 'confirmed'})

        # already synced to ERP
        unit.write({'synced_to_erp': True})
        with self.assertRaisesRegex(UserError, 'synced to ERP'):
            unit.action_clear_pass_records()
        unit.write({'synced_to_erp': False})

        # pass log already reported on a work report
        unit.pass_log_ids.write({'reported': True})
        with self.assertRaisesRegex(UserError, 'work report'):
            unit.action_clear_pass_records()
        unit.pass_log_ids.write({'reported': False})

        # frozen
        unit.write({'is_frozen': True})
        with self.assertRaisesRegex(UserError, 'Frozen or on quality hold'):
            unit.action_clear_pass_records()
        unit.write({'is_frozen': False})

        # quality hold
        unit.write({'state': 'hold'})
        with self.assertRaisesRegex(UserError, 'Frozen or on quality hold'):
            unit.action_clear_pass_records()
        unit.write({'state': 'in_progress'})

        # non-manager user is rejected outright
        operator = self.env['res.users'].create({
            'name': 'CPL Operator',
            'login': 'cpl_operator',
            'email': 'cpl.operator@example.com',
        })
        with self.assertRaisesRegex(UserError, 'Only MES Managers'):
            (unit).with_user(operator).action_clear_pass_records()

        # all units blocked -> whole call raises (nothing deleted)
        unit.write({'state': 'hold'})
        with self.assertRaises(UserError):
            unit.action_clear_pass_records()
        self.assertEqual(self._counts_for(unit)['pass_log'], 1)

        # partial (unit still on hold): one clean + one blocked -> only the
        # clean one is cleared
        unit_ok = self._new_unit(mo, 'CPL-GRD-OK')
        result = (unit + unit_ok).action_clear_pass_records()
        self.assertEqual(result['cleared'], [unit_ok.sn])
        self.assertEqual(len(result['skipped']), 1)
        self.assertEqual(result['skipped'][0]['sn'], unit.sn)
        self.assertEqual(self._counts_for(unit)['pass_log'], 1)
        self.assertEqual(self._counts_for(unit_ok)['pass_log'], 0)

    def test_05_pda_preview_clear(self):
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit = self._new_unit(mo, 'CPL-PRE')
        self._pass_with_test_items(unit, node_smt, self.wc_smt)
        unit.action_pass(node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)

        preview = self.env['mes.unit'].pda_preview_clear(unit.sn)
        self.assertTrue(preview['found'])
        self.assertEqual(preview['sn'], unit.sn)
        self.assertEqual(preview['state'], 'ng')
        self.assertEqual(preview['mo_name'], mo.name)
        self.assertEqual(preview['mo_state'], mo.state)
        self.assertEqual(preview['counts'], {'repair': 1, 'test_record': 1, 'pass_log': 2})
        self.assertFalse(preview['blocked_reason'])
        # read-only: nothing was deleted by the preview
        self.assertEqual(self._counts_for(unit)['pass_log'], 2)

        # blocked units report the reason
        unit.write({'synced_to_erp': True})
        preview = self.env['mes.unit'].pda_preview_clear(unit.sn)
        self.assertTrue(preview['found'])
        self.assertTrue(preview['blocked_reason'])
        unit.write({'synced_to_erp': False})

        # unknown SN
        preview = self.env['mes.unit'].pda_preview_clear('CPL-DOES-NOT-EXIST')
        self.assertFalse(preview['found'])
        self.assertTrue(preview['blocked_reason'])

    def test_06_audit_log(self):
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit = self._new_unit(mo, 'CPL-AUD')
        self._pass_with_test_items(unit, node_smt, self.wc_smt)
        unit.action_pass(node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)

        unit.action_clear_pass_records()

        logs = self.env['mes.clear.log'].search([('mo_id', '=', mo.id)])
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log.sn_snapshot, unit.sn)
        self.assertEqual(log.user_id, self.env.user)
        self.assertEqual(log.company_id, unit.company_id)
        self.assertEqual(log.unit_count, 1)
        self.assertEqual(log.pass_log_count, 2)
        self.assertEqual(log.test_record_count, 1)
        self.assertEqual(log.repair_order_count, 1)

        # a blocked unit never produces an audit row
        blocked = self._new_unit(mo, 'CPL-AUD-BLK')
        blocked.write({'state': 'hold'})
        with self.assertRaises(UserError):
            blocked.action_clear_pass_records()
        self.assertEqual(self.env['mes.clear.log'].search_count([('mo_id', '=', mo.id)]), 1)

    def test_07_in_progress_unit_clearable(self):
        """A unit that only passed its first station (in_progress, no verdict
        beyond it) can be cleared as well."""
        mo = self._create_mo()
        node_smt, node_aoi = self._fork_mo_route(mo)
        unit = self._new_unit(mo, 'CPL-PRG')
        unit.action_pass(node_smt, self.wc_smt, result='pass')
        self.assertEqual(unit.state, 'in_progress')

        preview = self.env['mes.unit'].pda_preview_clear(unit.sn)
        self.assertFalse(preview['blocked_reason'])

        result = unit.action_clear_pass_records()
        self.assertEqual(result['cleared'], [unit.sn])
        self.assertEqual(unit.state, 'new')
        self.assertFalse(unit.current_node_id)
        self.assertFalse(unit.return_node_id)
        self.assertEqual(self._counts_for(unit)['pass_log'], 0)
