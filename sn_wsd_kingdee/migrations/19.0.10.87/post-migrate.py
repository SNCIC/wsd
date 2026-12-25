# -*- coding: utf-8 -*-
"""Move the single-account user mapping to the per-account mapping.

Before this version the Kingdee identity of an Odoo user lived in one pair of
fields (``res.users.kingdee_user_id`` / ``kingdee_user_account``), but the
internal id (``FUserID``) is specific to each Kingdee account. The legacy values
belong to the account of the default company of the database.

The accounts of the production data centers also get a role account (shared
position account) as creator fallback and explicit role-account mappings for the
Odoo users that have no Kingdee login account of their own.
"""

from odoo import SUPERUSER_ID, api

# Role account of each production account, and the role mapping of the Odoo
# logins without a Kingdee account of their own. FUserIDs are the internal user
# ids (BOS_User.FUserID) of each data center, read on 2026-12-25.
ROLE_ACCOUNTS = {
    "ZNDB-ZN": {
        "role": ("719984", "Production Planner"),
        "users": {
            "qsy": ("719984", "Production Planner"),
            "admin": ("16394", "Administrator"),
            "rsgly": ("618946", "HR Administrator"),
            "zjx": ("109473", "Material Clerk"),
            "yh": ("109473", "Material Clerk"),
            "zf": ("109473", "Material Clerk"),
            "ln": ("109473", "Material Clerk"),
            "zj": ("109473", "Material Clerk"),
            "znj": ("109473", "Material Clerk"),
            "wcy": ("16394", "Administrator"),
        },
    },
    "ZNDB-NJ": {
        "role": ("665663", "Production Planner"),
        "users": {
            "qsy": ("665663", "Production Planner"),
            "admin": ("16394", "Administrator"),
            "rsgly": ("602231", "HR Administrator"),
            "zjx": ("109473", "Material Clerk"),
            "yh": ("109473", "Material Clerk"),
            "zf": ("109473", "Material Clerk"),
            "ln": ("109473", "Material Clerk"),
            "zj": ("109473", "Material Clerk"),
            "znj": ("109473", "Material Clerk"),
            "wcy": ("16394", "Administrator"),
            # Active users of the second data center whose FUserID differs from
            # the first one; the other operators of the first account have no
            # active user with this user id and fall back to the role account.
            "zhr": ("100092", "Zhang Hongrui"),
            "cly": ("133433", "Chen Liyang"),
            "db": ("111243", "Deng Bi"),
            "fh": ("111147", "Fang Hui"),
            "hgz": ("111231", "Huang Guozhen"),
            "lk": ("111244", "Liu Kui"),
            "wch": ("111240", "Wu Changhong"),
            "smm": ("665668", "Song Mengmeng"),
            "ydp": ("627976", "Ni Zehui 1"),
            "zqy": ("101556", "Zheng Qingyun"),
        },
    },
}


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    if "sn.wsd.kingdee.user.map" not in env:
        return
    mapping_model = env["sn.wsd.kingdee.user.map"].sudo()
    accounts = env["sn.wsd.kingdee.account"].sudo().search([
        ("active", "=", True),
    ])
    if not accounts:
        return

    # 1. Copy the legacy single-account values into the account of the default
    # company (the account the former mapper read its users from).
    legacy_account = accounts._for_company(env.company) or accounts[:1]
    legacy_users = env["res.users"].sudo().search([
        ("kingdee_user_id", "!=", False),
    ])
    for user in legacy_users:
        kingdee_user_id = (user.kingdee_user_id or "").strip()
        if not kingdee_user_id:
            continue
        if mapping_model.search_count([
            ("account_id", "=", legacy_account.id),
            ("user_id", "=", user.id),
        ]):
            continue
        mapping_model.create({
            "account_id": legacy_account.id,
            "user_id": user.id,
            "kingdee_user_id": kingdee_user_id,
            "kingdee_user_account": user.kingdee_user_account or False,
            "is_role_account": False,
        })

    # 2. Configure the role account of each production account and seed the role
    # mappings of the Odoo users without a Kingdee account.
    for account in accounts:
        seed = ROLE_ACCOUNTS.get((account.code or "").strip())
        if not seed:
            continue
        role_id, role_name = seed["role"]
        if not (account.role_creator_kingdee_id or "").strip():
            account.write({
                "role_creator_kingdee_id": role_id,
                "role_creator_name": role_name,
            })
        for login, (kingdee_user_id, kingdee_user_name) in seed["users"].items():
            user = env["res.users"].sudo().search([("login", "=", login)], limit=1)
            if not user:
                continue
            if mapping_model.search_count([
                ("account_id", "=", account.id),
                ("user_id", "=", user.id),
            ]):
                continue
            mapping_model.create({
                "account_id": account.id,
                "user_id": user.id,
                "kingdee_user_id": kingdee_user_id,
                "kingdee_user_name": kingdee_user_name,
                "is_role_account": True,
            })
