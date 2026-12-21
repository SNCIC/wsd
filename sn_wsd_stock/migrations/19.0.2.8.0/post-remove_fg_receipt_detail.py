import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Data records of the retired "Finished Goods Receipt Details" report. The
# menu, the action and the list view are gone from the data files, but Odoo
# never removes a data record that the files no longer mention: left in place,
# the menu would keep opening a report that no longer exists. The menu is
# removed first so the action is no longer referenced when it goes, and the
# view last.
RETIRED_XMLIDS = (
    ('ir.ui.menu', 'menu_sn_wsd_mes_fg_receipt_detail'),
    ('ir.actions.act_window', 'action_sn_wsd_mes_fg_receipt_detail'),
    ('ir.ui.view', 'view_sn_wsd_mes_detail_list'),
)


def migrate(cr, version):
    """Remove the retired "Finished Goods Receipt Details" report."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for model_name, xmlid in RETIRED_XMLIDS:
        data = env['ir.model.data'].search([
            ('module', '=', 'sn_wsd_stock'),
            ('name', '=', xmlid),
            ('model', '=', model_name),
        ])
        records = env[model_name].browse(data.mapped('res_id')).exists()
        if not records and not data:
            continue
        # Unlinking the external identifier alone leaves the record behind in
        # Odoo 19, so the record itself is removed first.
        if records:
            records.unlink()
        data.exists().unlink()
        _logger.info("sn_wsd_stock: retired report record removed: %s", xmlid)
