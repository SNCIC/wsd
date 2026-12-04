# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.tests import TransactionCase, freeze_time, tagged


@tagged('post_install', '-at_install')
class TestMesInlineRetest(TransactionCase):
    """Requirement: misjudged FAIL at a node with allow_inline_retest can be
    re-scanned PASS in place; exceeding inline_retest_limit falls back to the
    classic NG + repair-order flow."""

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

        # SMT -> AOI (inline retest enabled) -> DIP ; AOI fail -> REPAIR
        cls.route = cls.env['mes.route'].create({
            'name': 'Inline Retest Route',
            'code': f'RT-IRT-{cls.wc_uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'workcenter_ids': [fields.Command.set([cls.wc_smt.id])],
        })
        cls.node_aoi = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'AOI',
            'name': 'AOI Inspection',
            'node_type': 'inspect',
            'allow_inline_retest': True,
            'inline_retest_limit': 2,
            'workcenter_ids': [fields.Command.set([cls.wc_aoi.id])],
        })
        cls.node_repair = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 25,
            'code': 'REPAIR',
            'name': 'Repair',
            'node_type': 'repair',
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'code': 'DIP',
            'name': 'DIP Wave',
            'node_type': 'normal',
            'workcenter_ids': [fields.Command.set([cls.wc_dip.id])],
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_aoi.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_dip.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_repair.id, 'condition_type': 'fail'},
        ])
        cls.route.action_activate()

    def _create_mo(self, qty=1.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.pcba_product.id,
            'product_qty': qty,
            'mes_route_id': self.route.id,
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
        self.assertEqual(unit.state, 'in_progress')
        self.assertFalse(unit.return_node_id)
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

        # Normal flow continues
        unit.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(unit.state, 'done')

    def test_02_inline_retest_limit_exceeded_goes_repair(self):
        """Consecutive FAIL scans beyond inline_retest_limit block the unit and
        create a repair order like the classic NG flow."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-LIM-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        with freeze_time(t0):
            res1 = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        self.assertEqual(unit.state, 'in_progress')
        self.assertFalse(res1['repair_order_id'])

        with freeze_time(t0 + timedelta(seconds=10)):
            res2 = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        # Second consecutive fail still within limit (limit = 2)
        self.assertEqual(unit.state, 'in_progress')
        self.assertFalse(res2['repair_order_id'])

        with freeze_time(t0 + timedelta(seconds=20)):
            res3 = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
        # Third consecutive fail exceeds the limit -> classic NG + repair order
        self.assertEqual(unit.state, 'ng')
        self.assertTrue(res3['repair_order_id'])
        self.assertNotIn(self.node_aoi, unit.allowed_next_node_ids)
        self.assertEqual(unit.allowed_next_node_ids, self.node_repair)

    def test_03_node_without_inline_retest_keeps_classic_ng_flow(self):
        """Nodes without allow_inline_retest behave exactly as before: NG +
        repair order on the first FAIL."""
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-OLD-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')

        # DIP has no allow_inline_retest and no fail branch: classic NG + repair order
        res = unit.action_pass(self.node_dip, self.wc_dip, result='fail', defect_code=self.defect)
        self.assertEqual(unit.state, 'ng')
        self.assertTrue(res['repair_order_id'])

    def test_04_unlimited_inline_retest_when_limit_zero(self):
        """inline_retest_limit = 0 means unlimited retests: the unit never gets
        blocked at the node by consecutive fails."""
        self.node_aoi.with_context(mes_skip_route_lock=True).write({'inline_retest_limit': 0})
        if 'andon_consecutive_ng_limit' in self.wc_aoi._fields:
            self.wc_aoi.write({'andon_consecutive_ng_limit': 0})
        mo = self._create_mo(qty=1.0)
        unit = self._new_unit(mo, 'IRT-INF-001')
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        t0 = fields.Datetime.now()
        for i in range(4):
            with freeze_time(t0 + timedelta(seconds=10 * (i + 1))):
                res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect)
            self.assertEqual(unit.state, 'in_progress')
            self.assertFalse(res['repair_order_id'])

        with freeze_time(t0 + timedelta(seconds=60)):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

    def test_05_fields_default_and_dag_data(self):
        """New node fields default correctly and are exposed through DAG data RPC."""
        self.assertFalse(self.node_dip.allow_inline_retest)
        self.assertEqual(self.node_dip.inline_retest_limit, 2)
        graph = self.route.get_dag_graph_data()
        aoi_data = next(n for n in graph['nodes'] if n['id'] == self.node_aoi.id)
        self.assertTrue(aoi_data['allow_inline_retest'])
        self.assertEqual(aoi_data['inline_retest_limit'], 2)
        # update_dag_node accepts the new fields (skip structure lock for the active route)
        self.route.with_context(mes_skip_route_lock=True).update_dag_node(
            self.node_dip.id, {'allow_inline_retest': True, 'inline_retest_limit': 5})
        self.assertTrue(self.node_dip.allow_inline_retest)
        self.assertEqual(self.node_dip.inline_retest_limit, 5)
