# -*- coding: utf-8 -*-
"""Map the Odoo material clerk yh to the Kingdee user Zhang Jinchai.

On the first production account (ZNDB-ZN) purchase receipts validated by this
Odoo user must name Zhang Jinchai (FUserID 100094) as their Kingdee creator,
instead of the board meter warehouse keeper shared account (815407).

The second production account does not hold the 815407 account and keeps its
existing mapping.
"""

from odoo import SUPERUSER_ID, api

YH_LOGIN = "yh"
YH_KINGDEE_ID = "100094"
YH_KINGDEE_NAME = "Zhang Jinchai"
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
            "is_role_account": False,
        })
