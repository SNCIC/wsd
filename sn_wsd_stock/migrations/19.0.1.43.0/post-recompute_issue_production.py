import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Link the material issue documents back to their manufacturing order.

    The issue document of the current flow is the pick components picking: its
    moves are the pull of the workshop store and do not name the order, which
    only appears as the origin of the transfer. The production order of a move
    is now resolved from that origin, so the documents already booked have to
    be computed again to show up in the issue report grouped by order.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    moves = env['stock.move'].search([
        ('sn_operation_kind', 'in', ('pbm', 'mes_issue')),
        ('sn_production_id', '=', False),
        ('picking_id', '!=', False),
    ])
    if not moves:
        return
    moves._compute_sn_production_id()
    linked = moves.filtered('sn_production_id')
    _logger.info(
        "sn_wsd_stock: material issue moves recomputed: %s, linked to their order: %s",
        len(moves), len(linked))
