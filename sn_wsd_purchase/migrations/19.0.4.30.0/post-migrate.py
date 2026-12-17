from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Remove self-approvers from the purchase requests that are still open.

    A draft or to-approve request whose approver is the requester or the
    creator cannot be approved any more under the new rule. It is moved to the
    configured approver of the company, or to the organizational approver when
    that one is not the requester; otherwise it is left unassigned until a
    Purchase Request Manager chooses an approver.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    requests = env['purchase.request'].search([
        ('state', 'in', ('draft', 'to_approve')),
    ])
    for request in requests:
        assigned_id = request.assigned_to.id if request.assigned_to else False
        if assigned_id and assigned_id not in (request.requested_by.id, request.create_uid.id):
            continue
        company = request.company_id or env.company
        approver = company.sn_purchase_request_approver_id
        if approver and approver.id in (request.requested_by.id, request.create_uid.id):
            approver = env['res.users']
        if not approver:
            approver = request._get_organizational_approver(
                request.requested_by, company)
            if approver and approver.id in (request.requested_by.id, request.create_uid.id):
                approver = env['res.users']
        request.write({'assigned_to': approver.id if approver else False})
