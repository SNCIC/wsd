from collections import defaultdict

from odoo import api, fields, models

from .constants import STOCK_FIRST_PROCURE_METHOD


class StockMove(models.Model):
    _inherit = 'stock.move'

    x_mo_total_consumed_qty = fields.Float(
        string='Total Consumed',
        compute='_compute_x_mo_total_consumed_qty',
        digits='Product Unit',
    )

    def _adjust_procure_method(self, picking_type_code=False):
        res = super()._adjust_procure_method(picking_type_code)
        # A workshop store component without any bill of materials has nothing
        # to manufacture: the store demand would find no replenishment rule and
        # confirming the order would fail. Keep it on "take from stock", which
        # is what used to happen before the store rules existed. On the stock
        # first supply method the move itself is already "take from stock" and
        # the shortage is procured through its rule, so the rule has to be read
        # instead of the move.
        for move in self:
            if not move.raw_material_production_id:
                continue
            rule = move.rule_id
            procures = move.procure_method == 'make_to_order' or (
                rule and rule.procure_method == STOCK_FIRST_PROCURE_METHOD)
            if not procures:
                continue
            if not rule or not rule.x_workshop_store_rule or rule.action != 'pull':
                continue
            boms = move.product_id.bom_ids.filtered(
                lambda bom: bom.active and bom.type == 'normal')
            if not boms:
                move.procure_method = 'make_to_stock'
                move.rule_id = False
        return res

    def _prepare_procurement_qty(self):
        """Plan a workshop store over the stock of its warehouse.

        The line side store hangs directly under the warehouse and is fed by
        the requisition flow, so it stays empty most of the time while the
        warehouse holds the material. The shortage of the stock first supply
        method is measured on the source location only: an empty store would
        procure its whole demand and manufacture a sub-level order even when
        the warehouse has the component in stock. The quantity the store cannot
        account for is planned from the warehouse stock here, and only the rest
        is manufactured.
        """
        quantities = super()._prepare_procurement_qty()
        stores = self.env['sn.mrp.workshop'].search([
            ('component_location_id', '!=', False),
        ]).component_location_id
        if not stores:
            return quantities
        consumed = self.env.context.get('consumed_from_stock_dict')
        if consumed is None:
            consumed = defaultdict(float)
        for index, move in enumerate(self):
            rule = move.rule_id
            if not rule or rule.action != 'pull' \
                    or rule.procure_method != STOCK_FIRST_PROCURE_METHOD:
                continue
            store = move.location_id
            if store not in stores or not quantities[index]:
                continue
            stock_location = store.warehouse_id.lot_stock_id
            if not stock_location or stock_location == store:
                continue
            if stock_location.parent_path \
                    and store.parent_path.startswith(stock_location.parent_path):
                # The store is part of the stock tree: its own quants are
                # already counted, the warehouse pool would double count them.
                continue
            key = (stock_location.id, move.product_id.id)
            available = move.product_id.with_context(
                location=stock_location.id).free_qty - consumed[key]
            if available <= 0:
                continue
            in_move_uom = move.product_id.uom_id._compute_quantity(
                available, move.product_uom, rounding_method='HALF-UP')
            supplied = min(quantities[index], in_move_uom)
            quantities[index] -= supplied
            consumed[key] += move.product_uom._compute_quantity(
                supplied, move.product_id.uom_id, rounding_method='HALF-UP')
        return quantities

    @api.depends(
        'quantity',
        'state',
        'raw_material_production_id.move_raw_ids.quantity',
        'raw_material_production_id.move_raw_ids.state',
        'raw_material_production_id.move_raw_ids.product_id',
        'raw_material_production_id.move_raw_ids.bom_line_id',
        'raw_material_production_id.move_raw_ids.operation_id',
    )
    def _compute_x_mo_total_consumed_qty(self):
        for move in self:
            production = move.raw_material_production_id
            if not production:
                move.x_mo_total_consumed_qty = move.quantity
                continue

            related_moves = production.move_raw_ids.filtered(
                lambda candidate:
                    candidate.product_id == move.product_id
                    and candidate.bom_line_id == move.bom_line_id
                    and candidate.operation_id == move.operation_id
                    and candidate.state != 'cancel'
            )
            move.x_mo_total_consumed_qty = sum(related_moves.mapped('quantity'))
