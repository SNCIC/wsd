# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, freeze_time, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesInlineRetest(TransactionCase):
    """Requirement: inline_retest_limit controls same-node retests with a single
    counter (0 = disabled, N = N retests on top of the first test). It covers a
    misjudged FAIL re-scanned PASS in place AND a PASS confirmation retest
    (whole-group retest until every unit passes), which is logged as
    is_retest = traceability only, never aggregated into work reports."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wc_uniq = 'IRT' + uuid4().hex[:6].upper()
        cls.pcba_product = cls.env['product.product'].create({
            'name': 'Inline Retest PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'IRT SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-SMT',
        })
        cls.wc_aoi = cls.env['mrp.workcenter'].create({
            'name': 'IRT AOI Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-AOI',
        })
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'IRT DIP Station',
            'wc_type': 'station',
            'station_code': f'{cls.wc_uniq}-ST-DIP',
        })
        cls.defect = cls.env['mes.defect.code'].create({
            'code': 'IRT-01',
            'name': 'Misjudged Solder Bridge',
            'category': 'smt',
        })

        # SMT -> AOI (inline retest enabled, 2 retests allowed) -> DIP ; AOI fail -> REPAIR
        cls.tpl = {}
        for code, name, node_type, wc in [
            ('SMT', 'SMT Placement', 'start', cls.wc_smt),
            ('AOI', 'AOI Inspection', 'inspect', cls.wc_aoi),
            ('REPAIR', 'Repair', 'repair', None),
            ('DIP', 'DIP Wave', 'normal', cls.wc_dip),
        ]:
            cls.tpl[code] = cls.env['mes.operation.template'].create({
                'code': f'{cls.wc_uniq}-{code}',
                'name': name,
                'node_type': node_type,
            })
            if wc:
                wc.write({'operation_template_ids': [fields.Command.link(cls.tpl[code].id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Inline Retest Route',
            'code': f'RT-IRT-{cls.wc_uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl['SMT'].id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.node_aoi = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl['AOI'].id,
            'code': 'AOI',
            'name': 'AOI Inspection',
            'node_type': 'inspect',
            'inline_retest_limit': 2,
        })
        cls.node_repair = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 25,
            'template_id': cls.tpl['REPAIR'].id,
            'code': 'REPAIR',
            'name': 'Repair',
            'node_type': 'repair',
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl['DIP'].id,
            'code': 'DIP',
            'name': 'DIP Wave',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_aoi.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_dip.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_repair.id, 'condition_type': 'fail'},
        ])
        activate_routes(cls.route)

    def _create_mo(self, qty=1.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.pcba_product.id,
            'product_qty': qty,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _new_unit(self, mo, sn):
        return mo.action_generate_mes_units(unit_type='pcba', prefix=sn, qty=1)

    def test_01_inline_fail_then_rescan_pass_recovers_flow(self):
        """A first FAIL at an inline-retest node keeps the unit in progress and
        a PASS re-scan at the same node restores normal routing."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-REC-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        # Misjudged FAIL: stays in_progress, no repair order, node itself allowed again
        self.assertEqual(unit.state, 'in_progress')
        self.assertFalse(res['repair_order_id'])
        self.assertEqual(unit.return_node_id, self.node_aoi)
        self.assertIn(self.node_aoi, unit.allowed_next_node_ids)
        self.assertIn(self.node_repair, unit.allowed_next_node_ids)

        # Re-scan PASS at the same node (beyond the 2-second anti-bounce window)
        with freeze_time(t0 + timedelta(seconds=10)):
            retest = unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertTrue(retest['is_rework'])
        self.assertFalse(retest['is_retest'])
        self.assertEqual(unit.state, 'in_progress')
        self.assertFalse(unit.return_node_id)
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

        # Normal flow continues
        unit.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(unit.state, 'done')

    def test_02_inline_retest_limit_exceeded_goes_repair(self):
        """FAIL scans beyond inline_retest_limit block the unit and create a
        repair order like the classic NG flow. With limit = 2 the first FAIL
        plus two FAIL retests stay in place; the fourth FAIL goes NG."""
        if 'andon_consecutive_ng_limit' in self.wc_aoi._fields:
            # keep the Andon 3-consecutive-NG auto-lock out of the way
            self.wc_aoi.write({'andon_consecutive_ng_limit': 0})
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-LIM-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        res = False
        for step in range(3):
            with freeze_time(t0 + timedelta(seconds=10 * step)):
                res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
            # First fail + two retests still within limit (3 tests, limit = 2)
            self.assertEqual(unit.state, 'in_progress')
            self.assertFalse(res['repair_order_id'])

        with freeze_time(t0 + timedelta(seconds=30)):
            res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        # Fourth fail: retest count 3 exceeds the limit -> classic NG + repair order
        self.assertEqual(unit.state, 'ng')
        self.assertTrue(res['repair_order_id'])
        self.assertNotIn(self.node_aoi, unit.allowed_next_node_ids)
        self.assertEqual(unit.allowed_next_node_ids, self.node_repair)

    def test_03_node_without_inline_retest_keeps_classic_ng_flow(self):
        """Nodes with inline_retest_limit = 0 behave exactly as before: NG +
        repair order on the first FAIL."""
        self.node_aoi.with_context(mes_skip_route_lock=True).write({'inline_retest_limit': 0})
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-OLD-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        self.assertEqual(unit.state, 'ng')
        self.assertTrue(res['repair_order_id'])

    def test_04_fields_default_and_dag_data(self):
        """The limit defaults to disabled and is exposed through DAG data RPC;
        the retired allow_inline_retest key is gone."""
        self.assertEqual(self.node_dip.inline_retest_limit, 0)
        graph = self.route.get_dag_graph_data()
        aoi_data = next(n for n in graph['nodes'] if n['id'] == self.node_aoi.id)
        self.assertEqual(aoi_data['inline_retest_limit'], 2)
        self.assertNotIn('allow_inline_retest', aoi_data)
        # update_dag_node accepts the limit (skip structure lock for the active route)
        self.route.with_context(mes_skip_route_lock=True).update_dag_node(
            self.node_dip.id, {'inline_retest_limit': 5})
        self.assertEqual(self.node_dip.inline_retest_limit, 5)

    def test_05_pass_retest_admitted_at_same_node(self):
        """A PASS confirmation retest at the same node (whole-group retest) is
        admitted, logged as is_retest, and leaves the routing untouched."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-GRP-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            first = unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertFalse(first['is_retest'])
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

        # Group retest: tester re-uploads OK for the unit already PASSed here
        with freeze_time(t0 + timedelta(seconds=10)):
            second = unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertEqual(second['status'], 'ok')
        self.assertTrue(second['is_retest'])
        self.assertTrue(second['is_rework'])
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.current_node_id, self.node_aoi)
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)
        logs = self.env['mes.pass.log'].search([
            ('unit_id', '=', unit.id), ('node_id', '=', self.node_aoi.id)])
        self.assertEqual(len(logs), 2)

        # Normal flow still continues downstream
        unit.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(unit.state, 'done')

    def test_06_pass_retest_excluded_from_work_report(self):
        """Confirmation retest logs are traceability-only: the aggregation marks
        them reported but never puts their qty into a work report."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-RPT-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        with freeze_time(t0 + timedelta(seconds=10)):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')

        retest_log = self.env['mes.pass.log'].search([
            ('unit_id', '=', unit.id), ('node_id', '=', self.node_aoi.id), ('is_retest', '=', True)])
        self.assertTrue(retest_log)

        reports = self.env['mes.work.report'].action_generate_from_pass_logs(
            mo.id, self.node_aoi.id, self.wc_aoi.id,
            t0 - timedelta(minutes=1), t0 + timedelta(minutes=5))
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports.report_type, 'normal')
        self.assertEqual(reports.qty_good, 1.0)
        self.assertTrue(retest_log.reported)
        self.assertFalse(retest_log.work_report_id)

    def test_07_pass_retest_beyond_limit_rejected(self):
        """PASS retests beyond the limit are rejected with a dedicated error."""
        self.node_aoi.with_context(mes_skip_route_lock=True).write({'inline_retest_limit': 1})
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-OVR-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        with freeze_time(t0 + timedelta(seconds=10)):
            # First retest: 1 test done <= limit 1 -> admitted
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        with freeze_time(t0 + timedelta(seconds=20)):
            # Second retest: 2 tests done > limit 1 -> rejected
            with self.assertRaisesRegex(UserError, 'Retest limit reached'):
                unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')

    def test_08_pass_retest_fail_pulls_unit_back(self):
        """A FAIL arriving on a confirmation retest is a real defect: the unit is
        pulled back to the node for rework instead of flowing downstream."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-BAD-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        with freeze_time(t0 + timedelta(seconds=10)):
            res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        self.assertFalse(res['is_retest'])
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.return_node_id, self.node_aoi)
        self.assertIn(self.node_aoi, unit.allowed_next_node_ids)
        self.assertFalse(res['repair_order_id'])

        # Fixed and re-scanned PASS in place: routing recovers toward DIP
        with freeze_time(t0 + timedelta(seconds=20)):
            fixed = unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertEqual(fixed['status'], 'ok')
        self.assertTrue(fixed['is_rework'])
        self.assertFalse(fixed['is_retest'])
        self.assertFalse(unit.return_node_id)
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

    def test_09_sequence_guard_still_blocks_other_cases(self):
        """Retest admission never waters down the anti-skip guard: disabled
        nodes reject same-node re-uploads and earlier nodes stay unreachable."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-SEQ-001')
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        # SMT has inline retest disabled: re-uploading OK there is a sequence error
        with freeze_time(t0 + timedelta(seconds=10)):
            with self.assertRaises(UserError):
                unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        # AOI PASSed and DIP was not processed yet: AOI retest is admitted, DIP is normal
        with freeze_time(t0 + timedelta(seconds=10)):
            unit.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(unit.state, 'done')
        # Unit already finished: further uploads at AOI are blocked as completed
        with freeze_time(t0 + timedelta(seconds=20)):
            with self.assertRaises(UserError):
                unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
