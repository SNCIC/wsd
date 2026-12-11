from odoo import _, api, fields, models
from odoo.exceptions import UserError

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

    @api.depends('state', 'move_ids.state', 'move_ids.product_uom_qty',
                 'move_ids.picking_id',
                 'sn_notice_line_ids.notice_state', 'sn_notice_line_ids.move_id')
    def _compute_sn_notice_pending(self):
        """A line is pending while a delivery is not on a notice already sent.

        The rule is the one of the notice wizard: a delivery move carried by a
        sent notice cannot be noticed twice. A short validation leaves the rest
        of the demand on a backorder move, which is not carried yet, so the line
        goes back to the filter with the quantity still to send.
        """
        for line in self:
            claimed = line.sn_notice_line_ids.sudo().filtered(
                lambda notice_line:
                notice_line.notice_state in SN_NOTICE_SENT_STATES).move_id
            moves = line.sudo()._sn_get_delivery_moves() - claimed
            line.sn_notice_pending = bool(line.state == 'sale' and moves)

    def _sn_get_delivery_moves(self):
        """Delivery moves of the line still to ship."""
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel')
            and move.product_id
            and move.picking_id.picking_type_id.code == 'outgoing'
        ).sorted(lambda move: (move.picking_id.id, move.sequence, move.id))

    def action_sn_create_delivery_notice(self):
        """Open the wizard creating a delivery notice from the selection."""
        if not self:
            raise UserError(_('Select at least one order line first.'))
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
