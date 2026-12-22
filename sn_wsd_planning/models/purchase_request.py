from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command


class PurchaseRequestLine(models.Model):
    _inherit = 'purchase.request.line'

    sn_subcontractor_id = fields.Many2one(
        comodel_name='res.partner',
        string='Subcontractor',
        readonly=True,
        copy=False,
    )

    @api.depends('sn_subcontractor_id', 'product_id', 'product_id.seller_ids')
    def _compute_supplier_id(self):
        super()._compute_supplier_id()
        for line in self:
            if line.sn_subcontractor_id:
                line.supplier_id = line.sn_subcontractor_id


class PurchaseRequestAllocation(models.Model):
    _inherit = 'purchase.request.allocation'

    @api.model_create_multi
    def create(self, vals_list):
        allocations = super().create(vals_list)
        for allocation in allocations:
            allocation._sn_link_plan_purchase_order()
        return allocations

    def _sn_link_plan_purchase_order(self):
        """Link the plan orders of a converted request to its purchase order.

        A planning order released to a purchase request only knows the
        request. The conversion of that request into an RFQ/PO creates an
        allocation per request line: the plan orders of the same request and
        material follow the purchase order so their smart buttons and the
        subcontracting manufacturing order lookup find it.
        """
        self.ensure_one()
        request_line = self.purchase_request_line_id
        order = self.purchase_line_id.order_id
        if not request_line or not order:
            return
        plans = self.env['sn.mrp.plan'].sudo().search([
            ('purchase_request_ids', 'in', request_line.request_id.ids),
            ('product_id', '=', request_line.product_id.id),
        ])
        linked = self.env['sn.mrp.plan']
        for plan in plans:
            if plan.release_type not in (
                    'purchase_requisition', 'subcontract_requisition'):
                continue
            if plan.release_type == 'subcontract_requisition':
                subcontractor = plan._get_subcontractor()
                if order.partner_id != subcontractor:
                    continue
            linked |= plan
        if linked:
            linked.sudo().purchase_order_ids = [Command.link(order.id)]


class PurchaseRequestLineMakePurchaseOrder(models.TransientModel):
    _inherit = 'purchase.request.line.make.purchase.order'

    def _sn_check_subcontractor_supplier(self):
        """Keep a subcontracting request line on its subcontractor."""
        self.ensure_one()
        subcontract_lines = self.item_ids.line_id.filtered('sn_subcontractor_id')
        if not subcontract_lines:
            return
        if any(line.sn_subcontractor_id != self.supplier_id
               for line in subcontract_lines):
            raise UserError(_(
                'The supplier of the request for quotation must be the '
                'subcontractor of the selected purchase request lines.'))
        if (self.purchase_order_id
                and self.purchase_order_id.partner_id != self.supplier_id):
            raise UserError(_(
                'Purchase order %(order)s belongs to %(partner)s, not to the '
                'subcontractor %(subcontractor)s.',
                order=self.purchase_order_id.display_name,
                partner=self.purchase_order_id.partner_id.display_name,
                subcontractor=self.supplier_id.display_name))

    def make_purchase_order(self):
        self._sn_check_subcontractor_supplier()
        return super().make_purchase_order()
