"""Device-API tests on the lean MES kernel bridge (Phase 2).

Wire contracts are frozen: every endpoint keeps its URL, JSON field names
and response shell; HTTP answers are always 200 and the outcome is graded
on the numeric business code of the body. Business side effects land on
mes_core / mes_qms / mes_barcode_label models.
"""

import json
from datetime import datetime

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes
from odoo.addons.sn_wsd_api.models.api_scan_pass import (
    ApiBadRequest,
    ApiForbidden,
    ApiNotFound,
    ApiUnauthorized,
    ApiUnprocessable,
)


class MesApiFixture:
    """Shared device-API environment (service tests + HTTP wire tests).

    A two-node MES route (API-IN start -> API-OUT) on one manufacturing
    order, two stations, one operator, one defect dictionary. Each node
    runs an operation template and each station carries the template it
    may run (operation_template_ids gates station passes). The company
    resolves through company_registry='HQ' (M_DATA_AUTH)."""

    @classmethod
    def _setup_fixture(cls):
        cls.company = cls.env.company
        # M_DATA_AUTH resolves companies through company_registry
        cls.company.company_registry = 'HQ'
        # devices read Chinese error messages: activate the language so
        # the zh_CN po terms actually render over HTTP (test databases
        # usually ship with English only)
        zh = cls.env['res.lang'].with_context(active_test=False).search(
            [('code', '=', 'zh_CN')], limit=1)
        if zh and not zh.active:
            zh.active = True
        cls.product = cls.env['product.product'].create({
            'name': 'API Product', 'default_code': 'APIPROD',
            'type': 'consu', 'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'API Route', 'code': 'APIRT', 'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        Template = cls.env['mes.operation.template']
        cls.tpl_in = Template.create({
            'code': 'API-IN', 'name': 'API-IN', 'node_type': 'start',
            'company_id': cls.company.id,
        })
        cls.tpl_out = Template.create({
            'code': 'API-OUT', 'name': 'API-OUT', 'node_type': 'normal',
            'company_id': cls.company.id,
        })
        Workcenter = cls.env['mrp.workcenter']
        cls.wc_in = Workcenter.create({
            'name': 'API-WC-IN', 'code': 'APIWCIN', 'station_code': 'APIWCIN',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_in.id])],
        })
        cls.wc_out = Workcenter.create({
            'name': 'API-WC-OUT', 'code': 'APIWCOUT',
            'station_code': 'APIWCOUT', 'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_out.id])],
        })
        Node = cls.env['mes.route.node']
        cls.node_in = Node.create({
            'route_id': cls.route.id, 'sequence': 10, 'code': 'API-IN',
            'name': 'API-IN', 'node_type': 'start',
            'template_id': cls.tpl_in.id,
        })
        cls.node_out = Node.create({
            'route_id': cls.route.id, 'sequence': 20, 'code': 'API-OUT',
            'name': 'API-OUT', 'node_type': 'normal',
            'template_id': cls.tpl_out.id,
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_in.id,
            'to_node_id': cls.node_out.id,
            'condition_type': 'pass',
        })
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 100,
            'date_start': datetime(2026, 6, 1, 8, 0, 0),
            'mes_route_id': cls.route.id, 'company_id': cls.company.id,
        })
        cls.mo.action_confirm()
        cls.employee = cls.env['hr.employee'].search(
            [('barcode', '=', 'APIOP')], limit=1) or cls.env[
            'hr.employee'].create({'name': 'API Op', 'barcode': 'APIOP'})
        cls.defect = cls.env['mes.defect.code'].create({
            'name': 'API Defect', 'code': 'APID', 'category': 'other',
        })
        cls.defect2 = cls.env['mes.defect.code'].create({
            'name': 'API Defect 2', 'code': 'APID2', 'category': 'other',
        })
        cls.service = cls.env['sn.wsd.api.service']

    @classmethod
    def _issue_units(cls, sns):
        """Draw the suite's SNs up front through the issuance path
        (next-sn contract): scan-pass resolves existing SNs strictly since
        e9f424c, so a device must hold an issued SN before scanning."""
        for sn in sns:
            cls.service._resolve_or_create_unit(sn, cls.wc_in, cls.company)

    def _payload(self, **kw):
        payload = {
            'M_DATA_AUTH': 'HQ',
            'M_SN': '126110000001',
            'M_WORK_STATIONSN': 'APIWCIN',
            'M_EMP': 'APIOP',
            'M_TEST_RESULT': 'OK',
        }
        payload.update(kw)
        return payload

    def _unit(self, sn):
        return self.env['mes.unit'].sudo().search(
            [('sn', '=', sn)], limit=1)

    def _pass_logs(self, sn):
        return self.env['mes.pass.log'].sudo().search([
            ('unit_id.sn', '=', sn)], order='id asc')

    def _test_record(self, sn):
        return self.env['mes.test.record'].sudo().search([
            ('unit_id.sn', '=', sn)], order='id desc', limit=1)


