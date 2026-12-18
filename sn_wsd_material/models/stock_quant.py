from odoo import api, fields, models


class StockQuant(models.Model):
    _inherit = 'stock.quant'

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
        help='Select the material by its code: the quant product is set to '
             'the picked material, the same way the product field does.',
    )

    @api.depends('product_id')
    def _compute_material_code_id(self):
        for quant in self:
            quant.material_code_id = quant.product_id

    @api.onchange('material_code_id')
    def _onchange_material_code_id(self):
        for quant in self:
            quant.product_id = quant.material_code_id

    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
        readonly=True,
    )
