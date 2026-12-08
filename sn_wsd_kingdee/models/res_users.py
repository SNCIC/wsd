# -*- coding: utf-8 -*-
"""Kingdee identity of an Odoo user (``BOS_User``).

A document pushed through the WebAPI is created, modified and audited by the user the
session logs in with, so every bill of the account named the integration account. The
account accepts the **creator** by internal id in the Save payload
(``"FCreatorId": {"FUserId": "<id>"}``), which is what this mapping provides; an
account name is not accepted there and silently falls back to the session user.

The modify user and the approver of a document are not settable that way: both follow
the session of the call, so a single integration account writes its own name on every
bill. Giving them the real operator needs one session per person (each user then needs
a Kingdee login account) or a BOS operation plug-in rewriting ``context.UserId``;
neither is part of this module yet, and the SOP says so.

``BOS_User`` has no ``FNumber``: the account identifies a user by ``FUserID``, which is
what ``kingdee_user_id`` stores. Most of the users of this account have no login
account at all (``FUserAccount`` is blank), which is why the mapping is a pair of
fields an administrator maintains rather than a login credential.
"""

from odoo import _, api, fields, models

USER_FORM_ID = "BOS_User"
USER_QUERY_FIELDS = ("FUserID", "FUserAccount", "FName", "FForbidStatus")


class ResUsers(models.Model):
    """An Odoo user, matched with the user of the account that creates its documents."""

    _inherit = "res.users"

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

    @api.model
    def _kingdee_map_users(self):
        """Fill the Kingdee identity of the users that are not mapped yet.

        A user is matched on its login (which is the account of the user) first, then
        on its name, the only link the account offers for an employee based user
        without a login. A name the account holds several times is ambiguous and left
        for a human: this account has doubles (``倪泽慧`` and ``倪泽慧1``), and a wrong
        id would print somebody else's name on a document.

        Nothing is ever created here: an Odoo user is a login, and the account does not
        own the logins of this database.
        """
        client = self.env["sn.wsd.kingdee.client"]
        by_account = {}
        by_name = {}
        for row in client.iter_bill_query(USER_FORM_ID, ",".join(USER_QUERY_FIELDS)):
            user_id = str(row.get("FUserID") or "").strip()
            if not user_id or (row.get("FForbidStatus") or "").strip() == "B":
                continue
            account = (row.get("FUserAccount") or "").strip()
            name = (row.get("FName") or "").strip()
            if account:
                by_account[account.lower()] = (user_id, account)
            if name:
                by_name.setdefault(name, []).append((user_id, account))

        filled = ambiguous = unknown = 0
        for user in self.search([("share", "=", False), ("active", "=", True)]):
            if (user.kingdee_user_id or "").strip():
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
            user.write({
                "kingdee_user_id": match[0],
                "kingdee_user_account": match[1] or False,
            })
            filled += 1
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success" if filled else "warning",
                "title": _("Kingdee"),
                "message": _(
                    "%(filled)s user(s) mapped with a Kingdee user id. %(ambiguous)s "
                    "left undecided because the account holds the name several times, "
                    "%(unknown)s without a match in the account.",
                ) % {"filled": filled, "ambiguous": ambiguous, "unknown": unknown},
                "sticky": bool(ambiguous),
            },
        }
