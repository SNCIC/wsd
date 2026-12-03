from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import freeze_time, tagged

from .common import MesStationCommon


@tagged('post_install', '-at_install')
class TestStationPassCore(MesStationCommon):
    """过站内核与在制立行台账（pass-history-on-enter）：
    进站即立 in_progress 行、出站原行回填、单绑定/路由、报废封板、
    完成态语义对在制不可见、停留时长、相邻消费方口径与维修截断。"""

    def test_scan_enter_guards_and_first_entry(self):
        order = self._make_online_order()
        wc_in, wc_out = self._done_workcenters()

        with self.subTest('entry counts input and updates op counters'):
            serial = order.scan_enter('126100000001', wc_in)
            self.assertEqual(serial.name, '126100000001')
            wip = self.env['sn.wsd.serial.wip'].search([
                ('serial_identity_id', '=', serial.id)])
            self.assertEqual(wip.route_operation_id.operation_id, self.op_in)
            self.assertEqual(wip.workcenter_id, wc_in)
            self.assertEqual(order.x_input_qty, 1.0)
            self.assertEqual(order.x_workorder_input_qty, 1.0)
            self.assertEqual(order.x_output_qty, 0.0)
            op_row = order.x_mes_route_id.x_daily_input_operation_id
            self.assertEqual((op_row.x_wip_qty, op_row.x_ok_qty, op_row.x_ng_qty), (1, 0, 0))
            self.assertFalse(order.leave_station(serial, 'ok'))
            self.assertEqual((op_row.x_wip_qty, op_row.x_ok_qty), (0, 1))

        with self.subTest('line and workshop guards'):
            other_ws = self.env['sn.mrp.workshop'].create({'name': 'WS-X', 'code': 'WSX'})
            with self.assertRaises(ValidationError):
                order.scan_enter(
                    '126100000003',
                    self._make_workcenter(self.op_in, workshop=other_ws))
            other_line = self.env['sn.mrp.production.line'].create({
                'name': 'LB', 'workshop_id': self.workshop.id})
            with self.assertRaises(ValidationError):
                order.scan_enter(
                    '126100000003',
                    self._make_workcenter(self.op_in, line=other_line))

        with self.subTest('unknown or unfed SN cannot join mid-route'):
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000004', wc_out)
            self.env['sn.wsd.serial.identity'].create({'name': '126100000005'})
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000005', wc_out)

    def test_sn_binding_and_scan_routing(self):
        self._set_line_side()
        other_line = self.env['sn.mrp.production.line'].create({
            'name': 'LB-BIND', 'workshop_id': self.workshop.id})
        mo = self._make_bom_mo(qty=10)
        order_a = self._gate_online(self._make_order(mo, 4))
        order_b = self._gate_online(self._make_order(mo, 4, line=other_line))
        wc_in, wc_out = self._done_workcenters()
        wc_in_b = self._make_workcenter(self.op_in, line=other_line)

        with self.subTest('SN bound until produced through end op'):
            s1 = order_a.scan_enter('126100000007', wc_in)
            self._leave_ng(order_a, s1)
            with self.assertRaises(ValidationError):
                order_b.scan_enter('126100000007', wc_in_b)
            s2 = order_a.scan_enter('126100000008', wc_in)
            order_a.leave_station(s2, 'ok')
            order_a.scan_enter('126100000008', wc_out)
            order_a.leave_station(s2, 'ok')
            self.assertTrue(order_b.scan_enter('126100000008', wc_in_b))

        with self.subTest('station scan router scopes to own line'):
            Station = self.env['sn.wsd.mes.order']
            data = Station.sn_station_floor_data(wc_in.id)
            self.assertEqual([o['name'] for o in data['orders']], [order_a.name])
            r1 = Station.sn_station_scan(wc_in.id, '126100000009', order_a.id)
            self.assertEqual(r1['action'], 'leave')
            r2 = Station.sn_station_scan(wc_in.id, '126100000009')
            self.assertEqual((r2['action'], r2['order_id']), ('leave', order_a.id))
            r3 = Station.sn_station_scan(wc_in.id, '126100000010')
            self.assertEqual((r3['action'], r3['order_id']), ('leave', order_a.id))
            r4 = Station.sn_station_scan(wc_in.id, order_a.name)
            self.assertEqual(r4['action'], 'select_order')

    def test_enter_next_ng_end_and_retest_ledger(self):
        # spec: station-pass-history/spec/过站扫码即立历史行（在制立行）/投入站首扫立行
        # spec: station-pass-history/spec/过站扫码即立历史行（在制立行）/中间站接板扫码
        # spec: station-pass-history/spec/出站回填既有行（不再新建）/接板拉出回填 ok
        # spec: station-pass-history/spec/出站回填既有行（不再新建）/NG 两段扫码回填
        # spec: station-pass-history/spec/出站回填既有行（不再新建）/尾站确认回填
        # spec: station-pass-history/spec/出站回填既有行（不再新建）/复测多腿共存
        order = self._make_station_order(qty=10)

        with self.subTest('first enter creates in_progress row'):
            s1 = order.scan_enter('126100000001', self.wc_a)
            rows = self._rows(s1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows.result, 'in_progress')
            self.assertTrue(rows.in_date)
            self.assertFalse(rows.out_date)
            self.assertFalse(rows.operator_code)
            self.assertEqual(rows.route_operation_id.operation_id, self.op_a)

        with self.subTest('leave backfills same row and next station parks'):
            s2 = order.scan_enter('126100000002', self.wc_a)
            row_a_id = self._rows(s2, self.op_a).id
            order.leave_station(s2, 'ok')
            order.scan_enter('126100000002', self.wc_b)
            row_a = self._rows(s2, self.op_a)
            self.assertEqual((len(row_a), row_a.id, row_a.result), (1, row_a_id, 'ok'))
            self.assertTrue(row_a.out_date)
            row_b = self._rows(s2, self.op_b)
            self.assertEqual(row_b.result, 'in_progress')
            self.assertFalse(row_b.out_date)

        with self.subTest('NG backfills defect on same row and retest legs coexist'):
            s3 = self._pass(order, self.wc_a, '126100000004', 'ok')
            order.scan_enter('126100000004', self.wc_b)
            pending_id = self._rows(s3, self.op_b).id
            order.leave_station(s3, 'ng', ng_defect=self.defect_code)
            row = self.env['sn.wsd.serial.operation.history'].browse(pending_id)
            self.assertEqual(row.result, 'ng')
            self.assertEqual(row.defect_code_id, self.defect_code)
            self.assertEqual(self._rows(s3, self.op_b).ids, [pending_id])
            order.scan_enter('126100000004', self.wc_b)
            self.assertEqual(self._rows(s3, self.op_b).mapped('result'), ['ng', 'in_progress'])
            order.leave_station(s3, 'ok')
            self.assertEqual(self._rows(s3, self.op_b).mapped('result'), ['ng', 'ok'])

        with self.subTest('end operation finishes, counts output, and seals SN'):
            s4 = self._walk_to(order, '126100000005', 'c')
            order.scan_enter('126100000005', self.wc_c)
            self.assertTrue(order.leave_station(s4, 'ok'))
            self.assertEqual(self._rows(s4, self.op_c).result, 'ok')
            self.assertGreaterEqual(order.x_output_qty, 1.0)
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000005', self.wc_a)

    def test_scrap_backfills_seals_and_creates_native_scrap(self):
        # spec: station-pass-history/spec/出站回填既有行（不再新建）/报废回填
        product = self._make_scrap_product()
        order = self._make_station_order(qty=4, product=product)
        self._stock_line_side(order)
        serial = order.scan_enter('126100000006', self.wc_a)
        with self.assertRaises(ValidationError):
            order.leave_station(serial, 'scrap')  # reason mandatory
        order.leave_station(serial, 'scrap', scrap_reason=self.scrap_reason)
        self.assertEqual(self._rows(serial, self.op_a).result, 'scrap')
        op_row = self._rop(order, self.op_a)
        self.assertEqual(op_row.x_scrap_qty, 1.0)
        self.assertEqual(op_row.x_ng_qty, 0)
        self.assertAlmostEqual(op_row.x_yield_rate, 0.0)
        scrap = self.env['stock.scrap'].search([('origin', '=', order.name)])
        self.assertEqual(len(scrap), 1)
        self.assertEqual(scrap.scrap_qty, 2.0)
        self.assertEqual(scrap.state, 'done')
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000006', self.wc_a)

    def test_in_progress_invisible_to_gates_reachability_and_output(self):
        # spec: station-pass-history/spec/过站扫码即立历史行（在制立行）/进站被拦不立行
        # spec: station-pass-history/spec/完成态语义对在制行不可见/次数上限不计在制腿
        # spec: station-pass-history/spec/完成态语义对在制行不可见/产出与计件口径不变
        order = self._make_station_order(qty=10)

        with self.subTest('blocked enter (repair freeze) writes no row or WIP'):
            s_blk = self.env['sn.wsd.serial.identity'].create({
                'name': '126100000008', 'company_id': self.company.id})
            self.env['sn.wsd.repair.order'].create({
                'serial_identity_id': s_blk.id, 'serial_no': '126100000008',
                'mes_order_id': order.id,
                'route_operation_id': self._rop(order, self.op_a).id,
                'defect_code_id': self.defect_code.id,
                'defect_line_ids': [(0, 0, {
                    'defect_code_id': self.defect_code.id, 'qty': 1})],
            })
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000008', self.wc_a)
            self.assertFalse(self._rows(s_blk))
            self.assertFalse(self.env['sn.wsd.serial.wip'].search([
                ('serial_identity_id', '=', s_blk.id)]))

        with self.subTest('in_progress does not unlock successor or count output'):
            s_wip = order.scan_enter('126100000010', self.wc_a)
            self.assertNotIn(
                self._rop(order, self.op_b).id,
                order.get_reachable_operations(s_wip).ids)
            self.assertEqual(order.x_output_qty, 0.0)

        with self.subTest('WIP guard fires before cap; completed B counts output'):
            s_ok = self._pass(order, self.wc_a, '126100000009', 'ok')
            order.scan_enter('126100000009', self.wc_b)
            with self.assertRaises(ValidationError) as ctx:
                order.scan_enter('126100000009', self.wc_b)
            self.assertIn('must leave that station first', str(ctx.exception))
            order.leave_station(s_ok, 'ok')
            self.assertEqual(order.x_output_qty, 1.0)

    def test_station_wip_ordering_and_dwell_hours(self):
        # spec: station-pass-history/spec/在制查询入口/按单按工序看在制清单, station-pass-history/spec/在制查询入口/在制徽标与置顶
        # spec: station-pass-history/spec/站上停留时长可见/已完成行停留时长, station-pass-history/spec/站上停留时长可见/在制行实时时长
        order = self._make_station_order()
        with freeze_time('2020-03-01 08:00:00'):
            serial = order.scan_enter('126100000015', self.wc_a)
        with freeze_time('2020-03-01 09:30:00'):
            order.leave_station(serial, 'ok')
        row_a = self._rows(serial, self.op_a)
        self.assertAlmostEqual(row_a.x_dwell_hours, 1.5, places=4)
        self.assertEqual(row_a.x_wip_dwell_hours, 0.0)
        with freeze_time('2020-03-01 10:00:00'):
            order.scan_enter('126100000015', self.wc_b)
        with freeze_time('2020-03-01 12:00:00'):
            row_b = self._rows(serial, self.op_b)
            self.assertAlmostEqual(row_b.x_wip_dwell_hours, 2.0, places=4)
            self.assertEqual(row_b.x_dwell_hours, 0.0)
        # default order places in_progress (NULL out_date) on top
        all_rows = self.env['sn.wsd.serial.operation.history'].search([
            ('serial_identity_id', '=', serial.id)])
        self.assertEqual(all_rows[:1].result, 'in_progress')
        wip_rows = self.env['sn.wsd.serial.operation.history'].search([
            ('mes_order_id', '=', order.id),
            ('route_operation_id', '=', self._rop(order, self.op_b).id),
            ('result', '=', 'in_progress'),
        ])
        self.assertEqual(wip_rows.mapped('serial_identity_id'), serial)

    def test_consumers_exclude_in_progress_and_clear_pass(self):
        # spec: station-pass-history/spec/完成态语义对在制行不可见/产出与计件口径不变
        # spec: station-pass-history/spec/相邻消费方口径/清除过站含在制行
        # spec: station-pass-history/spec/相邻消费方口径/抽样批量源排除在制
        order = self._make_station_order(qty=6)
        # SN1: A ok, B ng, then B in_progress -> yield/pending/lot_qty ignore in_progress
        s1 = self._pass(order, self.wc_a, '126100000016', 'ok')
        self._pass(order, self.wc_b, '126100000016', 'ng')
        order.scan_enter('126100000016', self.wc_b)
        rop_b = self._rop(order, self.op_b)
        self.assertEqual((rop_b.x_ok_qty, rop_b.x_ng_qty), (0, 1))
        self.assertAlmostEqual(rop_b.x_yield_rate, 0.0)
        self.assertFalse(self.env['sn.wsd.repair.pending'].search([
            ('serial_name', '=', '126100000016')]))
        scheme = self.env['sn.wsd.quality.inspection.scheme'].create({
            'name': 'PHL LOT', 'code': 'PHLLOT', 'inspection_type': 'iqc',
            'lot_qty_source': 'mes_order',
        })
        # 2 completed rows (A ok + B ng); B in_progress must be excluded (not 3)
        self.assertEqual(
            scheme._get_lot_qty_from_values({'mes_order_id': order.id}), 2)
        # clear pass removes both completed and in_progress rows + WIP
        cleared = order.action_clear_station_pass(s1)
        self.assertEqual(cleared, 3)  # A ok + B ng + B in_progress
        self.assertFalse(self._rows(s1))
        self.assertFalse(self.env['sn.wsd.serial.wip'].search([
            ('serial_identity_id', '=', s1.id)]))

    def test_big_screen_window_excludes_in_progress(self):
        """spec: station-pass-history/spec/相邻消费方口径/大屏分析报表窗口不被在制挤占"""
        service = self.env['sn.wsd.mes.dashboard.service']
        before = service.get_big_screen_data()['summary']['today_output_total']
        order = self._make_station_order(qty=60)
        self._pass(order, self.wc_a, '126100000019', 'ok')
        for i in range(50):
            order.scan_enter('1261000001%02d' % i, self.wc_a)
        after = service.get_big_screen_data()['summary']['today_output_total']
        self.assertEqual(after, before + 1)

    def test_repair_cutoff_with_in_progress_row(self):
        # spec: station-pass-history/spec/完成态语义对在制行不可见/维修截断遇在制行不崩
        order = self._make_station_order()
        sn = '126100000021'
        with freeze_time('2020-02-01 08:00:00', auto_tick_seconds=1):
            self.op_b.x_max_test_count = 2
            self._pass(order, self.wc_a, sn, 'ok')
            serial = self._pass(order, self.wc_b, sn, 'ng')
            self._pass(order, self.wc_b, sn, 'ng')
            self._close_repair(
                serial, sn, order, self._rop(order, self.op_b),
                self._rop(order, self.op_b))
        serial = self._pass(order, self.wc_b, sn, 'ok')
        # stray in_progress row with NULL out_date must not crash or consume cap
        self.env['sn.wsd.serial.operation.history'].create({
            'serial_identity_id': serial.id,
            'mes_order_id': order.id,
            'route_operation_id': self._rop(order, self.op_b).id,
            'result': 'in_progress',
            'in_date': fields.Datetime.now(),
        })
        order.scan_enter(sn, self.wc_b)
        self.assertEqual(
            self._rows(serial, self.op_b).mapped('result'),
            ['ng', 'ng', 'ok', 'in_progress', 'in_progress'])


