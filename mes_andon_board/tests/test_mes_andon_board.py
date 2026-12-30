# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, TransactionCase, tagged


def _create_base_mes_fixture(env):
    """Create minimal shared product, workcenters, route, MO, and units for tests."""
    product = env['product.product'].create({
        'name': 'Andon Test Smart Meter PCBA',
        'type': 'consu',
        'is_storable': True,
    })
    line = env['mrp.workcenter'].create({
        'name': 'Andon SMT Line 1',
        'wc_type': 'line',
        'station_code': 'ANDON-LINE-01',
    })
    wc_smt = env['mrp.workcenter'].create({
        'name': 'Andon SMT Station',
        'wc_type': 'station',
        'parent_id': line.id,
        'station_code': 'ANDON-SMT-01',
        'andon_consecutive_ng_limit': 3,
        'andon_fpy_window': 0,
    })
    wc_aoi = env['mrp.workcenter'].create({
        'name': 'Andon AOI Station',
        'wc_type': 'station',
        'parent_id': line.id,
        'station_code': 'ANDON-AOI-01',
        'andon_consecutive_ng_limit': 3,
        'andon_fpy_window': 0,
    })
    defect = env['mes.defect.code'].create({
        'code': 'ANDON-NG-01',
        'name': 'Solder Bridge',
        'category': 'smt',
    })
    # operation templates carry the station pass rights (master data):
    # every node runs one template, each station carries the templates it
    # may run on operation_template_ids
    tpl_smt = env['mes.operation.template'].create({
        'code': 'ANDON_SMT', 'name': 'SMT Mount', 'node_type': 'start',
    })
    tpl_aoi = env['mes.operation.template'].create({
        'code': 'ANDON_AOI', 'name': 'AOI Test', 'node_type': 'inspect',
    })
    tpl_repair = env['mes.operation.template'].create({
        'code': 'ANDON_REP', 'name': 'Repair', 'node_type': 'repair',
    })
    wc_smt.write({'operation_template_ids': [
        fields.Command.set([tpl_smt.id])]})
    wc_aoi.write({'operation_template_ids': [
        fields.Command.set([tpl_aoi.id])]})
    route = env['mes.route'].create({
        'name': 'Andon Test Route',
        'code': 'RT-ANDON-01',
        'version': '1.0',
        'default_track_mode': 'sn_pass',
    })
    node_smt = env['mes.route.node'].create({
        'route_id': route.id,
        'name': 'SMT Mount',
        'code': 'ANDON_SMT',
        'sequence': 10,
        'node_type': 'start',
        'template_id': tpl_smt.id,
    })
    node_aoi = env['mes.route.node'].create({
        'route_id': route.id,
        'name': 'AOI Test',
        'code': 'ANDON_AOI',
        'sequence': 20,
        'node_type': 'inspect',
        'template_id': tpl_aoi.id,
    })
    node_repair = env['mes.route.node'].create({
        'route_id': route.id,
        'name': 'Repair',
        'code': 'ANDON_REP',
        'sequence': 30,
        'node_type': 'repair',
        'template_id': tpl_repair.id,
    })
    env['mes.route.edge'].create([
        {
            'route_id': route.id,
            'from_node_id': node_smt.id,
            'to_node_id': node_aoi.id,
            'condition_type': 'pass',
        },
        {
            'route_id': route.id,
            'from_node_id': node_aoi.id,
            'to_node_id': node_repair.id,
            'condition_type': 'fail',
        },
    ])
    mo = env['mrp.production'].create({
        'product_id': product.id,
        'product_qty': 10.0,
        'qty_producing': 4.0,
    })
    wc_smt.current_mo_id = mo.id
    wc_aoi.current_mo_id = mo.id
    return {
        'product': product,
        'line': line,
        'wc_smt': wc_smt,
        'wc_aoi': wc_aoi,
        'defect': defect,
        'route': route,
        'node_smt': node_smt,
        'node_aoi': node_aoi,
        'node_repair': node_repair,
        'mo': mo,
    }


