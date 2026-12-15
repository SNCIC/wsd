from collections import defaultdict

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    sn_reversal_source_id = fields.Many2one(
        'stock.picking', string='Original Transfer', readonly=True, copy=False,
        check_company=True, index='btree_not_null', ondelete='restrict',
    )
    sn_reversal_history_ids = fields.One2many(
        'stock.picking', 'sn_reversal_source_id', string='Reversal History', readonly=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get('sn_reversal_source_id') for vals in vals_list) or self.env.context.get('default_sn_reversal_source_id'):
            raise AccessError(_('Reversal history is managed by the system.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'sn_reversal_source_id', 'sn_reversal_history_ids'} & vals.keys():
            raise AccessError(_('Reversal history is managed by the system.'))
        if {'picking_type_id', 'name', 'company_id'} & vals.keys():
            for picking in self.filtered('sn_reversal_history_ids'):
                if any((picking[key].id if key != 'name' else picking[key]) != vals[key]
                       for key in ('picking_type_id', 'name', 'company_id') if key in vals):
                    raise UserError(_('The number, operation type and company of a reopened transfer must be kept.'))
        return super().write(vals)

    def action_sn_open_reverse_validation(self):
        self.ensure_one()
        self._sn_check_reverse_validation()
        return {
            'name': _('Reverse Validation'),
            'type': 'ir.actions.act_window',
            'res_model': 'sn.stock.reverse.validation',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_picking_id': self.id},
        }

    def _can_return(self):
        return not self.sn_reversal_source_id and super()._can_return()

    def _sn_check_reverse_validation(self):
        self.ensure_one()
        if not self.env.user.has_group('stock.group_stock_manager'):
            raise AccessError(_('Only inventory administrators can reverse validation.'))
        self.check_access('write')
        if self.state != 'done' or not self._sn_get_other_operation_kind() or self.return_id:
            raise UserError(_('Only completed other receipts and deliveries can be reopened.'))
        moves = self.move_ids.filtered(lambda move: move.state == 'done')
        related = moves.move_orig_ids | moves.move_dest_ids | moves.returned_move_ids
        if (related.filtered(lambda move: move.state != 'cancel')
                or self.return_ids.filtered(lambda picking: picking.state != 'cancel')
                or self.backorder_id or self.backorder_ids.filtered(lambda picking: picking.state != 'cancel')):
            raise UserError(_('Resolve linked transfers, returns or backorders before reversing validation.'))
        if not moves.move_line_ids or any(move.is_inventory or move.scrap_id for move in moves):
            raise UserError(_('This transfer has no supported completed stock movements to reverse.'))
        return moves

    def _sn_check_reverse_stock(self, lines):
        required = defaultdict(float)
        for line in lines:
            if line.product_id.is_storable and not line.location_dest_id.should_bypass_reservation():
                key = (line.product_id, line.location_dest_id, line.lot_id, line.result_package_id, line.owner_id)
                required[key] += line.quantity_product_uom
        quants = self.env['stock.quant'].sudo()
        for (product, location, lot, package, owner), quantity in required.items():
            matching = quants.search([
                ('product_id', '=', product.id), ('location_id', '=', location.id),
                ('lot_id', '=', lot.id), ('package_id', '=', package.id), ('owner_id', '=', owner.id),
            ], order='id')
            matching.lock_for_update(allow_referencing=True)
            matching.invalidate_recordset(['quantity', 'reserved_quantity'])
            available = sum(quant.quantity - quant.reserved_quantity for quant in matching)
            if product.uom_id.compare(available, quantity) < 0:
                raise UserError(_('Insufficient unreserved stock for %(product)s at %(location)s.',
                                  product=product.display_name, location=location.display_name))

    def _sn_make_reversal_transfer(self, reverse=False, history=None):
        source = self.location_dest_id if reverse else self.location_id
        destination = self.location_id if reverse else self.location_dest_id
        label = _('Reversal of %s', self.name) if reverse else _('Previous validation of %s', self.name)
        vals = {
            'sn_reversal_source_id': self.id,
            'picking_type_id': self.picking_type_id.id,
            'company_id': self.company_id.id,
            'location_id': source.id,
            'location_dest_id': destination.id,
            'partner_id': self.partner_id.id,
            'origin': label,
        }
        if reverse:
            vals['return_id'] = history.id
        return super(StockPicking, self.env['stock.picking']).create(vals)

    def _sn_reversal_lines(self, move, reverse=False):
        return [{
            'product_id': line.product_id.id,
            'product_uom_id': line.product_uom_id.id,
            'quantity': line.quantity,
            'location_id': (line.location_dest_id if reverse else line.location_id).id,
            'location_dest_id': (line.location_id if reverse else line.location_dest_id).id,
            'package_id': (line.result_package_id if reverse else line.package_id).id,
            'result_package_id': (line.package_id if reverse else line.result_package_id).id,
            'lot_id': line.lot_id.id,
            'owner_id': line.owner_id.id,
            'supplier_batch_no': line.supplier_batch_no,
            'picked': reverse,
        } for line in move.move_line_ids if line.product_uom_id.compare(line.quantity, 0) > 0]

    def _sn_copy_reversal_move(self, move, picking, reverse=False):
        line_values = self._sn_reversal_lines(move, reverse=reverse)
        new_move = move.copy({
            'picking_id': picking.id,
            'state': 'draft',
            'picked': False,
            'product_uom_qty': move.quantity,
            'location_id': (move.location_dest_id if reverse else move.location_id).id,
            'location_dest_id': (move.location_id if reverse else move.location_dest_id).id,
            'location_final_id': False,
            'procure_method': 'make_to_stock',
            'rule_id': False,
            'origin_returned_move_id': move.id if reverse else False,
            'move_orig_ids': [],
            'move_dest_ids': [],
            'move_line_ids': [],
            'additional': False,
        })
        self.env['stock.move.line'].with_context(preserve_state=not reverse).create([
            dict(vals, move_id=new_move.id, picking_id=picking.id) for vals in line_values
        ])
        return new_move

    def _sn_sync_reverse_validation(self):
        """Hook for the integration owning the external document."""

    def _sn_reverse_validation(self, reason):
        self.ensure_one()
        self.check_access('write')
        self.lock_for_update(allow_referencing=True)
        moves = self._sn_check_reverse_validation()
        self.move_ids.lock_for_update(allow_referencing=True)
        self.move_line_ids.lock_for_update(allow_referencing=True)
        self._sn_check_reverse_stock(moves.move_line_ids)

        history = self._sn_make_reversal_transfer()
        all_moves = self.move_ids
        lines = self.move_line_ids
        all_moves.picking_id = history
        lines.picking_id = history
        package_history = self.package_history_ids
        history.write({
            'date_done': self.date_done,
            'is_locked': True,
            'package_history_ids': [Command.set(package_history.ids)],
        })
        package_history.write({'picking_ids': [Command.unlink(self.id), Command.link(history.id)]})
        reversal = self._sn_make_reversal_transfer(reverse=True, history=history)
        reverse_moves = self.env['stock.move']
        for move in moves:
            reverse_moves |= self._sn_copy_reversal_move(move, reversal, reverse=True)
        reverse_moves._action_confirm(merge=False, create_proc=False)
        reversal.with_context(skip_backorder=True, cancel_backorder=True).button_validate()
        if reversal.state != 'done':
            raise UserError(_('The reversal transfer could not be completed.'))

        for move in moves:
            self._sn_copy_reversal_move(move, self)
        self.write({
            'date_done': False, 'is_locked': False, 'printed': False,
            'package_history_ids': [Command.clear()],
        })
        self.message_post(body=_('Validation reversed by %(reversal)s. Previous validation: %(history)s. Reason: %(reason)s',
                                 reversal=reversal.name, history=history.name, reason=reason))
        self._sn_sync_reverse_validation()


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _skip_push(self):
        return bool(self.picking_id.sn_reversal_source_id) or super()._skip_push()


class SnStockReverseValidation(models.TransientModel):
    _name = 'sn.stock.reverse.validation'
    _description = 'Reverse Stock Validation'

    picking_id = fields.Many2one('stock.picking', string='Transfer', required=True, readonly=True)
    reason = fields.Text(string='Reason', required=True)

    def action_reverse_validation(self):
        self.ensure_one()
        reason = (self.reason or '').strip()
        if not reason:
            raise UserError(_('Enter a reason for reversing validation.'))
        picking = self.picking_id
        with self.env.cr.savepoint():
            picking._sn_reverse_validation(reason)
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'stock.picking',
            'res_id': picking.id,
            'view_mode': 'form',
            'target': 'current',
        }
