# -*- coding: utf-8 -*-
"""Map the material clerk Odoo user zjx to the Kingdee user Chen Zhihao.

Documents validated or created by this Odoo user must name Chen Zhihao
(FUserID 112350) as their Kingdee creator on every account, instead of the
shared material clerk role account (109473). Both production accounts hold the
same FUserID for Chen Zhihao.
"""

from odoo import SUPERUSER_ID, api

ZJX_LOGIN = "zjx"
ZJX_KINGDEE_ID = "112350"
ZJX_KINGDEE_NAME = "Chen Zhihao"


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    if "sn.wsd.kingdee.user.map" not in env:
        return
    user = env["res.users"].sudo().search([("login", "=", ZJX_LOGIN)], limit=1)
    if not user:
        return
    mapping_model = env["sn.wsd.kingdee.user.map"].sudo()
    accounts = env["sn.wsd.kingdee.account"].sudo().search([("active", "=", True)])
    for account in accounts:
        mappings = mapping_model.search([
            ("user_id", "=", user.id),
            ("account_id", "=", account.id),
        ])
        if not mappings:
            continue
        mappings.write({
            "kingdee_user_id": ZJX_KINGDEE_ID,
            "kingdee_user_name": ZJX_KINGDEE_NAME,
            "is_role_account": False,
        })
