# -*- coding: utf-8 -*-
"""Skeleton of a **document** pushed to Kingdee (bill, not master data).

A master record is identified by an ``FNumber`` and can be saved again and again:
saving it twice is the same record. A document is different in four ways, and each
one is handled here rather than in every adapter:

* **Identity is the document number** (``FBillNo``), taken from the Odoo document
  name. Saving the same number again updates the document instead of creating a
  second one, which is what makes a retry safe.
* **A document that is only saved does not move anything.** The account books the
  stock and the cost when the document is *audited*, so a push runs Save, then
  Submit, then Audit (``auto_audit`` on the mapping row). An audit refused because
  the document already reached that state is not an error.
* **The account's mandatory fields are account data**: organizations, owner and
  keeper types, stock statuses, warehouse keeper and acceptance employee, bill type
  and other operation type. They come from the account row and the mapping row, and
  a missing one is reported *before* the call (``_kingdee_bill_check_ready()``)
  instead of coming back as an opaque Kingdee error.
* **A push must be provable.** After the audit the document is read back and its
  number, status and amount are compared with what was sent: the acceptance
  criteria of the migration ("回读逐字段一致", "推送成功率 100%") need that evidence,
  and the daily report is built from it.

Push happens after the business transaction commits (``_kingdee_defer_push()``):
a Kingdee outage must never roll back a validated transfer, and an Odoo rollback
must never leave a Kingdee document behind. The fallback is the scheduled action,
which retries the failed documents with a growing delay.
"""

import json
import logging
from datetime import timedelta

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError
from psycopg2 import errors as psycopg_errors

from .kingdee_attachment import ATTACHMENT_RETRY_DELAYS
from .kingdee_client import MATERIAL_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES

_logger = logging.getLogger(__name__)

# Back-off of a failed push, in minutes, indexed on the attempt number. A document
# that keeps failing stops being retried after the last step and waits for a human:
# the migration reports the failures of the day, it does not hammer the account.
RETRY_DELAYS = (10, 30, 120, 360, 1440)

# Audit answers that mean "the document already is where we want it". The account
# words them in Chinese; the SDK does not give a machine readable code for them.
BENIGN_ACTION_ERRORS = (
    "已提交", "已经提交", "已审核", "已经审核", "重复提交", "重复审核",
    "只有暂存、创建和重新审核的数据才允许提交",
    "already submitted", "already audited",
)

# Save answers when the document number already exists in the account. The document
# was created by a previous call whose Odoo write-back was lost (typically a
# concurrent update of the source record); the push then adopts the existing copy
# instead of reporting a duplicate number forever.
DUPLICATE_NUMBER_ERRORS = (
    "编码唯一", "已经被使用", "编码已存在", "编码重复",
    "编号已存在", "编号重复", "已经存在", "already been used",
    "already exists", "duplicate",
)

# Quantity field of each document kind, read from the account metadata. They differ
# on purpose: a purchase receipt counts ``FRealQty`` (实收), a purchase order
# ``FQty`` (采购数量), a purchase return ``FRMREALQTY`` (实退), a material issue
# ``FActualQty`` (实发). Sending the wrong one is accepted and books nothing.
QTY_FIELDS = {
    "purchase_requisition": "FReqQty",
    "purchase_order": "FQty",
    "receive_bill": "FActReceiveQty",
    "inspection": "FInspectQty",
    "receipt": "FRealQty",
    "vendor_return": "FRMREALQTY",
    "sale_order": "FQty",
    "delivery": "FRealQty",
    "sale_return": "FRealQty",
    "other_in": "FQty",
    "other_out": "FQty",
    "internal_transfer": "FQty",
    "production_order": "FQty",
    "subcontract_order": "FQty",
    "subcontract_purchase_order": "FQty",
    "subcontract_issue": "FActualQty",
    "subcontract_receive_bill": "FActReceiveQty",
    "subcontract_receipt": "FRealQty",
    "mes_issue": "FActualQty",
    "mes_over_pick": "FActualQty",
    "mes_return": "FQty",
    "mes_fg_receipt": "FRealQty",
}


# Sync states of a document the account holds, i.e. the ones a cancellation has
# something to settle there. A document that was never pushed has no copy to void;
# a document whose push failed after the account had already saved it still has one,
# which is why ``error`` is included (the void checks the number before calling).
PUSHED_STATES = ("saved", "submitted", "audited", "modified", "error")

# What the account does with the copy of a cancelled document, as the mapping row
# configures it: void it, delete it, or close the whole document.
CANCEL_ACTIONS = ("cancel", "delete", "close")

# Refusal of the account that means "this document cannot be reversed through the
# API": an audited document bound to an approval workflow is refused an un-audit
# ("attached to a workflow instance") and a delete ("only a draft, a created or a
# re-audited document can be deleted"), measured on P00331 and on the price lists.
# Closing is a business operation, which a workflow does not block, so a
# cancellation falls back to it instead of failing. The token is the account's own
# wording, which the SDK does not give a machine readable code for.
WORKFLOW_ERRORS = ("工作流", "workflow instance")

# Forms of the account that publish no BillClose / BillUnClose operation: a
# workflow refusal cannot fall back to closing the document there.
NO_BILL_CLOSE_FORMS = ("PUR_ReceiveBill", "QM_InspectBill", "STK_InStock")

# Whole-document close operations published by the account. Most documents use
# BillClose / BillUnClose, the sales order publishes them under the YL prefix
# (YLBillClose / YLUnBillClose): calling BillClose on SAL_SaleOrder is refused by
# the account with "no such interface" (S00225, 2026-12-28).
BILL_CLOSE_OPERATIONS = {
    "SAL_SaleOrder": ("YLBillClose", "YLUnBillClose"),
}

# Unit prices are derived from the rounded amounts of a line while Kingdee derives
# its own price from the tax included price: rounding an amount to cents moves the
# derived price by up to half a cent per unit (23 / 1.13 = 20.353982 where
# 122.12 / 6 = 20.353333). The read-back compares unit prices with that rounding
# headroom; amounts keep their cent tolerance.
PRICE_READBACK_TOLERANCE = 0.011


