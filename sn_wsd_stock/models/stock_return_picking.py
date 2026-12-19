from odoo import Command, _, api, models
from odoo.exceptions import UserError


class StockReturnPicking(models.TransientModel):
    _inherit = 'stock.return.picking'

    @api.depends('picking_id')
    def _compute_moves_locations(self):
        """List the returnable moves, the other operations included.

        The standard computation skips every move ending on an ``inventory``
        usage location, which also drops the other deliveries: their goods
        leave for the virtual location of their other operation type. Their
        moves stay returnable, while the inventory adjustments and the scraps
        are kept out as in the standard flow.
        """
        for wizard in self:
            if not wizard.picking_id:
                wizard.product_return_moves = [Command.clear()]
                continue
            product_return_moves = [Command.clear()]
            if not wizard.picking_id._can_return():
                raise UserError(_("You may only return Done pickings."))
            line_fields = list(
                self.env['stock.return.picking.line']._fields)
            product_return_moves_data_tmpl = (
                self.env['stock.return.picking.line'].default_get(line_fields))
            for move in wizard.picking_id.move_ids:
                if move.state == 'cancel':
                    continue
                if (move.location_dest_usage == 'inventory'
                        and not move._sn_is_returnable_other_operation_move()):
                    continue
                product_return_moves_data = dict(
                    product_return_moves_data_tmpl)
                product_return_moves_data.update(
                    wizard._prepare_stock_return_picking_line_vals_from_move(
                        move))
                product_return_moves.append(Command.create(
                    product_return_moves_data))
            wizard.product_return_moves = product_return_moves

    def action_create_returns_all(self):
        """Fill every listed move with its remaining returnable quantity."""
        self.ensure_one()
        for return_move in self.product_return_moves:
            stock_move = return_move.move_id
            if not stock_move or stock_move.state == 'cancel':
                continue
            if (stock_move.location_dest_usage == 'inventory'
                    and not stock_move._sn_is_returnable_other_operation_move()):
                continue
            quantity = stock_move.quantity
            for move in stock_move.move_dest_ids:
                if (not move.origin_returned_move_id
                        or move.origin_returned_move_id != stock_move):
                    continue
                quantity -= move.quantity
            quantity = stock_move.product_uom.round(quantity)
            return_move.quantity = quantity
        return self.action_create_returns()

    def _prepare_picking_default_values_based_on(self, picking):
        """Send received goods back to the vendor through a single operation.

        The default return operation of a receipt is the delivery operation,
        which requires an existing lot. With a multi-step reception the goods
        returned from the receipt, the quality control transfer or the storage
        transfer all go through the dedicated vendor return operation instead,
        from the location holding the goods to the vendor. That operation does
        not require a lot, so the goods not stored yet are returned as is,
        while the goods already stored keep their batch from the reservation.
        """
        values = super()._prepare_picking_default_values_based_on(picking)
        return_type = picking._get_unstored_return_picking_type()
        if return_type:
            values.update({
                'picking_type_id': return_type.id,
                'location_dest_id': picking._get_vendor_return_location().id,
            })
        return values
