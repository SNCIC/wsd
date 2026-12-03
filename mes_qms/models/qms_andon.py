# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


class QmsAndonAlert(models.Model):
    _name = 'qms.andon.alert'
    _description = 'QMS IPQC Quality Andon Auto-Stop Alert'
    _inherit = ['mail.thread']
    _order = 'locked_at desc, id desc'
    _check_company_auto = True

    _name_uniq = models.UniqueIndex('(name)')

    name = fields.Char(
        string='Alert Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Locked Work Center',
        required=True,
        index=True,
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    node_id = fields.Many2one('mes.route.node', string='Process Node')
    trigger_rule = fields.Selection(
        [
            ('consecutive_ng', 'Consecutive NG Limit Exceeded'),
            ('low_fpy', 'Sliding Window FPY Below Threshold'),
            ('same_designator', 'Repeated Same Designator Defect'),
            ('batch_yield', 'Batch Report Yield Below Threshold'),
            ('manual', 'Manual Quality Hold'),
        ],
        string='Trigger Rule',
        required=True,
        index=True,
    )
    detail = fields.Text(string='Trigger Detail')
    locked_at = fields.Datetime(string='Locked At', default=fields.Datetime.now, required=True)
    unlocked_at = fields.Datetime(string='Unlocked At', readonly=True)
    unlocked_by = fields.Many2one('res.users', string='Unlocked By', readonly=True)
    action_taken = fields.Text(string='Containment / Corrective Action')
    downtime_log_id = fields.Many2one(
        'mes.downtime.log',
        string='OEE Downtime Log',
        readonly=True,
    )
    state = fields.Selection(
        [
            ('locked', 'Line Locked'),
            ('unlocked', 'Unlocked'),
        ],
        string='Status',
        default='locked',
        required=True,
        tracking=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('qms.andon.alert') or _('New')
        return super().create(vals_list)

    def action_unlock(self):
        """IPQC / PE unlock after containment action is documented."""
        now = fields.Datetime.now()
        if not (
            self.env.su
            or self.env.user.has_group('mes_qms.qms_group_inspector')
            or self.env.user.has_group('mes_core.mes_core_group_manager')
        ):
            raise AccessError(_('Only quality inspectors or MES managers can unlock Andon alerts.'))
        unlocker = self.env.user.id
        for alert in self:
            if alert.state == 'unlocked':
                continue
            if not (alert.action_taken and alert.action_taken.strip()):
                raise UserError(_(
                    'Please document the containment/corrective action before unlocking alert %s.',
                    alert.name,
                ))
            # Permission explicitly verified above; sudo only for the lock-state writes.
            alert = alert.sudo()
            alert.write({
                'state': 'unlocked',
                'unlocked_at': now,
                'unlocked_by': unlocker,
            })
            if alert.downtime_log_id and not alert.downtime_log_id.end_time:
                alert.downtime_log_id.end_time = now
            # Unlock workcenter only if no other active quality alerts remain
            other_locked = self.search_count([
                ('workcenter_id', '=', alert.workcenter_id.id),
                ('state', '=', 'locked'),
                ('id', '!=', alert.id),
            ])
            if not other_locked:
                alert.workcenter_id.write({
                    'locked_by_quality': False,
                    'quality_lock_reason': False,
                })
