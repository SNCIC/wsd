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
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES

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

    kingdee_backfill_remaining = fields.Boolean(
        string="Remaining Quantity Only", readonly=True, copy=False,
        help="Whether this requisition was backfilled with only the quantity "
             "not already ordered on a legacy purchase order in Kingdee. The "
             "mode is kept so a retry sends the same quantity again.",
    )

    def _kingdee_is_subcontract_request(self):
        """Whether the request carries a subcontracting request line.

        Kingdee has no subcontracting requisition: an outsourcing order is
        created directly from its BoM/subcontractor and later converted into the
        standard subcontract purchase order. Planning keeps the request in Odoo
        for approval, so it must never be pushed as a ``PUR_Requisition``.
        """
        self.ensure_one()
        line_model = self.env["purchase.request.line"]
        if "sn_subcontractor_id" not in line_model._fields:
            return False
        return any(line.sn_subcontractor_id for line in self.line_ids)

    def _kingdee_bill_kind(self):
        self.ensure_one()
        if self._kingdee_is_subcontract_request():
            raise UserError(_(
                "Purchase request %s is a subcontracting request: it stays in "
                "Odoo and is not pushed to Kingdee as a purchase requisition.",
            ) % self.display_name)
        return super()._kingdee_bill_kind()

    def _kd_creator_candidates(self):
        self.ensure_one()
        candidates = [self.requested_by]
        # A supplementary requisition generated for a purchase order carries the
        # buyer of that order, even when the request itself was created by the
        # system administrator.
        orders = self.line_ids.mapped("sn_kingdee_generated_order_line_id.order_id")
        for order in orders:
            reviewer = getattr(order, "sn_reviewer_id", False)
            if reviewer:
                candidates.append(reviewer)
            if getattr(order, "user_id", False):
                candidates.append(order.user_id)
        candidates.append(self.create_uid)
        for order in orders:
            candidates.append(order.create_uid)
        return candidates

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_creator_candidates()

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

    def _kingdee_legacy_ordered_qty(self, line):
        """Quantity of a line already ordered in Kingdee without conversion.

        Historical purchase orders were saved in the account on their own before
        the requisition conversion existed. Their quantity is not visible to the
        requisition, so the backfill counts it out of the approved quantity of
        the requisition it creates. Only orders the account already holds
        without the conversion flag count: an order still waiting for its
        push-down has to find its full quantity open in the requisition.
        """
        self.ensure_one()
        total = 0.0
        for allocation in line.purchase_request_allocation_ids:
            purchase_line = allocation.purchase_line_id
            if not purchase_line:
                continue
            order = purchase_line.order_id
            if (order.state == "cancel" or purchase_line.state == "cancel"
                    or order.kingdee_sync_state == "cancelled"):
                continue
            if (((order.kingdee_master_id or order.kingdee_number or "").strip())
                    and not order.kingdee_push_down):
                total += allocation.requested_product_uom_qty or 0.0
        return total

    def _kingdee_backfill_remaining_qty(self, line):
        approved = getattr(line, "approved_qty", 0.0) or line.product_qty
        if getattr(line, "sn_business_closed", False):
            return 0.0
        return max(approved - self._kingdee_legacy_ordered_qty(line), 0.0)

    def _kingdee_backfill_remaining_mode(self):
        return bool(
            self.kingdee_backfill_remaining
            or self.env.context.get("sn_kingdee_backfill_mode") == "remaining")

    def _kingdee_payload_lines(self):
        """Lines sent in the payload (remaining ones during the backfill)."""
        lines = self._kingdee_request_lines()
        if self._kingdee_backfill_remaining_mode():
            lines = lines.filtered(
                lambda line: self._kingdee_backfill_remaining_qty(line) > 0.0)
        return lines

    def _kingdee_requester_employee(self):
        self.ensure_one()
        # An Odoo 19 employee is versioned (hr.employee inherits hr.version through
        # version_id): reading user.employee_id and its department as the requesting
        # operator fails with an ACL error when that operator is not an HR officer.
        # The requester only supplies the applicant and department codes of the
        # payload, so read them as superuser.
        user = (self.requested_by or self.create_uid).sudo()
        employee = user.employee_id or user.employee_ids[:1]
        return employee.sudo() or self.env["hr.employee"].sudo()

    def _kingdee_quantity_in_base(self, line, quantity):
        """Convert a quantity of the request line to the material base unit."""
        line_uom = line.product_uom_id or line.product_id.uom_id
        base_uom = line.product_id.uom_id or line_uom
        if line_uom and base_uom and line_uom != base_uom:
            try:
                return line_uom._compute_quantity(quantity, base_uom)
            except (UserError, ValueError):
                return quantity
        return quantity

    def _kingdee_bill_entry_count(self):
        self.ensure_one()
        return len(self._kingdee_payload_lines())

    def _kingdee_readback_entries(self, data):
        entries = data.get("ReqEntry") or data.get("FEntity") or []
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_readback_entry_count(self, data):
        return len(self._kingdee_readback_entries(data))

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        return sum(self._kingdee_payload_lines().mapped("product_qty")), 0.0

    def _kingdee_bill_entry_materials(self):
        self.ensure_one()
        return [
            (
                line.display_name,
                self._kd_product_number(line.product_id),
                (line.product_id.default_code or "").strip(),
            )
            for line in self._kingdee_payload_lines()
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
        backfill = self._kingdee_backfill_remaining_mode()
        overrides = self.env.context.get("sn_kingdee_conversion_lines") or {}
        for line in self._kingdee_payload_lines():
            entry = {}
            entry_id = int(getattr(line, "kingdee_entry_id", 0) or 0)
            if entry_id:
                entry["FEntryID"] = entry_id
            self._kd_put(entry, "FMaterialId", self._kd_ref(
                self._kd_product_number(line.product_id)))
            requested_qty = line.product_qty
            approved = getattr(line, "approved_qty", 0.0) or line.product_qty
            if backfill:
                approved = self._kingdee_backfill_remaining_qty(line)
                requested_qty = approved
            base_qty = self._kingdee_quantity_in_base(line, requested_qty)
            base_approved = self._kingdee_quantity_in_base(line, approved)
            entry["FReqQty"] = base_qty
            entry["FApproveQty"] = base_approved
            line_uom = line.product_uom_id or line.product_id.uom_id
            base_uom = line.product_id.uom_id or line_uom
            base_number = self._kd_uom_number(base_uom)
            # The account resolves a requisition unit inside the material's
            # unit group; a unit of another group is read as empty and the
            # Save is refused ("申请单位是必填项"). The material base unit is
            # the unit the account knows the material by, so every unit field
            # names it and the quantities are converted to it.
            self._kd_put(entry, "FUnitId", self._kd_ref(base_number))
            self._kd_put(entry, "FPriceUnitId", self._kd_ref(base_number))
            self._kd_put(entry, "FREQSTOCKUNITID", self._kd_ref(base_number))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(base_number))
            self._kd_put(entry, "FPurchaseOrgId", self._kd_ref(
                self._kd_org("create")))
            self._kd_put(entry, "FRequireOrgId", self._kd_ref(
                self._kd_org("create")))
            self._kd_put(entry, "FReceiveOrgId", self._kd_ref(
                self._kd_org("create")))
            entry["FPriceUnitQty"] = base_qty
            entry["FREQSTOCKQTY"] = base_qty
            entry["FBaseReqQty"] = base_qty
            entry["FBaseUnitQty"] = base_approved
            override = overrides.get(line.id) or {}
            if override.get("supplier"):
                self._kd_put(entry, "FSuggestSupplierId",
                             self._kd_ref(override["supplier"]))
            required = line.date_required
            arrival = override.get("arrival") or required
            self._kd_put(entry, "FSuggestPurDate", self._kd_date(required))
            self._kd_put(entry, "FArrivalDate", self._kd_date(arrival))
            line_note = (
                line.name or getattr(line, "specifications", "") or "").strip()
            legacy_qty = (
                self._kingdee_legacy_ordered_qty(line) if backfill else 0.0)
            if legacy_qty:
                line_note = " | ".join(part for part in (
                    line_note,
                    "Historical order quantity already in Kingdee: %s"
                    % legacy_qty) if part)
            self._kd_put(entry, "FEntryNote", line_note)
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
        lines = self._kingdee_payload_lines()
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
        if (status in ("B", "C")
                and self._kingdee_requisition_has_downstream(client, number)):
            # Kingdee refuses UnAudit once a downstream document exists: report
            # the real cause instead of the generic workflow refusal.
            raise UserError(_(
                "Kingdee requisition %(number)s already has downstream "
                "documents: it can no longer be un-audited and updated in "
                "Kingdee. Cancel those documents, or convert the remaining "
                "entries from the current Kingdee requisition.",
            ) % {"number": number})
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

    def _kingdee_align_for_conversion(self, client, supplier_number, delivery_dates,
                                      floor_date=None):
        """Keep the requisition convertible by the account's validation.

        ``PUR_Requisition-PUR_PurchaseOrder`` validates the purchase order it
        builds before returning it: the supplier is mandatory and the delivery
        date may not precede the order date. A requisition carries no supplier
        (the buyer picks it on the order) and its arrival date is the request
        date, which is often in the past by the time the order is confirmed, so
        the conversion is refused with "supplier is required" and "delivery date
        must be greater than or equal to purchase date".

        One requisition can be split over several purchase orders. The account
        refuses to un-audit a requisition once any conversion exists, so every
        entry must be made convertible on the first conversion: the entries of
        this order take its supplier and planned delivery date, the other entries
        keep a supplier of their own (their preferred vendor) and a future
        arrival date. The lines carry the entries this order buys.
        """
        self.ensure_one()
        supplier_number = (supplier_number or "").strip()
        delivery_dates = delivery_dates or {}
        if not delivery_dates or not (self.kingdee_number or self.kingdee_master_id):
            return False
        data = client.get_response_data(client.view(
            REQUISITION_FORM_ID,
            number=self.kingdee_number or None,
            record_id=self.kingdee_master_id or None,
            res_record=self))
        if not data:
            return False
        # A view is the only authority on entry ids: entries of a bill that was
        # re-saved in the account can carry a new id, and naming a stale one in
        # Save makes the account reject the payload as an empty entry list
        # ("分录实体明细信息是必填项"). Keep the line ids current before naming
        # them in the update.
        self._kingdee_store_readback(data)
        self.line_ids.invalidate_recordset(["kingdee_entry_id"])
        entries = {
            str(entry.get("Id")): entry
            for entry in self._kingdee_readback_entries(data)}
        floor = fields.Date.to_date(floor_date) if floor_date else (
            fields.Date.context_today(self))
        overrides = {}
        changed = False
        for line in self._kingdee_request_lines():
            entry = entries.get(str(line.kingdee_entry_id or "")) or {}
            current_supplier = entry.get("SuggestSupplierId")
            current_number = ""
            if isinstance(current_supplier, dict):
                current_number = str(current_supplier.get("Number") or "").strip()
            current_arrival = fields.Date.to_date(
                str(entry.get("ArrivalDate") or "")[:10]) or False
            preferred = self._kd_partner_number(
                line.supplier_id, "supplier") if line.supplier_id else ""
            target_supplier = current_number
            target_arrival = current_arrival
            if line.id in delivery_dates:
                target_supplier = supplier_number or current_number or preferred
                target_arrival = fields.Date.to_date(delivery_dates[line.id])
            else:
                if not target_supplier:
                    target_supplier = preferred
                if not target_arrival:
                    target_arrival = line.date_required or floor
            if floor and (not target_arrival or target_arrival < floor):
                target_arrival = floor
            if line.date_required and (
                    not target_arrival or target_arrival < line.date_required):
                target_arrival = line.date_required
            overrides[line.id] = {
                "supplier": target_supplier,
                "arrival": target_arrival,
            }
            if (target_supplier != current_number
                    or target_arrival != current_arrival):
                changed = True
        if not changed:
            return False
        map_row = self._kingdee_bill_map()
        number = self._kingdee_number()
        downstream = self._kingdee_requisition_has_downstream(client, number)
        if downstream:
            # The account refuses UnAudit once a downstream document exists,
            # but an audited requisition still accepts Save: align the
            # remaining entries in place so entries of several requisitions
            # convert into one purchase order with the same supplier and date.
            _logger.info(
                "Kingdee requisition %s has downstream documents; aligning "
                "the remaining entries of %s in place",
                number, self.display_name)
        else:
            self._kingdee_prepare_existing_document(client, map_row, number)
        # Un-auditing can renumber the entries as well: read them again so the
        # Save payload carries the ids the account holds right now.
        fresh = client.get_response_data(client.view(
            REQUISITION_FORM_ID,
            number=number,
            record_id=self.kingdee_master_id or None,
            res_record=self))
        if fresh:
            self._kingdee_store_readback(fresh)
            self.line_ids.invalidate_recordset(["kingdee_entry_id"])
        model = self.with_context(
            sn_kingdee_conversion_lines=overrides)._kingdee_bill_payload(client)
        try:
            client.save(map_row.form_id, model, res_record=self)
        except UserError as error:
            if not downstream:
                raise
            # The account refused the in-place alignment: keep the audited
            # requisition as it is and let the conversion use its values.
            _logger.warning(
                "Kingdee requisition %s has downstream documents and refused "
                "aligning its remaining entries: %s", number, error)
            return False
        if downstream:
            state = "audited"
            message = _(
                "Aligned the remaining entries in Kingdee: downstream documents "
                "already exist, so the requisition stays audited.")
        else:
            state, message = self._kingdee_submit_audit(client, map_row, number)
        if self._kd_approver_is_required():
            # Auditing with the WebAPI session user replaces FApproverId with
            # that session user; restore the operator (same as creator) on the
            # re-audited requisition.
            self._kingdee_ensure_approver(
                client, map_row.form_id, self.kingdee_master_id, number)
        refreshed = client.get_response_data(client.view(
            REQUISITION_FORM_ID,
            number=number,
            record_id=self.kingdee_master_id or None,
            res_record=self))
        if refreshed:
            self._kingdee_store_readback(refreshed)
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_sync_state": state,
            "kingdee_sync_message": message,
            "kingdee_last_sync_at": fields.Datetime.now(),
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
        })
        return True

    def _kingdee_requisition_has_downstream(self, client, number):
        """Whether the account already converted this requisition."""
        self.ensure_one()
        number = (number or "").strip()
        if not number:
            return False
        escaped = number.replace("'", "''")
        rows = client.iter_bill_query(
            "PUR_PurchaseOrder",
            "FBillNo,FSrcBillNo,FCancelStatus,FCloseStatus",
            filter_string="FSrcBillNo = '%s'" % escaped,
            page_size=50,
        )
        for row in rows:
            if str(row.get("FCancelStatus") or "A").strip() == "B":
                continue
            return True
        return False

    def _kingdee_is_cancelled(self):
        return self.state == "rejected"

    # ------------------------------------------------------------------
    # Backfill of the requests that existed before the purchase order conversion
    # ------------------------------------------------------------------
    def _kingdee_backfill_plan(self):
        """Decide how a historical request enters the account.

        * ``open``: the request still has quantity to buy; it is sent with the
          quantity not already ordered on a legacy Kingdee order (``remaining``)
          and stays open for the push-down of its future orders.
        * ``complete``: nothing remains to buy; it is sent with its original
          quantities and closed in the account so it cannot be ordered again.
        * ``skip``: no purchase history and nothing open (empty/cancelled).
        """
        self.ensure_one()
        plan_lines = []
        for line in self._kingdee_request_lines():
            approved = getattr(line, "approved_qty", 0.0) or line.product_qty
            legacy = self._kingdee_legacy_ordered_qty(line)
            closed = bool(getattr(line, "sn_business_closed", False))
            remaining = 0.0 if closed else max(approved - legacy, 0.0)
            plan_lines.append({
                "line": line,
                "approved": approved,
                "legacy": legacy,
                "remaining": remaining,
                "closed": closed,
            })
        if not plan_lines:
            return {"mode": "skip", "reason": "no purchase request lines",
                    "lines": plan_lines}
        has_history = any(
            entry["legacy"] or entry["line"].purchase_lines
            for entry in plan_lines)
        if self.state == "done" and not has_history:
            # A completed request that never produced a purchase order has no
            # demand left in the account to convert or receive.
            return {"mode": "skip",
                    "reason": "completed without purchase orders",
                    "lines": plan_lines}
        if any(entry["remaining"] > 0.0 for entry in plan_lines):
            return {"mode": "open", "lines": plan_lines}
        if not has_history and self.state != "done":
            return {"mode": "skip", "reason": "no purchase history",
                    "lines": plan_lines}
        return {"mode": "complete", "lines": plan_lines}

    @api.model
    def _kingdee_backfill_requests(self, domain=None, dry_run=False):
        """Synchronize the historical requests before the conversion goes live.

        Run with ``dry_run=True`` first: it reports for every request whether it
        is sent open with its remaining quantity or sent and closed as a
        historical document. One request failing never stops the batch; the
        failure is recorded on the request and returned for a retry.
        """
        if domain is None:
            domain = [
                ("state", "in", ("approved", "in_progress", "done")),
                ("kingdee_skip_push", "=", False),
            ]
        requests = self.search(domain, order="id")
        result = {
            "dry_run": dry_run, "planned": [], "synced": 0, "closed": 0,
            "skipped": [], "failed": [],
        }
        for request in requests:
            request.ensure_one()
            try:
                if request.kingdee_skip_push:
                    result["skipped"].append((
                        request.id, request.display_name,
                        "excluded from Kingdee push"))
                    continue
                plan = request._kingdee_backfill_plan()
                mode = plan["mode"]
                if mode == "skip":
                    result["skipped"].append((
                        request.id, request.display_name, plan["reason"]))
                    continue
                has_number = bool(
                    (request.kingdee_number or request.kingdee_master_id or "").strip())
                if dry_run:
                    actions = []
                    if not has_number:
                        actions.append(
                            "push remaining" if mode == "open" else "push full")
                    if mode == "complete":
                        actions.append("close")
                    result["planned"].append({
                        "id": request.id,
                        "request": request.display_name,
                        "mode": mode,
                        "actions": actions,
                        "lines": [
                            (entry["line"].display_name, entry["approved"],
                             entry["legacy"], entry["remaining"])
                            for entry in plan["lines"]
                        ],
                    })
                    continue
                client = self.env[CLIENT_MODEL].with_company(
                    request.company_id or self.env.company)
                if mode == "complete":
                    if (not has_number
                            or request.kingdee_sync_state in KINGDEE_PENDING_STATES):
                        summary = request._kingdee_push_records()
                        if not summary["success"]:
                            request.invalidate_recordset(["kingdee_sync_message"])
                            result["failed"].append((
                                request.id, request.display_name,
                                request.kingdee_sync_message
                                or "; ".join(summary.get("details") or [])))
                            continue
                        if not has_number:
                            result["synced"] += 1
                    try:
                        with self.env.cr.savepoint():
                            number = (request.kingdee_number or "").strip()
                            state = (
                                client.bill_state("PUR_Requisition", number)
                                if number else {})
                            if state and not state.get("closed"):
                                client.bill_action(
                                    "BillClose", "PUR_Requisition",
                                    numbers=[number], res_record=request)
                            request.with_context(sn_kingdee_syncing=True).write({
                                "kingdee_skip_push": True,
                                "kingdee_sync_message": _(
                                    "Closed in Kingdee as a historical purchase "
                                    "request."),
                            })
                        result["closed"] += 1
                    except Exception as error:  # noqa: BLE001
                        result["failed"].append((
                            request.id, request.display_name, str(error)))
                elif mode == "open":
                    if (not has_number
                            or request.kingdee_sync_state in KINGDEE_PENDING_STATES):
                        if not request.kingdee_backfill_remaining:
                            request.with_context(sn_kingdee_syncing=True).write({
                                "kingdee_backfill_remaining": True,
                            })
                        summary = request._kingdee_push_records()
                        if summary["success"]:
                            result["synced"] += 1
                        else:
                            request.invalidate_recordset(["kingdee_sync_message"])
                            result["failed"].append((
                                request.id, request.display_name,
                                request.kingdee_sync_message
                                or "; ".join(summary.get("details") or [])))
            except Exception as error:  # noqa: BLE001 - one request must not stop the batch
                result["failed"].append(
                    (request.id, request.display_name, str(error)))
        return result

    def _kingdee_is_generated_for_purchase_order(self):
        """Whether the request was generated from a purchase order push."""
        self.ensure_one()
        return any(
            line.sn_kingdee_generated_order_line_id for line in self.line_ids)

    def _kingdee_adopt_duplicate_number(self):
        """Adopt the requisition an earlier generated push already created."""
        return self._kingdee_is_generated_for_purchase_order()

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if self.state not in ("approved", "in_progress", "done"):
            raise UserError(_(
                "%s must be approved before it is pushed to Kingdee.",
            ) % self.display_name)
        if self.kingdee_skip_push:
            raise UserError(_(
                "%s is excluded from Kingdee push: reconcile its existing "
                "Kingdee requisition before pushing it.",
            ) % self.display_name)
        if (not (self.kingdee_master_id or "").strip()
                and not (self.kingdee_number or "").strip()
                and not self.env.context.get("sn_kingdee_allow_duplicate")
                and not self._kingdee_is_generated_for_purchase_order()):
            client = self.env[CLIENT_MODEL].with_company(
                self.company_id or self.env.company)
            exact, same = self._kingdee_find_existing_requisitions(client)
            if exact or same:
                raise UserError(_(
                    "Kingdee already holds purchase requisitions for %(date)s "
                    "(%(exact)s exact matches, %(same)s with the same material "
                    "set). Reconcile the existing requisition before pushing; "
                    "no new requisition was created.",
                ) % {
                    "date": self._kd_date(self.date_start),
                    "exact": ", ".join(exact[:8]) or _("none"),
                    "same": ", ".join(same[:8]) or _("none"),
                })
        return super()._kingdee_bill_check_ready()

    def _kingdee_duplicate_signature(self):
        """Material and quantities this request would write to the account."""
        self.ensure_one()
        signature = []
        backfill = self._kingdee_backfill_remaining_mode()
        for line in self._kingdee_payload_lines():
            requested = line.product_qty
            approved = getattr(line, "approved_qty", 0.0) or line.product_qty
            if backfill:
                approved = self._kingdee_backfill_remaining_qty(line)
                requested = approved
            signature.append((
                self._kd_product_number(line.product_id),
                round(self._kingdee_quantity_in_base(line, requested), 4),
                round(self._kingdee_quantity_in_base(line, approved), 4),
            ))
        return tuple(sorted(signature))

    def _kingdee_find_existing_requisitions(self, client):
        """Requisitions of the account for the same day and content.

        Returns ``(exact, same_materials)`` bill numbers: exact matches carry
        the same material and quantities as this request, the second list only
        shares the material set. Both are candidates the operator must review
        before a new requisition is created.
        """
        self.ensure_one()
        if not self.date_start:
            return [], []
        day = self.date_start
        filter_string = "FApplicationDate >= '%s' AND FApplicationDate < '%s'" % (
            self._kd_date(day), self._kd_date(day + timedelta(days=1)))
        rows = list(client.iter_bill_query(
            REQUISITION_FORM_ID,
            "FBillNo,FCancelStatus,FMaterialId.FNumber,FReqQty,FApproveQty",
            filter_string=filter_string, page_size=2000))
        bills = {}
        for row in rows:
            number = str(row.get("FBillNo") or "").strip()
            if not number:
                continue
            if str(row.get("FCancelStatus") or "A").strip() == "B":
                continue
            bills.setdefault(number, []).append(row)
        mine = self._kingdee_duplicate_signature()
        my_materials = tuple(sorted(entry[0] for entry in mine))
        exact, same = [], []
        for number, entries in sorted(bills.items()):
            signature = tuple(sorted((
                str(row.get("FMaterialId.FNumber") or "").strip(),
                round(float(row.get("FReqQty") or 0.0), 4),
                round(float(row.get("FApproveQty") or 0.0), 4),
            ) for row in entries))
            materials = tuple(sorted(entry[0] for entry in signature))
            if signature == mine:
                exact.append(number)
            elif materials == my_materials:
                same.append(number)
        return exact, same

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
    sn_kingdee_generated_order_line_id = fields.Many2one(
        comodel_name="purchase.order.line",
        string="Generated from Purchase Order Line",
        readonly=True, copy=False, index=True, ondelete="set null",
        help="Purchase order line that caused this requisition line to be "
             "created automatically because the order had no usable requisition "
             "quantity in Kingdee.",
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
