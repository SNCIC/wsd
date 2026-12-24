# -*- coding: utf-8 -*-
"""Bind the consignment sales order type to the Kingdee bill type."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    row = env.ref("sn_wsd_kingdee.bill_map_sale_order", raise_if_not_found=False)
    if row and not row.order_type_bill_types:
        row.sudo().write({"order_type_bill_types": {"consignment": "XSDD02_SYS"}})
