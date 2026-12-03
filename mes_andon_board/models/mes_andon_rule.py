# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64
import hashlib
import hmac
import ipaddress
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


def _validate_webhook_url(url):
    """Validate webhook URL against basic SSRF vectors (HTTPS only, no private/loopback hosts)."""
    if not url:
        return
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != 'https':
        raise ValidationError(_('Webhook URL must use HTTPS.'))
    hostname = (parsed.hostname or '').strip().lower()
    if not hostname or hostname in ('localhost', 'localhost.localdomain'):
        raise ValidationError(_('Webhook URL cannot target localhost.'))
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None and (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        raise ValidationError(_('Webhook URL cannot target private or loopback IP addresses.'))


def _is_public_ip(ip):
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


def _resolve_and_validate_public(url):
    """Resolve the webhook host and require ALL resolved addresses to be public (anti DNS-SSRF)."""
    _validate_webhook_url(url)
    parsed = urllib.parse.urlparse(url.strip())
    hostname = parsed.hostname
    try:
        infos = socket.getaddrinfo(hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise ValidationError(_('Webhook host cannot be resolved: %s', str(exc))) from exc
    if not infos:
        raise ValidationError(_('Webhook host cannot be resolved.'))
    for info in infos:
        addr = info[4][0].split('%')[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise ValidationError(_('Webhook host resolved to an invalid address.')) from exc
        if not _is_public_ip(ip):
            raise ValidationError(_('Webhook URL resolves to a private or internal address.'))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all 3xx redirects so a public host cannot bounce us to internal targets."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'Redirects are not allowed', headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)


class MesAndonRule(models.Model):
    _name = 'mes.andon.rule'
    _description = 'MES Andon L1/L2/L3 Escalation & Webhook Rule'
    _order = 'sequence, id'
    _check_company_auto = True

    name = fields.Char(string='Rule Name', required=True)
    sequence = fields.Integer(string='Sequence', default=10)
    active = fields.Boolean(string='Active', default=True)
    trigger_rule = fields.Selection(
        [
            ('all', 'All Alert Types'),
            ('consecutive_ng', 'Consecutive NG Limit Exceeded'),
            ('low_fpy', 'Sliding Window FPY Below Threshold'),
            ('same_designator', 'Repeated Same Designator Defect'),
            ('batch_yield', 'Batch Report Yield Below Threshold'),
            ('manual', 'Manual Quality Hold'),
        ],
        string='Alert Trigger Type',
        default='all',
        required=True,
        index=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center / Line',
        check_company=True,
        help='Optional work center or line scope. Leave empty to match all work centers.',
    )
    l1_delay_minutes = fields.Integer(
        string='L1 Trigger Delay (min)',
        default=0,
        required=True,
    )
    l2_delay_minutes = fields.Integer(
        string='L2 Escalation Delay (min)',
        default=15,
        required=True,
    )
    l3_delay_minutes = fields.Integer(
        string='L3 Escalation Delay (min)',
        default=30,
        required=True,
    )
    l1_user_ids = fields.Many2many(
        'res.users',
        'mes_andon_rule_l1_user_rel',
        'rule_id',
        'user_id',
        string='L1 Recipients (Line Lead)',
    )
    l2_user_ids = fields.Many2many(
        'res.users',
        'mes_andon_rule_l2_user_rel',
        'rule_id',
        'user_id',
        string='L2 Recipients (Supervisor)',
    )
    l3_user_ids = fields.Many2many(
        'res.users',
        'mes_andon_rule_l3_user_rel',
        'rule_id',
        'user_id',
        string='L3 Recipients (Director)',
    )
    webhook_channel = fields.Selection(
        [
            ('none', 'Disabled'),
            ('wecom', 'WeCom (Enterprise WeChat)'),
            ('dingtalk', 'DingTalk'),
        ],
        string='Webhook Channel',
        default='wecom',
        required=True,
    )
    webhook_url = fields.Char(
        string='Webhook URL',
        groups='mes_core.mes_core_group_manager',
    )
    webhook_secret = fields.Char(
        string='Webhook Signing Secret',
        groups='mes_core.mes_core_group_manager',
        help='Optional DingTalk HMAC-SHA256 signing secret.',
    )
    dry_run = fields.Boolean(
        string='Dry-Run / Simulation Mode',
        default=True,
        help='Build and log webhook payloads without performing outbound HTTP calls.',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.constrains('l1_delay_minutes', 'l2_delay_minutes', 'l3_delay_minutes')
    def _check_escalation_minutes(self):
        for rec in self:
            if rec.l1_delay_minutes < 0:
                raise ValidationError(_('L1 delay minutes cannot be negative.'))
            if rec.l2_delay_minutes <= rec.l1_delay_minutes:
                raise ValidationError(_('L2 delay minutes must be greater than L1 delay minutes.'))
            if rec.l3_delay_minutes <= rec.l2_delay_minutes:
                raise ValidationError(_('L3 delay minutes must be greater than L2 delay minutes.'))

    @api.constrains('webhook_url')
    def _check_webhook_url(self):
        for rec in self:
            if rec.webhook_url:
                _validate_webhook_url(rec.webhook_url)

    @api.model
    def _match_rule(self, alert):
        """Find the best matching active escalation rule for an Andon alert."""
        wc_candidates = [False]
        wc = alert.workcenter_id
        if wc:
            wc_candidates.append(wc.id)
            if wc.parent_id:
                wc_candidates.append(wc.parent_id.id)

        rules = self.search([
            ('active', '=', True),
            ('company_id', '=', alert.company_id.id),
            ('trigger_rule', 'in', [alert.trigger_rule, 'all']),
            ('workcenter_id', 'in', wc_candidates),
        ], order='sequence, id')
        if not rules:
            return self.browse()

        def _specificity_key(rule):
            if rule.workcenter_id == wc:
                wc_rank = 0
            elif wc and wc.parent_id and rule.workcenter_id == wc.parent_id:
                wc_rank = 1
            else:
                wc_rank = 2
            trig_rank = 0 if rule.trigger_rule == alert.trigger_rule else 1
            return (wc_rank, trig_rank, rule.sequence, rule.id)

        return sorted(rules, key=_specificity_key)[0]

    def _get_level_recipients(self, level):
        self.ensure_one()
        if level == 'l1':
            return self.l1_user_ids
        if level == 'l2':
            return self.l2_user_ids
        if level == 'l3':
            return self.l3_user_ids
        return self.env['res.users']

    def _build_webhook_payload(self, alert, level, elapsed_minutes=0.0):
        """Build deterministic WeCom or DingTalk markdown webhook payload."""
        self.ensure_one()
        level_upper = level.upper()
        recipients = self._get_level_recipients(level)
        recipient_names = ', '.join(recipients.mapped('name')) or 'Unassigned'
        mo_name = alert.mo_id.name if alert.mo_id else '-'
        detail_text = alert.detail or '-'

        if self.webhook_channel == 'wecom':
            content = (
                f'### [MES Andon {level_upper}] {alert.name}\n'
                f'> **Work Center**: {alert.workcenter_id.name}\n'
                f'> **MO**: {mo_name}\n'
                f'> **Trigger**: {alert.trigger_rule}\n'
                f'> **Elapsed**: {elapsed_minutes:.1f} min\n'
                f'> **Recipients**: {recipient_names}\n'
                f'> **Detail**: {detail_text}'
            )
            return {
                'msgtype': 'markdown',
                'markdown': {
                    'content': content,
                },
            }

        if self.webhook_channel == 'dingtalk':
            title = f'[MES Andon {level_upper}] {alert.workcenter_id.name} - {alert.name}'
            text = (
                f'### {title}\n\n'
                f'- **Work Center**: {alert.workcenter_id.name}\n'
                f'- **MO**: {mo_name}\n'
                f'- **Trigger**: {alert.trigger_rule}\n'
                f'- **Elapsed**: {elapsed_minutes:.1f} min\n'
                f'- **Recipients**: {recipient_names}\n'
                f'- **Detail**: {detail_text}'
            )
            return {
                'msgtype': 'markdown',
                'markdown': {
                    'title': title,
                    'text': text,
                },
                'at': {
                    'isAtAll': level == 'l3',
                },
            }

        return {
            'level': level_upper,
            'alert': alert.name,
            'workcenter': alert.workcenter_id.name,
            'mo': mo_name,
            'trigger_rule': alert.trigger_rule,
            'elapsed_minutes': round(elapsed_minutes, 1),
            'recipients': recipient_names,
            'detail': detail_text,
        }

    @api.model
    def _build_dingtalk_signed_url(self, base_url, secret, timestamp_ms=None):
        """Append DingTalk HMAC-SHA256 timestamp and sign query parameters."""
        if not secret:
            return base_url
        ts = str(int(timestamp_ms if timestamp_ms is not None else time.time() * 1000))
        string_to_sign = f'{ts}\n{secret}'.encode('utf-8')
        hmac_code = hmac.new(secret.encode('utf-8'), string_to_sign, digestmod=hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code).decode('utf-8'))
        sep = '&' if '?' in base_url else '?'
        return f'{base_url}{sep}timestamp={ts}&sign={sign}'

    def _send_webhook(self, alert, level, elapsed_minutes=0.0):
        """Create push log and deliver (or simulate in dry-run mode) webhook notification."""
        self.ensure_one()
        # Least-privilege sudo: operators cannot read webhook secrets/URL nor create push logs.
        # Restrict to the alert's company; refuse cross-company rule/alert combinations.
        if self.company_id != alert.company_id:
            return self.env['mes.andon.push.log']
        self = self.sudo()
        alert = alert.sudo()
        recipients = self._get_level_recipients(level)
        payload = self._build_webhook_payload(alert, level, elapsed_minutes=elapsed_minutes)
        push_log = self.env['mes.andon.push.log'].create({
            'alert_id': alert.id,
            'rule_id': self.id,
            'escalation_level': level,
            'channel': self.webhook_channel,
            'target_url': self.webhook_url or False,
            'recipient_names': ', '.join(recipients.mapped('name')) or False,
            'payload_json': json.dumps(payload, ensure_ascii=False),
            'state': 'pending',
            'company_id': alert.company_id.id,
        })
        self._deliver_push_log(push_log)
        return push_log

    def _deliver_push_log(self, push_log):
        """Deliver a single push log entry via HTTPS POST or mark simulated/skipped."""
        self.ensure_one()
        now = fields.Datetime.now()
        if self.webhook_channel == 'none':
            push_log.write({
                'state': 'skipped',
                'last_attempt_at': now,
                'error_message': False,
            })
            return push_log

        if self.dry_run or not self.webhook_url:
            push_log.write({
                'state': 'simulated',
                'http_status': 200,
                'response_body': '{"simulated": true}',
                'last_attempt_at': now,
                'error_message': False,
            })
            return push_log

        _resolve_and_validate_public(self.webhook_url)
        target_url = self.webhook_url
        if self.webhook_channel == 'dingtalk' and self.webhook_secret:
            target_url = self._build_dingtalk_signed_url(target_url, self.webhook_secret)

        data = (push_log.payload_json or '{}').encode('utf-8')
        req = urllib.request.Request(
            target_url,
            data=data,
            headers={'Content-Type': 'application/json; charset=utf-8'},
            method='POST',
        )
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=5) as resp:
                status_code = resp.getcode()
                body = resp.read().decode('utf-8', errors='replace')[:2000]
            push_log.write({
                'state': 'sent' if 200 <= status_code < 300 else 'failed',
                'http_status': status_code,
                'response_body': body,
                'last_attempt_at': now,
                'error_message': False if 200 <= status_code < 300 else f'HTTP {status_code}',
            })
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            push_log.write({
                'state': 'failed',
                'last_attempt_at': now,
                'error_message': str(exc)[:500],
            })
        return push_log


class MesAndonPushLog(models.Model):
    _name = 'mes.andon.push.log'
    _description = 'MES Andon Webhook Push Log'
    _order = 'create_date desc, id desc'
    _check_company_auto = True

    alert_id = fields.Many2one(
        'qms.andon.alert',
        string='Andon Alert',
        required=True,
        ondelete='cascade',
        index=True,
    )
    rule_id = fields.Many2one(
        'mes.andon.rule',
        string='Escalation Rule',
        ondelete='set null',
        index='btree_not_null',
    )
    escalation_level = fields.Selection(
        [
            ('l1', 'L1'),
            ('l2', 'L2'),
            ('l3', 'L3'),
        ],
        string='Escalation Level',
        required=True,
        index=True,
    )
    channel = fields.Selection(
        [
            ('none', 'Disabled'),
            ('wecom', 'WeCom'),
            ('dingtalk', 'DingTalk'),
        ],
        string='Channel',
        required=True,
    )
    target_url = fields.Char(
        string='Target URL',
        groups='mes_core.mes_core_group_manager',
    )
    recipient_names = fields.Char(string='Recipients')
    payload_json = fields.Text(string='Payload JSON')
    state = fields.Selection(
        [
            ('pending', 'Pending'),
            ('sent', 'Sent'),
            ('simulated', 'Simulated (Dry-Run)'),
            ('failed', 'Failed'),
            ('skipped', 'Skipped'),
        ],
        string='Status',
        default='pending',
        required=True,
        index=True,
    )
    http_status = fields.Integer(string='HTTP Status')
    response_body = fields.Text(string='Response Body')
    error_message = fields.Text(string='Error Message')
    retry_count = fields.Integer(string='Retry Count', default=0)
    last_attempt_at = fields.Datetime(string='Last Attempt At')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    def action_retry_push(self):
        for log in self:
            if not log.rule_id:
                continue
            log.retry_count += 1
            log.rule_id._deliver_push_log(log)
        return True
