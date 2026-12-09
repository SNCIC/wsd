from odoo import api, fields, models


class StockWarehouseOrderpoint(models.Model):
    """Replenish the material by whole packages.

    Odoo 19 rounds the quantity to order in
    ``_get_multiple_rounded_qty`` to a multiple of the packaging returned by
    ``_get_replenishment_multiple_alternative``: the supplier unit for a
    purchased product, the bill of materials unit for a manufactured one.
    The minimum packaging of the material takes precedence, so a rule that
    does not name a multiple itself still orders whole reels.
    """

    _inherit = 'stock.warehouse.orderpoint'

    sn_min_packaging_uom_id = fields.Many2one(
        related='product_id.sn_min_packaging_uom_id',
        string='Min Packaging',
        readonly=True,
    )

    def _get_replenishment_multiple_alternative(self, qty_to_order):
        self.ensure_one()
        packaging = self.product_id.sn_min_packaging_uom_id
        if packaging:
            return packaging
        return super()._get_replenishment_multiple_alternative(qty_to_order)

    # The stored computed quantity and the placeholder of the multiple must
    # follow a packaging changed on the material master, otherwise the
    # replenishment list keeps the rounding of the previous packaging until a
    # stock move happens to recompute it.
    @api.depends(
        'replenishment_uom_id',
        'product_min_qty',
        'product_max_qty',
        'product_id',
        'location_id',
        'product_id.seller_ids.delay',
        'company_id.horizon_days',
        'product_id.sn_min_packaging_uom_id',
    )
    def _compute_qty_to_order_computed(self):
        return super()._compute_qty_to_order_computed()

    @api.depends('allowed_replenishment_uom_ids', 'product_id.sn_min_packaging_uom_id')
    def _compute_replenishment_uom_id_placeholder(self):
        return super()._compute_replenishment_uom_id_placeholder()
