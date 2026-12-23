from odoo import _, fields, models
from odoo.exceptions import UserError


class SnPlanningLocationScheme(models.Model):
    """Stock locations a replenishment calculation leaves out.

    A planner keeps a few fixed schemes (the whole stock, the stock without the
    customer-owned and scrap areas, the stock without the line-side stores...)
    and picks one when the calculation runs. A scheme lists the locations to
    exclude: their stock and the stock of all their sub-locations do not take
    part in the calculation, every other planning location does. The company
    names its default scheme, used by the replenishment report and as the
    default of a calculation.
    """

    _name = 'sn.planning.location.scheme'
    _description = 'Planning Location Scheme'
    _order = 'sequence, name, id'
    _check_company_auto = True

    _name_company_uniq = models.Constraint(
        'unique (name, company_id)',
        'A planning location scheme name must be unique per company.',
    )

    name = fields.Char(string='Scheme Name', required=True, translate=False)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    excluded_location_ids = fields.Many2many(
        comodel_name='stock.location',
        relation='sn_planning_location_scheme_excluded_rel',
        column1='scheme_id',
        column2='location_id',
        string='Excluded Locations',
        check_company=True,
        domain="[('usage', 'in', ('internal', 'view')), "
               "('company_id', 'in', [company_id, False])]",
        help='The stock of these locations and of all their sub-locations does '
             'not take part in the calculation. Leave empty to calculate with '
             'every planning location.',
    )
    note = fields.Text(string='Note')

    # ------------------------------------------------------------------
    # Scope of a calculation
    # ------------------------------------------------------------------
    def _sn_included_subtree(self):
        """Locations whose stock takes part in a calculation with this scheme.

        The planning code reads an included set, an empty set meaning every
        planning location: a scheme without exclusions therefore returns an
        empty recordset.
        """
        Location = self.env['stock.location'].sudo().with_context(active_test=False)
        if not self or not self.excluded_location_ids:
            return Location.browse()
        self.ensure_one()
        excluded = Location.search([
            ('id', 'child_of', self.excluded_location_ids.ids)])
        included = Location.search([
            ('usage', 'in', ('internal', 'view')),
            ('company_id', 'in', [self.company_id.id, False]),
            ('id', 'not in', excluded.ids),
        ])
        if not included:
            raise UserError(_(
                'The scheme %(scheme)s excludes every location: nothing is left '
                'to calculate with.', scheme=self.display_name))
        return included

    # ------------------------------------------------------------------
    # The demand rows follow the scope of the default scheme
    # ------------------------------------------------------------------
    def _sn_mark_companies_stale(self):
        companies = self.env['res.company'].sudo().search([
            ('sn_planning_location_scheme_id', 'in', self.ids)])
        if companies:
            companies._sn_planning_scope_changed()

    def write(self, vals):
        res = super().write(vals)
        if {'excluded_location_ids', 'active', 'company_id'} & set(vals):
            self._sn_mark_companies_stale()
        return res

    def unlink(self):
        self._sn_mark_companies_stale()
        return super().unlink()
