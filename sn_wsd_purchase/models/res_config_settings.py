from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_replenishment_purchase_request = fields.Boolean(
        related='company_id.sn_replenishment_purchase_request',
        readonly=False,
    )