@tagged('post_install', '-at_install')
class TestScanPass(MesApiFixture, TransactionCase):
    """Device-API scan-pass bridged on mes.unit.action_pass."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        cls._issue_units([
            '126110000001', '126110000002', '126110000003', '126110000004',
            '126110000005', '126110000006', '126110000007', '126110000008',
            '126110000009', '126110000010', '126110000011', '126110000012',
            '126110000013', '126110000071', '126110001002', '126110001003',
            '126110001004', '126110001005', '126110001006', '126110000601',
            '226110000101',
        ])

    def test_01_validation_gates(self):
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_DATA_AUTH=''))
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_DATA_AUTH='GHOST-ORG'))
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_EMP='nobody'))
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_WORK_STATIONSN='NOPE'))
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_TEST_RESULT='MAYBE'))
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(M_SN=''))

    def test_02_issued_sn_first_pass_writes_pass_log(self):
        result = self.service.scan_pass(self._payload())
        self.assertTrue(result['ok'])
        self.assertEqual(result['sn'], '126110000001')
        self.assertEqual(result['panel_qty'], 1)
        self.assertFalse(result['finished'])
        # the SN was issued up front (next-sn contract); the first scan
        # moves the pre-issued unit through the start node
        unit = self._unit('126110000001')
        self.assertEqual(unit.mo_id, self.mo)
        self.assertEqual(unit.product_id, self.product)
        self.assertEqual(unit.current_node_id, self.node_in)
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.allowed_next_node_ids, self.node_out)
        logs = self._pass_logs('126110000001')
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs.node_id, self.node_in)
        self.assertEqual(logs.workcenter_id, self.wc_in)
        self.assertEqual(logs.result, 'pass')
        self.assertTrue(result['test_result_id'])

    def test_03_full_route_finishes_the_unit(self):
        self.service.scan_pass(self._payload(M_SN='126110000002'))
        result = self.service.scan_pass(self._payload(
            M_SN='126110000002', M_WORK_STATIONSN='APIWCOUT'))
        self.assertTrue(result['ok'])
        self.assertTrue(result['finished'])
        self.assertEqual(self._unit('126110000002').state, 'done')

    def test_04_ng_blocks_unit_and_creates_repair(self):
        result = self.service.scan_pass(self._payload(
            M_SN='126110000003', M_TEST_RESULT='NG', M_STR2='APID'))
        self.assertTrue(result['ok'])
        unit = self._unit('126110000003')
        self.assertEqual(unit.state, 'ng')
        logs = self._pass_logs('126110000003')
        self.assertEqual(logs.result, 'fail')
        # fail without a fail edge routes to the repair order with the
        # primary dictionary defect
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', unit.id)])
        self.assertEqual(len(repair), 1)
        self.assertEqual(repair.defect_code_id, self.defect)
        self.assertEqual(repair.trigger_node_id, self.node_in)

    def test_05_test_items_and_raw_payload(self):
        detail = [
            {'item_name': 'ACV', 'low_limit': '220', 'up_limit': '230',
             'item_value': '225.1', 'item_result': 'OK'},
            {'item_name': 'I_MAX', 'low_limit': '0', 'up_limit': '10',
             'item_value': '12', 'item_result': 'NG'},
        ]
        result = self.service.scan_pass(self._payload(
            M_SN='126110000004', M_DEVICE_SN='DEV-01', M_TOOLING='T-1|T-2',
            M_TEST_DETAIL=detail))
        self.assertTrue(result['ok'])
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(record.equipment_code, 'DEV-01')
        self.assertEqual(record.node_id, self.node_in)
        self.assertEqual(record.result, 'pass')
        # parsed test items land on the kernel test record
        items = record.item_ids
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].item_code, 'ACV')
        self.assertAlmostEqual(items[0].lower_limit, 220.0)
        self.assertAlmostEqual(items[0].upper_limit, 230.0)
        self.assertAlmostEqual(items[0].measured_val, 225.1)
        self.assertEqual(items[0].item_result, 'pass')
        self.assertEqual(items[1].item_result, 'fail')
        # the verbatim wide payload survives on the raw record
        raw = json.loads(record.raw_json)
        self.assertEqual(raw['M_DEVICE_SN'], 'DEV-01')
        self.assertEqual(raw['M_TOOLING'], 'T-1|T-2')

    def test_06_multi_defect_codes_first_is_primary(self):
        # 设备报文 M_STR2 可带多个不良码（;／；分隔）：未知码放行（设备
        # 通道不校验字典），第一个能解析的码作主码
        result = self.service.scan_pass(self._payload(
            M_SN='126110000005', M_TEST_RESULT='NG',
            M_STR2='APID; APID2；NOPE'))
        self.assertTrue(result['ok'])
        unit = self._unit('126110000005')
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', unit.id)])
        self.assertEqual(repair.defect_code_id, self.defect)
        raw = json.loads(self._test_record('126110000005').raw_json)
        self.assertEqual(raw['M_STR2'], 'APID; APID2；NOPE')

    def test_07_all_defects_unknown_tolerated(self):
        result = self.service.scan_pass(self._payload(
            M_SN='126110000006', M_TEST_RESULT='NG',
            M_STR2='NOPE1;NOPE2'))
        self.assertTrue(result['ok'])
        unit = self._unit('126110000006')
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', unit.id)])
        self.assertFalse(repair.defect_code_id)

    def test_08_nameplate_bind_verify_and_resolve(self):
        # M_STR1 -> external nameplate SN on the unit (audit logged)
        self.service.scan_pass(self._payload(
            M_SN='126110000007', M_STR1='NP-API-1'))
        unit = self._unit('126110000007')
        self.assertEqual(unit.external_sn, 'NP-API-1')
        binding_logs = self.env['mes.code.binding.log'].sudo().search([
            ('unit_id', '=', unit.id), ('action', '=', 'bind_nameplate')])
        self.assertEqual(len(binding_logs), 1)
        # a nameplate scanned as M_SN resolves to the machine unit
        result = self.service.scan_pass(self._payload(
            M_SN='NP-API-1', M_WORK_STATIONSN='APIWCOUT'))
        self.assertEqual(result['sn'], '126110000007')
        self.assertTrue(result['finished'])
        # re-reporting the same nameplate with another pass is a
        # verification: no new binding row
        self.service.scan_pass(self._payload(
            M_SN='126110000071', M_STR1='NP-API-2'))
        unit_v = self._unit('126110000071')
        logs_before = self.env['mes.code.binding.log'].sudo().search_count([
            ('unit_id', '=', unit_v.id)])
        self.service.scan_pass(self._payload(
            M_SN='126110000071', M_STR1='NP-API-2'))
        self.assertEqual(self.env['mes.code.binding.log'].sudo(
        ).search_count([('unit_id', '=', unit_v.id)]), logs_before)
        self.assertEqual(unit_v.external_sn, 'NP-API-2')

    def test_09_nameplate_swap_rebind(self):
        self.service.scan_pass(self._payload(
            M_SN='126110000008', M_STR1='NP-SWAP'))
        unit = self._unit('126110000008')
        # a different nameplate swaps through the kernel's controlled
        # rebind while the unit progresses to the next station
        self.service.scan_pass(self._payload(
            M_SN='126110000008', M_WORK_STATIONSN='APIWCOUT',
            M_STR1='NP-SWAP-2'))
        self.assertEqual(unit.external_sn, 'NP-SWAP-2')
        # the old nameplate was voided, not silently forgotten
        unbind_logs = self.env['mes.code.binding.log'].sudo().search([
            ('unit_id', '=', unit.id),
            ('action', '=', 'unbind_nameplate')])
        self.assertEqual(len(unbind_logs), 1)
        self.assertEqual(unbind_logs.disposition, 'void')
        self.assertEqual(unbind_logs.old_value, 'NP-SWAP')

    def test_09_nameplate_swap_rebind(self):
        self.service.scan_pass(self._payload(
            M_SN='126110000008', M_STR1='NP-SWAP'))
        unit = self._unit('126110000008')
        unit.state = 'in_progress'
        # a different nameplate swaps through the controlled rebind
        self.service.scan_pass(self._payload(
            M_SN='126110000008', M_STR1='NP-SWAP-2'))
        self.assertEqual(unit.external_sn, 'NP-SWAP-2')

    def test_10_component_binding_and_double_assembly(self):
        self.service.scan_pass(self._payload(
            M_SN='126110000009', M_MAIN_ID='CMP-API-1',
            M_MODULE_ID='CMP-API-2|CMP-API-3'))
        unit = self._unit('126110000009')
        rows = self.env['mes.unit.component'].sudo().search([
            ('parent_unit_id', '=', unit.id)])
        self.assertEqual(
            sorted(rows.mapped('component_sn')),
            ['CMP-API-1', 'CMP-API-2', 'CMP-API-3'])
        # re-report on the same parent is idempotent
        self.service.scan_pass(self._payload(
            M_SN='126110000009', M_WORK_STATIONSN='APIWCOUT',
            M_MAIN_ID='CMP-API-1'))
        self.assertEqual(self.env['mes.unit.component'].sudo(
        ).search_count([('parent_unit_id', '=', unit.id)]), 3)
        # a known unit SN binds as a child unit
        self.service.scan_pass(self._payload(M_SN='126110000010'))
        self.service.scan_pass(self._payload(
            M_SN='126110000011', M_MAIN_ID='126110000010'))
        child_row = self.env['mes.unit.component'].sudo().search([
            ('parent_unit_id', '=', self._unit('126110000011').id)])
        self.assertEqual(child_row.child_unit_id, self._unit('126110000010'))
        # 二次组装拦截：同一组件码不得装到第二个父 SN
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(
                M_SN='126110000012', M_MAIN_ID='CMP-API-1'))

    def test_11_packing(self):
        self.service.scan_pass(self._payload(
            M_SN='126110000013', M_BOX_SN='BOX-API-1'))
        unit = self._unit('126110000013')
        package = self.env['mes.package'].sudo().search([
            ('code', '=', 'BOX-API-1')])
        self.assertEqual(package.package_type, 'box')
        self.assertEqual(unit.package_id, package)
        # NG cannot pack
        with self.assertRaises(ValidationError):
            self.service._handle_packing(
                self._unit('126110000013'),
                {'M_BOX_SN': 'BOX-API-2'}, 'fail')
        # an SN packs once
        with self.assertRaises(ValidationError):
            self.service._handle_packing(
                unit, {'M_BOX_SN': 'BOX-API-2'}, 'pass')

    def test_12_resend_with_event_id_is_idempotent(self):
        # 设备重发（同一个 external_event_id）不重复过站：直接返回首发的
        # 响应，不再落第二行
        payload = self._payload(M_SN='126110001002',
                                external_event_id='EVT-API-1')
        first = self.service.scan_pass(dict(payload))
        second = self.service.scan_pass(dict(payload))
        self.assertEqual(first, second)
        self.assertEqual(len(self._pass_logs('126110001002')), 1)
        self.assertEqual(self.env['sn.wsd.api.event'].sudo().search_count([
            ('external_event_id', '=', 'EVT-API-1')]), 1)

    def test_13_anti_bounce_duplicate_scan(self):
        # 同站同 SN 连续两次上报：内核防抖返回 duplicate，响应仍成功
        first = self.service.scan_pass(self._payload(M_SN='126110001003'))
        second = self.service.scan_pass(self._payload(M_SN='126110001003'))
        self.assertTrue(second['ok'])
        self.assertEqual(
            second['test_result_id'], first['test_result_id'])
        self.assertEqual(len(self._pass_logs('126110001003')), 1)

    def test_14_unknown_sn_rejects_skip_ahead(self):
        # 首扫不得跳过起始工序（anti-skip 是内核核心规则）；生产环境整笔
        # 回滚（控制器 rollback），这里断言过站零落库
        with self.assertRaises(UserError):
            self.service.scan_pass(self._payload(
                M_SN='126110001004', M_WORK_STATIONSN='APIWCOUT'))
        self.assertFalse(self._pass_logs('126110001004'))

    def test_15_company_resolution(self):
        """M_DATA_AUTH maps to companies through company_registry; a SN
        owned by another company is rejected instead of forked."""
        self.assertEqual(
            self.service._resolve_company('HQ'), self.company)
        other = self.env['res.company'].create({
            'name': 'API Other Co', 'company_registry': 'ORG2'})
        self.assertEqual(self.service._resolve_company('ORG2'), other)
        self.service.scan_pass(self._payload(M_SN='126110000601'))
        self.assertEqual(self._unit('126110000601').company_id,
                         self.company)
        with self.assertRaises(ValidationError):
            self.service.scan_pass(self._payload(
                M_SN='126110000601', M_DATA_AUTH='ORG2'))

    def test_16_scan_station_stamp(self):
        # 每个工位只写自己的那一行：首扫完成首工序，次扫带上真实工位
        self.service.scan_pass(self._payload(M_SN='226110000101'))
        self.service.scan_pass(self._payload(
            M_SN='226110000101', M_WORK_STATIONSN='APIWCOUT'))
        logs = self._pass_logs('226110000101')
        self.assertEqual(logs.mapped('workcenter_id'),
                         self.wc_in + self.wc_out)
        self.assertEqual(logs.mapped('node_id'), self.node_in + self.node_out)

    def test_17_live_mo_resolution(self):
        self.assertEqual(
            self.service._find_live_mo(self.wc_in, self.company), self.mo)
        self.wc_in.current_mo_id = self.mo.id
        self.assertEqual(
            self.service._find_live_mo(self.wc_in, self.company), self.mo)
        # a station with no order running through it -> business 1023
        ghost_wc = self.env['mrp.workcenter'].create({
            'name': 'GHOST', 'station_code': 'GHOSTWC', 'wc_type': 'station',
        })
        with self.assertRaises(ValidationError):
            self.service._find_live_mo(ghost_wc, self.company)

    def test_18_legacy_text_test_detail(self):
        result = self.service.scan_pass(self._payload(
            M_SN='126110001005',
            M_TEST_DETAIL='ACV|220|230|225.1|OK$I_MAX|0|10|12|NG'))
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(len(record.item_ids), 2)
        self.assertEqual(record.item_ids[0].item_code, 'ACV')
        self.assertEqual(record.item_ids[1].item_result, 'fail')

    def test_19_non_numeric_measured_value(self):
        result = self.service.scan_pass(self._payload(
            M_SN='126110001006',
            M_TEST_DETAIL=[{'item_name': 'FW', 'low_limit': '',
                            'up_limit': '', 'item_value': 'v1.2.3',
                            'item_result': 'OK'}]))
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(record.item_ids[0].measured_text, 'v1.2.3')
        self.assertEqual(record.item_ids[0].item_result, 'pass')


@tagged('post_install', '-at_install')
class TestAoiResults(MesApiFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        cls._issue_units(['226110000101'])

    def _aoi(self, **kw):
        payload = {
            'productSn': '126100000014',
            'machineName': 'APIWCIN',
            'type': '接口',
            'retestResult': '失数',
            'stationResult': 'OK',
            'stationInfo': 'OK:过站成功',
            'testTime': '2026-06-10T17:13:08',
            'createTime': '2026-06-10T17:13:08',
            'fileName': 'LCAO1-3',
            'operator': 'APIOP',
            'defectDetails': [],
        }
        payload.update(kw)
        return payload

    def _defect(self, confirmed='误报', code='LCAO1-3', name='反件',
                part='R101'):
        return {
            'partId': part,
            'position': 'X=12.5,Y=34.2',
            'defectCode': code,
            'defectName': name,
            'confirmedResult': confirmed,
            'imagePath': '/aoi/images/x_R101.jpg',
        }

    def test_01_ok_pass_verbatim_details(self):
        result = self.service.submit_aoi_result(self._aoi(
            productSn='126100000015',
            defectDetails=[self._defect(confirmed='误报')]))
        self.assertTrue(result['ok'])
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(record.result, 'pass')
        self.assertEqual(record.channel_no, 'LCAO1-3')
        # stationInfo rides into the pass log as its note
        self.assertEqual(record.pass_log_id.note, 'OK:过站成功')
        self.assertEqual(record.node_id, self.node_in)
        # verbatim defect line as test item + full raw payload
        item = record.item_ids
        self.assertEqual(len(item), 1)
        self.assertEqual(item.item_code, 'LCAO1-3')
        self.assertEqual(item.item_name, '反件')
        self.assertIn('R101', item.measured_text)
        self.assertEqual(item.item_result, 'pass')
        raw = json.loads(record.raw_json)
        self.assertEqual(raw['productSn'], '126100000015')
        self.assertEqual(raw['defectDetails'][0]['partId'], 'R101')

    def test_02_ng_primary_defect_from_confirmed(self):
        result = self.service.submit_aoi_result(self._aoi(
            productSn='126100000016', stationResult='NG',
            defectDetails=[
                self._defect(confirmed='误报', part='C22'),
                self._defect(confirmed='确认不良', code='APID', part='R101'),
                self._defect(confirmed='确认不良', code='OTHER', part='D5'),
            ]))
        self.assertTrue(result['ok'])
        unit = self._unit('126100000016')
        self.assertEqual(unit.state, 'ng')
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(record.result, 'fail')
        self.assertEqual(len(record.item_ids), 3)
        self.assertEqual(
            record.item_ids.filtered(
                lambda i: i.item_result == 'fail').mapped('item_code'),
            ['APID', 'OTHER'])
        # the confirmed dictionary defect drives the repair order
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', unit.id)])
        self.assertEqual(repair.defect_code_id, self.defect)

    def test_03_ng_without_confirmed_defect_allowed(self):
        # 不良代码不校验（2026-11-02 用户口径）：没有确认不良行也照收
        result = self.service.submit_aoi_result(self._aoi(
            stationResult='NG', productSn='126100000017',
            defectDetails=[self._defect(confirmed='误报')]))
        self.assertTrue(result['ok'])
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', self._unit('126100000017').id)])
        self.assertFalse(repair.defect_code_id)

    def test_04_ng_unknown_defect_code_not_linked(self):
        result = self.service.submit_aoi_result(self._aoi(
            stationResult='NG', productSn='126100000018',
            defectDetails=[self._defect(confirmed='确认不良', code='NOPE')]))
        self.assertTrue(result['ok'])
        repair = self.env['mes.repair.order'].sudo().search([
            ('unit_id', '=', self._unit('126100000018').id)])
        self.assertFalse(repair.defect_code_id)
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(record.item_ids.item_code, 'NOPE')

    def test_05_missing_required_fields(self):
        with self.assertRaises(ValidationError) as ctx:
            self.service.submit_aoi_result(self._aoi(stationInfo=''))
        self.assertEqual(str(ctx.exception), '字段：stationInfo，不能为空')
        bad_detail = self._defect(confirmed='确认不良')
        bad_detail['defectCode'] = ''
        with self.assertRaises(ValidationError) as ctx:
            self.service.submit_aoi_result(self._aoi(
                stationResult='NG', productSn='126100000019',
                defectDetails=[bad_detail]))
        self.assertEqual(
            str(ctx.exception), '字段：defectDetails[0].defectCode，不能为空')

    def test_06_result_must_be_ok_or_ng(self):
        with self.assertRaises(ValidationError):
            self.service.submit_aoi_result(self._aoi(
                stationResult='HOLD', productSn='126100000020'))

    def test_07_invalid_time_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            self.service.submit_aoi_result(self._aoi(
                testTime='2026-13-99', productSn='126100000021'))
        self.assertEqual(
            str(ctx.exception), '字段：testTime，时间格式非法，应为 ISO 8601')

    def test_08_unknown_machine_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.submit_aoi_result(self._aoi(
                machineName='NOWC', productSn='126100000022'))

    def test_09_log_code_idempotent(self):
        payload = self._aoi(productSn='126100000023', logCode='LOG-AOI-1',
                            defectDetails=[self._defect()])
        first = self.service.submit_aoi_result(dict(payload))
        second = self.service.submit_aoi_result(dict(payload))
        self.assertEqual(first, second)
        self.assertEqual(len(self._pass_logs('126100000023')), 1)
        self.assertEqual(self.env['sn.wsd.api.event'].sudo().search_count([
            ('external_event_id', '=', 'LOG-AOI-1')]), 1)

    def test_10_default_event_id_is_machine_sn_time(self):
        # no logCode: the fallback key (machine:sn:testTime) dedupes too
        payload = self._aoi(productSn='126100000024')
        first = self.service.submit_aoi_result(dict(payload))
        second = self.service.submit_aoi_result(dict(payload))
        self.assertEqual(first, second)
        self.assertEqual(len(self._pass_logs('126100000024')), 1)

    def test_11_each_station_stamps_its_own_workcenter(self):
        self.service.scan_pass(self._payload(M_SN='226110000101'))
        result = self.service.submit_aoi_result(self._aoi(
            productSn='226110000101', machineName='APIWCOUT'))
        self.assertTrue(result['ok'])
        logs = self._pass_logs('226110000101')
        self.assertEqual(logs.mapped('node_id'), self.node_in + self.node_out)
        self.assertEqual(
            logs.filtered(lambda l: l.node_id == self.node_out
                          ).workcenter_id, self.wc_out)
        self.assertTrue(result['test_result_id'])

    def test_12_test_time_honored(self):
        # offset-less device time is read as Asia/Shanghai wall clock
        result = self.service.submit_aoi_result(self._aoi(
            productSn='126100000025', testTime='2026-06-10T17:13:08+08:00'))
        record = self.env['mes.test.record'].sudo().browse(
            result['test_result_id'])
        self.assertEqual(
            fields.Datetime.to_string(record.start_time),
            '2026-06-10 09:13:08')


@tagged('post_install', '-at_install')
class TestNextSn(MesApiFixture, TransactionCase):
    """next-sn: SN pool -> barcode rule -> tracked-unit fallback."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def _call(self):
        return self.service.request_next_sn(
            {'M_DATA_AUTH': 'HQ', 'M_WORK_STATIONSN': 'APIWCIN'})

    def test_01_fallback_generates_tracked_unit(self):
        result = self._call()
        self.assertTrue(result['ok'])
        self.assertTrue(result['sn'])
        self.assertEqual(result['mes_order'], self.mo.name)
        unit = self._unit(result['sn'])
        self.assertEqual(unit.mo_id, self.mo)
        self.assertEqual(unit.state, 'new')
        # numbers never repeat
        second = self._call()
        self.assertNotEqual(second['sn'], result['sn'])

    def test_02_sn_pool_first(self):
        pool = self.env['mes.sn.pool'].create({
            'name': 'API Pool', 'code': 'APIPOOL', 'pool_type': 'sn',
            'company_id': self.company.id,
        })
        pool.action_import_lines(['POOL-SN-1', 'POOL-SN-2'])
        first = self._call()
        self.assertEqual(first['sn'], 'POOL-SN-1')
        line = self.env['mes.sn.pool.line'].sudo().search(
            [('sn', '=', 'POOL-SN-1')])
        self.assertEqual(line.state, 'assigned')
        self.assertEqual(line.mo_id, self.mo)
        second = self._call()
        self.assertEqual(second['sn'], 'POOL-SN-2')
        # pool exhausted -> fallback unit
        third = self._call()
        self.assertNotIn(third['sn'], ('POOL-SN-1', 'POOL-SN-2'))

    def test_03_barcode_rule_second(self):
        self.env['mes.barcode.rule'].create({
            'name': 'API SN Rule', 'code': 'APISNRULE', 'scene': 'sn',
            'reset_period': 'none', 'company_id': self.company.id,
            'segment_ids': [
                Command.create({
                    'segment_type': 'fixed', 'value': 'APISN',
                    'sequence': 10,
                }),
                Command.create({
                    'segment_type': 'sequence', 'padding': 4,
                    'sequence': 20,
                }),
            ],
        })
        result = self._call()
        self.assertTrue(result['sn'].startswith('APISN'))
        second = self._call()
        self.assertNotEqual(second['sn'], result['sn'])

    def test_04_gates(self):
        with self.assertRaises(ValidationError):
            self.service.request_next_sn({'M_WORK_STATIONSN': 'APIWCIN'})
        with self.assertRaises(ValidationError):
            self.service.request_next_sn({'M_DATA_AUTH': 'HQ'})
        with self.assertRaises(ValidationError):
            self.service.request_next_sn(
                {'M_DATA_AUTH': 'HQ', 'M_WORK_STATIONSN': 'NOPE'})


