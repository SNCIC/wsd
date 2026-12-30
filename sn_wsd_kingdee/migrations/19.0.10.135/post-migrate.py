# -*- coding: utf-8 -*-
"""Bind the toll manufacturing order type to the Kingdee bill type."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    row = env.ref("sn_wsd_kingdee.bill_map_sale_order", raise_if_not_found=False)
    if not row:
        return
    mapping = dict(row.order_type_bill_types or {})
    if str(mapping.get("toll") or "").strip():
        return
    mapping["toll"] = "XSDD03_SYS"
    row.sudo().write({"order_type_bill_types": mapping})
