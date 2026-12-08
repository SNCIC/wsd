# -*- coding: utf-8 -*-
"""Reference lists the account owns: settlement methods and payment conditions.

A supplier carries a settlement method (``FBusinessInfo.FSettleTypeId``) and a
payment condition (``FFinanceInfo.FPayCondition``), both of which point at a
record of the account. The account decides the list - this account has 23
settlement methods (电汇, 银行承兑汇票...) and 14 payment conditions (票到1个月...
预付) - so the lists are mirrored here and the partner picks from them. Inbound
only: creating a settlement method is an accounting decision, not a contact one.
"""

from odoo import _, api, fields, models

from .kingdee_client import PAY_CONDITION_FORM_ID, SETTLE_TYPE_FORM_ID


class SnWsdKingdeeSettleType(models.Model):
    _name = "sn.wsd.kingdee.settle.type"
    _description = "Kingdee Settlement Method"
    _inherit = ["sn.wsd.kingdee.sync.mixin"]
    _order = "kingdee_number"

    _kingdee_form_id = SETTLE_TYPE_FORM_ID
    _kingdee_number_field = False
    _kingdee_query_fields = ("FNumber", "FName")
    _kingdee_inbound_only = True

    name = fields.Char(string="Name", required=True)

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        # The name is the account's: a rename there must rename the option here,
        # while the skeleton leaves an Odoo name alone on update.
        name = ((data or {}).get("FName") or "").strip()
        return {"name": name} if name else {}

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
    _kingdee_query_fields = ("FNumber", "FName")
    _kingdee_inbound_only = True

    name = fields.Char(string="Name", required=True)

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        name = ((data or {}).get("FName") or "").strip()
        return {"name": name} if name else {}

    @api.model
    def _kingdee_import_pay_conditions(self, filter_string="", limit=0, dry_run=False):
        """Read the payment conditions of the account."""
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            dry_run=dry_run,
            form_id=PAY_CONDITION_FORM_ID,
        )
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Payment Conditions"))
