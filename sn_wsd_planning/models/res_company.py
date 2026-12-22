from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sn_planning_included_location_ids = fields.Many2many(
        comodel_name='stock.location',
        relation='sn_planning_company_included_location_rel',
        column1='company_id',
        column2='location_id',
        string='Planning Included Locations',
        domain=[('usage', 'in', ('internal', 'view'))],
        help='Only stock of the selected locations and of all their sub-locations '
             'participates in the replenishment calculation of the company. '
             'Leave empty to include all planning locations.',
    )

    def write(self, vals):
        res = super().write(vals)
        if 'sn_planning_included_location_ids' in vals:
            self.env['sn.replenishment.demand'].sudo()._mark_stale(self)
            self.env['product.product'].invalidate_model([
                'qty_available',
                'free_qty',
                'incoming_qty',
                'outgoing_qty',
                'virtual_available',
            ])
        return res
