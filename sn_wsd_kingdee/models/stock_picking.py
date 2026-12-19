# -*- coding: utf-8 -*-
"""Transfers pushed to Kingdee: purchase receipt, vendor return, other receipt and
delivery, direct transfer, and the four production transfers.

**The kind of a transfer is read on its operation type**, never on the code or the
name: this database shares the ``incoming``, ``outgoing`` and ``internal`` codes
between the standard operations, the other operations, the vendor return and the
four MES operations. The operation type is compared with the types of its warehouse,
which is the only authoritative table (``sn_wsd_stock.models.stock_move.
_get_sn_operation_kind()`` reaches the same conclusion).

**A three step reception is three transfers** (receipt, quality control, storage).
Only the storage transfer is pushed as ``STK_InStock``: it is the one carrying the
final location and the batch a purchase receipt needs. That is what the mapping row
of the ``receipt`` kind says (``store_type_id``) and it is a data decision, not a
code one.

**The quantity is read on the move lines, one line per batch**, because a receipt of
a tracked product splits its quantity over several batches and a document whose
lines do not add up is refused by the audit of the account. The quantity field
differs per object (``FRealQty`` received, ``FQty`` other receipt, ``FRMREALQTY``
return, ``FActualQty`` material issue) and is centralised in
``kingdee_bill_mixin.QTY_FIELDS``.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Warehouse field of the operation type of each kind, and the order they are tested
# in. The explicit kinds come first: an other receipt is also an incoming transfer
# and a vendor return is also an outgoing one, so the standard types must be tested
# last or they would swallow them.
KIND_BY_WAREHOUSE_FIELD = (
    ("other_in_type_id", "other_in"),
    ("other_out_type_id", "other_out"),
    ("sn_unstored_return_type_id", "vendor_return"),
    # The material issue of a manufacturing order is the native pick components
    # picking of the current flow: the components leave the stock for the
    # workshop store before the order consumes them.
    ("pbm_type_id", "mes_issue"),
    ("store_type_id", "receipt"),
    ("int_type_id", "internal_transfer"),
    ("out_type_id", "delivery"),
    # The receipt and quality control steps of a three step reception are never
    # pushed: they carry no final location and no batch. They are listed so the
    # reason is explicit instead of "no mapping found".
    ("in_type_id", "receipt_step"),
    ("qc_type_id", "receipt_step"),
)

# Operation kinds of the retired MES requisitions: their operation types are no
# longer linked to the warehouse, so the sequence code of the type is the only
# marker left (see sn_wsd_stock.models.stock_move.LEGACY_MES_KINDS).
LEGACY_MES_KINDS = {
    "sn.wsd.mes.picking.issue": "mes_issue",
    "sn.wsd.mes.picking.return": "mes_return",
    "sn.wsd.mes.picking.over": "mes_over_pick",
    "sn.wsd.mes.picking.receipt": "mes_fg_receipt",
}


class StockPicking(models.Model):
    """A transfer of the MES, pushed as the Kingdee document of its operation."""

    _name = "stock.picking"
    _inherit = ["stock.picking", "sn.wsd.kingdee.bill.mixin"]

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new transfer the way the Kingdee account does.

        The number of a transfer that is pushed follows the coding rule of its
        Kingdee object and bill type, so the Odoo name and the ``FBillNo`` sent
        to the account stay the same. The operation kind is resolved on a new
        record holding the operation type and the return link of the values.
        """
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        if not self.env.context.get("sn_kingdee_skip_numbering"):
            defaults = self.default_get(["picking_type_id", "company_id"])
            for vals in vals_list:
                if vals.get("kingdee_number") or vals.get("kingdee_master_id"):
                    continue
                picking_type_id = vals.get("picking_type_id") or defaults.get(
                    "picking_type_id")
                if not picking_type_id:
                    continue
                picking_type = self.env["stock.picking.type"].browse(picking_type_id)
                company_id = (
                    vals.get("company_id") or picking_type.company_id.id
                    or defaults.get("company_id") or self.env.company.id)
                company = self.env["res.company"].browse(company_id)
                if not rule_model._sn_company_has_account(company):
                    continue
                proxy_vals = {
                    "picking_type_id": picking_type.id,
                    "company_id": company_id,
                    "return_id": vals.get("return_id"),
                }
                if "sn_reversal_source_id" in self._fields:
                    proxy_vals["sn_reversal_source_id"] = vals.get(
                        "sn_reversal_source_id")
                proxy = self.with_company(company).new(proxy_vals)
                kind = proxy._kingdee_picking_kind()
                if not kind:
                    continue
                bill_map_model = self.env["sn.wsd.kingdee.bill.map"].sudo()
                map_domain = [
                    ("kind", "=", kind),
                    ("model_name", "=", self._name),
                ]
                row = bill_map_model.search(
                    map_domain + [("active", "=", True)], limit=1) \
                    or bill_map_model.search(map_domain, order="id", limit=1)
                if not row:
                    continue
                number = rule_model.with_company(company)._sn_allocate_number(
                    company, row.form_id, row.bill_type_number,
                    document_date=vals.get("scheduled_date")
                    or vals.get("date_done"),
                    create_date=fields.Datetime.now())
                if number:
                    vals["name"] = number
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Kind of the document
    # ------------------------------------------------------------------
    def _kingdee_picking_kind(self):
        """Business kind of the transfer, read on its operation type."""
        self.ensure_one()
        if self.sn_reversal_source_id:
            return False
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id
        kind = LEGACY_MES_KINDS.get(picking_type.sequence_code)
        if not kind and warehouse:
            for field_name, candidate in KIND_BY_WAREHOUSE_FIELD:
                operation_type = getattr(warehouse, field_name, False)
                if operation_type and operation_type == picking_type:
                    kind = candidate
                    break
        if not kind or kind == "receipt_step":
            return False
        # A delivery of a return is the sales return.
        if kind == "delivery" and self.return_id:
            return "sale_return"
        return kind

    def _kingdee_bill_kind(self):
        return self._kingdee_picking_kind()

    def _kingdee_other_operation_code(self):
        """Code of the other operation type of the transfer, if it has one."""
        self.ensure_one()
        for field_name in ("sn_issue_type_id", "sn_receive_type_id"):
            record = getattr(self, field_name, False)
            if record:
                return (record.code or "").strip()
        return ""

    def _kingdee_bill_map(self):
        """Mapping row of this kind, narrowed on the other operation type.

        One kind may have several rows: another receipt of the R&D products and
        another receipt of the scrap recovery share ``STK_MISCELLANEOUS`` but not
        the business type of their lines. The row naming the code wins, the row
        without code is the fallback.
        """
        self.ensure_one()
        kind = self._kingdee_bill_kind()
        if not kind:
            raise UserError(_(
                "%s is not a transfer this integration pushes to Kingdee: its "
                "operation type is neither a storage step, a vendor return, another "
                "operation, a direct transfer nor a production transfer.",
            ) % self.display_name)
        rows = self.env["sn.wsd.kingdee.bill.map"].search([
            ("kind", "=", kind), ("model_name", "=", self._name), ("active", "=", True),
        ])
        if not rows:
            raise UserError(_(
                "No active Kingdee mapping for the document kind %(kind)s.",
            ) % {"kind": kind})
        code = self._kingdee_other_operation_code()
        exact = rows.filtered(lambda row: row.other_operation_code == code) if code \
            else rows.browse()
        generic = rows.filtered(lambda row: not row.other_operation_code)
        return (exact or generic or rows)[:1]

    # ------------------------------------------------------------------
    # Lines
    # ------------------------------------------------------------------
    def _kingdee_move_lines(self):
        """One row per product and batch, aggregated on the done move lines.

        The stock status is read on the batch, so two batches of the same product
        held in different states stay two lines: merging them would hide a frozen
        batch inside an available one.
        """
        self.ensure_one()
        rows = {}
        for line in self.move_line_ids:
            quantity = line.quantity or 0.0
            if not quantity:
                continue
            lot = line.lot_id
            product = line.product_id
            key = (product.id, lot.id)
            row = rows.get(key)
            if not row:
                move = line.move_id
                price = getattr(move, "price_unit", 0.0) or 0.0
                row = rows[key] = {
                    "product": product,
                    "lot": lot,
                    "quantity": 0.0,
                    "uom": line.product_uom_id or product.uom_id,
                    "price": price,
                    "note": (getattr(move, "reference", "") or move.origin or ""),
                    "location": line.location_id,
                }
            row["quantity"] += quantity
        return [row for row in rows.values() if row["product"]]

    # ------------------------------------------------------------------
    # Delivery notice (the source of a sales outbound)
    # ------------------------------------------------------------------
    def _kingdee_delivery_partner(self):
        """Customer of the delivery: the one of its sale order, then its own."""
        self.ensure_one()
        sale = self.sale_id
        return (sale.partner_id if sale else False) or self.partner_id

    def _kingdee_delivery_notice(self):
        """Delivery notice this transfer ships, when its moves come from one.

        The account builds every sales outbound from a delivery notice, so the
        outbound names the Kingdee number of the notice the sales staff sent to
        the warehouse (``sn.delivery.notice``), not a document created here.
        """
        self.ensure_one()
        if not self.move_ids:
            return self.env["sn.delivery.notice"]
        line = self.env["sn.delivery.notice.line"].search(
            [("move_id", "in", self.move_ids.ids)], limit=1)
        return line.notice_id

    def _kingdee_delivery_salesman_number(self, partner=None):
        """BD_Saler number of the salesman of the delivery.

        A sale order resolves it (customer ``FSELLER``, then the account default);
        a delivery without a sale order falls back to its own customer.
        """
        self.ensure_one()
        if self.sale_id:
            return self.sale_id._kingdee_salesman_number()
        partner = partner or self._kingdee_delivery_partner()
        number = (getattr(partner, "kingdee_salesman_number", False) or "").strip()
        if number:
            return number
        account = self._kd_account()
        return (account.default_salesman_number or "").strip() if account else ""

    def _kingdee_delivery_department_number(self, partner=None):
        """BD_Department number the account expects on a delivery."""
        self.ensure_one()
        partner = partner or self._kingdee_delivery_partner()
        number = (getattr(partner, "kingdee_sales_dept_number", False) or "").strip()
        if number:
            return number
        account = self._kd_account()
        return (account.default_sales_dept_number or "").strip() if account else ""


    def _kingdee_entry(self, row, qty_key="FQty", material_key="FMaterialId",
                       uom_key="FUnitID", lot_key="FLot"):
        """Common entry of a stock document, keyed the way the object expects it."""
        self.ensure_one()
        entry = {}
        self._kd_put(entry, material_key,
                     self._kd_ref(self._kd_product_number(row["product"])))
        self._kd_put(entry, qty_key, row["quantity"])
        self._kd_put(entry, uom_key, self._kd_ref(self._kd_uom_number(row["uom"])))
        self._kd_put(entry, lot_key, self._kd_ref(self._kd_lot_number(row["lot"])))
        return entry

    def _kingdee_bill_qty_amount(self):
        """Quantity and amount of the transfer, for the read-back comparison."""
        self.ensure_one()
        quantity = sum(self.move_line_ids.mapped("quantity"))
        amount = 0.0
        for row in self._kingdee_move_lines():
            amount += row["quantity"] * (row["price"] or 0.0)
        return quantity, amount

    def _kingdee_bill_entry_materials(self):
        """Materials of the rows that are sent, with the code they mirror."""
        self.ensure_one()
        return [
            (
                row["product"].display_name,
                self._kd_product_number(row["product"]),
                (row["product"].default_code or "").strip(),
            )
            for row in self._kingdee_move_lines()
        ]

    # ------------------------------------------------------------------
    # Payload parts
    # ------------------------------------------------------------------
    def _kingdee_bill_parts(self, kind, map_row, account):
        builder = getattr(self, "_kingdee_parts_%s" % kind, None)
        if not builder:
            raise UserError(_("The document kind %s is not implemented.") % kind)
        return builder(map_row, account)

    def _kd_document_employee(self):
        """Employee who handled the transfer, read on the document itself."""
        self.ensure_one()
        for field_name in ("sn_receive_employee_id", "sn_issue_employee_id"):
            employee = getattr(self, field_name, False)
            if employee:
                return employee
        user = self.create_uid
        employee = getattr(user, "employee_id", False)
        if employee:
            return employee
        employees = getattr(user, "employee_ids", False)
        return employees[:1] if employees else self.env["hr.employee"]

    def _kd_header_common(self, map_row, account, org_field="FStockOrgId",
                          date_field="FDate", type_field="FBillTypeID"):
        """Header shared by the stock documents: number, date, organization, type."""
        header = {}
        self._kd_put(header, date_field, self._kd_date(self.scheduled_date or self.date_done))
        self._kd_put(header, org_field, self._kd_ref(self._kd_org("create")))
        self._kd_put(header, type_field, self._kd_ref(map_row.bill_type_number))
        return header

    # ---- purchase receipt -------------------------------------------------
    def _kingdee_parts_receipt(self, map_row, account):
        """``STK_InStock`` of the storage transfer of a three step reception."""
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FOwnerIdHead", owner)
        self._kd_put(header, "FPurchaseOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBusinessType", (map_row.business_type or "").strip())
        if self.partner_id:
            self._kd_put(header, "FSupplierId", self._kd_ref(
                self._kd_partner_number(self.partner_id, "supplier")))
        self._kd_put(header, "FStockerId", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee(), "stocker")))
        header["FInStockFin"] = {
            "FSettleOrgId": self._kd_ref(self._kd_org("create")),
            "FSettleCurrId": self._kd_ref(self._kd_currency_number()),
            "FPriceTimePoint": "1",
        }
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FRealQty")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FBaseUnitID", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FPriceUnitID", self._kd_ref(self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FRemainInStockUnitId",
                         self._kd_ref(self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKeeperId", owner)
            if row["price"]:
                entry["FPrice"] = row["price"]
            self._kd_put(entry, "FNote", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FInStockEntry", entries)
        return header

    # ---- vendor return ----------------------------------------------------
    def _kingdee_parts_vendor_return(self, map_row, account):
        """``PUR_MRB``: goods sent back to the supplier."""
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FOwnerIdHead", owner)
        self._kd_put(header, "FPurchaseOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FRequireOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBusinessType", (map_row.business_type or "").strip())
        # A return before the goods are stored is a quality return, after storage a
        # stock return: the two paths of the Odoo return operation.
        header["FMRTYPE"] = "A" if self.location_id.usage != "internal" else "B"
        header["FMRMODE"] = "A"
        if self.partner_id:
            self._kd_put(header, "FSupplierID", self._kd_ref(
                self._kd_partner_number(self.partner_id, "supplier")))
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee(), "stocker")))
        header["FPURMRBFIN"] = {
            "FSettleOrgId": self._kd_ref(self._kd_org("create")),
            "FSettleCurrId": self._kd_ref(self._kd_currency_number()),
            "FPRICETIMEPOINT": "1",
        }
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FRMREALQTY",
                                        material_key="FMATERIALID")
            self._kd_put(entry, "FSTOCKID",
                         self._kd_ref(self._kd_stock_number(self.location_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FPriceUnitID", self._kd_ref(self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FCarryUnitId", self._kd_ref(self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FOWNERTYPEID", owner_type)
            self._kd_put(entry, "FOWNERID", owner)
            if row["price"]:
                entry["FPrice"] = row["price"]
            entries.append(entry)
        self._kd_put(header, "FPURMRBENTRY", entries)
        return header

    # ---- other receipt ----------------------------------------------------
    def _kingdee_parts_other_in(self, map_row, account):
        """``STK_MISCELLANEOUS``: goods entering the stock without an order."""
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        employee = self._kd_document_employee()
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FStockDirect", "GENERAL")
        self._kd_put(header, "FDEPTID", self._kd_ref(
            self._kd_department_number(getattr(self, "sn_receive_department_id", False))))
        self._kd_put(header, "FACCEPTANCE", self._kd_ref(
            self._kd_employee_number(employee)))
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(employee, "stocker")))
        # The business type of this object is a custom field of the account
        # (F_QNBG_Combo) whose fifteen values match the operation types of Odoo.
        business_type = (map_row.other_operation_types or {}).get(
            self._kingdee_other_operation_code())
        if not business_type:
            raise UserError(_(
                "%(document)s has no other operation type or the mapping has no "
                "business type for it: configure the operation type of the transfer.",
            ) % {"document": self.display_name})
        header["F_QNBG_Combo"] = business_type
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FQty", material_key="FMATERIALID",
                                        uom_key="FUnitID", lot_key="FLot")
            self._kd_put(entry, "FSTOCKID",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FSTOCKSTATUSID",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FOWNERTYPEID", owner_type)
            self._kd_put(entry, "FOWNERID", owner)
            self._kd_put(entry, "FKEEPERTYPEID", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKEEPERID", owner)
            self._kd_put(entry, "FEntryNote", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    # ---- other delivery ---------------------------------------------------
    def _kingdee_parts_other_out(self, map_row, account):
        """``STK_MisDelivery``: goods leaving the stock without an order."""
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        employee = self._kd_document_employee()
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FStockDirect", "GENERAL")
        self._kd_put(header, "FDeptId", self._kd_ref(
            self._kd_department_number(getattr(self, "sn_issue_department_id", False))))
        self._kd_put(header, "FPickerId", self._kd_ref(self._kd_employee_number(employee)))
        self._kd_put(header, "FStockerId", self._kd_ref(
            self._kd_employee_number(employee, "stocker")))
        business_type = (map_row.other_operation_types or {}).get(
            self._kingdee_other_operation_code())
        if not business_type:
            raise UserError(_(
                "%s has no other operation type or the mapping has no business type "
                "for it.",) % self.display_name)
        header["FBizType"] = business_type
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FQty", material_key="FMaterialId",
                                        uom_key="FUnitID")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKeeperId", owner)
            self._kd_put(entry, "FEntryNote", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    # ---- direct transfer --------------------------------------------------
    def _kingdee_parts_internal_transfer(self, map_row, account):
        """``STK_TransferDirect``: goods moving between two warehouses."""
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FStockOutOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FOwnerTypeOutIdHead", owner_type)
        header["FTransferBizType"] = (map_row.transfer_biz_type or "InnerOrgTransfer").strip()
        header["FTransferDirect"] = (map_row.transfer_direct or "GENERAL").strip()
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FQty", material_key="FMaterialId",
                                        uom_key="FUnitID")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FStockOutId",
                         self._kd_ref(self._kd_stock_number(self.location_id)))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            for type_key, id_key in (
                    ("FOwnerTypeId", "FOwnerId"),
                    ("FOwnerTypeOutId", "FOwnerOutId"),
                    ("FKeeperTypeId", "FKeeperId"),
                    ("FKeeperTypeOutId", "FKeeperOutId")):
                keeper = "Keeper" in type_key
                entry[type_key] = self._kd_owner_type(account, keeper=keeper)
                entry[id_key] = owner
            self._kd_put(entry, "FNoteEntry", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FBillEntry", entries)
        return header

    # ---- production transfers ---------------------------------------------
    def _kd_production(self):
        """Manufacturing order behind a production transfer, if any.

        The link is the one the native manufacturing carries on its moves: the
        moves of a material issue or return name the order they feed
        (``raw_material_production_id``), the moves of a finished goods receipt
        the order they close (``production_id``).
        """
        self.ensure_one()
        productions = self.move_ids.mapped("raw_material_production_id") \
            | self.move_ids.mapped("production_id")
        if self._kingdee_picking_kind() in ("mes_issue", "mes_over_pick"):
            productions |= self.move_ids.mapped("mes_supply_production_id")
            if len(productions) > 1:
                raise UserError(_("Use a separate transfer for each manufacturing order."))
        return productions[:1] if productions else self.env["mrp.production"]

    def _kd_mo_number(self, production):
        """Kingdee number of the manufacturing order, which must already be pushed.

        A material issue points at the Kingdee production order by its number: the
        Odoo one means nothing to the account and the audit of the account would
        refuse the line. Pushing a transfer whose order is not in the account is
        therefore refused here, with the reason, instead of failing later.
        """
        if not production:
            raise UserError(_(
                "%s has no manufacturing order: a production transfer can only be "
                "pushed once its order is identified.",) % self.display_name)
        number = (production.kingdee_number or "").strip()
        if not number:
            raise UserError(_(
                "The manufacturing order %(order)s is not in Kingdee yet: push it "
                "before its transfers.",
            ) % {"order": production.name})
        return number

    def _kd_production_header(self, map_row, account, org_field="FPrdOrgId"):
        """Header of a production transfer: date, production and stock organization."""
        header = {}
        self._kd_put(header, "FDate", self._kd_date(self.date_done or self.scheduled_date))
        self._kd_put(header, org_field, self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBillType", self._kd_ref(map_row.bill_type_number))
        return header

    def _kingdee_parts_mes_issue(self, map_row, account):
        """``PRD_PickMtrl``: components issued to a manufacturing order."""
        production = self._kd_production()
        header = self._kd_production_header(map_row, account)
        header["FDescription"] = self._kd_note_text()
        self._kd_put(header, "FOwnerId0", self._kd_owner(account))
        self._kd_put(header, "FPickerId", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee())))
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee(), "stocker")))
        mo_number = self._kd_mo_number(production)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FActualQty",
                                        material_key="FMaterialId", uom_key="FUnitID")
            entry["FAppQty"] = row["quantity"]
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FStockUnitId", self._kd_ref(self._kd_uom_number(row["uom"])))
            entry["FMoBillNo"] = mo_number
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKeeperId", owner)
            self._kd_put(entry, "FParentOwnerTypeId", owner_type)
            self._kd_put(entry, "FParentOwnerId", owner)
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    def _kingdee_parts_mes_over_pick(self, map_row, account):
        """The over-pick is a material issue of the same object."""
        return self._kingdee_parts_mes_issue(map_row, account)

    def _kingdee_parts_mes_return(self, map_row, account):
        """``PRD_ReturnMtrl``: unused components sent back to the stock."""
        production = self._kd_production()
        header = self._kd_production_header(map_row, account)
        header["FDescription"] = self._kd_note_text()
        employee = self._kd_document_employee()
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(employee, "stocker")))
        self._kd_put(header, "FReturnerId", self._kd_ref(self._kd_employee_number(employee)))
        mo_number = self._kd_mo_number(production)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FQty", material_key="FMaterialId",
                                        uom_key="FUnitID")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            # 1 良品退料: MES returns the components it did not consume.
            entry["FReturnType"] = "1"
            entry["FSrcBillType"] = "PRD_PickMtrl"
            entry["FMoBillNo"] = mo_number
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKeeperId", owner)
            self._kd_put(entry, "FParentOwnerTypeId", owner_type)
            self._kd_put(entry, "FParentOwnerId", owner)
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    def _kingdee_parts_mes_fg_receipt(self, map_row, account):
        """``PRD_INSTOCK``: finished goods entering the stock."""
        production = self._kd_production()
        header = self._kd_production_header(map_row, account)
        header["FDescription"] = self._kd_note_text()
        self._kd_put(header, "FOwnerId0", self._kd_owner(account))
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee(), "stocker")))
        mo_number = self._kd_mo_number(production)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FRealQty",
                                        material_key="FMaterialId", uom_key="FUnitID")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            # 1 合格品入库: a finished good is booked as good until the quality
            # department holds its batch.
            entry["FInStockType"] = "1"
            entry["FMoBillNo"] = mo_number
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", self._kd_owner_type(account, keeper=True))
            self._kd_put(entry, "FKeeperId", owner)
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    # ---- sales delivery and return ----------------------------------------
    def _kingdee_parts_delivery(self, map_row, account):
        """``SAL_OUTSTOCK``: goods shipped to a customer.

        The entity keys of this object differ from the sales order ones
        (``SubHeadEntity`` and ``FEntity``), which is why each object keeps its own
        builder instead of a shared one with a renaming table. The account builds
        every outbound from a delivery notice, so each line names the notice and
        the sales order it comes from.
        """
        header = self._kd_header_common(map_row, account, org_field="FSaleOrgId")
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        sale = self.sale_id
        partner = self._kingdee_delivery_partner()
        self._kd_put(header, "FCustomerID", self._kd_ref(
            self._kd_partner_number(partner, "customer")))
        self._kd_put(header, "FSaleDeptID", self._kd_ref(
            self._kingdee_delivery_department_number(partner)))
        self._kd_put(header, "FSalesManID", self._kd_ref(
            self._kingdee_delivery_salesman_number(partner)))
        header["SubHeadEntity"] = {
            "FSettleOrgID": self._kd_ref(self._kd_org("create")),
            "FSettleCurrID": self._kd_ref(self._kd_currency_number(
                sale.currency_id if sale else None)),
        }
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        order_number = (sale.kingdee_number or sale.name) if sale else ""
        notice = self._kingdee_delivery_notice()
        notice_number = (notice.kingdee_number or "").strip() if notice else ""
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FRealQty",
                                        material_key="FMaterialID", uom_key="FUnitID")
            self._kd_put(entry, "FStockID",
                         self._kd_ref(self._kd_stock_number(row["location"])))
            self._kd_put(entry, "FStockStatusID",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            self._kd_put(entry, "FSoorDerno", order_number)
            if notice_number:
                entry["FSrcBillNo"] = notice_number
                entry["FSrcType"] = "SAL_DELIVERYNOTICE"
            entry["FOwnerTypeID"] = owner_type
            entry["FOwnerID"] = owner
            self._kd_put(entry, "FEntrynote", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    def _kingdee_parts_sale_return(self, map_row, account):
        """``SAL_RETURNSTOCK``: goods coming back from a customer."""
        header = self._kd_header_common(map_row, account, org_field="FSaleOrgId")
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        sale = self.sale_id
        source = self.return_id
        partner = (sale.partner_id if sale else False) or self.partner_id
        if not partner and source:
            partner = source.partner_id
        self._kd_put(header, "FRetcustId", self._kd_ref(
            self._kd_partner_number(partner, "customer")))
        header["SubHeadEntity"] = {
            "FSettleOrgId": self._kd_ref(self._kd_org("create")),
            "FSettleCurrId": self._kd_ref(self._kd_currency_number(
                sale.currency_id if sale else None)),
        }
        return_type = (map_row.return_type_number or "").strip()
        if not return_type:
            raise UserError(_(
                "Configure the return type of the sales return mapping: the account "
                "requires one on every line (FReturnType).",
            ))
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FRealQty",
                                        material_key="FMaterialId", uom_key="FUnitID")
            self._kd_put(entry, "FStockId",
                         self._kd_ref(self._kd_stock_number(self.location_dest_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status(row["lot"])))
            entry["FReturnType"] = self._kd_ref(return_type)
            entry["FDeliveryDate"] = self._kd_datetime(
                self.date_done or self.scheduled_date)
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FNote", row["note"] or self._kd_note_text())
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def _kingdee_bill_required_settings(self):
        """Account values the kind cannot be accepted without."""
        self.ensure_one()
        kind = self._kingdee_bill_kind()
        employee = self._kd_document_employee()
        checks = []
        if kind in ("other_in", "other_out", "mes_return"):
            checks.extend([
                (_("department"), self._kd_department_number(
                    getattr(self, "sn_issue_department_id", False)
                    or getattr(self, "sn_receive_department_id", False))),
                (_("handling employee"), self._kd_employee_number(employee)),
                (_("warehouse keeper"), self._kd_employee_number(employee, "stocker")),
            ])
        if kind in ("other_in", "other_out"):
            checks.append((_("other operation type"),
                           self._kingdee_other_operation_code()))
        if kind in ("receipt", "vendor_return"):
            checks.append((_("supplier"), self.partner_id and self._kd_partner_number(
                self.partner_id, "supplier")))
        if kind == "delivery":
            partner = self._kingdee_delivery_partner()
            checks.extend([
                (_("customer"), partner and partner.kingdee_number),
                (_("sales department"),
                 self._kingdee_delivery_department_number(partner)),
                (_("salesman"), self._kingdee_delivery_salesman_number(partner)),
            ])
        if kind == "sale_return":
            checks.append((_("return type"),
                           self._kingdee_bill_map().return_type_number))
        if kind in ("mes_issue", "mes_over_pick", "mes_return", "mes_fg_receipt"):
            production = self._kd_production()
            checks.append((_("manufacturing order in Kingdee"),
                           production and production.kingdee_number))
        return checks

    def _kingdee_is_cancelled(self):
        """A cancelled transfer is never pushed (its copy is voided instead)."""
        return self.state == "cancel"

    def _sn_sync_reverse_validation(self):
        super()._sn_sync_reverse_validation()
        known = bool(self.kingdee_number or self.kingdee_master_id or self.kingdee_pushed_at)
        if self.kingdee_skip_push or (not known and self.kingdee_sync_state != "error"):
            return
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
        if not client.is_enabled():
            return
        account = self._kd_account()
        if account and not account.auto_push_bills:
            return
        try:
            mapping = self._kingdee_bill_map()
        except UserError:
            return
        if not mapping.auto_push:
            return
        number = self._kingdee_number()
        form = mapping.form_id
        bill = client.bill_state(form, number)
        if not bill and not known:
            return
        if not bill or bill["cancelled"] or bill["closed"]:
            raise UserError(_("The Kingdee document %s is missing, voided or closed.", number))
        if self.kingdee_master_id and str(bill["id"]) != self.kingdee_master_id:
            raise UserError(_("The Kingdee document ID for %s does not match the original.", number))
        if not bill["id"]:
            raise UserError(_("Kingdee did not return the original document ID for %s.", number))
        if bill["status"] in ("B", "C"):
            client.bill_action("UnAudit", form, ids=str(bill["id"]), res_record=self)
            verified = client.bill_state(form, number)
            if verified.get("id") != bill["id"] or verified.get("status") not in ("A", "D", "Z"):
                raise UserError(_("Kingdee did not confirm reversal of %s. Retry after checking its status.", number))
        elif bill["status"] not in ("A", "D", "Z"):
            raise UserError(_("The Kingdee document %s is not in a supported workflow state.", number))
        self.write({
            "kingdee_number": bill["number"],
            "kingdee_master_id": str(bill["id"]),
            "kingdee_sync_state": "saved",
            "kingdee_sync_message": _("Kingdee document is editable after reversal of validation."),
        })

    def _kingdee_bill_check_ready(self):
        if self.sn_reversal_history_ids and self.state != "done":
            raise UserError(_("Validate the reopened transfer before sending it to Kingdee."))
        return super()._kingdee_bill_check_ready()

    def _kingdee_push_one(self):
        if self._kingdee_linked_mode():
            kind = self._kingdee_picking_kind()
            if kind == "mes_issue":
                return self._kingdee_push_linked_issue()
            if kind == "mes_over_pick":
                raise UserError(_("This transfer is outside the linked manufacturing workflow."))
        if self._kingdee_picking_kind() in ("other_in", "other_out"):
            self.lock_for_update(allow_referencing=True)
        return super()._kingdee_push_one()

    def _kingdee_push_linked_issue(self):
        self.lock_for_update(allow_referencing=True)
        if self.state != "done":
            raise UserError(_("Complete the transfer before pushing it to Kingdee."))
        self._kingdee_bill_check_ready()
        mo = self._kd_production()
        if not mo.kingdee_mo_entry_id:
            raise UserError(_("Synchronize the linked Kingdee production order first."))
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
        mapping = self._kingdee_bill_map()
        source = self._kingdee_manufacturing_query(
            client, "PRD_PPBOM", "FID",
            f"FMOEntryID = {int(mo.kingdee_mo_entry_id)} AND FDocumentStatus = 'C'",
        )
        if not source:
            raise UserError(_("No audited Kingdee production material list was found."))
        source_id = source["FID"]
        bom = client.get_response_data(client.view("PRD_PPBOM", record_id=str(source_id), res_record=self))
        if str(bom.get("MoId")) != mo.kingdee_master_id:
            raise UserError(_("The Kingdee material list belongs to another production order."))
        wanted = {}
        for line in self.move_line_ids.filtered(lambda move_line: move_line.quantity > 0):
            material = self._kd_product_number(line.product_id)
            unit = self._kd_uom_number(line.product_uom_id)
            matches = [row for row in bom.get("PPBomEntry", [])
                       if (row.get("MaterialID") or {}).get("Number") == material
                       and (row.get("UnitID") or {}).get("Number") == unit]
            if len(matches) != 1:
                raise UserError(_("The Kingdee material list has no unique entry for %s.", material))
            entry_id = str(matches[0]["Id"])
            warehouse = self._kd_stock_number(line.location_id)
            lot = self._kd_lot_number(line.lot_id)
            identity = (warehouse, lot, self._kd_stock_status(line.lot_id))
            if not warehouse or (entry_id in wanted and wanted[entry_id][0] != identity):
                raise UserError(_("Use separate transfers for different batches or warehouses of the same material entry."))
            wanted[entry_id] = (identity, line.quantity + (wanted[entry_id][1] if entry_id in wanted else 0))
        if not wanted:
            raise UserError(_("The transfer has no completed quantities to push."))
        if self.kingdee_master_id:
            target = client.get_response_data(client.view(
                mapping.form_id, record_id=self.kingdee_master_id, res_record=self,
            ))
        else:
            target = self._kingdee_convert_manufacturing(
                client, "PRD_PPBOM", source_id, wanted, "PRD_PPBOM2PICKMTRL_NORMAL", mapping.form_id,
            )
        entries = {str(row.get("PPBomEntryId")): row for row in target.get("Entity", [])}
        if set(entries) != set(wanted) or len(entries) != len(target.get("Entity", [])):
            raise UserError(_("The Kingdee issue entries do not match the selected material entries."))
        if target.get("DocumentStatus") in ("A", "D", "Z"):
            updates = []
            for entry_id, ((warehouse, lot, status), quantity) in wanted.items():
                row = entries[entry_id]
                stock = row.get("StockId") or {}
                if row.get("StockLocId_Id") and stock.get("Number") != warehouse:
                    raise UserError(_("The Kingdee stock location does not match the transfer warehouse."))
                updates.append({
                    "FEntryID": row["Id"], "FAppQty": quantity, "FActualQty": quantity,
                    "FStockId": self._kd_ref(warehouse), "FStockStatusId": self._kd_ref(status),
                    "FLot": self._kd_ref(lot) or {"FNumber": ""},
                })
            client.save(mapping.form_id, {
                "FID": target["Id"], "FDate": self._kd_date(self.date_done), "FEntity": updates,
                "FDescription": self._kd_note_text(),
            }, res_record=self, IsDeleteEntry="False")
            target = client.get_response_data(client.view(
                mapping.form_id, record_id=str(target["Id"]), res_record=self,
            ))
        entries = {str(row.get("PPBomEntryId")): row for row in target.get("Entity", [])}
        if set(entries) != set(wanted) or any(
            abs(entries[key].get("ActualQty", 0) - quantity) > 1e-6
            or (entries[key].get("StockId") or {}).get("Number") != warehouse
            or (entries[key].get("StockStatusId") or {}).get("Number") != status
            or ((entries[key].get("Lot") or {}).get("Number") or "") != lot
            for key, ((warehouse, lot, status), quantity) in wanted.items()
        ):
            raise UserError(_("The Kingdee issue quantities, warehouses or batches do not match the transfer."))
        return self._kingdee_finish_manufacturing(client, mapping, target, sum(qty for _, qty in wanted.values()))

    def _kingdee_mark_push_failed(self, error):
        if self.sn_reversal_history_ids and self.state == "draft":
            return
        return super()._kingdee_mark_push_failed(error)

    def _kingdee_bill_payload(self, client=None):
        payload = super()._kingdee_bill_payload(client)
        if self.sn_reversal_history_ids and self.kingdee_master_id:
            payload["FID"] = int(self.kingdee_master_id)
        return payload

    def button_validate(self):
        """Push the transfer to Kingdee once it is done."""
        reopened = self.filtered(lambda p: p.state != "done" and p.sn_reversal_history_ids)
        result = super().button_validate()
        reopened.filtered(lambda p: p.state == "done").write({
            "kingdee_sync_state": "not_synced",
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
        })
        self.filtered(lambda p: p.state == "done")._kingdee_auto_push()
        return result
