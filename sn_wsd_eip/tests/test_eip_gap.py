"""Gap analysis and skeleton backfill tests: the packing-proved basis,
the expected/collected diff (degraded fallback included), the
auto-fillable hint and the one-click skeleton generator."""

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .eip_test_common import EipCaptureCase


@tagged('post_install', '-at_install')
class TestEipGap(EipCaptureCase):

    def setUp(self):
        super().setUp()
        self.env = self.env(context=dict(self.env.context, lang='en_US'))
        self.env.user.group_ids = [(4, self.env.ref(
            'sn_wsd_eip.group_eip_manager').id)]
        self.order = self._make_order_online()
        self.wcs = self._wcs()
        # two machines passed station A (auto 1003 rows), the third
        # never touched the system at all
        self.m1 = self._pass(self.order, self.wcs['a'], '210000000001', 'ok')
        self.m2 = self._pass(self.order, self.wcs['a'], '210000000002', 'ok')
        self.m3 = self.env['sn.wsd.serial.identity'].get_or_create(
            '210000000003', self.company, origin_type='external')
        # meter product mapping: the packing capture needs the family
        self.env['sn.wsd.eip.material.mapping'].create({
            'company_id': self.company.id,
            'material_code': 'DWG-EIP',
            'eip_material_code': 'D1',
            'subclass_id': self.env.ref('sn_wsd_eip.subclass_30002').id,
        })
        # basis: nameplate bindings for the two passed machines (the
        # capture hook lands the pack rows), a manual pack row for the
        # never-passed one and one row no machine SN can be located for
        self._bind_np('260000000001', self.m1)
        self._bind_np('260000000002', self.m2)
        self._pack(self.m3, '260000000003')
        self._pack(None, '260000000099')
        # the ledger link keeps the gap summary on the full basis
        self.env['sn.wsd.eip.work.order'].create({
            'company_id': self.company.id,
            'wo_no': self.order.name,
            'ipo_no': self.order.production_id.name,
            'mes_order_id': self.order.id,
            'mes_order_ids': [(6, 0, [self.order.id])],
        })

    # ------------------------------------------------------------------
    # fixtures
    # ------------------------------------------------------------------

    def _bind_np(self, nameplate, machine):
        identity = self.env['sn.wsd.serial.identity'].get_or_create(
            nameplate, self.company, origin_type='external')
        return self.env['sn.wsd.serial.binding'].create({
            'serial_identity_id': identity.id,
            'bound_serial_identity_id': machine.id,
            'binding_type': 'nameplate',
            'source': 'api',
        })

    def _pack(self, serial, nameplate):
        return self.env['sn.wsd.eip.pack.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1090',
            'production_order_no': self.order.production_id.name,
            'work_order_no': self.order.name,
            'serial_identity_id': serial.id if serial else False,
            'test_code': 'PK-%s' % nameplate,
            'model_code': 'DDS102 220V 5(60)A',
            'nameplate_code': nameplate,
            'number': 1,
            'unit': '只',
            'storage_date': '2026-11-30',
        })

    def _summary(self):
        return self.env['sn.wsd.eip.pass.record'].get_gap_summary(
            self.order.name)

    # ------------------------------------------------------------------
    # gap analysis
    # ------------------------------------------------------------------

    def test_10_diff_by_code_and_sn(self):
        """Basis 3 machines: 1003 collected twice -> one gap; 1011
        collected nowhere -> three gaps; the by-SN view mirrors it."""
        data = self._summary()
        self.assertFalse(data['degraded'])
        self.assertEqual(data['basis_count'], 3)
        by_code = {row['code']: row for row in data['by_code']}
        self.assertEqual(by_code['1003']['collected'], 2)
        self.assertEqual(by_code['1003']['missing'], 1)
        self.assertEqual(
            [sn['name'] for sn in by_code['1003']['missing_sns']],
            [self.m3.name])
        self.assertEqual(by_code['1011']['missing'], 3)
        by_sn = {row['sn']: row for row in data['by_sn']}
        self.assertEqual(
            sorted(code['code'] for code in by_sn[self.m3.name][
                'missing_codes']), ['1003', '1011'])
        self.assertEqual(data['total_missing'], 4)

    def test_11_unlocated_packing_rows(self):
        """A manual pack row without a machine SN is listed, not
        guessed into the basis."""
        data = self._summary()
        self.assertEqual(len(data['unlocated']), 1)
        self.assertEqual(data['unlocated'][0]['nameplate_code'],
                         '260000000099')
        # basis holds the three locatable machines only
        self.assertEqual(data['basis_count'], 3)

    def test_12_retests_count_as_collected(self):
        """A second pass of an already collected machine does not open
        a gap (many rows, one collected pair)."""
        self._pass(self.order, self.wcs['a'], '210000000001', 'ok')
        data = self._summary()
        by_code = {row['code']: row for row in data['by_code']}
        self.assertEqual(by_code['1003']['collected'], 2)

    def test_13_auto_fillable_hint(self):
        """An unlinked device report under (SN, operation) marks the
        gap auto-fillable: a device re-push would land real values."""
        route_op = self.order.x_mes_route_id.operation_ids.filtered(
            lambda op: op.operation_id == self.op_a)
        self.env['sn.wsd.mes.test.result'].create({
            'company_id': self.company.id,
            'serial_identity_id': self.m3.id,
            'route_operation_id': route_op.id,
        })
        data = self._summary()
        by_code = {row['code']: row for row in data['by_code']}
        sn = by_code['1003']['missing_sns'][0]
        self.assertTrue(sn['auto'])
        # the aging gap has no report: manual
        aging_sn = by_code['1011']['missing_sns'][0]
        self.assertFalse(aging_sn['auto'])

    def test_14_degraded_basis(self):
        """No ledger link: the expected set degrades to the collected
        codes, flagged degraded, without order anchors."""
        # a work order number with collected rows but no ledger entry
        self.env['sn.wsd.eip.pack.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1090',
            'production_order_no': 'MO-DEG',
            'work_order_no': 'W-DEGRADED',
            'serial_identity_id': self.m1.id,
            'test_code': 'PK-DEG-1',
            'model_code': 'DDS102 220V 5(60)A',
            'nameplate_code': '260000000077',
            'number': 1,
            'unit': '只',
            'storage_date': '2026-11-30',
        })
        self.env['sn.wsd.eip.pass.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1003',
            'test_code': '1003-DEG-1',
            'sn_name': '210000000077',
            'work_order_no': 'W-DEGRADED',
            'production_order_no': 'MO-DEG',
            'conclusion': 0,
        })
        data = self.env['sn.wsd.eip.pass.record'].get_gap_summary(
            'W-DEGRADED')
        self.assertTrue(data['degraded'])
        codes = [row['code'] for row in data['by_code']]
        self.assertIn('1003', codes)
        row = [item for item in data['by_code']
               if item['code'] == '1003'][0]
        self.assertFalse(row['mes_order_id'])

    def test_15_summary_is_read_only(self):
        """The diff writes nothing."""
        Pass = self.env['sn.wsd.eip.pass.record']
        before = Pass.search_count([])
        self._summary()
        self.assertEqual(Pass.search_count([]), before)

    # ------------------------------------------------------------------
    # skeleton generation
    # ------------------------------------------------------------------

    def _items_for_m3_1003(self):
        data = self._summary()
        row = [item for item in data['by_code']
               if item['code'] == '1003'][0]
        return [{
            'code': '1003',
            'mes_order_id': row['mes_order_id'],
            'route_operation_id': row['route_operation_id'],
            'sn_ids': [self.m3.id],
        }]

    def test_20_generates_a_prefilled_skeleton(self):
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        self.assertEqual(len(row), 1)
        self.assertTrue(row.is_manual_import)
        self.assertFalse(row.history_id)      # no pass anchor
        self.assertEqual(row.test_code,
                         '1003-M%s' % row.id)  # anchor-free key
        self.assertEqual(row.work_order_no, self.order.name)
        self.assertEqual(row.mes_order_id, self.order)
        self.assertEqual(row.pcb_code, self.m3.name)
        self.assertEqual(row.model_code, 'DDS102 220V 5(60)A')
        self.assertEqual(row.conclusion, 0)
        self.assertEqual(row.spec_family, 'meter')
        self.assertEqual(row.state, 'pending')

    def test_21_coexists_with_the_automatic_row(self):
        """The same (SN, code) may hold an automatic row and a skeleton
        at once: the re-test many-rows rule, no blocking."""
        data = self._summary()
        row = [item for item in data['by_code']
               if item['code'] == '1003'][0]
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, [{
                'code': '1003',
                'mes_order_id': row['mes_order_id'],
                'route_operation_id': row['route_operation_id'],
                'sn_ids': [self.m1.id],
            }])
        rows = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m1.name),
            ('info_type_code', '=', '1003')])
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows.filtered('is_manual_import')), 1)

    def test_22_extraction_skips_skeleton_rows(self):
        """The buckets and the cron never touch skeleton rows: a
        directly applied extraction writes nothing."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        row.write({'leakage_current': 1.2})
        row._apply_value_extraction()
        self.assertEqual(row.leakage_current, 1.2)
        self.assertFalse(row.line_ids)

    def test_23_report_channel_links_a_skeleton(self):
        """A device report landing after the skeleton was generated
        links it and extracts -- the auto-fill path stays open."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        route_op = self.order.x_mes_route_id.operation_ids.filtered(
            lambda op: op.operation_id == self.op_a)
        result = self.env['sn.wsd.mes.test.result'].create({
            'company_id': self.company.id,
            'serial_identity_id': self.m3.id,
            'route_operation_id': route_op.id,
        })
        self.assertEqual(row.test_result_id, result)

    def test_24_generation_is_manager_only(self):
        plain = self.env['res.users'].create({
            'name': 'EIP Plain', 'login': 'eip_plain_gap',
            'email': 'eip_plain_gap@example.com',
        })
        with self.assertRaises(UserError):
            self.env['sn.wsd.eip.pass.record'].with_user(
                plain).action_generate_gap_rows(
                    self.order.name, self._items_for_m3_1003())

    # ------------------------------------------------------------------
    # online editing closure (fill -> re-clean -> snapshot)
    # ------------------------------------------------------------------

    def test_30_fill_and_clean_ships_the_skeleton(self):
        """The skeleton cells take the real paper values, the order
        re-clean qualifies the row and the snapshot carries them."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        check_time = fields.Datetime.now()
        row.write({'device_no': 'DX01', 'check_time': check_time})
        self.env['sn.wsd.eip.clean.order.wizard'].create({
            'work_order_no': self.order.name,
        }).action_re_clean()
        self.assertEqual(row.state, 'qualified')
        payload = row.outbox_ids.payload
        self.assertEqual(payload['DEVICE_NO'], 'DX01')
        self.assertEqual(payload['CHECK_TIME'],
                         fields.Datetime.to_string(check_time).replace(
                             'T', ' ')[:19])

    def test_31_detail_lines_expand_to_snapshots(self):
        """An expansion skeleton with detail lines expands: one
        snapshot per line, type codes from the built-in name table."""
        row = self.env['sn.wsd.eip.pass.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1007',
            'test_code': '1007-M-X1',
            'sn_name': '210000000003',
            'serial_identity_id': self.m3.id,
            'work_order_no': self.order.name,
            'production_order_no': self.order.production_id.name,
            'model_code': 'DDS102 220V 5(60)A',
            'pcb_code': '210000000003',
            'test_name': 'Basic Error',
            'device_no': 'DX01',
            'check_time': fields.Datetime.now(),
            'conclusion': 0,
            'is_manual_import': True,
            'line_ids': [
                Command.create({
                    'line_type': 'test_detail',
                    'project_name': '正向-有功-Ib1.0',
                    'actual_value': '0.12',
                }),
                Command.create({
                    'line_type': 'test_detail',
                    'project_name': '正向-有功-Ib0.5L',
                    'actual_value': '-0.08',
                }),
            ],
        })
        row._eip_clean_rows()
        self.assertEqual(row.state, 'qualified')
        self.assertEqual(len(row.outbox_ids), 2)
        types = sorted(
            row.outbox_ids.mapped(
                lambda snap: snap.payload['AVERAGE_ERROR_TYPE']))
        self.assertEqual(types, ['D2', 'D3'])

    def test_32_inline_mode_edits_skeleton_directly(self):
        """In the inline-correction mode a skeleton row edits its
        columns directly (the values are human data, no fix record)."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        row.with_context(
            eip_inline_edit=True, eip_fix_basis='paper record',
        ).write({'device_no': 'DX02'})
        self.assertEqual(row.device_no, 'DX02')
        self.assertFalse(row.fix_ids)

    def test_33_delivered_skeleton_is_frozen(self):
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1003())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.name),
            ('info_type_code', '=', '1003')])
        row.state = 'delivered'
        with self.assertRaises(UserError):
            row.with_context(
                eip_inline_edit=True, eip_fix_basis='late edit',
            ).write({'device_no': 'DX02'})

    def test_34_export_gap_returns_a_workbook(self):
        action = self.env['sn.wsd.eip.pass.record'].sudo(
        ).action_export_gap(self.order.name)
        self.assertTrue(action['url'].startswith('/web/content/'))
        attachment = self.env['ir.attachment'].browse(
            int(action['url'].split('/')[3].split('?')[0]))
        self.assertTrue(attachment.datas)
