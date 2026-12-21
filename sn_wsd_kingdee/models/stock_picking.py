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

from .kingdee_sync_mixin import KINGDEE_SYNC_STATES

# Quantity tolerance below which a Kingdee quantity difference is floating noise.
QTY_EPSILON = 1e-6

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

# The account's stock and batch master, read to translate an Odoo batch into the
# batch the account actually holds its stock on (see
# ``_kingdee_linked_issue_lot_numbers()``). Field keys follow the wizard stock
# comparison and the batch master sync of this module.
INVENTORY_FORM_ID = "STK_Inventory"
INVENTORY_QUERY_FIELDS = (
    "FMaterialId.FNumber,FStockId.FNumber,FLot.FNumber,"
    "FStockStatusId.FNumber,FBaseQty"
)
BATCH_FORM_ID = "BD_BatchMainFile"
BATCH_QUERY_FIELDS = "FNumber,FMaterialID.FNumber"


class StockPicking(models.Model):
    """A transfer of the MES, pushed as the Kingdee document of its operation."""

    _name = "stock.picking"
    _inherit = ["stock.picking", "sn.wsd.kingdee.bill.mixin"]

    kingdee_surplus_number = fields.Char(
        string="Kingdee Surplus Transfer",
        copy=False,
        readonly=True,
        help="Number of the direct transfer that moves the over-issued quantity of "
             "a linked material issue to the workshop store.",
    )
    kingdee_surplus_master_id = fields.Char(
        string="Kingdee Surplus Transfer ID", copy=False, readonly=True,
    )
    kingdee_surplus_qty = fields.Float(
        string="Surplus Transfer Quantity", copy=False, readonly=True, digits=(16, 4),
    )
    kingdee_surplus_state = fields.Selection(
        selection=KINGDEE_SYNC_STATES,
        string="Kingdee Surplus Transfer Status",
        default="not_synced",
        copy=False,
        readonly=True,
    )
    kingdee_surplus_message = fields.Text(
        string="Kingdee Surplus Transfer Message", copy=False, readonly=True,
    )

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
        """``STK_TransferDirect``: goods moving between two warehouses.

        The entry warehouse keys of the account are ``FSrcStockId`` (source) and
        ``FDestStockId`` (destination); ``FStockId`` / ``FStockOutId`` do not exist
        on this object. The sector departments are written from the transfer when
        it names them.
        """
        header = self._kd_header_common(map_row, account)
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FStockOutOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FOwnerIdHead", owner)
        self._kd_put(header, "FOwnerTypeOutIdHead", owner_type)
        self._kd_put(header, "FOwnerOutIdHead", owner)
        issue_department = getattr(self, "sn_issue_department_id", False)
        if issue_department:
            self._kd_put(header, "FOUTDEPTID", self._kd_ref(
                self._kd_department_number(issue_department)))
        receive_department = getattr(self, "sn_receive_department_id", False)
        if receive_department:
            self._kd_put(header, "FINDEPTID", self._kd_ref(
                self._kd_department_number(receive_department)))
        header["FTransferBizType"] = (map_row.transfer_biz_type or "InnerOrgTransfer").strip()
        header["FTransferDirect"] = (map_row.transfer_direct or "GENERAL").strip()
        source_stock = self._kd_stock_number(self.location_id)
        dest_stock = self._kd_stock_number(self.location_dest_id)
        entries = []
        for row in self._kingdee_move_lines():
            entry = self._kingdee_entry(row, qty_key="FQty", material_key="FMaterialId",
                                        uom_key="FUnitID")
            self._kd_put(entry, "FSrcStockId", self._kd_ref(source_stock))
            self._kd_put(entry, "FDestStockId", self._kd_ref(dest_stock))
            lot = self._kd_lot_number(row["lot"])
            self._kd_put(entry, "FDestLot", self._kd_ref(lot))
            status = self._kd_stock_status(row["lot"])
            self._kd_put(entry, "FSrcStockStatusId", self._kd_ref(status))
            self._kd_put(entry, "FDestStockStatusId", self._kd_ref(status))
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

    def _kingdee_primary_known(self):
        self.ensure_one()
        return bool((self.kingdee_number or self.kingdee_master_id or "").strip())

    def _kingdee_surplus_known(self):
        self.ensure_one()
        return bool((self.kingdee_surplus_number or self.kingdee_surplus_master_id or "").strip())

    def _sn_sync_reverse_validation(self):
        super()._sn_sync_reverse_validation()
        primary_known = self._kingdee_primary_known()
        surplus_known = self._kingdee_surplus_known()
        known = primary_known or surplus_known or bool(self.kingdee_pushed_at)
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
            if not surplus_known:
                return
            mapping = self.env["sn.wsd.kingdee.bill.map"]
        if mapping and not mapping.auto_push:
            return
        if surplus_known:
            self._sn_reverse_surplus_transfer(client)
        if not primary_known and surplus_known:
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

    def _sn_reverse_surplus_transfer(self, client):
        """Un-audit the surplus direct transfer when the picking is reopened."""
        self.ensure_one()
        number = (self.kingdee_surplus_number or "").strip()
        if not number:
            return False
        mapping = self._kingdee_surplus_mapping()
        bill = client.bill_state(mapping.form_id, number)
        if not bill or bill["cancelled"] or bill["closed"]:
            raise UserError(_("The Kingdee surplus transfer %s is missing, voided or closed.", number))
        if self.kingdee_surplus_master_id and str(bill["id"]) != self.kingdee_surplus_master_id:
            raise UserError(_(
                "The Kingdee surplus transfer ID for %s does not match the original.", number))
        if not bill["id"]:
            raise UserError(_("Kingdee did not return the original document ID for %s.", number))
        if bill["status"] in ("B", "C"):
            client.bill_action("UnAudit", mapping.form_id, ids=str(bill["id"]), res_record=self)
            verified = client.bill_state(mapping.form_id, number)
            if verified.get("id") != bill["id"] or verified.get("status") not in ("A", "D", "Z"):
                raise UserError(_(
                    "Kingdee did not confirm reversal of the surplus transfer %s. "
                    "Retry after checking its status.",) % number)
        elif bill["status"] not in ("A", "D", "Z"):
            raise UserError(_(
                "The Kingdee surplus transfer %s is not in a supported workflow state.",) % number)
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_surplus_number": bill["number"],
            "kingdee_surplus_master_id": str(bill["id"]),
            "kingdee_surplus_state": "saved",
            "kingdee_surplus_message": _(
                "Kingdee document is editable after reversal of validation."),
        })
        return True

    def _kingdee_void_surplus_document(self):
        """Settle the surplus direct transfer when the transfer is cancelled."""
        self.ensure_one()
        number = (self.kingdee_surplus_number or "").strip()
        if not number or self.kingdee_surplus_state == "cancelled":
            return False
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        mapping = self._kingdee_surplus_mapping()
        state = client.bill_state(mapping.form_id, number)
        if not state:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_surplus_state": "cancelled",
                "kingdee_surplus_message": _(
                    "Kingdee does not hold %s: there is nothing to cancel.",) % number,
            })
            return False
        if state.get("cancelled"):
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_surplus_state": "cancelled",
                "kingdee_surplus_message": _("Kingdee already holds %s as voided.",) % number,
            })
            return False
        action = (mapping.cancel_action or "cancel").strip()
        if action not in ("cancel", "delete", "close"):
            action = "cancel"
        status = state.get("status") or ""
        try:
            if action == "delete":
                self._kingdee_unsubmit(client, mapping, number, status)
                client.bill_action("Delete", mapping.form_id, numbers=[number], res_record=self)
                message = _("Deleted in Kingdee.")
            elif action == "close":
                client.bill_action("BillClose", mapping.form_id, numbers=[number], res_record=self)
                message = _("Closed in Kingdee.")
            else:
                self._kingdee_void_bill(client, mapping, number, status)
                message = _("Voided in Kingdee.")
        except UserError as error:
            if status not in ("B", "C") or not self._kingdee_is_workflow_refusal(error):
                raise
            client.bill_action("BillClose", mapping.form_id, numbers=[number], res_record=self)
            message = _(
                "Closed in Kingdee: the account refuses to void or delete a document "
                "bound to an approval workflow (%(error)s).",
            ) % {"error": error}
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_surplus_number": state.get("number") or number,
            "kingdee_surplus_state": "cancelled",
            "kingdee_surplus_message": message,
        })
        return True

    def _kingdee_reopen_surplus_document(self):
        self.ensure_one()
        if self.kingdee_surplus_state != "cancelled":
            return False
        number = (self.kingdee_surplus_number or "").strip()
        if not number:
            return False
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        mapping = self._kingdee_surplus_mapping()
        state = client.bill_state(mapping.form_id, number)
        if not state:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_surplus_state": "not_synced",
                "kingdee_surplus_message": _(
                    "Kingdee does not hold the surplus transfer any more: it is sent "
                    "again when the transfer is validated."),
            })
            return False
        try:
            self._kingdee_unsubmit(client, mapping, number, state.get("status") or "")
            if state.get("cancelled"):
                client.bill_action(
                    "Uncancel", mapping.form_id, numbers=[number], res_record=self)
            if state.get("closed"):
                client.bill_action(
                    "BillUnClose", mapping.form_id, numbers=[number], res_record=self)
        except UserError as error:
            raise UserError(_(
                "Kingdee cannot reopen the surplus transfer %(number)s: %(error)s",
            ) % {"number": number, "error": error}) from error
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_surplus_state": "saved",
            "kingdee_surplus_message": _(
                "Reopened in Kingdee: the surplus transfer is updated when the "
                "transfer is validated."),
        })
        return True

    def _kingdee_void_document(self):
        primary_known = self._kingdee_primary_known()
        surplus_known = self._kingdee_surplus_known()
        if not primary_known and not surplus_known:
            return super()._kingdee_void_document()
        result = super()._kingdee_void_document() if primary_known else False
        surplus_result = self._kingdee_void_surplus_document()
        if surplus_result and not primary_known:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_sync_state": "cancelled",
                "kingdee_last_sync_at": fields.Datetime.now(),
                "kingdee_sync_message": _(
                    "Surplus transfer %s settled in Kingdee.",
                ) % self.kingdee_surplus_number,
                "kingdee_push_attempts": 0,
                "kingdee_next_retry_at": False,
            })
            result = True
        return bool(result or surplus_result)

    def _kingdee_reopen_document(self):
        result = super()._kingdee_reopen_document()
        self._kingdee_reopen_surplus_document()
        return result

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

    # ------------------------------------------------------------------
    # Linked material issue: split into PRD_PickMtrl + STK_TransferDirect
    # ------------------------------------------------------------------
    @staticmethod
    def _kingdee_ppbom_entry_allowance(entry):
        """Quantity a linked issue may still take on one production material list line.

        The account refuses an actual issue above the unpicked quantity of the
        material list line (``FOverControlMode`` 3 and ``AllowOver`` false on the
        linked orders). ``NoPickedQty`` is the account's own remaining quantity.
        """
        if entry.get("NoPickedQty") is not None:
            try:
                return max(0.0, float(entry.get("NoPickedQty") or 0.0))
            except (TypeError, ValueError):
                pass
        must_qty = float(entry.get("MustQty") or entry.get("NeedQty") or 0.0)
        picked_qty = float(entry.get("PickedQty") or 0.0)
        repicked_qty = float(entry.get("RePickedQty") or 0.0)
        return max(0.0, must_qty - picked_qty - repicked_qty)

    @staticmethod
    def _kingdee_dict_number(value):
        """Number of a reference returned by the account (``{"Number": ...}``)."""
        return str(value.get("Number") or "").strip() if isinstance(value, dict) else ""

    def _kingdee_surplus_mapping(self):
        """Mapping row of the direct transfer used for the over-issued quantity."""
        self.ensure_one()
        row = self.env["sn.wsd.kingdee.bill.map"].search([
            ("kind", "=", "internal_transfer"),
            ("model_name", "=", self._name),
            ("active", "=", True),
        ], limit=1)
        if not row:
            raise UserError(_(
                "Configure the active Kingdee mapping of the direct transfer "
                "(STK_TransferDirect) before pushing a surplus transfer.",
            ))
        return row

    def _kingdee_surplus_workshop(self):
        """Workshop of the manufacturing order behind the issue, if any."""
        self.ensure_one()
        if "sn_workshop_id" in self._fields and self.sn_workshop_id:
            return self.sn_workshop_id
        production = self._kd_production()
        if production and production.bom_id:
            workshop = getattr(production.bom_id, "x_workshop_id", False)
            if workshop:
                return workshop
        return self.env["sn.mrp.workshop"]

    def _kingdee_surplus_out_department_number(self):
        """Issuing department (``FOUTDEPTID``) of the surplus transfer."""
        self.ensure_one()
        department = getattr(self, "sn_issue_department_id", False)
        number = (getattr(department, "kingdee_number", "") or "").strip() if department else ""
        if number:
            return number
        account = self._kd_account()
        if not account:
            return ""
        return ((account.surplus_transfer_out_department_number or "").strip()
                or (account.default_department_number or "").strip())

    def _kingdee_surplus_in_department_number(self):
        """Receiving workshop department (``FINDEPTID``) of the surplus transfer."""
        self.ensure_one()
        workshop = self._kingdee_surplus_workshop()
        number = (getattr(workshop, "kingdee_department_number", "") or "").strip() \
            if workshop else ""
        if number:
            return number
        production = self._kd_production()
        product = production.product_id if production else False
        if product:
            return (getattr(product.product_tmpl_id, "kingdee_workshop_number", "") or "").strip()
        return ""

    def _kingdee_surplus_dest_stock_number(self):
        """Virtual workshop warehouse receiving the surplus quantity."""
        self.ensure_one()
        workshop = self._kingdee_surplus_workshop()
        number = (getattr(workshop, "kingdee_stock_number", "") or "").strip() \
            if workshop else ""
        if number:
            return number
        return self._kd_stock_number(self.location_dest_id)

    def _kingdee_surplus_check_ready(self, rows, map_row):
        """Validate the configuration of the surplus transfer before any write."""
        missing = []
        if not (map_row.form_id or "").strip():
            missing.append(_("direct transfer object"))
        if not (map_row.bill_type_number or "").strip():
            missing.append(_("direct transfer bill type"))
        if not self._kingdee_surplus_out_department_number():
            missing.append(_("surplus transfer out department"))
        if not self._kingdee_surplus_in_department_number():
            missing.append(_("workshop department"))
        if not self._kingdee_surplus_dest_stock_number():
            missing.append(_("workshop stock"))
        if any(not row.get("warehouse") for row in rows):
            missing.append(_("source warehouse"))
        if missing:
            raise UserError(_(
                "The surplus transfer cannot be pushed to Kingdee, these values are "
                "missing: %s.",
            ) % ", ".join(sorted(set(missing))))
        return True

    def _kingdee_surplus_number_allocate(self, map_row):
        """Number of the surplus transfer, allocated once and reused on retry."""
        self.ensure_one()
        number = (self.kingdee_surplus_number or "").strip()
        if number:
            return number
        company = self.company_id or self.env.company
        number = self.env["sn.wsd.kingdee.number.rule"].sudo(
        ).with_company(company)._sn_allocate_number(
            company, map_row.form_id, map_row.bill_type_number,
            document_date=self.date_done or self.scheduled_date,
            create_date=self.create_date or fields.Datetime.now())
        if not number:
            raise UserError(_(
                "No Kingdee numbering rule is configured for %(form)s / %(bill_type)s.",
            ) % {"form": map_row.form_id, "bill_type": map_row.bill_type_number})
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_surplus_number": number,
        })
        return number

    def _kingdee_surplus_payload(self, map_row, account, number, rows):
        """``STK_TransferDirect`` moving the over-issued lines to the workshop store."""
        self.ensure_one()
        header = {
            "FBillNo": number,
            "FDate": self._kd_date(self.date_done or self.scheduled_date),
            "FBillTypeID": self._kd_ref(map_row.bill_type_number),
            "FStockOrgId": self._kd_ref(self._kd_org("create")),
            "FStockOutOrgId": self._kd_ref(self._kd_org("create")),
            "FTransferBizType": (map_row.transfer_biz_type or "InnerOrgTransfer").strip(),
            "FTransferDirect": (map_row.transfer_direct or "GENERAL").strip(),
        }
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FOwnerTypeIdHead", owner_type)
        self._kd_put(header, "FOwnerIdHead", owner)
        self._kd_put(header, "FOwnerTypeOutIdHead", owner_type)
        self._kd_put(header, "FOwnerOutIdHead", owner)
        self._kd_put(header, "FCreatorId", self._kd_creator_ref())
        self._kd_put(header, "FOUTDEPTID", self._kd_ref(
            self._kingdee_surplus_out_department_number()))
        self._kd_put(header, "FINDEPTID", self._kd_ref(
            self._kingdee_surplus_in_department_number()))
        note_field = (map_row.note_field or "").strip() or "FNote"
        note = self._kd_note_text()
        if self.origin:
            note = "%s | %s" % (note, self.origin)
        self._kd_put(header, note_field, note)
        for key, value in (map_row.fixed_values or {}).items():
            header.setdefault(key, value)
        dest_stock = self._kingdee_surplus_dest_stock_number()
        entries = []
        for row in rows:
            entry = {}
            self._kd_put(entry, "FMaterialId", self._kd_ref(
                self._kd_product_number(row["product"])))
            self._kd_put(entry, "FQty", row["quantity"])
            self._kd_put(entry, "FUnitID", self._kd_ref(self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FSrcStockId", self._kd_ref(row["warehouse"]))
            self._kd_put(entry, "FDestStockId", self._kd_ref(dest_stock))
            lot = row.get("kingdee_lot") or self._kd_lot_number(row["lot"])
            self._kd_put(entry, "FLot", self._kd_ref(lot))
            self._kd_put(entry, "FDestLot", self._kd_ref(lot))
            self._kd_put(entry, "FSrcStockStatusId", self._kd_ref(row["status"]))
            self._kd_put(entry, "FDestStockStatusId", self._kd_ref(row["status"]))
            for type_key, id_key in (
                    ("FOwnerTypeId", "FOwnerId"),
                    ("FOwnerTypeOutId", "FOwnerOutId"),
                    ("FKeeperTypeId", "FKeeperId"),
                    ("FKeeperTypeOutId", "FKeeperOutId")):
                keeper = "Keeper" in type_key
                entry[type_key] = self._kd_owner_type(account, keeper=keeper)
                entry[id_key] = owner
            self._kd_put(entry, "FNoteEntry", row.get("note") or note)
            entries.append(entry)
        header["FBillEntry"] = entries
        return header

    def _kingdee_surplus_save_options(self, map_row):
        options = {}
        account = self._kd_account()
        if account and account.send_create_org_id:
            org = self._kd_org("create")
            if org.isdigit():
                options["CreateOrgId"] = int(org)
        for key, value in (map_row.save_options or {}).items():
            options[key] = value
        return options

    @staticmethod
    def _kingdee_save_result(answer, number):
        """``(master_id, message)`` of a Save answer, checking the string flag."""
        result = (answer or {}).get("Result") if isinstance(answer, dict) else {}
        result = result if isinstance(result, dict) else {}
        status = result.get("ResponseStatus")
        status = status if isinstance(status, dict) else {}
        success = str(status.get("IsSuccess")).strip().lower() == "true"
        master_id = result.get("Id") or result.get("FID")
        if not master_id:
            entities = status.get("SuccessEntitys") or []
            if entities and isinstance(entities[0], dict):
                master_id = entities[0].get("Id")
        message = status.get("Message") or status.get("Errors") or ""
        if not success:
            raise UserError(_(
                "Kingdee refused the surplus transfer %(number)s: %(message)s",
            ) % {"number": number, "message": message or _("no status")})
        return master_id, message

    def _kingdee_verify_surplus_entries(self, data, rows):
        """Check the lines the account holds against the surplus lines sent."""
        entries = (data.get("TransferDirectEntry") or data.get("FBillEntry")
                   or data.get("BillEntry") or [])
        if len(entries) != len(rows):
            raise UserError(_(
                "The Kingdee surplus transfer holds %(read)s lines instead of "
                "%(expected)s.",
            ) % {"read": len(entries), "expected": len(rows)})
        expected = {}
        for row in rows:
            key = (
                self._kd_product_number(row["product"]),
                row.get("kingdee_lot") or self._kd_lot_number(row["lot"]),
                row["warehouse"],
                row["status"],
            )
            expected[key] = expected.get(key, 0.0) + row["quantity"]
        actual = {}
        dest_expected = self._kingdee_surplus_dest_stock_number()
        for entry in entries:
            dest = self._kingdee_dict_number(entry.get("DestStockId"))
            if dest_expected and dest != dest_expected:
                raise UserError(_(
                    "The Kingdee surplus transfer destination warehouse is "
                    "%(read)s instead of %(expected)s.",
                ) % {"read": dest or "-", "expected": dest_expected})
            key = (
                self._kingdee_dict_number(entry.get("MaterialId")),
                self._kingdee_dict_number(entry.get("Lot")),
                self._kingdee_dict_number(entry.get("SrcStockId")),
                self._kingdee_dict_number(entry.get("SrcStockStatusId")),
            )
            actual[key] = actual.get(key, 0.0) + float(entry.get("Qty") or 0.0)
        if set(expected) != set(actual) or any(
                abs(expected[key] - actual[key]) > 1e-4 for key in expected):
            raise UserError(_(
                "The Kingdee surplus transfer quantities, warehouses or batches do "
                "not match the transfer."))

    def _kingdee_push_surplus_transfer(self, client, map_row, account, number, rows):
        """Save, audit and verify the direct transfer of the over-issued lines."""
        self.ensure_one()
        escaped = number.replace("'", "''")
        existing = self._kingdee_manufacturing_query(
            client, map_row.form_id, "FID", f"FBillNo = '{escaped}'",
        )
        options = self._kingdee_surplus_save_options(map_row)
        record_id = existing.get("FID") if existing else False
        if record_id:
            data = client.get_response_data(client.view(
                map_row.form_id, record_id=str(record_id), res_record=self,
            ))
            if not data.get("Id"):
                raise UserError(_("Kingdee did not return the surplus transfer %s.") % number)
            if data.get("CancelStatus") == "B":
                raise UserError(_("The Kingdee surplus transfer %s is voided.") % number)
            status = str(data.get("DocumentStatus") or "")
            if status in ("A", "D", "Z"):
                payload = self._kingdee_surplus_payload(map_row, account, number, rows)
                payload["FID"] = int(record_id)
                answer = client.save(map_row.form_id, payload, res_record=self, **options)
                saved_id, _message = self._kingdee_save_result(answer, number)
                record_id = saved_id or record_id
                data = client.get_response_data(client.view(
                    map_row.form_id, record_id=str(record_id), res_record=self,
                ))
            elif status not in ("B", "C"):
                raise UserError(_(
                    "The Kingdee surplus transfer %(number)s is in an unsupported "
                    "state %(status)s.",
                ) % {"number": number, "status": status or "-"})
        else:
            payload = self._kingdee_surplus_payload(map_row, account, number, rows)
            answer = client.save(map_row.form_id, payload, res_record=self, **options)
            saved_id, _message = self._kingdee_save_result(answer, number)
            if not saved_id:
                found = self._kingdee_manufacturing_query(
                    client, map_row.form_id, "FID", f"FBillNo = '{escaped}'",
                )
                saved_id = found.get("FID")
            if not saved_id:
                raise UserError(_("Kingdee did not return the surplus transfer ID for %s.") % number)
            record_id = saved_id
            data = client.get_response_data(client.view(
                map_row.form_id, record_id=str(record_id), res_record=self,
            ))
        if not data.get("Id") or not data.get("BillNo") or data.get("CancelStatus") == "B":
            raise UserError(_("The Kingdee surplus transfer is missing or voided."))
        status = str(data.get("DocumentStatus") or "")
        if map_row.auto_audit and status != "C":
            self._kingdee_submit_audit(client, map_row, number)
            data = client.get_response_data(client.view(
                map_row.form_id, record_id=str(data["Id"]), res_record=self,
            ))
            status = str(data.get("DocumentStatus") or "")
            if status != "C" or data.get("CancelStatus") == "B":
                raise UserError(_("Kingdee did not confirm the audit of the surplus transfer %s.") % number)
        self._kingdee_verify_surplus_entries(data, rows)
        now = fields.Datetime.now()
        values = {
            "kingdee_surplus_number": (data.get("BillNo") or number).strip(),
            "kingdee_surplus_master_id": str(data["Id"]),
            "kingdee_surplus_qty": sum(row["quantity"] for row in rows),
            "kingdee_surplus_state": {"C": "audited", "B": "submitted"}.get(status, "saved"),
            "kingdee_surplus_message": _(
                "Read back from Kingdee: %(number)s, status %(status)s.",
            ) % {"number": data.get("BillNo") or number, "status": status},
        }
        self.with_context(sn_kingdee_syncing=True).write(values)
        self._kingdee_post_message(_(
            "Surplus transfer pushed to Kingdee: %(number)s (%(status)s).",
        ) % {"number": values["kingdee_surplus_number"], "status": status})
        return values

    def _kingdee_linked_issue_lot_numbers(self, client):
        """Kingdee batch number sent for every line of a linked material issue.

        The account does not subdivide its stock by the fine batches Odoo keeps:
        the stock of a material sits on a placeholder batch (``1`` or ``2``) or
        on the single batch of the material. Sending the Odoo lot name would
        reference a batch that holds no stock in the account, which its audit
        refuses. The batch of the Kingdee line is therefore resolved from the
        account's own stock:
        the Odoo lot when the account holds it in that warehouse and status,
        otherwise the batch carrying the stock of the material in that warehouse
        (the largest one when several do), falling back to the unique batch of
        the material and finally to the Odoo lot name.
        The Odoo lot stays the identity that groups lines and splits a material
        entry into separate transfers per batch.
        """
        self.ensure_one()
        lines = self.move_line_ids.filtered(lambda line: line.quantity > 0)
        base = {}
        materials, warehouses = set(), set()
        for line in lines:
            material = self._kd_product_number(line.product_id)
            warehouse = self._kd_stock_number(line.location_id)
            base[line.id] = (
                material, warehouse, self._kd_stock_status(line.lot_id),
                self._kd_lot_number(line.lot_id),
            )
            if warehouse:
                materials.add(material)
                warehouses.add(warehouse)
        if not materials or not warehouses:
            return {line.id: base[line.id][3] for line in lines}

        def _in_clause(values):
            return ",".join("'%s'" % value.replace("'", "''") for value in sorted(values))

        inventory = {}
        for row in client.iter_bill_query(
                INVENTORY_FORM_ID, INVENTORY_QUERY_FIELDS,
                filter_string="FMaterialId.FNumber in (%s) AND FStockId.FNumber in (%s)" % (
                    _in_clause(materials), _in_clause(warehouses)),
                page_size=2000):
            material = str(row.get("FMaterialId.FNumber") or "").strip()
            warehouse = str(row.get("FStockId.FNumber") or "").strip()
            lot = str(row.get("FLot.FNumber") or "").strip()
            status = str(row.get("FStockStatusId.FNumber") or "").strip()
            try:
                quantity = float(row.get("FBaseQty") or 0.0)
            except (TypeError, ValueError):
                quantity = 0.0
            if not material or not warehouse or not lot or quantity <= 0:
                continue
            by_status = inventory.setdefault((material, warehouse), {}).setdefault(lot, {})
            by_status[status] = by_status.get(status, 0.0) + quantity

        def _choose(material, warehouse, status, odoo_lot):
            lots = inventory.get((material, warehouse)) or {}
            if not lots:
                return ""
            matching = {
                lot: quantities.get(status, 0.0)
                for lot, quantities in lots.items() if quantities.get(status, 0.0) > 0
            }
            candidates = matching or {
                lot: sum(quantities.values())
                for lot, quantities in lots.items() if sum(quantities.values()) > 0
            }
            if not candidates:
                return ""
            if odoo_lot and odoo_lot in candidates:
                return odoo_lot
            if len(candidates) == 1:
                return next(iter(candidates))
            return sorted(candidates.items(), key=lambda item: (-item[1], item[0]))[0][0]

        resolved = {}
        missing = set()
        for line in lines:
            material, warehouse, status, odoo_lot = base[line.id]
            lot = _choose(material, warehouse, status, odoo_lot) if warehouse else ""
            resolved[line.id] = lot
            if not lot and material:
                missing.add(material)
        if missing:
            unique_batches = {}
            for row in client.iter_bill_query(
                    BATCH_FORM_ID, BATCH_QUERY_FIELDS,
                    filter_string="FMaterialID.FNumber in (%s)" % _in_clause(missing),
                    page_size=2000):
                material = str(row.get("FMaterialID.FNumber") or "").strip()
                number = str(row.get("FNumber") or "").strip()
                if material and number:
                    unique_batches.setdefault(material, set()).add(number)
            for line in lines:
                if not resolved[line.id]:
                    batches = unique_batches.get(base[line.id][0]) or set()
                    resolved[line.id] = (
                        next(iter(batches)) if len(batches) == 1 else base[line.id][3]
                    )
        return resolved

    def _kingdee_split_linked_issue(self, wanted, bom_rows):
        """Split the completed Odoo lines into Kingdee material issue and surplus.

        The material issue takes at most the quantity the production material list
        still allows (``NoPickedQty``); every quantity above it is returned as the
        lines of the direct transfer to the workshop store.
        """
        pick_wanted = {}
        surplus_rows = []
        for entry_id, info in wanted.items():
            entry_row = bom_rows.get(entry_id) or info["entry"]
            allowance = self._kingdee_ppbom_entry_allowance(entry_row)
            quantity = info["quantity"]
            pick_qty = min(quantity, allowance)
            surplus_qty = quantity - pick_qty
            if pick_qty > QTY_EPSILON:
                warehouse, _odoo_lot, status = info["identity"]
                pick_wanted[entry_id] = (
                    (warehouse, info["kingdee_lot"], status), pick_qty,
                )
            if surplus_qty > QTY_EPSILON:
                warehouse, _odoo_lot, status = info["identity"]
                surplus_rows.append({
                    "product": info["product"],
                    "lot": info["lot"],
                    "kingdee_lot": info["kingdee_lot"],
                    "uom": info["uom"],
                    "quantity": surplus_qty,
                    "warehouse": warehouse,
                    "status": status,
                    "note": info["note"],
                })
        return pick_wanted, surplus_rows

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
        bom_rows = {str(row.get("Id")): row for row in bom.get("PPBomEntry", [])}
        kingdee_lots = self._kingdee_linked_issue_lot_numbers(client)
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
            kingdee_lot = kingdee_lots.get(line.id) or lot
            info = wanted.get(entry_id)
            if not warehouse or (info and info["identity"] != identity):
                raise UserError(_("Use separate transfers for different batches or warehouses of the same material entry."))
            if not info:
                note = (getattr(line.move_id, "reference", "") or line.move_id.origin
                        or self._kd_note_text())
                wanted[entry_id] = {
                    "identity": identity,
                    "quantity": line.quantity,
                    "entry": matches[0],
                    "product": line.product_id,
                    "lot": line.lot_id,
                    "kingdee_lot": kingdee_lot,
                    "uom": line.product_uom_id or line.product_id.uom_id,
                    "note": note,
                }
            else:
                info["quantity"] += line.quantity
        if not wanted:
            raise UserError(_("The transfer has no completed quantities to push."))
        pick_wanted, surplus_rows = self._kingdee_split_linked_issue(wanted, bom_rows)
        surplus_map = self._kingdee_surplus_mapping() if surplus_rows \
            else self.env["sn.wsd.kingdee.bill.map"]
        if surplus_rows:
            self._kingdee_surplus_check_ready(surplus_rows, surplus_map)

        pick_total = 0.0
        pick_values = {}
        if pick_wanted:
            if self.kingdee_master_id:
                target = client.get_response_data(client.view(
                    mapping.form_id, record_id=self.kingdee_master_id, res_record=self,
                ))
            else:
                target = self._kingdee_convert_manufacturing(
                    client, "PRD_PPBOM", source_id, list(pick_wanted),
                    "PRD_PPBOM2PICKMTRL_NORMAL", mapping.form_id,
                )
            entries = {str(row.get("PPBomEntryId")): row for row in target.get("Entity", [])}
            if set(entries) != set(pick_wanted) or len(entries) != len(target.get("Entity", [])):
                raise UserError(_("The Kingdee issue entries do not match the selected material entries."))
            if target.get("DocumentStatus") in ("A", "D", "Z"):
                updates = []
                for entry_id, ((warehouse, lot, status), quantity) in pick_wanted.items():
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
            if set(entries) != set(pick_wanted) or any(
                abs(entries[key].get("ActualQty", 0) - quantity) > 1e-6
                or (entries[key].get("StockId") or {}).get("Number") != warehouse
                or (entries[key].get("StockStatusId") or {}).get("Number") != status
                or ((entries[key].get("Lot") or {}).get("Number") or "") != lot
                for key, ((warehouse, lot, status), quantity) in pick_wanted.items()
            ):
                raise UserError(_("The Kingdee issue quantities, warehouses or batches do not match the transfer."))
            pick_total = sum(quantity for _, quantity in pick_wanted.values())
            pick_values = self._kingdee_finish_manufacturing(
                client, mapping, target, pick_total,
            )

        surplus_total = 0.0
        surplus_values = {}
        if surplus_rows:
            account = self._kd_account()
            number = self._kingdee_surplus_number_allocate(surplus_map)
            surplus_values = self._kingdee_push_surplus_transfer(
                client, surplus_map, account, number, surplus_rows,
            )
            surplus_total = sum(row["quantity"] for row in surplus_rows)

        total = pick_total + surplus_total
        now = fields.Datetime.now()
        if pick_wanted:
            if surplus_rows:
                message = _(
                    "Read back from Kingdee: %(pick)s (material issue), "
                    "%(surplus)s (surplus transfer).",
                ) % {
                    "pick": pick_values.get("kingdee_number") or self.kingdee_number or "",
                    "surplus": surplus_values.get("kingdee_surplus_number") or "",
                }
            else:
                message = pick_values.get("kingdee_sync_message") or _(
                    "Read back from Kingdee: %(number)s.",
                ) % {"number": pick_values.get("kingdee_number") or self.kingdee_number or ""}
            values = {
                "kingdee_pushed_qty": total,
                "kingdee_sync_message": message,
                "kingdee_verified_at": now,
                "kingdee_last_sync_at": now,
            }
            self.with_context(sn_kingdee_syncing=True).write(values)
            pick_values.update(values)
            return pick_values

        surplus_number = surplus_values.get("kingdee_surplus_number") or ""
        state = surplus_values.get("kingdee_surplus_state") or "saved"
        values = {
            "kingdee_sync_state": state,
            "kingdee_pushed_at": now,
            "kingdee_verified_at": now,
            "kingdee_last_sync_at": now,
            "kingdee_pushed_qty": total,
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
            "kingdee_sync_message": _(
                "Read back from Kingdee: %(number)s (surplus transfer).",
            ) % {"number": surplus_number},
        }
        self.with_context(sn_kingdee_syncing=True).write(values)
        return values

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
