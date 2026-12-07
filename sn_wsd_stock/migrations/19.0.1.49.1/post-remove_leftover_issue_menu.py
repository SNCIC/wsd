import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Remove the leftover menu of the retired material issue report.

    An upgrade that repointed the old menu (the one of the "Picking Before
    Manufacturing Details" report) to the material issue report left the record
    behind when its external identifier was removed, so the Details menu
    carried the report twice. The record is recognized by what the retired menu
    always was: a child of the Details menu opening the material issue report,
    without an external identifier of its own.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    parent = env.ref(
        'sn_wsd_stock.menu_sn_wsd_stock_detail', raise_if_not_found=False)
    action = env.ref(
        'sn_wsd_stock.action_sn_wsd_mes_issue_detail', raise_if_not_found=False)
    if not parent or not action:
        return
    known = env['ir.model.data'].search([
        ('model', '=', 'ir.ui.menu'),
        ('res_id', 'in', parent.child_id.ids),
    ]).mapped('res_id')
    leftovers = parent.child_id.filtered(
        lambda menu: menu.id not in known and menu.action == action)
    if not leftovers:
        return
    leftovers.unlink()
    _logger.info(
        "sn_wsd_stock: %s leftover material issue menu(s) removed",
        len(leftovers))
