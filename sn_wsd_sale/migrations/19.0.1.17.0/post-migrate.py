"""Keep the order detail menu the sales team duplicated in the web client.

The sales team duplicated the "Order Details" menu on 2026-12-01 to keep a
copy of the list. The copy carries no external identifier, so the module never
updated it: its list still printed the untaxed subtotal of the lines and it
had no summary column, while the menu of the module stayed next to it.

The menu the team uses is kept and the module takes it over (the external
identifier of the menu is moved to the copy), so the two entries no longer
show up and the list follows the module from now on. The action and the view
the copy created are dropped with it: the module action and its list replace
them.
"""

import logging

from odoo import SUPERUSER_ID, Command, api

_logger = logging.getLogger(__name__)

MENU_XMLID = 'sn_wsd_sale.menu_sn_sale_detail'


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    menu = env.ref(MENU_XMLID, raise_if_not_found=False)
    if not menu:
        return
    duplicates = env['ir.ui.menu'].search([
        ('parent_id', '=', menu.parent_id.id),
        ('id', '!=', menu.id),
    ]).filtered(
        lambda item: item.name == 'Order Details'
        and item.action
        and item.action._name == 'ir.actions.act_window'
        and item.action.res_model == 'sale.order.line'
        and not item.get_external_id().get(item.id))
    if len(duplicates) != 1:
        return
    duplicate = duplicates
    code_action = menu.action
    copy_action = duplicate.action
    copy_views = copy_action.view_ids.mapped('view_id')
    duplicate.write({
        'name': menu.name,
        'sequence': menu.sequence,
        'group_ids': [Command.set(menu.group_ids.ids)],
        'web_icon': menu.web_icon,
        'active': True,
        'action': code_action,
    })
    cr.execute(
        "UPDATE ir_model_data SET res_id = %s "
        "WHERE module = 'sn_wsd_sale' AND name = 'menu_sn_sale_detail'",
        (duplicate.id,))
    menu.unlink()
    env.invalidate_all()
    if not copy_action.exists() or copy_action == code_action:
        return
    if copy_action.get_external_id().get(copy_action.id):
        return
    _logger.info(
        "Order Details: menu %s kept, duplicate action %s and its views "
        "dropped", duplicate.id, copy_action.id)
    copy_action.unlink()
    for view in copy_views:
        if not view.exists() or view.get_external_id().get(view.id):
            continue
        if env['ir.ui.view'].search_count([('inherit_id', '=', view.id)]):
            continue
        if env['ir.actions.act_window.view'].search_count([('view_id', '=', view.id)]):
            continue
        if env['ir.actions.act_window'].search_count([('view_id', '=', view.id)]):
            continue
        view.unlink()
