"""Device-API cross-order tests: SMT -> DIP one code through both orders.

Wire contracts stay frozen: scan-pass learns an optional manufacturing-order
number (M_MO_NUMBER / mo_number / workOrderNo / work_order), AOI learns the
optional workOrderNo, and both resolve-or-claim the SN on that order through
the mes_core kernel rules. Legacy reports without an order number keep their
old behavior (strict lookup, AOI live-MO fallback + dynamic claim)."""

from datetime import datetime

from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes
from odoo.addons.sn_wsd_api.models.api_scan_pass import ApiNotFound


@tagged('post_install', '-at_install')
class TestScanPassCrossMo(TransactionCase):
    """scan-pass / AOI with an explicit manufacturing order (dynamic claim)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.company_registry = 'HQ'
        cls.pcba_smt = cls.env['product.product'].create({
            'name': 'XAPI PCBA-SMT', 'default_code': 'XAPISMT',
            'type': 'consu', 'is_storable': True, 'tracking': 'lot',
        })
        cls.pcba_dip = cls.env['product.product'].create({
            'name': 'XAPI PCBA-DIP', 'default_code': 'XAPIDIP',
            'type': 'consu', 'is_storable': True,
        })
        cls.bom_dip = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_dip.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.pcba_smt.id, 'product_qty': 1.0,
            })],
        })
        Workcenter = cls.env['mrp.workcenter']
        Template = cls.env['mes.operation.template']
        cls.tpl_smt = Template.create({
            'code': 'XAPI-SMT-IN', 'name': 'XAPI-SMT-IN', 'node_type': 'start',
            'company_id': cls.company.id,
        })
        cls.tpl_smt_out = Template.create({
            'code': 'XAPI-SMT-OUT', 'name': 'XAPI-SMT-OUT',
            'node_type': 'normal', 'company_id': cls.company.id,
        })
        cls.tpl_dip = Template.create({
            'code': 'XAPI-DIP-IN', 'name': 'XAPI-DIP-IN', 'node_type': 'start',
            'company_id': cls.company.id,
        })
        cls.tpl_dip_out = Template.create({
            'code': 'XAPI-DIP-OUT', 'name': 'XAPI-DIP-OUT',
            'node_type': 'normal', 'company_id': cls.company.id,
        })
        cls.wc_smt = Workcenter.create({
            'name': 'XAPI-WC-SMT', 'code': 'XAPISMT', 'station_code': 'XAPISMT',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_smt.id])],
        })
        cls.wc_smt_out = Workcenter.create({
            'name': 'XAPI-WC-SMT-OUT', 'code': 'XAPISMTOUT',
            'station_code': 'XAPISMTOUT', 'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_smt_out.id])],
        })
        cls.wc_dip = Workcenter.create({
            'name': 'XAPI-WC-DIP', 'code': 'XAPIDIP', 'station_code': 'XAPIDIP',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_dip.id])],
        })
        cls.wc_dip_out = Workcenter.create({
            'name': 'XAPI-WC-DIP-OUT', 'code': 'XAPIDIPOUT',
            'station_code': 'XAPIDIPOUT', 'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_dip_out.id])],
        })
        Node = cls.env['mes.route.node']
        cls.route_smt = cls.env['mes.route'].create({
            'name': 'XAPI SMT Route', 'code': 'XAPISMT', 'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = Node.create({
            'route_id': cls.route_smt.id, 'sequence': 10, 'code': 'XAPI-SMT-IN',
            'name': 'XAPI-SMT-IN', 'node_type': 'start',
            'template_id': cls.tpl_smt.id,
        })
        cls.node_smt_out = Node.create({
            'route_id': cls.route_smt.id, 'sequence': 20, 'code': 'XAPI-SMT-OUT',
            'name': 'XAPI-SMT-OUT', 'node_type': 'normal',
            'template_id': cls.tpl_smt_out.id,
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_smt.id, 'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_smt_out.id, 'condition_type': 'pass',
        })
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(cls.route_smt)
        cls.route_dip = cls.env['mes.route'].create({
            'name': 'XAPI DIP Route', 'code': 'XAPIDIP', 'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_dip = Node.create({
            'route_id': cls.route_dip.id, 'sequence': 10, 'code': 'XAPI-DIP-IN',
            'name': 'XAPI-DIP-IN', 'node_type': 'start',
            'template_id': cls.tpl_dip.id,
        })
        cls.node_dip_out = Node.create({
            'route_id': cls.route_dip.id, 'sequence': 20, 'code': 'XAPI-DIP-OUT',
            'name': 'XAPI-DIP-OUT', 'node_type': 'normal',
            'template_id': cls.tpl_dip_out.id,
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_dip.id, 'from_node_id': cls.node_dip.id,
            'to_node_id': cls.node_dip_out.id, 'condition_type': 'pass',
        })
        activate_routes(cls.route_dip)

        cls.mo_smt = cls.env['mrp.production'].create({
            'product_id': cls.pcba_smt.id, 'product_qty': 10,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': cls.route_smt.id, 'company_id': cls.company.id,
        })
        cls.mo_smt.action_confirm()
        cls.mo_dip = cls.env['mrp.production'].create({
            'product_id': cls.pcba_dip.id, 'product_qty': 10,
            'bom_id': cls.bom_dip.id,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': cls.route_dip.id, 'company_id': cls.company.id,
        })
        cls.mo_dip.action_confirm()
        cls.employee = cls.env['hr.employee'].search(
            [('barcode', '=', 'XAPIOP')], limit=1) or cls.env[
            'hr.employee'].create({'name': 'XAPI Op', 'barcode': 'XAPIOP'})
        cls.service = cls.env['sn.wsd.api.service']

    def _create_done_smt_unit(self, sn):
        unit = self.env['mes.unit'].create({
            'sn': sn, 'unit_type': 'pcba',
            'mo_id': self.mo_smt.id, 'product_id': self.pcba_smt.id,
            'route_id': self.route_smt.id,
            'allowed_next_node_ids': [Command.set([self.node_smt.id])],
            'company_id': self.company.id,
        })
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        unit.action_pass(self.node_smt_out, self.wc_smt_out, result='pass')
        self.assertEqual(unit.state, 'done')
        return unit

    def _payload(self, **kw):
        payload = {
            'M_DATA_AUTH': 'HQ',
            'M_SN': 'XAPI0000001',
            'M_WORK_STATIONSN': 'XAPIDIP',
            'M_EMP': 'XAPIOP',
            'M_TEST_RESULT': 'OK',
        }
        payload.update(kw)
        return payload

    def _aoi_payload(self, **kw):
        payload = {
            'productSn': 'XAPI0000001',
            'machineName': 'XAPIDIP',
            'retestResult': 'OK',
            'stationResult': 'OK',
            'stationInfo': 'DIP-AOI',
            'testTime': '2026-12-07T10:00:00+08:00',
            'createTime': '2026-12-07T10:00:01+08:00',
            'operator': 'XAPIOP',
            'defectDetails': [],
        }
        payload.update(kw)
        return payload

    def _unit(self, sn, mo=None):
        domain = [('sn', '=', sn)]
        if mo:
            domain.append(('mo_id', '=', mo.id))
        return self.env['mes.unit'].sudo().search(domain, limit=1)

    # ------------------------------------------------------------------
    # scan-pass with an explicit manufacturing order
    # ------------------------------------------------------------------
    def test_01_mo_number_claims_done_smt_board(self):
        src = self._create_done_smt_unit('XAPI0000001')
        result = self.service.scan_pass(self._payload(
            M_MO_NUMBER=self.mo_dip.name))
        self.assertTrue(result['ok'])
        self.assertEqual(result['sn'], 'XAPI0000001')
        self.assertFalse(result['finished'])
        claimed = self._unit('XAPI0000001', mo=self.mo_dip)
        self.assertTrue(claimed)
        self.assertEqual(claimed.source_unit_id, src)
        self.assertEqual(claimed.state, 'in_progress')
        self.assertEqual(claimed.current_node_id, self.node_dip)
        # camelCase spelling works too (second board, AOI-style contract)
        self._create_done_smt_unit('XAPI0000002')
        result2 = self.service.scan_pass(self._payload(
            M_SN='XAPI0000002', workOrderNo=self.mo_dip.name))
        self.assertTrue(result2['ok'])
        self.assertTrue(self._unit('XAPI0000002', mo=self.mo_dip))

    def test_02_mo_number_dynamic_registration(self):
        # unknown SN on a dynamic source-unbound order registers and passes
        result = self.service.scan_pass(self._payload(
            M_SN='XAPIFRESH01', M_MO_NUMBER=self.mo_dip.name))
        self.assertTrue(result['ok'])
        fresh = self._unit('XAPIFRESH01', mo=self.mo_dip)
        self.assertTrue(fresh)
        self.assertFalse(fresh.source_unit_id)

    def test_03_mo_number_unknown_1015(self):
        self._create_done_smt_unit('XAPI0000003')
        with self.assertRaises(ApiNotFound):
            self.service.scan_pass(self._payload(
                M_MO_NUMBER='GHOST-MO-0001'))
        with self.assertRaises(ApiNotFound):
            self.service.scan_pass(self._payload(mo_number='GHOST-MO-0002'))

    def test_04_pre_assigned_mo_rejects_foreign_sn(self):
        self._create_done_smt_unit('XAPI0000004')
        mo_dip2 = self.env['mrp.production'].create({
            'product_id': self.pcba_dip.id, 'product_qty': 5,
            'bom_id': self.bom_dip.id,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': self.route_dip.id, 'company_id': self.company.id,
        })
        mo_dip2.action_confirm()
        mo_dip2.action_generate_mes_units(unit_type='pcba', qty=2)
        self.assertEqual(mo_dip2.mes_sn_mode, 'pre_assigned')
        with self.assertRaises(UserError):
            self.service.scan_pass(self._payload(
                M_SN='XAPI0000004', M_MO_NUMBER=mo_dip2.name))

    def test_05_component_report_is_idempotent_after_claim(self):
        self._create_done_smt_unit('XAPI0000005')
        result = self.service.scan_pass(self._payload(
            M_SN='XAPI0000005', M_MO_NUMBER=self.mo_dip.name,
            M_MAIN_ID='XAPI0000005'))
        self.assertTrue(result['ok'])
        claimed = self._unit('XAPI0000005', mo=self.mo_dip)
        # the claim's genealogy row IS the SMT binding: no placeholder row
        rows = claimed.component_ids
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.child_unit_id.sn, 'XAPI0000005')
        self.assertEqual(rows.child_unit_id.mo_id, self.mo_smt)
        self.assertFalse(rows.component_sn)

    # ------------------------------------------------------------------
    # AOI (DIP-AOI)
    # ------------------------------------------------------------------
    def test_06_aoi_work_order_no_claims(self):
        src = self._create_done_smt_unit('XAPI0000006')
        result = self.service.submit_aoi_result(self._aoi_payload(
            productSn='XAPI0000006', workOrderNo=self.mo_dip.name,
            testTime='2026-12-07T11:00:00+08:00'))
        self.assertTrue(result['ok'])
        self.assertTrue(result['test_result_id'])
        claimed = self._unit('XAPI0000006', mo=self.mo_dip)
        self.assertEqual(claimed.source_unit_id, src)
        self.assertEqual(claimed.current_node_id, self.node_dip)

    def test_07_aoi_legacy_done_board_claimed_at_dip_start(self):
        """No workOrderNo: a done SMT board scanned at a DIP-start station
        whose live order matches is dynamically claimed (legacy fallback)."""
        src = self._create_done_smt_unit('XAPI0000007')
        self.wc_dip.current_mo_id = self.mo_dip.id
        result = self.service.submit_aoi_result(self._aoi_payload(
            productSn='XAPI0000007',
            testTime='2026-12-07T12:00:00+08:00'))
        self.assertTrue(result['ok'])
        claimed = self._unit('XAPI0000007', mo=self.mo_dip)
        self.assertEqual(claimed.source_unit_id, src)

    def test_08_aoi_legacy_done_board_without_claim_target(self):
        """Done board scanned at a station with no other open order start:
        the kernel's "already completed" rejection stands (graded 1025)."""
        self._create_done_smt_unit('XAPI0000008')
        self.wc_dip.current_mo_id = self.mo_smt.id
        self.mo_dip.state = 'done'
        with self.assertRaises(UserError):
            self.service.submit_aoi_result(self._aoi_payload(
                productSn='XAPI0000008',
                testTime='2026-12-07T13:00:00+08:00'))

    # ------------------------------------------------------------------
    # unbind prefers the unit on the open order
    # ------------------------------------------------------------------
    def test_09_unbind_resolves_claimed_unit_on_open_mo(self):
        self._create_done_smt_unit('XAPI0000009')
        self.service.scan_pass(self._payload(
            M_SN='XAPI0000009', M_MO_NUMBER=self.mo_dip.name))
        claimed = self._unit('XAPI0000009', mo=self.mo_dip)
        self.assertEqual(len(claimed.component_ids), 1)
        # the SMT order is closed; the claimed DIP record must be the one
        # the unbind resolves to, and its genealogy row can be removed
        self.mo_smt.state = 'done'
        result = self.service.unbind_components({
            'sn': 'XAPI0000009',
            'componentSns': ['XAPI0000009'],
            'workStation': 'XAPIDIP',
            'employee': 'XAPIOP',
        })
        self.assertTrue(result['ok'])
        self.assertEqual(result['unbound'], 1)
        self.assertFalse(claimed.component_ids)

    def test_10_unbind_closed_mo_still_rejected(self):
        self._create_done_smt_unit('XAPI0000010')
        self.mo_smt.state = 'done'
        # no unit of this SN on an open order -> the fallback resolves the
        # closed SMT record -> ungraded business rejection (1025 fallback)
        with self.assertRaises(ValidationError):
            self.service.unbind_components({
                'sn': 'XAPI0000010',
                'componentSns': ['XAPI0000010'],
                'workStation': 'XAPIDIP',
                'employee': 'XAPIOP',
            })
