# -*- coding: utf-8 -*-
"""Initialise the Kingdee kit flag from the kit bills already in Odoo.

The material kit flag (``BD_MATERIAL.FSuite``) is now mirrored on
``product.template.kingdee_suite``. Products that already own a kit (phantom)
bill of materials must carry it so the next material push keeps them kits in
the account instead of clearing the flag.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "product.template" not in env or "mrp.bom" not in env:
        return
    if "kingdee_suite" not in env["product.template"]._fields:
        return
    boms = env["mrp.bom"].with_context(active_test=False).search([
        ("type", "=", "phantom"),
    ])
    products = boms.mapped("product_tmpl_id").filtered(
        lambda product: (product.kingdee_suite or "") != "1")
    if products:
        products.with_context(sn_kingdee_syncing=True).write({
            "kingdee_suite": "1",
        })
