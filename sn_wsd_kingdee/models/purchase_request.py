# -*- coding: utf-8 -*-
"""Purchase requests pushed to ``PUR_Requisition``.

The account keeps purchase requisitions (采购申请单) as the source of every
purchase order: a purchase order is created by converting an audited requisition
(``Push``, see models/purchase_order.py) and never saved on its own. The
requisition carries the demand only (material, quantity, unit, required date and
organizations); prices and suppliers are entered on the purchase order the
conversion creates.

The account has no approval workflow on this object: the integration user saves,
submits and audits the document directly, so a request is pushed as soon as the
Odoo approval makes it ``approved``. The account's mandatory fields are the four
header values (bill type, application organization, request type and application
date) and six entry values (material, pricing unit, unit, stock unit, demand
organization and purchase organization).

The requisition entries are the source of a later conversion: after the push the
read-back stores each entry's internal id on its ``purchase.request.line``
(``kingdee_entry_id``), which the purchase order adapter names as ``EntryIds``
and matches against the link rows the conversion writes on the target order.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)

PURCHASE_REQUEST_KIND = "purchase_requisition"
REQUISITION_FORM_ID = "PUR_Requisition"


class PurchaseRequest(models.Model):
    """A purchase request of the MES, pushed as ``PUR_Requisition``."""

    _name = "purchase.request"
    _inherit = ["purchase.request", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = PURCHASE_REQUEST_KIND

    # Header fields the Kingdee payload reads: a write of one of them on a
    # request the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "name", "company_id", "requested_by", "assigned_to", "date_start",
        "picking_type_id", "description", "origin", "line_ids",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new request the way the Kingdee account does."""
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, REQUISITION_FORM_ID, "CGSQD01_SYS",
                document_date=vals.get("date_start")
                or fields.Date.context_today(self),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kingdee_request_lines(self):
        """Lines the requisition is sent with, in a stable order."""
        self.ensure_one()
        return self.line_ids.filtered(
            lambda line: line.product_id and line.product_qty
            and not line.cancelled).sorted("id")

    def _kingdee_requester_employee(self):
        self.ensure_one()
        user = self.requested_by or self.create_uid
        employee = getattr(user, "employee_id", False)
        if not employee:
            employee = getattr(user, "employee_ids", False)[:1]
        return employee or self.env["hr.employee"]

    def _kingdee_bill_entry_count(self):
        self.ensure_one()
        return len(self._kingdee_request_lines())

    def _kingdee_readback_entries(self, data):
        entries = data.get("ReqEntry") or data.get("FEntity") or []
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_readback_entry_count(self, data):
        return len(self._kingdee_readback_entries(data))

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        return sum(self._kingdee_request_lines().mapped("product_qty")), 0.0

    def _kingdee_bill_entry_materials(self):
        self.ensure_one()
        return [
            (
                line.display_name,
                self._kd_product_number(line.product_id),
                (line.product_id.default_code or "").strip(),
            )
            for line in self._kingdee_request_lines()
        ]

    def _kingdee_bill_parts(self, kind, map_row, account):
        """Fields of ``PUR_Requisition``: header flat, entries under ``FEntity``."""
        self.ensure_one()
        employee = self._kingdee_requester_employee()
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FApplicationOrgId",
                     self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBillTypeID",
                     self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FRequestType", "Material")
        self._kd_put(
            header, "FApplicationDate",
            self._kd_date(self.date_start or fields.Date.context_today(self)))
        if employee:
            self._kd_put(header, "FApplicantId", self._kd_ref(
                self._kd_employee_number(employee)))
            self._kd_put(header, "FApplicationDeptId", self._kd_ref(
                self._kd_department_number(employee.department_id)))
        self._kd_put(
            header, "FCurrencyId",
            self._kd_ref(self._kd_currency_number(
                self.company_id.currency_id)))
        note = " | ".join(
            part for part in (
                (self.origin or "").strip(),
                (self.description or "").strip(),
            ) if part)
        self._kd_put(header, "FNote", note)

        entries = []
        for line in self._kingdee_request_lines():
            entry = {}
            self._kd_put(entry, "FMaterialId", self._kd_ref(
                self._kd_product_number(line.product_id)))
            entry["FReqQty"] = line.product_qty
            approved = getattr(line, "approved_qty", 0.0) or line.product_qty
            entry["FApproveQty"] = approved
            uom = line.product_uom_id or line.product_id.uom_id
            base_uom = line.product_id.uom_id or uom
            uom_number = self._kd_uom_number(uom)
            base_number = self._kd_uom_number(base_uom)
            self._kd_put(entry, "FUnitId", self._kd_ref(uom_number))
            self._kd_put(entry, "FPriceUnitId", self._kd_ref(uom_number))
            self._kd_put(entry, "FREQSTOCKUNITID", self._kd_ref(base_number))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(base_number))
            self._kd_put(entry, "FPurchaseOrgId", self._kd_ref(
                self._kd_org("create")))
            self._kd_put(entry, "FRequireOrgId", self._kd_ref(
                self._kd_org("create")))
            self._kd_put(entry, "FReceiveOrgId", self._kd_ref(
                self._kd_org("create")))
            if uom and base_uom and uom != base_uom:
                base_qty = uom._compute_quantity(line.product_qty, base_uom)
                base_approved = uom._compute_quantity(approved, base_uom)
            else:
                base_qty, base_approved = line.product_qty, approved
            entry["FPriceUnitQty"] = line.product_qty
            entry["FREQSTOCKQTY"] = base_qty
            entry["FBaseReqQty"] = base_qty
            entry["FBaseUnitQty"] = base_approved
            required = line.date_required
            self._kd_put(entry, "FSuggestPurDate", self._kd_date(required))
            self._kd_put(entry, "FArrivalDate", self._kd_date(required))
            self._kd_put(entry, "FEntryNote", (
                line.name or getattr(line, "specifications", "") or "").strip())
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    # ------------------------------------------------------------------
    # Read-back
    # ------------------------------------------------------------------
    def _kingdee_store_readback(self, data):
        """Keep the Kingdee entry id of every requisition line."""
        self.ensure_one()
        entries = sorted(
            self._kingdee_readback_entries(data),
            key=lambda entry: entry.get("Seq") or 0)
        lines = self._kingdee_request_lines()
        if not entries or len(entries) != len(lines):
            return
        for line, entry in zip(lines, entries):
            entry_id = entry.get("Id")
            material = entry.get("MaterialId")
            number = ""
            if isinstance(material, dict):
                number = (material.get("Number") or "").strip()
            product = line.product_id
            product_number = self._kd_product_number(product)
            if not entry_id:
                continue
            if (number and product_number
                    and number != product_number):
                continue
            line.with_context(sn_kingdee_syncing=True).write({
                "kingdee_entry_id": int(entry_id),
            })

    def _kingdee_read_requisition_entries(self, client=None):
        """Read the requisition back and keep the internal id of its lines."""
        self.ensure_one()
        if not (self.kingdee_number or self.kingdee_master_id):
            return False
        client = client or self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        data = client.get_response_data(client.view(
            REQUISITION_FORM_ID,
            number=self.kingdee_number or None,
            record_id=self.kingdee_master_id or None,
            res_record=self))
        if data:
            self._kingdee_store_readback(data)
        return True

    # ------------------------------------------------------------------
    # Lifecycle of an already pushed requisition
    # ------------------------------------------------------------------
    def _kingdee_is_existing_document(self):
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip()
        )

    def _kingdee_prepare_existing_document(self, client, map_row, number):
        """Un-close and un-audit the copy before saving an update."""
        self.ensure_one()
        if not self._kingdee_is_existing_document():
            return False
        state = client.bill_state(map_row.form_id, number)
        if not state:
            if (self.kingdee_master_id or "").strip():
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": False,
                })
            return False
        if state.get("cancelled"):
            raise UserError(_(
                "%(document)s is voided in Kingdee (%(number)s): reopen it in "
                "Kingdee or reset the request before updating it.",
            ) % {"document": self.display_name, "number": number})
        status = state.get("status") or ""
        closed = bool(state.get("closed"))
        if closed:
            client.bill_action(
                "BillUnClose", map_row.form_id, numbers=[number], res_record=self)
        try:
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", map_row.form_id, numbers=[number], res_record=self)
        except UserError:
            if closed:
                try:
                    client.bill_action(
                        "BillClose", map_row.form_id, numbers=[number], res_record=self)
                except Exception:  # noqa: BLE001 - keep the original refusal
                    _logger.warning(
                        "Kingdee could not re-close %s after a failed un-audit", number)
            raise
        return True

    def _kingdee_is_cancelled(self):
        return self.state == "rejected"

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if self.state not in ("approved", "in_progress", "done"):
            raise UserError(_(
                "%s must be approved before it is pushed to Kingdee.",
            ) % self.display_name)
        return super()._kingdee_bill_check_ready()

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and not self.env.context.get("sn_kingdee_skip_numbering")
                and any(field in vals for field in self._kingdee_change_watched_fields)):
            requests = self.filtered(
                lambda request: request._kingdee_can_mark_modified()
                and not request._kingdee_is_cancelled())
            if requests:
                requests._kingdee_mark_modified()
        return result

    def _kingdee_push_one(self):
        """Attach the Kingdee identity to a failure after the document exists.

        A savepoint rollback after the account saved the document would lose the
        identity it returned; the push runner keeps the number and internal id
        from the exception so a retry updates the same requisition instead of
        creating a second one.
        """
        try:
            return super()._kingdee_push_one()
        except Exception as err:
            number = (self.kingdee_number or "").strip()
            master_id = (self.kingdee_master_id or "").strip()
            if number:
                err.kingdee_notice_number = number
            if master_id:
                err.kingdee_master_id = master_id
            raise

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def button_approved(self):
        result = super().button_approved()
        approved = self.filtered(lambda request: request.state == "approved")
        if approved:
            approved._kingdee_auto_push()
        return result

    def button_in_progress(self):
        result = super().button_in_progress()
        pending = self.filtered(
            lambda request: request.state == "in_progress"
            and not request._kingdee_is_cancelled())
        if pending:
            pending._kingdee_auto_push()
        return result

    def button_rejected(self):
        result = super().button_rejected()
        rejected = self.filtered(lambda request: request.state == "rejected")
        if rejected:
            rejected._kingdee_auto_cancel()
        return result

    def button_draft(self):
        result = super().button_draft()
        self.filtered(
            lambda request: request.kingdee_sync_state == "cancelled"
        )._kingdee_auto_reopen()
        return result