@tagged('post_install', '-at_install')
class TestLaserPrint(MesApiFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        # scene 'sn' default template so print tasks are recorded
        cls.template = cls.env['mes.label.template'].create({
            'name': 'API SN Label', 'code': 'APISNLABEL', 'scene': 'sn',
            'engine': 'qweb', 'is_default': True,
            'company_id': cls.company.id,
        })

    def _laser(self, **kw):
        payload = {
            'M_DATA_AUTH': 'HQ',
            'workOrderNo': self.mo.name,
            'quantity': 3,
            'operator': 'APIOP',
        }
        payload.update(kw)
        return payload

    def test_01_batch_reservation(self):
        result = self.service.submit_laser_print_request(self._laser())
        self.assertTrue(result['ok'])
        self.assertEqual(len(result['productSnList']), 3)
        self.assertEqual(result['quantity'], 3)
        self.assertEqual(result['panelQty'], 0)
        units = self.env['mes.unit'].sudo().search([
            ('sn', 'in', result['productSnList'])])
        self.assertEqual(len(units), 3)
        self.assertEqual(set(units.mapped('mo_id').ids), {self.mo.id})
        # every printed SN lands a print task on the label log
        logs = self.env['mes.label.print.log'].sudo().search([
            ('barcode_val', 'in', result['productSnList'])])
        self.assertEqual(len(logs), 3)
        self.assertEqual(set(logs.mapped('state')), {'printed'})
        self.assertEqual(logs.mapped('template_id'), self.template)

    def test_02_auto_panel_with_short_tail(self):
        result = self.service.submit_laser_print_request(
            self._laser(quantity=10, panelQty=4))
        serials = result['productSnList']
        panels = self.env['mes.unit'].sudo().search([
            ('mo_id', '=', self.mo.id), ('unit_type', '=', 'panel')],
            order='id asc')
        self.assertEqual(len(panels), 3)  # 4 + 4 + short tail 2
        self.assertEqual(
            [len(panel.child_ids) for panel in panels], [4, 4, 2])
        self.assertEqual(
            panels[0].child_ids.sorted('id').mapped('sn'), serials[0:4])
        self.assertEqual(
            panels[2].child_ids.sorted('id').mapped('sn'), serials[8:10])
        self.assertEqual(set(panels.mapped('state')), {'new'})

    def test_03_unknown_work_order(self):
        with self.assertRaises(ApiNotFound) as ctx:
            self.service.submit_laser_print_request(
                self._laser(workOrderNo='NOPE-MO'))
        self.assertIn('NOPE-MO', str(ctx.exception))

    def test_04_quantity_guards(self):
        for bad in (0, -1, 'abc', 10001):
            with self.assertRaises(ApiUnprocessable):
                self.service.submit_laser_print_request(
                    self._laser(quantity=bad))
        with self.assertRaises(ApiUnprocessable):
            self.service.submit_laser_print_request(
                self._laser(panelQty=-2))
        with self.assertRaises(ApiBadRequest):
            self.service.submit_laser_print_request(
                self._laser(M_DATA_AUTH=''))
        with self.assertRaises(ApiBadRequest):
            self.service.submit_laser_print_request(
                self._laser(workOrderNo=''))
        with self.assertRaises(ApiNotFound):
            self.service.submit_laser_print_request(
                self._laser(operator='nobody'))

    def test_05_never_repeats_across_sources(self):
        first = self.service.submit_laser_print_request(self._laser())
        again = self.service.submit_laser_print_request(
            self._laser(quantity=2))
        direct = self.mo.action_generate_mes_units(
            unit_type='pcba', prefix='API-DIRECT', qty=1)
        all_sns = (first['productSnList'] + again['productSnList']
                   + direct.mapped('sn'))
        self.assertEqual(len(all_sns), len(set(all_sns)))

    def test_06_without_template_still_reserves(self):
        self.template.active = False
        result = self.service.submit_laser_print_request(self._laser())
        self.assertEqual(len(result['productSnList']), 3)
        self.assertEqual(self.env['mes.label.print.log'].sudo(
        ).search_count([('barcode_val', 'in', result['productSnList'])]), 0)
        self.template.active = True


@tagged('post_install', '-at_install')
class TestComponentUnbindApi(MesApiFixture, TransactionCase):
    """Component-unbind endpoint: standard JSON contract, kernel
    delegation, event-id replay and batch atomicity."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        cls._issue_units(['126110000001', '126110000002', '126110000003'])

    def _unbind_payload(self, **kw):
        payload = {
            'sn': '126110000001',
            'componentSns': ['CMP-API-1'],
            'workStation': 'APIWCIN',
            'employee': 'APIOP',
        }
        payload.update(kw)
        return payload

    def test_01_unbind_upload(self):
        self.service.scan_pass(self._payload(M_MAIN_ID='CMP-API-1'))
        result = self.service.unbind_components(self._unbind_payload())
        self.assertTrue(result['ok'])
        self.assertEqual(result['sn'], '126110000001')
        self.assertEqual(result['unbound'], 1)
        self.assertEqual(self.env['mes.unit.component'].sudo(
        ).search_count([('component_sn', '=', 'CMP-API-1')]), 0)
        # 解绑 = 释放：组件码可重新装配到正确的父 SN
        self.service.scan_pass(self._payload(
            M_SN='126110000002', M_MAIN_ID='CMP-API-1'))

    def test_02_missing_field_gates(self):
        with self.assertRaises(ValidationError) as ctx:
            self.service.unbind_components(self._unbind_payload(sn=''))
        self.assertEqual(str(ctx.exception), '字段：sn，不能为空')
        with self.assertRaises(ValidationError) as ctx:
            self.service.unbind_components(
                self._unbind_payload(componentSns=[]))
        self.assertEqual(str(ctx.exception), '字段：componentSns，不能为空')
        with self.assertRaises(ValidationError) as ctx:
            self.service.unbind_components(self._unbind_payload(workStation=''))
        self.assertEqual(str(ctx.exception), '字段：workStation，不能为空')
        with self.assertRaises(ValidationError):
            self.service.unbind_components(
                self._unbind_payload(workStation='NOPE'))
        with self.assertRaises(ValidationError):
            self.service.unbind_components(self._unbind_payload(employee='nobody'))

    def test_03_event_id_replay(self):
        self.service.scan_pass(self._payload(M_MAIN_ID='CMP-API-2'))
        body = self._unbind_payload(
            componentSns=['CMP-API-2'], externalEventId='UB-API-2')
        first = self.service.unbind_components(dict(body))
        second = self.service.unbind_components(dict(body))
        self.assertEqual(first, second)
        self.assertEqual(first['unbound'], 1)

    def test_04_atomic_reject(self):
        self.service.scan_pass(self._payload(M_MAIN_ID='CMP-API-3'))
        with self.assertRaises(ValidationError):
            self.service.unbind_components(self._unbind_payload(
                componentSns=['CMP-API-3', 'CMP-API-404']))
        self.assertEqual(self.env['mes.unit.component'].sudo(
        ).search_count([('component_sn', '=', 'CMP-API-3')]), 1)

    def test_05_unknown_sn(self):
        with self.assertRaises(ApiNotFound):
            self.service.unbind_components(
                self._unbind_payload(sn='999999999999'))

    def test_06_closed_mo_rejects(self):
        self.service.scan_pass(self._payload(
            M_SN='126110000003', M_MAIN_ID='CMP-API-4'))
        # 仅活单可解：制令单已取消 -> 1025 兜底
        self.mo.state = 'cancel'
        with self.assertRaises(ValidationError):
            self.service.unbind_components(self._unbind_payload(
                sn='126110000003', componentSns=['CMP-API-4']))


@tagged('post_install', '-at_install')
class TestAuthCheck(MesApiFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        cls.auth_user = cls.env['res.users'].create({
            'name': 'API Auth User',
            'login': 'apiauth',
            'password': 'auth-pw-1',
            'email': 'apiauth@example.com',
        })
        cls.env['hr.employee'].create({
            'name': 'API Auth Op', 'user_id': cls.auth_user.id,
            'barcode': 'APIAUTH',
        })

    def _auth(self, **kw):
        payload = {'M_DATA_AUTH': 'HQ'}
        payload.update(kw)
        return payload

    def test_01_login_ok(self):
        result = self.service.auth_check(
            self._auth(userName='apiauth'), {'password': 'auth-pw-1'})
        self.assertEqual(result['userName'], 'apiauth')
        self.assertEqual(result['employeeName'], 'API Auth Op')

    def test_02_probe(self):
        self.assertEqual(self.service.auth_check(self._auth(), {}), {})

    def test_03_wrong_password(self):
        with self.assertRaises(ApiUnauthorized):
            self.service.auth_check(
                self._auth(userName='apiauth'), {'password': 'nope'})

    def test_04_missing_fields(self):
        with self.assertRaises(ApiBadRequest):
            self.service.auth_check(self._auth(), {'password': 'x'})
        with self.assertRaises(ApiBadRequest):
            self.service.auth_check(self._auth(userName='apiauth'), {})
        with self.assertRaises(ApiBadRequest):
            self.service.auth_check({'userName': 'apiauth'}, {'password': 'x'})

    def test_05_user_without_employee(self):
        self.env['res.users'].create({
            'name': 'No Emp User', 'login': 'apinoemp',
            'password': 'auth-pw-2'})
        with self.assertRaises(ApiNotFound):
            self.service.auth_check(
                self._auth(userName='apinoemp'), {'password': 'auth-pw-2'})

    def test_06_user_not_in_company(self):
        other = self.env['res.company'].create({'name': 'AUTH Other'})
        outsider = self.env['res.users'].create({
            'name': 'Outsider', 'login': 'apiout', 'password': 'auth-pw-3'})
        outsider.write({
            'company_ids': [(6, 0, [other.id])], 'company_id': other.id})
        self.env['hr.employee'].create({
            'name': 'Outsider Emp', 'user_id': outsider.id})
        with self.assertRaises(ApiForbidden):
            self.service.auth_check(
                self._auth(userName='apiout'), {'password': 'auth-pw-3'})


@tagged('post_install', '-at_install')
class TestDictSearch(MesApiFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def test_01_mes_orders_by_work_order(self):
        result = self.service.search_mes_orders(
            {'M_DATA_AUTH': 'HQ', 'work_order': self.mo.name})
        self.assertIn(self.mo.name, result)
        self.assertTrue(all(isinstance(item, str) for item in result))
        result = self.service.search_mes_orders(
            {'M_DATA_AUTH': 'HQ', 'work_order': 'NO-SUCH-MO'})
        self.assertEqual(result, [])
        with self.assertRaises(ApiBadRequest):
            self.service.search_mes_orders({'M_DATA_AUTH': 'HQ'})
        with self.assertRaises(ApiBadRequest):
            self.service.search_mes_orders({'work_order': self.mo.name})
        with self.assertRaises(ApiNotFound):
            self.service.search_mes_orders(
                {'M_DATA_AUTH': 'GHOST', 'work_order': self.mo.name})

    def test_02_work_centers(self):
        result = self.service.search_work_centers(
            {'M_DATA_AUTH': 'HQ', 'work_station': 'APIWC'})
        self.assertIn(['APIWCIN', 'API-WC-IN'], result)
        self.assertIn(['APIWCOUT', 'API-WC-OUT'], result)
        result = self.service.search_work_centers({'M_DATA_AUTH': 'HQ'})
        self.assertTrue(any(pair[0] == 'APIWCIN' for pair in result))
        # empty company scope stays enforced
        with self.assertRaises(ValidationError):
            self.service.search_work_centers({'work_station': 'APIWC'})

    def test_03_defect_codes(self):
        result = self.service.search_defect_codes(
            {'M_DATA_AUTH': 'HQ', 'err_name': 'APID'})
        self.assertIn(['APID', 'API Defect'], result)
        result = self.service.search_defect_codes({'M_DATA_AUTH': 'HQ'})
        self.assertTrue(any(pair[0] == 'APID' for pair in result))
        self.assertTrue(all(len(pair) == 2 for pair in result))
        with self.assertRaises(ValidationError):
            self.service.search_defect_codes({'err_name': 'APID'})


@tagged('post_install', '-at_install')
class TestScanPassHttp(MesApiFixture, HttpCase):
    """Controller wire format: plain JSON POST, no authentication, uniform
    response shell, old paths gone."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        # 126110002010 stays unissued on purpose: test_21 grades an unknown
        # SN as 1014; 126110002004 stays at the start node so test_21b gets
        # the kernel's anti-skip rejection (1025)
        cls._issue_units(['126110002001', '126110002002', '126110002003',
                          '126110002004'])

    def _post(self, path, body):
        return self.url_open(
            path, data=body, headers={'Content-Type': 'application/json'})

    def test_20_wire(self):
        # legacy path removed
        res = self._post('/api/v1/scan-pass', '{}')
        self.assertEqual(res.status_code, 404)
        # non-JSON body -> 1001 shell, HTTP stays 200
        res = self._post('/api/v1/workorders/scan-pass', 'not-json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['code'], 1001)
        # missing organization -> business 1002, reached without credentials
        # (error messages render in Chinese over HTTP)
        res = self._post('/api/v1/workorders/scan-pass', json.dumps({}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1002)
        self.assertEqual(body['message'], '字段：M_DATA_AUTH，不能为空')
        # happy path: no token header, plain JSON body
        res = self._post('/api/v1/workorders/scan-pass', json.dumps(
            self._payload(M_SN='126110002001')))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 200)
        self.assertTrue(body['data']['ok'])
        self.assertEqual(body['data']['sn'], '126110002001')
        self.assertEqual(body['data']['panel_qty'], 1)
        # request log landed with the success shell
        log = self.env['sn.wsd.api.request.log'].sudo().search([
            ('endpoint', '=', '/api/v1/workorders/scan-pass'),
            ('sn', '=', '126110002001')], limit=1)
        self.assertEqual(log.result_code, '200')
        self.assertEqual(log.payload.get('M_SN'), '126110002001')

    def test_21_unknown_sn_is_1014(self):
        # unissued SN -> graded 1014 (SN 不存在), HTTP stays 200
        res = self._post('/api/v1/workorders/scan-pass', json.dumps(
            self._payload(M_SN='126110002010', M_WORK_STATIONSN='APIWCOUT')))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1014)
        self.assertEqual(body['message'], 'SN：126110002010，不存在')

    def test_21b_skip_ahead_kernel_rejection_is_1025(self):
        # skip-ahead scan of an issued SN: the kernel's anti-skip rejection
        # is graded 1025 with the SN prefix, HTTP stays 200
        res = self._post('/api/v1/workorders/scan-pass', json.dumps(
            self._payload(M_SN='126110002004', M_WORK_STATIONSN='APIWCOUT')))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1025)
        self.assertIn('126110002004', body['message'])
        self.assertIn('过站被拒', body['message'])

    def test_22_next_sn_wire(self):
        res = self._post('/api/v1/next-sn', json.dumps(
            {'M_DATA_AUTH': 'HQ', 'M_WORK_STATIONSN': 'APIWCIN'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 200)
        self.assertTrue(body['data']['ok'])
        self.assertTrue(body['data']['sn'])
        self.assertEqual(body['data']['mes_order'], self.mo.name)

    def test_23_component_unbind_wire(self):
        # bind via scan-pass, then unbind over the wire (standard JSON)
        self.service.scan_pass(self._payload(
            M_SN='126110002002', M_MAIN_ID='CMP-WIRE-1'))
        res = self._post('/api/v1/components/unbind', json.dumps({
            'sn': '126110002002',
            'componentSns': ['CMP-WIRE-1'],
            'workStation': 'APIWCIN',
            'employee': 'APIOP',
        }))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 200)
        self.assertTrue(body['data']['ok'])
        self.assertEqual(body['data']['unbound'], 1)
        # unknown component -> ungraded business rejection falls back on
        # 1025 (SN-prefixed), nothing partially unbound
        res = self._post('/api/v1/components/unbind', json.dumps({
            'sn': '126110002002',
            'componentSns': ['CMP-WIRE-404'],
            'workStation': 'APIWCIN',
        }))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1025)
        self.assertIn('过站被拒', body['message'])

    def test_24_scan_pass_idempotent_resend_wire(self):
        payload = self._payload(M_SN='126110002003',
                                external_event_id='EVT-WIRE-1')
        res = self._post('/api/v1/workorders/scan-pass', json.dumps(payload))
        first = res.json()['data']
        res = self._post('/api/v1/workorders/scan-pass', json.dumps(payload))
        second = res.json()['data']
        self.assertEqual(res.status_code, 200)
        self.assertEqual(first, second)
        self.assertEqual(len(self._pass_logs('126110002003')), 1)


