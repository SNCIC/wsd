from odoo import fields, models


class StockMove(models.Model):
    _inherit = 'stock.move'

    # Product picture of the move lines, shown the same way as on the BOM
    # components: the thumbnail in the list, the full image in the viewer.
    product_image_128 = fields.Image(
        string='Image',
        related='product_id.image_128',
        readonly=True,
    )
    product_image_1920 = fields.Image(
        string='Image',
        related='product_id.image_1920',
        readonly=True,
    )


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    product_image_128 = fields.Image(
        string='Image',
        related='product_id.image_128',
        readonly=True,
    )
    product_image_1920 = fields.Image(
        string='Image',
        related='product_id.image_1920',
        readonly=True,
    )
