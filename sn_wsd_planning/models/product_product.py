from odoo import api, models
from odoo.fields import Domain
from odoo.models import Query
from odoo.tools import SQL


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.depends_context('sn_planning_included_location_ids')
    def _compute_quantities(self):
        return super()._compute_quantities()

    def _get_domain_locations_new(self, location_ids):
        included_ids = self.env.context.get(
            'sn_planning_included_location_ids')
        if not included_ids or not location_ids:
            return super()._get_domain_locations_new(location_ids)
        if isinstance(included_ids, models.BaseModel):
            included_ids = included_ids.ids
        included_ids = tuple(dict.fromkeys(included_ids))
        if isinstance(location_ids, models.BaseModel):
            location_ids = location_ids.ids
        location_ids = tuple(dict.fromkeys(location_ids))
        locations = self.env['stock.location'].browse(location_ids)
        if self.env.context.get('strict'):
            locations = locations.filtered(
                lambda location: location.id in included_ids)
            if not locations:
                return (Domain.FALSE,) * 3
            loc_domain = Domain('location_id', 'in', locations.ids)
            dest_loc_domain = Domain('location_dest_id', 'in', locations.ids)
            dest_loc_domain_out = Domain(
                'location_dest_id', 'not in', locations.ids)
        else:
            descendants_query = Query(
                locations.env,
                'descendants',
                SQL(
                    """
                    (
                        WITH RECURSIVE descendants AS (
                            SELECT id
                            FROM stock_location
                            WHERE id IN %s

                            UNION

                            SELECT sl.id
                            FROM stock_location sl
                            JOIN descendants d
                                ON sl.location_id = d.id
                        )
                        SELECT id FROM descendants
                        WHERE id IN %s
                    )
                    """,
                    location_ids,
                    included_ids,
                ),
            )
            loc_domain = Domain('location_id', 'in', descendants_query)
            dest_loc_domain_done = Domain(
                'location_dest_id', 'in', descendants_query)
            dest_loc_domain_in_progress = Domain([
                '|',
                '&', ('location_final_id', '!=', False),
                ('location_final_id', 'in', descendants_query),
                '&', ('location_final_id', '=', False),
                ('location_dest_id', 'in', descendants_query),
            ])
            dest_loc_domain = Domain([
                '|',
                '&', ('state', '=', 'done'), dest_loc_domain_done,
                '&', ('state', '!=', 'done'), dest_loc_domain_in_progress,
            ])
            dest_loc_domain_out = Domain([
                '|',
                '&', ('state', '=', 'done'), ~dest_loc_domain_done,
                '&', ('state', '!=', 'done'), ~dest_loc_domain_in_progress,
            ])
            if self.env.context.get('skip_in_progress'):
                return (
                    loc_domain,
                    dest_loc_domain_done & ~loc_domain,
                    loc_domain & ~dest_loc_domain_done,
                )
        return (
            loc_domain,
            dest_loc_domain & ~loc_domain,
            loc_domain & dest_loc_domain_out,
        )
