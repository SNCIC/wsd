from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare

# States of a notice that count as sent to the warehouse: a draft notice is
# still on the desk of the sales staff, only these reached the keeper.
SN_NOTICE_SENT_STATES = ('confirmed', 'validated')


class SaleOrderLine(models.Model):
    """Entry points of the notices, in the order details list.

    The sales staff selects the lines to ship in the order details and asks
    for a delivery notice or an internal transfer notice. Both actions open a
    wizard: the notice is not created blind, because the warehouse keeper and
    the quantities are chosen there.
    """

    _inherit = 'sale.order.line'

    # Inverse path of the notice lines: it is what lets Odoo recompute the two
    # fields below whenever a notice line, or the state of its notice, changes.
    sn_notice_line_ids = fields.One2many(
        comodel_name='sn.delivery.notice.line',
        inverse_name='sale_line_id',
        string='Delivery Notice Lines',
        copy=False,
    )
    sn_notice_qty = fields.Float(
        string='Notified Qty',
        compute='_compute_sn_notice_qty',
        store=True,
        digits='Product Unit',
        help='Quantity of the line carried by the delivery notices already sent '
             'to the warehouse (confirmed or validated notices).',
    )
    sn_notice_pending = fields.Boolean(
        string='Not Sent to Warehouse',
        compute='_compute_sn_notice_pending',
        store=True,
        help='The line still has a delivery to send to the warehouse: one of '
             'its delivery moves is not carried by a notice already sent.',
    )

    @api.depends('sn_notice_line_ids.quantity',
                 'sn_notice_line_ids.notice_state',
                 'sn_notice_line_ids.product_uom_id',
                 'product_uom_id')
    def _compute_sn_notice_qty(self):
        """Sum of the quantities of the notices sent to the warehouse.

        The notice line carries the quantity of a delivery move, in the unit of
        that move: it is converted to the unit of the order line so the column
        is read and summed in the unit of the order.
        """
        for line in self:
            quantity = 0.0
            for notice_line in line.sn_notice_line_ids.sudo():
                if notice_line.notice_state not in SN_NOTICE_SENT_STATES:
                    continue
                target_uom = line.product_uom_id or notice_line.product_uom_id
                quantity += notice_line.product_uom_id._compute_quantity(
                    notice_line.quantity, target_uom)
            line.sn_notice_qty = quantity

    @api.depends('state', 'product_uom_qty', 'qty_delivered', 'is_storable',
                 'move_ids.state', 'move_ids.product_uom_qty',
                 'move_ids.picking_id', 'order_id.sn_closed',
                 'sn_notice_line_ids.notice_state', 'sn_notice_line_ids.move_id',
                 'sn_notice_line_ids.quantity')
    def _compute_sn_notice_pending(self):
        """A line is pending while a delivery is not on a notice already sent.

        The rule is the one of the notice wizard: a delivery move carried by a
        sent notice cannot be noticed twice. A short validation leaves the rest
        of the demand on a backorder move, which is not carried yet, so the line
        goes back to the filter with the quantity still to send. A line whose
        delivery moves were all cancelled (the backorder delivery was cancelled
        while out of stock, for instance) still has a quantity to deliver: it
        stays pending so the notice wizard can rebuild its delivery move.
        """
        for line in self:
            if (line.state != 'sale' or not line.is_storable
                    or line.order_id.sn_closed):
                line.sn_notice_pending = False
                continue
            claimed = line.sn_notice_line_ids.sudo().filtered(
                lambda notice_line:
                notice_line.notice_state in SN_NOTICE_SENT_STATES
                and notice_line.quantity > 0).move_id
            open_moves = line.sudo()._sn_get_delivery_moves()
            if open_moves:
                pending = bool(open_moves - claimed)
            else:
                rounding = line.product_uom_id.rounding or 0.01
                pending = float_compare(
                    line.qty_to_deliver, 0.0,
                    precision_rounding=rounding) > 0
            line.sn_notice_pending = pending

    def _sn_get_delivery_moves(self):
        """Delivery moves of the line still to ship."""
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel')
            and move.product_id
            and move.picking_id.picking_type_id.code == 'outgoing'
        ).sorted(lambda move: (move.picking_id.id, move.sequence, move.id))

    def _sn_ensure_delivery_moves(self):
        """Rebuild the delivery moves of the quantities left to deliver.

        A confirmed order line keeps its demand when its delivery moves are
        cancelled (the backorder delivery of short stock was cancelled, for
        instance), but Odoo does not create a replacement move. Without one the
        notice wizard has nothing to ship: the sale procurement rule is launched
        again for the remaining quantity so the line can be noticed and shipped
        once the stock is available.
        """
        if self.env.context.get('skip_procurement'):
            return self.browse()
        missing = self.browse()
        for line in self:
            if (line.state != 'sale' or line.display_type
                    or not line.product_id or not line.is_storable
                    or line.order_id.locked or line.order_id.sn_closed):
                continue
            rounding = line.product_uom_id.rounding or 0.01
            if float_compare(line.qty_to_deliver, 0.0,
                             precision_rounding=rounding) <= 0:
                continue
            if line.sudo()._sn_get_delivery_moves():
                continue
            if line.move_ids.filtered(
                    lambda move: move.state not in ('done', 'cancel')):
                continue
            missing |= line
        if missing:
            missing._action_launch_stock_rule()
            missing.invalidate_recordset(['move_ids', 'qty_delivered',
                                          'qty_to_deliver'])
            self.env.add_to_compute(
                missing._fields['sn_notice_pending'], missing)
            missing.flush_recordset(['sn_notice_pending'])
        return missing

    def action_sn_create_delivery_notice(self):
        """Open the wizard creating a delivery notice from the selection."""
        if not self:
            raise UserError(_('Select at least one order line first.'))
        closed = self.order_id.filtered('sn_closed')
        if closed:
            raise UserError(_(
                'The order %(order)s is closed: no delivery notice can be '
                'created.',
                order=closed[:1].name,
            ))
        self._sn_ensure_delivery_moves()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Create Delivery Notice'),
            'res_model': 'sn.delivery.notice.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_sale_line_ids': self.ids},
        }

    def action_sn_create_transfer_notice(self):
        """Open the wizard creating an internal transfer notice."""
        if not self:
            raise UserError(_('Select at least one order line first.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Create Transfer Notice'),
            'res_model': 'sn.transfer.notice.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_sale_line_ids': self.ids},
        }
