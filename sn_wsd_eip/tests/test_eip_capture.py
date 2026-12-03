from odoo import fields
from odoo.exceptions import UserError, ValidationError

from . import eip_test_common


class TestEipCapture(eip_test_common.EipCaptureCase):
    """Phase-1 capture: rows are born in the pass transaction with the
    common EIP fields; blocked units and unmapped nodes produce
    nothing."""

    def test_10_ok_pass_row_and_fields(self):
        order = self._make_mo()
        wcs = self._wcs()
        self._pass(order, 'a', '126100000001', 'ok')
        rows = self._rows('126100000001')
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.info_type_code, '1003')
        self.assertEqual(row.conclusion, 0)
        self.assertEqual(row.pcb_code, '126100000001')
        self.assertEqual(row.test_name, 'EIP-FCT')
        self.assertEqual(row.work_order_no, order.name)
        self.assertEqual(row.production_order_no, order.name)
        self.assertEqual(row.model_code, 'DDS102 220V 5(60)A')
        self.assertTrue(row.test_code.startswith('1003-'))
        self.assertTrue(row.check_time)
        self.assertEqual(row.state, 'pending')
        self.assertFalse(row.upload_time)
        self.assertEqual(row.standard_version, 2)
        # terminal channel: no report device, chain falls back to the
        # work-center station code
        self.assertEqual(row.device_no, wcs['a'].station_code)
        # anchors: the pass log, the unit and the MO
        self.assertTrue(row.pass_log_id)
        self.assertEqual(row.unit_id.sn, '126100000001')
        self.assertEqual(row.mo_id, order)
        self.assertEqual(row.node_id, self.node_a)

    def test_11_ng_pass(self):
        order = self._make_mo()
        self._pass(order, 'a', '126100000002', 'ng')
        row = self._rows('126100000002')
        self.assertEqual(len(row), 1)
        self.assertEqual(row.conclusion, 1)

    def test_20_retest_two_rows(self):
        order = self._make_mo()
        self._pass(order, 'a', '126100000003', 'ng', repair=True)
        self._pass(order, 'a', '126100000003', 'ok')
        rows = self._rows('126100000003')
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(rows.mapped('conclusion')), [0, 1])
        codes = rows.mapped('test_code')
        self.assertEqual(len(set(codes)), 2)
        # aging interface rows carry no PCB identity (spec has none)
        self._pass(order, 'b', '126100000003', 'ok')
        aging = self._rows('126100000003').filtered(
            lambda r: r.info_type_code == '1011')
        self.assertEqual(len(aging), 1)
        self.assertFalse(aging.pcb_code)

    def test_30_scrapped_unit_not_collected(self):
        order = self._make_mo()
        unit = self._make_unit('126100000004', order)
        unit.write({'state': 'scrapped'})
        # a scrapped unit cannot even pass: no pass log, no row
        with self.assertRaises(UserError):
            unit.action_pass(self.node_a, self.wc_a, result='pass')
        self.assertFalse(self._rows('126100000004'))

    def test_40_unmapped_operation_not_collected(self):
        order = self._make_mo()
        self._pass(order, 'a', '126100000005', 'ok')
        self._pass(order, 'b', '126100000005', 'ok')
        self._pass(order, 'c', '126100000005', 'ok')
        rows = self._rows('126100000005')
        self.assertEqual(sorted(rows.mapped('info_type_code')),
                         ['1003', '1011'])

    def test_50_device_chain_equipment(self):
        order = self._make_mo()
        equipment = self.env['maintenance.equipment'].create({
            'name': 'Reflow Oven 1', 'equipment_code': 'RF-EIP-01',
            'workcenter_id': self.wc_a.id})
        self._pass(order, 'a', '126100000006', 'ok')
        row = self._rows('126100000006')
        self.assertEqual(row.device_no, 'RF-EIP-01')
        self.assertEqual(row.equipment_id, equipment)

    def test_60_clear_pass_keeps_row(self):
        order = self._make_mo()
        unit = self._pass(order, 'a', '126100000007', 'ok')
        row = self._rows('126100000007')
        self.assertEqual(len(row), 1)
        # dropping the anchor pass log keeps the row (set null) and
        # every snapshot column
        row.pass_log_id.unlink()
        row.invalidate_recordset()
        self.assertTrue(row.exists())
        self.assertFalse(row.pass_log_id)
        # snapshots survive the anchor drop
        self.assertEqual(row.sn_name, '126100000007')
        self.assertEqual(row.work_order_no, order.name)
        self.assertEqual(row.conclusion, 0)

    # ------------------------------------------------------------------
    # multi-code operations (2026-11-27 joint-test finding): one pass on
    # a station mapped to several interfaces spawns one row per code
    # ------------------------------------------------------------------
    def test_70_multi_code_pass_one_row_per_code(self):
        Mapping = self.env['sn.wsd.eip.operation.mapping']
        Mapping.create({'node_id': self.node_a.id, 'info_code': '1005'})
        order = self._make_mo()
        self._pass(order, 'a', '126100000010', 'ok')
        rows = self._rows('126100000010')
        self.assertEqual(sorted(rows.mapped('info_type_code')),
                         ['1003', '1005'])
        # same pass anchor, one test_code per code, common fields equal
        self.assertEqual(len(rows.mapped('pass_log_id')), 1)
        self.assertEqual(
            sorted(rows.mapped('test_code')),
            ['1003-%d' % rows[0].pass_log_id.id,
             '1005-%d' % rows[0].pass_log_id.id])
        self.assertEqual(rows.mapped('sn_name'),
                         ['126100000010', '126100000010'])
        # re-running the capture hook stays idempotent per code
        self.env['sn.wsd.eip.pass.record']._capture_from_pass_log(
            rows.pass_log_id)
        rows = self._rows('126100000010')
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(rows.mapped('info_type_code')),
                         ['1003', '1005'])

    def test_71_multi_code_report_feeds_all_rows(self):
        Mapping = self.env['sn.wsd.eip.operation.mapping']
        Mapping.create({'node_id': self.node_a.id, 'info_code': '1005'})
        self.env['sn.wsd.eip.value.mapping'].create({
            'info_type_code': '1005', 'source_kind': 'detail_item',
            'source_key': 'Battery Current', 'eip_field': 'current_value'})
        order = self._make_mo()
        unit = self._pass(order, 'a', '126100000011', 'ok')
        result = self.env['mes.test.record'].create({
            'unit_id': unit.id,
            'node_id': self.node_a.id,
            'result': 'pass',
            'item_ids': [(0, 0, {
                'item_code': 'Battery Current',
                'item_name': 'Battery Current',
                'measured_val': 12.5,
                'item_result': 'pass',
            })],
        })
        rows = self._rows('126100000011')
        self.assertEqual(len(rows), 2)
        # the single report fed every row of the pass
        self.assertEqual(rows.mapped('test_result_id'), result)
        by_code = {row.info_type_code: row for row in rows}
        # each row extracted only its own code's value mappings
        self.assertEqual(by_code['1005'].current_value, 12.5)
        self.assertFalse(by_code['1003'].current_value)


