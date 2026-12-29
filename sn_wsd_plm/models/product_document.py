# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ProductDocument(models.Model):
    _inherit = 'product.document'

    # mrp dropped ``attached_on_mrp`` in 20.0; the ECO flow still separates the
    # documents meant for the bill of materials from the product-only ones.
    def _default_attached_on_mrp(self):
        context = self.env.context
        return "bom" if context.get('eco_bom') or context.get('attached_on_bom') else "hidden"

    attached_on_mrp = fields.Selection(
        selection=[
            ('hidden', "Hidden"),
            ('bom', "Bill of Materials"),
        ],
        required=True,
        string="MRP : Visible at",
        help="Leave hidden if document only accessible on product form.\n"
             "Select Bill of Materials to visualise this document as a product "
             "attachment when this product is in a bill of material.",
        default=lambda self: self._default_attached_on_mrp(),
    )
    origin_attachment_id = fields.Many2one('ir.attachment')
    origin_res_model = fields.Char("Origin Model", related="origin_attachment_id.res_model")
    origin_res_name = fields.Char("Origin Name", related="origin_attachment_id.res_name")
