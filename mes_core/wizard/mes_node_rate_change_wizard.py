# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class MesNodeRateChangeWizard(models.TransientModel):
    _name = 'mes.node.rate.change.wizard'
    _description = 'Change Process Node Piece Rate Price'

    rate_id = fields.Many2one(
        'mes.node.rate',
        string='Current Version',
        required=True,
        ondelete='cascade',
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        related='rate_id.node_id',
        readonly=True,
    )
    current_price = fields.Float(
        string='Current Price',
        related='rate_id.price',
        readonly=True,
    )
    price = fields.Float(
        string='New Price',
        digits='Product Price',
        required=True,
        help='Price per OK unit from the effective date on. The current '
             'version is closed the day before, so the periods already paid '
             'keep their price.',
    )
    piece_rate_factor = fields.Float(
        string='Pay Ratio',
        digits=(16, 5),
        help='Share of the process amount paid in ratio (split by weight) '
             'batch reporting: process amount = good qty x price x ratio. '
             'Leave 0 to keep the current version ratio.',
    )
    date_start = fields.Date(
        string='Effective From',
        required=True,
        default=fields.Date.context_today,
        help='First business day the new price applies to.',
    )
    note = fields.Text(string='Reason')

    @api.onchange('rate_id')
    def _onchange_rate_id(self):
        if self.rate_id:
            self.price = self.rate_id.price
            self.piece_rate_factor = self.rate_id.piece_rate_factor
            end = self.rate_id.date_end
            self.date_start = (
                end + timedelta(days=1)) if end else fields.Date.context_today(self)

    def action_apply(self):
        self.ensure_one()
        if self.price <= 0.0:
            raise ValidationError(_(
                'The piece rate price must be greater than zero.'))
        if not self.date_start:
            raise ValidationError(_(
                'Select the date the new price starts on.'))
        self.rate_id._apply_price_change(
            self.price, self.date_start,
            piece_rate_factor=(
                None if not self.piece_rate_factor
                else self.piece_rate_factor),
        )
        return {'type': 'ir.actions.act_window_close'}
