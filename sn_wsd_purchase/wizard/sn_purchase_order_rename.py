from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class SnPurchaseOrderRename(models.TransientModel):
    """Change the order reference of a confirmed purchase order.

    The RFQ reference is edited directly on the form; this wizard exists for
    the confirmed orders, where the number is otherwise frozen: the change is
    available to purchase users and leaves a tracking entry in the chatter.
    """

    _name = 'sn.purchase.order.rename'
    _description = 'Change Purchase Order Number'

    order_id = fields.Many2one(
        comodel_name='purchase.order',
        string='Purchase Order',
        required=True,
        ondelete='cascade',
        readonly=True,
    )
    current_name = fields.Char(
        string='Current Number',
        related='order_id.name',
        readonly=True,
    )
    new_name = fields.Char(string='New Number', required=True)
    update_references = fields.Boolean(
        string='Update Related Documents',
        help="Rewrite the source reference of the receipts and vendor bills "
             "created from the order. Printed documents and the chatter keep "
             "the previous number.",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        order_id = res.get('order_id') or self.env.context.get('default_order_id')
        if order_id and 'new_name' in fields_list:
            order = self.env['purchase.order'].browse(order_id)
            res['new_name'] = order.name
        return res

    def action_apply(self):
        self.ensure_one()
        if (not self.env.user.has_group('purchase.group_purchase_user')
                and not self.env.user.has_group('purchase.group_purchase_manager')):
            raise AccessError(_(
                "Only purchase users can change an order number."))
        order = self.order_id
        new_name = (self.new_name or '').strip()
        if not new_name:
            raise ValidationError(_("The new number cannot be empty."))
        old_name = order.name
        if new_name != old_name:
            order.write({'name': new_name})
            if self.update_references:
                order._sn_update_number_references(old_name)
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'purchase.order',
            'res_id': order.id,
            'view_mode': 'form',
            'target': 'current',
        }
