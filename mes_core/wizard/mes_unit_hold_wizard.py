# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesUnitHoldWizard(models.TransientModel):
    _name = 'mes.unit.hold.wizard'
    _description = 'Batch Quality Hold / Release Wizard'

    action_type = fields.Selection(
        [
            ('hold', 'Quality Hold (Freeze)'),
            ('release', 'Release Hold (Unfreeze)'),
        ],
        string='Action',
        default='hold',
        required=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Filter by MO',
        help='Optional: load all eligible units from this Manufacturing Order.',
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Filter by Current Node',
        help='Optional: narrow loaded units to those currently at this process node.',
    )
    unit_ids = fields.Many2many(
        'mes.unit',
        string='Target Units',
        required=True,
    )
    unit_count = fields.Integer(
        string='Selected Units',
        compute='_compute_unit_count',
    )
    reason = fields.Text(
        string='Reason / Release Note',
        required=True,
        help='Mandatory quality hold reason or containment release note.',
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get('active_ids') or []
        if active_ids and self.env.context.get('active_model') == 'mes.unit':
            res['unit_ids'] = [fields.Command.set(active_ids)]
            units = self.env['mes.unit'].browse(active_ids)
            if (
                units
                and all(u.state == 'hold' for u in units)
                and 'default_action_type' not in self.env.context
            ):
                res['action_type'] = 'release'
        return res

    @api.depends('unit_ids')
    def _compute_unit_count(self):
        for wiz in self:
            wiz.unit_count = len(wiz.unit_ids)

    @api.onchange('mo_id', 'node_id', 'action_type')
    def _onchange_filter_units(self):
        if not self.mo_id and not self.node_id:
            return
        domain = []
        if self.mo_id:
            domain.append(('mo_id', '=', self.mo_id.id))
        if self.node_id:
            domain.append(('current_node_id', '=', self.node_id.id))
        if self.action_type == 'hold':
            domain.append(('state', 'not in', ('hold', 'scrapped', 'merged')))
        else:
            domain.append(('state', '=', 'hold'))
        self.unit_ids = [fields.Command.set(self.env['mes.unit'].search(domain).ids)]

    def action_confirm(self):
        self.ensure_one()
        if not self.unit_ids:
            raise UserError(_('Please select at least one MES unit.'))
        if self.action_type == 'hold':
            affected = self.unit_ids.action_quality_hold(self.reason)
            title = _('Quality Hold Applied')
            message = _('Successfully placed %(count)s unit(s) on Quality Hold.', count=len(affected))
        else:
            affected = self.unit_ids.action_quality_release(self.reason)
            title = _('Quality Hold Released')
            message = _('Successfully released %(count)s unit(s) from Quality Hold.', count=len(affected))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': title,
                'message': message,
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
