# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesEam(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.today = fields.Date.context_today(cls.env.user)

        cls.product_fg = cls.env['product.product'].create({
            'name': 'Smart Energy Meter',
            'type': 'consu',
            'is_storable': True,
        })
        cls.spare_nozzle = cls.env['product.product'].create({
            'name': 'SMT Vacuum Nozzle CN065',
            'type': 'consu',
            'is_storable': True,
        })

        # Seed on-hand inventory for spare part in warehouse stock
        cls.warehouse = cls.env['stock.warehouse'].search([
            ('company_id', '=', cls.company.id),
        ], limit=1)
        cls.env['stock.quant']._update_available_quantity(
            cls.spare_nozzle, cls.warehouse.lot_stock_id, 20.0
        )

        # Work centers
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'EAM SMT Mounter 1',
            'wc_type': 'station',
            'station_code': 'EAM-SMT-01',
        })
        cls.wc_cal = cls.env['mrp.workcenter'].create({
            'name': 'EAM Meter Calibration Bench 1',
            'wc_type': 'station',
            'station_code': 'EAM-CAL-01',
        })
        cls.wc_unbound = cls.env['mrp.workcenter'].create({
            'name': 'EAM Unbound Manual Station',
            'wc_type': 'station',
            'station_code': 'EAM-MAN-01',
        })

        # MES Route: SMT -> CAL -> MAN
        cls.route = cls.env['mes.route'].create({
            'name': 'EAM Test Route',
            'code': 'RT-EAM-01',
            'version': '1.0',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'track_mode': 'sn_pass',
            'node_type': 'start',
            'workcenter_ids': [fields.Command.set([cls.wc_smt.id])],
        })
        cls.node_cal = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'CAL',
            'name': 'Meter Calibration',
            'track_mode': 'sn_pass',
            'node_type': 'inspect',
            'workcenter_ids': [fields.Command.set([cls.wc_cal.id])],
        })
        cls.node_man = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'code': 'MAN',
            'name': 'Manual Finish',
            'track_mode': 'sn_pass',
            'node_type': 'normal',
            'workcenter_ids': [fields.Command.set([cls.wc_unbound.id])],
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_cal.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_cal.id, 'to_node_id': cls.node_man.id, 'condition_type': 'pass'},
        ])

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product_fg.id,
            'product_qty': 10.0,
            'mes_route_id': cls.route.id,
        })
        cls.wc_smt.current_mo_id = cls.mo.id

        # Daily check template
        cls.smt_template = cls.env['eam.daily.check.template'].create({
            'name': 'SMT Mounter Daily Check',
            'code': 'TPL-SMT-01',
            'item_ids': [
                fields.Command.create({
                    'sequence': 10,
                    'name': 'Air Pressure (MPa)',
                    'value_type': 'numeric',
                    'min_val': 0.5,
                    'max_val': 0.7,
                    'uom': 'MPa',
                    'is_mandatory': True,
                }),
                fields.Command.create({
                    'sequence': 20,
                    'name': 'Safety Interlock Cover',
                    'value_type': 'pass_fail',
                    'is_mandatory': True,
                }),
            ],
        })

    def _create_unit(self, sn, start_node=None):
        node = start_node or self.node_smt
        return self.env['mes.unit'].create({
            'sn': sn,
            'unit_type': 'pcba',
            'mo_id': self.mo.id,
            'product_id': self.product_fg.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([node.id])],
        })

    def test_01_daily_check_interlock_and_shift_switch(self):
        """Opt-in daily check blocks pass until current shift check passes."""
        smt_eq = self.env['maintenance.equipment'].create({
            'name': 'Yamaha YSM20R Mounter',
            'equipment_code': 'EQ-SMT-01',
            'workcenter_id': self.wc_smt.id,
            'asset_class': 'production',
            'require_daily_check': True,
            'check_template_id': self.smt_template.id,
        })
        unit1 = self._create_unit('SN-EAM-CHK-001')

        # 1. Blocked before daily check
        with self.assertRaises(UserError):
            unit1.action_pass(self.node_smt, self.wc_smt, result='pass')

        # 2. Failed daily check (out of range pressure) still blocks
        check_fail = self.env['eam.daily.check'].create({
            'equipment_id': smt_eq.id,
            'check_date': self.today,
            'shift': 'day',
        })
        self.assertEqual(len(check_fail.line_ids), 2)
        # Lines come in as Pass by default: operators only mark failures
        self.assertEqual(check_fail.line_ids.mapped('result'), ['pass', 'pass'])

        check_fail.line_ids[0].measured_val = 0.2  # Out of [0.5, 0.7] -> fail
        check_fail.action_submit()
        self.assertEqual(check_fail.state, 'failed')
        self.assertEqual(smt_eq.eam_state, 'daily_check_pending')
        with self.assertRaises(UserError):
            unit1.action_pass(self.node_smt, self.wc_smt, result='pass')

        # 3. Passed daily check unblocks station (pass/fail line kept its Pass default)
        check_pass = self.env['eam.daily.check'].create({
            'equipment_id': smt_eq.id,
            'check_date': self.today,
            'shift': 'day',
        })
        self.assertEqual(check_pass.line_ids[1].result, 'pass')
        check_pass.line_ids[0].measured_val = 0.6
        check_pass.action_submit()
        self.assertEqual(check_pass.state, 'passed')
        self.assertEqual(smt_eq.eam_state, 'running')
        self.assertEqual(smt_eq.last_daily_check_id, check_pass)

        res = unit1.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

        # 4. Switching work center to night shift requires night shift check
        self.wc_smt.current_shift = 'night'
        unit2 = self._create_unit('SN-EAM-CHK-002')
        with self.assertRaises(UserError):
            unit2.action_pass(self.node_smt, self.wc_smt, result='pass')

    def test_02_calendar_and_counter_pm_trigger_and_overdue_lock(self):
        """Calendar & counter dual-trigger PM creates requests, locks overdue, and unlocks on done."""
        smt_eq = self.env['maintenance.equipment'].create({
            'name': 'Fuji NXT-III Mounter',
            'equipment_code': 'EQ-SMT-PM-01',
            'workcenter_id': self.wc_smt.id,
            'asset_class': 'production',
            'require_daily_check': False,
            'counter_uom': 'points',
            'counter_per_pass': 500.0,
            'total_counter': 0.0,
        })
        # Counter PM plan: trigger at 1000 points, lock immediately on overdue
        pm_counter = self.env['eam.pm.plan'].create({
            'name': 'Nozzle Cleaning 1000 Points',
            'equipment_id': smt_eq.id,
            'trigger_type': 'counter',
            'counter_interval': 1000.0,
            'last_pm_counter': 0.0,
            'lock_on_overdue': True,
            'overdue_grace_counter': 0.0,
        })
        # Calendar PM plan: already due today
        pm_calendar = self.env['eam.pm.plan'].create({
            'name': 'Monthly Belt Lubrication',
            'equipment_id': smt_eq.id,
            'trigger_type': 'calendar',
            'interval_days': 30,
            'next_pm_date': self.today,
            'lock_on_overdue': False,
        })

        # Calendar PM check creates one preventive request idempotently
        cal_reqs = pm_calendar.action_check_and_trigger()
        self.assertEqual(len(cal_reqs), 1)
        self.assertEqual(cal_reqs.maintenance_type, 'preventive')
        self.assertEqual(len(pm_calendar.action_check_and_trigger()), 0)

        # Pass 1st unit -> counter = 500 (< 1000), not triggered yet
        u1 = self._create_unit('SN-EAM-PM-001')
        u1.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(smt_eq.total_counter, 500.0)
        self.assertFalse(pm_counter.last_request_id)
        self.assertFalse(smt_eq.pm_overdue_locked)

        # Pass 2nd unit -> counter = 1000 (>= 1000), auto-triggers PM request and locks station
        u2 = self._create_unit('SN-EAM-PM-002')
        u2.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(smt_eq.total_counter, 1000.0)
        self.assertTrue(pm_counter.last_request_id)
        self.assertTrue(smt_eq.pm_overdue_locked)
        self.assertTrue(smt_eq.is_station_locked)

        # 3rd unit is blocked while PM overdue lock is active
        u3 = self._create_unit('SN-EAM-PM-003')
        with self.assertRaises(UserError):
            u3.action_pass(self.node_smt, self.wc_smt, result='pass')

        # Complete counter PM request -> rolls threshold to 2000 and unlocks station
        pm_counter.last_request_id.action_complete_maintenance()
        self.assertEqual(pm_counter.last_pm_counter, 1000.0)
        self.assertEqual(pm_counter.next_pm_counter, 2000.0)
        self.assertFalse(smt_eq.pm_overdue_locked)

        res = u3.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

    def test_07_pm_plan_items_mirror_daily_check_semantics(self):
        """PM plan snapshots template items (incl. numeric ranges) and gates completion on mandatory Pass results."""
        smt_eq = self.env['maintenance.equipment'].create({
            'name': 'PM Items Gate Mounter',
            'equipment_code': 'EQ-SMT-PM-GATE-01',
            'workcenter_id': self.wc_smt.id,
            'asset_class': 'production',
        })
        template = self.env['eam.pm.template'].create({
            'name': 'SMT Mounter Monthly PM Items',
            'code': 'TPL-PM-01',
            'item_ids': [
                fields.Command.create({
                    'sequence': 10,
                    'name': 'Belt Tension Check',
                    'check_method': 'Tension gauge',
                    'standard_desc': '40-50 N',
                    'value_type': 'pass_fail',
                    'is_mandatory': True,
                }),
                fields.Command.create({
                    'sequence': 20,
                    'name': 'Rail Dust Blowing',
                    'check_method': 'Air gun',
                    'standard_desc': 'No visible dust',
                    'value_type': 'pass_fail',
                    'is_mandatory': False,
                }),
                fields.Command.create({
                    'sequence': 30,
                    'name': 'Belt Tension Measurement',
                    'value_type': 'numeric',
                    'min_val': 40.0,
                    'max_val': 50.0,
                    'uom': 'N',
                    'is_mandatory': True,
                }),
            ],
        })

        # 1. Plan created with the template only: create fallback snapshots the items
        plan = self.env['eam.pm.plan'].create({
            'name': 'Monthly PM Items Plan',
            'equipment_id': smt_eq.id,
            'template_id': template.id,
            'trigger_type': 'calendar',
            'interval_days': 30,
            'next_pm_date': self.today,
        })
        self.assertEqual(len(plan.item_ids), 3)
        plan_items = plan.item_ids.sorted('sequence')
        self.assertEqual(plan_items.mapped('name'), ['Belt Tension Check', 'Rail Dust Blowing', 'Belt Tension Measurement'])
        self.assertEqual(plan_items.mapped('is_mandatory'), [True, False, True])
        self.assertEqual(plan_items[0].check_method, 'Tension gauge')
        self.assertEqual(plan_items[0].standard_desc, '40-50 N')
        self.assertEqual(plan_items[2].value_type, 'numeric')
        self.assertEqual(plan_items[2].min_val, 40.0)
        self.assertEqual(plan_items[2].max_val, 50.0)
        self.assertEqual(plan_items[2].uom, 'N')

        # 2. Triggering creates a request whose lines mirror the plan items;
        #    results default to Pass like daily check lines
        reqs = plan.action_check_and_trigger()
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(len(req.pm_item_ids), 3)
        self.assertEqual(req.pm_item_ids.mapped('result'), ['pass', 'pass', 'pass'])
        self.assertTrue(req.pm_items_all_qualified)
        lines = req.pm_item_ids.sorted('sequence')
        self.assertEqual(lines.mapped('name'), ['Belt Tension Check', 'Rail Dust Blowing', 'Belt Tension Measurement'])
        self.assertEqual(lines[0].is_mandatory, True)
        self.assertEqual(lines[0].check_method, 'Tension gauge')
        self.assertEqual(lines[1].standard_desc, 'No visible dust')
        self.assertEqual(lines[2].value_type, 'numeric')
        self.assertEqual(lines[2].min_val, 40.0)
        self.assertEqual(lines[2].max_val, 50.0)
        self.assertEqual(lines[2].uom, 'N')
        # Idempotent: an open PM request already exists
        self.assertEqual(len(plan.action_check_and_trigger()), 0)

        # 3. Completing with a failed mandatory item is blocked
        lines[0].result = 'fail'
        self.assertFalse(req.pm_items_all_qualified)
        with self.assertRaises(UserError):
            req.action_complete_maintenance()
        self.assertFalse(req.done)

        # 4. Numeric lines auto-judge pass/fail from the measured value
        numeric_line = lines[2]
        numeric_line.measured_val = 55.0  # Above max 50 -> fail
        self.assertTrue(numeric_line.has_measured_val)
        self.assertEqual(numeric_line.result, 'fail')
        numeric_line.measured_val = 45.0  # Within [40, 50] -> pass
        self.assertEqual(numeric_line.result, 'pass')

        # 5. Setting the mandatory failed item back to Pass completes the PM
        lines[0].result = 'pass'
        req.action_complete_maintenance()
        self.assertTrue(req.stage_id.done)
        self.assertEqual(plan.next_pm_date, self.today + timedelta(days=30))

    def test_03_breakdown_downtime_mttr_and_spare_parts_issue(self):
        """Breakdown creates OEE downtime log, blocks station, issues spare parts, and computes MTTR."""
        smt_eq = self.env['maintenance.equipment'].create({
            'name': 'Reflow Oven 10-Zone',
            'equipment_code': 'EQ-RFL-01',
            'workcenter_id': self.wc_smt.id,
            'asset_class': 'production',
        })
        start_dt = fields.Datetime.now() - timedelta(minutes=45)
        end_dt = fields.Datetime.now()

        req = self.env['maintenance.request'].create({
            'name': 'Zone 5 Heater Fault',
            'equipment_id': smt_eq.id,
            'maintenance_type': 'corrective',
            'repair_start_time': start_dt,
            'auto_create_downtime': True,
        })
        self.assertEqual(smt_eq.eam_state, 'repair')
        self.assertTrue(smt_eq.is_station_locked)
        self.assertTrue(req.downtime_log_id)
        self.assertEqual(req.downtime_log_id.workcenter_id, self.wc_smt)
        self.assertEqual(req.downtime_log_id.mo_id, self.mo)
        self.assertEqual(req.downtime_log_id.reason_code, 'equipment_fault')
        self.assertFalse(req.downtime_log_id.end_time)

        # Station is blocked while under repair
        u1 = self._create_unit('SN-EAM-BRK-001')
        with self.assertRaises(UserError):
            u1.action_pass(self.node_smt, self.wc_smt, result='pass')

        # Add and issue spare parts
        spare_line = self.env['eam.spare.part.line'].create({
            'request_id': req.id,
            'product_id': self.spare_nozzle.id,
            'qty': 2.0,
        })
        pickings = req.action_issue_spare_parts()
        self.assertEqual(len(pickings), 1)
        self.assertEqual(pickings.state, 'done')
        self.assertEqual(spare_line.state, 'issued')
        self.assertEqual(spare_line.picking_id, pickings)
        remaining_qty = self.env['stock.quant']._get_available_quantity(
            self.spare_nozzle, self.warehouse.lot_stock_id
        )
        self.assertAlmostEqual(remaining_qty, 18.0, places=2)

        # Complete repair -> closes downtime log, computes MTTR, unlocks station
        req.action_complete_maintenance(end_time=end_dt)
        self.assertEqual(req.state, 'done')
        self.assertTrue(req.done)
        self.assertTrue(req.stage_id.done)
        self.assertTrue(req.close_date)
        self.assertTrue(req.downtime_log_id.end_time)
        self.assertAlmostEqual(req.downtime_log_id.duration_min, 45.0, delta=0.5)
        self.assertAlmostEqual(req.mttr_minutes, 45.0, delta=0.5)
        self.assertAlmostEqual(smt_eq.eam_mttr_min, 45.0, delta=0.5)
        self.assertEqual(smt_eq.eam_state, 'idle')
        self.assertFalse(smt_eq.is_station_locked)

        # Station is unblocked
        res = u1.action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

    def test_04_metrology_calibration_expiry_lock_and_recalibration_unlock(self):
        """Expired metrology instrument locks calibration bench and unlocks after passing recalibration."""
        cal_bench = self.env['maintenance.equipment'].create({
            'name': 'Standard Power Source Bench 01',
            'equipment_code': 'MET-CAL-01',
            'workcenter_id': self.wc_cal.id,
            'asset_class': 'metrology',
            'cal_lock_on_expire': True,
            'last_calibration_date': self.today - timedelta(days=370),
            'next_calibration_date': self.today - timedelta(days=5),
            'cal_cert_no': 'CERT-OLD-2025',
        })
        self.assertTrue(cal_bench.is_metrology)
        self.assertEqual(cal_bench.cal_status, 'expired')

        # Cron / status check locks expired metrology bench
        check_res = cal_bench.action_check_calibration_status()
        self.assertIn(cal_bench, check_res['locked'])
        self.assertEqual(cal_bench.eam_state, 'cal_expired')
        self.assertTrue(cal_bench.is_station_locked)
        self.assertTrue(self.wc_cal.eam_locked)

        # Unit at CAL node is blocked from passing
        u_cal = self._create_unit('SN-EAM-CAL-001', start_node=self.node_cal)
        with self.assertRaises(UserError):
            u_cal.action_pass(
                self.node_cal,
                self.wc_cal,
                result='pass',
                equipment_code='MET-CAL-01',
                test_items=[{'code': 'ERR_100', 'value': 0.05, 'lower': -0.5, 'upper': 0.5}],
            )

        # Failed recalibration keeps equipment locked
        cal_fail = self.env['eam.calibration.record'].create({
            'equipment_id': cal_bench.id,
            'calibration_date': self.today,
            'next_calibration_date': self.today + timedelta(days=365),
            'cert_no': 'CERT-FAIL-01',
            'agency': 'NIM Lab',
            'result': 'fail',
        })
        cal_fail.action_confirm()
        self.assertEqual(cal_bench.eam_state, 'cal_expired')

        # Passing recalibration unlocks station and updates certificate info
        cal_pass = self.env['eam.calibration.record'].create({
            'equipment_id': cal_bench.id,
            'calibration_date': self.today,
            'next_calibration_date': self.today + timedelta(days=365),
            'cert_no': 'CERT-PASS-2026',
            'agency': 'NIM Lab',
            'result': 'pass',
        })
        cal_pass.action_confirm()
        self.assertEqual(cal_bench.eam_state, 'idle')
        self.assertEqual(cal_bench.cal_cert_no, 'CERT-PASS-2026')
        self.assertEqual(cal_bench.cal_status, 'valid')
        self.assertFalse(cal_bench.is_station_locked)

        # Now calibration pass and test record succeed
        res = u_cal.action_pass(
            self.node_cal,
            self.wc_cal,
            result='pass',
            equipment_code='MET-CAL-01',
            test_items=[{'code': 'ERR_100', 'value': 0.05, 'lower': -0.5, 'upper': 0.5}],
        )
        self.assertEqual(res['status'], 'ok')
        self.assertTrue(res['test_record_id'])

        # Unbound station continues to work with zero EAM interference
        res_man = u_cal.action_pass(self.node_man, self.wc_unbound, result='pass')
        self.assertEqual(res_man['status'], 'ok')
        self.assertEqual(u_cal.state, 'done')

    def test_05_work_report_daily_check_interlock_and_counter_pm(self):
        """Batch work report confirm enforces EAM daily check lock and increments counter by total qty."""
        self.wc_smt.current_shift = 'day'
        smt_eq = self.env['maintenance.equipment'].create({
            'name': 'Batch EAM Press 01',
            'equipment_code': 'EQ-BATCH-EAM-01',
            'workcenter_id': self.wc_smt.id,
            'asset_class': 'production',
            'require_daily_check': True,
            'check_template_id': self.smt_template.id,
            'counter_uom': 'cycles',
            'counter_per_pass': 10.0,
            'total_counter': 0.0,
        })
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_smt.id,
            'workcenter_id': self.wc_smt.id,
            'report_type': 'normal',
            'qty_good': 5.0,
            'qty_ng': 2.0,
            'qty_scrap': 1.0,
        })

        # Confirming batch report before daily check must be blocked
        with self.assertRaises(UserError):
            report.action_confirm()
        self.assertEqual(report.state, 'draft')
        self.assertEqual(smt_eq.total_counter, 0.0)

        # Submit passing daily check -> confirm succeeds and increments counter by 10 * (5 + 2 + 1) = 80
        check_pass = self.env['eam.daily.check'].create({
            'equipment_id': smt_eq.id,
            'check_date': self.today,
            'shift': 'day',
        })
        check_pass.line_ids[0].measured_val = 0.6
        check_pass.line_ids[1].result = 'pass'
        check_pass.action_submit()

        report.action_confirm()
        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(smt_eq.total_counter, 80.0)

    def test_06_work_report_downtime_oee(self):
        """Work report downtime logs feed downtime_minutes and OEE availability."""
        t0 = fields.Datetime.now() - timedelta(hours=2)

        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_smt.id,
            'workcenter_id': self.wc_smt.id,
            'report_type': 'normal',
            'start_time': t0,
            'end_time': t0 + timedelta(hours=2),
            'qty_good': 8.0,
            'qty_ng': 2.0,
            'downtime_ids': [
                fields.Command.create({
                    'workcenter_id': self.wc_smt.id,
                    'mo_id': self.mo.id,
                    'reason_code': 'changeover',
                    'start_time': t0,
                    'end_time': t0 + timedelta(minutes=24),
                }),
            ],
        })
        self.assertAlmostEqual(rep.machine_hours, 2.0, places=4)
        self.assertAlmostEqual(rep.downtime_minutes, 24.0, places=2)
        # Availability = (120 min - 24 min) / 120 min
        self.assertAlmostEqual(rep.oee_availability, 80.0, places=2)
