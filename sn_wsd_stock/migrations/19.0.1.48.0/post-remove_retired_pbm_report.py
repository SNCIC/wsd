import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Data records of the report the material issue details replaced. The menu and
# the action are gone from the data files, but Odoo never removes a data record
# that the files no longer mention: left in place, the menu would keep its old
# label and open a report that no longer exists.
RETIRED_XMLIDS = (
    ('ir.ui.menu', 'menu_sn_wsd_pbm_detail'),
    ('ir.actions.act_window', 'action_sn_wsd_pbm_detail'),
)


def migrate(cr, version):
    """Remove the retired "Picking Before Manufacturing Details" report."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for model_name, xmlid in RETIRED_XMLIDS:
        data = env['ir.model.data'].search([
            ('module', '=', 'sn_wsd_stock'),
            ('name', '=', xmlid),
            ('model', '=', model_name),
        ])
        if not data:
            continue
        # Removing the external identifier removes the record it points at.
        data.unlink()
        _logger.info("sn_wsd_stock: retired report record removed: %s", xmlid)
