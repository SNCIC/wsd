from odoo import api, fields, models
from odoo.fields import Command


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_planning_excluded_location_ids = fields.Many2many(
        comodel_name='stock.location',
        string='Planning Excluded Locations',
        domain="[('usage', 'in', ('internal', 'view')), "
               "('company_id', 'in', [company_id, False])]",
        help='Stock of the selected locations and of all their sub-locations is '
             'excluded from replenishment calculations.',
    )

    @api.model
    def get_values(self):
        res = super().get_values()
        company = self.env.company
        res['sn_planning_excluded_location_ids'] = [
            Command.set(company.sn_planning_excluded_location_ids.ids)]
        return res

    def set_values(self):
        super().set_values()
        company = self.company_id or self.env.company
        company.sudo().sn_planning_excluded_location_ids = [
            Command.set(self.sn_planning_excluded_location_ids.ids)]
