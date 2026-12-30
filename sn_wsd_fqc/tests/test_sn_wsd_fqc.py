# -*- coding: utf-8 -*-
import base64
import os

from odoo import tests

from odoo.addons.mes_core.tests.common import activate_routes
from odoo.addons.sn_wsd_fqc.models.fqc_record_parser import (
    FqcRecordParseError,
    parse_fqc_record_xlsx,
)

MODULE_PATH = os.path.dirname(__file__)
SAMPLE_XLSX = os.path.join(MODULE_PATH, 'fqc_record_sample.xlsx')
SAMPLE_OLE2 = os.path.join(MODULE_PATH, 'fqc_record_ole2.xls')


class TestFqcRecordParser(tests.TransactionCase):
    """Parser-level checks against the real single-phase template."""

    def test_01_parse_real_template(self):
        result = parse_fqc_record_xlsx(open(SAMPLE_XLSX, 'rb').read())
        self.assertEqual(result['headers'].get('型号'), '321')
        self.assertEqual(len(result['meters']), 48)
        first = result['meters'][0]
        self.assertEqual(first['sn'], '3530001000101742073131')
        self.assertEqual(first['conclusion'], 'pass')
        names = [item['name'] for item in first['items']]
        self.assertIn('基本误差测试值/有功正向/分A/1/1.0Imax', names)
        self.assertIn('起动', names)
        self.assertEqual(len(names), 31)

    def test_02_conclusion_marks(self):
        result = parse_fqc_record_xlsx(open(SAMPLE_XLSX, 'rb').read())
        fail_sns = {m['sn'] for m in result['meters'] if m['conclusion'] == 'fail'}
        pass_sns = {m['sn'] for m in result['meters'] if m['conclusion'] == 'pass'}
        self.assertEqual(len(fail_sns), 27)
        self.assertEqual(len(pass_sns), 21)
        self.assertIn('3530001000101742073155', fail_sns)

    def test_03_parse_ole2_xls(self):
        """Legacy binary .xls must parse through xlrd, not be rejected."""
        result = parse_fqc_record_xlsx(open(SAMPLE_OLE2, 'rb').read())
        self.assertEqual(result['headers'].get('型号'), 'DTZY193-D')
        self.assertEqual(len(result['meters']), 24)
        first = result['meters'][0]
        self.assertEqual(first['sn'], '3230001000016055520728')
        self.assertEqual(first['conclusion'], 'pass')
        names = [item['name'] for item in first['items']]
        self.assertEqual(len(names), 86)  # aligned with columns (empties kept)
        self.assertEqual(len(result['columns']), 86)
        self.assertIn('基本误差测试值/有功正向/合元/1/1.0Imax', names)
        self.assertIn('基本误差测试值/无功反向/合元/0.25L/1.0Ib', names)
        self.assertIn('起动', names)

    def test_04_reject_garbage(self):
        with self.assertRaises(FqcRecordParseError):
            parse_fqc_record_xlsx(b'not an excel file at all')


