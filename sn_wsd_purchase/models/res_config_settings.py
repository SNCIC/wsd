from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_replenishment_purchase_request = fields.Boolean(
        related='company_id.sn_replenishment_purchase_request',
        readonly=False,
    )
    sn_purchase_request_approver_id = fields.Many2one(
        'res.users',
        string='Purchase Request Approver',
        related='company_id.sn_purchase_request_approver_id',
        readonly=False,
    )
