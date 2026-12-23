from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sn_planning_location_scheme_id = fields.Many2one(
        comodel_name='sn.planning.location.scheme',
        string='Default Planning Location Scheme',
        domain="[('company_id', '=', id)]",
        ondelete='set null',
        help='Locations left out of the replenishment report and, by default, '
             'of a replenishment calculation. Without a scheme every planning '
             'location takes part.',
    )

    def _sn_planning_scope_changed(self):
        """The stock the planning reads changed: its figures are stale."""
        self.env['sn.replenishment.demand'].sudo()._mark_stale(self)
        self.env['product.product'].invalidate_model([
            'qty_available',
            'free_qty',
            'incoming_qty',
            'outgoing_qty',
            'virtual_available',
        ])

    def write(self, vals):
        res = super().write(vals)
        if 'sn_planning_location_scheme_id' in vals:
            self._sn_planning_scope_changed()
        return res
