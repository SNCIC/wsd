# -*- coding: utf-8 -*-
"""Incoming inspections pushed to Kingdee as ``QM_InspectBill``.

The account builds its incoming inspection from the receive notice
(``PUR_ReceiveBill``) through the conversion rule ``QM_PURReceive2Inspect`` and
links it to the receive entry. The Odoo inspection therefore converts the
matching receive entry instead of creating a standalone inspection, then writes
the verdict, the accepted quantities and the use policy on the converted lines.
"""

from odoo import _, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL

INSPECTION_FORM_ID = "QM_InspectBill"
RECEIVE_BILL_FORM_ID = "PUR_ReceiveBill"
INSPECTION_CONVERSION_RULE = "QM_PURReceive2Inspect"
WRITEBACK_FORM_ID = "QM_QCWriteBack"

# Odoo verdict -> (FInspectResult, FPolicyStatus, FUsePolicy).
VERDICT_MAP = {
    "pass": ("1", "1", "A"),
    "fail": ("2", "2", "F"),
    "concession": ("2", "2", "B"),
}

# Odoo AQL strictness -> FCurrentStringency.
STRICTNESS_MAP = {
    "normal": "1",
    "tightened": "2",
    "reduced": "3",
}


class QmsInspection(models.Model):
    """An incoming inspection of a receipt, synchronized with the account."""

    _name = "qms.inspection"
    _inherit = ["qms.inspection", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "inspection"

    # One account inspection can carry the lines of several materials of the
    # same receive notice, each line inspected by its own Odoo record: the
    # number is unique per receive entry, not per document.
    _kingdee_number_unique = models.Constraint(
        "UNIQUE(kingdee_number, kingdee_source_entry_id)",
        "The Kingdee number of an inspection must be unique per receive entry.",
    )

    kingdee_source_entry_id = fields.Integer(
        string="Kingdee Receive Entry", copy=False, readonly=True,
        help="Internal id of the PUR_ReceiveBill entry this inspection was "
             "converted from.",
    )

    # ------------------------------------------------------------------
    # Identity of the document
    # ------------------------------------------------------------------
    def _kingdee_bill_kind(self):
        self.ensure_one()
        if self.stage != "iqc":
            raise UserError(_(
                "Only incoming inspections (IQC) are pushed to Kingdee.",
            ))
        return "inspection"

    def _kd_quality_validator_candidates(self):
        """Validators of the quality control transfer the inspection belongs to."""
        self.ensure_one()
        picking = self.picking_id
        validator_candidates = (
            picking._kd_validated_by_candidates()
            if picking and hasattr(picking, "_kd_validated_by_candidates")
            else []
        )
        if not validator_candidates:
            receipt = self._sn_iqc_get_receipt_picking()
            if receipt and receipt != picking \
                    and hasattr(receipt, "_kd_validated_by_candidates"):
                validator_candidates = receipt._kd_validated_by_candidates()
        return validator_candidates

    def _kd_creator_candidates(self):
        self.ensure_one()
        candidates = list(self._kd_quality_validator_candidates())
        candidates.extend([self.inspector_id, self.create_uid])
        return candidates

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_quality_validator_candidates()

    def _kingdee_number(self):
        self.ensure_one()
        return (self.kingdee_number or self.code or "").strip()

    def _kingdee_number_document_date(self):
        self.ensure_one()
        return self.inspected_at or self.create_date

    def _kingdee_is_cancelled(self):
        return self.state == "cancelled"

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kingdee_lot_quantity(self):
        """Quantity of the lot inspected: the inspection, then the receipt."""
        self.ensure_one()
        quantity = self._kd_float(self.sn_iqc_lot_qty, self.total_qty)
        if quantity:
            return quantity
        receipt = self._sn_iqc_get_receipt_picking()
        if receipt:
            moves = receipt.move_ids.filtered(
                lambda move: move.product_id == self.product_id
                and move.state != "cancel")
            quantity = sum(
                (move.quantity or move.product_uom_qty) for move in moves)
        return quantity

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        return self._kingdee_lot_quantity(), 0.0

    def _kingdee_ensure_rule_number(self, map_row):
        # The account numbers an inspection it creates by conversion.
        return False

    def _kingdee_bill_entry_materials(self):
        self.ensure_one()
        if not self.product_id:
            return []
        return [(
            self.product_id.display_name,
            self._kd_product_number(self.product_id),
            (self.product_id.default_code or "").strip(),
        )]

    def _kingdee_bill_entry_count(self):
        return 1

    def _kingdee_readback_entry_count(self, data):
        entries = data.get("Entity") or []
        return len(entries) if isinstance(entries, list) else 0

    def _kingdee_bill_check_ready(self):
        super()._kingdee_bill_check_ready()
        if not self._sn_iqc_get_receipt_picking():
            raise UserError(_(
                "%s has no receipt: an incoming inspection can only be pushed "
                "from a receipt.",
            ) % self.display_name)
        return True

    # ------------------------------------------------------------------
    # Source receive notice
    # ------------------------------------------------------------------
    def _kingdee_receipt_info(self, client):
        """Kingdee receive notice of the receipt this inspection belongs to."""
        self.ensure_one()
        receipt = self._sn_iqc_get_receipt_picking()
        if not receipt:
            raise UserError(_(
                "%s has no receipt: an incoming inspection can only be pushed "
                "from a receipt.",
            ) % self.display_name)
        links = receipt._kingdee_receive_notice_links() \
            if hasattr(receipt, "_kingdee_receive_notice_links") else []
        if not links:
            links = [{
                "master_id": (receipt.kingdee_master_id or "").strip(),
                "number": (receipt.kingdee_number or "").strip(),
            }]
        source_entry_id = str(self.kingdee_source_entry_id or "").strip()
        material = self._kd_product_number(self.product_id)
        first_error = None
        first_info = None
        for link in links:
            master_id = str(link.get("master_id") or "").strip()
            number = str(link.get("number") or "").strip()
            try:
                if not master_id:
                    if number:
                        rows = client.query_rows(
                            client.bill_query(
                                RECEIVE_BILL_FORM_ID, "FID,FBillNo",
                                filter_string="FBillNo = '%s'"
                                % number.replace("'", "''"), limit=1),
                            "FID,FBillNo")
                        if rows:
                            master_id = str(rows[0].get("FID") or "")
                    if not master_id:
                        raise UserError(_(
                            "The receipt %(receipt)s is not in Kingdee yet: push "
                            "it before the inspection %(document)s.",
                        ) % {
                            "receipt": receipt.display_name,
                            "document": self.display_name,
                        })
                data = client.get_response_data(client.view(
                    RECEIVE_BILL_FORM_ID, record_id=master_id, res_record=self))
                if not data.get("Id") or not data.get("BillNo"):
                    raise UserError(_(
                        "Kingdee did not return the receive notice %s.",
                    ) % (number or master_id))
                if data.get("CancelStatus") == "B":
                    raise UserError(_(
                        "The Kingdee receive notice %s is voided.",
                    ) % (data.get("BillNo") or number))
                info = {
                    "picking": receipt,
                    "master_id": str(data.get("Id")),
                    "number": (data.get("BillNo") or number).strip(),
                    "data": data,
                }
                entries = data.get("PUR_ReceiveEntry") or []
                if not isinstance(entries, list):
                    entries = []
                if source_entry_id and any(
                        isinstance(entry, dict)
                        and str(entry.get("Id")) == source_entry_id
                        for entry in entries):
                    return info
                if any(
                        isinstance(entry, dict)
                        and self._kd_ref_number(entry.get("MaterialID")) == material
                        for entry in entries):
                    if not source_entry_id:
                        return info
                    if first_info is None:
                        first_info = info
                    continue
                if first_info is None:
                    first_info = info
            except UserError as error:
                if first_error is None:
                    first_error = error
                continue
        if first_info is not None:
            return first_info
        if first_error is not None:
            raise first_error
        raise UserError(_(
            "The receipt %(receipt)s is not in Kingdee yet: push it before the "
            "inspection %(document)s.",
        ) % {
            "receipt": receipt.display_name,
            "document": self.display_name,
        })

    def _kingdee_source_entry(self, client, receipt_info):
        """Receive notice entry inspected by this inspection."""
        self.ensure_one()
        entries = receipt_info["data"].get("PUR_ReceiveEntry") or []
        if not isinstance(entries, list):
            entries = []
        material = self._kd_product_number(self.product_id)
        candidates = [
            entry for entry in entries
            if isinstance(entry, dict)
            and self._kd_ref_number(entry.get("MaterialID")) == material
        ]
        if not candidates:
            raise UserError(_(
                "%(document)s: the Kingdee receive notice %(number)s has no line "
                "for %(product)s.",
            ) % {
                "document": self.display_name,
                "number": receipt_info["number"],
                "product": self.product_id.display_name,
            })
        if self.kingdee_source_entry_id:
            matched = [
                entry for entry in candidates
                if str(entry.get("Id")) == str(self.kingdee_source_entry_id)
            ]
            if matched:
                return matched[0]
        open_entries = [
            entry for entry in candidates
            if self._kd_float(entry.get("ActReceiveQty"))
            - self._kd_float(entry.get("InStockQty")) > 1e-6
        ]
        return (open_entries or candidates)[0]

    def _kingdee_find_existing_inspection(self, client, receive_number,
                                          source_entry_id):
        """Inspection the account already holds for a receive notice entry."""
        escaped = (receive_number or "").replace("'", "''")
        filter_string = (
            "FSrcBillNo0 = '%s' AND FSrcEntryId0 = %s"
            % (escaped, int(source_entry_id)))
        try:
            payload = client.bill_query(
                INSPECTION_FORM_ID,
                "FID,FBillNo,FSrcBillNo0,FSrcEntryId0",
                filter_string=filter_string, limit=2)
            rows = client.query_rows(
                payload, "FID,FBillNo,FSrcBillNo0,FSrcEntryId0")
        except UserError:
            return {}
        return rows[0] if rows else {}

    def _kingdee_view_inspection(self, client, master_id, number):
        if master_id:
            data = client.get_response_data(client.view(
                INSPECTION_FORM_ID, record_id=str(master_id), res_record=self))
        else:
            data = client.get_response_data(client.view(
                INSPECTION_FORM_ID, number=number, res_record=self))
        if not data.get("Id") or not data.get("BillNo"):
            raise UserError(_(
                "Kingdee did not return the inspection %s.",) % number)
        if data.get("CancelStatus") == "B":
            raise UserError(_(
                "The Kingdee inspection %s is voided.",) % number)
        return data

    def _kingdee_push_down_inspection(self, client, receipt_info,
                                      source_entry_id):
        """Convert the receive notice entry into an inspection."""
        answer = client.push(
            RECEIVE_BILL_FORM_ID, receipt_info["master_id"],
            [str(source_entry_id)], INSPECTION_CONVERSION_RULE,
            INSPECTION_FORM_ID, self)
        result = client.get_result(answer)
        status = result.get("ResponseStatus")
        if not isinstance(status, dict):
            status = {}
        entities = status.get("SuccessEntitys") or []
        if not status.get("IsSuccess") or not entities:
            raise UserError(_(
                "Kingdee refused the conversion of the receive notice %(notice)s "
                "into an inspection: %(message)s",
            ) % {
                "notice": receipt_info["number"],
                "message": status.get("Message") or status.get("Errors")
                or _("no status"),
            })
        if len(entities) != 1 or not isinstance(entities[0], dict):
            raise UserError(_(
                "Kingdee returned %(count)s inspections from the receive notice: "
                "the conversion must create one.",
            ) % {"count": len(entities)})
        entity = entities[0]
        target_id = str(entity.get("Id") or "").strip()
        number = str(entity.get("Number") or "").strip()
        if not target_id or not number:
            raise UserError(_(
                "Kingdee converted the receive notice without returning the "
                "inspection number and internal id.",
            ))
        return {"Id": target_id, "BillNo": number}

    # ------------------------------------------------------------------
    # Push
    # ------------------------------------------------------------------
    def _kingdee_inspection_entry_applied(self, entry, result_code,
                                          policy_status, use_policy, lot_qty,
                                          qualified, unqualified):
        """Whether the account line already carries this verdict and quantity.

        One account inspection can hold the lines of several materials of the
        same receive notice. The first Odoo inspection that converts the notice
        audits the document with every line; a sibling inspection for another
        line must adopt the audited document (Kingdee refuses to un-audit it
        once the receive notice is linked to a stock-in) when its line already
        shows the same result and use policy.
        """
        if not isinstance(entry, dict):
            return False
        if str(entry.get("InspectResult") or "").strip() != result_code:
            return False
        if str(entry.get("QCStatus") or "").strip() != "3":
            return False

        def same(value, expected):
            return abs(self._kd_float(value) - expected) <= 1e-6

        if not (
                same(entry.get("InspectQty"), lot_qty)
                and same(entry.get("BaseInspectQty"), lot_qty)
                and same(entry.get("QualifiedQty"), qualified)
                and same(entry.get("UnqualifiedQty"), unqualified)):
            return False
        policies = [
            policy for policy in entry.get("PolicyDetail") or []
            if isinstance(policy, dict) and policy.get("Id")
        ]
        if not policies:
            return False
        for policy in policies:
            if str(policy.get("PolicyStatus") or "").strip() != policy_status:
                return False
            if str(policy.get("UsePolicy") or "").strip() != use_policy:
                return False
            if not same(policy.get("PolicyQty"), lot_qty):
                return False
        return True

    def _kingdee_writeback_links(self, data):
        """Writeback lines (entry id, number) the inspection lines link to."""
        self.ensure_one()
        links = []
        entries = data.get("Entity") if isinstance(data, dict) else None
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("QCFormId") or "").strip() != WRITEBACK_FORM_ID:
                continue
            number = str(entry.get("QCBillNo") or "").strip()
            entry_id = str(entry.get("Id") or "").strip()
            if number and entry_id.isdigit():
                links.append((int(entry_id), number))
        return links

    def _kingdee_audit_writebacks(self, client, data):
        """Bring the writeback lines the inspection audit left behind to audited.

        Saving a line as QC-complete before the audit makes Kingdee report
        "cannot move from QC complete to QC complete": the inspection ends
        audited while its automatic writeback line stays re-audit (D) or
        submitted (B), which blocks un-auditing the inspection later. Submit and
        audit those writeback lines so both documents end audited; when Kingdee
        refuses the writeback (the receive notice already carries the written
        back quantities) the rejection is returned as a warning instead of
        failing the inspection push.
        """
        self.ensure_one()
        warnings = []
        for entry_id, writeback_no in self._kingdee_writeback_links(data):
            try:
                writeback = client.get_response_data(client.view(
                    WRITEBACK_FORM_ID, record_id=str(entry_id),
                    res_record=self))
                status = str(writeback.get("DocumentStatus") or "").strip()
                if status == "C":
                    continue
                if status in ("Z", "A", "D"):
                    try:
                        client.bill_action(
                            "Submit", WRITEBACK_FORM_ID,
                            numbers=[writeback_no], ids=[entry_id],
                            res_record=self)
                    except UserError as err:
                        if not self._kingdee_is_benign_action_error(err):
                            raise
                client.bill_action(
                    "Audit", WRITEBACK_FORM_ID, numbers=[writeback_no],
                    ids=[entry_id], res_record=self)
                writeback = client.get_response_data(client.view(
                    WRITEBACK_FORM_ID, record_id=str(entry_id),
                    res_record=self))
                status = str(writeback.get("DocumentStatus") or "").strip()
                if status != "C":
                    warnings.append(_(
                        "Inspection writeback %(writeback)s is not audited.",
                    ) % {"writeback": writeback_no})
            except UserError as err:
                warnings.append(_(
                    "Inspection writeback %(writeback)s is not audited: "
                    "%(message)s",
                ) % {"writeback": writeback_no, "message": err})
        return warnings

    def _kingdee_apply_inspection(self, client, map_row, number, master_id):
        """Write the Odoo verdict, quantities and use policy on the account copy."""
        self.ensure_one()
        data = self._kingdee_view_inspection(client, master_id, number)
        entries = data.get("Entity") or []
        if not isinstance(entries, list):
            entries = []
        material = self._kd_product_number(self.product_id)
        entry = None
        if self.kingdee_source_entry_id:
            entry = next(
                (row for row in entries
                 if isinstance(row, dict)
                 and str(row.get("SrcEntryId") or "")
                 == str(self.kingdee_source_entry_id)),
                None)
        if not entry:
            entry = next(
                (row for row in entries
                 if isinstance(row, dict)
                 and self._kd_ref_number(row.get("MaterialId")) == material),
                entries[0] if entries and isinstance(entries[0], dict) else None)
        if not entry or not entry.get("Id"):
            raise UserError(_(
                "The Kingdee inspection %s has no line for %s.",
            ) % (number, self.product_id.display_name))
        verdict = VERDICT_MAP.get(self.result)
        if not verdict:
            raise UserError(_(
                "Inspection %(document)s has no verdict that can be pushed "
                "(verdict: %(result)s).",
            ) % {
                "document": self.display_name,
                "result": self.result or "-",
            })
        result_code, policy_status, use_policy = verdict
        lot_qty = self._kingdee_lot_quantity()
        if self.result == "fail":
            qualified = 0.0
            unqualified = lot_qty
        else:
            qualified = lot_qty
            unqualified = 0.0
        status = str(data.get("DocumentStatus") or "").strip()
        if status == "C" and self._kingdee_inspection_entry_applied(
                entry, result_code, policy_status, use_policy, lot_qty,
                qualified, unqualified):
            # An already audited inspection of the same receive notice
            # carries this line with the same verdict: adopt it as it is.
            return data, True
        inspected_at = self.inspected_at or fields.Datetime.now()
        entity_values = {
            "FEntryID": entry.get("Id"),
            "FInspectResult": result_code,
            "FQCStatus": "3",
            "FCurrentStringency": STRICTNESS_MAP.get(self.strictness, "1"),
            "FInspectQty": lot_qty,
            "FBaseInspectQty": lot_qty,
            "FQualifiedQty": qualified,
            "FBaseQualifiedQty": qualified,
            "FUnqualifiedQty": unqualified,
            "FBaseUnqualifiedQty": unqualified,
            "FInspectStartDate": self._kd_datetime(inspected_at),
            "FInspectEndDate": self._kd_datetime(inspected_at),
        }
        if self.sample_qty:
            entity_values["FSampleQty"] = int(self.sample_qty)
        if self.note:
            entity_values["FMemo"] = self.note[:255]
        if self.sn_iqc_manufacturer:
            entity_values["F_QNBG_Text"] = self.sn_iqc_manufacturer
        supplier_lot = self.sn_iqc_production_batch or (
            self.lot_id.supplier_batch_no if self.lot_id else False)
        if supplier_lot:
            entity_values["FSupplierLot"] = supplier_lot
        policy_rows = []
        for policy in entry.get("PolicyDetail") or []:
            if not isinstance(policy, dict) or not policy.get("Id"):
                continue
            policy_rows.append({
                "FDetailID": policy.get("Id"),
                "FPolicyStatus": policy_status,
                "FUsePolicy": use_policy,
                "FPolicyQty": lot_qty,
                "FBasePolicyQty": lot_qty,
                "FInstockFlag": policy.get("InstockFlag") or "0",
            })
        if policy_rows:
            entity_values["FPolicyDetail"] = policy_rows
        item_rows = []
        item_status = "1" if self.result in ("pass", "concession") else "2"
        item_result = item_status
        for item in entry.get("ItemDetail") or []:
            if not isinstance(item, dict) or not item.get("Id"):
                continue
            item_number = self._kd_ref_number(item.get("InspectItemId"))
            row = {
                "FDetailID": item.get("Id"),
                "FAnalysisMethod": item.get("AnalysisMethod") or "2",
                "FDefectlevel1": item.get("DefectLevel1") or "2",
                "FCompareSymbol": item.get("CompareSymbol") or "1",
                "FItemStatus": item_status,
                "FInspectResult1": item_result,
            }
            if item_number:
                row["FInspectItemId"] = self._kd_ref(item_number)
            if item.get("SampleQty") is not None:
                row["FSampleQty1"] = item.get("SampleQty")
            item_rows.append(row)
        if item_rows:
            entity_values["FItemDetail"] = item_rows
        model = {
            "FID": data.get("Id"),
            "FDate": self._kd_date(inspected_at),
            "FEntity": [entity_values],
        }
        creator_ref = self._kd_creator_ref()
        if creator_ref:
            model["FCreatorId"] = creator_ref
        approver_ref = self._kd_approver_ref()
        if approver_ref:
            model["FApproverId"] = approver_ref
        if status in ("B", "C"):
            client.bill_action(
                "UnAudit", map_row.form_id, numbers=[number], res_record=self)
        client.save(
            map_row.form_id, model, res_record=self, IsDeleteEntry="False")
        data = self._kingdee_view_inspection(client, master_id, number)
        self._kingdee_check_creator_applied(data, creator_ref, number)
        self._kingdee_check_approver_applied(data, approver_ref, number)
        return data, False

    def _kingdee_push_one(self):
        """Convert the receive notice entry, write the verdict and audit."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled inspection is not pushed to Kingdee.",
            ) % self.display_name)
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        receipt_info = self._kingdee_receipt_info(client)
        source_entry = self._kingdee_source_entry(client, receipt_info)
        source_entry_id = str(source_entry.get("Id") or "").strip()
        if not source_entry_id:
            raise UserError(_(
                "The Kingdee receive notice %(number)s has no entry for "
                "%(product)s.",
            ) % {
                "number": receipt_info["number"],
                "product": self.product_id.display_name,
            })
        number = (self.kingdee_number or "").strip()
        master_id = (self.kingdee_master_id or "").strip()
        converted = not (number or master_id)
        try:
            if converted:
                existing = self._kingdee_find_existing_inspection(
                    client, receipt_info["number"], source_entry_id)
                if existing.get("FID") and existing.get("FBillNo"):
                    master_id = str(existing.get("FID"))
                    number = str(existing.get("FBillNo")).strip()
                else:
                    pushed = self._kingdee_push_down_inspection(
                        client, receipt_info, source_entry_id)
                    master_id = pushed["Id"]
                    number = pushed["BillNo"]
                identity = {
                    "kingdee_number": number,
                    "kingdee_master_id": master_id,
                    "kingdee_source_entry_id": int(source_entry_id),
                    "kingdee_sync_state": "saved",
                    "kingdee_sync_message": _(
                        "Converted from the receive notice %(notice)s: "
                        "%(number)s.",
                    ) % {
                        "notice": receipt_info["number"],
                        "number": number,
                    },
                }
                if not self.search_count([
                        ("id", "!=", self.id),
                        ("code", "=", number)]):
                    identity["code"] = number
                self.with_context(
                    sn_kingdee_syncing=True, sn_kingdee_skip_numbering=True,
                ).write(identity)
            data, adopted = self._kingdee_apply_inspection(
                client, map_row, number, master_id)
            if map_row.auto_audit:
                status = str(data.get("DocumentStatus") or "").strip()
                if status != "C":
                    self._kingdee_submit_audit(client, map_row, number)
                    data = self._kingdee_view_inspection(
                        client, master_id, number)
            if not adopted:
                self._kingdee_ensure_approver(
                    client, map_row.form_id, master_id, number)
            data = self._kingdee_view_inspection(client, master_id, number)
            status = str(data.get("DocumentStatus") or "").strip()
            writeback_warnings = []
            if status == "C":
                writeback_warnings = self._kingdee_audit_writebacks(
                    client, data)
            now = fields.Datetime.now()
            quantity, _amount = self._kingdee_bill_qty_amount()
            sync_message = _(
                "Read back from Kingdee: %(number)s, status %(status)s.",
            ) % {
                "number": data.get("BillNo") or number,
                "status": status,
            }
            if writeback_warnings:
                sync_message = " ".join([sync_message] + writeback_warnings)
            values = {
                "kingdee_number": number,
                "kingdee_master_id": master_id,
                "kingdee_sync_state": {
                    "C": "audited", "B": "submitted"}.get(status, "saved"),
                "kingdee_pushed_at": now,
                "kingdee_last_sync_at": now,
                "kingdee_verified_at": now,
                "kingdee_pushed_qty": quantity,
                "kingdee_push_attempts": 0,
                "kingdee_next_retry_at": False,
                "kingdee_sync_message": sync_message,
            }
            self.with_context(
                sn_kingdee_syncing=True, sn_kingdee_skip_numbering=True,
            ).write(values)
            self._kingdee_post_message(_(
                "Pushed to Kingdee: %(number)s (%(state)s).",
            ) % {
                "number": values["kingdee_number"],
                "state": self._kingdee_state_label(values["kingdee_sync_state"]),
            })
            return values
        except Exception as err:
            if converted and number and master_id:
                err.kingdee_notice_number = number
                err.kingdee_master_id = master_id
            raise

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def action_submit_result(self):
        result = super().action_submit_result()
        self.filtered(
            lambda record: record.stage == "iqc" and record.state == "done"
        )._kingdee_auto_push()
        return result

    def action_mark_concession(self):
        result = super().action_mark_concession()
        self.filtered(
            lambda record: record.stage == "iqc" and record.state == "done"
        )._kingdee_auto_push()
        return result

    def action_reset_open(self):
        result = super().action_reset_open()
        records = self.filtered(
            lambda record: record.stage == "iqc"
            and record.state in ("draft", "in_progress"))
        cancelled = records.filtered(
            lambda record: record.kingdee_sync_state == "cancelled")
        if cancelled:
            cancelled._kingdee_auto_reopen()
        pushed = records.filtered(
            lambda record: record.kingdee_sync_state != "cancelled"
            and (record.kingdee_number or record.kingdee_master_id))
        for record in pushed:
            record.with_context(sn_kingdee_syncing=True).write({
                "kingdee_sync_state": "modified",
                "kingdee_sync_message": _(
                    "Reopened in Odoo: waiting for the new verdict."),
                "kingdee_push_attempts": 0,
                "kingdee_next_retry_at": False,
            })
        return result

    def action_cancel(self):
        result = super().action_cancel()
        self._kingdee_auto_cancel()
        return result