@tagged('post_install', '-at_install')
class TestStationPassCountAndQuota(MesStationCommon):
    """过站总次数、尾站一次、维修截断与回流可达性、投入台数配额。"""

    def test_pass_cap_mid_exit_and_min_one(self):
        # spec: ng-rework/spec/NG 后可直接重过同工序（重入放宽）/NG 后重扫入站成功
        # spec: ng-rework/spec/NG 后可直接重过同工序（重入放宽）/OK 后可再次入站（非尾站）
        # spec: ng-rework/spec/NG 后可直接重过同工序（重入放宽）/OK 后仍不可重入
        order = self._make_station_order(qty=10)

        with self.subTest('max_test_count >= 1'):
            with self.assertRaises(ValidationError):
                self.op_b.x_max_test_count = 0
            self.op_b.x_max_test_count = 3

        with self.subTest('mid op cap counts OK+NG and OK does not seal'):
            sn1 = '126100000001'
            self._pass(order, self.wc_a, sn1, 'ok')
            self._pass(order, self.wc_b, sn1, 'ng')
            self._pass(order, self.wc_b, sn1, 'ok')
            serial1 = self._pass(order, self.wc_b, sn1, 'ok')
            self.assertEqual(
                len(self._rows(serial1, self.op_b, result='ok')), 2)
            with self.assertRaises(ValidationError):
                self._pass(order, self.wc_b, sn1, 'ng')

        with self.subTest('exit op capped at 1 despite config=3'):
            sn2 = '126100000003'
            self._walk_to(order, sn2, 'c')
            self._pass(order, self.wc_c, sn2, 'ng')
            with self.assertRaises(ValidationError):
                self._pass(order, self.wc_c, sn2, 'ok')

    def test_repair_cutoff_refills_and_upstream_reachability(self):
        # spec: ng-rework/spec/NG 后可直接重过同工序（重入放宽）/多 ng 与 ok 共存
        order = self._make_station_order(qty=10)

        with self.subTest('repair cutoff refills counter on same op'):
            sn1 = '126100000004'
            with freeze_time('2020-01-01 08:00:00', auto_tick_seconds=1):
                self.op_b.x_max_test_count = 2
                self._pass(order, self.wc_a, sn1, 'ok')
                self._pass(order, self.wc_b, sn1, 'ng')
                serial = self._pass(order, self.wc_b, sn1, 'ng')
                with self.assertRaises(ValidationError):
                    self._pass(order, self.wc_b, sn1, 'ng')
                self._close_repair(
                    serial, sn1, order, self._rop(order, self.op_b),
                    self._rop(order, self.op_b))
            serial = self._pass(order, self.wc_b, sn1, 'ok')
            self.assertEqual(len(self._rows(serial, self.op_b, result='ng')), 2)
            self.op_b.x_max_test_count = 3

        with self.subTest('upstream repair return enforces strict reachability'):
            sn2 = '126100000005'
            with freeze_time('2020-01-01 09:00:00', auto_tick_seconds=1):
                self._walk_to(order, sn2, 'c')
                serial = self._pass(order, self.wc_c, sn2, 'ng')
                self._close_repair(
                    serial, sn2, order, self._rop(order, self.op_c),
                    self._rop(order, self.op_b))
            with self.assertRaises(ValidationError):
                order.scan_enter(sn2, self.wc_a)
            with self.assertRaises(ValidationError):
                order.scan_enter(sn2, self.wc_c)
            self._pass(order, self.wc_b, sn2, 'ok')
            self._pass(order, self.wc_c, sn2, 'ok')

    def test_pending_list_last_ng_only_and_dedup_stats(self):
        order = self._make_station_order()
        sn1 = '126100000006'
        self._pass(order, self.wc_a, sn1, 'ok')
        for _ in range(3):
            self._pass(order, self.wc_b, sn1, 'ng')
        pending = self.env['sn.wsd.repair.pending'].search([('serial_name', '=', sn1)])
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending.pass_count, pending.pass_cap, pending.last_result), (3, 3, 'ng'))

        sn2 = '126100000007'
        self._pass(order, self.wc_a, sn2, 'ok')
        for _ in range(3):
            self._pass(order, self.wc_b, sn2, 'ok')
        self.assertFalse(self.env['sn.wsd.repair.pending'].search([('serial_name', '=', sn2)]))
        # B is output op: 3 OK passes on same SN count as 1 output
        self.assertEqual(order.x_output_qty, 1.0)
        rop_b = self._rop(order, self.op_b)
        self.assertEqual((rop_b.x_ok_qty, rop_b.x_ng_qty), (1, 1))

    def test_feed_quota_cap_reentry_scrap_and_clear(self):
        with self.subTest('new SN blocked at planned_qty; reentry allowed; clear frees quota'):
            order = self._make_station_order(qty=2)
            s1 = self._pass(order, self.wc_a, '126100000001', 'ok')
            s2 = self._pass(order, self.wc_a, '126100000002', 'ok')
            with self.assertRaises(ValidationError) as exc:
                order.scan_enter('126100000003', self.wc_a)
            self.assertIn('scheduled quantity', str(exc.exception))
            self.assertEqual(order.x_input_qty, 2.0)
            # already-fed board re-enters B fine
            self._pass(order, self.wc_b, '126100000001', 'ng')
            self._pass(order, self.wc_b, '126100000001', 'ok')
            # clearing pass frees quota for a new board
            order.action_clear_station_pass(s2)
            self._pass(order, self.wc_a, '126100000003', 'ok')
            order.action_offline()

        with self.subTest('scrap consumes feed quota'):
            product = self._make_scrap_product('P-FEEDQ-SCRAP')
            order = self._make_station_order(qty=2, product=product)
            scrapped = order.scan_enter('126100000006', self.wc_a)
            order.leave_station(scrapped, 'scrap', scrap_reason=self.scrap_reason)
            self._pass(order, self.wc_a, '126100000007', 'ok')
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000008', self.wc_a)