@tagged('post_install', '-at_install')
class TestMesAndonBoardLogic(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fx = _create_base_mes_fixture(cls.env)
        cls.user_l1 = cls.env['res.users'].create({
            'name': 'Line Lead L1',
            'login': 'andon_l1_lead',
            'email': 'l1@example.com',
            'group_ids': [fields.Command.set([cls.env.ref('mes_core.mes_core_group_user').id])],
        })
        cls.user_l2 = cls.env['res.users'].create({
            'name': 'Workshop Supervisor L2',
            'login': 'andon_l2_sup',
            'email': 'l2@example.com',
            'group_ids': [fields.Command.set([cls.env.ref('mes_core.mes_core_group_user').id])],
        })
        cls.user_l3 = cls.env['res.users'].create({
            'name': 'Plant Director L3',
            'login': 'andon_l3_dir',
            'email': 'l3@example.com',
            'group_ids': [fields.Command.set([cls.env.ref('mes_core.mes_core_group_manager').id])],
        })

    def test_01_andon_l1_l2_l3_escalation_and_wecom_payload(self):
        """Test L1 -> L2 -> L3 timeout escalation and WeCom markdown webhook payload in dry-run."""
        rule = self.env['mes.andon.rule'].create({
            'name': 'SMT Line 1 Quality Escalation',
            'trigger_rule': 'consecutive_ng',
            'workcenter_id': self.fx['line'].id,
            'l1_delay_minutes': 0,
            'l2_delay_minutes': 15,
            'l3_delay_minutes': 30,
            'l1_user_ids': [fields.Command.set([self.user_l1.id])],
            'l2_user_ids': [fields.Command.set([self.user_l2.id])],
            'l3_user_ids': [fields.Command.set([self.user_l3.id])],
            'webhook_channel': 'wecom',
            'webhook_url': 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test-dry-run',
            'dry_run': True,
        })

        t0 = fields.Datetime.now()
        alert = self.fx['wc_aoi'].action_lock_by_quality(
            'consecutive_ng',
            '3 consecutive NG on AOI',
            mo=self.fx['mo'],
            node=self.fx['node_aoi'],
        )
        # Immediate L1 escalation on create (delay = 0)
        self.assertEqual(alert.escalation_rule_id, rule)
        self.assertEqual(alert.escalation_level, 'l1')
        self.assertTrue(alert.l1_notified_at)
        self.assertFalse(alert.l2_notified_at)
        self.assertEqual(len(alert.push_log_ids), 1)
        l1_log = alert.push_log_ids[0]
        self.assertEqual(l1_log.state, 'simulated')
        self.assertEqual(l1_log.channel, 'wecom')
        l1_payload = json.loads(l1_log.payload_json)
        self.assertEqual(l1_payload['msgtype'], 'markdown')
        self.assertIn('[MES Andon L1]', l1_payload['markdown']['content'])
        self.assertIn('Line Lead L1', l1_payload['markdown']['content'])

        # At T0 + 10 min -> still L1, no duplicate push
        self.env['qms.andon.alert']._cron_escalate_andon_alerts(now=t0 + timedelta(minutes=10))
        self.assertEqual(alert.escalation_level, 'l1')
        self.assertEqual(len(alert.push_log_ids), 1)

        # At T0 + 16 min -> escalates to L2
        self.env['qms.andon.alert']._cron_escalate_andon_alerts(now=t0 + timedelta(minutes=16))
        self.assertEqual(alert.escalation_level, 'l2')
        self.assertTrue(alert.l2_notified_at)
        self.assertEqual(len(alert.push_log_ids), 2)

        # At T0 + 35 min -> escalates to L3
        self.env['qms.andon.alert']._cron_escalate_andon_alerts(now=t0 + timedelta(minutes=35))
        self.assertEqual(alert.escalation_level, 'l3')
        self.assertTrue(alert.l3_notified_at)
        self.assertEqual(len(alert.push_log_ids), 3)
        l3_log = alert.push_log_ids.filtered(lambda l: l.escalation_level == 'l3')
        self.assertIn('Plant Director L3', l3_log.recipient_names)

        # Push log retry increments retry_count
        l3_log.write({'state': 'failed', 'error_message': 'Simulated transient error'})
        l3_log.action_retry_push()
        self.assertEqual(l3_log.retry_count, 1)
        self.assertEqual(l3_log.state, 'simulated')

    def test_02_dingtalk_payload_signing_and_ssrf_guard(self):
        """Test DingTalk markdown payload, HMAC-SHA256 signing, and SSRF URL rejection."""
        rule = self.env['mes.andon.rule'].create({
            'name': 'DingTalk All Alerts',
            'trigger_rule': 'all',
            'l1_delay_minutes': 0,
            'l2_delay_minutes': 10,
            'l3_delay_minutes': 20,
            'l3_user_ids': [fields.Command.set([self.user_l3.id])],
            'webhook_channel': 'dingtalk',
            'webhook_url': 'https://oapi.dingtalk.com/robot/send?access_token=demo',
            'webhook_secret': 'SECtestsecret123',
            'dry_run': True,
        })
        alert = self.fx['wc_smt'].action_lock_by_quality('manual', 'Manual hold test')
        payload = rule._build_webhook_payload(alert, 'l3', elapsed_minutes=25.0)
        self.assertEqual(payload['msgtype'], 'markdown')
        self.assertTrue(payload['at']['isAtAll'])
        self.assertIn('[MES Andon L3]', payload['markdown']['title'])

        signed = rule._build_dingtalk_signed_url(rule.webhook_url, rule.webhook_secret, timestamp_ms=1700000000000)
        self.assertIn('&timestamp=1700000000000&sign=', signed)

        # SSRF protection: reject HTTP, localhost, and private/metadata IPs
        for bad_url in (
            'http://oapi.dingtalk.com/robot/send',
            'https://localhost/hook',
            'https://127.0.0.1/hook',
            'https://169.254.169.254/latest/meta-data/',
            'https://10.0.0.1/internal',
        ):
            with self.assertRaises(ValidationError):
                rule.write({'webhook_url': bad_url})

    def test_03_heartbeat_timeout_and_dashboard_aggregation(self):
        """Test device heartbeat timeout cron, dashboard KPI aggregation, and token field ACL."""
        dev = self.env['mes.iot.device'].create({
            'name': 'SMT Edge Gateway 1',
            'code': 'GW-SMT-01',
            'workcenter_id': self.fx['wc_smt'].id,
            'default_node_id': self.fx['node_smt'].id,
            'heartbeat_timeout_sec': 60,
        })
        # Non-manager operator cannot read api_token
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            dev.with_user(self.user_l1).read(['api_token'])

        # Heartbeat marks device online
        hb = dev._process_heartbeat({'firmware_version': '1.2.3'}, remote_ip='10.10.0.5')
        self.assertEqual(hb['control_command'], 'OK')
        self.assertEqual(dev.state, 'online')
        self.assertEqual(dev.firmware_version, '1.2.3')

        # Create 2 units: 1 PASS, 1 FAIL at AOI -> 50% FPY on AOI, 100% on SMT -> overall 2 pass / 1 fail = 66.7%
        u1 = self.env['mes.unit'].create({
            'sn': 'ANDON-SN-DASH-1',
            'mo_id': self.fx['mo'].id,
            'product_id': self.fx['product'].id,
            'route_id': self.fx['route'].id,
            'allowed_next_node_ids': [fields.Command.set([self.fx['node_smt'].id])],
        })
        u2 = self.env['mes.unit'].create({
            'sn': 'ANDON-SN-DASH-2',
            'mo_id': self.fx['mo'].id,
            'product_id': self.fx['product'].id,
            'route_id': self.fx['route'].id,
            'allowed_next_node_ids': [fields.Command.set([self.fx['node_smt'].id])],
        })
        u1.action_pass(node=self.fx['node_smt'], workcenter=self.fx['wc_smt'], result='pass')
        u2.action_pass(node=self.fx['node_smt'], workcenter=self.fx['wc_smt'], result='pass')
        u1.action_pass(node=self.fx['node_aoi'], workcenter=self.fx['wc_aoi'], result='pass')
        u2.action_pass(node=self.fx['node_aoi'], workcenter=self.fx['wc_aoi'], result='fail')

        # Trigger an Andon alert on AOI
        self.fx['wc_aoi'].action_lock_by_quality('manual', 'Dashboard visibility test')

        # Operator calls dashboard aggregation API
        self.env.invalidate_all()
        board = self.env['mes.iot.device'].with_user(self.user_l1).get_shopfloor_board_data(
            workcenter_id=self.fx['line'].id,
        )
        summary = board['summary']
        self.assertEqual(summary['total_pass_today'], 3)
        self.assertEqual(summary['total_fail_today'], 1)
        self.assertAlmostEqual(summary['overall_fpy'], 75.0, places=1)
        self.assertEqual(summary['total_plan_qty'], 10.0)
        self.assertEqual(summary['total_produced_qty'], 4.0)
        self.assertAlmostEqual(summary['achievement_rate'], 40.0, places=1)
        self.assertEqual(summary['devices_online'], 1)
        self.assertEqual(summary['active_alerts_count'], 1)
        self.assertTrue(any(a['workcenter_name'] == 'Andon AOI Station' for a in board['active_alerts']))

        # Stale heartbeat cron marks device offline after 120s
        stale_count = self.env['mes.iot.device']._cron_check_device_heartbeats(
            now=dev.last_heartbeat + timedelta(seconds=120),
        )
        self.assertEqual(stale_count, 1)
        self.assertEqual(dev.state, 'offline')


@tagged('post_install', '-at_install')
class TestMesIotRestApiHttp(HttpCase):

    def setUp(self):
        super().setUp()
        self.fx = _create_base_mes_fixture(self.env)
        self.dev_smt = self.env['mes.iot.device'].create({
            'name': 'HTTP SMT Gateway',
            'code': 'HTTP-GW-SMT',
            'workcenter_id': self.fx['wc_smt'].id,
            'default_node_id': self.fx['node_smt'].id,
            'api_token': 'secret-smt-token-123456',
        })
        self.dev_aoi = self.env['mes.iot.device'].create({
            'name': 'HTTP AOI Tester',
            'code': 'HTTP-GW-AOI',
            'workcenter_id': self.fx['wc_aoi'].id,
            'default_node_id': self.fx['node_aoi'].id,
            'api_token': 'secret-aoi-token-654321',
        })

    def _post_json(self, path, payload, headers=None):
        req_headers = {'Content-Type': 'application/json'}
        if headers:
            req_headers.update(headers)
        return self.url_open(
            path,
            data=json.dumps(payload).encode('utf-8'),
            headers=req_headers,
        )

    def test_01_token_auth_and_heartbeat(self):
        """Verify 401 on missing/wrong token and 200 on valid token + manual lock reverse command."""
        # Missing credentials -> 401
        resp = self._post_json('/api/mes/v1/heartbeat', {})
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.json()['ok'])

        # Wrong token -> 401
        resp = self._post_json(
            '/api/mes/v1/heartbeat',
            {},
            headers={'X-MES-Device-Code': 'HTTP-GW-SMT', 'X-MES-API-Token': 'wrong-token'},
        )
        self.assertEqual(resp.status_code, 401)

        # Valid Bearer token -> 200 OK
        resp = self._post_json(
            '/api/mes/v1/heartbeat',
            {'firmware_version': '2.0.1'},
            headers={'X-MES-Device-Code': 'HTTP-GW-SMT', 'Authorization': 'Bearer secret-smt-token-123456'},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['control_command'], 'OK')
        self.assertEqual(data['state'], 'online')

        # Manual lock -> heartbeat returns LOCK
        self.dev_smt.write({'manual_lock': True, 'manual_lock_reason': 'PM calibration required'})
        resp = self._post_json(
            '/api/mes/v1/heartbeat',
            {},
            headers={'X-MES-Device-Code': 'HTTP-GW-SMT', 'X-MES-API-Token': 'secret-smt-token-123456'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['control_command'], 'LOCK')

    def test_02_idempotent_pass_test_result_and_reverse_lock(self):
        """Test idempotent /pass, /test_result, and 3-NG auto-lock returning LOCK command."""
        units = []
        for idx in range(1, 5):
            units.append(self.env['mes.unit'].create({
                'sn': f'HTTP-SN-{idx:03d}',
                'mo_id': self.fx['mo'].id,
                'product_id': self.fx['product'].id,
                'route_id': self.fx['route'].id,
                'allowed_next_node_ids': [fields.Command.set([self.fx['node_smt'].id])],
            }))

        smt_headers = {'X-MES-Device-Code': 'HTTP-GW-SMT', 'X-MES-API-Token': 'secret-smt-token-123456'}
        aoi_headers = {'X-MES-Device-Code': 'HTTP-GW-AOI', 'X-MES-API-Token': 'secret-aoi-token-654321'}

        # Pass unit 1 at SMT via /api/mes/v1/pass
        pass_payload = {'request_id': 'REQ-SMT-001', 'sn': 'HTTP-SN-001', 'result': 'pass'}
        resp1 = self._post_json('/api/mes/v1/pass', pass_payload, headers=smt_headers)
        self.assertEqual(resp1.status_code, 200)
        body1 = resp1.json()
        self.assertTrue(body1['ok'])
        self.assertFalse(body1['idempotent_replay'])
        self.assertEqual(body1['control_command'], 'OK')

        # Replay exact same request_id -> cached response, no duplicate pass log
        resp1_dup = self._post_json('/api/mes/v1/pass', pass_payload, headers=smt_headers)
        self.assertEqual(resp1_dup.status_code, 200)
        body1_dup = resp1_dup.json()
        self.assertTrue(body1_dup['idempotent_replay'])
        self.assertEqual(body1_dup['data']['pass_log_id'], body1['data']['pass_log_id'])
        self.assertEqual(
            self.env['mes.pass.log'].search_count([('unit_id', '=', units[0].id)]),
            1,
        )

        # Pass units 2, 3, 4 through SMT first so they can enter AOI
        for idx in range(2, 5):
            r = self._post_json(
                '/api/mes/v1/pass',
                {'request_id': f'REQ-SMT-{idx:03d}', 'sn': f'HTTP-SN-{idx:03d}', 'result': 'pass'},
                headers=smt_headers,
            )
            self.assertTrue(r.json()['ok'])

        # Upload 3 consecutive NG test results at AOI -> 3rd triggers QMS Andon auto-lock & returns LOCK
        for idx in range(1, 4):
            tr_payload = {
                'request_id': f'REQ-AOI-NG-{idx:03d}',
                'sn': f'HTTP-SN-{idx:03d}',
                'result': 'fail',
                'defect_code': 'ANDON-NG-01',
                'channel_no': f'CH-{idx}',
                'items': [
                    {
                        'code': 'VOLT_5V',
                        'name': '5V Rail',
                        'lower': 4.8,
                        'upper': 5.2,
                        'value': 3.9,
                        'uom': 'V',
                        'result': 'fail',
                    },
                ],
            }
            resp = self._post_json('/api/mes/v1/test_result', tr_payload, headers=aoi_headers)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body['ok'])
            self.assertTrue(body['data']['test_record_id'])
            if idx < 3:
                self.assertEqual(body['control_command'], 'OK')
            else:
                self.assertEqual(body['control_command'], 'LOCK')
                self.assertTrue(body['workcenter_locked'])

        # Verify test record + test items were persisted
        test_rec = self.env['mes.test.record'].search([('unit_id', '=', units[0].id)], limit=1)
        self.assertTrue(test_rec)
        self.assertEqual(len(test_rec.item_ids), 1)
        self.assertEqual(test_rec.item_ids[0].item_code, 'VOLT_5V')

        # Replay 1st AOI test_result -> idempotent replay, no duplicate test record
        replay_resp = self._post_json(
            '/api/mes/v1/test_result',
            {'request_id': 'REQ-AOI-NG-001', 'sn': 'HTTP-SN-001', 'result': 'fail'},
            headers=aoi_headers,
        )
        self.assertTrue(replay_resp.json()['idempotent_replay'])
        self.assertEqual(
            self.env['mes.test.record'].search_count([('unit_id', '=', units[0].id)]),
            1,
        )

        # 4th unit attempting to test on locked AOI station -> rejected with LOCK command
        blocked_resp = self._post_json(
            '/api/mes/v1/test_result',
            {'request_id': 'REQ-AOI-004', 'sn': 'HTTP-SN-004', 'result': 'pass'},
            headers=aoi_headers,
        )
        self.assertEqual(blocked_resp.status_code, 200)
        blocked_body = blocked_resp.json()
        self.assertFalse(blocked_body['ok'])
        self.assertEqual(blocked_body['control_command'], 'LOCK')
