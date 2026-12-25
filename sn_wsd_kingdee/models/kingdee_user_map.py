# -*- coding: utf-8 -*-
"""Kingdee identity of an Odoo user, kept per Kingdee account.

The account identifies a user by its internal id (``FUserID``), which differs
between the accounts of two companies for the same person. An Odoo user without
a Kingdee login account is mapped to a shared role account of its position and
flagged with ``is_role_account``.

A document names its creator (``FCreatorId``) with this ``FUserId``. When an
Odoo user has no mapping on the account, the role account configured on the
account is used, never the WebAPI login user.
"""

from odoo import api, fields, models


class SnWsdKingdeeUserMap(models.Model):
    _name = "sn.wsd.kingdee.user.map"
    _description = "Kingdee User Mapping"
    _order = "account_id, user_id"

    account_id = fields.Many2one(
        "sn.wsd.kingdee.account", string="Kingdee Account", required=True,
        ondelete="cascade", index=True,
    )
    user_id = fields.Many2one(
        "res.users", string="Odoo User", required=True, ondelete="cascade",
        index=True,
    )
    kingdee_user_id = fields.Char(
        string="Kingdee User ID", required=True,
        help="Internal id (FUserID) of the Kingdee user, the value sent as the "
             "creator (FCreatorId) of a document.",
    )
    kingdee_user_account = fields.Char(
        string="Kingdee User Account",
        help="Login account (FUserAccount) of the Kingdee user, kept for reference.",
    )
    kingdee_user_name = fields.Char(
        string="Kingdee User Name",
        help="Display name of the Kingdee user, kept for reference.",
    )
    is_role_account = fields.Boolean(
        string="Role Account",
        help="The mapped Kingdee user is a shared position account, used "
             "because the Odoo user has no Kingdee login account of its own.",
    )

    _check_account_user_unique = models.Constraint(
        "UNIQUE(account_id, user_id)",
        "An Odoo user can have only one Kingdee identity per Kingdee account.",
    )

    @api.depends("user_id", "kingdee_user_id", "kingdee_user_name")
    def _compute_display_name(self):
        for mapping in self:
            mapping.display_name = "%s: %s" % (
                mapping.user_id.display_name or "",
                mapping.kingdee_user_name or mapping.kingdee_user_id or "",
            )

    @api.model
    def _kingdee_mapping_for(self, account, user):
        """Mapping of ``user`` on ``account`` (empty when none is configured)."""
        if not account or not user:
            return self.browse()
        return self.sudo().search([
            ("account_id", "=", account.id),
            ("user_id", "=", user.id),
        ], limit=1)

    @api.model
    def _kingdee_creator_ref_for(self, account, user):
        """``FCreatorId`` value of ``user`` on ``account``, or ``False``.

        The mapping of the user wins; without one the role account configured on
        the account is used. It never falls back to the WebAPI login user.
        """
        mapping = self._kingdee_mapping_for(account, user)
        if mapping:
            user_id = (mapping.kingdee_user_id or "").strip()
            return {"FUserId": user_id} if user_id else False
        role_id = (getattr(account, "role_creator_kingdee_id", "") or "").strip()
        return {"FUserId": role_id} if role_id else False
