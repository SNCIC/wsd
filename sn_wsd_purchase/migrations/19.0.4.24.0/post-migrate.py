from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Remove the Summary Details report that used to live under Inventory > Reporting.

    The menu, its window action and the list view are no longer declared in the
    module data, but dropping a record from XML does not delete the record
    loaded by an earlier version: unlink it explicitly, menu first so the menu
    never points at a missing action. Unlinking a record also drops its
    ir.model.data entry, so a later upgrade cannot reintroduce the report from
    a stale external identifier.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid in (
        'sn_wsd_purchase.menu_sn_purchase_summary_detail',
        'sn_wsd_purchase.action_sn_purchase_summary_detail',
        'sn_wsd_purchase.view_sn_purchase_summary_detail_list',
    ):
        record = env.ref(xmlid, raise_if_not_found=False)
        if record:
            record.unlink()
