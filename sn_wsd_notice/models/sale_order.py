from odoo import _, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    """Entry point of the delivery notice from the sale order form.

    The button of the header hands the whole order to the wizard: the order
    lines whose delivery is still waiting to be notified are preselected, so
    the sales staff only checks the quantities and creates the notice.
    """

    _inherit = 'sale.order'

    def _sn_check_close_order(self):
        """Refuse to close an order that still has an open delivery notice."""
        self.ensure_one()
        notices = self.env['sn.delivery.notice'].sudo().search([
            ('line_ids.sale_order_id', '=', self.id),
            ('state', 'in', ('draft', 'confirmed')),
        ])
        if notices:
            raise UserError(_(
                'Cancel the open delivery notices of %(order)s before closing '
                'it: %(notices)s.',
                order=self.name,
                notices=', '.join(notices.mapped('name')),
            ))

    def action_sn_create_delivery_notice(self):
        """Open the delivery notice wizard on the pending order lines."""
        self.ensure_one()
        if self.sn_closed:
            raise UserError(_(
                'The order %(order)s is closed: no delivery notice can be '
                'created.',
                order=self.name,
            ))
        self.order_line._sn_ensure_delivery_moves()
        sale_lines = self.order_line.filtered(
            lambda line: line.sn_notice_pending)
        if not sale_lines:
            raise UserError(_(
                'The order %(order)s has no delivery left to notify.',
                order=self.name,
            ))
        return sale_lines.action_sn_create_delivery_notice()
