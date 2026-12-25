# -*- coding: utf-8 -*-
"""Kingdee identity of an Odoo user (``BOS_User``), per Kingdee account.

A document pushed through the WebAPI is created, modified and audited by the user the
session logs in with, so every bill of the account named the integration account. The
account accepts the **creator** by internal id in the Save payload
(``"FCreatorId": {"FUserId": "<id>"}``), which is what
``sn.wsd.kingdee.user.map`` provides; an account name is not accepted there and
silently falls back to the session user.

``FUserID`` is internal to each account: the same person has a different id in the
account of another company. The mapping is therefore kept per account. An Odoo user
without a Kingdee login account is mapped to a shared role account of its
position.

The modify user and the approver of a document are not settable that way: both follow
the session of the call, so a single integration account writes its own name on every
bill. Giving them the real operator needs one session per person (each user then needs
a Kingdee login account) or a BOS operation plug-in rewriting ``context.UserId``;
neither is part of this module yet, and the SOP says so.

``BOS_User`` has no ``FNumber``: the account identifies a user by ``FUserID``, which is
what the mapping stores. Most of the users of this account have no login account at
all (``FUserAccount`` is blank), which is why the mapping is account data an
administrator maintains rather than a login credential.
"""

from odoo import _, fields, models

USER_FORM_ID = "BOS_User"
USER_QUERY_FIELDS = ("FUserID", "FUserAccount", "FName", "FForbidStatus")


class ResUsers(models.Model):
    """An Odoo user, matched with the user of the account that creates its documents."""

    _inherit = "res.users"

    # Legacy single-account fields, kept so existing databases upgrade without
    # losing the values: the migration moves them into the per-account mapping.
    kingdee_user_id = fields.Char(
        string="Kingdee User ID",
        copy=False,
        groups="base.group_system",
        help="Internal id (FUserID) of the user in Kingdee, the value the push sends as "
             "the creator (FCreatorId) of a document. The account does not accept an "
             "account name there: it would fall back to the integration user.",
    )
    kingdee_user_account = fields.Char(
        string="Kingdee User Account",
        copy=False,
        groups="base.group_system",
        help="Login account (FUserAccount) of the user in Kingdee, kept for reference: "
             "most of the users of this account have none.",
    )
    kingdee_user_map_ids = fields.One2many(
        "sn.wsd.kingdee.user.map", "user_id", string="Kingdee Identities",
        groups="base.group_system",
    )

    def _kingdee_map_users(self):
        """Fill the Kingdee identity of the users that are not mapped yet.

        The mapping is per Kingdee account: a user is matched on its login (which
        is the account of the user) first, then on its name, the only link the
        account offers for an employee based user without a login. A name the
        account holds several times is ambiguous and left for a human: this account
        has doubles (a person and a numeric variant), and a wrong id would print
        somebody else's name on a document.

        Nothing is ever created here: an Odoo user is a login, and the account does
        not own the logins of this database. A user without a Kingdee account of
        its own is left to the role account mapping of the administrator.
        """
        accounts = self.env["sn.wsd.kingdee.account"].sudo().search([
            ("active", "=", True),
        ])
        targets = self.filtered(
            lambda user: user.active and not user.share) if self else self.search([
                ("share", "=", False), ("active", "=", True),
            ])
        mapping_model = self.env["sn.wsd.kingdee.user.map"].sudo()
        client_model = self.env["sn.wsd.kingdee.client"]
        lines = []
        total_filled = 0
        any_problem = False
        for account in accounts:
            company = account.company_ids[:1] or self.env.company
            client = client_model.sudo().with_company(company)
            try:
                rows = list(client.iter_bill_query(
                    USER_FORM_ID, ",".join(USER_QUERY_FIELDS)))
            except Exception as error:  # noqa: BLE001 - report, do not hide other accounts
                any_problem = True
                lines.append(
                    _("Kingdee account %(account)s: could not read the users (%(error)s).")
                    % {"account": account.display_name, "error": error})
                continue
            by_account = {}
            by_name = {}
            for row in rows:
                user_id = str(row.get("FUserID") or "").strip()
                if not user_id or (row.get("FForbidStatus") or "").strip() == "B":
                    continue
                account_name = (row.get("FUserAccount") or "").strip()
                name = (row.get("FName") or "").strip()
                if account_name:
                    by_account[account_name.lower()] = (user_id, account_name, name)
                if name:
                    by_name.setdefault(name, []).append((user_id, account_name, name))

            mapped = {
                mapping.user_id.id for mapping in mapping_model.search([
                    ("account_id", "=", account.id),
                ])
            }
            filled = ambiguous = unknown = 0
            for user in targets:
                if user.id in mapped:
                    continue
                match = by_account.get((user.login or "").lower())
                if not match:
                    candidates = by_name.get((user.name or "").strip()) or []
                    if len(candidates) > 1:
                        ambiguous += 1
                        continue
                    match = candidates[0] if candidates else None
                if not match:
                    unknown += 1
                    continue
                mapping_model.create({
                    "account_id": account.id,
                    "user_id": user.id,
                    "kingdee_user_id": match[0],
                    "kingdee_user_account": match[1] or False,
                    "kingdee_user_name": match[2] or False,
                    "is_role_account": False,
                })
                filled += 1
            total_filled += filled
            any_problem = any_problem or bool(ambiguous)
            lines.append(_(
                "Kingdee account %(account)s: %(filled)s user(s) mapped, "
                "%(ambiguous)s left undecided, %(unknown)s without a match.",
            ) % {
                "account": account.display_name,
                "filled": filled,
                "ambiguous": ambiguous,
                "unknown": unknown,
            })
        if not lines:
            lines.append(_(
                "No active Kingdee account is configured: configure one before "
                "mapping users.",
            ))
            any_problem = True
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success" if total_filled else "warning",
                "title": _("Kingdee"),
                "message": "\n".join(lines),
                "sticky": any_problem,
            },
        }
