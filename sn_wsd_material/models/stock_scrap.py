from odoo import fields, models


class StockScrap(models.Model):
    _inherit = 'stock.scrap'

    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
