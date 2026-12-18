from odoo import api, fields, models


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
