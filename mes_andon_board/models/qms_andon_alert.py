# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models


class QmsAndonAlert(models.Model):
    _inherit = 'qms.andon.alert'

    escalation_rule_id = fields.Many2one(
        'mes.andon.rule',
        string='Escalation Rule',
        check_company=True,
    )
    escalation_level = fields.Selection(
        [
            ('none', 'Not Escalated'),
            ('l1', 'L1 - Line Lead'),
            ('l2', 'L2 - Supervisor'),
            ('l3', 'L3 - Plant Director'),
        ],
        string='Escalation Level',
        default='none',
        required=True,
        tracking=True,
        index=True,
    )
    l1_notified_at = fields.Datetime(string='L1 Notified At', readonly=True)
    l2_notified_at = fields.Datetime(string='L2 Notified At', readonly=True)
    l3_notified_at = fields.Datetime(string='L3 Notified At', readonly=True)
    last_escalated_at = fields.Datetime(string='Last Escalated At', readonly=True)
    elapsed_minutes = fields.Float(
        string='Elapsed (min)',
        compute='_compute_elapsed_minutes',
    )
    push_log_ids = fields.One2many(
        'mes.andon.push.log',
        'alert_id',
        string='Webhook Push Logs',
    )

    @api.depends('locked_at', 'unlocked_at', 'state')
    def _compute_elapsed_minutes(self):
        now = fields.Datetime.now()
        for alert in self:
            if not alert.locked_at:
                alert.elapsed_minutes = 0.0
                continue
            end_dt = alert.unlocked_at if alert.state == 'unlocked' and alert.unlocked_at else now
            alert.elapsed_minutes = max(0.0, round((end_dt - alert.locked_at).total_seconds() / 60.0, 1))

    @api.model_create_multi
    def create(self, vals_list):
        alerts = super().create(vals_list)
        # Opt-in immediate L1 evaluation only when an active escalation rule matches
        alerts.action_evaluate_escalation()
        return alerts

    def action_evaluate_escalation(self, now=None):
        """Evaluate timeout thresholds and escalate locked alerts through L1 -> L2 -> L3."""
        now = now or fields.Datetime.now()
        # Least-privilege sudo: escalation is a system-driven action triggered from
        # shop-floor users (operators lack write on alerts / read on webhook config).
        # Every rule lookup is restricted to the alert's own company in _match_rule.
        rule_model = self.env['mes.andon.rule'].sudo()
        escalated_count = 0

        for alert in self.sudo():
            if alert.state != 'locked' or not alert.locked_at:
                continue
            rule = alert.escalation_rule_id or rule_model._match_rule(alert)
            if not rule:
                continue
            if not alert.escalation_rule_id:
                alert.escalation_rule_id = rule.id

            elapsed = max(0.0, (now - alert.locked_at).total_seconds() / 60.0)
            thresholds = [
                ('l1', rule.l1_delay_minutes, 'l1_notified_at'),
                ('l2', rule.l2_delay_minutes, 'l2_notified_at'),
                ('l3', rule.l3_delay_minutes, 'l3_notified_at'),
            ]
            for level, delay_min, ts_field in thresholds:
                if elapsed >= delay_min and not alert[ts_field]:
                    alert.write({
                        'escalation_level': level,
                        ts_field: now,
                        'last_escalated_at': now,
                    })
                    recipients = rule._get_level_recipients(level)
                    recipient_str = ', '.join(recipients.mapped('name')) or _('Unassigned')
                    alert.message_post(
                        body=_(
                            'Andon escalated to %(level)s after %(elapsed).1f min (Rule: %(rule)s, Recipients: %(users)s).',
                            level=level.upper(),
                            elapsed=elapsed,
                            rule=rule.name,
                            users=recipient_str,
                        ),
                    )
                    rule._send_webhook(alert, level, elapsed_minutes=elapsed)
                    escalated_count += 1
        return escalated_count

    @api.model
    def _cron_escalate_andon_alerts(self, now=None):
        """Scheduled job to scan all open locked alerts and trigger overdue escalations."""
        alerts = self.search([
            ('state', '=', 'locked'),
            ('escalation_level', '!=', 'l3'),
        ])
        if not alerts:
            return 0
        return alerts.action_evaluate_escalation(now=now)
