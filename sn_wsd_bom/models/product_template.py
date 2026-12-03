from odoo import fields, models

# Product board type: a single-side product needs one "single" process, a
# double-side product one Top (T) and one Bottom (B) process. Relocated from
# the retired sn_wsd_mrp module: the default board side of a BOM line follows
# the board type of the BOM product.
BOARD_SIDE_SELECTION = [
    ('single', 'Single Side'),
    ('double', 'Double Side'),
]


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    x_board_side = fields.Selection(
        BOARD_SIDE_SELECTION,
        string='Board Side Type',
        default='single',
        tracking=True,
        help='Single: one single-side process route. Double: one Top (T) and '
             'one Bottom (B) process route, scheduled independently per side. '
             'Defaults to Single; switch to Double for double-sided boards.',
    )
