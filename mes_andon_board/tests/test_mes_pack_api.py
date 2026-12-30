# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
import json

from odoo import fields
from odoo.tests import HttpCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesPackApi(HttpCase):
    """Requirement: /api/mes/v1/pack minimalist edge packing API. Single atomic
    transaction: every SN runs through the standard station pass engine
    (anti-skip, pass log, advance to done), then is bound to an auto-created or
    reused package; full boxes are auto-sealed, tail/partial boxes stay open."""

    def setUp(self):
        super().setUp()
        self.product = self.env['product.product'].create({
            'name': 'Pack API Smart Meter FG',
            'type': 'consu',
            'is_storable': True,
        })
        self.wc_pack = self.env['mrp.workcenter'].create({
            'name': 'Pack API Packing Station',
            'wc_type': 'station',
            'station_code': 'PACKAPI-ST-PACK',
        })
        # operation templates carry the station pass rights (master data)
        self.tpl_smt = self.env['mes.operation.template'].create({
            'code': 'PACKAPI_SMT', 'name': 'SMT Mount', 'node_type': 'start',
        })
        self.tpl_pack = self.env['mes.operation.template'].create({
            'code': 'PACKAPI_PACK', 'name': 'Packing', 'node_type': 'pack',
        })
        self.wc_pack.write({'operation_template_ids': [
            fields.Command.set([self.tpl_pack.id])]})
        self.route = self.env['mes.route'].create({
            'name': 'Pack API Route',
            'code': 'RT-PACKAPI-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        self.node_smt = self.env['mes.route.node'].create({
            'route_id': self.route.id,
            'sequence': 10,
            'code': 'PACKAPI_SMT',
            'name': 'SMT Mount',
            'node_type': 'start',
            'template_id': self.tpl_smt.id,
        })
        self.node_pack = self.env['mes.route.node'].create({
            'route_id': self.route.id,
            'sequence': 20,
            'code': 'PACKAPI_PACK',
            'name': 'Packing',
            'node_type': 'pack',
            'template_id': self.tpl_pack.id,
        })
        self.env['mes.route.edge'].create([
            {'route_id': self.route.id, 'from_node_id': self.node_smt.id, 'to_node_id': self.node_pack.id, 'condition_type': 'pass'},
        ])
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(self.route)

        self.mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 10.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': self.route.id,
        })
        self.mo.action_confirm()

        self.device = self.env['mes.iot.device'].create({
            'name': 'Pack API Packer',
            'code': 'PACKAPI-GW-PACK',
            'workcenter_id': self.wc_pack.id,
            'default_node_id': self.node_pack.id,
            'api_token': 'packapi-token-123456',
        })
        self.headers = {
            'X-MES-Device-Code': 'PACKAPI-GW-PACK',
            'X-MES-API-Token': 'packapi-token-123456',
        }

    def _create_unit(self, sn):
        return self.env['mes.unit'].create({
            'sn': sn,
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_pack.id])],
        })

    def _post_pack(self, payload, headers=None):
        req_headers = {'Content-Type': 'application/json'}
        req_headers.update(headers or self.headers)
        return self.url_open(
            '/api/mes/v1/pack',
            data=json.dumps(payload).encode('utf-8'),
            headers=req_headers,
        )

    def test_01_pack_box_creates_passes_binds_and_seals(self):
        """Upload 3 SNs into a new box: units pass at the packing node, get
        bound, and the full box is auto-sealed (capacity defaults to SN count)."""
        units = [self._create_unit(f'PACKAPI-U-{i:03d}') for i in range(1, 4)]
        resp = self._post_pack({
            'box_code': 'PACKAPI-BOX-001',
            'sns': [u.sn for u in units],
        })
        resp.raise_for_status()
        body = resp.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['control_command'], 'OK')
        data = body['data']
        self.assertEqual(data['box_code'], 'PACKAPI-BOX-001')
        self.assertEqual(data['mo_id'], self.mo.id)
        self.assertEqual(data['packed_qty'], 3)
        self.assertEqual(data['capacity'], 3)  # capacity defaults to SN count
        self.assertEqual(data['state'], 'sealed')  # full -> auto-sealed
        self.assertEqual(data['passed_sns'], [u.sn for u in units])
        self.assertEqual(data['bound_sns'], [u.sn for u in units])

        pkg = self.env['mes.package'].browse(data['package_id'])
        self.assertEqual(pkg.state, 'sealed')
        self.assertEqual(pkg.packed_qty, 3)
        self.assertEqual(pkg.mo_id, self.mo)
        # Each unit passed the packing station and finished
        for unit in units:
            self.assertEqual(unit.state, 'done')
            self.assertEqual(unit.package_id, pkg)
            self.assertEqual(unit.current_node_id, self.node_pack)
        pass_logs = self.env['mes.pass.log'].search([
            ('node_id', '=', self.node_pack.id), ('mo_id', '=', self.mo.id),
        ])
        self.assertEqual(len(pass_logs), 3)
        # 3-code binding audit trail was written
        self.assertTrue(self.env['mes.code.binding.log'].search_count([
            ('package_id', '=', pkg.id), ('action', '=', 'bind_package'),
        ]))
        # Device heartbeat/state were refreshed by the call
        self.assertEqual(self.device.state, 'online')
        self.assertTrue(self.device.last_heartbeat)

    def test_02_pack_with_external_sn_and_open_box(self):
        """Nameplate external SNs are bound; a partially filled box stays open
        and is reused until it reaches capacity and seals."""
        u1 = self._create_unit('PACKAPI-EXT-001')
        u2 = self._create_unit('PACKAPI-EXT-002')
        resp = self._post_pack({
            'box_code': 'PACKAPI-BOX-002',
            'sns': [
                {'sn': u1.sn, 'external_sn': 'NAMEPLATE-EXT-001'},
                {'sn': u2.sn},
            ],
            'capacity': 4,
        })
        resp.raise_for_status()
        body = resp.json()
        self.assertTrue(body['ok'])
        data = body['data']
        self.assertEqual(data['state'], 'open')  # tail/partial box stays open
        self.assertEqual(data['packed_qty'], 2)
        self.assertEqual(data['capacity'], 4)
        self.assertEqual(u1.external_sn, 'NAMEPLATE-EXT-001')
        self.assertFalse(u2.external_sn)

        # Top up the same box with two more units -> reaches capacity and seals
        u3 = self._create_unit('PACKAPI-EXT-003')
        u4 = self._create_unit('PACKAPI-EXT-004')
        resp2 = self._post_pack({
            'box_code': 'PACKAPI-BOX-002',
            'sns': [u3.sn, u4.sn],
        })
        resp2.raise_for_status()
        body2 = resp2.json()
        self.assertTrue(body2['ok'])
        self.assertEqual(body2['data']['state'], 'sealed')
        self.assertEqual(body2['data']['packed_qty'], 4)
        pkg = self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-002')])
        self.assertEqual(len(pkg), 1)  # box was reused, not duplicated
        self.assertEqual(pkg.unit_ids, u1 | u2 | u3 | u4)

    def test_03_pack_single_sn_key(self):
        """A single `sn` string is accepted and treated as a one-element batch."""
        unit = self._create_unit('PACKAPI-SINGLE-001')
        resp = self._post_pack({
            'box_code': 'PACKAPI-BOX-SINGLE',
            'sn': unit.sn,
        })
        resp.raise_for_status()
        body = resp.json()
        self.assertTrue(body['ok'])
        data = body['data']
        self.assertEqual(data['passed_sns'], [unit.sn])
        self.assertEqual(data['bound_sns'], [unit.sn])
        self.assertEqual(data['packed_qty'], 1)
        self.assertEqual(data['capacity'], 1)
        self.assertEqual(data['state'], 'sealed')
        self.assertEqual(unit.state, 'done')

    def test_04_pack_duplicate_sn_in_request(self):
        """Duplicate SNs inside one request are rejected atomically (no side effects)."""
        unit = self._create_unit('PACKAPI-DUP-001')
        resp = self._post_pack({
            'box_code': 'PACKAPI-BOX-DUP',
            'sns': [unit.sn, unit.sn],
        })
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])
        self.assertIn('Duplicate SN', resp.json()['error'])
        # Nothing was written
        self.assertFalse(self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-DUP')]))
        self.assertFalse(unit.package_id)
        self.assertFalse(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]))

    def test_05_pack_validation_errors(self):
        """Payload validation: missing box, empty/bad sns, unknown SN, unknown
        station, bad token."""
        unit = self._create_unit('PACKAPI-ERR-001')

        # Missing box_code
        resp = self._post_pack({'sns': [unit.sn]})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])

        # Empty sns list
        resp = self._post_pack({'box_code': 'PACKAPI-BOX-ERR', 'sns': []})
        self.assertEqual(resp.status_code, 400)

        # Invalid sns entry type
        resp = self._post_pack({'box_code': 'PACKAPI-BOX-ERR', 'sns': [42]})
        self.assertEqual(resp.status_code, 400)

        # Unknown SN
        resp = self._post_pack({'box_code': 'PACKAPI-BOX-ERR', 'sns': ['NO-SUCH-SN']})
        self.assertEqual(resp.status_code, 404)

        # Unknown station_code
        resp = self._post_pack({
            'box_code': 'PACKAPI-BOX-ERR',
            'station_code': 'NO-SUCH-STATION',
            'sns': [unit.sn],
        })
        self.assertEqual(resp.status_code, 404)

        # No package/unit side effects from the failed requests
        self.assertFalse(self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-ERR')]))
        self.assertFalse(unit.package_id)
        self.assertFalse(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]))

        # Wrong token -> 401
        resp = self._post_pack(
            {'box_code': 'PACKAPI-BOX-ERR', 'sns': [unit.sn]},
            headers={
                'X-MES-Device-Code': 'PACKAPI-GW-PACK',
                'X-MES-API-Token': 'wrong-token',
            },
        )
        self.assertEqual(resp.status_code, 401)

    def test_06_pack_sealed_box_rejected(self):
        """Uploading into an already sealed box is rejected with a business error."""
        unit = self._create_unit('PACKAPI-SEAL-001')
        resp = self._post_pack({'box_code': 'PACKAPI-BOX-SEAL', 'sns': [unit.sn]})
        resp.raise_for_status()
        self.assertEqual(resp.json()['data']['state'], 'sealed')

        other = self._create_unit('PACKAPI-SEAL-002')
        resp2 = self._post_pack({'box_code': 'PACKAPI-BOX-SEAL', 'sns': [other.sn]})
        self.assertEqual(resp2.status_code, 400)
        self.assertFalse(resp2.json()['ok'])
        # The whole second request rolled back: the unit never passed nor bound
        self.assertFalse(other.package_id)
        self.assertFalse(self.env['mes.pass.log'].search_count([('unit_id', '=', other.id)]))

    def test_07_pack_already_packed_unit_rejected(self):
        """A unit already packed in a box cannot be packed again, even into a new box."""
        unit = self._create_unit('PACKAPI-REPACK-001')
        resp = self._post_pack({'box_code': 'PACKAPI-BOX-REPACK', 'sns': [unit.sn]})
        resp.raise_for_status()
        pkg = self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-REPACK')])
        self.assertEqual(unit.package_id, pkg)

        resp2 = self._post_pack({'box_code': 'PACKAPI-BOX-REPACK2', 'sns': [unit.sn]})
        self.assertEqual(resp2.status_code, 400)
        self.assertFalse(resp2.json()['ok'])
        self.assertIn('already packed', resp2.json()['error'])
        # Original binding is untouched, no second box was created
        self.assertEqual(unit.package_id, pkg)
        self.assertFalse(self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-REPACK2')]))

    def test_08_pack_already_completed_unit_rejected(self):
        """A unit that already passed the packing node (done) is rejected: every
        SN must run through the standard pass engine inside the pack request."""
        unit = self._create_unit('PACKAPI-DONE-001')
        unit.action_pass(self.node_pack, self.wc_pack, result='pass')
        self.assertEqual(unit.state, 'done')
        # Push pass_time outside the 2-second anti-bounce window so the done-state guard triggers
        unit.pass_log_ids.write({'pass_time': fields.Datetime.now() - timedelta(seconds=10)})
        pass_count = self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)])

        resp = self._post_pack({'box_code': 'PACKAPI-BOX-DONE', 'sns': [unit.sn]})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])
        # The failed request left no package and did not duplicate pass logs
        self.assertFalse(self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-DONE')]))
        self.assertEqual(
            self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]),
            pass_count,
        )
        self.assertFalse(unit.package_id)

    def test_09_pack_requires_packing_node(self):
        """Without payload node, device default node, and MO route pack node the
        request is rejected instead of binding unpassed units."""
        route2 = self.env['mes.route'].create({
            'name': 'Pack API Route 2',
            'code': 'RT-PACKAPI-02',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        tpl_smt2 = self.env['mes.operation.template'].create({
            'code': 'PACKAPI_SMT2', 'name': 'SMT Mount 2',
            'node_type': 'start',
        })
        node_smt2 = self.env['mes.route.node'].create({
            'route_id': route2.id,
            'sequence': 10,
            'code': 'PACKAPI_SMT2',
            'name': 'SMT Mount 2',
            'node_type': 'start',
            'template_id': tpl_smt2.id,
        })
        activate_routes(route2)
        mo2 = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 5.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': route2.id,
        })
        mo2.action_confirm()
        device2 = self.env['mes.iot.device'].create({
            'name': 'Pack API Packer 2',
            'code': 'PACKAPI-GW-PACK2',
            'workcenter_id': self.wc_pack.id,  # no default_node_id
            'api_token': 'packapi-token-654321',
        })
        unit = self.env['mes.unit'].create({
            'sn': 'PACKAPI-NONODE-001',
            'mo_id': mo2.id,
            'product_id': self.product.id,
            'route_id': route2.id,
            'allowed_next_node_ids': [fields.Command.set([node_smt2.id])],
        })
        resp = self._post_pack(
            {'box_code': 'PACKAPI-BOX-NONODE', 'sns': [unit.sn]},
            headers={
                'X-MES-Device-Code': 'PACKAPI-GW-PACK2',
                'X-MES-API-Token': 'packapi-token-654321',
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Packing process node', resp.json()['error'])
        self.assertFalse(self.env['mes.package'].search([('code', '=', 'PACKAPI-BOX-NONODE')]))
        self.assertFalse(unit.package_id)
        self.assertFalse(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]))
        self.assertTrue(device2)
