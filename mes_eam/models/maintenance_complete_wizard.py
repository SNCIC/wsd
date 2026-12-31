# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MaintenanceRequestCompleteWizard(models.TransientModel):
    """Complete several maintenance requests at once from the list view."""

    _name = 'maintenance.request.complete.wizard'
    _description = 'Complete Maintenance Requests'

    request_ids = fields.Many2many(
        'maintenance.request', string='Requests', readonly=True)
    request_count = fields.Integer(compute='_compute_request_count')
    user_id = fields.Many2one(
        'res.users', string='Technician',
        default=lambda self: self.env.user,
        help='Set as technician on every request before completing it. '
             'Leave empty to keep each request\'s own technician.')
    end_time = fields.Datetime(
        string='Repair End Time', required=True, default=fields.Datetime.now)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if 'request_ids' in fields_list and not res.get('request_ids'):
            active_ids = self.env.context.get('active_ids') or []
            if self.env.context.get('active_model') == 'maintenance.request' and active_ids:
                requests = self.env['maintenance.request'].browse(active_ids).filtered(
                    lambda r: not r.done and not r.archive)
                res['request_ids'] = [fields.Command.set(requests.ids)]
        return res

    @api.depends('request_ids')
    def _compute_request_count(self):
        for wizard in self:
            wizard.request_count = len(wizard.request_ids)

    def action_confirm(self):
        self.ensure_one()
        requests = self.request_ids.filtered(lambda r: not r.done and not r.archive)
        if not requests:
            raise UserError(_('None of the selected requests is open.'))
        if self.user_id:
            requests.write({'user_id': self.user_id.id})
        requests.action_complete_maintenance(end_time=self.end_time)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _('%(count)s maintenance request(s) completed.',
                             count=len(requests)),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