class SnWsdKingdeeBillMixin(models.AbstractModel):
    """A document pushed to Kingdee: identity, lifecycle, verification, retry."""

    _name = "sn.wsd.kingdee.bill.mixin"
    _inherit = ["sn.wsd.kingdee.sync.mixin"]
    _description = "Kingdee Pushed Document"

    # Kind of document, see sn.wsd.kingdee.bill.map.BILL_KINDS.
    _kingdee_bill_kind_default = None

    kingdee_push_attempts = fields.Integer(
        string="Push Attempts", default=0, readonly=True, copy=False,
        help="Failed pushes since the last success. The delay before the next "
             "attempt grows with it.",
    )
    kingdee_next_retry_at = fields.Datetime(
        string="Next Retry", readonly=True, copy=False,
        help="A failed document is retried by the scheduled action from this time.",
    )
    kingdee_pushed_at = fields.Datetime(string="Pushed At", readonly=True, copy=False)
    kingdee_verified_at = fields.Datetime(
        string="Verified At", readonly=True, copy=False,
        help="Time of the read-back that matched the document that was sent.",
    )
    kingdee_pushed_qty = fields.Float(
        string="Pushed Quantity", readonly=True, copy=False, digits=(16, 4),
        help="Quantity read back from Kingdee, compared with the Odoo one.",
    )
    kingdee_pushed_amount = fields.Float(
        string="Pushed Amount", readonly=True, copy=False, digits=(16, 4),
        help="Amount read back from Kingdee, compared with the Odoo one.",
    )
    kingdee_skip_push = fields.Boolean(
        string="Exclude from Kingdee Push", copy=False,
        help="Leave the document out of the automatic and the bulk push, e.g. a "
             "document that was entered in Kingdee by hand before the "
             "synchronization of its kind was switched on. Uncheck it to send "
             "this document deliberately.",
    )
    kingdee_change_seq = fields.Integer(
        string="Kingdee Change Sequence", default=0, readonly=True, copy=False,
        help="Counts the changes made after the push; a push that finishes while a "
             "newer change is waiting keeps the document pending instead of "
             "marking it synchronized.",
    )

    # ------------------------------------------------------------------
    # Identity of the document
    # ------------------------------------------------------------------
    def _kingdee_bill_kind(self):
        """Business kind of the document, used to find its mapping row."""
        self.ensure_one()
        if self._kingdee_bill_kind_default:
            return self._kingdee_bill_kind_default
        raise NotImplementedError("_kingdee_bill_kind() must be implemented")

    def _kingdee_number(self):
        """``FBillNo`` of the document: the Odoo name, so a retry updates it.

        Keeping the Odoo name makes the two systems reconcilable line by line: the
        double entry month of the migration asks for exactly that ("两边单号互相
        备注"), and the number stays unique per kind.
        """
        self.ensure_one()
        return (self.kingdee_number or self.name or "").strip()

    def _kingdee_status_number_field(self):
        """A document is identified by ``FBillNo``, never by ``FNumber``.

        The account refuses a query on ``FNumber`` for a document object at all,
        so a status read, a delete or a cancellation has to name the field the
        document really carries.
        """
        return "FBillNo"

    def _kingdee_number_document_date(self):
        """Date the numbering rule reads for this document kind."""
        self.ensure_one()
        if "date_approve" in self._fields or "date_order" in self._fields:
            return (getattr(self, "date_approve", False)
                    or getattr(self, "date_order", False))
        if "scheduled_date" in self._fields or "date_done" in self._fields:
            return (getattr(self, "scheduled_date", False)
                    or getattr(self, "date_done", False))
        if "date_start" in self._fields:
            return self.date_start
        if "date" in self._fields:
            return self.date
        return self.create_date

    def _kingdee_ensure_rule_number(self, map_row):
        """Align a never-pushed document with its numbering rule before Save."""
        self.ensure_one()
        if (self.kingdee_master_id or (self.kingdee_number or "").strip()
                or self.kingdee_sync_state not in KINGDEE_PENDING_STATES):
            return False
        return self.env["sn.wsd.kingdee.number.rule"].sudo(
        )._sn_ensure_document_number(
            self, map_row.form_id, map_row.bill_type_number,
            document_date=self._kingdee_number_document_date(),
            target_field="name")

    def _kingdee_force_next_rule_number(self, map_row):
        """Allocate a fresh rule number after the account reported a collision."""
        self.ensure_one()
        if (self.kingdee_master_id or (self.kingdee_number or "").strip()
                or self.kingdee_sync_state not in KINGDEE_PENDING_STATES):
            return False
        return self.env["sn.wsd.kingdee.number.rule"].sudo(
        )._sn_ensure_document_number(
            self, map_row.form_id, map_row.bill_type_number,
            document_date=self._kingdee_number_document_date(),
            target_field="name", force_new=True, force_sync=True)

    def _kingdee_is_cancelled(self):
        """Whether the business document is cancelled.

        A cancelled document is never pushed: its copy is voided, deleted or closed
        in the account instead (see ``_kingdee_void_document()``). The concrete
        model answers with its own state field.
        """
        return False

    def _kingdee_bill_map(self):
        """Active mapping row of this document kind."""
        self.ensure_one()
        map_row = self.env["sn.wsd.kingdee.bill.map"]._for_kind(
            self._kingdee_bill_kind(), self._name)
        if not map_row:
            raise UserError(_(
                "%(document)s has no active Kingdee mapping: configure the document "
                "kind %(kind)s in Kingdee > Documents.",
            ) % {
                "document": self.display_name,
                "kind": self._kingdee_bill_kind(),
            })
        return map_row

    def _kingdee_form(self, form_id=None):
        """Kingdee object of this document (the mapping row decides)."""
        if form_id:
            return form_id
        return self._kingdee_bill_map().form_id

    def _kingdee_active_form(self):
        """Object a call of this document targets: the mapping row of its kind.

        A document binds no object on the model (several kinds share the same Odoo
        model), so the object is read from the record instead of a class attribute.
        Every caller (status, unlink, visibility) then works on a record that was
        pushed, which always has a mapping row.
        """
        form = super()._kingdee_active_form()
        if form or not self:
            return form
        return self._kingdee_bill_map().form_id

    # ------------------------------------------------------------------
    # Account values and reference helpers
    # ------------------------------------------------------------------
    def _kd_account(self):
        """Kingdee account of the company of the document.

        Read as superuser: the account holds the API secret, so it is readable by
        the administrators only (``base.group_system``) and an internal user who
        confirms a document must not be refused. Only derived values leave this
        helper (organization, currency, stock status and default numbers), never
        the credentials, and ``_for_company()`` still restricts the result to the
        companies of the document.
        """
        company = self.company_id or self.env.company
        return self.env["sn.wsd.kingdee.account"].sudo()._for_company(company)

    def _kd_org(self, kind="create"):
        account = self._kd_account()
        if account:
            return account._org_number(kind)
        return self.env[CLIENT_MODEL].get_default_org(kind)

    @staticmethod
    def _kd_ref(number):
        """Reference to a Kingdee record by its number, or False.

        A reference is always sent by number: an internal id works in the test
        account and fails in production (SOP well known trap 3).
        """
        number = (number or "").strip() if isinstance(number, str) else number
        return {"FNumber": number} if number else False

    @staticmethod
    def _kd_ref_number(value):
        """Number of a Kingdee reference returned by a read-back."""
        if isinstance(value, dict):
            return str(value.get("Number") or value.get("FNumber") or "").strip()
        return str(value or "").strip()

    @staticmethod
    def _kd_float(*values):
        """First numeric value among ``values``, or ``0.0``."""
        for value in values:
            if value in (None, False, ""):
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return 0.0

    @staticmethod
    def _kd_put(values, key, value):
        """Write ``key`` in ``values`` unless the value would be empty."""
        if value in (None, False, "", []):
            return values
        values[key] = value
        return values

    @staticmethod
    def _kd_readback_float(entry, *keys):
        """First numeric value of a read-back entry among ``keys``."""
        for key in keys:
            value = entry.get(key)
            if value in (None, False, ""):
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return 0.0

    def _kd_uom_number(self, uom):
        number = (getattr(uom, "kingdee_number", False) or "").strip()
        if number:
            return number
        return self.env[CLIENT_MODEL].get_unit_number()

    def _kd_partner_number(self, partner, role="customer"):
        """Kingdee number of a partner, in the role of the document.

        A partner is both a customer and a supplier and the account numbers the two
        roles independently, so the role decides which field is read. The supplier
        role only uses its own link: falling back to the reference of a customer
        would send the customer number as ``FSupplierId``, which the account cannot
        resolve and reports as an empty supplier (P00369).
        """
        if not partner:
            return ""
        if role == "supplier":
            return (getattr(partner, "kingdee_supplier_number", False) or "").strip()
        number = (getattr(partner, "kingdee_number", False) or "").strip()
        return number or (partner.ref or "").strip() or (partner.name or "").strip()

    @staticmethod
    def _kd_product_number(product):
        """Kingdee number of a product: the variant, then its template."""
        if not product:
            return ""
        number = (getattr(product, "kingdee_number", False) or "").strip()
        if number:
            return number
        template = product.product_tmpl_id
        return (getattr(template, "kingdee_number", False) or "").strip() \
            or (product.default_code or "").strip()

    @staticmethod
    def _kd_stock_number(location):
        """Kingdee warehouse (BD_STOCK) number of an Odoo location.

        The account mirrors a **warehouse** as an internal location carrying its
        Kingdee number (``sn_wsd_kingdee.models.stock_location``), while a document
        points at a sub location. The push mapping is read on
        ``kingdee_stock_number`` first: several Odoo locations can map to the same
        Kingdee warehouse (a warehouse root, its line-side stores and their pending
        areas). The unique master-data link ``kingdee_number`` is the fallback, then
        the parents.
        """
        depth = 0
        while location and depth < 12:
            number = (getattr(location, "kingdee_stock_number", False)
                      or getattr(location, "kingdee_number", False) or "").strip()
            if number:
                return number
            location = location.location_id
            depth += 1
        return ""

    @staticmethod
    def _kd_lot_number(lot):
        """Kingdee batch number of a lot: its **name**.

        ``stock.lot.kingdee_number`` holds ``<material>|<batch>`` (a batch number is
        only unique per material), which is not what ``FLot`` expects.
        """
        return (lot.name or "").strip() if lot else ""

    def _kd_stock_status(self, lot=None):
        """Stock status of a line: available, waiting for a decision or frozen."""
        account = self._kd_account()
        if account:
            return account._stock_status_for(lot)
        return "KCZT01_SYS"

    def _kd_employee_number(self, employee=None, role="employee"):
        """Kingdee number of the employee who handled the document.

        The migration asks for the handler of the document, not a fixed value: the
        employee of the document wins, then the default of the account, and an empty
        value is only refused when the field is mandatory.

        The number is read as superuser: the field belongs to the HR group, and the
        operator who validates a transfer or confirms an order has no business having
        the HR rights. Reading it in the environment of that operator went through
        ``hr.employee.public``, which refused the fields of the synchronization.
        """
        number = (getattr(employee.sudo(), "kingdee_number", False) or "").strip() \
            if employee else ""
        if number:
            return number
        account = self._kd_account()
        if not account:
            return ""
        if role == "stocker":
            return (account.default_stocker_number or "").strip()
        if role == "salesman":
            return (account.default_salesman_number or "").strip()
        return (account.default_employee_number or "").strip()

    def _kd_department_number(self, department=None):
        number = (getattr(department, "kingdee_number", False) or "").strip() if department else ""
        if number:
            return number
        account = self._kd_account()
        return (account.default_department_number or "").strip() if account else ""

    def _kd_sales_department_number(self, department=None):
        number = self._kd_department_number(department)
        if number:
            return number
        account = self._kd_account()
        return (account.default_sales_dept_number or "").strip() if account else ""

    @staticmethod
    def _kd_date(value):
        """Kingdee writes a date as ``YYYY-MM-DD``."""
        return value.strftime("%Y-%m-%d") if value else ""

    @staticmethod
    def _kd_datetime(value):
        return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""

    def _kd_line_unit_prices(self, line, quantity):
        """Unit prices of an order line, the way the account reads them.

        ``FPrice`` is a price **without** tax and ``FTaxPrice`` the same price with
        its tax. Both are taken from the amounts Odoo already computed for the line
        instead of being derived from the tax rate: this database records its prices
        tax included (``res.company.account_price_include``), so ``line.price_unit``
        already is a taxed price and multiplying it by the rate again books the tax
        twice. A document pushed that way holds a price, a tax amount and a total
        that contradict each other (see the P00270 correction in the SOP).
        """
        if not quantity:
            return 0.0, 0.0
        return (
            round(line.price_subtotal / quantity, 6),
            round(line.price_total / quantity, 6),
        )

    def _kingdee_bill_qty_amount(self):
        """Quantity and amount a read-back is compared with."""
        return 0.0, 0.0

    def _kingdee_bill_amounts(self):
        """``(amount, total)`` of the document, for the read-back comparison.

        Left to ``(None, None)`` by the kinds of document that carry no amount: a
        transfer compares its quantity only.
        """
        return None, None

    def _kingdee_readback_amounts(self, data):
        """Same two amounts, as read back from a document of the account."""
        return None, None

    def _kingdee_bill_unit_prices(self):
        """Per-line ``(price, tax_price)`` the document is sent with, or ``None``.

        The order is the order of the lines in the payload: comparing them with the
        read-back needs the two lists to line up one to one.
        """
        return None

    def _kingdee_readback_unit_prices(self, data):
        """Same pairs as the account holds them on the read-back, or ``None``."""
        return None

    def _kingdee_bill_tax_rates(self):
        """Per-line tax rates (percent) the document is sent with, or ``None``.

        Same order as ``_kingdee_bill_unit_prices()``: a tax rate change can keep
        the total amount unchanged (13% removed from a taxed price), so the rates
        are proved separately from the amounts.
        """
        return None

    def _kingdee_readback_tax_rates(self, data):
        """Per-line tax rates the account holds on the read-back, or ``None``."""
        return None

    def _kingdee_tax_rate_difference(self, data):
        """Message for tax rates the account does not hold as they were sent."""
        expected = self._kingdee_bill_tax_rates()
        read = self._kingdee_readback_tax_rates(data)
        if expected is None or read is None or len(expected) != len(read):
            return ""
        for index, (sent_rate, read_rate) in enumerate(zip(expected, read), start=1):
            if abs(read_rate - sent_rate) > 0.0005:
                return _(
                    "The tax rate of line %(line)s differs from what was sent: sent "
                    "%(sent)s%%, Kingdee holds %(read)s%%."
                ) % {
                    "line": index,
                    "sent": round(sent_rate, 4),
                    "read": round(read_rate, 4),
                }
        return ""

    def _kingdee_price_difference(self, data):
        """Message for unit prices the account does not hold as they were sent."""
        expected = self._kingdee_bill_unit_prices()
        read = self._kingdee_readback_unit_prices(data)
        if expected is None or read is None or len(expected) != len(read):
            return ""
        for index, ((sent_price, sent_tax), (read_price, read_tax)) in enumerate(
                zip(expected, read), start=1):
            if (abs(read_price - sent_price) > PRICE_READBACK_TOLERANCE
                    or abs(read_tax - sent_tax) > PRICE_READBACK_TOLERANCE):
                return _(
                    "The unit price of line %(line)s differs from what was sent: "
                    "sent %(sent)s + tax = %(sent_tax)s, Kingdee holds %(read)s + "
                    "tax = %(read_tax)s."
                ) % {
                    "line": index,
                    "sent": round(sent_price, 6),
                    "sent_tax": round(sent_tax, 6),
                    "read": round(read_price, 6),
                    "read_tax": round(read_tax, 6),
                }
        return ""

    def _kingdee_store_readback(self, data):
        """Keep values of the read-back the document needs later (hook).

        A sales order stores the internal id of its Kingdee lines here: a delivery
        notice names them as its source (``FSOEntryId``), which is what makes the
        order show the notice.
        """
        return

    def _kingdee_bill_entry_count(self):
        """Number of lines the document is sent with (``None`` when unknown)."""
        return None

    def _kingdee_readback_entry_count(self, data):
        """Number of lines the read-back holds (``None`` when unknown)."""
        return None

    def _kingdee_amount_difference(self, data):
        """Message describing amounts the account does not hold as they were sent.

        The read-back of a document used to rewrite the values of the Odoo document
        without comparing anything, so a wrong unit price travelled unnoticed. An
        amount the account recomputed from a price of its own (a taxed price sent as
        a tax excluded one, for instance) is reported here instead.
        """
        expected = self._kingdee_bill_amounts()
        read = self._kingdee_readback_amounts(data)
        messages = []
        if None not in expected and None not in read:
            if abs(read[0] - expected[0]) > 0.01 or abs(read[1] - expected[1]) > 0.01:
                messages.append(_(
                    "The amounts read back from Kingdee differ from the document: sent "
                    "%(expected)s + tax = %(expected_total)s, Kingdee holds %(read)s + tax = "
                    "%(read_total)s."
                ) % {
                    "expected": round(expected[0], 2),
                    "expected_total": round(expected[1], 2),
                    "read": round(read[0], 2),
                    "read_total": round(read[1], 2),
                })
        price_difference = self._kingdee_price_difference(data)
        if price_difference:
            messages.append(price_difference)
        tax_difference = self._kingdee_tax_rate_difference(data)
        if tax_difference:
            messages.append(tax_difference)
        return " ".join(messages)

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def _kd_owner(self, account):
        """Owner of the goods: the organization itself, referenced by its number."""
        return self._kd_ref(self._kd_org("create"))

    def _kd_owner_type(self, account, keeper=False):
        """Owner or keeper type of the lines (the account chooses the wording)."""
        if not account:
            return "BD_KeeperOrg" if keeper else "BD_OwnerOrg"
        return account.keeper_type if keeper else account.owner_type

    def _kingdee_bill_parts(self, kind, map_row, account):
        """Fields of the document, keyed by Kingdee name (implemented per model)."""
        raise NotImplementedError("_kingdee_bill_parts() must be implemented")

    def _kingdee_enrich_bill_payload(self, client, payload):
        """Complete a payload with values read from the account (hook)."""
        return payload

    def _kingdee_payload(self, client):
        """``Save`` model of the document, for the shared save action."""
        return self._kingdee_bill_payload(client)

    def _kd_creator_candidates(self):
        """Odoo users that may be the real operator of the document, in order.

        A document is usually created by its operator; a document generated by
        the system (a receipt created when an order is confirmed, a requisition
        created by the planner) names the operator on its business fields, which
        the adapters add here. The system user itself is always skipped.
        """
        self.ensure_one()
        return [self.create_uid]

    def _kd_approver_candidates(self):
        """Odoo users whose Kingdee identity is the document approver."""
        self.ensure_one()
        return []

    def _kd_approver_is_required(self):
        """Whether this document pushes a named approver (FApproverId)."""
        self.ensure_one()
        return False

    def _kd_first_user(self, candidates):
        self.ensure_one()
        for user in candidates:
            user = (user or self.env["res.users"]).sudo()
            if not user or user.id == SUPERUSER_ID or user.share:
                continue
            return user
        return self.env["res.users"]

    def _kd_creator_user(self, account=None):
        """First real Odoo user among the operator candidates of the document."""
        self.ensure_one()
        return self._kd_first_user(self._kd_creator_candidates())

    def _kd_approver_user(self, account=None):
        """First real Odoo user among the approver candidates of the document."""
        self.ensure_one()
        return self._kd_first_user(self._kd_approver_candidates())

    def _kd_creator_ref(self, account=None):
        """``FCreatorId`` of the document: the Kingdee user of its real operator.

        The account identifies the creator by **internal id** (``FUserId``) and
        expects it in a Save payload as ``{"FUserId": "<id>"}``; an account name
        falls back to the WebAPI session user (the integration account) without
        saying so. The operator is resolved on the Odoo document (see
        ``_kd_creator_candidates``), then looked up in the per-account mapping
        ``sn.wsd.kingdee.user.map``. An Odoo user without a Kingdee account of its
        own maps to a shared role account; when the user has no mapping
        the role account configured on the account is used. It never falls back to
        the session user when the creator is missing: ``_kingdee_bill_check_creator``
        refuses the push instead.

        The modifier still follows the session; the approver is set through
        ``_kd_approver_ref`` and written with the document Save.
        """
        self.ensure_one()
        account = account or self._kd_account()
        user = self._kd_creator_user(account)
        if not user:
            return False
        return self._kd_user_ref(account, user)

    def _kd_approver_role_ref(self, account=None):
        """``{"FUserId": ...}`` of a role account used as approver fallback."""
        return False

    def _kd_approver_ref(self, account=None):
        """``FApproverId`` of the document: the Kingdee user of its approver."""
        self.ensure_one()
        account = account or self._kd_account()
        user = self._kd_approver_user(account)
        ref = self._kd_user_ref(account, user) if user else False
        if ref:
            return ref
        return self._kd_approver_role_ref(account)

    def _kd_user_ref(self, account, user):
        """``{"FUserId": ...}`` of an Odoo user on the Kingdee account."""
        self.ensure_one()
        if not user:
            return False
        if not account:
            # A database configured with system parameters only has no account
            # row to bind a per-account mapping to: keep the legacy user fields.
            user_id = (getattr(user, "kingdee_user_id", "") or "").strip()
            return {"FUserId": user_id} if user_id else False
        return self.env["sn.wsd.kingdee.user.map"].sudo(
        )._kingdee_creator_ref_for(account, user)

    def _kd_creator_label(self, account=None):
        """Operator named on the document, for error messages and notes."""
        self.ensure_one()
        account = account or self._kd_account()
        user = self._kd_creator_user(account)
        if not user:
            return ""
        mapping = self.env["sn.wsd.kingdee.user.map"].sudo(
        )._kingdee_mapping_for(account, user)
        if mapping:
            return mapping.kingdee_user_name or user.display_name
        role_name = (getattr(account, "role_creator_name", "") or "").strip()
        return role_name or user.display_name

    @staticmethod
    def _kingdee_document_user_id(data, keys, suffix_keys):
        """FUserID of a referenced user read from a ``View`` or query result."""
        data = data or {}
        lower_keys = {str(key).lower(): key for key in data}
        def actual(key):
            found = lower_keys.get(str(key).lower())
            return data.get(found) if found else None
        for key in keys:
            value = actual(key)
            if isinstance(value, dict):
                value_lower = {str(k).lower(): v for k, v in value.items()}
                for id_key in ("id", "fuserid", "id_id"):
                    if value_lower.get(id_key) not in (None, "", False, 0):
                        return str(value_lower.get(id_key)).strip()
            elif value not in (None, "", False, 0):
                return str(value).strip()
        for key in suffix_keys:
            value = actual(key)
            if value not in (None, "", False, 0):
                return str(value).strip()
        return ""

    @staticmethod
    def _kingdee_document_creator_id(data):
        """FUserID of the creator read from a ``View`` (or query) result."""
        return SnWsdKingdeeBillMixin._kingdee_document_user_id(
            data, ("CreatorId", "FCreatorId"), ("CreatorId_Id", "FCreatorId_Id"))

    @staticmethod
    def _kingdee_document_approver_id(data):
        """FUserID of the approver read from a ``View`` (or query) result."""
        return SnWsdKingdeeBillMixin._kingdee_document_user_id(
            data, ("ApproverId", "FApproverId"), ("ApproverId_Id", "FApproverId_Id"))

    def _kingdee_check_creator_applied(self, data, creator_ref=None, number=None):
        """Refuse a read-back whose creator is not the operator that was sent."""
        self.ensure_one()
        creator_ref = creator_ref or self._kd_creator_ref()
        if not creator_ref:
            return True
        expected = str(creator_ref.get("FUserId") or "").strip()
        current = self._kingdee_document_creator_id(data)
        if current == expected:
            return True
        raise UserError(_(
            "%(document)s: Kingdee did not keep the creator %(creator)s on "
            "%(number)s (Kingdee holds %(current)s).",
        ) % {
            "document": self.display_name,
            "creator": self._kd_creator_label() or expected,
            "number": number or (data or {}).get("BillNo") or "",
            "current": current or _("empty"),
        })

    def _kingdee_check_approver_applied(self, data, approver_ref=None, number=None):
        """Refuse a read-back whose approver is not the validator that was sent."""
        self.ensure_one()
        approver_ref = approver_ref or self._kd_approver_ref()
        if not approver_ref:
            return True
        expected = str(approver_ref.get("FUserId") or "").strip()
        current = self._kingdee_document_approver_id(data)
        if current == expected:
            return True
        raise UserError(_(
            "%(document)s: Kingdee did not keep the approver %(user)s on "
            "%(number)s (Kingdee holds %(current)s).",
        ) % {
            "document": self.display_name,
            "user": self._kd_approver_user().display_name or expected,
            "number": number or (data or {}).get("BillNo") or "",
            "current": current or _("empty"),
        })

    @staticmethod
    def _kingdee_merge_narrow_save_options(save_options, fields_to_update):
        """Merge the mapping options with the fields of a narrow Save."""
        options = dict(save_options or {})
        options.update(IsDeleteEntry="False",
                       NeedUpDateFields=list(fields_to_update or []))
        return options

    def _kingdee_narrow_save_options(self, fields_to_update):
        """Options of a narrow Save (creator / approver backfill).

        The mapping options are kept: they carry the account's interaction
        confirmations (e.g. ``SAL_CHECKPRICESOURCEFB`` for the sales price
        source check) which a Save on an audited order still requires.
        """
        self.ensure_one()
        map_row = self._kingdee_bill_map()
        return self._kingdee_merge_narrow_save_options(
            map_row.save_options, fields_to_update)

    def _kingdee_ensure_approver(self, client, form_id, master_id, number=None,
                                 approver_ref=None):
        """Write FApproverId when the business object kept the session user.

        Kingdee sets the approver of an Audit to the WebAPI session user; when the
        document must name its Odoo validator instead, the approver is sent with
        the Save and read back after the Audit. A document that still carries the
        session user is corrected by a narrow Save on the audited document.
        """
        self.ensure_one()
        approver_ref = approver_ref or self._kd_approver_ref()
        if not approver_ref:
            return False
        master_id = str(master_id or "").strip()
        if not master_id:
            if not number:
                return False
            located = client.get_response_data(client.view(
                form_id, number=number, res_record=self))
            master_id = str(
                located.get("Id") or located.get("FID") or "").strip()
            if not master_id:
                return False
        data = client.get_response_data(client.view(
            form_id, record_id=master_id, res_record=self))
        expected = str(approver_ref.get("FUserId") or "").strip()
        if self._kingdee_document_approver_id(data) == expected:
            return True
        options = self._kingdee_narrow_save_options(["FApproverId"])
        client.save(
            form_id, {"FID": int(master_id), "FApproverId": approver_ref},
            res_record=self, **options)
        data = client.get_response_data(client.view(
            form_id, record_id=master_id, res_record=self))
        self._kingdee_check_approver_applied(data, approver_ref, number)
        return True

    def _kingdee_claim_creator(self, client, form_id, master_id, number=None, data=None):
        """Set the operator as creator of a document converted by Kingdee.

        A conversion (Push) creates its target in the session of the integration
        account, so the creator is the integration user; Save accepts
        ``FCreatorId`` and overwrites it. The target must still be editable: a
        submitted or audited target is un-audited first when the account allows
        it. The creator is read back and compared, so a silently ignored field is
        reported instead of passing unnoticed.
        """
        self.ensure_one()
        creator_ref = self._kd_creator_ref()
        if not creator_ref or not master_id:
            return False
        master_id = str(master_id).strip()
        if not master_id:
            return False
        if data is None:
            data = client.get_response_data(client.view(
                form_id, record_id=master_id, res_record=self))
        if not data.get("Id"):
            raise UserError(_(
                "Kingdee returned no document %(number)s to set its creator.",
            ) % {"number": number or master_id})
        expected = str(creator_ref.get("FUserId") or "").strip()
        if self._kingdee_document_creator_id(data) == expected:
            return False
        payload = {"FID": int(master_id), "FCreatorId": creator_ref}
        options = self._kingdee_narrow_save_options(["FCreatorId"])
        try:
            client.save(form_id, payload, res_record=self, **options)
        except UserError:
            status = str(data.get("DocumentStatus") or "").strip()
            if status not in ("B", "C") or not number:
                raise
            client.bill_action(
                "UnAudit", form_id, numbers=[number], res_record=self)
            client.save(form_id, payload, res_record=self, **options)
        readback = client.get_response_data(client.view(
            form_id, record_id=master_id, res_record=self))
        self._kingdee_check_creator_applied(readback, creator_ref, number)
        return True

    def _kingdee_bill_payload(self, client=None):
        """``Save`` model of the document: header fields flat, entities nested."""
        self.ensure_one()
        kind = self._kingdee_bill_kind()
        map_row = self._kingdee_bill_map()
        account = self._kd_account()
        payload = dict(self._kingdee_bill_parts(kind, map_row, account) or {})
        payload = self._kingdee_enrich_bill_payload(client, payload) or payload
        self._kd_put(payload, "FBillNo", self._kingdee_number())
        # Updating a document the account already holds requires its internal id:
        # Save with the number alone refuses a second bill ("编码唯一"). The id is
        # stored by the read-back of the push that created the document.
        master_id = (getattr(self, "kingdee_master_id", "") or "").strip()
        if master_id.isdigit():
            payload["FID"] = int(master_id)
        for key, value in (map_row.fixed_values or {}).items():
            payload.setdefault(key, value)
        self._kd_put(payload, "FCreatorId", self._kd_creator_ref())
        if self._kd_approver_is_required():
            self._kd_put(payload, "FApproverId", self._kd_approver_ref())
        return payload

    def _kingdee_bill_required_settings(self):
        """Values this document kind cannot be accepted without (hook)."""
        return []

    def _kingdee_bill_attachment_ids(self):
        """Attachments of the document mirrored on the Kingdee bill (hook)."""
        return self.env["ir.attachment"]

    def _kingdee_bill_entry_materials(self):
        """``(label, number, code)`` of every entry, for the material checks.

        ``number`` is the Kingdee number the entry is sent with, ``code`` the Odoo
        code the number is mirrored from; a kind that carries no material (a
        payment, a price list) keeps the empty default and skips both checks.
        """
        return []

    def _kingdee_bill_check_materials(self):
        """Refuse a document whose lines carry no sound material number.

        Runs offline, before the call: the account answers a line it cannot resolve
        by dropping it from the saved document without an error (P00358 lost a line
        that way), so an entry without a number, or a product whose Kingdee number
        no longer matches its Odoo code, is reported to the operator instead.
        """
        self.ensure_one()
        entries = self._kingdee_bill_entry_materials()
        missing = [label for label, number, _code in entries if not number]
        if missing:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "Kingdee material number: %(lines)s.",
            ) % {"document": self.display_name, "lines": ", ".join(missing)})
        mismatched = [
            (label, number, code) for label, number, code in entries
            if code and number != code
        ]
        if mismatched:
            details = "; ".join(
                "%(line)s: %(number)s != %(code)s" % {
                    "line": label, "number": number, "code": code}
                for label, number, code in mismatched[:8]
            )
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: a line carries a Kingdee "
                "number that does not match its Odoo code (%(details)s). Refresh or "
                "fix the material in the Kingdee tab of the product before pushing.",
            ) % {"document": self.display_name, "details": details})
        return True

    def _kingdee_verify_materials(self, client):
        """Refuse a document that cites materials the account does not hold.

        ``Save`` does not verify base data by default, so an unknown material is
        accepted and its entry disappears: the references are checked in one query
        before the document is sent rather than discovered on the read-back.
        """
        self.ensure_one()
        numbers = {
            number for _label, number, _code in self._kingdee_bill_entry_materials()
            if number
        }
        if not numbers:
            return True
        missing = client.missing_bill_numbers(MATERIAL_FORM_ID, numbers)
        if missing:
            raise UserError(_(
                "Kingdee does not hold these materials: %(numbers)s. The document "
                "%(document)s was not sent: the account would accept it and drop "
                "their lines.",
            ) % {"numbers": ", ".join(missing), "document": self.display_name})
        return True

    def _kingdee_bill_check_ready(self):
        """Refuse a document that cannot be accepted, with an actionable message."""
        self.ensure_one()
        map_row = self._kingdee_bill_map()
        if not (map_row.bill_type_number or "").strip():
            raise UserError(_("The bill type of %s is not configured.") % map_row.name)
        if not (map_row.form_id or "").strip():
            raise UserError(_("The Kingdee object of %s is not configured.") % map_row.name)
        if not self._kd_org("create"):
            raise UserError(_(
                "Configure the organization of the Kingdee account before pushing a "
                "document."
            ))
        missing = [
            label for label, value in self._kingdee_bill_required_settings() if not value
        ]
        if missing:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee, these values are missing: "
                "%(missing)s.",
            ) % {"document": self.display_name, "missing": ", ".join(missing)})
        quantity, _amount = self._kingdee_bill_qty_amount()
        if not quantity:
            raise UserError(_("%s has no quantity to push.") % self.display_name)
        self._kingdee_bill_check_materials()
        self._kingdee_bill_check_creator()
        self._kingdee_bill_check_approver()
        return True

    def _kingdee_bill_check_creator(self):
        """Refuse a document whose creator cannot be named on the Kingdee account."""
        self.ensure_one()
        account = self._kd_account()
        user = self._kd_creator_user(account)
        if not user:
            raise UserError(_(
                "%s has no Odoo operator to name as its Kingdee creator.",
            ) % self.display_name)
        if self._kd_creator_ref(account):
            return True
        raise UserError(_(
            "%(document)s cannot be pushed to Kingdee: its operator %(user)s has no "
            "Kingdee user mapping on account %(account)s and the account has no "
            "role account either. Map the user or configure the role account of "
            "the Kingdee account before pushing.",
        ) % {
            "document": self.display_name,
            "user": user.display_name,
            "account": account.display_name if account else "-",
        })

    def _kingdee_bill_check_approver(self):
        """Refuse a document whose named approver cannot be mapped."""
        self.ensure_one()
        if not self._kd_approver_is_required():
            return True
        account = self._kd_account()
        if self._kd_approver_ref(account):
            return True
        user = self._kd_approver_user(account)
        if not user:
            raise UserError(_(
                "%s has no Odoo validator to name as its Kingdee approver.",
            ) % self.display_name)
        raise UserError(_(
            "%(document)s cannot be pushed to Kingdee: its approver %(user)s has no "
            "Kingdee user mapping on account %(account)s and the account has no "
            "role account either. Map the user or configure the role account of "
            "the Kingdee account before pushing.",
        ) % {
            "document": self.display_name,
            "user": user.display_name,
            "account": account.display_name if account else "-",
        })

    # ------------------------------------------------------------------
    # Push
    # ------------------------------------------------------------------
    def action_kingdee_push(self):
        """Push the selected documents to Kingdee (button of a list or a form).

        A document flagged ``kingdee_skip_push`` is left out on purpose: it was
        entered in Kingdee by hand before the kind was switched on, and pushing it
        would create a second copy of the same business. When the selection only
        holds such documents, the user is told why nothing was sent instead of
        being shown a summary of zero.
        """
        if not self:
            return False
        excluded = self.filtered(lambda record: record.kingdee_skip_push)
        summary = (self - excluded)._kingdee_push_records()
        if excluded and not summary["success"] and not summary["failed"]:
            return self._kingdee_notify(
                _("Kingdee"),
                _("%(count)s document(s) are excluded from the push: uncheck "
                  "'Exclude from Kingdee Push' on the document to send it.") % {
                      "count": len(excluded)},
                kind="warning",
            )
        return self._kingdee_push_notification(summary)

    def action_kingdee_sync_attachments(self):
        """Upload the document attachments without saving the document again."""
        if not self:
            return False
        synced = 0
        failed = 0
        errors = []
        for record in self:
            summary = record._kingdee_sync_attachments()
            synced += summary["synced"]
            failed += summary["failed"]
            errors.extend(summary["errors"])
        if failed:
            details = "\n".join(errors[:5])
            return self._kingdee_notify(
                _("Kingdee"),
                _("%(done)s attachment(s) uploaded, %(failed)s failed.\n%(details)s")
                % {"done": synced, "failed": failed, "details": details},
                kind="danger", sticky=True,
            )
        if not synced:
            return self._kingdee_notify(
                _("Kingdee"), _("No attachments to synchronize."))
        return self._kingdee_notify(
            _("Kingdee"),
            _("%(count)s attachment(s) uploaded to Kingdee.") % {"count": synced},
        )

    def _kingdee_can_take_number_as_name(self, number):
        """Whether the account number can replace ``name`` without a collision.

        Converted documents keep the number the account generated, but another
        Odoo record of the same model and company may already hold that number
        (for example a picking created before conversion numbering stopped
        allocating numbers in the account's series). The unique name constraint
        must not turn an already saved/audited Kingdee document into a push
        error: keep the Odoo name in that case and record the account number in
        its dedicated field instead.
        """
        self.ensure_one()
        number = (number or "").strip()
        if not number or "name" not in self._fields:
            return False
        if (self.name or "").strip() == number:
            return True
        domain = [("id", "!=", self.id), ("name", "=", number)]
        if "company_id" in self._fields and self.company_id:
            domain.append(("company_id", "=", self.company_id.id))
        return not self.sudo().with_context(active_test=False).search_count(domain)

    def _kingdee_flag_push_failure(self, error):
        """Record a failed push on the document, with the identity it may carry.

        A push refused after the account already saved the document may carry the
        number and internal id on the error; keeping them lets the next attempt
        update the same copy instead of trying to create a second one.
        """
        self.ensure_one()
        self._kingdee_mark_push_failed(str(error))
        number = getattr(error, "kingdee_notice_number", False)
        master_id = getattr(error, "kingdee_master_id", False)
        number_vals = {}
        if number:
            number_vals["kingdee_number"] = number
            if (self._name != "sn.purchase.price.list"
                    and "name" in self._fields
                    and self._kingdee_can_take_number_as_name(number)):
                number_vals["name"] = number
        if master_id and "kingdee_master_id" in self._fields:
            number_vals["kingdee_master_id"] = str(master_id)
        if (getattr(error, "kingdee_push_down", False)
                and "kingdee_push_down" in self._fields):
            number_vals["kingdee_push_down"] = True
        if number_vals:
            self.with_context(
                sn_kingdee_skip_numbering=True,
                sn_kingdee_syncing=True).write(number_vals)

    def _kingdee_flag_push_failure_detached(self, error):
        """Flag a failed push in a new transaction after a database conflict.

        The confirmation of a document leaves a long transaction that called the
        account and then lost a PostgreSQL serialization race against another write
        of the same row. That snapshot cannot update the row any more, so the error
        state is written from a fresh cursor instead of disappearing with the
        rolled back savepoint.
        """
        self.ensure_one()
        registry = self.env.registry
        with registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, dict(self.env.context))
            record = env[self._name].browse(self.id)
            if "company_id" in record._fields and record.company_id:
                record = record.with_company(record.company_id)
            record._kingdee_flag_push_failure(error)

    @staticmethod
    def _kingdee_is_serialization_error(error):
        """Whether ``error`` is a PostgreSQL concurrent-update conflict."""
        if isinstance(error, psycopg_errors.SerializationFailure):
            return True
        text = str(error).lower()
        return "could not serialize access" in text or "concurrent update" in text

    @staticmethod
    def _kingdee_is_duplicate_number_error(error):
        """Whether ``error`` is the account refusing an existing document number."""
        text = str(error)
        return any(token in text for token in DUPLICATE_NUMBER_ERRORS)

    def _kingdee_push_records(self):
        """Push every document of the recordset, isolating each one.

        Every document runs in its own savepoint: a refusal of the account must not
        roll back the state written for the others, and the sync log already keeps
        the failed call through its own cursor.
        """
        summary = {"success": 0, "failed": 0, "details": []}
        disabled = self.filtered(lambda record: record._kingdee_sync_disabled())
        if disabled:
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account of %(company)s. "
                "Enable it in Settings > Kingdee > Accounts before synchronizing.",
                company=disabled[0]._kingdee_company().display_name,
            ))
        for record in self:
            try:
                with self.env.cr.savepoint():
                    record._kingdee_push_one()
            except Exception as err:  # noqa: BLE001 - reported, the run must go on
                message = str(err)
                _logger.warning("Kingdee push failed for %s: %s", record.display_name, message)
                summary["failed"] += 1
                if len(summary["details"]) < 8:
                    summary["details"].append(
                        _("%(name)s: %(message)s") % {
                            "name": record.display_name, "message": message})
                try:
                    with self.env.cr.savepoint():
                        record._kingdee_flag_push_failure(err)
                except Exception as flag_error:  # noqa: BLE001
                    _logger.warning(
                        "Unable to flag the Kingdee error on %s in the current "
                        "transaction (%s); retrying in a new transaction",
                        record.display_name, flag_error)
                    try:
                        record._kingdee_flag_push_failure_detached(err)
                    except Exception:  # noqa: BLE001
                        _logger.exception("Unable to flag the Kingdee error on %s",
                                          record.display_name)
            else:
                summary["success"] += 1
        return summary

    def _kingdee_adopt_duplicate_number(self):
        """Whether a duplicate document number is this record's earlier copy.

        A document whose push transaction rolled back after the account saved
        it can find the same number in the account on the next attempt. Kinds
        that generate transient documents may adopt that copy instead of
        asking for a fresh number and creating a duplicate.
        """
        return False

    def _kingdee_prepare_existing_document(self, client, map_row, number):
        """Make a copy the account already holds editable before ``Save`` (hook).

        Called by ``_kingdee_push_one()`` with the number of the document, before
        the payload is built. A source document that is updated after its push
        needs the account copy un-closed and un-audited first: Kingdee refuses a
        ``Save`` on an audited document and on a closed one. The hook is silent
        for a document the account does not hold yet.
        """
        return False

    def _kingdee_push_one(self):
        """Save, submit, audit and verify one document."""
        self.ensure_one()
        if self._kingdee_sync_disabled():
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account of %(company)s. "
                "Enable it in Settings > Kingdee > Accounts before synchronizing.",
                company=self._kingdee_company().display_name,
            ))
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled document is not pushed to Kingdee.",
            ) % self.display_name)
        change_seq = self.kingdee_change_seq or 0
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        self._kingdee_ensure_rule_number(map_row)
        # The client of the document, not of the caller: the account follows the
        # company of the document.
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        number = self._kingdee_number()
        if not number:
            raise UserError(_("%s has no number to identify it in Kingdee.")
                            % self.display_name)
        self._kingdee_verify_materials(client)
        linked_before = bool(
            (getattr(self, "kingdee_master_id", "") or "").strip()
            or (getattr(self, "kingdee_number", "") or "").strip()
        )
        self._kingdee_prepare_existing_document(client, map_row, number)
        model = self._kingdee_bill_payload(client)
        options = {}
        if self._kd_account() and self._kd_account().send_create_org_id:
            org = self._kd_org("create")
            if org.isdigit():
                options["CreateOrgId"] = int(org)
        for key, value in (map_row.save_options or {}).items():
            options[key] = value

        answer = None
        existing = {}
        number_attempts = 0
        while True:
            try:
                answer = client.save(
                    map_row.form_id, model, res_record=self, **options)
                break
            except UserError as err:
                if not self._kingdee_is_duplicate_number_error(err):
                    raise
                if linked_before:
                    existing = self._kingdee_find_existing_document(
                        client, map_row, number)
                    if not existing:
                        raise
                    # The copy was meant to be updated, not created: retry the
                    # same payload carrying the internal id the account confirmed.
                    retry_model = dict(model)
                    retry_model["FID"] = int(existing["master_id"])
                    answer = client.save(
                        map_row.form_id, retry_model, res_record=self, **options)
                    existing = {}
                    break
                if number_attempts >= 5:
                    raise
                if self._kingdee_adopt_duplicate_number():
                    existing = self._kingdee_find_existing_document(
                        client, map_row, number)
                    if existing:
                        break
                new_number = self._kingdee_force_next_rule_number(map_row)
                if not new_number:
                    existing = self._kingdee_find_existing_document(
                        client, map_row, number)
                    if not existing:
                        raise
                    break
                number_attempts += 1
                number = new_number
                model = self._kingdee_bill_payload(client)

        if existing:
            # A previous call created and audited the document, but Odoo lost the
            # write-back of its identity. The number is unique in the account:
            # adopt the existing copy rather than reporting a duplicate forever.
            kingdee_number = existing["number"]
            master_id = existing["master_id"]
            doc_status = existing["status"]
            state = {"C": "audited", "B": "submitted"}.get(doc_status, "saved")
            message = (_("Pushed to Kingdee and audited.") if state == "audited"
                       else _("Saved to Kingdee."))
            reached = ("B", "C") if map_row.submit_only else ("C",)
            if map_row.auto_audit and doc_status not in reached:
                state, message = self._kingdee_submit_audit(
                    client, map_row, kingdee_number)
        else:
            result = client.get_result(answer)
            status = (result.get("ResponseStatus") or {}) if isinstance(
                result.get("ResponseStatus"), dict) else {}
            kingdee_number = (result.get("Number") or result.get("FBillNo") or number or "").strip()
            master_id = result.get("Id") or result.get("FID")
            if not status.get("IsSuccess") or (not master_id and not kingdee_number):
                raise UserError(_(
                    "Kingdee accepted the request of %(document)s without identifying the "
                    "saved document (%(answer)s).",
                ) % {
                    "document": self.display_name,
                    "answer": status.get("Message") or status.get("Errors") or _("no status"),
                })

            state = "saved"
            message = _("Saved to Kingdee.")
            if map_row.auto_audit:
                state, message = self._kingdee_submit_audit(client, map_row, kingdee_number)

        if self._kd_approver_is_required():
            self._kingdee_ensure_approver(
                client, map_row.form_id, master_id, kingdee_number)
        qty, amount = self._kingdee_bill_qty_amount()
        values = {
            "kingdee_number": kingdee_number,
            "kingdee_master_id": str(master_id) if master_id else False,
            "kingdee_sync_state": state,
            "kingdee_pushed_at": fields.Datetime.now(),
            "kingdee_last_sync_at": fields.Datetime.now(),
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
            "kingdee_sync_message": message,
            "kingdee_pushed_qty": qty,
            "kingdee_pushed_amount": amount,
        }
        try:
            with self.env.cr.savepoint():
                return self._kingdee_finish_push(
                    client, map_row, kingdee_number, values, change_seq)
        except Exception as err:  # noqa: BLE001
            if not getattr(err, "kingdee_notice_number", False):
                err.kingdee_notice_number = kingdee_number
            if master_id and not getattr(err, "kingdee_master_id", False):
                err.kingdee_master_id = str(master_id)
            if not self._kingdee_is_serialization_error(err):
                raise
            _logger.warning(
                "Kingdee write-back for %s hit a concurrent update; saving the "
                "result in a new transaction: %s", self.display_name, err)
            try:
                return self._kingdee_finish_push_detached(
                    kingdee_number, values, change_seq)
            except Exception as write_error:
                if not getattr(write_error, "kingdee_notice_number", False):
                    write_error.kingdee_notice_number = kingdee_number
                if master_id and not getattr(write_error, "kingdee_master_id", False):
                    write_error.kingdee_master_id = str(master_id)
                raise

    def _kingdee_find_existing_document(self, client, map_row, number):
        """Read the document the account already holds under ``number``.

        Returns its read-back with its internal id, number and status, or an empty
        mapping when the account does not hold a document of that number.
        """
        self.ensure_one()
        answer = client.view(map_row.form_id, number=number, res_record=self)
        data = client.get_response_data(answer)
        if not isinstance(data, dict) or not data:
            return {}
        master_id = data.get("Id") or data.get("FID")
        if not master_id:
            return {}
        doc_number = str(
            data.get("FBillNo") or data.get("BillNo") or data.get("FNumber") or ""
        ).strip()
        if doc_number and doc_number != number:
            return {}
        cancel = str(
            data.get("FCancelStatus") or data.get("CancelStatus") or ""
        ).strip()
        if cancel == "B":
            raise UserError(_(
                "%(document)s is voided in Kingdee (%(number)s): reopen it in "
                "Kingdee or cancel it in Odoo before updating it.",
            ) % {"document": self.display_name, "number": number})
        return {
            "data": data,
            "number": doc_number or number,
            "master_id": str(master_id),
            "status": str(
                data.get("FDocumentStatus") or data.get("DocumentStatus") or ""
            ).strip(),
        }

    def _kingdee_prepare_document_number(self, kingdee_number):
        """Hook run before the account's number replaces the Odoo name."""
        return True

    def _kingdee_finish_push(self, client, map_row, kingdee_number, values, change_seq):
        """Write the result of a push, verify it and notify the document."""
        self.ensure_one()
        self.write(values)
        if (kingdee_number and self._name != "sn.purchase.price.list"
                and "name" in self._fields
                and (self.name or "").strip() != kingdee_number
                and self._kingdee_can_take_number_as_name(kingdee_number)):
            # A document whose number the account generated (or renumbered) keeps
            # the same number here, so both systems show one document number.
            self._kingdee_prepare_document_number(kingdee_number)
            self.with_context(sn_kingdee_skip_numbering=True,
                              tracking_disable=True).write({"name": kingdee_number})
            self.invalidate_recordset(["name"])
        if map_row.verify_readback:
            self._kingdee_verify_readback(client, map_row, kingdee_number)
        self._kingdee_post_message(_("Pushed to Kingdee: %(number)s (%(state)s).") % {
            "number": kingdee_number,
            "state": self._kingdee_state_label(values.get("kingdee_sync_state"))})
        self.invalidate_recordset(["kingdee_change_seq"])
        if (self.kingdee_change_seq or 0) != change_seq:
            self._kingdee_mark_modified(_(
                "Changed in Odoo while it was being synchronized: it will be sent "
                "again."))
        self._kingdee_sync_attachments(
            client=client, map_row=map_row, kingdee_number=kingdee_number,
            master_id=values.get("kingdee_master_id"))
        return values

    def _kingdee_finish_push_detached(self, kingdee_number, values, change_seq):
        """Persist a push whose write-back lost a concurrent-update race.

        The account already holds the document at this point. A fresh transaction
        reads the source row again, so the write-back records the Kingdee identity
        instead of being discarded with the stale snapshot of the original one.
        """
        self.ensure_one()
        registry = self.env.registry
        with registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, dict(self.env.context))
            record = env[self._name].browse(self.id)
            if "company_id" in record._fields and record.company_id:
                record = record.with_company(record.company_id)
            client = env[CLIENT_MODEL].with_company(record.company_id or env.company)
            map_row = record._kingdee_bill_map()
            return record._kingdee_finish_push(
                client, map_row, kingdee_number, values, change_seq)

    def _kingdee_submit_audit(self, client, map_row, number, form_id=None):
        """Submit then audit the document, tolerating an already reached state.

        A mapping row whose documents are audited in Kingdee (``submit_only``)
        stops after Submit: the document waits in the 'In Audit' state.
        """
        state = "saved"
        form = form_id or map_row.form_id
        steps = [("Submit", "submitted"), ("Audit", "audited")]
        if map_row.submit_only:
            steps = steps[:1]
        for api_name, target in steps:
            try:
                client.bill_action(api_name, form, numbers=[number],
                                   res_record=self)
            except UserError as err:
                if not self._kingdee_is_benign_action_error(err):
                    raise
                _logger.info("Kingdee %s of %s: %s", api_name, number, err)
            state = target
        if state == "submitted":
            return state, _("Submitted to Kingdee: it waits there for its audit.")
        return state, _("Pushed to Kingdee and audited.")

    def _kingdee_linked_mode(self):
        return bool(self._kd_account().linked_manufacturing)

    def _kingdee_convert_manufacturing(self, client, source_form, source_id, entry_ids,
                                       rule, target_form):
        """Recover a conversion independently of the document savepoint.

        A stale conversion marker whose target document was deleted or voided in
        the account is cleared once and the conversion is run again, so a retry
        after cleaning an interrupted document does not stay pointed at the
        missing copy.
        """
        account = self._kd_account()
        domain = [
            ("res_model", "=", self._name), ("res_id", "=", self.id),
            ("account_id", "=", account.id), ("form_id", "=", source_form),
        ]
        marker_name = "Push:%s" % rule
        for attempt in (0, 1):
            marker_id = False
            with self.env.registry.cursor() as cr:
                env = client.env(cr=cr, su=True)
                logs = env["sn.wsd.kingdee.sync.log"]
                marker = logs.search(domain + [("api_name", "=", marker_name)], limit=1)
                pending = not marker
                if pending:
                    client._create_log(
                        env, marker_name, source_form, "out", False, None, None,
                        {"source_id": source_id, "entry_ids": list(entry_ids)}, 0, self,
                    )
                    answer = {}
                else:
                    marker_id = marker.id
                    log = logs.search(domain + [
                        ("id", ">", marker.id), ("api_name", "=", "Push"),
                        ("state", "=", "success"),
                    ], limit=1)
                    answer = json.loads(log.response_payload) if log and log.response_payload else {}
            if pending:
                answer = client.push(source_form, source_id, entry_ids, rule, target_form, self)
            entities = client.get_result(answer).get("ResponseStatus", {}).get("SuccessEntitys") or []
            data = {}
            if len(entities) == 1 and entities[0].get("Id"):
                try:
                    data = client.get_response_data(client.view(
                        target_form, record_id=str(entities[0]["Id"]), res_record=self,
                    ))
                except UserError:
                    data = {}
                if (data.get("Id") and data.get("BillNo")
                        and data.get("CancelStatus") != "B"):
                    self._kingdee_claim_creator(
                        client, target_form, data["Id"], data.get("BillNo"),
                        data=data)
                    return data
            if attempt == 0 and not pending and marker_id:
                with self.env.registry.cursor() as cr:
                    env = self.env(cr=cr, su=True)
                    logs = env["sn.wsd.kingdee.sync.log"]
                    logs.search(domain + [("id", ">=", marker_id)]).unlink()
                continue
            if len(entities) != 1 or not entities[0].get("Id"):
                raise UserError(_("Check the Kingdee conversion log and reconcile the target document before retrying."))
            raise UserError(_("The linked Kingdee document is missing or voided."))
        raise UserError(_("Check the Kingdee conversion log and reconcile the target document before retrying."))

    def _kingdee_manufacturing_query(self, client, form, keys, filter_string):
        response = client.execute_bill_query(form, keys, filter_string=filter_string, limit=2)
        rows = client.query_rows(response, keys)
        if len(rows) > 1:
            raise UserError(_("More than one Kingdee source document matches this operation."))
        return rows[0] if rows else {}

    def _kingdee_finish_manufacturing(self, client, mapping, data, quantity):
        number = (data.get("BillNo") or "").strip()
        status = data.get("DocumentStatus")
        if not data.get("Id") or not number or data.get("CancelStatus") == "B":
            raise UserError(_("The linked Kingdee document is missing or voided."))
        if mapping.auto_audit and status != "C":
            self._kingdee_submit_audit(client, mapping, number)
            data = client.get_response_data(client.view(
                mapping.form_id, record_id=str(data["Id"]), res_record=self,
            ))
            status = data.get("DocumentStatus")
            if status != "C" or data.get("CancelStatus") == "B":
                raise UserError(_("Kingdee did not confirm the document audit."))
        if self._kd_approver_is_required():
            self._kingdee_ensure_approver(
                client, mapping.form_id, data.get("Id") or data.get("FID"), number)
            data = client.get_response_data(client.view(
                mapping.form_id, record_id=str(data.get("Id") or data.get("FID")),
                res_record=self))
            status = data.get("DocumentStatus")
        now = fields.Datetime.now()
        values = {
            "kingdee_number": number, "kingdee_master_id": str(data["Id"]),
            "kingdee_sync_state": {"C": "audited", "B": "submitted"}.get(status, "saved"),
            "kingdee_pushed_at": now, "kingdee_last_sync_at": now,
            "kingdee_verified_at": now, "kingdee_pushed_qty": quantity,
            "kingdee_push_attempts": 0, "kingdee_next_retry_at": False,
            "kingdee_sync_message": _("Read back from Kingdee: %(number)s, status %(status)s.",
                                      number=number, status=status),
        }
        if ("name" in self._fields
                and (self.name or "").strip() != number
                and self._kingdee_can_take_number_as_name(number)):
            values["name"] = number
        self.with_context(sn_kingdee_skip_numbering=True).write(values)
        return values

    @staticmethod
    def _kingdee_is_benign_action_error(error):
        text = str(error)
        return any(token in text for token in BENIGN_ACTION_ERRORS)

    def _kingdee_verify_readback(self, client, map_row, number):
        """Read the document back and compare what the account really holds."""
        answer = client.view(map_row.form_id, number=number, res_record=self)
        data = client.get_response_data(answer)
        if not data:
            self.write({"kingdee_sync_message": _(
                "Saved, but the read-back returned nothing: check the document in "
                "Kingdee.")})
            return
        # The serialized names keep the F prefix of a stock document and drop it on a
        # purchase or a sales document (FDocumentStatus / DocumentStatus), so both are
        # read: the answer is the record itself, not a projection of it.
        status = str(
            data.get("FDocumentStatus") or data.get("DocumentStatus")
            or data.get("DOCUMENTSTATUS") or ""
        ).strip()
        read_number = str(
            data.get("FBillNo") or data.get("BillNo") or data.get("FNumber") or ""
        ).strip()
        values = {
            "kingdee_verified_at": fields.Datetime.now(),
            "kingdee_sync_message": _("Read back from Kingdee: %(number)s, status "
                                      "%(status)s.") % {"number": read_number, "status": status},
        }
        expected_entries = self._kingdee_bill_entry_count()
        read_entries = self._kingdee_readback_entry_count(data)
        if (expected_entries is not None and read_entries is not None
                and read_entries != expected_entries):
            # A line the account cannot resolve is not an error of the call: the
            # document is saved with the remaining lines, so the read-back is the
            # only place the loss shows (P00358 kept one of its two lines). The
            # push is reported as failed instead of being left as audited.
            raise UserError(_(
                "Kingdee kept %(read)s of the %(expected)s lines of %(document)s: "
                "the saved document is incomplete. The account drops a line whose "
                "material it does not hold, so check the materials of the document.",
            ) % {
                "read": read_entries,
                "expected": expected_entries,
                "document": self.display_name,
            })
        if status == "C":
            values["kingdee_sync_state"] = "audited"
        difference = self._kingdee_amount_difference(data)
        if difference:
            values["kingdee_sync_message"] = _(
                "Read back from Kingdee: %(number)s, status %(status)s. "
                "%(difference)s",
            ) % {"number": read_number, "status": status, "difference": difference}
            self._kingdee_post_message(values["kingdee_sync_message"], error=True)
        qty, amount = self._kingdee_bill_qty_amount()
        if qty or amount:
            values["kingdee_pushed_qty"] = qty
            values["kingdee_pushed_amount"] = amount
        self.write(values)
        self._kingdee_store_readback(data)

    def _kingdee_mark_push_failed(self, error):
        """Record a failed push and schedule the next attempt."""
        self.ensure_one()
        attempts = (self.kingdee_push_attempts or 0) + 1
        delay = RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]
        self.write({
            "kingdee_sync_state": "error",
            "kingdee_last_sync_at": fields.Datetime.now(),
            "kingdee_sync_message": str(error),
            "kingdee_push_attempts": attempts,
            "kingdee_next_retry_at": fields.Datetime.now() + timedelta(minutes=delay),
        })
        self._kingdee_post_message(
            _("Push to Kingdee failed (attempt %(count)s): %(error)s") % {
                "count": attempts, "error": error}, error=True)

    def _kingdee_post_message(self, body, error=False):
        """Leave a trace on the document when it carries a chatter."""
        self.ensure_one()
        if not hasattr(self, "message_post"):
            return
        try:
            self.message_post(body=body, message_type="comment",
                              subtype_xmlid="mail.mt_note")
        except Exception:  # noqa: BLE001 - the trace must never fail the push
            _logger.debug("Unable to post the Kingdee message on %s", self.display_name)

    def _kingdee_sync_attachments(self, client=None, map_row=None,
                                  kingdee_number=None, master_id=None,
                                  retry_only=False):
        """Upload the document attachments to the Kingdee attachment panel.

        The document push already succeeded: a file failure is recorded on
        ``sn.wsd.kingdee.attachment`` and retried separately, it never rolls back
        or un-audits the document. A file whose checksum is marked synced is
        skipped because the account creates a second attachment under the same
        name on every upload.
        """
        self.ensure_one()
        summary = {"synced": 0, "failed": 0, "errors": []}
        try:
            if (self._kingdee_is_cancelled()
                    or getattr(self, "kingdee_skip_push", False)
                    or self._kingdee_sync_disabled()):
                return summary
            master_id = str(
                master_id or getattr(self, "kingdee_master_id", "") or "").strip()
            number = str(kingdee_number or self._kingdee_number() or "").strip()
            if not master_id or not number:
                return summary
            attachments = self._kingdee_bill_attachment_ids()
            if not attachments:
                return summary
            map_row = map_row or self._kingdee_bill_map()
            company = getattr(self, "company_id", False) or self.env.company
            client = client or self.env[CLIENT_MODEL].with_company(company)
            if not client.is_enabled():
                return summary
            ledger_model = self.env["sn.wsd.kingdee.attachment"].sudo()
            now = fields.Datetime.now()
            for attachment in attachments:
                try:
                    attachment.ensure_one()
                    if attachment.type != "binary" or attachment.res_field:
                        continue
                    attachment = attachment.sudo()
                    # 20.0: a Binary field reads as a BinaryValue, its bytes are
                    # ``.content``.
                    data = attachment.raw.content if attachment.raw else b""
                    if not data:
                        continue
                    checksum = attachment.checksum or ""
                    ledger = ledger_model.search([
                        ("res_model", "=", self._name),
                        ("res_id", "=", self.id),
                        ("attachment_id", "=", attachment.id),
                        ("form_id", "=", map_row.form_id),
                    ], limit=1)
                    if (ledger and ledger.state == "synced"
                            and ledger.checksum == checksum):
                        continue
                    if (retry_only and ledger and ledger.state == "error"
                            and ledger.next_retry_at and ledger.next_retry_at > now):
                        continue
                    filename = (attachment.name or "").strip() or (
                        "attachment-%s" % attachment.id)
                    try:
                        with self.env.cr.savepoint():
                            file_id, attachment_id = client.upload_bill_attachment(
                                map_row.form_id, master_id, number, filename, data,
                                res_record=self)
                            values = {
                                "state": "synced",
                                "checksum": checksum,
                                "file_size": len(data),
                                "kingdee_file_id": file_id or False,
                                "kingdee_attachment_id": (
                                    str(attachment_id) if attachment_id else False),
                                "error_message": False,
                                "attempts": 0,
                                "next_retry_at": False,
                                "synced_at": fields.Datetime.now(),
                            }
                            if ledger:
                                ledger.write(values)
                            else:
                                values.update({
                                    "res_model": self._name,
                                    "res_id": self.id,
                                    "attachment_id": attachment.id,
                                    "form_id": map_row.form_id,
                                    "company_id": company.id,
                                })
                                ledger = ledger_model.create(values)
                    except Exception as err:  # noqa: BLE001
                        _logger.warning(
                            "Kingdee attachment upload failed for %s (%s): %s",
                            self.display_name, filename, err)
                        attempts = (ledger.attempts if ledger else 0) + 1
                        delay = ATTACHMENT_RETRY_DELAYS[
                            min(attempts, len(ATTACHMENT_RETRY_DELAYS)) - 1]
                        values = {
                            "state": "error",
                            "checksum": checksum,
                            "file_size": len(data),
                            "error_message": str(err),
                            "attempts": attempts,
                            "next_retry_at": fields.Datetime.now() + timedelta(
                                minutes=delay),
                        }
                        if ledger:
                            ledger.write(values)
                        else:
                            values.update({
                                "res_model": self._name,
                                "res_id": self.id,
                                "attachment_id": attachment.id,
                                "form_id": map_row.form_id,
                                "company_id": company.id,
                            })
                            ledger = ledger_model.create(values)
                        summary["failed"] += 1
                        summary["errors"].append("%s: %s" % (filename, err))
                    else:
                        summary["synced"] += 1
                except Exception as err:  # noqa: BLE001
                    _logger.exception(
                        "Unable to read an attachment for Kingdee on %s",
                        self.display_name)
                    summary["failed"] += 1
                    summary["errors"].append(str(err))
        except Exception as err:  # noqa: BLE001 - never fail the document push
            _logger.exception("Kingdee attachment sync failed for %s", self.display_name)
            summary["failed"] += 1
            summary["errors"].append(str(err))
        if summary["failed"]:
            self._kingdee_post_message(_(
                "Kingdee attachment upload failed: %(details)s",
            ) % {"details": "; ".join(summary["errors"][:5])}, error=True)
        return summary

    def _kingdee_defer_attachment_sync(self):
        """Sync the document attachments once the business transaction commits."""
        records = self.filtered(
            lambda record: not record._kingdee_is_cancelled()
            and not getattr(record, "kingdee_skip_push", False)
            and not record._kingdee_sync_disabled()
            and str(getattr(record, "kingdee_master_id", "") or "").strip())
        if not records:
            return False
        model_name = self._name
        ids = records.ids
        registry = self.env.registry

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    for record in env[model_name].browse(ids).exists():
                        record._kingdee_sync_attachments()
            except Exception:  # noqa: BLE001 - never break the caller
                _logger.exception(
                    "Deferred Kingdee attachment push failed for %s %s",
                    model_name, ids)

        self.env.cr.postcommit.add(_run)
        return True

    def _kingdee_push_notification(self, summary):
        details = "\n".join(summary["details"])
        if not summary["failed"]:
            return self._kingdee_notify(
                _("Kingdee"),
                _("%(count)s document(s) pushed to Kingdee.") % {"count": summary["success"]},
            )
        return self._kingdee_notify(
            _("Kingdee"),
            _("%(done)s pushed, %(failed)s failed.\n%(details)s") % {
                "done": summary["success"], "failed": summary["failed"], "details": details},
            kind="danger", sticky=True,
        )

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def action_kingdee_cancel(self):
        """Settle the document in Kingdee, by hand (void, delete or close).

        The repair entry of a document the account still holds: the mirror runs by
        itself when the Odoo document is cancelled, this button repairs the ones
        cancelled while the account was unreachable, or before the mirror existed.
        """
        if not self:
            return False
        return self._kingdee_run(
            _("Cancel in Kingdee"),
            lambda record: record._kingdee_void_document())

    def _kingdee_bill_cancel_action(self):
        """What the account does with this cancelled document (``cancel_action``)."""
        self.ensure_one()
        action = (self._kingdee_bill_map().cancel_action or "cancel").strip()
        return action if action in CANCEL_ACTIONS else "cancel"

    def _kingdee_close_operation(self, form_id):
        """Operation closing the whole document of ``form_id`` in Kingdee."""
        return BILL_CLOSE_OPERATIONS.get(form_id, ("BillClose", "BillUnClose"))[0]

    def _kingdee_unclose_operation(self, form_id):
        """Operation reopening a closed document of ``form_id`` in Kingdee."""
        return BILL_CLOSE_OPERATIONS.get(form_id, ("BillClose", "BillUnClose"))[1]

    def _kingdee_set_closed(self, client, map_row, number, closed=True):
        """Close or reopen the whole document in Kingdee (business operation).

        The operation code depends on the form (see ``BILL_CLOSE_OPERATIONS``);
        it runs through ``ExcuteOperation`` like the other business operations.
        """
        self.ensure_one()
        operation = (self._kingdee_close_operation(map_row.form_id) if closed
                     else self._kingdee_unclose_operation(map_row.form_id))
        return client.execute_operation(
            map_row.form_id, operation, numbers=[number], res_record=self)

    def _kingdee_void_document(self):
        """Make the account match the cancellation of this document.

        Returns ``True`` when the account was asked to settle the copy and
        ``False`` when there was nothing to do: no Kingdee number, no account to
        talk to, or a copy the account already holds as voided. The account's own
        words are raised when it refuses, so the caller can roll the Odoo
        cancellation back instead of letting the two systems diverge.
        """
        self.ensure_one()
        number = (self._kingdee_number() or "").strip()
        if not number:
            return False
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        map_row = self._kingdee_bill_map()
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(getattr(self, "kingdee_master_id", "") or "").strip() or None)
        if not state:
            self._kingdee_mark_cancelled(
                number, _("Kingdee does not hold %s: there is nothing to cancel.") % number)
            return False
        if state.get("cancelled"):
            self._kingdee_mark_cancelled(
                number, _("Kingdee already holds %s as voided.") % number)
            return False
        action = self._kingdee_bill_cancel_action()
        status = state.get("status") or ""
        try:
            if action == "delete":
                self._kingdee_unsubmit(client, map_row, number, status)
                client.bill_action("Delete", map_row.form_id, numbers=[number], res_record=self)
                message = _("Deleted in Kingdee.")
            elif action == "close":
                self._kingdee_set_closed(client, map_row, number, closed=True)
                message = _("Closed in Kingdee.")
            else:
                self._kingdee_void_bill(client, map_row, number, status)
                message = _("Voided in Kingdee.")
        except UserError as error:
            if (status not in ("B", "C")
                    or action != "cancel"
                    or not self._kingdee_is_workflow_refusal(error)
                    or map_row.form_id in NO_BILL_CLOSE_FORMS):
                raise
            # The account holds the document audited inside an approval workflow:
            # it will neither reverse it nor delete it through the API. Closing it
            # is the strongest state the API can reach, and it is reversible.
            self._kingdee_set_closed(client, map_row, number, closed=True)
            message = _(
                "Closed in Kingdee: the account refuses to void or delete a document "
                "bound to an approval workflow (%(error)s).",
            ) % {"error": error}
        self._kingdee_mark_cancelled(number, message)
        return True

    @staticmethod
    def _kingdee_is_workflow_refusal(error):
        """Whether the account refused a reversal because of an approval workflow."""
        text = str(error)
        return any(token in text for token in WORKFLOW_ERRORS)

    def _kingdee_unsubmit(self, client, map_row, number, status):
        """Un-audit a submitted or an audited document (what Delete requires)."""
        self._kingdee_revert_to_created(client, map_row.form_id, number, status)

    def _kingdee_revert_to_created(self, client, form_id, number, status):
        """Bring a submitted or an audited copy back to the created state.

        An audited document (C) is un-audited. A submitted one (B, 'In Audit')
        is withdrawn (撤销, ``CancelAssign``); an account that refuses the
        withdrawal still gets the un-audit, which some forms accept on B.
        """
        if status == "C":
            client.bill_action("UnAudit", form_id, numbers=[number], res_record=self)
        elif status == "B":
            try:
                client.bill_action("CancelAssign", form_id, numbers=[number],
                                   res_record=self)
            except UserError:
                client.bill_action("UnAudit", form_id, numbers=[number],
                                   res_record=self)

    def _kingdee_void_bill(self, client, map_row, number, status):
        """Void a document, un-auditing it first when the account asks.

        The account publishes the void as an operation of its own; whether it
        accepts an audited document directly or insists on a created one is account
        data, so a refusal falls back to un-audit then void rather than guessing.
        """
        try:
            client.bill_action("Cancel", map_row.form_id, numbers=[number], res_record=self)
        except UserError:
            if status not in ("B", "C"):
                raise
            self._kingdee_revert_to_created(client, map_row.form_id, number, status)
            client.bill_action("Cancel", map_row.form_id, numbers=[number], res_record=self)

    def _kingdee_mark_cancelled(self, number, message):
        """Record that the copy of the document is settled on the account side."""
        form = self._kingdee_active_form()
        self.write({
            self._kingdee_field("number", form): number or self.kingdee_number,
            self._kingdee_field("state", form): "cancelled",
            self._kingdee_field("last_sync", form): fields.Datetime.now(),
            self._kingdee_field("message", form): message,
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
        })
        self._kingdee_post_message(message)

    def _kingdee_reopen_document(self):
        """Undo the cancellation in the account when the document comes back.

        A document set back to draft is sent again when it is confirmed, so its
        copy has to be editable again: un-void and un-close it, then un-audit it.
        An account that refuses keeps the Odoo document cancelled: the error is
        raised instead of pointing at a copy the account still holds as settled.
        """
        self.ensure_one()
        if self.kingdee_sync_state != "cancelled":
            return False
        number = (self._kingdee_number() or "").strip()
        if not number:
            return False
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        map_row = self._kingdee_bill_map()
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(getattr(self, "kingdee_master_id", "") or "").strip() or None)
        form = self._kingdee_active_form()
        if not state:
            # Deleted (or never pushed): the next confirmation creates it again.
            self.write({
                self._kingdee_field("state", form): "not_synced",
                self._kingdee_field("message", form): _(
                    "Kingdee does not hold the document any more: it is sent again "
                    "when the document is confirmed."),
            })
            return False
        try:
            # The un-audit comes first on purpose: it is the step the account
            # refuses on a document bound to an approval workflow, and it must fail
            # before an un-void or an un-close has changed the account, otherwise a
            # refused reopen would leave the copy half reopened.
            self._kingdee_unsubmit(client, map_row, number, state.get("status") or "")
            if state.get("cancelled"):
                client.bill_action(
                    "Uncancel", map_row.form_id, numbers=[number], res_record=self)
            if state.get("closed") and map_row.form_id not in NO_BILL_CLOSE_FORMS:
                self._kingdee_set_closed(client, map_row, number, closed=False)
        except UserError as error:
            raise UserError(_(
                "Kingdee cannot reopen %(number)s: %(error)s",
            ) % {"number": number, "error": error}) from error
        self.write({
            self._kingdee_field("state", form): "not_synced",
            self._kingdee_field("last_sync", form): fields.Datetime.now(),
            self._kingdee_field("message", form): _(
                "Reopened in Kingdee: the document is sent again on confirmation."),
        })
        return True

    # ------------------------------------------------------------------
    # Automatic push
    # ------------------------------------------------------------------
    def _kingdee_defer_push(self):
        """Push after the current transaction is committed.

        A validated transfer must never be rolled back because the account is
        unavailable, and a rolled back transfer must never leave a document in the
        account: the push therefore runs in its own transaction, opened once this one
        commits.
        """
        records = self.filtered(
            lambda record: record.kingdee_sync_state in KINGDEE_PENDING_STATES
            and not record._kingdee_is_cancelled()
            and not record.kingdee_skip_push
            and not record._kingdee_sync_disabled())
        if not records:
            return False
        model_name = self._name
        ids = records.ids
        registry = self.env.registry

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    # The state is read again here: one business event can schedule
                    # the push twice (the confirmation of a one step company calls
                    # the approval), and the second callback must find the document
                    # already sent instead of sending it a second time.
                    pending = env[model_name].browse(ids).filtered(
                        lambda record: record.kingdee_sync_state in KINGDEE_PENDING_STATES
                        and not record._kingdee_is_cancelled()
                        and not record.kingdee_skip_push
                        and not record._kingdee_sync_disabled())
                    if not pending:
                        return
                    pending._kingdee_push_records()
            except Exception:  # noqa: BLE001 - never break the caller
                _logger.exception("Deferred Kingdee push failed for %s %s",
                                  model_name, ids)

        self.env.cr.postcommit.add(_run)
        return True

    def _kingdee_can_mark_modified(self):
        """Whether the account already holds a copy this document may update."""
        self.ensure_one()
        if self._kingdee_is_cancelled() or getattr(self, "kingdee_skip_push", False):
            return False
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (getattr(self, "kingdee_master_id", "") or "").strip()
            or (getattr(self, "kingdee_number", "") or "").strip()
        )

    def _kingdee_mark_modified(self, message=None):
        """Flag the pushed documents whose source changed and queue their update.

        A pushed document stays ``audited`` in Odoo while the account holds older
        values: the write of a price, a tax or a quantity used to leave the two
        systems apart with no trace (P00370/P00371). The flag puts the document
        back in the pending states, bumps the change sequence (a push already in
        flight then does not mark it synchronized) and schedules the deferred push
        under the same switches as a first push.
        """
        records = self.filtered(
            lambda record: record._kingdee_can_mark_modified()
            and not record._kingdee_sync_disabled())
        if not records:
            return False
        body = message or _("Changed in Odoo: waiting to update Kingdee.")
        for record in records:
            already_pending = record.kingdee_sync_state == "modified"
            record.with_context(sn_kingdee_syncing=True).write({
                "kingdee_sync_state": "modified",
                "kingdee_sync_message": body,
                "kingdee_push_attempts": 0,
                "kingdee_next_retry_at": False,
                "kingdee_change_seq": (record.kingdee_change_seq or 0) + 1,
            })
            if not already_pending:
                record._kingdee_post_message(body)
        records._kingdee_auto_push()
        return True

    def _kingdee_auto_push(self):
        """Defer the push of the documents whose kind is configured to push.

        Never raises: the business transaction that calls it (confirmation of a
        purchase, sale or manufacturing order, validation of a transfer) must
        succeed even when the account is not configured or cannot be read. The
        decision phase runs in the environment of the user, the push itself runs
        after the commit, in its own transaction.
        """
        try:
            records = self.browse()
            for record in self:
                if record.kingdee_skip_push:
                    continue
                if record._kingdee_sync_disabled():
                    continue
                try:
                    map_row = record._kingdee_bill_map()
                except UserError:
                    continue
                account = record._kd_account()
                if not map_row.auto_push:
                    continue
                if account and (not account.auto_push_bills or not account.sync_enabled):
                    continue
                records |= record
            return records._kingdee_defer_push()
        except Exception:  # noqa: BLE001 - never break the business transaction
            _logger.exception("Kingdee auto push refused for %s %s", self._name, self.ids)
            return False

    def _kingdee_auto_cancel(self):
        """Settle the account copy of every cancelled document that reached it.

        Runs in the environment of the user and raises: a cancellation the account
        refuses is a cancellation the operator has to know about. A company without
        an account, a kind configured not to settle on cancellation and a document
        the account never received are simply left alone.
        """
        if self.env.context.get("sn_kingdee_skip_cancel"):
            return False
        records = self.filtered(
            lambda record: record.kingdee_sync_state in PUSHED_STATES
            and not record._kingdee_sync_disabled())
        for record in records:
            try:
                map_row = record._kingdee_bill_map()
            except UserError:
                continue
            if not map_row.auto_cancel:
                continue
            record._kingdee_void_document()
        return True

    def _kingdee_auto_reopen(self):
        """Reopen the account copy of the documents that come back to draft."""
        if self.env.context.get("sn_kingdee_skip_cancel"):
            return False
        for record in self:
            if record._kingdee_sync_disabled():
                continue
            try:
                map_row = record._kingdee_bill_map()
            except UserError:
                continue
            if not map_row.auto_cancel:
                continue
            record._kingdee_reopen_document()
        return True

    def action_kingdee_check(self):
        """Report what a push would do, calling nothing (button of the form)."""
        self.ensure_one()
        if self._kingdee_sync_disabled():
            return self._kingdee_notify(
                _("Kingdee"),
                _("Synchronization is disabled for the Kingdee account of "
                  "%(company)s. Enable it in Settings > Kingdee > Accounts before "
                  "synchronizing.",
                  company=self._kingdee_company().display_name),
                kind="warning", sticky=True,
            )
        try:
            self._kingdee_bill_check_ready()
        except UserError as err:
            return self._kingdee_notify(_("Kingdee"), str(err), kind="danger", sticky=True)
        map_row = self._kingdee_bill_map()
        return self._kingdee_notify(
            _("Kingdee"),
            _("%(document)s is ready for %(object)s (bill type %(type)s).") % {
                "document": self.display_name,
                "object": map_row.form_id,
                "type": map_row.bill_type_number,
            },
        )
