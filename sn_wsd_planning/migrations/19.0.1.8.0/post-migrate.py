from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    boms = env['mrp.bom'].sudo().search([
        ('active', '=', True),
        ('type', '=', 'subcontract'),
    ])
    boms._sn_sync_subcontractor_pricelist()
