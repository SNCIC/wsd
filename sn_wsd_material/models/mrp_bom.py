from odoo import fields, models


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    product_code = fields.Char(
        related='product_tmpl_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_tmpl_id.name',
        string='Material Name',
        readonly=True,
    )
    material_specification = fields.Char(
        related='product_tmpl_id.material_specification',
        string='Material Specification',
        readonly=True,
    )
