from odoo.fields import Command


def grant_purchase_request_groups(env):
    """Let the warehouse and purchasing roles drive the request workflow.

    The groups of the stock and purchase modules are noupdate records, so the
    XML data of the module cannot extend their implied groups. The relation is
    written through the ORM instead, on installation and on upgrade.
    """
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


def post_init_hook(env):
    grant_purchase_request_groups(env)
