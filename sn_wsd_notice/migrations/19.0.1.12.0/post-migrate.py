from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Split the remaining deliveries of the partial notices already sent.

    A notice sent before this version kept the whole delivery move until the
    keeper validated it, so the rest of the delivery could not be notified
    again. The remainder is split off now, which lets the sales staff create
    the next notice for the quantity left on the delivery.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    notices = env['sn.delivery.notice'].search([('state', '=', 'confirmed')])
    if notices:
        env['sn.delivery.notice']._sn_split_partial_deliveries(
            notices.mapped('line_ids'))
