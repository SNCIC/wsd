# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Refresh the workshop of the finished goods receipts without a bill.

The workshop of a finished goods receipt is computed from the workshop of its
manufacturing order's bill, with the workshop name the account gives to the
product as fallback. The fallback field belongs to this module and is not in
the registry yet while ``sn_wsd_stock`` is being loaded, so the receipts whose
manufacturing orders have no bill kept an empty workshop when the field was
added. The module is loaded after ``sn_wsd_stock``: compute the missing
workshops now that the product workshop fields are available.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

LEGACY_RECEIPT_SEQUENCE_CODES = (
    'sn.wsd.mes.picking.receipt',
    'FGR',
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Picking = env['stock.picking'].sudo()
    field = Picking._fields.get('sn_workshop_id')
    if field is None or not field.compute:
        return
    warehouses = env['stock.warehouse'].sudo().search([])
    type_ids = set(warehouses.mapped('sam_type_id').ids)
    legacy_types = env['stock.picking.type'].sudo().search([
        ('sequence_code', 'in', list(LEGACY_RECEIPT_SEQUENCE_CODES)),
    ])
    type_ids.update(legacy_types.ids)
    if not type_ids:
        return
    env.flush_all()
    env.invalidate_all()
    pickings = Picking.search([
        ('picking_type_id', 'in', list(type_ids)),
        ('sn_workshop_id', '=', False),
    ])
    if not pickings:
        return
    env.add_to_compute(field, pickings)
    env.flush_all()
    _logger.info(
        "sn_wsd_kingdee: workshop recomputed on %s finished goods receipts",
        len(pickings))
