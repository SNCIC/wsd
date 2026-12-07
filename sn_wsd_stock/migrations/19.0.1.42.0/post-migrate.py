from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Mark the stores of the active workshops as line-side stores.

    The board is driven by the location flag now, so the workshops that still
    have a live store need it set and their hold area linked. Archived stores
    are skipped: they carry history only, and a hold area next to them would
    be dead weight in the location tree.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    workshops = env['sn.mrp.workshop'].search([
        ('component_location_id', '!=', False),
    ])
    workshops._ensure_pending_location()
