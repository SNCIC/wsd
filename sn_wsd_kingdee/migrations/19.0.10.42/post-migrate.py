# -*- coding: utf-8 -*-
"""Keep historical vendor bills out of the Kingdee expense payable push.

The module adds the vendor bill as a synchronized document. Every existing
bill would otherwise start as ``not_synced`` and the console / scheduled retry
could push years of already booked standard bills into the account. They are
marked as ``Do Not Push`` (and excluded explicitly) on upgrade; only bills
created and posted after the upgrade are pushed.
"""

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists


def migrate(cr, version):
    if not version:
        return
    # 19.0.10.43 moved the expense payable onto its own purchase document and
    # dropped the vendor bill columns. An installation that jumps straight to
    # 19.0.10.43 (e.g. from 19.0.10.38) never created them, and there is no
    # historical bill carrying the push to exclude: nothing to flag there.
    if not (
        column_exists(cr, 'account_move', 'sn_kingdee_payable_type')
        and column_exists(cr, 'account_move', 'kingdee_skip_push')
    ):
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.cr.execute("""
        UPDATE account_move
           SET sn_kingdee_payable_type = 'none',
               kingdee_skip_push = TRUE
         WHERE move_type IN ('in_invoice', 'in_refund')
    """)
