# -*- coding: utf-8 -*-
"""Align the subcontract purchase order business type with its bill type.

The standard subcontract purchase order (``CGDD02_SYS``) is booked with business
type ``WW`` (标准委外); the mapping row was seeded with ``CG`` (标准采购), which
made the account refuse to resolve a subcontractor supplier on Save ("供应商不能
为空"). The row is ``noupdate``, so existing databases keep the old value until
updated here.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "sn.wsd.kingdee.bill.map" not in env:
        return
    rows = env["sn.wsd.kingdee.bill.map"].with_context(active_test=False).search([
        ("kind", "=", "subcontract_purchase_order"),
        ("business_type", "=", "CG"),
    ])
    if rows:
        rows.write({"business_type": "WW"})
