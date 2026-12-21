from odoo import api, fields, models
from odoo.fields import Command


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_planning_included_location_ids = fields.Many2many(
        comodel_name='stock.location',
        string='Planning Included Locations',
        domain="[('usage', 'in', ('internal', 'view')), "
               "('company_id', 'in', [company_id, False])]",
        help='Only stock of the selected locations and of all their sub-locations '
             'participates in replenishment calculations. Leave empty to include '
             'all planning locations.',
    )

    @api.model
    def get_values(self):
        res = super().get_values()
        company = self.env.company
        res['sn_planning_included_location_ids'] = [
            Command.set(company.sn_planning_included_location_ids.ids)]
        return res

    def set_values(self):
        super().set_values()
        company = self.company_id or self.env.company
        company.sudo().sn_planning_included_location_ids = [
            Command.set(self.sn_planning_included_location_ids.ids)]