class TestEipNormalization(eip_test_common.EipCaptureCase):
    """One EIP work order covers the SMT / DIP / assembly MOs: the
    capture writes the ledger numbers, an unlinked MO keeps its own,
    the ledger rewrites the undelivered rows when it is saved."""

    def _ledger(self, main, *linked, wo_no=None, ipo_no=None):
        return self.env['sn.wsd.eip.work.order'].create({
            'mo_id': main.id,
            'mo_ids': [(6, 0, [main.id] + [o.id for o in linked])],
            'wo_no': wo_no or main.name,
            'ipo_no': ipo_no or 'IPO-%s' % main.name,
        })

    def _pack(self, order, nameplate, state=None):
        pack = self.env['sn.wsd.eip.pack.record'].create({
            'info_type_code': '1090',
            'production_order_no': order.name,
            'work_order_no': order.name,
            'test_code': 'PACK-%s' % nameplate,
            'model_code': 'DDS102 220V 5(60)A',
            'nameplate_code': nameplate,
            'unit': '只',
            'storage_date': fields.Date.today(),
        })
        if state:
            pack.write({'state': state})
        return pack

    # ------------------------------------------------------------------
    # capture: linked MO -> ledger numbers
    # ------------------------------------------------------------------
    def test_10_linked_order_reports_ledger_numbers(self):
        main = self._make_mo()
        smt = self._make_mo()
        ledger = self._ledger(main, smt)
        self._pass(smt, 'a', '126100000101', 'ok')
        row = self._rows('126100000101')
        self.assertEqual(len(row), 1)
        self.assertEqual(row.work_order_no, ledger.wo_no)
        self.assertEqual(row.production_order_no, ledger.ipo_no)
        # the row keeps its own true MO
        self.assertEqual(row.mo_id, smt)

    def test_11_unlinked_order_keeps_its_numbers(self):
        main = self._make_mo()
        other = self._make_mo()
        self._ledger(main)
        self._pass(other, 'a', '126100000102', 'ok')
        row = self._rows('126100000102')
        self.assertEqual(row.work_order_no, other.name)
        self.assertEqual(row.production_order_no, other.name)

    def test_12_multi_code_rows_share_the_ledger_numbers(self):
        self.env['sn.wsd.eip.operation.mapping'].create({
            'node_id': self.node_a.id, 'info_code': '1005'})
        main = self._make_mo()
        dip = self._make_mo()
        ledger = self._ledger(main, dip)
        self._pass(dip, 'a', '126100000103', 'ok')
        rows = self._rows('126100000103')
        self.assertEqual(sorted(rows.mapped('info_type_code')),
                         ['1003', '1005'])
        # one pass, one row per code, every row carries the same ledger
        # numbers
        self.assertEqual(set(rows.mapped('work_order_no')), {ledger.wo_no})
        self.assertEqual(set(rows.mapped('production_order_no')),
                         {ledger.ipo_no})

    def test_13_overview_finds_the_linked_line_under_the_ledger(self):
        """The work-order overview is keyed by the reported number: a
        row captured under a linked MO shows up under the ledger number
        (the three lines converge on one page)."""
        main = self._make_mo()
        smt = self._make_mo()
        self._ledger(main, smt)
        self._pass(smt, 'a', '126100000107', 'ok')
        overview = self.env['sn.wsd.eip.pass.record'].get_overview(main.name)
        steps = {row['code']: row for row in overview['pass']}
        self.assertIn('1003', steps)
        self.assertEqual(steps['1003']['units'], 1)

    # ------------------------------------------------------------------
    # ledger constraints
    # ------------------------------------------------------------------
    def test_20_onchange_adds_the_main_order_to_the_list(self):
        main = self._make_mo()
        work = self.env['sn.wsd.eip.work.order'].new({'mo_id': main.id})
        work._onchange_mo_id()
        self.assertEqual(work.wo_no, main.name)
        self.assertEqual(work.mo_ids.mapped('name'), [main.name])

    def test_21_main_order_must_be_linked(self):
        main = self._make_mo()
        other = self._make_mo()
        with self.assertRaises(ValidationError):
            self.env['sn.wsd.eip.work.order'].create({
                'mo_id': main.id,
                'mo_ids': [(6, 0, [other.id])],
                'wo_no': main.name,
                'ipo_no': 'IPO-SECOND',
            })

    def test_22_one_mo_belongs_to_one_work_order(self):
        main = self._make_mo()
        first = self._ledger(main)
        with self.assertRaises(ValidationError) as caught:
            self.env['sn.wsd.eip.work.order'].create({
                'mo_id': main.id,
                'mo_ids': [(6, 0, [main.id])],
                'wo_no': 'WO-SECOND',
                'ipo_no': 'IPO-SECOND',
            })
        self.assertIn(first.wo_no, str(caught.exception))

    def test_23_linked_order_cannot_join_a_second_work_order(self):
        main = self._make_mo()
        smt = self._make_mo()
        self._ledger(main, smt)
        with self.assertRaises(ValidationError) as caught:
            self.env['sn.wsd.eip.work.order'].create({
                'mo_ids': [(6, 0, [smt.id])],
                'wo_no': 'WO-THIRD',
                'ipo_no': 'IPO-THIRD',
            })
        self.assertIn(smt.name, str(caught.exception))

    # ------------------------------------------------------------------
    # write-back on ledger save
    # ------------------------------------------------------------------
    def test_30_late_link_rewrites_undelivered_rows(self):
        order = self._make_mo()
        main = self._make_mo()
        self._pass(order, 'a', '126100000104', 'ok')
        pack = self._pack(order, '260000000104')
        row = self._rows('126100000104')
        self.assertEqual(row.work_order_no, order.name)
        ledger = self._ledger(main, order)
        row.invalidate_recordset()
        pack.invalidate_recordset()
        self.assertEqual(row.work_order_no, main.name)
        self.assertEqual(row.production_order_no, ledger.ipo_no)
        self.assertEqual(pack.work_order_no, main.name)
        self.assertEqual(pack.production_order_no, ledger.ipo_no)
        # the gateway payload is read off the columns: it reports the
        # ledger numbers too
        payload = pack._eip_pack_payloads()[0]
        self.assertEqual(payload['WORK_ORDER_CODE'], main.name)
        self.assertEqual(payload['PRODUCTION_ORDER_ID'], ledger.ipo_no)

    def test_31_delivered_rows_stay_frozen(self):
        order = self._make_mo()
        main = self._make_mo()
        self._pass(order, 'a', '126100000105', 'ok')
        pack = self._pack(order, '260000000105', state='delivered')
        row = self._rows('126100000105')
        row.write({'state': 'delivered'})
        self._ledger(main, order)
        row.invalidate_recordset()
        pack.invalidate_recordset()
        self.assertEqual(row.work_order_no, order.name)
        self.assertEqual(pack.work_order_no, order.name)

    def test_32_change_main_rewrites_to_the_new_numbers(self):
        assembly = self._make_mo()
        smt = self._make_mo()
        dip = self._make_mo()
        work = self._ledger(assembly, smt, dip)
        self._pass(dip, 'a', '126100000106', 'ok')
        pack = self._pack(dip, '260000000106')
        row = self._rows('126100000106')
        self.assertEqual(row.work_order_no, assembly.name)
        work.write({
            'mo_id': smt.id,
            'wo_no': smt.name,
            'ipo_no': 'IPO-CHANGED',
        })
        row.invalidate_recordset()
        pack.invalidate_recordset()
        self.assertEqual(row.work_order_no, smt.name)
        self.assertEqual(row.production_order_no, 'IPO-CHANGED')
        self.assertEqual(pack.work_order_no, smt.name)
        self.assertEqual(pack.production_order_no, 'IPO-CHANGED')
