"""ERP fields of the bill of material by-product lines.

Kingdee shows the co-products and by-products of a bill with the material code,
name and specification beside the quantity and unit. The three descriptive
columns follow the product. A waste by-product also follows the source component
it comes from: its quantity is the weight lost when that component is consumed,

    waste = quantity * unit_weight / (1 - loss_rate / 100) - quantity * unit_weight

where ``quantity`` is the usage of the source component line in the bill batch
and ``unit_weight`` the weight of one component unit, in kilograms.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .bom_change_log import (
    log_byproduct_created,
    log_byproduct_deleted,
    log_byproduct_updated,
    prepare_byproduct_delete,
    prepare_byproduct_update,
)


class MrpBomByproduct(models.Model):
    _inherit = 'mrp.bom.byproduct'

    product_code = fields.Char(
        string='Output Material Code',
        related='product_id.default_code',
        store=True,
        index=True,
        readonly=True,
    )
    product_name = fields.Char(
        string='Material Name',
        related='product_id.name',
        readonly=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    source_bom_line_id = fields.Many2one(
        'mrp.bom.line',
        string='Source Component',
        domain="[('bom_id', '=', bom_id)]",
        copy=False,
        help='Component whose unit weight and loss rate produce this waste '
             'by-product.',
    )
    component_weight = fields.Float(
        string='Component Unit Weight',
        related='source_bom_line_id.product_id.weight',
        readonly=True,
        help='Weight of one source component unit (kg).',
    )
    component_loss_rate = fields.Float(
        string='Component Loss Rate (%)',
        related='source_bom_line_id.loss_rate',
        readonly=True,
    )
    product_qty = fields.Float(
        string='Quantity',
        compute='_compute_product_qty',
        precompute=True,
        store=True,
        readonly=False,
        default=None,
        digits=(16, 8),
        required=True,
    )

    @api.depends('product_id',
                 'source_bom_line_id',
                 'source_bom_line_id.product_qty',
                 'source_bom_line_id.loss_rate',
                 'source_bom_line_id.product_id.weight')
    def _compute_product_qty(self):
        for byproduct in self:
            if byproduct.source_bom_line_id:
                byproduct.product_qty = byproduct._get_waste_product_qty()
            elif not byproduct.product_qty:
                byproduct.product_qty = 1.0

    def _get_waste_product_qty(self):
        """Waste quantity produced by the source component in the bill batch."""
        self.ensure_one()
        source = self.source_bom_line_id
        if not source:
            return 0.0
        loss_rate = source.loss_rate or 0.0
        if loss_rate >= 100.0:
            raise ValidationError(_(
                'The loss rate of the source component must be below 100% to '
                'compute the waste quantity.'))
        weight = source.product_id.weight or 0.0
        if weight <= 0.0 or loss_rate <= 0.0:
            return 0.0
        quantity = source.product_qty or 0.0
        return quantity * weight * (1.0 / (1.0 - loss_rate / 100.0) - 1.0)

    @api.model_create_multi
    def create(self, vals_list):
        byproducts = super().create(vals_list)
        log_byproduct_created(byproducts)
        return byproducts

    def write(self, vals):
        prepared = prepare_byproduct_update(self, vals)
        result = super().write(vals)
        log_byproduct_updated(self, prepared)
        return result

    def unlink(self):
        snapshots = prepare_byproduct_delete(self)
        env = self.env
        result = super().unlink()
        log_byproduct_deleted(env, snapshots)
        return result

    @api.constrains('source_bom_line_id', 'bom_id')
    def _check_source_bom_line(self):
        for byproduct in self:
            source = byproduct.source_bom_line_id
            if source and source.bom_id != byproduct.bom_id:
                raise ValidationError(_(
                    'The source component must belong to the same bill of '
                    'materials.'))