class TestFqcInspectionImport(tests.TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Demo data in the mes db may already carry units for the fixture
        # nameplate codes; drop them so matching assertions are deterministic.
        result = parse_fqc_record_xlsx(open(SAMPLE_XLSX, 'rb').read())
        demo_units = cls.env['mes.unit'].sudo().search([
            ('external_sn', 'in', [m['sn'] for m in result['meters']]),
        ])
        demo_units.unlink()

    def _create_fqc(self):
        product = self.env['product.product'].create({'name': 'Meter 321'})
        return self.env['qms.inspection'].create({
            'stage': 'fqc',
            'product_id': product.id,
        })

    def _upload(self, inspection, path):
        raw = open(path, 'rb').read()
        inspection.write({
            'sn_fqc_file': base64.b64encode(raw),
            'sn_fqc_filename': os.path.basename(path),
        })
        inspection.action_upload_and_parse()

    def test_10_upload_parse_and_stats(self):
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_XLSX)
        self.assertEqual(insp.sn_fqc_total, 48)
        self.assertEqual(insp.sn_fqc_pass, 21)
        self.assertEqual(insp.sn_fqc_fail, 27)
        self.assertEqual(insp.sn_fqc_unmatched, 48)  # no mes.unit in the test DB
        self.assertEqual(insp.total_qty, 48)
        self.assertIn('3530001000101742073155', insp.sn_fqc_fail_sns)

    def test_11_unit_matching(self):
        """The Excel asset number is the nameplate code (external_sn) bound to
        an internal SN: matching resolves the unit and carries its sn."""
        nameplate = '3530001000101742073131'
        product = self.env['product.product'].create({
            'name': 'Meter 321', 'type': 'consu', 'is_storable': True,
        })
        wc = self.env['mrp.workcenter'].create({
            'name': 'FQC Station 01', 'wc_type': 'station', 'station_code': 'WC-FQC-01',
        })
        # operation template carries the station pass rights (master data)
        tpl = self.env['mes.operation.template'].create({
            'code': 'FQC-ASM', 'name': 'Assembly', 'node_type': 'start',
        })
        wc.write({'operation_template_ids': [(6, 0, [tpl.id])]})
        route = self.env['mes.route'].create({
            'name': 'FQC Route', 'code': 'RT-FQC-TEST', 'version': '1.0',
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id, 'code': 'ASM', 'name': 'Assembly',
            'node_type': 'start', 'track_mode': 'sn_pass',
            'template_id': tpl.id,
        })
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(route)
        mo = self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 5.0, 'mes_route_id': route.id,
        })
        unit = self.env['mes.unit'].create({
            'sn': 'DX-00001', 'external_sn': nameplate,
            'unit_type': 'fg', 'mo_id': mo.id,
            'product_id': product.id, 'route_id': route.id,
            'allowed_next_node_ids': [(6, 0, [node.id])],
        })
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_XLSX)
        matched = [m for m in insp.sn_fqc_data['meters'] if m['unit_matched']]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]['sn'], nameplate)
        self.assertEqual(matched[0]['unit_id'], unit.id)
        self.assertEqual(matched[0]['unit_sn'], 'DX-00001')
        self.assertEqual(insp.sn_fqc_unmatched, 47)

    def test_12_submit_fail_creates_ncr(self):
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_XLSX)
        insp.action_submit_result()
        self.assertEqual(insp.result, 'fail')
        self.assertEqual(insp.state, 'done')
        self.assertTrue(insp.ncr_id)

    def test_13_submit_pass_when_all_ok(self):
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_XLSX)
        data = insp.sn_fqc_data
        for meter in data['meters']:
            meter['conclusion'] = 'pass'
        insp.sn_fqc_data = data
        insp.action_submit_result()
        self.assertEqual(insp.result, 'pass')
        self.assertFalse(insp.ncr_id)

    def test_14_ole2_xls_upload(self):
        """Uploading the legacy three-phase .xls works end to end."""
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_OLE2)
        self.assertEqual(insp.sn_fqc_total, 24)
        self.assertEqual(insp.sn_fqc_fail, 0)
        self.assertEqual(insp.sn_fqc_pass, 24)
        insp.action_submit_result()
        self.assertEqual(insp.result, 'pass')
        self.assertFalse(insp.ncr_id)

    def test_15_non_fqc_stage_rejected(self):
        from odoo.exceptions import UserError
        insp = self._create_fqc()
        raw = base64.b64encode(open(SAMPLE_XLSX, 'rb').read())
        insp.write({'sn_fqc_file': raw, 'sn_fqc_filename': 'fqc.xlsx', 'stage': 'iqc'})
        with self.assertRaises(UserError):
            insp.action_upload_and_parse()

    def test_16_done_inspection_units_immutable(self):
        from odoo.exceptions import UserError
        from odoo import Command
        product = self.env['product.product'].create({
            'name': 'Meter 321', 'type': 'consu', 'is_storable': True,
        })
        wc = self.env['mrp.workcenter'].create({
            'name': 'FQC Station 01', 'wc_type': 'station', 'station_code': 'WC-FQC-16',
        })
        tpl = self.env['mes.operation.template'].create({
            'code': 'FQC-ASM-16', 'name': 'Assembly', 'node_type': 'start',
        })
        wc.write({'operation_template_ids': [(6, 0, [tpl.id])]})
        route = self.env['mes.route'].create({
            'name': 'FQC Route', 'code': 'RT-FQC-16', 'version': '1.0',
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id, 'code': 'ASM', 'name': 'Assembly',
            'node_type': 'start', 'track_mode': 'sn_pass',
            'template_id': tpl.id,
        })
        activate_routes(route)
        mo = self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 5.0, 'mes_route_id': route.id,
        })
        self.env['mes.unit'].create({
            'sn': 'DX-10001', 'external_sn': '3530001000101742073131',
            'unit_type': 'fg', 'mo_id': mo.id,
            'product_id': product.id, 'route_id': route.id,
            'allowed_next_node_ids': [(6, 0, [node.id])],
        })
        insp = self._create_fqc()
        self._upload(insp, SAMPLE_XLSX)
        insp.action_submit_result()
        self.assertEqual(insp.state, 'done')
        matched = [m['unit_id'] for m in insp.sn_fqc_data['meters'] if m.get('unit_id')]
        self.assertTrue(matched)
        # unlinking a unit after completion is refused
        with self.assertRaises(UserError):
            insp.write({'unit_ids': [(3, matched[0], 0)]})
        # replacing the whole list is refused too
        with self.assertRaises(UserError):
            insp.write({'unit_ids': [(6, 0, matched[1:])]})
        # re-upload on a closed inspection is refused
        with self.assertRaises(UserError):
            insp.action_upload_and_parse()
