# -*- coding: utf-8 -*-
"""Configure the warehouse keeper role account used as material issue approver.

A material issue (``PRD_PickMtrl``) is audited by the warehouse keeper who
validated it in Odoo, not by its creator. When the Odoo validator has no
Kingdee user mapping of its own on the account, or is mapped to a shared role
account, the account falls back to the warehouse keeper role account configured
here instead of the production planner creator role account.

The FUserIDs are the internal user ids (SEC_User.FUserID) read on 2026-12-26:
``100094`` (Zhang Jinchai, warehouse keeper of the first account) and ``111231``
(Huang Guozhen, warehouse keeper of the second account).
"""

from odoo import SUPERUSER_ID, api

ROLE_APPROVERS = {
    "ZNDB-ZN": ("100094", "Zhang Jinchai"),
    "ZNDB-NJ": ("111231", "Huang Guozhen"),
}


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    if "sn.wsd.kingdee.account" not in env:
        return
    Account = env["sn.wsd.kingdee.account"].sudo()
    for code, (kingdee_id, name) in ROLE_APPROVERS.items():
        accounts = Account.search([("code", "=", code)])
        for account in accounts:
            if (account.role_approver_kingdee_id or "").strip():
                continue
            account.write({
                "role_approver_kingdee_id": kingdee_id,
                "role_approver_name": name,
            })
