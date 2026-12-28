# -*- coding: utf-8 -*-
"""Map the Odoo material clerk yh to the board meter warehouse keeper account.

On the first production account (ZNDB-ZN) this Odoo user validates storage
receipts whose goods are stored in the board meter component warehouse; the
Kingdee creator of those purchase receipts is the board meter warehouse keeper
shared account (FUserID 815407), not the generic material clerk role account.

The second production account does not hold that warehouse keeper account, so
its mapping is left unchanged.
"""

from odoo import SUPERUSER_ID, api

YH_LOGIN = "yh"
YH_KINGDEE_ID = "815407"
YH_KINGDEE_NAME = "Board Meter Warehouse Keeper"
TARGET_ACCOUNT_CODE = "ZNDB-ZN"


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    if "sn.wsd.kingdee.user.map" not in env:
        return
    user = env["res.users"].sudo().search([("login", "=", YH_LOGIN)], limit=1)
    if not user:
        return
    account = env["sn.wsd.kingdee.account"].sudo().search([
        ("code", "=", TARGET_ACCOUNT_CODE),
        ("active", "=", True),
    ], limit=1)
    if not account:
        return
    mappings = env["sn.wsd.kingdee.user.map"].sudo().search([
        ("user_id", "=", user.id),
        ("account_id", "=", account.id),
    ])
    if mappings:
        mappings.write({
            "kingdee_user_id": YH_KINGDEE_ID,
            "kingdee_user_name": YH_KINGDEE_NAME,
            "is_role_account": True,
        })
