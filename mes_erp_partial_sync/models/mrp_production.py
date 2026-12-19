# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Direct single-MO manual receipt posting."""

from datetime import timedelta

from odoo import Command, _, fields, models
from odoo.exceptions import UserError


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    def _mes_get_completed_good_qty(self):
        """Return cumulative MES completed good qty for this MO.

        Uses non-panel ``mes.unit`` records in ``done`` state when present;
        otherwise computes the throughput of the batch-report chain: the
        completed qty is the smallest confirmed ``qty_good`` along the
        reported chain (terminal nodes included), so an early operation
        reporting fewer units than a later one caps the finished output
        (good units that cannot have passed every reported operation).
        """
        self.ensure_one()
        MesUnit = self.env['mes.unit']
        has_sn_units = bool(MesUnit.search_count([
            ('mo_id', '=', self.id),
            ('unit_type', '!=', 'panel'),
        ]))
        if has_sn_units:
            done_units = MesUnit.search([
                ('mo_id', '=', self.id),
                ('unit_type', '!=', 'panel'),
                ('state', '=', 'done'),
            ])
            return sum(u.qty or 1.0 for u in done_units)

        if self.mes_route_id:
            batch_nodes = self.mes_route_id.node_ids.filtered(
                lambda n: n.track_mode == 'batch_report')
            if not batch_nodes:
                return 0.0
            terminal_batch_nodes = batch_nodes.filtered(
                lambda n: n in self.mes_route_id._get_terminal_nodes())
            if not terminal_batch_nodes:
                return 0.0
            reports = self.env['mes.work.report'].search([
                ('mo_id', '=', self.id),
                ('node_id', 'in', batch_nodes.ids),
                ('state', '=', 'confirmed'),
            ])
            if not reports:
                return 0.0
            good_by_node = {}
            for report in reports:
                good_by_node[report.node_id.id] = (
                    good_by_node.get(report.node_id.id, 0.0) + report.qty_good
                )
            # Cap the finished qty by every reported node of the chain and
            # by each terminal node (an unreported terminal blocks output).
            caps = []
            for node in terminal_batch_nodes:
                cap = good_by_node.get(node.id, 0.0)
                for up in self._mes_upstream_batch_nodes(node, terminal=False):
                    cap = min(cap, good_by_node.get(up.id, 0.0))
                caps.append(cap)
            return max(caps) if caps else 0.0
        return 0.0

    def _mes_upstream_batch_nodes(self, node, terminal=True):
        """Batch nodes reported upstream of ``node`` on 'pass' edges.

        The walk starts at ``node`` and climbs 'pass' edges upstream; a
        node without confirmed reports does not cap the chain (its output
        is simply unknown yet) and stops the walk there. When ``terminal``
        is false the start node itself is excluded from the result.
        """
        # Build the full upstream adjacency: a node may merge several parents.
        upstream_map = {}
        for edge in node.route_id.edge_ids:
            if edge.condition_type == 'pass':
                upstream_map.setdefault(edge.to_node_id.id, []).append(
                    edge.from_node_id)
        reported_nodes = set()
        for report in self.env['mes.work.report'].search([
            ('mo_id', '=', self.id),
            ('node_id', 'in', node.route_id.node_ids.ids),
            ('state', '=', 'confirmed'),
        ]):
            reported_nodes.add(report.node_id.id)
        upstream = set()
        seen = {node.id}
        queue = [node]
        while queue:
            current = queue.pop()
            if current.id in reported_nodes:
                upstream.add(current.id)
                for parent in upstream_map.get(current.id, []):
                    if parent.id not in seen:
                        seen.add(parent.id)
                        queue.append(parent)
        result = node.browse(upstream)
        if not terminal:
            result = result - node
        return result

    def _mes_get_unreceipted_qty(self):
        """Return remaining MES completed good qty not yet posted to ERP on this MO."""
        self.ensure_one()
        if self.product_id.tracking == 'serial':
            unsynced_units = self.env['mes.unit'].search([
                ('mo_id', '=', self.id),
                ('unit_type', '!=', 'panel'),
                ('state', '=', 'done'),
                ('synced_to_erp', '=', False),
            ])
            return float(len(unsynced_units))
        completed = self._mes_get_completed_good_qty()
        return max(0.0, self.product_uom_id.round(completed - self.qty_produced))

    def _get_move_finished_values(self, product_id, product_uom_qty, product_uom, operation_id=False, byproduct_id=False, cost_share=0):
        """Drop MES store-push moves from the sibling-order destination links.

        The core backfills the destination moves of the sibling orders of
        the production group when this order has no demand of its own
        (``mrp.production._get_move_finished_values``). A store push move
        generated by a sibling's MES receipt is not a shared demand: its
        quantity was frozen at that receipt, and a finished move chained to
        it would skip its own push at receipt time (``_skip_push``) and
        leave the goods in the post-production location without a picking.
        Keep the real (downstream order / customer) demand moves intact.
        """
        vals = super()._get_move_finished_values(
            product_id, product_uom_qty, product_uom,
            operation_id=operation_id, byproduct_id=byproduct_id,
            cost_share=cost_share,
        )
        if self.move_dest_ids:
            # This order's own demand link: never sanitized.
            return vals
        dests = vals.get('move_dest_ids')
        if not dests or not dests[0][2]:
            return vals
        dest_ids = dests[0][2]
        keep = self.env['stock.move'].browse(dest_ids).filtered(
            lambda dest: not dest._mes_is_mo_store_push())
        if len(keep._ids) != len(dest_ids):
            vals['move_dest_ids'] = (
                [Command.set(keep.ids)] if keep.ids else [Command.clear()]
            )
        return vals

    def action_open_manual_receipt_wizard(self):
        """Open the Manual Finished Goods Receipt wizard for this MO."""
        self.ensure_one()
        if self.state in ('draft', 'done', 'cancel'):
            raise UserError(_(
                'Manual receipt is only available on confirmed or in-progress manufacturing orders.'
            ))
        return {
            'name': _('Manual Finished Goods Receipt'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.manual.receipt.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_mo_id': self.id,
            },
        }

    def _are_finished_serials_already_produced(self, lots, excluded_sml=None):
        """Ignore serials this order already produced on its own done output.

        A manual receipt posts the finished move right away; when the order is
        completed afterwards, ``button_mark_done`` would otherwise find those
        done output move lines and report the serial as already produced.
        """
        if not lots:
            return False
        own_done_lots = self.move_finished_ids.filtered(
            lambda m: m.state == 'done'
        ).move_line_ids.filtered(
            lambda ml: ml.lot_id and ml.lot_id in lots
        ).lot_id
        remaining_lots = lots - own_done_lots
        if not remaining_lots:
            return False
        return super()._are_finished_serials_already_produced(
            remaining_lots, excluded_sml=excluded_sml)

    def _mes_get_or_create_finished_lot(self, lot_code, production_batch=False):
        """Fetch or create a finished-product stock.lot for this MO.

        When ``production_batch`` is given, it is stamped on the lot so that
        all lots received the same day share one production batch code.
        """
        self.ensure_one()
        StockLot = self.env['stock.lot']
        lot = StockLot.search([
            ('name', '=', lot_code),
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not lot:
            vals = {
                'name': lot_code,
                'product_id': self.product_id.id,
                'company_id': self.company_id.id,
            }
            if production_batch:
                vals['mes_production_batch'] = production_batch
            lot = StockLot.create(vals)
        return lot

    def _mes_get_or_create_production_batch(self):
        """Production batch code shared by every receipt of the same day.

        Each receipt keeps its own stock.lot (LOT-001, LOT-002, ...), but all
        receipts posted on the same day carry the same production batch code
        (e.g. 20261214-1) stored on the lot. The counter restarts per day via
        the 'mes.production.batch' sequence date ranges; the code itself is
        rendered from that sequence, so prefix, suffix and padding can be
        changed on the Sequences screen without touching this code.
        """
        self.ensure_one()
        today = fields.Date.context_today(self)
        StockLot = self.env['stock.lot']
        # Reuse today's batch already stamped on any lot received for this
        # product today (any MO): one production batch per product per day.
        day_start = fields.Datetime.to_datetime(today)
        day_end = day_start + timedelta(days=1)
        existing = StockLot.search([
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
            ('mes_production_batch', '!=', False),
            ('create_date', '>=', day_start),
            ('create_date', '<', day_end),
        ], order='create_date desc', limit=1)
        if existing:
            return existing.mes_production_batch
        batch = self.env['ir.sequence'].date_range_next_by_code(
            'mes.production.batch', today,
        )
        return batch or f"{today.strftime('%Y%m%d')}-1"

    def _mes_post_manual_receipt(
        self,
        qty_done=0.0,
        lot_name=False,
        unit_ids=False,
        package_id=False,
        auto_validate_store=False,
    ):
        """Post one manual finished-goods receipt round directly on this MO.

        * posts the finished move for ``qty_done`` (or ``unit_ids`` for serial)
          and prices it through ``_cal_price``;
        * leaves the component moves untouched: they keep one row per component
          and stay reserved until the MO is completed, where they are consumed
          in one shot (see below). Consuming a proportional share per receipt
          requires splitting each raw move, which leaves an extra ``done`` row
          for the same component on every receipt (the Components tab then
          looks duplicated) and skews the per-move supply / issued-set stats;
        * isolates the 3-step push rule (``mes_isolate_store_push=True``) so
          each manual receipt always creates an independent Store Finished
          Product picking;
        * automatically closes the MO when ``qty_produced >= product_qty``.

        :return: recordset of newly created Store Finished Product ``stock.picking``
        """
        self.ensure_one()
        if self.state == 'cancel':
            raise UserError(_('Manufacturing Order %s is cancelled.', self.name))
        if self.state == 'done':
            raise UserError(_('Manufacturing Order %s is already done.', self.name))
        if self.state == 'draft':
            self.action_confirm()

        tracking = self.product_id.tracking
        units = unit_ids if unit_ids else self.env['mes.unit']
        if units:
            invalid_mo_units = units.filtered(lambda u: u.mo_id != self)
            if invalid_mo_units:
                raise UserError(_(
                    'Selected MES units do not belong to Manufacturing Order %s.',
                    self.name,
                ))
            already_synced = units.filtered('synced_to_erp')
            if already_synced:
                raise UserError(_(
                    'Units %s have already been received into ERP.',
                    ', '.join(already_synced.mapped('sn')[:5]),
                ))

        lots = self.env['stock.lot']
        unit_lot_map = {}
        if tracking == 'serial':
            if not units:
                raise UserError(_(
                    'Serial-tracked product %s requires selecting at least one MES unit to receive.',
                    self.product_id.display_name,
                ))
            qty_to_post = float(len(units))
            StockQuant = self.env['stock.quant']
            for unit in units:
                # Prefer nameplate SN (external_sn); fall back to internal MES unit SN
                lot_code = (unit.external_sn or unit.sn or '').strip()
                if not lot_code:
                    raise UserError(_('Unit (id=%s) has neither nameplate SN nor internal SN.', unit.id))
                lot = self._mes_get_or_create_finished_lot(lot_code)
                on_hand = sum(StockQuant.search([
                    ('lot_id', '=', lot.id),
                    ('location_id.usage', '=', 'internal'),
                ]).mapped('quantity'))
                if on_hand > 0:
                    raise UserError(_(
                        'Serial number %s (unit %s) already has on-hand inventory in ERP.',
                        lot_code,
                        unit.sn,
                    ))
                lots |= lot
                unit_lot_map[unit.id] = lot
        else:
            qty_to_post = float(qty_done or 0.0)
            if qty_to_post <= 0.0:
                raise UserError(_('Receipt quantity must be greater than zero.'))
            if tracking == 'lot':
                code = (lot_name or '').strip()
                if not code:
                    code = self.env['ir.sequence'].next_by_code('mes.finished.lot') or self.name
                # Production batch is per-day: every receipt posted the same
                # day shares one batch code even though each gets its own lot.
                production_batch = self._mes_get_or_create_production_batch()
                lots = self._mes_get_or_create_finished_lot(code, production_batch)

        self.invalidate_recordset()
        finish_moves = self.move_finished_ids.filtered(
            lambda m: m.product_id == self.product_id and m.state not in ('done', 'cancel')
        )
        # Store push links inherited from sibling orders of the production
        # group (the core backfills them when recomputing the finished
        # moves, see _get_move_finished_values) point at a picking quantity
        # frozen at another order's receipt: they can never carry this
        # order's goods. Drop them so this receipt runs its own push and
        # opens its own picking instead of the push being silently skipped
        # (_skip_push) and the goods stranded without a transfer.
        for move in finish_moves:
            inherited = move.move_dest_ids.filtered(
                lambda dest: dest._mes_is_mo_store_push()
            )
            if inherited:
                move.move_dest_ids = [
                    Command.unlink(dest.id) for dest in inherited
                ]
        remaining = sum(finish_moves.mapped('product_uom_qty'))
        if remaining <= 0.0:
            raise UserError(_('Manufacturing Order %s has no remaining finished quantity to receive.', self.name))
        if self.product_uom_id.compare(qty_to_post, remaining) > 0:
            raise UserError(_(
                'Receipt quantity (%(qty)s) exceeds remaining MO quantity (%(rem)s).',
                qty=qty_to_post,
                rem=remaining,
            ))

        will_complete_mo = self.product_uom_id.compare(
            self.qty_produced + qty_to_post, self.product_qty
        ) >= 0
        if will_complete_mo:
            self._check_mes_no_block_nodes_complete()

        before_store_moves = self.move_finished_ids.mapped('move_dest_ids')

        # 1) Components are consumed once, when the MO is completed (step 5).
        #    Splitting the raw moves to post a proportional share per receipt
        #    adds a new done row per component on each round (duplicated
        #    Components tab) and breaks the per-move supply / issued-set stats.

        # 2) Partial finished goods posting
        if lots:
            self.lot_producing_ids = [Command.set(lots.ids)]
        if tracking == 'serial':
            move = finish_moves[0]
            move.move_line_ids.unlink()
            for lot in lots:
                self.env['stock.move.line'].create({
                    'move_id': move.id,
                    'product_id': move.product_id.id,
                    'product_uom_id': move.product_uom.id,
                    'location_id': move.location_id.id,
                    'location_dest_id': move.location_dest_id.id,
                    'lot_id': lot.id,
                    'quantity': 1.0,
                    'picked': True,
                    'company_id': self.company_id.id,
                })
            move.picked = True
            target_finish_moves = move
        else:
            for move in finish_moves:
                share_qty = self.product_uom_id.round(
                    qty_to_post * move.product_uom_qty / (remaining or 1.0),
                    rounding_method='HALF-UP',
                )
                share_qty = min(share_qty, move.product_uom_qty)
                if share_qty <= 0.0:
                    continue
                if lots:
                    move.lot_ids = [Command.set(lots.ids)]
                move.quantity = share_qty
                move.picked = True
                if lots:
                    lines_without_lot = move.move_line_ids.filtered(
                        lambda ml: not ml.lot_id and not ml.lot_name
                    )
                    if lines_without_lot:
                        lines_without_lot.lot_id = lots[0].id
            target_finish_moves = finish_moves

        # Price the receipt before it is posted: the finished move's value is
        # frozen when it is marked done, and no component move is consumed at
        # this point (standard-cost products get their standard price here).
        self.with_company(self.company_id)._cal_price(self.env['stock.move'])

        target_finish_moves.with_context(
            skip_mo_check=True,
            mes_isolate_store_push=True,
        )._action_done(cancel_backorder=False)
        self.invalidate_recordset()

        if self.state != 'done':
            self.qty_producing = min(self.product_qty, self.qty_produced)

        # 3) Collect the newly pushed independent Store Finished Product picking(s)
        new_store_moves = (
            self.move_finished_ids.mapped('move_dest_ids') - before_store_moves
        ).filtered(
            lambda m: m.state != 'cancel'
            and m.picking_id
            and m.picking_id.state not in ('done', 'cancel')
        )
        new_pickings = new_store_moves.mapped('picking_id')

        # 4) Mark units / package as synced; serial units also record the ERP lot
        # they were received under (used by cross-order lot-checked claiming)
        if units:
            units.write({'synced_to_erp': True})
            if unit_lot_map:
                lot_units_map = {}
                for unit in units:
                    lot = unit_lot_map.get(unit.id)
                    if lot:
                        lot_units_map.setdefault(lot, self.env['mes.unit'])
                        lot_units_map[lot] |= unit
                for lot, lot_units in lot_units_map.items():
                    lot_units.write({'erp_lot_id': lot.id})
        if package_id:
            (package_id | package_id.child_ids).write({'synced_to_erp': True})

        # 5) Auto-complete MO when total produced reaches planned qty: consume
        #    the whole component demand on the existing rows, then close.
        if will_complete_mo and self.state != 'done':
            self.qty_producing = self.qty_produced
            open_raw_moves = self.move_raw_ids.filtered(
                lambda m: m.state not in ('done', 'cancel')
            )
            for move in open_raw_moves:
                move.quantity = move.product_uom_qty
                move.picked = True
            self.with_context(skip_backorder=True, skip_consumption=True).button_mark_done()
            self.invalidate_recordset()

        if auto_validate_store and new_pickings:
            for picking in new_pickings:
                for move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                    move.picked = True
                picking.button_validate()
            self.invalidate_recordset()

        return new_pickings
