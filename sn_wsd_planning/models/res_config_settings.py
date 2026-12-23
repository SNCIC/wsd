from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_planning_location_scheme_id = fields.Many2one(
        related='company_id.sn_planning_location_scheme_id',
        readonly=False,
        domain="[('company_id', '=', company_id)]",
    )
