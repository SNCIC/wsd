from odoo import SUPERUSER_ID, api
from odoo.fields import Command


def migrate(cr, version):
    """Grant the request roles to the warehouse and purchasing groups."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    user_group = env.ref('stock.group_stock_user', raise_if_not_found=False)
    request_user = env.ref(
        'purchase_request.group_purchase_request_user',
        raise_if_not_found=False,
    )
    if user_group and request_user:
        user_group.write({'implied_ids': [Command.link(request_user.id)]})
    manager_group = env.ref('purchase.group_purchase_manager', raise_if_not_found=False)
    request_manager = env.ref(
        'purchase_request.group_purchase_request_manager',
        raise_if_not_found=False,
    )
    if manager_group and request_manager:
        manager_group.write({'implied_ids': [Command.link(request_manager.id)]})
