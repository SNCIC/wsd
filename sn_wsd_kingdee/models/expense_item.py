# -*- coding: utf-8 -*-
"""Kingdee expense items (``BD_Expense``) mirrored for the expense payable bill.

The account owns the list of expense items a 费用应付单 line names
(``FCOSTID``): 零星材料, 修理费, 差旅费 and so on. It keeps the item's
``FNumber`` and ``FName``; the payable payload sends the number and the operator
picks the item in Odoo by its code or its name.

Inbound only: an expense item is an accounting classification of the account, so
it is read from Kingdee and never created there from Odoo. The list is refreshed
from the synchronization console like the other reference lists
(``sn.wsd.kingdee.settle.type`` / ``sn.wsd.kingdee.pay.condition``).
"""

from odoo import _, api, fields, models

from .kingdee_client import EXPENSE_FORM_ID

# Fields read from BD_Expense (fields_master.csv, 账套版). The account marks
# FName, FCalCoefficient, FDisType and FCalBasis as required on create; the
# coefficient and the two allocation codes are filled by the account on its own
# records and are not needed by the payable line, so only the identity, the
# state and the disable flag are mirrored.
KINGDEE_EXPENSE_FIELDS = (
    "FNumber",
    "FName",
    "FDocumentStatus",
    "FForbidStatus",
    "FCurrencyID.FNumber",
    "FUnitID.FNumber",
)


class SnExpenseItem(models.Model):
    """An expense item of the account (``BD_Expense``)."""

    _name = "sn.expense.item"
    _description = "Kingdee Expense Item"
    _inherit = ["sn.wsd.kingdee.sync.mixin"]
    _order = "kingdee_number, name"
    _rec_names_search = ["name", "kingdee_number"]

    _kingdee_form_id = EXPENSE_FORM_ID
    _kingdee_query_fields = KINGDEE_EXPENSE_FIELDS
    # The account owns the list: nothing is written back.
    _kingdee_inbound_only = True
    # No Odoo field mirrors the number besides kingdee_number.
    _kingdee_number_field = False

    name = fields.Char(string="Name", required=True)
    active = fields.Boolean(
        string="Active",
        default=True,
        help="Whether the account holds the item as audited. An unaudited item "
             "does not appear in the selection of a payable line.",
    )

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        """Write the account's name and audited state on the Odoo record.

        The import skeleton leaves an existing name alone (it is the Odoo name of
        a master record); an expense item has no other name, so the account's
        ``FName`` is the value to display and to search by.
        """
        name = ((data or {}).get("FName") or "").strip()
        values = {
            "active": ((data or {}).get("FDocumentStatus") == "C"
                       and (data or {}).get("FForbidStatus") != "B"),
        }
        if name:
            values["name"] = name
        return values

    @api.model
    def _kingdee_import_expense_items(self, filter_string="", limit=0, dry_run=False):
        """Read the expense items of the account (console action)."""
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            dry_run=dry_run,
            form_id=EXPENSE_FORM_ID,
        )
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Expense Items"))
