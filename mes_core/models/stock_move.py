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

    mes_free_qty = fields.Float(
        string='Free To Use Qty',
        related='product_id.free_qty',
        depends=['product_id'],
        digits='Product Unit',
        help="On-hand quantity minus what is already reserved for other "
             "documents, i.e. the quantity still available to use. Product "
             "level (all stock locations), in the product's unit of measure.",
    )

    mes_warehouse_supply_qty = fields.Float(
        string='Warehouse Supply Qty',
        compute='_compute_mes_supply_split',
        digits='Product Unit',
        help="Quantity planned or already sent by the upstream warehouse picking "
             "moves (Pick Components) feeding this component move: sum of the "
             "uncancelled supply moves' demand, whether still waiting or already "
             "validated. Pure quantity ratio, no unit conversion.",
    )
    mes_lineside_qty = fields.Float(
        string='Lineside Supply Qty',
        compute='_compute_mes_supply_split',
        digits='Product Unit',
        help="Portion of the component demand satisfied from the lineside "
             "location's own stock (reserved on this move), i.e. what the "
             "mts_else_mto rule covered without generating a warehouse picking. "
             "Never counts stock the warehouse picking just delivered into the "
             "lineside location, and never masks a gap left by a cancelled "
             "picking backorder.",
    )
    mes_shortage_qty = fields.Float(
        string='Shortage Qty',
        compute='_compute_mes_supply_split',
        digits='Product Unit',
        help="Uncovered portion of the component demand: demand minus warehouse "
             "supply minus lineside supply. Positive when the picking backorder "
             "was cancelled (or no rule covers the demand).",
    )
    mes_supply_status = fields.Selection(
        selection=[
            ('pending', 'Pending'),
            ('shortage', 'Shortage (Replenish)'),
            ('mixed', 'Mixed Supply'),
            ('warehouse', 'Warehouse Only'),
            ('lineside', 'Lineside Only'),
        ],
        string='Supply Status',
        compute='_compute_mes_supply_split',
        help="How the component demand is being supplied:\n"
             "- Pending: draft/cancelled move, or no split context (one-step);\n"
             "- Shortage (Replenish): uncovered demand, a replacement picking "
             "is needed;\n"
             "- Mixed Supply: part lineside stock, part warehouse picking;\n"
             "- Warehouse Only / Lineside Only: single-source supply.",
    )

    def _mes_warehouse_supply_moves(self):
        """Uncancelled upstream warehouse picking moves feeding this raw move.

        Standard two/three-step manufacturing links the Pick Components moves
        through ``move_orig_ids``. With ``mts_else_mto`` on the
        ``Pre-Production -> Production`` rule, ``_adjust_procure_method``
        rewrites the raw move's procure method to ``make_to_stock`` so
        ``_prepare_procurement_values`` does not link the generated picking
        moves back (their ``move_dest_ids`` stays empty): resolve them through
        the manufacturing order's production group instead, matching the
        product and a destination equal to the raw move's source location.

        Quantities are assumed to share the product's unit (same BOM/MO
        context), no UoM conversion is applied.
        """
        self.ensure_one()
        return self._mes_warehouse_supply_map()[self.id]

    def _mes_warehouse_supply_map(self):
        """Batch counterpart of ``_mes_warehouse_supply_moves``.

        Resolves the uncancelled upstream warehouse supply moves for every
        move in ``self`` and returns ``{move_id: supply moves recordset}``
        (moves without upstream supply map to an empty recordset). Same
        matching rules as the single-record version, but the ``mts_else_mto``
        group resolution costs one ``search_read`` for the whole batch keyed
        by ``(production group, product, destination location)`` instead of
        one search per move — this is what keeps list views computing
        ``mes_issued_sets_qty`` / ``mes_supply_status`` over dozens of orders
        and thousands of component lines fast.
        """
        result = {move.id: self.env['stock.move'] for move in self}
        if not self:
            return result
        data = self.read([
            'raw_material_production_id',
            'product_id',
            'location_id',
            'rule_id',
            'move_orig_ids',
        ], load=False)
        rule_ids = {d['rule_id'] for d in data if d['rule_id']}
        procure_method = {}
        if rule_ids:
            for d in self.env['stock.rule'].browse(rule_ids).read(['procure_method']):
                procure_method[d['id']] = d['procure_method']
        orig_ids = set()
        for d in data:
            orig_ids.update(d['move_orig_ids'] or ())
        orig_state = {}
        if orig_ids:
            for d in self.env['stock.move'].browse(orig_ids).read(['state']):
                orig_state[d['id']] = d['state']
        group_needs = []
        for d in data:
            uncancelled = [i for i in (d['move_orig_ids'] or ())
                           if orig_state.get(i) != 'cancel']
            if uncancelled or not d['raw_material_production_id']:
                result[d['id']] = self.env['stock.move'].browse(uncancelled)
            elif procure_method.get(d['rule_id']) == 'mts_else_mto':
                group_needs.append(d)
        if not group_needs:
            return result
        mo_ids = {d['raw_material_production_id'] for d in group_needs}
        mo_group = {}
        for d in self.env['mrp.production'].browse(mo_ids).read(
                ['production_group_id'], load=False):
            mo_group[d['id']] = d['production_group_id']
        group_keys = {mo_group[d['raw_material_production_id']]
                      for d in group_needs}
        group_keys.discard(None)
        if not group_keys:
            return result
        supply_index = {}
        for sd in self.env['stock.move'].search_read([
            ('production_group_id', 'in', list(group_keys)),
            ('raw_material_production_id', '=', False),
            ('state', '!=', 'cancel'),
        ], ['production_group_id', 'product_id', 'location_dest_id'], load=False):
            supply_index.setdefault(
                (sd['production_group_id'], sd['product_id'], sd['location_dest_id']),
                []).append(sd['id'])
        for d in group_needs:
            group = mo_group[d['raw_material_production_id']]
            if not group:
                continue
            key = (group, d['product_id'], d['location_id'])
            result[d['id']] = self.env['stock.move'].browse(
                supply_index.get(key, []))
        return result

    def _mes_supply_demand_moves(self):
        """Uncancelled downstream component moves this warehouse picking move feeds.

        Mirror of ``_mes_warehouse_supply_moves`` resolved in the opposite
        direction (picking move -> component demand), used by "Sync Pick
        Components" to reconcile a picking against its order's current
        components. Standard two/three-step manufacturing links the
        component move through ``move_dest_ids``; with ``mts_else_mto`` on
        the ``Pre-Production -> Production`` rule the picking moves are left
        unlinked: resolve them through the production group instead,
        matching the raw-material moves whose source location is this
        move's destination. The group-level match also covers pickings
        shared by several merged orders of the same production group.
        """
        self.ensure_one()
        if self.move_dest_ids or not self.production_group_id:
            return self.move_dest_ids.filtered(
                lambda m: m.state not in ('done', 'cancel'))
        return self.env['stock.move'].search([
            ('production_group_id', '=', self.production_group_id.id),
            ('product_id', '=', self.product_id.id),
            ('location_id', '=', self.location_dest_id.id),
            ('raw_material_production_id', '!=', False),
            ('state', 'not in', ('done', 'cancel')),
        ])

    @api.depends(
        'state',
        'product_uom_qty',
        'quantity',
        'rule_id.procure_method',
        'move_orig_ids.state',
        'move_orig_ids.product_uom_qty',
        'move_orig_ids.quantity',
    )
    def _compute_mes_supply_split(self):
        supply_map = self._mes_warehouse_supply_map()
        # rule procure_method for the whole batch (in-memory, no per-move ORM access)
        rule_ids = {move.rule_id.id for move in self if move.rule_id}
        procure_method = {}
        if rule_ids:
            for d in self.env['stock.rule'].browse(rule_ids).read(['procure_method']):
                procure_method[d['id']] = d['procure_method']
        for move in self:
            if not move.raw_material_production_id or move.state in ('draft', 'cancel'):
                move.mes_warehouse_supply_qty = 0.0
                move.mes_lineside_qty = 0.0
                move.mes_shortage_qty = 0.0
                move.mes_supply_status = 'pending'
                continue
            supply_moves = supply_map[move.id]
            warehouse_qty = sum(supply_moves.mapped('product_uom_qty'))
            done_supply_qty = sum(
                orig.quantity or 0.0
                for orig in supply_moves.filtered(lambda m: m.state == 'done')
            )
            demand = move.product_uom_qty or 0.0
            is_mtso = procure_method.get(move.rule_id.id) == 'mts_else_mto'
            if is_mtso:
                # Own-stock share of the reservation: total reservation minus
                # what the warehouse supply already delivered, capped by the
                # share of the demand no supply move covers.
                lineside_qty = max(
                    min(move.quantity - done_supply_qty, demand - warehouse_qty), 0.0)
            else:
                # One/two-step standard flows have no lineside split: supply is
                # either fully chained through move_orig_ids (pbm) or consumed
                # straight from stock at MO completion (one-step).
                lineside_qty = 0.0
            if is_mtso or supply_moves:
                shortage_qty = max(demand - warehouse_qty - lineside_qty, 0.0)
            else:
                # No supply chain context (one-step): nothing to be short of.
                shortage_qty = 0.0
            move.mes_warehouse_supply_qty = warehouse_qty
            move.mes_lineside_qty = lineside_qty
            move.mes_shortage_qty = shortage_qty
            if shortage_qty > 0.0:
                move.mes_supply_status = 'shortage'
            elif warehouse_qty > 0.0 and lineside_qty > 0.0:
                move.mes_supply_status = 'mixed'
            elif warehouse_qty > 0.0:
                move.mes_supply_status = 'warehouse'
            elif lineside_qty > 0.0:
                move.mes_supply_status = 'lineside'
            else:
                move.mes_supply_status = 'pending'
