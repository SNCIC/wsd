# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Move the production batch format into the sequence record.

The batch code used to be formatted in Python as 'YYYYMMDD-<n>', so the
sequence shipped with an empty prefix. It is now rendered by the sequence
itself (prefix + padded number + suffix), and a sequence installed before
this version would render a bare number. The old day prefix is written once;
the Sequences screen owns the format from then on.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

BATCH_SEQUENCE_CODE = 'mes.production.batch'
BATCH_SEQUENCE_PREFIX = '%(year)s%(month)s%(day)s-'


def migrate(cr, version):
    """Give the production batch sequence the date prefix it used to hardcode."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    sequence = env['ir.sequence'].search([
        ('code', '=', BATCH_SEQUENCE_CODE),
    ], limit=1)
    if not sequence or sequence.prefix:
        return
    sequence.write({'prefix': BATCH_SEQUENCE_PREFIX})
    _logger.info(
        "mes_erp_partial_sync: day prefix set on production batch sequence %s",
        sequence.id,
    )
