"""Gap analysis and skeleton backfill tests: the packing-proved basis,
the fixed-interface expectation (the EIP process codes ARE the process
set, user decision 2026-11-30), the auto-fillable hint and the
one-click skeleton generator."""

from odoo import fields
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
        self.order = self._make_mo()
        self.wcs = self._wcs()
        # two machines passed node A (auto 1003 rows), the third
        # never touched the system at all
        self.m1 = self._pass(self.order, 'a', '210000000001', 'ok')
        self.m2 = self._pass(self.order, 'a', '210000000002', 'ok')
        self.m3 = self._make_unit('210000000003', self.order)
        # meter product mapping: the family expectation needs it (the
        # demo data may have committed one: reuse it then)
        self.mapping = self.env['sn.wsd.eip.material.mapping'].search([
            ('company_id', '=', self.company.id),
            ('material_code', '=', 'DWG-EIP')], limit=1)
        if not self.mapping:
            self.mapping = self.env[
                'sn.wsd.eip.material.mapping'].create({
                    'company_id': self.company.id,
                    'material_code': 'DWG-EIP',
                    'eip_material_code': 'D1GAP',
                    'subclass_id': self.env.ref(
                        'sn_wsd_eip.subclass_30002').id,
                })
        # basis: nameplate bindings for the two passed machines (the
        # capture hook lands the pack rows), a manual pack row for the
        # never-passed one and one row no machine SN can be located for
        self._bind_np('260000000001', self.m1)
        self._bind_np('260000000002', self.m2)
        self._pack(self.m3, '260000000003')
        self._pack(None, '260000000099')
        # the aging node also carries the 1007 detail interface (the
        # one-node-many-codes setup), so 1007 skeletons resolve their
        # route anchor and the workcenter device chain
        self.env['sn.wsd.eip.operation.mapping'].create({
            'node_id': self.node_b.id, 'info_code': '1007'})
        # the ledger link anchors the skeleton generation
        self.env['sn.wsd.eip.work.order'].create({
            'company_id': self.company.id,
            'wo_no': self.order.name,
            'ipo_no': self.order.name,
            'mo_id': self.order.id,
            'mo_ids': [(6, 0, [self.order.id])],
        })

    # ------------------------------------------------------------------
    # fixtures
    # ------------------------------------------------------------------

    def _bind_np(self, nameplate, machine):
        """Bind a nameplate SN to a machine unit: the kernel binding
        audit log is the packing event."""
        machine.action_bind_external_sn(nameplate)
        return self.env['mes.code.binding.log'].search([
            ('action', '=', 'bind_nameplate'),
            ('unit_id', '=', machine.id)], limit=1)

    def _pack(self, unit, nameplate):
        return self.env['sn.wsd.eip.pack.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1090',
            'production_order_no': self.order.name,
            'work_order_no': self.order.name,
            'unit_id': unit.id if unit else False,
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

    def _items_for_m3_1002(self):
        return [{'code': '1003', 'sn_ids': [self.m3.id]}]

    # ------------------------------------------------------------------
    # gap analysis
    # ------------------------------------------------------------------

    def test_10_expectation_is_the_fixed_interface_set(self):
        """The active meter interfaces ARE the expectation: 1003
        collected twice -> one gap, every other interface a full gap
        of three; no order-route chain is involved."""
        data = self._summary()
        self.assertFalse(data['degraded'])
        self.assertEqual(data['basis_count'], 3)
        self.assertEqual(
            {row['code']: row for row in data['by_code']}[
                '1003']['interface_name'],
            'Board Test (FCT)')
        by_code = {row['code']: row for row in data['by_code']}
        self.assertEqual(by_code['1003']['collected'], 2)
        self.assertEqual(by_code['1003']['missing'], 1)
        self.assertEqual(
            [sn['name'] for sn in by_code['1003']['missing_sns']],
            [self.m3.sn])
        # every other active meter interface is a full gap
        others = [row for code, row in by_code.items() if code != '1003']
        self.assertTrue(others)
        for row in others:
            self.assertEqual(row['missing'], 3)
        self.assertEqual(data['total_missing'],
                         sum(row['missing'] for row in by_code.values()))

    def test_11_unlocated_packing_rows(self):
        """A manual pack row without a machine SN is listed, not
        guessed into the basis."""
        data = self._summary()
        self.assertEqual(len(data['unlocated']), 1)
        self.assertEqual(data['unlocated'][0]['nameplate_code'],
                         '260000000099')
        self.assertEqual(data['basis_count'], 3)

    def test_12_retests_count_as_collected(self):
        """A second pass of an already collected machine does not open
        a gap (many rows, one collected pair)."""
        self._pass(self.order, 'a', '210000000001', 'ok')
        data = self._summary()
        by_code = {row['code']: row for row in data['by_code']}
        self.assertEqual(by_code['1003']['collected'], 2)

    def test_12b_retest_via_repair_counts_as_collected(self):
        """An NG pass closed by repair and re-tested still counts as
        one collected pair. The kernel sequence check only accepts a
        fail on first entry at a node, so the never-passed machine is
        the one that retests: its fail and re-test rows collapse into
        the one pair that flips it from missing to collected."""
        self._pass(self.order, 'a', '210000000003', 'ng', repair=True)
        self._pass(self.order, 'a', '210000000003', 'ok')
        data = self._summary()
        by_code = {row['code']: row for row in data['by_code']}
        self.assertEqual(by_code['1003']['collected'], 3)
        self.assertEqual(by_code['1003']['missing'], 0)

    def test_13_auto_fillable_hint(self):
        """An unlinked device report under the SN marks its gaps
        auto-fillable: a device re-push would land real values."""
        self.env['mes.test.record'].create({
            'company_id': self.company.id,
            'unit_id': self.m3.id,
            'node_id': self.node_a.id,
            'result': 'pass',
        })
        data = self._summary()
        by_code = {row['code']: row for row in data['by_code']}
        self.assertTrue(by_code['1003']['missing_sns'][0]['auto'])
        self.assertFalse(by_code['1002']['missing_sns'][0]['auto'])

    def test_14_no_ledger_link_is_degraded(self):
        """No ledger entry: no family to expect against -- the view
        shows the basis only and flags the degraded state."""
        self.env['sn.wsd.eip.pack.record'].create({
            'company_id': self.company.id,
            'info_type_code': '1090',
            'production_order_no': 'MO-DEG',
            'work_order_no': 'W-NOLEDGER',
            'unit_id': self.m1.id,
            'test_code': 'PK-DEG-1',
            'model_code': 'DDS102 220V 5(60)A',
            'nameplate_code': '260000000077',
            'number': 1,
            'unit': '只',
            'storage_date': '2026-11-30',
        })
        data = self.env['sn.wsd.eip.pass.record'].get_gap_summary(
            'W-NOLEDGER')
        self.assertTrue(data['degraded'])
        self.assertTrue(data['ledger_missing'])
        self.assertEqual(data['basis_count'], 1)
        self.assertEqual(data['by_code'], [])

    def test_15_summary_is_read_only(self):
        """The diff writes nothing."""
        Pass = self.env['sn.wsd.eip.pass.record']
        before = Pass.search_count([])
        self._summary()
        self.assertEqual(Pass.search_count([]), before)

    # ------------------------------------------------------------------
    # skeleton generation
    # ------------------------------------------------------------------

    def test_20_generates_a_prefilled_skeleton(self):
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1003')])
        self.assertEqual(len(row), 1)
        self.assertTrue(row.is_manual_import)
        self.assertFalse(row.pass_log_id)      # no pass anchor
        self.assertTrue(row.node_id)           # report-channel anchor
        self.assertEqual(row.test_code,
                         '1003-M%s' % row.id)  # anchor-free key
        self.assertEqual(row.work_order_no, self.order.name)
        self.assertEqual(row.mo_id, self.order)
        self.assertEqual(row.pcb_code, self.m3.sn)
        self.assertEqual(row.model_code, 'DDS102 220V 5(60)A')
        self.assertEqual(row.test_name, 'Board Test (FCT)')
        self.assertTrue(row.check_time)   # prefilled, editable
        self.assertTrue(row.device_no)    # workcenter chain resolved
        self.assertEqual(row.conclusion, 0)
        self.assertEqual(row.spec_family, 'meter')
        self.assertEqual(row.state, 'pending')

    def test_21_coexists_with_the_automatic_row(self):
        """The same (SN, code) may hold an automatic row and a skeleton
        at once: the re-test many-rows rule, no blocking."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name,
            [{'code': '1003', 'sn_ids': [self.m1.id]}])
        rows = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m1.sn),
            ('info_type_code', '=', '1003')])
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows.filtered('is_manual_import')), 1)

    def test_22_extraction_skips_skeleton_rows(self):
        """The buckets and the cron never touch skeleton rows: a
        directly applied extraction writes nothing."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1003')])
        row.write({'leakage_current': 1.2})
        row._apply_value_extraction()
        self.assertEqual(row.leakage_current, 1.2)
        self.assertFalse(row.line_ids)

    def test_23_report_channel_links_a_skeleton(self):
        """A device report landing after the skeleton was generated
        links it and extracts -- the auto-fill path stays open."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1003')])
        result = self.env['mes.test.record'].create({
            'company_id': self.company.id,
            'unit_id': self.m3.id,
            'node_id': self.node_a.id,
            'result': 'pass',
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
                    self.order.name, self._items_for_m3_1002())

    def test_25_generation_needs_the_ledger(self):
        with self.assertRaises(UserError):
            self.env['sn.wsd.eip.pass.record'].sudo(
            ).action_generate_gap_rows(
                'W-NOLEDGER', [{'code': '1003', 'sn_ids': [self.m1.id]}])

    # ------------------------------------------------------------------
    # online editing closure (fill -> re-clean -> snapshot)
    # ------------------------------------------------------------------

    def test_30_zero_input_skeleton_ships(self):
        """A value-less interface (1003) needs zero keystrokes: the
        prefilled skeleton qualifies on the order re-clean and the
        snapshot carries the prefilled device and time."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1003')])
        self.env['sn.wsd.eip.clean.order.wizard'].create({
            'work_order_no': self.order.name,
        }).action_re_clean()
        self.assertEqual(row.state, 'qualified')
        payload = row.outbox_ids.payload
        self.assertEqual(payload['DEVICE_NO'], row.device_no)
        self.assertEqual(payload['CHECK_TIME'],
                         fields.Datetime.to_string(row.check_time)[:19])

    def test_305_measured_skeleton_takes_paper_values(self):
        """A measured interface (1002) still needs its real paper
        values: typed into the cells, the re-clean ships them."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, [{'code': '1002', 'sn_ids': [self.m3.id]}])
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1002')])
        row.write({'device_no': 'DX01', 'check_duration': '60',
                   'testing_voltage': '4200', 'leakage_current': 2.0})
        self.env['sn.wsd.eip.clean.order.wizard'].create({
            'work_order_no': self.order.name,
        }).action_re_clean()
        self.assertEqual(row.state, 'qualified')
        self.assertEqual(row.outbox_ids.payload['LEAKAGE_CURRENT'], 2.0)

    def test_31_prebuilt_field_table_expands(self):
        """1007 skeletons carry the whole platform field table
        pre-created: the human only types measured values into two
        lines and the clean expands exactly those two snapshots."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, [{'code': '1007', 'sn_ids': [self.m3.id]}])
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1007')])
        # every platform name, pre-created as a locked field row
        self.assertEqual(len(row.line_ids), 23)
        for line in row.line_ids:
            line.actual_value = False
        row.line_ids.filtered(
            lambda line: line.project_name == '正向-有功-Ib1.0'
        ).actual_value = '0.12'
        row.line_ids.filtered(
            lambda line: line.project_name == '正向-有功-Ib0.5L'
        ).actual_value = '-0.08'
        row._eip_clean_rows()
        self.assertEqual(row.state, 'qualified')
        self.assertEqual(len(row.outbox_ids), 2)  # empty lines skip
        types = sorted(
            row.outbox_ids.mapped(
                lambda snap: snap.payload['AVERAGE_ERROR_TYPE']))
        self.assertEqual(types, ['D2', 'D3'])

    def test_32_inline_mode_edits_skeleton_directly(self):
        """In the inline-correction mode a skeleton row edits its
        columns directly (the values are human data, no fix record)."""
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
            ('info_type_code', '=', '1003')])
        row.with_context(
            eip_inline_edit=True, eip_fix_basis='paper record',
        ).write({'device_no': 'DX02'})
        self.assertEqual(row.device_no, 'DX02')
        self.assertFalse(row.fix_ids)

    def test_33_delivered_skeleton_is_frozen(self):
        self.env['sn.wsd.eip.pass.record'].sudo().action_generate_gap_rows(
            self.order.name, self._items_for_m3_1002())
        row = self.env['sn.wsd.eip.pass.record'].search([
            ('sn_name', '=', self.m3.sn),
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
        self.assertTrue(attachment.raw.content)
