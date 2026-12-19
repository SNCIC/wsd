# -*- coding: utf-8 -*-
"""Retire the local MES picking numbering rules replaced by Kingdee numbering.

The material issue, finished goods receipt, over-pick and material return
transfers of the manufacturing flow are numbered with the Kingdee coding rules
of their objects. Their old ``sn.code.rule`` rows are archived so the rule list
shows the rules that really number the documents.
"""

from odoo import SUPERUSER_ID, api

LEGACY_PICKING_CODES = (
    "sn.wsd.mes.picking.issue",
    "sn.wsd.mes.picking.receipt",
    "sn.wsd.mes.picking.over",
    "sn.wsd.mes.picking.return",
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if "sn.code.rule" not in env:
        return
    picking_model = env["ir.model"]._get_id("stock.picking")
    if not picking_model:
        return
    picking_types = env["stock.picking.type"].with_context(
        active_test=False).search([("sequence_code", "in", LEGACY_PICKING_CODES)])
    if not picking_types:
        return
    rules = env["sn.code.rule"].search([
        ("model_id", "=", picking_model),
        ("picking_type_id", "in", picking_types.ids),
        ("active", "=", True),
    ])
    if rules:
        rules.write({"active": False})
