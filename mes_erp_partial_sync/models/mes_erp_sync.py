# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Partial ERP posting on a single MO with dynamic store picking merge/split.

Extends ``mes.erp.sync.batch`` (from ``mes_core``) without touching it: for
lot- and non-tracked finished products, each sync batch posts its quantity
directly on the open MO (proportional raw consumption + partial finished
move posting through ``_action_done(cancel_backorder=False)``), so no
backorder MO is ever created. The 3-step push rule then generates the Store
Finished Product transfer for the posted quantity:

* when a pending store transfer exists (and is not being scanned by a PDA),
  its lot is reused and the new quantity is accumulated on that transfer;
* once the warehouse validates the transfer, the next batch automatically
  opens a fresh transfer with a new lot from the ``mes.finished.lot``
  sequence;
* a manually entered lot name always forces a fresh transfer.

Serial-tracked products (and batches without completed quantity) fall back
to the original ``mes_core`` behaviour.
"""

import logging

from odoo import Command, _, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class MesErpSyncBatch(models.Model):
    _inherit = 'mes.erp.sync.batch'

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def action_sync_to_erp(self):
        """Route lot/none-tracked batches to the partial posting flow.

        Serial-tracked products, scrap-only batches and already synced
        batches keep the ``mes_core`` behaviour (delegated to super).
        """
        partial_batches = self.filtered(lambda batch: batch._mes_use_partial_store_sync())
        for batch in partial_batches:
            batch._mes_sync_partial_batch()
        other_batches = self - partial_batches
        if other_batches:
            super(MesErpSyncBatch, other_batches).action_sync_to_erp()

    def _mes_use_partial_store_sync(self):
        """True when this batch must be handled by the partial posting flow."""
        self.ensure_one()
        if self.state == 'synced':
            return False
        if not self.mo_id:
            return False
        if self.mo_id.product_id.tracking not in ('lot', 'none'):
            return False
        return self.qty_done > 0.0

    def _mes_sync_partial_batch(self):
        """Post one MES sync batch as a partial round on its manufacturing order."""
        self.ensure_one()
        if not self.unit_ids and not self.work_report_ids \
                and self.qty_done <= 0 and self.qty_scrapped <= 0:
            self.action_collect_units()
        if self.qty_done <= 0 and self.qty_scrapped <= 0:
            raise UserError(_('Sync batch %s has no completed or scrapped units to post.', self.name))

        mo = self.mo_id
        if mo.state == 'cancel':
            raise UserError(_('Manufacturing Order %s is cancelled.', mo.name))
        if mo.state == 'done':
            raise UserError(_('Manufacturing Order %s is already done.', mo.name))
        if mo.state == 'draft':
            mo.action_confirm()

        if self.sync_mode == 'complete_mo' or (mo.qty_producing + self.qty_done) >= mo.product_qty:
            mo._check_mes_no_block_nodes_complete()

        lot, target_store_picking = self._resolve_lot_and_target_store_picking(mo)
        self._post_partial_moves_to_mo(
            mo, self.qty_done, lot=lot, target_store_picking=target_store_picking)
        mo.invalidate_recordset()

        if self.sync_mode == 'complete_mo':
            # Everything left to post was posted above; button_mark_done only
            # finalizes the MO (state, dates) without re-consuming anything.
            if mo.state != 'done':
                # never let _set_quantities() recompute a (qty_producing -
                # qty_produced) delta on partially posted moves
                mo.qty_producing = mo.qty_produced
            mo.with_context(skip_backorder=True, skip_consumption=True).button_mark_done()
            mo.invalidate_recordset()
            if self.auto_validate_store:
                for picking in mo._get_mes_pending_store_pickings():
                    for move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                        move.picked = True
                    picking.button_validate()
                mo.invalidate_recordset()

        self.unit_ids.write({'synced_to_erp': True})
        self.work_report_ids.write({'synced_to_erp': True})
        self.write({
            'state': 'synced',
            'synced_at': fields.Datetime.now(),
            'error_message': False,
        })

    # ------------------------------------------------------------------
    # Lot and target store picking resolution
    # ------------------------------------------------------------------

    def _resolve_lot_and_target_store_picking(self, mo):
        """Resolve the finished lot and the store picking to accumulate into.

        The target picking is the latest pending Store Finished Product
        picking of the MO that is not locked by a PDA scan (no active move
        flagged ``picked``). Lot decision:

        * a manually filled ``lot_name`` wins; when it differs from the lot
          already on the target picking, the picking is not reused and a
          fresh one is opened for the new lot;
        * otherwise the target picking's existing lot is reused so that
          consecutive batches accumulate under the same lot;
        * otherwise a new lot code is generated from the ``mes.finished.lot``
          sequence (fallback: the batch reference) and the stock.lot is
          fetched or created.

        :return: (stock.lot record or empty record, stock.picking recordset)
        """
        self.ensure_one()
        pending = mo._get_mes_pending_store_pickings()
        candidates = self.env['stock.picking']
        for picking in pending:
            active_moves = picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
            if any(move.picked for move in active_moves):
                # PDA barcode lock: never accumulate on a picking being scanned
                continue
            candidates += picking
        target_picking = candidates.sorted(key=lambda p: p.id, reverse=True)[:1]

        target_lot = self.env['stock.lot']
        if target_picking:
            lot_lines = target_picking.move_ids.filtered(
                lambda m: m.product_id == mo.product_id
            ).move_line_ids.filtered(lambda ml: ml.lot_id).sorted(key=lambda ml: ml.id)
            if lot_lines:
                target_lot = lot_lines[0].lot_id

        lot = self.env['stock.lot']
        manual_lot_name = (self.lot_name or '').strip()
        if mo.product_id.tracking == 'lot':
            if manual_lot_name:
                lot = self._mes_get_or_create_lot(mo, manual_lot_name)
                if target_picking and target_lot and target_lot != lot:
                    # explicit lot change: keep the pending picking untouched
                    # and open a new one for this lot
                    target_picking = self.env['stock.picking']
            elif target_lot:
                lot = target_lot
            else:
                lot_code = self.env['ir.sequence'].next_by_code('mes.finished.lot') or self.name
                lot = self._mes_get_or_create_lot(mo, lot_code)
            self.write({'lot_id': lot.id, 'lot_name': lot.name})
            if self.work_report_ids:
                self.work_report_ids.write({'lot_id': lot.id})
        return lot, target_picking

    def _mes_get_or_create_lot(self, mo, lot_code):
        """Fetch or create the stock.lot of ``lot_code`` for the MO product."""
        self.ensure_one()
        StockLot = self.env['stock.lot']
        lot = StockLot.search([
            ('name', '=', lot_code),
            ('product_id', '=', mo.product_id.id),
            ('company_id', '=', mo.company_id.id),
        ], limit=1)
        if not lot:
            lot = StockLot.create({
                'name': lot_code,
                'product_id': mo.product_id.id,
                'company_id': mo.company_id.id,
            })
        return lot

    # ------------------------------------------------------------------
    # Partial posting
    # ------------------------------------------------------------------

    def _post_partial_moves_to_mo(self, mo, qty_to_post, lot=False, target_store_picking=False):
        """Post one partial production round on the MO itself, no backorder MO.

        * open raw moves are consumed proportionally to ``qty_to_post``
          (``_action_done(cancel_backorder=False)`` splits the remainder back
          onto the same MO) and ``_cal_price`` runs on the consumed moves;
        * the open finished move of the main product is posted for
          ``qty_to_post`` with ``lot``, the produced move lines are linked to
          the consumed ones through ``consume_line_ids``;
        * the store move pushed by the 3-step rule for the posted quantity is
          merged into ``target_store_picking`` when one is given (demand
          accumulated, lot move lines moved over, redundant empty picking
          removed); without a target the pushed move keeps its own new
          picking.

        :return: the finished stock.move records posted by this round
        """
        self.ensure_one()
        mo.invalidate_recordset()
        finish_moves = mo.move_finished_ids.filtered(
            lambda m: m.product_id == mo.product_id and m.state not in ('done', 'cancel'))
        remaining = sum(finish_moves.mapped('product_uom_qty'))
        if remaining <= 0.0 or qty_to_post <= 0.0:
            return self.env['stock.move']
        qty_to_post = min(qty_to_post, remaining)
        before_store_moves = mo.move_finished_ids.mapped('move_dest_ids')

        # 1) proportional raw consumption on the same MO (no backorder MO)
        open_raw_moves = mo.move_raw_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
        for move in open_raw_moves:
            round_qty = move.product_uom.round(qty_to_post * move.unit_factor)
            round_qty = min(round_qty, move.product_uom_qty)
            if round_qty <= 0.0:
                continue
            move.quantity = round_qty
            move.picked = True
        done_raw_moves = self.env['stock.move']
        if open_raw_moves:
            done_raw_moves = open_raw_moves.with_context(
                skip_mo_check=True,
            )._action_done(cancel_backorder=False).exists()
            mo.invalidate_recordset()
        if done_raw_moves:
            mo.with_company(mo.company_id)._cal_price(done_raw_moves)

        # 2) partial finished goods posting
        if lot:
            mo.lot_producing_ids = [Command.set([lot.id])]
        for move in finish_moves:
            share_qty = mo.product_uom_id.round(
                qty_to_post * move.product_uom_qty / (remaining or 1.0),
                rounding_method='HALF-UP')
            share_qty = min(share_qty, move.product_uom_qty)
            if share_qty <= 0.0:
                continue
            if lot:
                move.lot_ids = [Command.set([lot.id])]
            move.quantity = share_qty
            move.picked = True
            if lot:
                lines_without_lot = move.move_line_ids.filtered(
                    lambda ml: not ml.lot_id and not ml.lot_name)
                if lines_without_lot:
                    lines_without_lot.lot_id = lot.id
        posted_finish_moves = self.env['stock.move']
        if finish_moves:
            posted_finish_moves = finish_moves.with_context(
                skip_mo_check=True, mes_isolate_store_push=True,
            )._action_done(cancel_backorder=False).exists()
            mo.invalidate_recordset()

        # traceability: produced move lines consume this round's raw move lines
        round_raw_lines = done_raw_moves.mapped('move_line_ids')
        if posted_finish_moves and round_raw_lines:
            posted_finish_moves.move_line_ids.write({
                'consume_line_ids': [Command.set(round_raw_lines.ids)],
            })

        # keep the producing quantity readable (never write it on a closed MO:
        # mrp would force that quantity onto every done finished move)
        if mo.state != 'done':
            mo.qty_producing = min(mo.product_qty, mo.qty_produced)

        # 3) merge the push-created store moves into the target picking
        new_store_moves = (mo.move_finished_ids.mapped('move_dest_ids') - before_store_moves).filtered(
            lambda m: m.state != 'cancel' and m.picking_id
            and m.picking_id.state not in ('done', 'cancel'))
        if new_store_moves:
            self._mes_merge_store_moves(new_store_moves, target_store_picking)
        return posted_finish_moves

    def _mes_merge_store_moves(self, new_store_moves, target_store_picking):
        """Fold the store moves pushed by this round into the target picking.

        Under the ``mes_isolate_store_push`` flag the push rule created them
        in their own fresh picking instead of the native merge into the oldest
        open picking. When a target picking is resolved, every pushed move is
        folded into its matching open line on the target (demand accumulated,
        lot move lines moved over) and the redundant empty picking is
        cancelled and unlinked. Without a target, the pushed moves are
        consolidated into the first new picking, which becomes the new Store
        Finished Product picking of the MO (e.g. for a lot switch).
        """
        self.ensure_one()
        if target_store_picking:
            target = target_store_picking
        else:
            target = new_store_moves.mapped('picking_id').sorted(key=lambda p: p.id)[:1]
        moves_to_fold = new_store_moves.filtered(lambda m: m.picking_id != target)
        empty_pickings = moves_to_fold.mapped('picking_id') - target
        for push_move in moves_to_fold:
            push_qty = push_move.product_uom_qty
            push_lines = push_move.move_line_ids
            target_moves = target.move_ids.filtered(
                lambda m: m.state not in ('done', 'cancel')
                and m.product_id == push_move.product_id)
            if not target_moves:
                # no compatible line on the target yet: move the pushed line over
                push_move.picking_id = target.id
                if push_lines:
                    push_lines.write({'picking_id': target.id})
                continue
            target_move = target_moves[0]
            if push_lines:
                push_lines.write({'move_id': target_move.id, 'picking_id': target.id})
            target_move.with_context(do_not_unreserve=True).product_uom_qty = (
                target_move.product_uom_qty + push_qty)
            push_move._clean_merged()
            push_move.with_context(skip_mo_check=True)._action_cancel()
            push_move.sudo().unlink()
        for picking in empty_pickings:
            picking.invalidate_recordset()
            if picking.state not in ('done', 'cancel') and not picking.move_ids:
                picking.unlink()
