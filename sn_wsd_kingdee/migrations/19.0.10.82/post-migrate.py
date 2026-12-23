# -*- coding: utf-8 -*-
"""Align the production return numbering rule with the account bill type.

The standard production return bill type of the account is ``SCTLD01_SYS``
(普通生产退料); the rule was seeded with the non-existent ``SCTL01_SYS``, so
no number could be allocated for a production return. The rule data is
``noupdate`` and existing databases keep the old value until updated here.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "sn.wsd.kingdee.number.rule" not in env:
        return
    rules = env["sn.wsd.kingdee.number.rule"].with_context(active_test=False).search([
        ("form_id", "=", "PRD_ReturnMtrl"),
        ("bill_type_number", "=", "SCTL01_SYS"),
    ])
    if rules:
        rules.write({"bill_type_number": "SCTLD01_SYS"})
    row = env.ref("sn_wsd_kingdee.bill_map_mes_return", raise_if_not_found=False)
    if row and not row.picking_type_field:
        row.write({"picking_type_field": "sn_production_return_type_id"})