@tagged('post_install', '-at_install')
class TestAoiResultsHttp(MesApiFixture, HttpCase):
    """AOI controller wire format: HTTP 200 + success message, contract
    error shell graded on the body code."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def _post(self, body):
        return self.url_open(
            '/api/v1/aoi/results', data=body,
            headers={'Content-Type': 'application/json'})

    def _aoi(self, **kw):
        payload = {
            'productSn': '126100000026',
            'machineName': 'APIWCIN',
            'retestResult': '失数',
            'stationResult': 'OK',
            'stationInfo': 'OK:过站成功',
            'testTime': '2026-06-10T17:13:08',
            'createTime': '2026-06-10T17:13:08',
            'fileName': 'LCAO1-3',
            'operator': 'APIOP',
            'defectDetails': [],
        }
        payload.update(kw)
        return payload

    def test_20_wire(self):
        res = self._post(json.dumps(self._aoi(productSn='126100000026')))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 200)
        self.assertEqual(body['message'], 'success')
        self.assertEqual(body['data'], {})
        # missing field -> 1002 shell, HTTP stays 200
        res = self._post(json.dumps(self._aoi(stationInfo='')))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['code'], 1002)
        self.assertEqual(res.json()['message'], '字段：stationInfo，不能为空')
        # NG without a confirmed defect is accepted: device channels do not
        # validate defect codes (2026-11-02 rule)
        res = self._post(json.dumps(self._aoi(
            productSn='126100000027', stationResult='NG',
            defectDetails=[{
                'partId': 'R101', 'position': 'X=1,Y=2',
                'defectCode': 'LCAO1-3', 'defectName': '反件',
                'confirmedResult': '误报', 'imagePath': '/x.jpg',
            }])))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['message'], 'success')


@tagged('post_install', '-at_install')
class TestLaserPrintHttp(MesApiFixture, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def _post(self, body):
        return self.url_open(
            '/api/v1/laser/print-requests', data=body,
            headers={'Content-Type': 'application/json'})

    def test_20_wire(self):
        res = self._post(json.dumps({
            'M_DATA_AUTH': 'HQ',
            'workOrderNo': self.mo.name,
            'quantity': 5,
            'panelQty': 2,
            'operator': 'APIOP',
        }))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 200)
        self.assertEqual(body['message'], 'OK')
        self.assertEqual(len(body['data']['productSnList']), 5)
        self.assertEqual(body['data']['quantity'], 5)
        self.assertEqual(body['data']['panelQty'], 2)
        # graded errors with Chinese messages, HTTP stays 200
        res = self._post(json.dumps({
            'M_DATA_AUTH': 'HQ', 'workOrderNo': 'NOPE-MO',
            'quantity': 5, 'operator': 'APIOP'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1015)
        self.assertIn('工单', body['message'])
        res = self._post(json.dumps({
            'M_DATA_AUTH': 'HQ', 'workOrderNo': self.mo.name,
            'quantity': 0, 'operator': 'APIOP'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1025)
        self.assertIn('数量', body['message'])
        res = self._post(json.dumps({
            'workOrderNo': self.mo.name,
            'quantity': 5, 'operator': 'APIOP'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1002)
        self.assertIn('M_DATA_AUTH', body['message'])


@tagged('post_install', '-at_install')
class TestAuthCheckHttp(MesApiFixture, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        cls.auth_user = cls.env['res.users'].create({
            'name': 'API Auth User',
            'login': 'apiauth',
            'password': 'auth-pw-1',
            'email': 'apiauth@example.com',
        })
        cls.env['hr.employee'].create({
            'name': 'API Auth Op', 'user_id': cls.auth_user.id})

    def _post(self, body):
        return self.url_open(
            '/api/v1/auth/check', data=body,
            headers={'Content-Type': 'application/json'})

    def test_20_wire_and_redaction(self):
        # probe
        res = self._post(json.dumps({'M_DATA_AUTH': 'HQ'}))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data'], {})
        # successful login
        res = self._post(json.dumps(
            {'M_DATA_AUTH': 'HQ', 'userName': 'apiauth',
             'password': 'auth-pw-1'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['data']['employeeName'], 'API Auth Op')
        # graded 1031 with Chinese message, HTTP stays 200
        res = self._post(json.dumps(
            {'M_DATA_AUTH': 'HQ', 'userName': 'apiauth',
             'password': 'wrong'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1031)
        self.assertIn('密码错误', body['message'])
        # failure records persist despite the business rollback, and the
        # stored password is the redacted copy
        log = self.env['sn.wsd.api.request.log'].sudo().search(
            [('endpoint', '=', '/api/v1/auth/check')], limit=1)
        self.assertEqual(log.result_code, '1031')
        self.assertEqual(log.payload.get('password'), '***')


@tagged('post_install', '-at_install')
class TestDictSearchHttp(MesApiFixture, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def _post(self, path, body):
        return self.url_open(
            path, data=body, headers={'Content-Type': 'application/json'})

    def test_20_wire(self):
        # manufacturing orders: flat string array with device-contract
        # message
        res = self._post('/api/v1/manufacturing-orders/by-work-order',
                         json.dumps({'M_DATA_AUTH': 'HQ',
                                     'work_order': self.mo.name}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['message'], 'success')
        self.assertIn(self.mo.name, body['data'])
        self.assertTrue(all(isinstance(item, str) for item in body['data']))
        # work centers: 2D array, empty keyword = full list
        res = self._post('/api/v1/work-centers/search',
                         json.dumps({'M_DATA_AUTH': 'HQ'}))
        body = res.json()
        self.assertEqual(body['message'], 'success')
        self.assertTrue(all(len(pair) == 2 for pair in body['data']))
        self.assertIn(['APIWCIN', 'API-WC-IN'], body['data'])
        # defect codes: 2D array
        res = self._post('/api/v1/defect-codes/search',
                         json.dumps({'M_DATA_AUTH': 'HQ', 'err_name': 'APID'}))
        body = res.json()
        self.assertIn(['APID', 'API Defect'], body['data'])
        # missing work_order -> graded Chinese 1002, HTTP stays 200
        res = self._post('/api/v1/manufacturing-orders/by-work-order',
                         json.dumps({'M_DATA_AUTH': 'HQ'}))
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body['code'], 1002)
        self.assertIn('work_order', body['message'])
