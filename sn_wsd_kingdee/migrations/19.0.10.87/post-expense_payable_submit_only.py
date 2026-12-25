# -*- coding: utf-8 -*-
"""Leave the audit of the expense payable bills to finance in Kingdee.

The mapping row is ``noupdate``: an existing database keeps auditing the bills
it pushes until the row is switched to stop at Submit here.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "sn.wsd.kingdee.bill.map" not in env:
        return
    rows = env["sn.wsd.kingdee.bill.map"].with_context(active_test=False).search([
        ("kind", "=", "expense_payable"),
    ])
    if rows:
        rows.write({"submit_only": True})