@tagged('post_install', '-at_install')
class TestBatchPass(MesStationCommon):
    """批量过站（行政过站）：正常过站、严禁越过未判定在制、原子回滚、四禁位与日志审计。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # 产出统计挂尾站 C，确保 B 是普通中间工序
        cls.stn_route.x_daily_output_operation_id = cls.op_c.id

    def _batch(self, order, rop, serials, reason='equipment_failure'):
        return order.action_batch_pass_station(
            [s.id for s in serials], rop, reason, note='test')

    def test_batch_pass_target_and_audit_log(self):
        order = self._make_station_order(qty=20)
        rop_b, rop_c = self._rop(order, self.op_b), self._rop(order, self.op_c)
        serials = [self._walk_to(order, f'12610000001{i}', 'b') for i in range(5)]
        receipt = self._batch(order, rop_b, serials, reason='outsourcing')
        self.assertEqual(receipt['passed'], 5)
        log = self.env['sn.wsd.batch.pass.log'].browse(receipt['log_id'])
        self.assertEqual((log.serial_count, log.reason, len(log.history_ids)), (5, 'outsourcing', 5))
        with self.assertRaises(AccessError):
            log.unlink()
        for serial in serials:
            row = self._rows(serial, self.op_b, order=order, result='ok')
            self.assertEqual(len(row), 1)
            self.assertEqual(row.x_batch_pass_log_id, log)
            self.assertFalse(self._rows(serial, self.op_c, order=order, result='ok'))
            self.assertFalse(self.env['sn.wsd.serial.wip'].search([
                ('serial_identity_id', '=', serial.id)]))
        # physical pass stays unmarked and distinguishable
        physical = self._walk_to(order, '126100000107', 'b')
        self._pass(order, self.wc_b, '126100000107', 'ok')
        self.assertFalse(
            self._rows(physical, self.op_b, order=order, result='ok').x_batch_pass_log_id)

    def test_batch_pass_unjudged_and_atomic_rollback(self):
        order = self._make_station_order(qty=20)
        rop_a, rop_b = self._rop(order, self.op_a), self._rop(order, self.op_b)

        with self.subTest('no bridge over unjudged in_progress operation'):
            serial = order.scan_enter('126100000101', self.wc_a)
            reason = order._batch_pass_block_reason(serial, rop_b)
            self.assertIn('decision pending', reason)
            with self.assertRaises(ValidationError):
                with self.cr.savepoint():
                    self._batch(order, rop_b, [serial])
            self.assertFalse(self._rows(serial, self.op_b, order=order, result='ok'))
            wip = self.env['sn.wsd.serial.wip'].search([
                ('serial_identity_id', '=', serial.id)])
            self.assertEqual(wip.route_operation_id, rop_a)

        with self.subTest('single failure rolls back entire batch and log'):
            sn_ok = self._walk_to(order, '126100000103', 'b')
            sn_far = self._walk_to(order, '126100000104', 'c')
            with self.assertRaises(ValidationError):
                with self.cr.savepoint():
                    self._batch(order, rop_b, [sn_ok, sn_far])
            self.assertFalse(self._rows(sn_ok, self.op_b, order=order, result='ok'))
            self.assertFalse(self.env['sn.wsd.serial.wip'].search([
                ('serial_identity_id', '=', sn_ok.id)]))
            self.assertFalse(self.env['sn.wsd.batch.pass.log'].search([
                ('mes_order_id', '=', order.id)]))

    def test_batch_pass_restrictions_and_pass_limit(self):
        order = self._make_station_order(qty=20)
        rop_a = self._rop(order, self.op_a)
        rop_b = self._rop(order, self.op_b)
        rop_c = self._rop(order, self.op_c)

        with self.subTest('entry, exit, material op blocked; plain mid op allowed'):
            with self.assertRaises(ValidationError):
                order._batch_pass_gate_checks(rop_a)
            with self.assertRaises(ValidationError):
                order._batch_pass_gate_checks(rop_c)
            order.x_mes_route_id.x_material_operation_id = rop_b
            with self.assertRaises(ValidationError):
                order._batch_pass_gate_checks(rop_b)
            order.x_mes_route_id.x_material_operation_id = False
            order._batch_pass_gate_checks(rop_b)

        with self.subTest('pass-limit exhausted board reported in block reason'):
            self.op_b.x_max_test_count = 1
            serial = self._walk_to(order, '126100000105', 'b')
            self._pass(order, self.wc_b, '126100000105', 'ok')
            self._pass(order, self.wc_a, '126100000105', 'ok')
            reason = order._batch_pass_block_reason(serial, rop_b)
            self.assertIn('pass limit', reason)
