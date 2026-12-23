"""Turn the included planning locations of each company into a scheme.

The setting listed the locations a calculation reads; a scheme lists the ones
it leaves out. The excluded locations of the new default scheme are the
topmost planning locations that neither hold nor contain an included one, so
the calculation keeps reading the same stock.
"""

from odoo import SUPERUSER_ID, api
from odoo.fields import Command


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT to_regclass('sn_planning_company_included_location_rel')")
    if not cr.fetchone()[0]:
        return
    cr.execute("""
        SELECT company_id, array_agg(location_id)
          FROM sn_planning_company_included_location_rel
         GROUP BY company_id
    """)
    rows = cr.fetchall()
    env = api.Environment(cr, SUPERUSER_ID, {})
    Location = env['stock.location'].with_context(active_test=False)
    for company_id, location_ids in rows:
        company = env['res.company'].browse(company_id).exists()
        if not company or company.sn_planning_location_scheme_id:
            continue
        included = Location.search([('id', 'child_of', location_ids)])
        ancestors = Location.search([('id', 'parent_of', location_ids)])
        # Archived locations are not offered on a scheme either.
        candidates = env['stock.location'].search([
            ('usage', 'in', ('internal', 'view')),
            ('company_id', 'in', [company.id, False]),
            ('id', 'not in', (included | ancestors).ids),
        ])
        excluded = candidates.filtered(
            lambda location: location.location_id not in candidates)
        scheme = env['sn.planning.location.scheme'].create({
            'name': 'Default Scheme',
            'company_id': company.id,
            'excluded_location_ids': [Command.set(excluded.ids)],
            'note': 'Created from the former included planning locations.',
        })
        company.sn_planning_location_scheme_id = scheme
    cr.execute("DROP TABLE sn_planning_company_included_location_rel")
