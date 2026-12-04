from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SnWsdPieceRateChangeWizard(models.TransientModel):
    """Open a new version of a piece rate from a given date.

    A rate already used by settlements is frozen: the change is expressed as a
    new version, the old one is closed the day before the new start date.
    """

    _name = 'sn.wsd.piece.rate.change.wizard'
    _description = 'Piece Rate Price Change'

    rate_id = fields.Many2one(
        'sn.wsd.piece.rate', string='Rate Version', required=True,
        ondelete='cascade')
    product_id = fields.Many2one(
        related='rate_id.product_id', string='Product', readonly=True)
    operation_id = fields.Many2one(
        related='rate_id.operation_id', string='Operation', readonly=True)
    date_start = fields.Date(
        string='Effective From', required=True,
        help='First business day the new price applies to. It must be after '
             'the start of the version being replaced.')
    price = fields.Float(
        string='New Price per Unit', digits=(12, 5), required=True)
    current_price = fields.Float(
        related='rate_id.price', string='Current Price', readonly=True)
    settlement_count = fields.Integer(
        related='rate_id.settlement_count', string='Settlements',
        readonly=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        rate_id = self.env.context.get('default_rate_id') \
            or self.env.context.get('active_id')
        if rate_id:
            rate = self.env['sn.wsd.piece.rate'].browse(rate_id)
            res.setdefault('rate_id', rate.id)
            res.setdefault('price', rate.price)
            res.setdefault('date_start', fields.Date.context_today(self))
        return res

    def action_apply(self):
        self.ensure_one()
        if self.date_start <= self.rate_id.date_start:
            raise UserError(_(
                'The new price must start after %(start)s, the start of the '
                'version being replaced.', start=self.rate_id.date_start))
        new_rate = self.rate_id._apply_price_change(self.price, self.date_start)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Piece Rate'),
            'res_model': 'sn.wsd.piece.rate',
            'res_id': new_rate.id,
            'view_mode': 'form',
            'target': 'current',
        }
