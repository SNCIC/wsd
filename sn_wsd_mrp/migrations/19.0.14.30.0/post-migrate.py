from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Give every workshop store its hold area.

    The hold area is a sibling location of the line side, so blocked stock is
    never reserved by the manufacturing order of the workshop. It has to exist
    before the stock is booked, hence the backfill on upgrade.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    workshops = env['sn.mrp.workshop'].search([
        ('component_location_id', '!=', False),
    ])
    workshops._ensure_pending_location()
