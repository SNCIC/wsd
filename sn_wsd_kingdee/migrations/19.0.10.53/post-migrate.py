# -*- coding: utf-8 -*-
"""Turn on the automatic push of the purchase reception documents."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    rows = env["sn.wsd.kingdee.bill.map"].search([
        ("kind", "in", ("purchase_order", "receive_bill", "inspection", "receipt")),
    ])
    if rows:
        rows.write({"auto_push": True})
