# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, freeze_time, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesCore(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        # unique station code prefix so tests never collide with seeded demo workcenters
        cls.wc_uniq = 'T' + uuid4().hex[:6].upper()
        # Odoo 20 storable product uses type='consu' + is_storable=True
        cls.component_product = cls.env['product.product'].create({
            'name': '0603 100nF Capacitor',
            'type': 'consu',
            'is_storable': True,
        })
        cls.pcba_product = cls.env['product.product'].create({
            'name': 'Smart Meter Main PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.component_product.id,
                    'product_qty': 2.0,
                }),
            ],
        })

        # Workcenter hierarchy: Workshop -> Line -> Stations
        cls.workshop = cls.env['mrp.workcenter'].create({
            'name': 'Electronics Workshop 1',
            'wc_type': 'workshop',
            'station_code': f'{cls.wc_uniq}-WS-01',
        })
        cls.smt_line = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line 1',
            'wc_type': 'line',
            'parent_id': cls.workshop.id,
            'station_code': f'{cls.wc_uniq}-LINE-SMT-01',
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'SMT Station 1',
            'wc_type': 'station',
            'parent_id': cls.smt_line.id,
            'station_code': f'{cls.wc_uniq}-ST-SMT-01',
        })
        cls.wc_aoi = cls.env['mrp.workcenter'].create({
            'name': 'AOI Station 1',
            'wc_type': 'station',
            'parent_id': cls.smt_line.id,
            'station_code': f'{cls.wc_uniq}-ST-AOI-01',
        })
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'DIP Station 1',
            'wc_type': 'station',
            'parent_id': cls.workshop.id,
            'station_code': f'{cls.wc_uniq}-ST-DIP-01',
        })
        cls.wc_fct = cls.env['mrp.workcenter'].create({
            'name': 'FCT Station 1',
            'wc_type': 'station',
            'parent_id': cls.workshop.id,
            'station_code': f'{cls.wc_uniq}-ST-FCT-01',
        })

        cls.defect_solder = cls.env['mes.defect.code'].create({
            'code': 'SMT-01',
            'name': 'Cold Solder Joint',
            'category': 'smt',
        })

        # Operation templates carry the station pass rights: every route node
        # runs one template, and a station may pass a node when the node's
        # template is configured on the work center (master data). Codes are
        # uniq-prefixed so they never collide with the seeded template library.
        cls.tpl = {}
        for code, name, node_type in [
            ('SMT', 'SMT Placement', 'start'),
            ('AOI', 'AOI Inspection', 'inspect'),
            ('REPAIR', 'SMT Repair', 'repair'),
            ('DIP', 'DIP Split & Wave', 'normal'),
            ('FCT', 'FCT Functional Test', 'inspect'),
        ]:
            cls.tpl[code] = cls.env['mes.operation.template'].create({
                'code': f'{cls.wc_uniq}-{code}',
                'name': name,
                'node_type': node_type,
            })
        cls.wc_smt.write({'operation_template_ids': [fields.Command.link(cls.tpl['SMT'].id)]})
        cls.wc_aoi.write({'operation_template_ids': [fields.Command.link(cls.tpl['AOI'].id)]})
        cls.wc_dip.write({'operation_template_ids': [fields.Command.link(cls.tpl['DIP'].id)]})
        cls.wc_fct.write({'operation_template_ids': [fields.Command.link(cls.tpl['FCT'].id)]})

        # Standard PCBA DAG Route: SMT -> AOI -> DIP -> FCT (AOI fail -> REPAIR)
        cls.route = cls.env['mes.route'].create({
            'name': 'PCBA Standard Route',
            'code': 'RT-PCBA-01',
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
            'max_rework_count': 3,
        })
        cls.node_repair = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 25,
            'template_id': cls.tpl['REPAIR'].id,
            'code': 'REPAIR',
            'name': 'SMT Repair',
            'node_type': 'repair',
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl['DIP'].id,
            'code': 'DIP',
            'name': 'DIP Split & Wave',
            'node_type': 'normal',
            'is_panel_split': True,
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 40,
            'template_id': cls.tpl['FCT'].id,
            'code': 'FCT',
            'name': 'FCT Functional Test',
            'node_type': 'inspect',
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_aoi.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_dip.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_aoi.id, 'to_node_id': cls.node_repair.id, 'condition_type': 'fail'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_dip.id, 'to_node_id': cls.node_fct.id, 'condition_type': 'pass'},
        ])
        activate_routes(cls.route)

    def _create_operation_template(self, code, name, node_type='normal', **kw):
        """Operation template for a test-local route node (uniq-prefixed code
        so it never collides with the seeded template library)."""
        vals = {'code': f'{self.wc_uniq}-{code}', 'name': name, 'node_type': node_type}
        vals.update(kw)
        return self.env['mes.operation.template'].create(vals)

    def _create_mo(self, qty=2.0, route=None):
        mo = self.env['mrp.production'].create({
            'product_id': self.pcba_product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': (route or self.route).id,
        })
        mo.action_confirm()
        return mo

    def test_01_normal_pass_and_panel_split(self):
        mo = self._create_mo(qty=2.0)
        panel = self.env['mes.unit'].create({
            'sn': 'PNL-0001',
            'unit_type': 'panel',
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_smt.id])],
        })
        child_ok = self.env['mes.unit'].create({
            'sn': 'PCBA-0001-A',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_smt.id])],
        })
        child_xout = self.env['mes.unit'].create({
            'sn': 'PCBA-0001-B',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'is_xout': True,
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_smt.id])],
        })

        # Pass panel through SMT -> AOI -> DIP (split)
        res_smt = panel.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res_smt['panel_children_count'], 1)
        self.assertEqual(child_ok.current_node_id, self.node_smt)
        self.assertEqual(child_ok.allowed_next_node_ids, self.node_aoi)
        self.assertFalse(child_xout.current_node_id)

        # Anti-bounce duplicate scan within 2 seconds
        dup = child_ok.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(dup['status'], 'duplicate')

        panel.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        panel.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(panel.state, 'done')
        self.assertEqual(child_ok.allowed_next_node_ids, self.node_fct)

        # Child passes FCT individually and finishes
        child_ok.action_pass(self.node_fct, self.wc_fct, result='pass')
        self.assertEqual(child_ok.state, 'done')
        self.assertFalse(child_ok.allowed_next_node_ids)

    def test_02_skip_step_blocked(self):
        mo = self._create_mo(qty=1.0)
        unit = mo.action_generate_mes_units(unit_type='pcba', qty=1)
        # Try skipping SMT and scanning AOI directly
        with self.assertRaises(UserError):
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')

        # MO mismatch on workcenter blocks scan
        other_mo = self._create_mo(qty=1.0)
        self.wc_smt.current_mo_id = other_mo
        with self.assertRaises(UserError):
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.wc_smt.current_mo_id = False

    def test_03_ng_repair_return_and_max_rework(self):
        mo = self._create_mo(qty=1.0)
        unit = mo.action_generate_mes_units(unit_type='pcba', qty=1)
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        # Fail at AOI -> unit becomes NG, repair order created
        res = unit.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect_solder)
        self.assertEqual(unit.state, 'ng')
        self.assertTrue(res['repair_order_id'])

        # Downstream DIP scan must be blocked
        with self.assertRaises(UserError):
            unit.action_pass(self.node_dip, self.wc_dip, result='pass')

        # Repair order #1 -> completes -> returns to AOI
        repair1 = self.env['mes.repair.order'].browse(res['repair_order_id'])
        repair1.action_start_repair()
        self.assertEqual(unit.state, 'in_repair')
        repair1.action_complete_repair()
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.repair_count, 1)
        self.assertEqual(unit.allowed_next_node_ids, self.node_aoi)

        # Re-test PASS at AOI -> marked as rework
        with freeze_time(fields.Datetime.now() + timedelta(seconds=10)):
            retest_res = unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertTrue(retest_res['is_rework'])
        self.assertEqual(unit.allowed_next_node_ids, self.node_dip)

        # Verify max_rework_count (3) enforcement on a second unit
        unit2 = mo.action_generate_mes_units(unit_type='pcba', qty=1)
        unit2.action_pass(self.node_smt, self.wc_smt, result='pass')
        unit2.repair_count = 2
        res2 = unit2.action_pass(self.node_aoi, self.wc_aoi, result='fail', defect_code=self.defect_solder)
        repair_limit = self.env['mes.repair.order'].browse(res2['repair_order_id'])
        with self.assertRaises(UserError):
            repair_limit.action_complete_repair()
        repair_limit.action_scrap()
        self.assertEqual(unit2.state, 'scrapped')

    def test_04_mixed_route_waterline_gate(self):
        # Mixed route: Node A (sn_pass) -> Node B (batch_report, quota_check) -> Node C (sn_pass)
        mixed_route = self.env['mes.route'].create({
            'name': 'Mixed Sn-Batch-Sn Route',
            'code': 'RT-MIXED-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        tpl_a = self._create_operation_template('NA', 'Node A SN', 'start')
        tpl_b = self._create_operation_template('NB', 'Node B Batch Glue')
        tpl_c = self._create_operation_template('NC', 'Node C Final SN', 'inspect')
        node_a = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 10,
            'template_id': tpl_a.id,
            'code': 'NA',
            'name': 'Node A SN',
            'node_type': 'start',
            'track_mode': 'sn_pass',
        })
        node_b = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 20,
            'template_id': tpl_b.id,
            'code': 'NB',
            'name': 'Node B Batch Glue',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'gate_policy': 'quota_check',
        })
        node_c = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 30,
            'template_id': tpl_c.id,
            'code': 'NC',
            'name': 'Node C Final SN',
            'node_type': 'inspect',
            'track_mode': 'sn_pass',
        })
        self.env['mes.route.edge'].create([
            {'route_id': mixed_route.id, 'from_node_id': node_a.id, 'to_node_id': node_b.id, 'condition_type': 'pass'},
            {'route_id': mixed_route.id, 'from_node_id': node_b.id, 'to_node_id': node_c.id, 'condition_type': 'pass'},
        ])
        activate_routes(mixed_route)

        mo = self._create_mo(qty=2.0, route=mixed_route)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        u1, u2 = units[0], units[1]

        # Pass Node A: engine penetrates Node B and sets allowed_next_node_ids = Node C
        u1.action_pass(node_a, self.wc_smt, result='pass')
        u2.action_pass(node_a, self.wc_smt, result='pass')
        self.assertEqual(u1.allowed_next_node_ids, node_c)

        # Scanning u1 at Node C before Node B batch report must fail waterline check
        with self.assertRaises(UserError):
            u1.action_pass(node_c, self.wc_fct, result='pass')

        # Confirm normal batch report on Node B: 1 good, 1 NG -> waterline = 1
        rep_norm = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node_b.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'normal',
            'qty_good': 1.0,
            'qty_ng': 1.0,
        })
        rep_norm.action_confirm()

        # Now u1 passes Node C, but u2 is still blocked (waterline=1 < 2)
        u1.action_pass(node_c, self.wc_fct, result='pass')
        self.assertEqual(u1.state, 'done')
        with self.assertRaises(UserError):
            u2.action_pass(node_c, self.wc_fct, result='pass')

        # Rework report on Node B recovers the 1 NG -> waterline = 2 -> u2 passes!
        rep_rework = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node_b.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'rework',
            'origin_report_id': rep_norm.id,
            'qty_good': 1.0,
        })
        rep_rework.action_confirm()
        u2.action_pass(node_c, self.wc_fct, result='pass')
        self.assertEqual(u2.state, 'done')

    def test_05_rework_report_anti_overreport_and_oee(self):
        mo = self._create_mo(qty=10.0)
        t0 = datetime(2026, 11, 27, 8, 0, 0)
        t1 = datetime(2026, 11, 27, 10, 0, 0)  # 2 hours = 120 min

        rep_normal = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_dip.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'normal',
            'start_time': t0,
            'end_time': t1,
            'qty_good': 8.0,
            'qty_ng': 2.0,
        })
        rep_normal.action_confirm()
        self.assertAlmostEqual(rep_normal.oee_quality, 80.0, places=2)

        # Rework report exceeding pending NG pool (2) must raise UserError
        rep_bad = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_dip.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'rework',
            'qty_good': 2.0,
            'qty_scrap': 1.0,
        })
        with self.assertRaises(UserError):
            rep_bad.action_confirm()

        # Valid rework report (1 good + 1 scrap = 2 <= 2) succeeds
        rep_bad.write({'qty_good': 1.0, 'qty_scrap': 1.0})
        rep_bad.action_confirm()
        self.assertEqual(rep_bad.state, 'confirmed')
        self.assertEqual(
            self.env['mes.work.report']._get_pending_ng_qty(mo, self.node_dip),
            0.0,
        )

    def test_06_test_records_aging_and_three_code_packing(self):
        fg_route = self.env['mes.route'].create({
            'name': 'FG Aging & Pack Route',
            'code': 'RT-FG-01',
            'version': '1.0',
        })
        tpl_aging = self._create_operation_template('AGING', 'Aging Chamber', 'start')
        tpl_pack = self._create_operation_template('PACK', 'Packing Station', 'pack')
        node_aging = self.env['mes.route.node'].create({
            'route_id': fg_route.id,
            'sequence': 10,
            'template_id': tpl_aging.id,
            'code': 'AGING',
            'name': 'Aging Chamber',
            'node_type': 'start',
            'min_stay_minutes': 60,
        })
        node_pack = self.env['mes.route.node'].create({
            'route_id': fg_route.id,
            'sequence': 20,
            'template_id': tpl_pack.id,
            'code': 'PACK',
            'name': 'Packing Station',
            'node_type': 'pack',
        })
        self.env['mes.route.edge'].create({
            'route_id': fg_route.id,
            'from_node_id': node_aging.id,
            'to_node_id': node_pack.id,
            'condition_type': 'pass',
        })
        activate_routes(fg_route)

        mo = self._create_mo(qty=2.0, route=fg_route)
        u1, u2 = mo.action_generate_mes_units(unit_type='fg', qty=2)

        t_start = datetime(2026, 11, 27, 9, 0, 0)
        with freeze_time(t_start):
            res_in = u1.action_pass(node_aging, self.wc_fct, aging_action='check_in')
            self.assertEqual(res_in['status'], 'checked_in')

        # Check-out after only 30 min -> blocked
        with freeze_time(t_start + timedelta(minutes=30)):
            with self.assertRaises(UserError):
                u1.action_pass(node_aging, self.wc_fct, result='pass', aging_action='check_out')

        # Check-out after 65 min with structured test items -> passes
        with freeze_time(t_start + timedelta(minutes=65)):
            res_out = u1.action_pass(
                node_aging,
                self.wc_fct,
                result='pass',
                aging_action='check_out',
                equipment_code='AGING-A1',
                channel_no='CH-12',
                test_items=[
                    {'code': 'ERR_1.0', 'name': '1.0Ib Error', 'lower': -0.5, 'upper': 0.5, 'value': 0.12, 'uom': '%', 'result': 'pass'},
                ],
            )
        self.assertTrue(res_out['test_record_id'])
        test_rec = self.env['mes.test.record'].browse(res_out['test_record_id'])
        self.assertEqual(test_rec.channel_no, 'CH-12')
        self.assertEqual(len(test_rec.item_ids), 1)

        # 3-code packing: internal SN <-> external nameplate SN <-> box code
        box = self.env['mes.package'].create({
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'capacity': 1,
        })
        box.action_bind_unit(u1, external_sn='NAMEPLATE-2026-0001')
        self.assertEqual(u1.external_sn, 'NAMEPLATE-2026-0001')
        self.assertEqual(u1.package_id, box)
        self.assertEqual(box.state, 'sealed')

        # Duplicate external_sn on another box must be rejected
        box2 = self.env['mes.package'].create({
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'capacity': 5,
        })
        with self.assertRaises(UserError):
            box2.action_bind_unit(u2, external_sn='NAMEPLATE-2026-0001')

    def test_07_full_route_pass_leaves_mo_confirmed(self):
        mo = self._create_mo(qty=2.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=2)

        # Complete both units across the full MES route (zero ERP inventory lock during pass)
        for unit in units:
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')
            unit.action_pass(self.node_aoi, self.wc_aoi, result='pass')
            unit.action_pass(self.node_dip, self.wc_dip, result='pass')
            unit.action_pass(self.node_fct, self.wc_fct, result='pass')
            self.assertEqual(unit.state, 'done')
            self.assertFalse(unit.synced_to_erp)

        # ERP MO is still confirmed (ERP posting is a separate manual receipt now)
        self.assertEqual(mo.state, 'confirmed')

    def test_08_dag_visual_designer_rpcs(self):
        route = self.env['mes.route'].create({
            'name': 'Visual Drag Route',
            'code': 'RT-VISUAL-01',
            'version': '1.0',
        })
        # DAG nodes always come from the operation-template library: identity
        # derives from the template, the client only positions the node.
        tpl_start = self._create_operation_template('V-START', 'SMT Print', 'start')
        tpl_test = self._create_operation_template('V-TEST', 'AOI Test', 'inspect')
        res1 = route.create_dag_node({
            'template_id': tpl_start.id,
            'pos_x': 80,
            'pos_y': 100,
        })
        res2 = route.create_dag_node({
            'template_id': tpl_test.id,
            'pos_x': 360,
            'pos_y': 100,
        })
        edge_res = route.create_dag_edge({
            'from_node_id': res1['node_id'],
            'to_node_id': res2['node_id'],
            'condition_type': 'pass',
        })
        self.assertEqual(len(edge_res['graph']['nodes']), 2)
        self.assertEqual(len(edge_res['graph']['edges']), 1)

        route.save_dag_positions({str(res2['node_id']): {'pos_x': 420.0, 'pos_y': 180.0}})
        node2 = self.env['mes.route.node'].browse(res2['node_id'])
        self.assertEqual(node2.pos_x, 420.0)
        self.assertEqual(node2.pos_y, 180.0)

        updated = route.update_dag_edge(edge_res['edge_id'], {'condition_type': 'sample', 'sample_rate': 25})
        self.assertEqual(updated['edges'][0]['sample_rate'], 25)

        layout = route.action_auto_layout_dag()
        self.assertEqual(len(layout['nodes']), 2)

        after_del = route.delete_dag_edge(edge_res['edge_id'])
        self.assertEqual(len(after_del['edges']), 0)
        after_node_del = route.delete_dag_node(res2['node_id'])
        self.assertEqual(len(after_node_del['nodes']), 1)

    def test_10_operation_template_library(self):
        # the burn-in operation gets its own station (one station, one
        # operation): FCT Station 1 already runs the FCT template
        wc_burnin = self.env['mrp.workcenter'].create({
            'name': 'Burn-In Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-BURN-01',
        })
        tpl = self.env['mes.operation.template'].create({
            'code': 'TPL-BURN-IN',
            'name': 'Burn-In Chamber',
            'category': 'test',
            'node_type': 'inspect',
            'track_mode': 'sn_pass',
            'min_stay_minutes': 180,
            'max_rework_count': 2,
            'workcenter_ids': [fields.Command.set([wc_burnin.id])],
        })
        route = self.env['mes.route'].create({
            'name': 'Template Test Route',
            'code': 'RT-TPL-01',
            'version': '1.0',
        })
        graph = route.get_dag_graph_data()
        self.assertTrue(any(t['id'] == tpl.id for t in graph['operation_templates']))

        # Drag template once -> exact template code and defaults copied
        r1 = route.create_dag_node({'template_id': tpl.id, 'pos_x': 100, 'pos_y': 100})
        n1 = self.env['mes.route.node'].browse(r1['node_id'])
        self.assertEqual(n1.template_id, tpl)
        self.assertEqual(n1.code, 'TPL-BURN-IN')
        self.assertEqual(n1.min_stay_minutes, 180)
        # Station rights are work-center master data: the node-level work
        # center list stays empty (Kingdee accounting data only)
        self.assertFalse(n1.workcenter_ids)
        self.assertIn(tpl, wc_burnin.operation_template_ids)

        # Drag same template a second time -> auto-suffixed code avoids uniqueness clash
        r2 = route.create_dag_node({'template_id': tpl.id, 'pos_x': 360, 'pos_y': 100})
        n2 = self.env['mes.route.node'].browse(r2['node_id'])
        self.assertEqual(n2.code, 'TPL-BURN-IN-2')

    def test_10_standard_route_locking_and_new_version(self):
        # Active standard route is structure-locked: cannot add/edit/delete nodes or edges
        self.assertTrue(self.route.is_structure_locked)
        self.assertTrue(self.node_smt.is_locked)
        tpl_extra = self._create_operation_template('EXTRA', 'Extra Op')
        with self.assertRaises(UserError):
            self.route.create_dag_node({'template_id': tpl_extra.id})
        with self.assertRaises(UserError):
            self.node_smt.write({'name': 'Mutated SMT'})
        with self.assertRaises(UserError):
            self.node_fct.unlink()
        edge_smt_aoi = self.route.edge_ids.filtered(
            lambda e: e.from_node_id == self.node_smt and e.to_node_id == self.node_aoi
        )[:1]
        with self.assertRaises(UserError):
            edge_smt_aoi.write({'priority': 99})
        with self.assertRaises(UserError):
            edge_smt_aoi.unlink()

        # Pure canvas position drag is still allowed on locked routes
        self.route.save_dag_positions({str(self.node_smt.id): {'pos_x': 123.0, 'pos_y': 45.0}})
        self.assertEqual(self.node_smt.pos_x, 123.0)

        # Referenced standard route cannot be reset to draft
        mo = self._create_mo(qty=5.0)
        self.assertEqual(mo.mes_route_id, self.route)
        with self.assertRaises(UserError):
            self.route.action_set_draft()

        # New Version clones nodes & remaps edges into draft v2.0 without affecting v1.0 / MO
        action = self.route.action_create_new_version()
        v2 = self.env['mes.route'].browse(action['res_id'])
        self.assertEqual(v2.code, self.route.code)
        self.assertEqual(v2.version, '2.0')
        self.assertEqual(v2.state, 'draft')
        self.assertEqual(v2.source_route_id, self.route)
        self.assertFalse(v2.is_mo_override)
        self.assertFalse(v2.is_structure_locked)
        self.assertEqual(len(v2.node_ids), len(self.route.node_ids))
        self.assertEqual(len(v2.edge_ids), len(self.route.edge_ids))
        # Every edge on v2 points exclusively to v2's own cloned nodes
        self.assertTrue(all(e.from_node_id.route_id == v2 and e.to_node_id.route_id == v2 for e in v2.edge_ids))

        # Editing draft v2 succeeds and leaves v1.0 untouched
        tpl_v2_new = self._create_operation_template('V2-NEW', 'V2 Visual Check', 'inspect')
        v2.create_dag_node({'template_id': tpl_v2_new.id})
        self.assertEqual(len(v2.node_ids), len(self.route.node_ids) + 1)
        self.assertEqual(mo.mes_route_id, self.route)

    def test_11_mo_copy_on_write_isolation_lock_and_wip_sync(self):
        # Two MOs share the same active standard route
        mo_a = self._create_mo(qty=2.0)
        mo_b = self._create_mo(qty=2.0)
        units_a = mo_a.action_generate_mes_units(unit_type='pcba', qty=2)
        units_b = mo_b.action_generate_mes_units(unit_type='pcba', qty=2)

        # Unit A1 passes SMT on MO-A; Unit A2 stays 'new'
        units_a[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(units_a[0].current_node_id, self.node_smt)
        self.assertEqual(units_a[0].allowed_next_node_ids, self.node_aoi)

        # Cannot directly swap mes_route_id once units/logs exist
        v2_action = self.route.action_create_new_version()
        v2 = self.env['mes.route'].browse(v2_action['res_id'])
        activate_routes(v2)
        with self.assertRaises(UserError):
            mo_a.write({'mes_route_id': v2.id})

        # Copy-on-Write fork for MO-A only
        action = mo_a.action_customize_mes_route()
        self.assertEqual(action['tag'], 'mes_core_route_designer')
        override_route = mo_a.mes_route_id
        self.assertTrue(override_route.is_mo_override)
        self.assertEqual(override_route.mo_id, mo_a)
        self.assertEqual(override_route.source_route_id, self.route)
        self.assertNotEqual(override_route, self.route)
        # MO-B still uses the untouched standard route
        self.assertEqual(mo_b.mes_route_id, self.route)
        self.assertEqual(units_b[0].route_id, self.route)

        # Verify MO-A's units and pass logs were seamlessly remapped to override_route's nodes
        ov_smt = override_route.node_ids.filtered(lambda n: n.code == 'SMT')
        ov_aoi = override_route.node_ids.filtered(lambda n: n.code == 'AOI')
        ov_dip = override_route.node_ids.filtered(lambda n: n.code == 'DIP')
        self.assertEqual(units_a[0].route_id, override_route)
        self.assertEqual(units_a[0].current_node_id, ov_smt)
        self.assertEqual(units_a[0].allowed_next_node_ids, ov_aoi)
        self.assertEqual(units_a[0].pass_log_ids[0].node_id, ov_smt)

        # Already-passed node ov_smt is locked: identity and delete are frozen
        self.assertTrue(ov_smt.is_locked)
        self.assertFalse(ov_aoi.is_locked)
        with self.assertRaises(UserError):
            ov_smt.write({'name': 'Cannot Rename Passed SMT'})
        with self.assertRaises(UserError):
            ov_smt.unlink()
        # But its configuration items (piece rate, track mode, work centers, ...) stay editable
        ov_smt.write({'piece_unit_price': 0.35, 'min_stay_minutes': 5, 'max_rework_count': 2})
        self.assertEqual(ov_smt.piece_unit_price, 0.35)
        self.assertEqual(ov_smt.min_stay_minutes, 5)

        # Unpassed node ov_aoi CAN be modified, and edge ov_smt -> ov_aoi CAN be replaced
        ov_aoi.write({'name': 'AOI Inspection (MO-A Adjusted)'})
        edge_smt_aoi = override_route.edge_ids.filtered(
            lambda e: e.from_node_id == ov_smt and e.to_node_id == ov_aoi
        )
        self.assertFalse(edge_smt_aoi.is_locked)

        # Insert new unpassed station VISUAL between passed SMT and unpassed AOI
        tpl_vis = self._create_operation_template('VISUAL', 'Manual Visual Check', 'inspect')
        wc_vis = self.env['mrp.workcenter'].create({
            'name': 'Visual Check Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': 'ST-VIS-01',
            'operation_template_ids': [fields.Command.link(tpl_vis.id)],
        })
        res_vis = override_route.create_dag_node({'template_id': tpl_vis.id})
        ov_vis = self.env['mes.route.node'].browse(res_vis['node_id'])
        edge_smt_aoi.unlink()
        override_route.create_dag_edge({'from_node_id': ov_smt.id, 'to_node_id': ov_vis.id, 'condition_type': 'pass'})
        override_route.create_dag_edge({'from_node_id': ov_vis.id, 'to_node_id': ov_aoi.id, 'condition_type': 'pass'})

        # Verify WIP auto-sync: Unit A1 (stopped at SMT) now expects VISUAL instead of AOI!
        self.assertEqual(units_a[0].allowed_next_node_ids, ov_vis)
        # Skipping VISUAL to AOI is blocked by anti-skip check
        with self.assertRaises(UserError):
            units_a[0].action_pass(ov_aoi, self.wc_aoi, result='pass')
        # Passing VISUAL then AOI succeeds
        units_a[0].action_pass(ov_vis, wc_vis, result='pass')
        self.assertEqual(units_a[0].allowed_next_node_ids, ov_aoi)
        self.assertTrue(ov_vis.is_locked)
        # Edge ov_smt -> ov_vis is now locked because target ov_vis has pass logs
        edge_smt_vis = override_route.edge_ids.filtered(
            lambda e: e.from_node_id == ov_smt and e.to_node_id == ov_vis
        )
        self.assertTrue(edge_smt_vis.is_locked)
        with self.assertRaises(UserError):
            edge_smt_vis.unlink()

        # Standard route & MO-B are completely unaffected (still SMT -> AOI directly)
        units_b[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(units_b[0].allowed_next_node_ids, self.node_aoi)
        units_b[0].action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertEqual(units_b[0].allowed_next_node_ids, self.node_dip)

        # Work report on batch/unpassed node also locks that node on MO-A
        self.assertFalse(ov_dip.is_locked)
        self.env['mes.work.report'].create({
            'mo_id': mo_a.id,
            'node_id': ov_dip.id,
            'workcenter_id': self.wc_dip.id,
            'qty_good': 2.0,
        })
        ov_dip.invalidate_recordset(['is_locked'])
        self.assertTrue(ov_dip.is_locked)
        with self.assertRaises(UserError):
            ov_dip.unlink()

        # DAG graph payload exposes lock and override metadata for frontend
        graph = override_route.get_dag_graph_data()
        self.assertTrue(graph['route']['is_mo_override'])
        self.assertEqual(graph['route']['mo_id'], mo_a.id)
        node_flags = {n['code']: n['is_locked'] for n in graph['nodes']}
        self.assertTrue(node_flags['SMT'])
        self.assertTrue(node_flags[ov_vis.code])
        self.assertTrue(node_flags['DIP'])
        self.assertFalse(node_flags['AOI'])

    def test_12_pass_log_to_work_report_idempotent_and_cancel_release(self):
        mo = self._create_mo(qty=3.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=3)
        t_start = datetime(2026, 12, 1, 8, 0, 0)
        with freeze_time(t_start + timedelta(minutes=10)):
            units[0].action_pass(self.node_smt, self.wc_smt, result='pass')
            units[1].action_pass(self.node_smt, self.wc_smt, result='pass')
            units[2].action_pass(self.node_smt, self.wc_smt, result='fail', defect_code=self.defect_solder)

        logs = self.env['mes.pass.log'].search([
            ('mo_id', '=', mo.id),
            ('node_id', '=', self.node_smt.id),
        ])
        self.assertEqual(len(logs), 3)
        self.assertTrue(all(not l.reported for l in logs))
        self.assertEqual(sum(logs.mapped('qty_good')), 2.0)
        self.assertEqual(sum(logs.mapped('qty_ng')), 1.0)

        Report = self.env['mes.work.report']
        t_from = t_start
        t_to = t_start + timedelta(hours=1)
        created1 = Report.action_generate_from_pass_logs(
            mo.id, self.node_smt.id, self.wc_smt.id, t_from, t_to
        )
        self.assertEqual(len(created1), 1)
        self.assertEqual(created1.qty_good, 2.0)
        self.assertEqual(created1.qty_ng, 1.0)
        self.assertTrue(all(l.reported and l.work_report_id == created1 for l in logs))

        # Second aggregation in same window is idempotent (no duplicate reports)
        created2 = Report.action_generate_from_pass_logs(
            mo.id, self.node_smt.id, self.wc_smt.id, t_from, t_to
        )
        self.assertFalse(created2)

        # Cancelling the generated report releases pass logs for re-aggregation
        created1.action_cancel()
        self.assertEqual(created1.state, 'cancelled')
        self.assertTrue(all(not l.reported and not l.work_report_id for l in logs))

        created3 = Report.action_generate_from_pass_logs(
            mo.id, self.node_smt.id, self.wc_smt.id, t_from, t_to
        )
        self.assertEqual(len(created3), 1)
        self.assertNotEqual(created3, created1)
        self.assertEqual(created3.qty_good, 2.0)
        self.assertEqual(created3.qty_ng, 1.0)
        self.assertTrue(all(l.reported and l.work_report_id == created3 for l in logs))

    def test_13_batch_route_terminal_node_resolution(self):
        empty_route = self.env['mes.route'].create({
            'name': 'Empty Route',
            'code': 'RT-EMPTY-01',
            'version': '1.0',
        })
        self.assertFalse(empty_route._get_terminal_nodes())

        batch_route = self.env['mes.route'].create({
            'name': 'Pure Batch Molding & Trim Route',
            'code': 'RT-BATCH-01',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        tpl_b1 = self._create_operation_template('B1', 'Batch Molding', 'start')
        tpl_b2 = self._create_operation_template('B2', 'Batch Trim & Pack', 'pack')
        tpl_brep = self._create_operation_template('BREP', 'Batch Repair', 'repair')
        # the batch operations get their own stations: SMT Station 1 and
        # DIP Station 1 already run the route templates from setUpClass
        wc_b1 = self.env['mrp.workcenter'].create({
            'name': 'Batch Molding Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-B1-01',
        })
        wc_b2 = self.env['mrp.workcenter'].create({
            'name': 'Batch Trim & Pack Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-B2-01',
        })
        wc_b1.write({'operation_template_ids': [fields.Command.link(tpl_b1.id)]})
        wc_b2.write({'operation_template_ids': [fields.Command.link(tpl_b2.id)]})
        node_b1 = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 10,
            'template_id': tpl_b1.id,
            'code': 'B1',
            'name': 'Batch Molding',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        node_b2 = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 20,
            'template_id': tpl_b2.id,
            'code': 'B2',
            'name': 'Batch Trim & Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
        })
        node_b_repair = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 25,
            'template_id': tpl_brep.id,
            'code': 'BREP',
            'name': 'Batch Repair',
            'node_type': 'repair',
            'track_mode': 'batch_report',
        })
        self.env['mes.route.edge'].create([
            {'route_id': batch_route.id, 'from_node_id': node_b1.id, 'to_node_id': node_b2.id, 'condition_type': 'pass'},
            {'route_id': batch_route.id, 'from_node_id': node_b2.id, 'to_node_id': node_b_repair.id, 'condition_type': 'fail'},
        ])
        activate_routes(batch_route)
        # Terminal output node is the packing node, not the rework branch
        self.assertEqual(batch_route._get_terminal_nodes(), node_b2)

    def test_14_aggregated_report_no_double_guard_and_synced_report_immutable(self):
        """Aggregated pass-log reports skip duplicate guards/counters; ERP-synced reports cannot be cancelled or reset."""
        mo = self._create_mo(qty=5.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        t_start = datetime(2026, 12, 1, 9, 0, 0)
        with freeze_time(t_start + timedelta(minutes=5)):
            units[0].action_pass(self.node_smt, self.wc_smt, result='pass')
            units[1].action_pass(self.node_smt, self.wc_smt, result='pass')

        Report = self.env['mes.work.report']
        agg_rep = Report.action_generate_from_pass_logs(
            mo.id, self.node_smt.id, self.wc_smt.id, t_start, t_start + timedelta(hours=1)
        )
        self.assertEqual(len(agg_rep), 1)
        self.assertTrue(agg_rep.is_aggregated_from_pass)

        # Confirming an aggregated report must NOT re-trigger station guards or counters
        wc_cls = type(self.wc_smt)
        orig_guard = wc_cls._mes_check_execution_guards
        orig_done = wc_cls._mes_on_execution_completed
        with patch.object(wc_cls, '_mes_check_execution_guards', autospec=True, side_effect=orig_guard) as guard_spy, \
             patch.object(wc_cls, '_mes_on_execution_completed', autospec=True, side_effect=orig_done) as done_spy:
            agg_rep.action_confirm()
            self.assertEqual(agg_rep.state, 'confirmed')
            self.assertEqual(guard_spy.call_count, 0)
            self.assertEqual(done_spy.call_count, 0)

            # Confirming a manual batch report DOES invoke guards and completion hooks
            manual_rep = Report.create({
                'mo_id': mo.id,
                'node_id': self.node_smt.id,
                'workcenter_id': self.wc_smt.id,
                'report_type': 'normal',
                'qty_good': 1.0,
            })
            self.assertFalse(manual_rep.is_aggregated_from_pass)
            manual_rep.action_confirm()
            self.assertEqual(guard_spy.call_count, 1)
            self.assertEqual(done_spy.call_count, 1)

        # ERP-synced batch work report cannot be cancelled or reset to draft
        batch_route = self.env['mes.route'].create({
            'name': 'Immutable Sync Batch Route',
            'code': 'RT-SYNC-IMMUT',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        b_node = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 10,
            'template_id': self._create_operation_template('B-IMMUT', 'Batch Final', 'pack').id,
            'code': 'B-IMMUT',
            'name': 'Batch Final',
            'node_type': 'pack',
            'track_mode': 'batch_report',
        })
        activate_routes(batch_route)
        mo_batch = self._create_mo(qty=5.0, route=batch_route)
        rep_sync = Report.create({
            'mo_id': mo_batch.id,
            'node_id': b_node.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'normal',
            'qty_good': 5.0,
        })
        rep_sync.action_confirm()
        # ERP-posted reports are frozen (as any ERP receipt flow would mark them)
        rep_sync.write({'synced_to_erp': True})
        with self.assertRaises(UserError):
            rep_sync.action_cancel()
        with self.assertRaises(UserError):
            rep_sync.action_reset_draft()

    def test_15_lot_pass_split_merge_partial_ng(self):
        """Full lot_pass lifecycle: waterline gate, partial good/NG/scrap auto-split, repair, manual split/merge."""
        lot_route = self.env['mes.route'].create({
            'name': 'Molding-Paint-Pack Lot Route',
            'code': 'RT-LOT-01',
            'version': '1.0',
            'default_track_mode': 'lot_pass',
        })
        tpl_mold = self._create_operation_template('MOLD', 'Batch Molding', 'start')
        tpl_paint = self._create_operation_template('PAINT', 'Spray Painting')
        tpl_lot_rep = self._create_operation_template('LOT-REP', 'Rework / Touch-up', 'repair')
        tpl_lot_pack = self._create_operation_template('LOT-PACK', 'Final Lot Pack', 'pack')
        # the lot-route operations get their own stations (one station, one
        # operation): the class stations already run the route templates
        wc_mold = self.env['mrp.workcenter'].create({
            'name': 'Molding Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-MOLD-01',
        })
        wc_paint = self.env['mrp.workcenter'].create({
            'name': 'Painting Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-PAINT-01',
        })
        wc_lot_pack = self.env['mrp.workcenter'].create({
            'name': 'Lot Packing Station 1',
            'wc_type': 'station',
            'parent_id': self.workshop.id,
            'station_code': f'{self.wc_uniq}-ST-LOT-PACK-01',
        })
        wc_mold.write({'operation_template_ids': [fields.Command.link(tpl_mold.id)]})
        wc_paint.write({'operation_template_ids': [fields.Command.link(tpl_paint.id)]})
        wc_lot_pack.write({'operation_template_ids': [fields.Command.link(tpl_lot_pack.id)]})
        n_mold = self.env['mes.route.node'].create({
            'route_id': lot_route.id,
            'sequence': 10,
            'template_id': tpl_mold.id,
            'code': 'MOLD',
            'name': 'Batch Molding',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'gate_policy': 'quota_check',
        })
        n_paint = self.env['mes.route.node'].create({
            'route_id': lot_route.id,
            'sequence': 20,
            'template_id': tpl_paint.id,
            'code': 'PAINT',
            'name': 'Spray Painting',
            'node_type': 'normal',
            'track_mode': 'lot_pass',
        })
        n_repair = self.env['mes.route.node'].create({
            'route_id': lot_route.id,
            'sequence': 25,
            'template_id': tpl_lot_rep.id,
            'code': 'LOT-REP',
            'name': 'Rework / Touch-up',
            'node_type': 'repair',
            'track_mode': 'lot_pass',
        })
        n_pack = self.env['mes.route.node'].create({
            'route_id': lot_route.id,
            'sequence': 30,
            'template_id': tpl_lot_pack.id,
            'code': 'PACK',
            'name': 'Final Lot Pack',
            'node_type': 'pack',
            'track_mode': 'lot_pass',
        })
        self.env['mes.route.edge'].create([
            {'route_id': lot_route.id, 'from_node_id': n_mold.id, 'to_node_id': n_paint.id, 'condition_type': 'pass'},
            {'route_id': lot_route.id, 'from_node_id': n_paint.id, 'to_node_id': n_pack.id, 'condition_type': 'pass'},
            {'route_id': lot_route.id, 'from_node_id': n_paint.id, 'to_node_id': n_repair.id, 'condition_type': 'fail'},
        ])
        activate_routes(lot_route)

        mo = self._create_mo(qty=100.0, route=lot_route)
        lot1 = self.env['mes.unit'].create({
            'sn': 'LOT-2026-0001',
            'unit_type': 'lot',
            'qty': 100.0,
            'mo_id': mo.id,
            'product_id': self.pcba_product.id,
            'route_id': lot_route.id,
            'allowed_next_node_ids': [fields.Command.set([n_paint.id])],
        })
        self.assertEqual(lot1.initial_qty, 100.0)

        # Upstream batch_report waterline blocks lot_pass before confirmed output reaches incoming_qty
        with self.assertRaises(UserError):
            lot1.action_pass(n_paint, wc_paint, qty_good=90.0, qty_ng=8.0, qty_scrap=2.0)

        rep_mold = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': n_mold.id,
            'workcenter_id': wc_mold.id,
            'report_type': 'normal',
            'qty_good': 100.0,
        })
        rep_mold.action_confirm()

        # Quantity mismatch must raise UserError
        with self.assertRaises(UserError):
            lot1.action_pass(n_paint, wc_paint, qty_good=90.0, qty_ng=5.0, qty_scrap=2.0)

        # Partial good/NG/scrap pass at PAINT: 90 good + 8 NG + 2 scrap
        res_paint = self.env['mes.unit'].action_scan_pass(
            sn='LOT-2026-0001',
            node_id=n_paint.id,
            workcenter_id=wc_paint.id,
            result='pass',
            defect_code_id=self.defect_solder.id,
            qty_good=90.0,
            qty_ng=8.0,
            qty_scrap=2.0,
        )
        self.assertEqual(res_paint['status'], 'ok')
        self.assertEqual(res_paint['qty'], 90.0)
        self.assertTrue(res_paint['ng_split_sn'])
        self.assertTrue(res_paint['scrap_split_sn'])
        self.assertEqual(lot1.qty, 90.0)
        self.assertEqual(lot1.state, 'in_progress')
        self.assertEqual(lot1.allowed_next_node_ids, n_pack)

        ng_lot = self.env['mes.unit'].search([('sn', '=', res_paint['ng_split_sn'])])
        scrap_lot = self.env['mes.unit'].search([('sn', '=', res_paint['scrap_split_sn'])])
        self.assertEqual(ng_lot.qty, 8.0)
        self.assertEqual(ng_lot.initial_qty, 8.0)
        self.assertEqual(ng_lot.state, 'ng')
        self.assertEqual(ng_lot.split_from_id, lot1)
        self.assertEqual(ng_lot.allowed_next_node_ids, n_repair)

        self.assertEqual(scrap_lot.qty, 2.0)
        self.assertEqual(scrap_lot.state, 'scrapped')
        self.assertFalse(scrap_lot.allowed_next_node_ids)

        repair = self.env['mes.repair.order'].browse(res_paint['repair_order_id'])
        self.assertEqual(repair.unit_id, ng_lot)
        self.assertEqual(repair.qty_ng, 8.0)
        repair.action_start_repair()
        self.assertEqual(ng_lot.state, 'in_repair')
        # Partial unaccounted repair on a lot must be blocked (quantity conservation)
        repair.qty_repaired = 5.0
        repair.qty_scrapped = 0.0
        with self.assertRaises(UserError):
            repair.action_complete_repair()
        # Partial repair + partial scrap while in_repair splits out scrap lot (2) and returns 6
        repair.qty_repaired = 6.0
        repair.qty_scrapped = 2.0
        repair.action_complete_repair()
        self.assertEqual(ng_lot.state, 'in_progress')
        self.assertEqual(ng_lot.qty, 6.0)
        self.assertEqual(ng_lot.allowed_next_node_ids, n_paint)
        repair_scrap_lot = ng_lot.split_child_ids.filtered(lambda u: u.state == 'scrapped')
        self.assertEqual(len(repair_scrap_lot), 1)
        self.assertEqual(repair_scrap_lot.qty, 2.0)

        # Re-pass repaired NG lot (6) at PAINT -> reaches PACK
        res_repass = ng_lot.action_pass(n_paint, wc_paint, result='pass')
        self.assertTrue(res_repass['is_rework'])
        self.assertEqual(ng_lot.allowed_next_node_ids, n_pack)

        # Manual split & merge at PACK
        with self.assertRaises(UserError):
            lot1.action_split(0.0)
        with self.assertRaises(UserError):
            lot1.action_split(90.0)

        lot_tail = lot1.action_split(30.0)
        self.assertEqual(lot1.qty, 60.0)
        self.assertEqual(lot_tail.qty, 30.0)
        self.assertEqual(lot_tail.initial_qty, 30.0)
        self.assertEqual(lot_tail.split_from_id, lot1)
        self.assertEqual(lot_tail.allowed_next_node_ids, n_pack)

        # Merge lot_tail (30) + ng_lot (6) back into lot1 (60) -> 96
        lot1.action_merge(lot_tail | ng_lot)
        self.assertEqual(lot1.qty, 96.0)
        self.assertEqual(lot_tail.state, 'merged')
        self.assertEqual(ng_lot.state, 'merged')
        self.assertFalse(lot_tail.allowed_next_node_ids)

        # Merged lot must be blocked from passing stations
        with self.assertRaises(UserError):
            lot_tail.action_pass(n_pack, wc_lot_pack, result='pass')

        # Final pass at PACK -> done
        lot1.action_pass(n_pack, wc_lot_pack, result='pass')
        self.assertEqual(lot1.state, 'done')

    def test_16_node_workcenters_default_not_restriction(self):
        """The kernel pass engine never gates on the node's work center list
        (Kingdee accounting data only): passing on any station succeeds and
        logs that station. Station rights are enforced by the scan API through
        the operation templates configured on each work center instead."""
        mo = self._create_mo(qty=1.0)
        unit = mo.action_generate_mes_units(unit_type='pcba', qty=1)
        # node_smt's template is configured on wc_smt only; a kernel pass on
        # the DIP station still passes and logs wc_dip
        unit.action_pass(self.node_smt, self.wc_dip, result='pass')
        log = self.env['mes.pass.log'].search([
            ('unit_id', '=', unit.id),
            ('node_id', '=', self.node_smt.id),
        ], limit=1)
        self.assertEqual(log.workcenter_id, self.wc_dip)
        self.assertEqual(unit.allowed_next_node_ids, self.node_aoi)

    def test_17_repair_return_to_prior_node_rework_and_work_report(self):
        """Repair returning to an already-passed upstream node syncs unit.return_node_id,
        marks all re-passed upstream & trigger nodes as is_rework=True (avoiding double
        normal work reporting), and marks unvisited downstream nodes as is_rework=False."""
        mo = self._create_mo(qty=2.0)
        u1, u2 = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        t0 = fields.Datetime.now()

        # --- Case 1: 1-hop return (DIP fail -> repair return to already-passed AOI) ---
        with freeze_time(t0):
            u1.action_pass(self.node_smt, self.wc_smt, result='pass')
            u1.action_pass(self.node_aoi, self.wc_aoi, result='pass')
            res_fail = u1.action_pass(self.node_dip, self.wc_dip, result='fail', defect_code=self.defect_solder)

        self.assertEqual(u1.state, 'ng')
        self.assertEqual(u1.return_node_id, self.node_dip)
        repair1 = self.env['mes.repair.order'].browse(res_fail['repair_order_id'])
        repair1.action_start_repair()
        repair1.write({'return_node_id': self.node_aoi.id})
        repair1.action_complete_repair()

        # unit.return_node_id must be synced to the repair order's return_node_id (AOI)
        self.assertEqual(u1.return_node_id, self.node_aoi)
        self.assertEqual(u1.allowed_next_node_ids, self.node_aoi)

        with freeze_time(t0 + timedelta(seconds=10)):
            res_aoi_repass = u1.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertTrue(res_aoi_repass['is_rework'])
        self.assertFalse(u1.return_node_id)
        self.assertEqual(u1.allowed_next_node_ids, self.node_dip)

        with freeze_time(t0 + timedelta(seconds=20)):
            res_dip_repass = u1.action_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertTrue(res_dip_repass['is_rework'])
        self.assertEqual(u1.allowed_next_node_ids, self.node_fct)

        with freeze_time(t0 + timedelta(seconds=30)):
            res_fct_pass = u1.action_pass(self.node_fct, self.wc_fct, result='pass')
        self.assertFalse(res_fct_pass['is_rework'])
        self.assertEqual(u1.state, 'done')

        # Work report aggregation at AOI must NOT double-count u1 as normal good
        reports = self.env['mes.work.report'].action_generate_from_pass_logs(
            mo_id=mo.id,
            node_id=self.node_aoi.id,
            workcenter_id=self.wc_aoi.id,
            start_time=t0 - timedelta(minutes=1),
            end_time=t0 + timedelta(minutes=5),
        )
        normal_rep = reports.filtered(lambda r: r.report_type == 'normal')
        rework_rep = reports.filtered(lambda r: r.report_type == 'rework')
        self.assertEqual(len(normal_rep), 1)
        self.assertEqual(normal_rep.qty_good, 1.0)
        self.assertEqual(len(rework_rep), 1)
        self.assertEqual(rework_rep.qty_good, 1.0)

        # --- Case 2: Multi-hop return (DIP fail -> repair return to SMT -> AOI -> DIP -> FCT) ---
        with freeze_time(t0 + timedelta(minutes=1)):
            u2.action_pass(self.node_smt, self.wc_smt, result='pass')
            u2.action_pass(self.node_aoi, self.wc_aoi, result='pass')
            res_fail2 = u2.action_pass(self.node_dip, self.wc_dip, result='fail', defect_code=self.defect_solder)

        repair2 = self.env['mes.repair.order'].browse(res_fail2['repair_order_id'])
        repair2.write({'return_node_id': self.node_smt.id})
        repair2.action_complete_repair()
        self.assertEqual(u2.return_node_id, self.node_smt)
        self.assertEqual(u2.allowed_next_node_ids, self.node_smt)

        with freeze_time(t0 + timedelta(minutes=2)):
            res_smt2 = u2.action_pass(self.node_smt, self.wc_smt, result='pass')
            res_aoi2 = u2.action_pass(self.node_aoi, self.wc_aoi, result='pass')
            res_dip2 = u2.action_pass(self.node_dip, self.wc_dip, result='pass')
            res_fct2 = u2.action_pass(self.node_fct, self.wc_fct, result='pass')
        self.assertTrue(res_smt2['is_rework'])
        self.assertTrue(res_aoi2['is_rework'])
        self.assertTrue(res_dip2['is_rework'])
        self.assertFalse(res_fct2['is_rework'])
        self.assertEqual(u2.state, 'done')

        # --- Case 3: Batch/lot repair also syncs unit.return_node_id ---
        lot_mo = self._create_mo(qty=10.0)
        lot = self.env['mes.unit'].create({
            'sn': f'LOT-RET-{self.wc_uniq}',
            'unit_type': 'lot',
            'qty': 10.0,
            'mo_id': lot_mo.id,
            'product_id': self.pcba_product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_smt.id])],
        })
        lot.action_pass(self.node_smt, self.wc_smt, result='pass')
        lot.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        res_lot_fail = lot.action_pass(
            self.node_dip, self.wc_dip, result='fail', defect_code=self.defect_solder,
        )
        lot_repair = self.env['mes.repair.order'].browse(res_lot_fail['repair_order_id'])
        lot_repair.write({
            'return_node_id': self.node_aoi.id,
            'qty_repaired': 10.0,
            'qty_scrapped': 0.0,
        })
        lot_repair.action_complete_repair()
        self.assertEqual(lot.return_node_id, self.node_aoi)
        self.assertEqual(lot.allowed_next_node_ids, self.node_aoi)
        with freeze_time(t0 + timedelta(minutes=3)):
            res_lot_repass = lot.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertTrue(res_lot_repass['is_rework'])
        self.assertFalse(lot.return_node_id)

    def test_18_mixed_route_waterline_gate_repair_return(self):
        """Mixed-route quota_check waterline must not block rework re-passes of a unit
        that already passed the gated node, nor inflate already_passed for other units,
        while still blocking units that have never passed the gated node."""
        mixed_route = self.env['mes.route'].create({
            'name': 'Mixed SN-Batch-SN-SN-SN Rework Route',
            'code': f'RT-MIX-RW-{self.wc_uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        tpl_st = self._create_operation_template('ST', 'Node Start SN', 'start')
        tpl_ba = self._create_operation_template('BA', 'Node A Batch')
        tpl_sb = self._create_operation_template('SB', 'Node B SN')
        tpl_sc = self._create_operation_template('SC', 'Node C SN', 'inspect')
        tpl_sd = self._create_operation_template('SD', 'Node D Final SN')
        node_start = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 5,
            'template_id': tpl_st.id,
            'code': 'ST',
            'name': 'Node Start SN',
            'node_type': 'start',
            'track_mode': 'sn_pass',
        })
        node_batch = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 10,
            'template_id': tpl_ba.id,
            'code': 'BA',
            'name': 'Node A Batch',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'gate_policy': 'quota_check',
        })
        node_b = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 20,
            'template_id': tpl_sb.id,
            'code': 'SB',
            'name': 'Node B SN',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
        })
        node_c = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 30,
            'template_id': tpl_sc.id,
            'code': 'SC',
            'name': 'Node C SN',
            'node_type': 'inspect',
            'track_mode': 'sn_pass',
        })
        node_d = self.env['mes.route.node'].create({
            'route_id': mixed_route.id,
            'sequence': 40,
            'template_id': tpl_sd.id,
            'code': 'SD',
            'name': 'Node D Final SN',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
        })
        self.env['mes.route.edge'].create([
            {'route_id': mixed_route.id, 'from_node_id': node_start.id, 'to_node_id': node_batch.id, 'condition_type': 'pass'},
            {'route_id': mixed_route.id, 'from_node_id': node_batch.id, 'to_node_id': node_b.id, 'condition_type': 'pass'},
            {'route_id': mixed_route.id, 'from_node_id': node_b.id, 'to_node_id': node_c.id, 'condition_type': 'pass'},
            {'route_id': mixed_route.id, 'from_node_id': node_c.id, 'to_node_id': node_d.id, 'condition_type': 'pass'},
        ])
        activate_routes(mixed_route)

        mo = self._create_mo(qty=2.0, route=mixed_route)
        u1, u2 = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        t0 = fields.Datetime.now()

        # Pass start node -> engine penetrates Node A Batch and allows Node B SN
        with freeze_time(t0):
            u1.action_pass(node_start, self.wc_smt, result='pass')
            u2.action_pass(node_start, self.wc_smt, result='pass')
        self.assertEqual(u1.allowed_next_node_ids, node_b)
        self.assertEqual(u2.allowed_next_node_ids, node_b)

        # Confirm 1 good on upstream batch node -> waterline = 1
        rep1 = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node_batch.id,
            'workcenter_id': self.wc_smt.id,
            'report_type': 'normal',
            'qty_good': 1.0,
        })
        rep1.action_confirm()

        # u1 passes Node B (consumes waterline 1/1), then fails at Node C
        with freeze_time(t0):
            u1.action_pass(node_b, self.wc_aoi, result='pass')
            res_c_fail = u1.action_pass(node_c, self.wc_dip, result='fail', defect_code=self.defect_solder)

        # u2 fails on its FIRST scan at Node B and repairs back to Node B:
        # because u2 never passed Node B, waterline (1) must STILL block u2 from passing!
        with freeze_time(t0 + timedelta(seconds=5)):
            res_u2_fail = u2.action_pass(node_b, self.wc_aoi, result='fail', defect_code=self.defect_solder)
        rep_u2 = self.env['mes.repair.order'].browse(res_u2_fail['repair_order_id'])
        rep_u2.action_complete_repair()
        with freeze_time(t0 + timedelta(seconds=15)):
            with self.assertRaises(UserError):
                u2.action_pass(node_b, self.wc_aoi, result='pass')

        # Repair u1 with return_node_id = Node B -> re-pass at Node B must NOT be blocked
        # even though waterline is only 1 (u1 already passed Node B once)
        rep_u1 = self.env['mes.repair.order'].browse(res_c_fail['repair_order_id'])
        rep_u1.write({'return_node_id': node_b.id})
        rep_u1.action_complete_repair()
        self.assertEqual(u1.return_node_id, node_b)

        with freeze_time(t0 + timedelta(seconds=20)):
            res_u1_b_repass = u1.action_pass(node_b, self.wc_aoi, result='pass')
            res_u1_c_repass = u1.action_pass(node_c, self.wc_dip, result='pass')
            res_u1_d_pass = u1.action_pass(node_d, self.wc_fct, result='pass')
        self.assertTrue(res_u1_b_repass['is_rework'])
        self.assertTrue(res_u1_c_repass['is_rework'])
        self.assertFalse(res_u1_d_pass['is_rework'])
        self.assertEqual(u1.state, 'done')

        # Confirm 2nd good on upstream batch node -> waterline = 2.
        # u1's rework re-pass at Node B must NOT have inflated already_passed to 2,
        # so u2 can now pass Node B!
        rep2 = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node_batch.id,
            'workcenter_id': self.wc_smt.id,
            'report_type': 'normal',
            'qty_good': 1.0,
        })
        rep2.action_confirm()
        with freeze_time(t0 + timedelta(seconds=30)):
            res_u2_b_pass = u2.action_pass(node_b, self.wc_aoi, result='pass')
        self.assertTrue(res_u2_b_pass['is_rework'])
        self.assertEqual(u2.allowed_next_node_ids, node_c)
