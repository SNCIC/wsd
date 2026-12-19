# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Show the workshop on the finished goods receipt list.

The production databases carry hand made ``stock.picking`` list views without
an external identifier (``stock.picking.todo.list`` opens the operation cards
of the inventory overview): adding the column to the module views does not
reach those records, so the column is inserted here. The workshop of the
finished goods receipts already booked is computed again as well.
"""

import logging

from lxml import etree

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

LEGACY_RECEIPT_SEQUENCE_CODES = (
    'sn.wsd.mes.picking.receipt',
    'FGR',
)


def _add_workshop_field(arch):
    if not arch or 'sn_workshop_id' in arch:
        return arch
    try:
        tree = etree.fromstring(arch.encode('utf-8'))
    except etree.XMLSyntaxError:
        _logger.warning("Stock picking list view cannot be parsed, workshop column not added")
        return arch
    field_node = etree.Element('field', {'name': 'sn_workshop_id'})
    anchors = tree.xpath("//field[@name='date_done']")
    if anchors:
        anchors[0].addnext(field_node)
    else:
        tree.append(field_node)
    return etree.tostring(tree, encoding='unicode')


def _add_workshop_column(env):
    views = env['ir.ui.view'].sudo().search([
        ('model', '=', 'stock.picking'),
        ('type', '=', 'list'),
        ('name', '=', 'stock.picking.todo.list'),
        ('inherit_id', '=', False),
    ])
    if not views:
        return
    languages = env['res.lang'].sudo().search([
        ('active', '=', True),
    ]).mapped('code') or ['en_US']
    for view in views:
        for language in languages:
            view_lang = view.with_context(lang=language)
            arch = view_lang.arch_db or ''
            updated = _add_workshop_field(arch)
            if updated != arch:
                view_lang.write({'arch_db': updated})
                _logger.info(
                    "sn_wsd_stock: workshop column added to view %s (%s)",
                    view.name, language)


def _recompute_workshops(env):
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
    pickings = Picking.search([('picking_type_id', 'in', list(type_ids))])
    if not pickings:
        return
    env.flush_all()
    env.invalidate_all()
    env.add_to_compute(field, pickings)
    env.flush_all()
    _logger.info(
        "sn_wsd_stock: workshop recomputed on %s finished goods receipts",
        len(pickings))


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    _add_workshop_column(env)
    _recompute_workshops(env)
