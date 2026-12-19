# -*- coding: utf-8 -*-
"""Cancel expense payable bills in Kingdee by reversing the audit and deleting.

``AP_Payable`` publishes no void (``Cancel``) or close (``BillClose``) operation,
and has no ``FCloseStatus`` field. The expense payable mapping row therefore
cancels by ``UnAudit`` then ``Delete``. The row is data (noupdate), so existing
databases are updated here.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "sn.wsd.kingdee.bill.map" not in env:
        return
    env["sn.wsd.kingdee.bill.map"].search([
        ("kind", "=", "expense_payable"),
    ]).write({"cancel_action": "delete", "auto_cancel": True})
