from odoo import fields, models


class StockMove(models.Model):
    """Carry the summary of the sales order on the delivery detail report."""

    _inherit = 'stock.move'

    sn_sale_order_summary = fields.Char(
        string='Summary',
        related='sale_line_id.order_id.sn_summary',
        readonly=True,
        help='Summary of the sales order the move belongs to, printed on the '
             'delivery detail report. Left empty on a transfer that does not '
             'come from a sales order.',
    )
