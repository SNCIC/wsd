# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class StockMove(models.Model):
    """Three-segment supply split for component moves (mrp.production).

    Targeted at three-step manufacturing (``pbm_sam``) where the
    ``Pre-Production -> Production`` rule is configured as ``mts_else_mto``
    ("Take From Stock, if unavailable, Trigger Another Rule"): the component
    move keeps consuming from the lineside location (WH/Pre-Production, its
    ``location_id`` is never touched) and the demand is split between

    * quantities reserved from the lineside location's own stock, and
    * quantities replenished by upstream warehouse picking moves
      (Pick Components, WH/Stock -> WH/Pre-Production).

    Purely computed display fields: no native stock flow is modified.
    """
    _inherit = 'stock.move'

    # Native field without index: mrp's picking count search scans the
    # moves by production group over the whole move table without it.
    production_group_id = fields.Many2one(index='btree_not_null')

    mes_supply_production_id = fields.Many2one(
        'mrp.production',
        string='Supply Manufacturing Order',
        index=True,
        copy=True,
        help="Manufacturing order whose component demand this warehouse "
             "supply move (Pick Components) covers. Copied from the raw "
             "material move through the procurement values so pickings are "
             "split per order instead of being merged per production group: "
             "after a split, MO0001 and MO0001-001 each get their own "
             "Pick Components transfer.",
    )

    mes_free_qty = fields.Float(
        string='On-hand Qty',
        related='product_id.qty_available',
        depends=['product_id'],
        digits='Product Unit',
        help="On-hand quantity as shown on the product forecast report "
             "(quantity currently in stock, reservations not deducted). "
             "Product level (all stock locations), in the product's unit "
             "of measure.",
    )

    def _prepare_procurement_values(self):
        res = super()._prepare_procurement_values()
        if self.raw_material_production_id:
            res['mes_supply_production_id'] = self.raw_material_production_id.id
        return res

    def _key_assign_picking(self):
        keys = super()._key_assign_picking()
        return keys + (self.mes_supply_production_id,)

    @api.model
    def _prepare_merge_moves_distinct_fields(self):
        res = super()._prepare_merge_moves_distinct_fields()
        return res + ['mes_supply_production_id']

    def _get_production_assignation_domain(self):
        """Picking assignation domain fragment, applied on ``stock.picking``.

        The native mrp fragment keeps pickings per production group; with
        ``mes_supply_production_id`` set on this supply move, restrict to
        pickings already carrying supply moves of the same order, so
        sibling orders of the group never share a picking.
        """
        domain = super()._get_production_assignation_domain()
        if self.mes_supply_production_id:
            domain += [('move_ids.mes_supply_production_id', '=',
                        self.mes_supply_production_id.id)]
        return domain

