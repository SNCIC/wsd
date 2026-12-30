# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, tagged

from .test_mes_andon_board import _create_base_mes_fixture


@tagged('post_install', '-at_install')
class TestMesIotApiSecurity(HttpCase):
    """Security, idempotency, savepoint rollback, and payload validation tests for MES IoT REST API."""

    def setUp(self):
        super().setUp()
        self.fx = _create_base_mes_fixture(self.env)
        self.dev_smt = self.env['mes.iot.device'].create({
            'name': 'Sec SMT Gateway',
            'code': 'SEC-GW-SMT',
            'workcenter_id': self.fx['wc_smt'].id,
            'default_node_id': self.fx['node_smt'].id,
            'api_token': 'sec-smt-token-987654',
        })
        self.dev_aoi = self.env['mes.iot.device'].create({
            'name': 'Sec AOI Tester',
            'code': 'SEC-GW-AOI',
            'workcenter_id': self.fx['wc_aoi'].id,
            'default_node_id': self.fx['node_aoi'].id,
            'api_token': 'sec-aoi-token-456789',
        })
        self.smt_headers = {
            'X-MES-Device-Code': 'SEC-GW-SMT',
            'X-MES-API-Token': 'sec-smt-token-987654',
        }
        self.aoi_headers = {
            'X-MES-Device-Code': 'SEC-GW-AOI',
            'X-MES-API-Token': 'sec-aoi-token-456789',
        }

    def _post_json(self, path, payload, headers=None):
        req_headers = {'Content-Type': 'application/json'}
        if headers:
            req_headers.update(headers)
        return self.url_open(
            path,
            data=json.dumps(payload).encode('utf-8'),
            headers=req_headers,
        )

    def _create_unit(self, sn, next_node=None):
        next_node = next_node or self.fx['node_smt']
        return self.env['mes.unit'].create({
            'sn': sn,
            'mo_id': self.fx['mo'].id,
            'product_id': self.fx['product'].id,
            'route_id': self.fx['route'].id,
            'allowed_next_node_ids': [fields.Command.set([next_node.id])],
        })

    def test_01_cross_company_node_rejected(self):
        """Device in Company A must be rejected when targeting a route node owned by Company B."""
        company_b = self.env['res.company'].create({'name': 'Foreign MES Company B'})
        route_b = self.env['mes.route'].with_company(company_b).create({
            'name': 'Foreign Route B',
            'code': 'RT-FOREIGN-B',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
            'company_id': company_b.id,
        })
        node_b = self.env['mes.route.node'].with_company(company_b).create({
            'route_id': route_b.id,
            'name': 'Foreign SMT Node',
            'code': 'FOREIGN_SMT_NODE',
            'sequence': 10,
            'node_type': 'start',
            'template_id': self.env['mes.operation.template'].with_company(
                company_b).create({
                    'code': 'SEC-FOREIGN-SMT', 'name': 'Foreign SMT Node',
                    'node_type': 'start', 'track_mode': 'sn_pass',
                    'company_id': company_b.id}).id,
        })
        unit = self._create_unit('SEC-XCO-001')

        # Attempt cross-company pass via node_id
        resp_id = self._post_json(
            '/api/mes/v1/pass',
            {'request_id': 'REQ-XCO-ID-01', 'sn': unit.sn, 'node_id': node_b.id, 'result': 'pass'},
            headers=self.smt_headers,
        )
        resp_id.raise_for_status()
        body_id = resp_id.json()
        self.assertFalse(body_id['ok'])
        self.assertEqual(body_id['control_command'], 'HOLD')
        self.assertIn('company', body_id['error'].lower())

        # Attempt cross-company pass via node_code
        resp_code = self._post_json(
            '/api/mes/v1/pass',
            {'request_id': 'REQ-XCO-CODE-01', 'sn': unit.sn, 'node_code': node_b.code, 'result': 'pass'},
            headers=self.smt_headers,
        )
        resp_code.raise_for_status()
        body_code = resp_code.json()
        self.assertFalse(body_code['ok'])
        self.assertEqual(body_code['control_command'], 'HOLD')
        self.assertIn('company', body_code['error'].lower())

        # Verify no pass log was created and both rejections were logged
        self.assertEqual(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]), 0)
        rejected_logs = self.env['mes.iot.api.log'].search([
            ('device_id', '=', self.dev_smt.id),
            ('request_id', 'in', ['REQ-XCO-ID-01', 'REQ-XCO-CODE-01']),
        ])
        self.assertEqual(len(rejected_logs), 2)
        self.assertTrue(all(log.status == 'rejected' for log in rejected_logs))

    def test_02_savepoint_rollback_on_downstream_error(self):
        """Downstream UserError after pass log creation must roll back partial writes yet log rejection."""
        unit = self._create_unit('SEC-SAVEPOINT-001', next_node=self.fx['node_aoi'])
        test_record_cls = type(self.env['mes.test.record'])

        def _failing_create_from_pass(*args, **kwargs):
            raise UserError('Simulated downstream hook rejection')

        with patch.object(test_record_cls, 'create_from_pass', side_effect=_failing_create_from_pass):
            resp = self._post_json(
                '/api/mes/v1/test_result',
                {
                    'request_id': 'REQ-SAVEPOINT-001',
                    'sn': unit.sn,
                    'result': 'pass',
                    'items': [{'code': 'V5', 'value': 5.01, 'result': 'pass'}],
                },
                headers=self.aoi_headers,
            )
        resp.raise_for_status()
        body = resp.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['control_command'], 'HOLD')
        self.assertIn('Simulated downstream hook rejection', body['error'])

        # Partial pass log must have been rolled back by savepoint
        self.assertEqual(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]), 0)
        # Rejected API log must still be persisted
        api_log = self.env['mes.iot.api.log'].search([
            ('device_id', '=', self.dev_aoi.id),
            ('endpoint', '=', 'test_result'),
            ('request_id', '=', 'REQ-SAVEPOINT-001'),
        ])
        self.assertEqual(len(api_log), 1)
        self.assertEqual(api_log.status, 'rejected')

    def test_03_concurrent_duplicate_request_id_replays_cached(self):
        """UniqueIndex collision on concurrent duplicate request_id must replay cached response without 500."""
        unit = self._create_unit('SEC-RACE-001')
        payload = {'request_id': 'REQ-RACE-001', 'sn': unit.sn, 'result': 'pass'}

        resp1 = self._post_json('/api/mes/v1/pass', payload, headers=self.smt_headers)
        resp1.raise_for_status()
        body1 = resp1.json()
        self.assertTrue(body1['ok'])
        self.assertFalse(body1['idempotent_replay'])

        # Simulate concurrent race: initial _replay_api_log check misses, forcing UniqueIndex conflict
        device_cls = type(self.dev_smt)
        orig_replay = device_cls._replay_api_log
        call_count = {'n': 0}

        def _racy_replay(rec, endpoint, request_id):
            call_count['n'] += 1
            if call_count['n'] == 1:
                return None
            return orig_replay(rec, endpoint, request_id)

        with patch.object(device_cls, '_replay_api_log', _racy_replay):
            body2, status2 = self.dev_smt.sudo().with_company(self.dev_smt.company_id)._process_idempotent_api(
                'pass', payload, remote_ip='127.0.0.1',
            )
        self.assertEqual(status2, 200)
        self.assertTrue(body2['ok'])
        self.assertTrue(body2['idempotent_replay'])
        self.assertEqual(body2['data']['pass_log_id'], body1['data']['pass_log_id'])
        self.assertEqual(self.env['mes.pass.log'].search_count([('unit_id', '=', unit.id)]), 1)

    def test_04_oversized_body_returns_413(self):
        """Request bodies larger than 256KB must be rejected with HTTP 413."""
        oversized = {'request_id': 'REQ-BIG-001', 'note': 'X' * (260 * 1024)}
        resp = self._post_json('/api/mes/v1/pass', oversized, headers=self.smt_headers)
        self.assertEqual(resp.status_code, 413)
        body = resp.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['control_command'], 'HOLD')

        resp_hb = self._post_json('/api/mes/v1/heartbeat', oversized, headers=self.smt_headers)
        self.assertEqual(resp_hb.status_code, 413)

    def test_05_invalid_test_items_return_400(self):
        """Malformed test_result.items must return HTTP 400 business error instead of 500."""
        unit = self._create_unit('SEC-ITEMS-001', next_node=self.fx['node_aoi'])
        invalid_cases = [
            ('not_a_list', 'bad-string'),
            ('too_many', [{'code': f'C{i}', 'value': 1.0, 'result': 'pass'} for i in range(201)]),
            ('non_dict_elem', ['not-a-dict']),
            ('bad_result', [{'code': 'V1', 'value': 5.0, 'result': 'unknown'}]),
            ('bad_value_str', [{'code': 'V1', 'value': 'NaN-str', 'result': 'pass'}]),
            ('bad_value_bool', [{'code': 'V1', 'value': True, 'result': 'pass'}]),
            ('bad_code_type', [{'code': 12345, 'value': 5.0, 'result': 'pass'}]),
        ]
        for label, bad_items in invalid_cases:
            resp = self._post_json(
                '/api/mes/v1/test_result',
                {
                    'request_id': f'REQ-BAD-ITEMS-{label}',
                    'sn': unit.sn,
                    'result': 'pass',
                    'items': bad_items,
                },
                headers=self.aoi_headers,
            )
            self.assertEqual(resp.status_code, 400, f'Expected 400 for case {label}, got {resp.status_code}')
            body = resp.json()
            self.assertFalse(body['ok'])
            self.assertEqual(body['control_command'], 'HOLD')

        # Direct ORM defensive validation in mes.test.record.create_from_pass
        pass_log = self.env['mes.pass.log'].create({
            'unit_id': unit.id,
            'mo_id': self.fx['mo'].id,
            'node_id': self.fx['node_aoi'].id,
            'workcenter_id': self.fx['wc_aoi'].id,
            'result': 'pass',
        })
        with self.assertRaises(UserError):
            self.env['mes.test.record'].create_from_pass(pass_log, items='not-a-list')
        with self.assertRaises(UserError):
            self.env['mes.test.record'].create_from_pass(pass_log, items=['not-a-dict'])
        with self.assertRaises(UserError):
            self.env['mes.test.record'].create_from_pass(pass_log, items=[{'code': 'V1', 'value': 'bad'}])
        with self.assertRaises(UserError):
            self.env['mes.test.record'].create_from_pass(pass_log, items=[{'code': 'V1', 'result': 'maybe'}])

    def test_06_heartbeat_idempotency(self):
        """Duplicate heartbeat request_id must replay cached response and not insert duplicate logs."""
        payload = {'request_id': 'REQ-HB-IDEMP-001', 'firmware_version': '2.1.0'}
        resp1 = self._post_json('/api/mes/v1/heartbeat', payload, headers=self.smt_headers)
        resp1.raise_for_status()
        body1 = resp1.json()
        self.assertTrue(body1['ok'])
        self.assertEqual(body1['control_command'], 'OK')

        resp2 = self._post_json('/api/mes/v1/heartbeat', payload, headers=self.smt_headers)
        resp2.raise_for_status()
        body2 = resp2.json()
        self.assertTrue(body2['ok'])
        self.assertTrue(body2.get('idempotent_replay'))
        self.assertEqual(body2['server_time'], body1['server_time'])

        hb_logs = self.env['mes.iot.api.log'].search([
            ('device_id', '=', self.dev_smt.id),
            ('endpoint', '=', 'heartbeat'),
            ('request_id', '=', 'REQ-HB-IDEMP-001'),
        ])
        self.assertEqual(len(hb_logs), 1)
