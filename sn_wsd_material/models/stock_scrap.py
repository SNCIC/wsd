from odoo import api, fields, models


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
    material_code_id = fields.Many2one(
        'product.product',
        string='Material Code',
        compute='_compute_material_code_id',
        readonly=False,
        help='Select the material by its code: the scrap product is set to '
             'the picked material, the same way the product field does.',
    )

    @api.depends('product_id')
    def _compute_material_code_id(self):
        for scrap in self:
            scrap.material_code_id = scrap.product_id

    @api.onchange('material_code_id')
    def _onchange_material_code_id(self):
        for scrap in self:
            scrap.product_id = scrap.material_code_id
