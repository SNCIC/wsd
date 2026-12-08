# -*- coding: utf-8 -*-
"""Reference lists the account owns: settlement methods and payment conditions.

A supplier carries a settlement method (``FBusinessInfo.FSettleTypeId``) and a
payment condition (``FFinanceInfo.FPayCondition``), both of which point at a
record of the account. The account decides the list - this account has 23
settlement methods (电汇, 银行承兑汇票...) and 14 payment conditions (票到1个月...
预付) - so the lists are mirrored here and the partner picks from them. Inbound
only: creating a settlement method is an accounting decision, not a contact one.
"""

import re

from odoo import Command, _, api, fields, models

from .kingdee_client import PAY_CONDITION_FORM_ID, SETTLE_TYPE_FORM_ID


class SnWsdKingdeeSettleType(models.Model):
    _name = "sn.wsd.kingdee.settle.type"
    _description = "Kingdee Settlement Method"
    _inherit = ["sn.wsd.kingdee.sync.mixin"]
    _order = "kingdee_number"

    _kingdee_form_id = SETTLE_TYPE_FORM_ID
    _kingdee_number_field = False
    _kingdee_query_fields = ("FNumber", "FName", "FDocumentStatus")
    _kingdee_inbound_only = True

    name = fields.Char(string="Name", required=True)
    active = fields.Boolean(
        default=True,
        help="Whether the account holds the method as audited. A settlement method "
             "in another state (created, to re-audit) cannot be referenced by a "
             "supplier: the account clears it on save, so it is kept out of the list.",
    )

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        # The name is the account's: a rename there must rename the option here,
        # while the skeleton leaves an Odoo name alone on update.
        name = ((data or {}).get("FName") or "").strip()
        values = {"active": (data or {}).get("FDocumentStatus") == "C"}
        if name:
            values["name"] = name
        return values

    @api.model
    def _kingdee_import_settle_types(self, filter_string="", limit=0, dry_run=False):
        """Read the settlement methods of the account."""
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            dry_run=dry_run,
            form_id=SETTLE_TYPE_FORM_ID,
        )
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Settlement Methods"))


class SnWsdKingdeePayCondition(models.Model):
    _name = "sn.wsd.kingdee.pay.condition"
    _description = "Kingdee Payment Condition"
    _inherit = ["sn.wsd.kingdee.sync.mixin"]
    _order = "kingdee_number"

    _kingdee_form_id = PAY_CONDITION_FORM_ID
    _kingdee_number_field = False
    _kingdee_query_fields = ("FNumber", "FName", "FDocumentStatus")
    _kingdee_inbound_only = True

    name = fields.Char(string="Name", required=True)
    active = fields.Boolean(
        default=True,
        help="Whether the account holds the condition as audited. An unaudited "
             "condition is not offered and no payment term is created from it.",
    )

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        name = ((data or {}).get("FName") or "").strip()
        values = {"active": (data or {}).get("FDocumentStatus") == "C"}
        if name:
            values["name"] = name
        return values

    @api.model
    def _kingdee_import_pay_conditions(self, filter_string="", limit=0, dry_run=False):
        """Read the payment conditions of the account."""
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            dry_run=dry_run,
            form_id=PAY_CONDITION_FORM_ID,
        )
        if not dry_run:
            # The condition is chosen in Odoo through the vendor payment terms of
            # the contact, so every condition of the account needs a term to offer.
            self._kingdee_ensure_payment_terms()
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Payment Conditions"))

    @api.model
    def _kingdee_condition_days(self, name):
        """Days of credit a condition name stands for (票到4个月 -> 120).

        ``None`` for the amount-based condition (多到期日（按金额）), which an Odoo
        term cannot express: its lines are percent lines adding up to 100%.
        """
        text = (name or "").strip()
        if not text or "多到期日" in text:
            return None
        months = re.search(r"(\d+)\s*个?月", text)
        if months:
            return int(months.group(1)) * 30
        return 0

    @api.model
    def _kingdee_ensure_payment_terms(self):
        """Give every payment condition of the account an Odoo payment term.

        A vendor's condition is chosen as its **Odoo payment terms**: the account's
        list is not duplicated on the contact. A condition without a term would
        leave the vendor nothing to pick, so a missing term is created as 100% /
        30 days per month of the name. A term carrying the same number or the same
        name is claimed, never duplicated.
        """
        Term = self.env["account.payment.term"].sudo()
        for condition in self.search([]):
            number = (condition.kingdee_number or "").strip()
            if not number:
                continue
            if Term.search_count([("kingdee_pay_condition_number", "=", number)]):
                continue
            term = Term.search([
                ("name", "=", condition.name),
                ("kingdee_pay_condition_number", "=", False),
            ], limit=1)
            if term:
                term.write({"kingdee_pay_condition_number": number})
                continue
            days = self._kingdee_condition_days(condition.name)
            if days is None:
                continue
            Term.create({
                "name": condition.name,
                "kingdee_pay_condition_number": number,
                "line_ids": [Command.create({
                    "value": "percent",
                    "value_amount": 100.0,
                    "nb_days": days,
                    "delay_type": "days_after",
                })],
            })
