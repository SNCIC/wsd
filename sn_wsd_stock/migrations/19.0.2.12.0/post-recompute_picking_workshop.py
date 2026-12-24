# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Recompute the workshop of the material issue transfers.

The workshop of a pick components picking is read on its supply moves
(``mes_supply_production_id``) and, on the historical documents, on the
production group of the moves. The compute did not read either link, so the
transfers created outside the native component flow kept an empty workshop.
Recompute the material issue transfers now that both links are read.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

LEGACY_ISSUE_SEQUENCE_CODES = (
    'sn.wsd.mes.picking.issue',
    'sn.wsd.mes.picking.return',
    'sn.wsd.mes.picking.over',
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
    type_ids = set(warehouses.mapped('pbm_type_id').ids)
    legacy_types = env['stock.picking.type'].sudo().search([
        ('sequence_code', 'in', list(LEGACY_ISSUE_SEQUENCE_CODES)),
    ])
    type_ids.update(legacy_types.ids)
    if not type_ids:
        return
    env.flush_all()
    env.invalidate_all()
    pickings = Picking.search([
        ('picking_type_id', 'in', list(type_ids)),
    ])
    if not pickings:
        return
    env.add_to_compute(field, pickings)
    env.flush_all()
    _logger.info(
        "sn_wsd_stock: workshop recomputed on %s material issue transfers",
        len(pickings))
