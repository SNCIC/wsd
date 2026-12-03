# Part of Odoo. See LICENSE file for full copyright and licensing details.

import socket
import urllib.error
import urllib.request
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_andon_board.models.mes_andon_rule import (
    _NoRedirectHandler,
    _resolve_and_validate_public,
)
from .test_mes_andon_board import _create_base_mes_fixture


@tagged('post_install', '-at_install')
class TestAndonPermissionsAndSsrf(TransactionCase):
    """Regression tests for P0-1, P0-2 (operator/inspector ACLs) and P1-2 (webhook SSRF)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fx = _create_base_mes_fixture(cls.env)
        cls.operator = cls.env['res.users'].create({
            'name': 'Shopfloor Operator',
            'login': 'andon_perm_operator',
            'email': 'op_perm@example.com',
            'group_ids': [fields.Command.set([cls.env.ref('mes_core.mes_core_group_user').id])],
        })
        cls.inspector = cls.env['res.users'].create({
            'name': 'IPQC Inspector',
            'login': 'andon_perm_inspector',
            'email': 'ipqc_perm@example.com',
            'group_ids': [fields.Command.set([
                cls.env.ref('mes_core.mes_core_group_user').id,
                cls.env.ref('mes_qms.qms_group_inspector').id,
            ])],
        })

    def test_01_operator_pass_fai_eam_andon_lock_escalation_and_inspector_unlock(self):
        """Operator pass updates FAI & EAM counters, triggers Andon lock + L1 push; inspector unlocks."""
        wc_smt = self.fx['wc_smt']
        wc_aoi = self.fx['wc_aoi']
        wc_aoi.write({
            'andon_consecutive_ng_limit': 2,
            'andon_fpy_window': 0,
        })
        wc_smt.write({
            'fai_required': True,
            'fai_status': 'pending',
            'fai_allowed_qty': 5,
            'fai_pass_count': 0,
        })

        # Bind active equipment with counter_per_pass to wc_smt (EAM/maintenance is optional,
        # equipment counters are only exercised when maintenance.equipment is installed)
        equipment = None
        if 'maintenance.equipment' in self.env:
            equipment = self.env['maintenance.equipment'].create({
                'name': 'Perm Test Mounter',
                'workcenter_id': wc_smt.id,
                'counter_per_pass': 2.0,
                'total_counter': 0.0,
            })

        # Active Andon rule with webhook config (manager-only fields) in dry-run mode
        rule = self.env['mes.andon.rule'].create({
            'name': 'Perm Test L1 Rule',
            'trigger_rule': 'consecutive_ng',
            'workcenter_id': self.fx['line'].id,
            'l1_delay_minutes': 0,
            'l2_delay_minutes': 10,
            'l3_delay_minutes': 20,
            'l1_user_ids': [fields.Command.set([self.inspector.id])],
            'webhook_channel': 'wecom',
            'webhook_url': 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=perm-test',
            'webhook_secret': 'SECpermsecret',
            'dry_run': True,
        })

        u1 = self.env['mes.unit'].create({
            'sn': 'PERM-SN-001',
            'mo_id': self.fx['mo'].id,
            'product_id': self.fx['product'].id,
            'route_id': self.fx['route'].id,
            'allowed_next_node_ids': [fields.Command.set([self.fx['node_smt'].id])],
        })
        u2 = self.env['mes.unit'].create({
            'sn': 'PERM-SN-002',
            'mo_id': self.fx['mo'].id,
            'product_id': self.fx['product'].id,
            'route_id': self.fx['route'].id,
            'allowed_next_node_ids': [fields.Command.set([self.fx['node_smt'].id])],
        })

        # Switch to ordinary operator (mes_core_group_user) after invalidating cache
        self.env.invalidate_all()
        op_env = self.env(user=self.operator)
        node_smt_op = self.fx['node_smt'].with_env(op_env)
        node_aoi_op = self.fx['node_aoi'].with_env(op_env)
        wc_smt_op = wc_smt.with_env(op_env)
        wc_aoi_op = wc_aoi.with_env(op_env)

        # Pass 2 units at SMT -> increments FAI counter & EAM counter without AccessError
        res1 = u1.with_env(op_env).action_pass(node=node_smt_op, workcenter=wc_smt_op, result='pass')
        res2 = u2.with_env(op_env).action_pass(node=node_smt_op, workcenter=wc_smt_op, result='pass')
        self.assertEqual(res1['status'], 'ok')
        self.assertEqual(res2['status'], 'ok')

        self.env.invalidate_all()
        self.assertEqual(wc_smt.fai_pass_count, 2)
        if equipment:
            self.assertAlmostEqual(equipment.total_counter, 4.0)

        # 2 consecutive NGs at AOI -> triggers Andon lock + L1 escalation + push log without AccessError
        self.env.invalidate_all()
        u1.with_env(op_env).action_pass(
            node=node_aoi_op, workcenter=wc_aoi_op, result='fail',
        )
        u2.with_env(op_env).action_pass(
            node=node_aoi_op, workcenter=wc_aoi_op, result='fail',
        )

        self.env.invalidate_all()
        self.assertTrue(wc_aoi.locked_by_quality)
        alert = self.env['qms.andon.alert'].search([
            ('workcenter_id', '=', wc_aoi.id),
            ('state', '=', 'locked'),
        ], limit=1)
        self.assertTrue(alert, 'Consecutive NG should have created a locked Andon alert')
        self.assertEqual(alert.escalation_level, 'l1')
        self.assertEqual(alert.escalation_rule_id, rule)

        push_log = self.env['mes.andon.push.log'].search([
            ('alert_id', '=', alert.id),
            ('escalation_level', '=', 'l1'),
        ], limit=1)
        self.assertTrue(push_log, 'L1 escalation should have created a push log')
        self.assertEqual(push_log.state, 'simulated')

        # Operator cannot unlock the Andon alert
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            alert.with_user(self.operator).action_unlock()

        # Inspector (qms_group_inspector) documents action and unlocks without AccessError
        self.env.invalidate_all()
        alert_ipqc = alert.with_user(self.inspector)
        alert_ipqc.write({'action_taken': 'Adjusted solder paste stencil and verified 3 samples.'})
        alert_ipqc.action_unlock()

        self.env.invalidate_all()
        self.assertEqual(alert.state, 'unlocked')
        self.assertEqual(alert.unlocked_by, self.inspector)
        self.assertFalse(wc_aoi.locked_by_quality)

    def test_02_ssrf_dns_private_ip_redirect_blocked_and_dry_run_offline(self):
        """SSRF guard rejects DNS resolving to private/internal IPs, blocks 3xx, and keeps dry_run offline."""
        rule = self.env['mes.andon.rule'].create({
            'name': 'SSRF Guard Rule',
            'trigger_rule': 'manual',
            'l1_delay_minutes': 0,
            'l2_delay_minutes': 10,
            'l3_delay_minutes': 20,
            'webhook_channel': 'wecom',
            'webhook_url': 'https://hooks.example.com/notify',
            'dry_run': True,
        })
        alert = self.fx['wc_smt'].action_lock_by_quality('manual', 'SSRF test lock')

        # 1. dry_run=True must NOT touch network / DNS
        with patch('socket.getaddrinfo', side_effect=AssertionError('dry_run must not resolve DNS')):
            log = rule._send_webhook(alert, 'l1', elapsed_minutes=0.0)
        self.assertEqual(log.state, 'simulated')

        # 2. DNS resolving to private/loopback/link-local IP (even mixed with a public IP) must be rejected
        for resolved_ips in (
            ['127.0.0.1'],
            ['10.0.0.42'],
            ['169.254.169.254'],
            ['93.184.216.34', '192.168.1.5'],
        ):
            fake_infos = [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (ip, 443))
                for ip in resolved_ips
            ]
            with patch('socket.getaddrinfo', return_value=fake_infos):
                with self.assertRaises(ValidationError):
                    _resolve_and_validate_public('https://hooks.example.com/notify')

                rule.dry_run = False
                with self.assertRaises(ValidationError):
                    rule._deliver_push_log(log)

        # 3. 3xx HTTP redirect is blocked by _NoRedirectHandler
        handler = _NoRedirectHandler()
        req = urllib.request.Request('https://hooks.example.com/notify', method='POST')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            handler.redirect_request(req, None, 302, 'Found', {}, 'https://169.254.169.254/latest/')
        self.assertEqual(cm.exception.code, 302)
