from odoo import _, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    """Entry point of the delivery notice from the sale order form.

    The button of the header hands the whole order to the wizard: the order
    lines whose delivery is still waiting to be notified are preselected, so
    the sales staff only checks the quantities and creates the notice.
    """

    _inherit = 'sale.order'

    def action_sn_create_delivery_notice(self):
        """Open the delivery notice wizard on the pending order lines."""
        self.ensure_one()
        self.order_line._sn_ensure_delivery_moves()
        sale_lines = self.order_line.filtered(
            lambda line: line.sn_notice_pending)
        if not sale_lines:
            raise UserError(_(
                'The order %(order)s has no delivery left to notify.',
                order=self.name,
            ))
        return sale_lines.action_sn_create_delivery_notice()
