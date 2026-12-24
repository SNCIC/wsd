from odoo import _, models
from odoo.exceptions import UserError

# Context flag set by the delivery notice validation while it validates the
# transfers of the notice. Only that path may validate a sale delivery.
NOTICE_VALIDATION_CONTEXT = 'sn_notice_validation'


class StockPicking(models.Model):
    """A sale delivery is validated from its delivery notice only."""

    _inherit = 'stock.picking'

    def _sn_is_sale_delivery(self):
        """Whether the transfer ships goods of a sale order to the customer."""
        self.ensure_one()
        if self.picking_type_code != 'outgoing':
            return False
        sale = self.sale_id if 'sale_id' in self._fields else False
        return bool(sale or self.move_ids.filtered(
            lambda move: move.sale_line_id))

    def button_validate(self):
        """Refuse a sale delivery validated outside its delivery notice.

        The business rule is that every sale outbound is validated from the
        delivery notice sent by the sales staff: the notice drives the
        quantities, validates the transfers and closes the notice. Validating
        the delivery picking directly in Inventory would ship without a notice
        and leave the two documents apart. Only the notice validation passes
        ``sn_notice_validation``; other outgoing transfers (other deliveries,
        replenishments) are left untouched.
        """
        if not self.env.context.get(NOTICE_VALIDATION_CONTEXT):
            blocked = self.filtered(
                lambda picking: picking.state not in ('done', 'cancel')
                and picking._sn_is_sale_delivery())
            if blocked:
                raise UserError(_(
                    "The delivery %(picking)s cannot be validated directly: a "
                    "sale delivery is validated from its delivery notice. Ask "
                    "the sales staff to send the delivery notice first.",
                    picking=", ".join(blocked.mapped('name')),
                ))
        return super().button_validate()
