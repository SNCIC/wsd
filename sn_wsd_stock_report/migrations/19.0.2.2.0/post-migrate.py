# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Refresh the report location of the stock tree.

``sn_report_location_id`` is stored and derived from the parent chain. The
store grouping of the location tree moved the pick-light shelves below their
store, so the stored value of every location below that store must be read
again: the store, and not the stock area, is now the location the stock in/out
balance report groups the pick-light stock on.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Location = env['stock.location'].with_context(active_test=False)
    field = Location._fields.get('sn_report_location_id')
    if field is None or not field.compute:
        return
    env.flush_all()
    env.invalidate_all()
    env.add_to_compute(field, Location.search([]))
    env.flush_all()
    _logger.info("Report location refreshed for the whole location tree")
