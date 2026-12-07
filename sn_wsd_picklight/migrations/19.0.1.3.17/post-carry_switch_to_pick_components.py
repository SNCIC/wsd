import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Operation types the material issue was booked with before the pick components
# picking replaced them. The pick-to-light switch was carried by those types.
LEGACY_ISSUE_SEQUENCE_CODES = (
    'sn.wsd.mes.picking.issue',
    'sn.wsd.mes.picking.over',
)


def migrate(cr, version):
    """Carry the pick-to-light switch over to the pick components picking.

    The material issue of a manufacturing order is the native pick components
    picking of the current flow: the legacy operation types are no longer used,
    so their switch has to move to the type the issue is booked with now,
    otherwise the light buttons disappear from the issue documents.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    legacy_types = env['stock.picking.type'].with_context(
        active_test=False).search([
            ('sequence_code', 'in', list(LEGACY_ISSUE_SEQUENCE_CODES)),
            ('picklight_enabled', '=', True),
        ])
    if not legacy_types:
        return
    warehouses = legacy_types.mapped('warehouse_id')
    targets = warehouses.mapped('pbm_type_id').filtered(
        lambda picking_type: not picking_type.picklight_enabled)
    if not targets:
        return
    targets.write({'picklight_enabled': True})
    _logger.info(
        "sn_wsd_picklight: switch enabled on %s pick components operation(s): %s",
        len(targets), ', '.join(targets.mapped('display_name')))
