# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesToolingMountWizard(models.TransientModel):
    """Wizard: mount a machine tooling (stencil/squeegee/fixture) with 5-point tension inspection."""

    _name = 'mes.tooling.mount.wizard'
    _description = 'MES Tooling Mount & 5-Point Tension Wizard'

    tooling_id = fields.Many2one(
        'mes.tooling',
        string='Tooling',
        required=True,
        ondelete='cascade',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        domain=[('state', 'in', ('confirmed', 'progress'))],
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        required=True,
    )
    mount_side = fields.Selection(
        [
            ('top', 'SMT TOP (A-Side)'),
            ('bot', 'SMT BOT (B-Side)'),
            ('both', 'Both / N/A'),
        ],
        string='Mount Side',
        default='top',
        required=True,
    )
    tension_1 = fields.Float(string='Tension Point 1 (N/cm)')
    tension_2 = fields.Float(string='Tension Point 2 (N/cm)')
    tension_3 = fields.Float(string='Tension Point 3 (N/cm)')
    tension_4 = fields.Float(string='Tension Point 4 (N/cm)')
    tension_5 = fields.Float(string='Tension Point 5 (N/cm)')
    min_tension = fields.Float(related='tooling_id.min_tension', string='Min Tension (N/cm)')
    max_tension = fields.Float(related='tooling_id.max_tension', string='Max Tension (N/cm)')

    @api.onchange('tooling_id')
    def _onchange_tooling_id(self):
        for wizard in self:
            if wizard.tooling_id and wizard.tooling_id.mount_side:
                wizard.mount_side = wizard.tooling_id.mount_side

    def action_confirm(self):
        self.ensure_one()
        values = [self.tension_1, self.tension_2, self.tension_3, self.tension_4, self.tension_5]
        self.tooling_id.action_mount_machine_tooling(
            self.mo_id,
            self.workcenter_id,
            mount_side=self.mount_side if self.mount_side != 'both' else False,
            tension_values=values,
        )
        return {'type': 'ir.actions.act_window_close'}


class MesCarrierBindWizard(models.TransientModel):
    """Wizard: bind one or more tracked units (SN) onto a Type-B board-following carrier."""

    _name = 'mes.carrier.bind.wizard'
    _description = 'MES Carrier Unit Binding Wizard'

    tooling_id = fields.Many2one(
        'mes.tooling',
        string='Carrier',
        required=True,
        ondelete='cascade',
    )
    sn_input = fields.Text(
        string='Unit SN(s)',
        required=True,
        help='Scan or type one or more unit SNs (separated by newline, comma or space).',
    )
    slot_no = fields.Char(
        string='Carrier Slot (optional)',
        help='Optional first slot number; leave empty to auto-number from current occupancy.',
    )

    def action_confirm(self):
        self.ensure_one()
        tokens = [t.strip() for t in re.split(r'[\s,;，；]+', (self.sn_input or '')) if t.strip()]
        if not tokens:
            raise UserError(_('Please scan or type at least one unit SN.'))
        units = self.env['mes.unit']
        for token in tokens:
            unit = self.env['mes.unit'].search([('sn', '=', token)], limit=1)
            if not unit:
                raise UserError(_('Unit SN "%s" not found.', token))
            units |= unit
        slot_nos = False
        if self.slot_no:
            try:
                start_no = int(re.sub(r'\D', '', self.slot_no) or 0)
            except ValueError:
                start_no = 0
            slot_nos = [str(start_no + idx) for idx in range(len(units))] if start_no else False
        self.tooling_id.action_bind_units(units, slot_nos=slot_nos)
        return {'type': 'ir.actions.act_window_close'}


class MesPasteOpenWizard(models.TransientModel):
    """Wizard: open a fully-mixed solder paste jar on a printer for a given MO."""

    _name = 'mes.paste.open.wizard'
    _description = 'MES Solder Paste Open & Load Wizard'

    lot_id = fields.Many2one(
        'stock.lot',
        string='Solder Paste Lot',
        required=True,
        ondelete='cascade',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        domain=[('state', 'in', ('confirmed', 'progress'))],
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Printer / Work Center',
        required=True,
    )
    temperature = fields.Float(string='Ambient Temperature (C)')

    def action_confirm(self):
        self.ensure_one()
        self.lot_id.action_paste_open_use(self.mo_id, self.workcenter_id, temperature=self.temperature)
        return {'type': 'ir.actions.act_window_close'}
