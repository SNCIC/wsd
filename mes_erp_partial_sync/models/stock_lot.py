# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class StockLot(models.Model):
    """Production batch stamped on finished-goods lots.

    Several lots can be received the same day (LOT-001, LOT-002, ...) while
    the physical production batch is one: ``mes_production_batch`` carries
    that shared code (e.g. 20261214-1) for grouping and traceability.
    """

    _inherit = 'stock.lot'

    mes_production_batch = fields.Char(
        string='Production Batch',
        copy=False,
        index=True,
        help='Production batch code shared by every lot received the same day '
             '(one production batch per product per day).',
    )
