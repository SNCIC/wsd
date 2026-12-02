# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Group the shelf family of a stock area under one store.

The pick-light shelves are internal locations created directly below the
warehouse stock area, with a name made of a family prefix and a slot part
(``<prefix>-<family number>-<position>``). They are the shelves of one store,
not one store per shelf: the family is moved below a single location named
after its prefix, so the site keeps a store row in the location tree and the
shelves below it.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

DERIVED_FIELDS = ('sn_storage_area_id', 'sn_report_location_id')


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Location = env['stock.location'].with_context(active_test=False)
    moved = 0
    warehouses = env['stock.warehouse'].search([])
    for warehouse in warehouses:
        stock_area = warehouse.lot_stock_id
        if not stock_area:
            continue
        children = Location.search([
            ('location_id', '=', stock_area.id),
            ('usage', '=', 'internal'),
        ])
        families = {}
        for location in children:
            if '-' not in (location.name or ''):
                continue
            prefix = location.name.split('-', 1)[0].strip()
            if prefix:
                families.setdefault(prefix, Location)
                families[prefix] |= location
        for prefix, locations in families.items():
            if len(locations) < 2:
                continue
            store = children.filtered(lambda location: location.name == prefix)[:1]
            if not store:
                store = Location.create({
                    'name': prefix,
                    'location_id': stock_area.id,
                    'usage': 'internal',
                    'company_id': warehouse.company_id.id,
                })
                children |= store
            locations.write({'location_id': store.id})
            moved += len(locations)
            _logger.info(
                "Moved %s location(s) below the store %s (id %s)",
                len(locations), store.name, store.id,
            )
    # The grouping and reporting fields are stored and derived from the parent
    # chain: recompute them for the whole tree so the moved shelves and their
    # slots get the new store, whichever module defines the field.
    env.flush_all()
    env.invalidate_all()
    locations = Location.search([])
    computed = []
    for field_name in DERIVED_FIELDS:
        field = Location._fields.get(field_name)
        if field is not None and field.compute:
            env.add_to_compute(field, locations)
            computed.append(field_name)
    env.flush_all()
    _logger.info(
        "Storage area migration done: %s location(s) moved, fields recomputed: %s",
        moved, ", ".join(computed),
    )
