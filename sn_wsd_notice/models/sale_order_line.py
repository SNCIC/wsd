from odoo import _, models
from odoo.exceptions import UserError


class SaleOrderLine(models.Model):
    """Entry points of the notices, in the order details list.

    The sales staff selects the lines to ship in the order details and asks
    for a delivery notice or an internal transfer notice. Both actions open a
    wizard: the notice is not created blind, because the warehouse keeper and
    the quantities are chosen there.
    """

    _inherit = 'sale.order.line'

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
