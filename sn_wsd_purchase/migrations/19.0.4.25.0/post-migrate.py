from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Fix the purchase request approver of the companies of Lin Keteng.

    The approver of a new request was previously taken from the manager
    hierarchy, which gave several approvers across the requesters. Companies
    that hold the user Lin Keteng as an internal user get that user as their
    configured approver; the field stays editable in the purchase settings.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    approver = env['res.users'].search([
        ('partner_id.name', '=', '林克腾'),
        ('share', '=', False),
    ], limit=1)
    if not approver:
        return
    companies = env['res.company'].search([
        ('id', 'in', approver.company_ids.ids),
        ('sn_purchase_request_approver_id', '=', False),
    ])
    if companies:
        companies.write({'sn_purchase_request_approver_id': approver.id})
