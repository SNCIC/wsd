# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    mes_label_print_count = fields.Integer(
        string='Label Print Count',
        default=0,
        copy=False,
        index=True,
        help='Number of times a PDA label has been printed for this stock move line.',
    )