class PurchaseRequestLine(models.Model):
    """A purchase request line: its material, quantity and entry id in Kingdee."""

    _inherit = "purchase.request.line"

    kingdee_entry_id = fields.Integer(
        string="Kingdee Entry Id", readonly=True, copy=False,
        help="Internal id of this line in the Kingdee purchase requisition. A "
             "purchase order names it as its source when the requisition is "
             "pushed down into it.",
    )

    _kingdee_change_watched_fields = (
        "product_id", "product_qty", "approved_qty", "product_uom_id",
        "date_required", "name", "specifications", "description", "cancelled",
    )

    def _kingdee_mark_requests_modified(self):
        requests = self.mapped("request_id").filtered(
            lambda request: request._kingdee_can_mark_modified()
            and not request._kingdee_is_cancelled())
        if requests:
            requests._kingdee_mark_modified()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            lines._kingdee_mark_requests_modified()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in self._kingdee_change_watched_fields)):
            self._kingdee_mark_requests_modified()
        return result

    def unlink(self):
        requests = self.mapped("request_id").filtered(
            lambda request: request._kingdee_can_mark_modified()
            and not request._kingdee_is_cancelled())
        result = super().unlink()
        if requests and not self.env.context.get("sn_kingdee_syncing"):
            requests._kingdee_mark_modified()
        return result
