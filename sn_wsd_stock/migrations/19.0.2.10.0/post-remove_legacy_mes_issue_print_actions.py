import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Remove the legacy batch actions of the material issue sheets.

    The transfer form and the material issue detail report no longer offer the
    short sheet, and the detailed sheet is printed under the name of the
    material issue from the Print menu of the transfer list. The server actions
    are removed from the data files, but an upgrade does not delete the records
    left in the database by itself.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    for name in ('action_print_mes_issue_prn',
                 'action_print_mes_issue_detail_prn'):
        action = env.ref(
            'sn_wsd_stock.%s' % name, raise_if_not_found=False)
        if action:
            action.unlink()
        data = env['ir.model.data'].search([
            ('module', '=', 'sn_wsd_stock'),
            ('name', '=', name),
        ])
        data.unlink()
    _logger.info("sn_wsd_stock: legacy material issue print actions removed")
