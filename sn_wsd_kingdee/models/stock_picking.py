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
The receipt step is pushed as the Kingdee receive notice (``PUR_ReceiveBill``),
the incoming inspection is pushed from that notice as ``QM_InspectBill`` and the
storage transfer is converted from the same notice into the purchase receipt
(``STK_InStock``). The conversion preserves the Kingdee source links and lets
the account update the received/stocked quantities of the receive notice. A one
step reception has no separate storage transfer and keeps the direct purchase
receipt save.

**The quantity is read on the move lines, one line per batch**, because a receipt of
a tracked product splits its quantity over several batches and a document whose
lines do not add up is refused by the audit of the account. The quantity field
differs per object (``FRealQty`` received, ``FQty`` other receipt, ``FRMREALQTY``
return, ``FActualQty`` material issue) and is centralised in
``kingdee_bill_mixin.QTY_FIELDS``.
"""

import logging

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import MATERIAL_FORM_ID, STOCK_FLEX_DIMENSIONS, STOCK_FLEX_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_SYNC_STATES

_logger = logging.getLogger(__name__)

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
    ("sn_production_return_type_id", "mes_return"),
    # The material issue of a manufacturing order is the native pick components
    # picking of the current flow: the components leave the stock for the
    # workshop store before the order consumes them.
    ("pbm_type_id", "mes_issue"),
    ("sam_type_id", "mes_fg_receipt"),
    ("subcontracting_resupply_type_id", "subcontract_issue"),
    ("store_type_id", "receipt"),
    ("in_type_id", "receive_bill"),
    ("int_type_id", "internal_transfer"),
    ("out_type_id", "delivery"),
    # The quality control step of a three step reception is never pushed on its
    # own: the incoming inspection carries its verdict. It is listed so the
    # reason is explicit instead of "no mapping found".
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
MATERIAL_BATCH_QUERY_FIELDS = "FNumber,FIsBatchManage"
SUBCONTRACT_PICK_CONVERSION_RULE = "SUB_PPBOM_Pick"

# Receipt document type of a production order: an order booked by operation
# reports (SCDD05_SYS / SCDD09_SYS) receives its finished goods with a report
# receipt (SCRKD01_SYS), a direct-in order (SCDD03_SYS) with a production
# receipt (SCRKD02_SYS).
RECEIPT_BILL_BY_PRODUCTION_BILL = {
    "SCDD03_SYS": "SCRKD02_SYS",
    "SCDD05_SYS": "SCRKD01_SYS",
    "SCDD09_SYS": "SCRKD01_SYS",
}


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
    kingdee_split_links = fields.Json(
        string="Kingdee Split Stock-in Links",
        copy=False,
        readonly=True,
        help="Purchase receipts (STK_InStock) created by splitting this storage "
             "transfer by receive notice: one entry per receipt with the receive "
             "notice number and the resulting stock-in number.",
    )
    kingdee_split_message = fields.Text(
        string="Kingdee Split Stock-in Summary",
        compute="_compute_kingdee_split_message",
    )
    kingdee_receive_links = fields.Json(
        string="Kingdee Receive Notice Links",
        copy=False,
        readonly=True,
        help="Receive notices (PUR_ReceiveBill) this receipt is converted into: "
             "one entry per source Kingdee purchase order when the purchase order "
             "maps to several Kingdee purchase orders.",
    )

    @api.depends("kingdee_split_links")
    def _compute_kingdee_split_message(self):
        for picking in self:
            links = picking.kingdee_split_links
            lines = []
            if isinstance(links, list):
                for link in links:
                    if not isinstance(link, dict):
                        continue
                    lines.append(
                        "%(receive)s -> %(stock_in)s: %(qty)s (%(state)s)" % {
                            "receive": link.get("receipt_kingdee_number")
                            or link.get("receipt_name") or "",
                            "stock_in": link.get("stock_in_number") or "",
                            "qty": link.get("quantity") or 0.0,
                            "state": picking._kingdee_state_label(link.get("state")),
                        })
            picking.kingdee_split_message = "\n".join(lines) or False

    def _kingdee_receive_notice_links(self):
        """Kingdee receive notices this receipt is converted into."""
        self.ensure_one()
        links = []
        stored = self.kingdee_receive_links
        if isinstance(stored, list):
            for item in stored:
                if not isinstance(item, dict):
                    continue
                number = str(item.get("number") or "").strip()
                master_id = str(item.get("master_id") or "").strip()
                if number or master_id:
                    links.append(dict(item, number=number, master_id=master_id))
        if links:
            return links
        number = (self.kingdee_number or "").strip()
        master_id = (self.kingdee_master_id or "").strip()
        if number or master_id:
            return [{
                "number": number,
                "master_id": master_id,
                "source_master_id": "",
                "source_number": "",
                "state": self.kingdee_sync_state or "",
            }]
        return []

    def _kingdee_receive_notice_refs(self, client=None):
        """``(master_id, number)`` of every Kingdee receive notice of the receipt."""
        self.ensure_one()
        refs = []
        for link in self._kingdee_receive_notice_links():
            master_id = str(link.get("master_id") or "").strip()
            number = str(link.get("number") or "").strip()
            if not master_id and number and client is not None:
                escaped = number.replace("'", "''")
                rows = client.query_rows(
                    client.bill_query(
                        "PUR_ReceiveBill", "FID,FBillNo",
                        filter_string="FBillNo = '%s'" % escaped, limit=1),
                    "FID,FBillNo")
                if rows:
                    master_id = str(rows[0].get("FID") or "")
            if master_id or number:
                refs.append((master_id, number))
        return refs

    def _kingdee_flag_push_failure(self, error):
        number = getattr(error, "kingdee_notice_number", False)
        master_id = getattr(error, "kingdee_master_id", False)
        blocked_name = False
        if number and "name" in self._fields:
            blocked_name = bool(self.search_count([
                ("name", "=", number),
                ("company_id", "=", self.company_id.id),
                ("id", "!=", self.id)]))
            if blocked_name:
                error.kingdee_notice_number = False
        result = super()._kingdee_flag_push_failure(error)
        if blocked_name:
            vals = {"kingdee_number": number}
            if master_id and "kingdee_master_id" in self._fields:
                vals["kingdee_master_id"] = str(master_id)
            self.with_context(
                sn_kingdee_skip_numbering=True,
                sn_kingdee_syncing=True,
            ).write(vals)
        links = getattr(error, "kingdee_split_links", None)
        receive_links = getattr(error, "kingdee_receive_links", None)
        if links or receive_links:
            vals = {}
            if links:
                vals["kingdee_split_links"] = links
            if receive_links:
                vals["kingdee_receive_links"] = receive_links
            self.with_context(
                sn_kingdee_skip_numbering=True,
                sn_kingdee_syncing=True,
            ).write(vals)
        return result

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
                # A transfer converted from an upstream Kingdee document takes the
                # number the account generates for it (SOUT..., CGSL..., ...). Taking
                # a number from that same series here consumed a serial the account
                # assigns to another converted transfer and made the write-back fail
                # with a unique name conflict on the picking. Keep the Odoo sequence
                # until the conversion returns the account number.
                if proxy._kingdee_number_from_conversion():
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
        if kind == "receive_bill":
            subcontract = self._kingdee_is_subcontract_receipt()
            if subcontract:
                kind = "subcontract_receive_bill"
            if not warehouse or warehouse.reception_steps == "one_step":
                # A one step reception has no separate storage transfer: its receipt
                # books the stock directly as the purchase receipt of the account.
                kind = "subcontract_receipt" if subcontract else "receipt"
        elif kind == "receipt" and self._kingdee_is_subcontract_receipt():
            kind = "subcontract_receipt"
        # A delivery of a return is the sales return.
        if kind == "delivery" and self.return_id:
            return "sale_return"
        return kind

    def _kingdee_is_subcontract_receipt(self):
        """Whether this receipt (or its upstream receipt) is a subcontract receipt."""
        self.ensure_one()
        moves = self.move_ids
        if any(getattr(move, "is_subcontract", False) for move in moves):
            return True
        visited = self.env["stock.move"]
        pending = moves
        while pending:
            origins = pending.move_orig_ids - visited
            if not origins:
                break
            if any(getattr(move, "is_subcontract", False) for move in origins):
                return True
            visited |= origins
            pending = origins
        warehouse = self.picking_type_id.warehouse_id
        if warehouse and self.picking_type_id == warehouse.store_type_id:
            receipts = self._kingdee_reception_receipt_pickings()
            if receipts and any(
                    getattr(move, "is_subcontract", False)
                    for move in receipts.move_ids):
                return True
        return False

    def _kingdee_reception_steps(self):
        """Reception steps of the warehouse of the transfer."""
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        return warehouse.reception_steps if warehouse else "one_step"

    def _kingdee_bill_kind(self):
        return self._kingdee_picking_kind()

    def action_kingdee_push(self):
        """Push the selected transfers, leaving the quality control step aside.

        The quality control transfer of a three step reception is an Odoo step
        covered by the receive notice and the storage transfer; it is never a
        Kingdee document of its own. Selecting it by mistake reports a warning
        instead of flagging the transfer as a failed push.
        """
        if not self:
            return False
        unsupported = self.filtered(lambda record: not record._kingdee_picking_kind())
        if not unsupported:
            return super().action_kingdee_push()
        supported = self - unsupported
        if not supported:
            return self._kingdee_notify(
                _("Kingdee"),
                _("%s is not a transfer this integration pushes to Kingdee: its "
                  "operation type is neither a receipt, a storage step, a vendor "
                  "return, another operation, a direct transfer nor a production "
                  "transfer.") % ", ".join(unsupported.mapped("display_name")),
                kind="warning",
            )
        return super(StockPicking, supported).action_kingdee_push()

    def _kd_validated_by_candidates(self):
        """Users who validated the transfer (the validators of the record)."""
        self.ensure_one()
        candidates = []
        for field_name in ("sn_iqc_validated_by_id", "sn_prn_validated_by_id"):
            if field_name in self._fields and self[field_name]:
                user = self[field_name].sudo()
                if user not in candidates:
                    candidates.append(user)
        return candidates

    def _kd_creator_candidates(self):
        self.ensure_one()
        kind = self._kingdee_picking_kind()
        if kind in ("receive_bill", "subcontract_receive_bill",
                    "receipt", "subcontract_receipt"):
            candidates = list(self._kd_validated_by_candidates())
        else:
            candidates = []
        candidates.append(self.create_uid)
        for field_name in (
                "sn_receive_employee_id", "sn_issue_employee_id",
                "sn_return_employee_id"):
            employee = getattr(self, field_name, False)
            if employee:
                candidates.append(employee.sudo().user_id)
        order = getattr(self, "purchase_id", False)
        if order:
            candidates.extend(order._kd_creator_candidates())
        sale = getattr(self, "sale_id", False)
        if sale:
            candidates.extend(sale._kd_creator_candidates())
        return candidates

    def _kd_approver_is_required(self):
        self.ensure_one()
        return self._kingdee_picking_kind() in (
            "receive_bill", "subcontract_receive_bill",
            "receipt", "subcontract_receipt",
            "mes_issue", "mes_over_pick",
        )

    def _kd_approver_candidates(self):
        self.ensure_one()
        kind = self._kingdee_picking_kind()
        if kind in ("receive_bill", "subcontract_receive_bill"):
            return self._kd_validated_by_candidates()
        if kind in ("receipt", "subcontract_receipt"):
            candidates = []
            for receipt in self._kingdee_reception_receipt_pickings():
                for user in receipt._kd_validated_by_candidates():
                    if user not in candidates:
                        candidates.append(user)
            return candidates
        if kind in ("mes_issue", "mes_over_pick"):
            # A material issue is audited by the warehouse keeper who validated
            # it in Odoo, not by its creator. When the account names a shared
            # keeper role account, a validator mapped to a role account or to no
            # Kingdee user at all leaves the approver to that role account.
            validators = self._kd_validated_by_candidates()
            account = self._kd_account()
            role_id = (getattr(account, "role_approver_kingdee_id", "")
                       or "").strip()
            if not role_id:
                return validators
            mapping_model = self.env["sn.wsd.kingdee.user.map"].sudo()
            qualified = []
            for user in validators:
                mapping = mapping_model._kingdee_mapping_for(
                    account, user.sudo())
                if mapping and not mapping.is_role_account:
                    qualified.append(user)
            return qualified
        return []

    def _kd_approver_role_ref(self, account=None):
        self.ensure_one()
        if self._kingdee_picking_kind() not in ("mes_issue", "mes_over_pick"):
            return super()._kd_approver_role_ref(account)
        account = account or self._kd_account()
        role_id = (getattr(account, "role_approver_kingdee_id", "")
                   or "").strip()
        return {"FUserId": role_id} if role_id else False

    def _kingdee_number_from_conversion(self):
        """Whether the account assigns the number when this transfer is converted.

        Material issues, receive notices, three-step purchase receipts and
        subcontract issues are created in the account by a conversion (Push), so
        the account owns their number. The other kinds are saved directly with the
        Odoo number as ``FBillNo`` and keep the numbering rule allocation.
        """
        self.ensure_one()
        kind = self._kingdee_picking_kind()
        if kind in ("receive_bill", "subcontract_receive_bill", "subcontract_issue"):
            return True
        if kind in ("receipt", "subcontract_receipt"):
            return self._kingdee_reception_steps() != "one_step"
        if kind == "mes_issue":
            return self._kingdee_linked_mode()
        return False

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
                "operation type is neither a receipt, a storage step, a vendor "
                "return, another operation, a direct transfer nor a production "
                "transfer.",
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
                    "moves": move,
                }
            else:
                row["moves"] |= line.move_id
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
        base_kind = {
            "subcontract_receive_bill": "receive_bill",
            "subcontract_receipt": "receipt",
        }.get(kind, kind)
        builder = getattr(self, "_kingdee_parts_%s" % base_kind, None)
        if not builder:
            raise UserError(_("The document kind %s is not implemented.") % kind)
        return builder(map_row, account)

    def _kd_document_employee(self):
        """Employee who handled the transfer, read on the document itself."""
        self.ensure_one()
        for field_name in ("sn_receive_employee_id", "sn_issue_employee_id",
                           "sn_return_employee_id"):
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
            self._kd_put(entry, "FNote", row["note"])
            entries.append(entry)
        self._kd_put(header, "FInStockEntry", entries)
        return header

    # ---- receive notice ---------------------------------------------------
    def _kd_receive_owner(self, account, supplier_number=""):
        """Owner of the goods of a receive notice of the account.

        The account books the goods waiting for inspection as owned by the
        supplier (``BD_Supplier`` with the supplier code) until the purchase
        receipt moves them to the organization.
        """
        supplier_number = (supplier_number or "").strip()
        if supplier_number:
            return "BD_Supplier", supplier_number
        return self._kd_owner_type(account), self._kd_org("create")

    def _kingdee_receipt_returns(self):
        """Returned quantities tied to this receipt, at any return stage.

        A vendor return can start from the receipt (goods still in the input
        area), from the quality control step or from the storage transfer. The
        returned move points at the move it returns through
        ``origin_returned_move_id``; following that relation and the move origin
        chain reaches the receipt move in every case. Returned quantities are
        subtracted from the receive notice so the account reflects the net
        delivered quantity.
        """
        self.ensure_one()
        receipt_moves = self.move_ids.filtered(
            lambda move: move.state == "done" and move.product_id)
        if not receipt_moves:
            return {}
        receipt_by_id = {move.id: move for move in receipt_moves}
        candidates = self.env["stock.move"].sudo().search([
            ("state", "=", "done"),
            ("company_id", "=", self.company_id.id),
            ("origin_returned_move_id", "!=", False),
            ("location_dest_id.usage", "=", "supplier"),
            ("product_id", "in", receipt_moves.product_id.ids),
        ])
        returns = {}
        for move in candidates:
            matched = self.env["stock.move"]
            stack = list(move.origin_returned_move_id)
            seen = set()
            while stack:
                current = stack.pop()
                if current.id in seen:
                    continue
                seen.add(current.id)
                if current.id in receipt_by_id:
                    matched = current
                    break
                if current.origin_returned_move_id:
                    stack.append(current.origin_returned_move_id)
                stack.extend(current.move_orig_ids)
            if not matched:
                continue
            purchase_line = matched.purchase_line_id or move.purchase_line_id
            key = (purchase_line.id or 0, move.product_id.id)
            for line in move.move_line_ids.filtered(
                    lambda item: item.product_id == move.product_id and item.quantity):
                uom = line.product_uom_id or move.product_id.uom_id
                returns.setdefault(key, []).append((uom, line.quantity))
        return returns

    def _kingdee_receive_rows(self):
        """Receipt lines grouped by purchase line and product, net of returns."""
        self.ensure_one()
        rows = {}
        for line in self.move_line_ids:
            quantity = line.quantity or 0.0
            if not quantity:
                continue
            move = line.move_id
            purchase_line = move.purchase_line_id
            product = line.product_id
            key = (purchase_line.id or 0, product.id)
            row = rows.get(key)
            if not row:
                row = rows[key] = {
                    "purchase_line": purchase_line,
                    "product": product,
                    "quantity": 0.0,
                    "uom": line.product_uom_id or product.uom_id,
                    "price": getattr(move, "price_unit", 0.0) or 0.0,
                    "note": (getattr(move, "reference", "") or move.origin or ""),
                }
            row["quantity"] += quantity
        returns = self._kingdee_receipt_returns()
        for key, row in rows.items():
            for source_uom, quantity in returns.get(key, []):
                if source_uom and row["uom"] and source_uom != row["uom"]:
                    quantity = source_uom._compute_quantity(quantity, row["uom"])
                row["quantity"] -= quantity
        return [
            row for row in rows.values()
            if row["product"] and row["quantity"] > QTY_EPSILON]

    def _kingdee_source_purchase_order(self):
        """Purchase order of the receipt, which must be unique and in Kingdee."""
        self.ensure_one()
        orders = self.move_ids.mapped("purchase_line_id.order_id")
        if not orders:
            raise UserError(_(
                "%s is not a purchase receipt: it carries no purchase order line.",
            ) % self.display_name)
        if len(orders) > 1:
            raise UserError(_(
                "%(document)s links several purchase orders (%(orders)s): use one "
                "receipt per purchase order.",
            ) % {
                "document": self.display_name,
                "orders": ", ".join(orders.mapped("name")),
            })
        order = orders[:1]
        if not order._kingdee_purchase_sources():
            raise UserError(_(
                "The purchase order %s is not in Kingdee yet: push it before its "
                "receipt.",
            ) % order.display_name)
        return order

    @staticmethod
    def _kingdee_po_source_key(master_id, number):
        master_id = str(master_id or "").strip()
        number = str(number or "").strip()
        return master_id or ("number:%s" % number if number else "")

    def _kingdee_po_source(self, client, order, source, cache):
        """Read one source Kingdee purchase order and cache its entries."""
        master_id = str(source.get("master_id") or "").strip()
        number = str(source.get("number") or "").strip()
        by_master = cache.setdefault("master", {})
        by_number = cache.setdefault("number", {})
        resolved = by_master.get(master_id) if master_id else None
        if resolved is None and number:
            resolved = by_number.get(number)
        if resolved is not None:
            return resolved
        if not master_id:
            if not number:
                raise UserError(_(
                    "The purchase order %s has no Kingdee internal id.",
                ) % order.display_name)
            escaped = number.replace("'", "''")
            rows = client.query_rows(
                client.bill_query(
                    "PUR_PurchaseOrder", "FID,FBillNo",
                    filter_string="FBillNo = '%s'" % escaped, limit=1),
                "FID,FBillNo")
            if not rows:
                raise UserError(_(
                    "Kingdee does not hold the purchase order %s.",
                ) % number)
            master_id = str(rows[0].get("FID") or "").strip()
            number = str(rows[0].get("FBillNo") or number).strip()
        if not master_id:
            raise UserError(_(
                "The purchase order %s has no Kingdee internal id.",
            ) % order.display_name)
        data = client.get_response_data(client.view(
            "PUR_PurchaseOrder", record_id=master_id, res_record=self))
        number = str(data.get("BillNo") or number).strip()
        raw_entries = data.get("POOrderEntry") or []
        entries = [
            dict(entry, _kingdee_source_master_id=master_id,
                 _kingdee_source_number=number)
            for entry in raw_entries if isinstance(entry, dict)
        ] if isinstance(raw_entries, list) else []
        resolved = {
            "master_id": master_id,
            "number": number,
            "entries": entries,
        }
        by_master[master_id] = resolved
        if number:
            by_number[number] = resolved
        return resolved

    def _kingdee_po_entries(self, client, order, cache=None):
        """Entries the account holds on the Kingdee purchase orders of the order."""
        cache = {} if cache is None else cache
        entries = []
        seen_masters = set()
        sources = order._kingdee_purchase_sources()
        if not sources:
            sources = [{
                "master_id": order.kingdee_master_id,
                "number": order.kingdee_number,
            }]
        for source in sources:
            resolved = self._kingdee_po_source(
                client, order, source, cache)
            master_id = resolved["master_id"]
            if master_id in seen_masters:
                continue
            seen_masters.add(master_id)
            for entry in resolved["entries"]:
                item = dict(entry)
                item["_kingdee_source_master_id"] = master_id
                item["_kingdee_source_number"] = resolved["number"]
                entries.append(item)
        return entries

    def _kingdee_po_entry_map(self, client, order, entries=None):
        """Map each purchase order line to its Kingdee entry ids."""
        if entries is None:
            entries = self._kingdee_po_entries(client, order)
        by_id = {
            str(entry.get("Id")): entry for entry in entries
            if entry.get("Id") not in (None, "", 0)
        }
        by_material = {}
        for entry in entries:
            number = self._kd_ref_number(entry.get("MaterialId"))
            if number:
                by_material.setdefault(number, []).append(entry)
        line_entries = {}
        used = set()
        lines = order.order_line.filtered(
            lambda line: not line.display_type).sorted(
            lambda line: (line.sequence, line.id))
        for line in lines:
            ids = []
            for item in (line.kingdee_entries or []):
                if not isinstance(item, dict):
                    continue
                entry_id = str(item.get("entry_id") or "").strip()
                if entry_id and entry_id in by_id and entry_id not in ids:
                    ids.append(entry_id)
            if not ids:
                material = self._kd_product_number(line.product_id)
                for entry in by_material.get(material, []):
                    entry_id = str(entry.get("Id") or "")
                    if entry_id and entry_id not in used:
                        ids.append(entry_id)
                        break
            for entry_id in ids:
                used.add(entry_id)
            line_entries[line.id] = ids
        return by_id, line_entries

    def _kingdee_receive_targets(self, client, order, entries_by_id=None,
                                 line_entries=None):
        """Quantity of every Kingdee purchase order entry this receipt converts."""
        self.ensure_one()
        if entries_by_id is None or line_entries is None:
            entries_by_id, line_entries = self._kingdee_po_entry_map(client, order)
        targets = {}
        for row in self._kingdee_receive_rows():
            line = row["purchase_line"]
            entry_ids = line_entries.get(line.id, []) if line else []
            if not entry_ids:
                material = self._kd_product_number(row["product"])
                entry_ids = [
                    entry_id for entry_id, entry in entries_by_id.items()
                    if self._kd_ref_number(entry.get("MaterialId")) == material
                ]
            if not entry_ids:
                raise UserError(_(
                    "%(document)s cannot be pushed: the purchase order %(order)s has "
                    "no Kingdee entry for %(product)s.",
                ) % {
                    "document": self.display_name,
                    "order": order.display_name,
                    "product": row["product"].display_name,
                })
            remaining = row["quantity"]
            for entry_id in entry_ids:
                if remaining <= QTY_EPSILON:
                    break
                entry = entries_by_id.get(str(entry_id)) or {}
                cap = self._kd_float(entry.get("Qty"), entry.get("FQty"), remaining)
                if cap <= QTY_EPSILON:
                    continue
                take = min(remaining, cap)
                targets[str(entry_id)] = targets.get(str(entry_id), 0.0) + take
                remaining -= take
            if remaining > QTY_EPSILON:
                raise UserError(_(
                    "%(document)s asks more than the purchase order %(order)s holds "
                    "for %(product)s.",
                ) % {
                    "document": self.display_name,
                    "order": order.display_name,
                    "product": row["product"].display_name,
                })
        if not targets:
            raise UserError(_("%s has no quantity to push.") % self.display_name)
        return targets

    def _kingdee_receive_source_groups(self, targets, entries_by_id):
        """Group receipt target entries by their source Kingdee purchase order."""
        groups = []
        by_key = {}
        for entry_id, quantity in targets.items():
            entry = entries_by_id.get(str(entry_id)) or {}
            master_id = str(
                entry.get("_kingdee_source_master_id") or "").strip()
            number = str(entry.get("_kingdee_source_number") or "").strip()
            key = self._kingdee_po_source_key(master_id, number)
            group = by_key.get(key)
            if group is None:
                group = {
                    "master_id": master_id,
                    "number": number,
                    "targets": {},
                }
                by_key[key] = group
                groups.append(group)
            group["targets"][str(entry_id)] = quantity
        return groups

    def _kingdee_receive_price_values(self, row):
        """``(price, tax_price, tax_rate)`` of a receipt line from its PO line."""
        line = row.get("purchase_line")
        if line and line.product_qty:
            quantity = line.product_qty
            return (
                round(line.price_subtotal / quantity, 8),
                round(line.price_total / quantity, 8),
                round(sum(line.tax_ids.mapped("amount")), 2),
            )
        price = round(row.get("price") or 0.0, 6)
        return price, price, 0.0

    def _kingdee_parts_receive_bill(self, map_row, account):
        """``PUR_ReceiveBill``: goods announced by the supplier for the receipt."""
        header = self._kd_header_common(map_row, account)
        header["FBusinessType"] = (map_row.business_type or "CG").strip()
        org = self._kd_org("create")
        self._kd_put(header, "FPurOrgId", self._kd_ref(org))
        # The finance fields live on the FinanceEntity sub-head of the account.
        finance = {"FPricePoint": "1"}
        self._kd_put(finance, "FSettleOrgId", self._kd_ref(org))
        self._kd_put(finance, "FSettleCurrId", self._kd_ref(
            self._kd_currency_number()))
        header["FinanceEntity"] = finance
        supplier = (
            self._kd_partner_number(self.partner_id, "supplier")
            if self.partner_id else "")
        if supplier:
            self._kd_put(header, "FSupplierId", self._kd_ref(supplier))
        owner_type, owner_number = self._kd_receive_owner(account, supplier)
        header["FOwnerTypeIdHead"] = owner_type
        if owner_number:
            self._kd_put(header, "FOwnerIdHead", self._kd_ref(owner_number))
        warehouse = self._kd_stock_number(self.location_dest_id)
        stock_status = (
            (account.quarantine_stock_status_number if account else "")
            or "KCZT02_SYS")
        keeper_type = account.keeper_type if account else "BD_KeeperOrg"
        entries = []
        for row in self._kingdee_receive_rows():
            entry = self._kingdee_entry(
                row, qty_key="FActReceiveQty", material_key="FMaterialId",
                uom_key="FUnitId")
            entry["FActlandQty"] = row["quantity"]
            entry["FMustQty"] = row["quantity"]
            price, tax_price, tax_rate = self._kingdee_receive_price_values(row)
            entry["FPrice"] = price
            entry["FTaxPrice"] = tax_price
            entry["FEntryTaxRate"] = tax_rate
            self._kd_put(entry, "FPriceUnitId", self._kd_ref(
                self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FStockUnitID", self._kd_ref(
                self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            if warehouse:
                self._kd_put(entry, "FStockID", self._kd_ref(warehouse))
            if stock_status:
                self._kd_put(entry, "FStockStatusId", self._kd_ref(stock_status))
            entry["FOwnerTypeId"] = owner_type
            if owner_number:
                self._kd_put(entry, "FOwnerId", self._kd_ref(owner_number))
            entry["FKeeperTypeId"] = keeper_type
            self._kd_put(entry, "FKeeperId", self._kd_ref(org))
            entries.append(entry)
        self._kd_put(header, "FDetailEntity", entries)
        return header

    def _kingdee_view_receive_bill(self, client, master_id, number):
        if master_id:
            data = client.get_response_data(client.view(
                "PUR_ReceiveBill", record_id=str(master_id), res_record=self))
        else:
            data = client.get_response_data(client.view(
                "PUR_ReceiveBill", number=number, res_record=self))
        if not data.get("Id") or not data.get("BillNo"):
            raise UserError(_(
                "Kingdee did not return the receive notice %s.",) % number)
        if data.get("CancelStatus") == "B":
            raise UserError(_(
                "The Kingdee receive notice %s is voided.",) % number)
        return data

    def _kingdee_push_down_receive_bill(self, client, order, targets,
                                        source_id=None, source_number=None):
        """Convert the purchase order entries into a receive notice."""
        source_id = (source_id or order.kingdee_master_id or "").strip()
        if not source_id:
            number = (source_number or order.kingdee_number or "").strip()
            if number:
                escaped = number.replace("'", "''")
                rows = client.query_rows(
                    client.bill_query(
                        "PUR_PurchaseOrder", "FID,FBillNo",
                        filter_string="FBillNo = '%s'" % escaped, limit=1),
                    "FID,FBillNo")
                if rows:
                    source_id = str(rows[0].get("FID") or "").strip()
        if not source_id:
            raise UserError(_(
                "The purchase order %s has no Kingdee internal id yet: push it first.",
            ) % order.display_name)
        answer = client.push(
            "PUR_PurchaseOrder", source_id, list(targets),
            "PUR_PurchaseOrder-PUR_ReceiveBill", "PUR_ReceiveBill", self)
        result = client.get_result(answer)
        status = result.get("ResponseStatus")
        if not isinstance(status, dict):
            status = {}
        entities = status.get("SuccessEntitys") or []
        if not status.get("IsSuccess") or not entities:
            raise UserError(_(
                "Kingdee refused the conversion of the purchase order %(order)s "
                "into a receive notice: %(message)s",
            ) % {
                "order": order.display_name,
                "message": status.get("Message") or status.get("Errors")
                or _("no status"),
            })
        if len(entities) != 1 or not isinstance(entities[0], dict):
            raise UserError(_(
                "Kingdee returned %(count)s receive notices from %(document)s: "
                "the conversion must create one.",
            ) % {"count": len(entities), "document": self.display_name})
        entity = entities[0]
        target_id = str(entity.get("Id") or "").strip()
        number = str(entity.get("Number") or "").strip()
        if not target_id or not number:
            raise UserError(_(
                "Kingdee converted %s without returning the receive notice number "
                "and internal id.",
            ) % self.display_name)
        return {"Id": target_id, "BillNo": number}

    def _kingdee_verify_receive_entries(self, entries, targets, matched, number):
        if len(entries) != len(targets):
            raise UserError(_(
                "The Kingdee receive notice %(number)s holds %(read)s lines "
                "instead of %(expected)s.",
            ) % {
                "number": number,
                "read": len(entries),
                "expected": len(targets),
            })
        by_id = {
            str(entry.get("Id")): entry for entry in entries
            if isinstance(entry, dict)
        }
        for source_id, quantity in targets.items():
            expected_entry = matched[source_id]
            entry = by_id.get(str(expected_entry.get("Id")))
            if entry is None:
                raise UserError(_(
                    "The Kingdee receive notice %(number)s lost the line of entry "
                    "%(entry)s.",
                ) % {"number": number, "entry": source_id})
            actual = self._kd_float(
                entry.get("ActReceiveQty"), entry.get("MustQty"))
            if abs(actual - quantity) > QTY_EPSILON:
                raise UserError(_(
                    "The Kingdee receive notice %(number)s holds %(read)s instead "
                    "of %(expected)s.",
                ) % {
                    "number": number,
                    "read": actual,
                    "expected": quantity,
                })
            material = self._kd_ref_number(expected_entry.get("MaterialID"))
            if material and self._kd_ref_number(entry.get("MaterialID")) != material:
                raise UserError(_(
                    "The Kingdee receive notice %(number)s changed the material of "
                    "entry %(entry)s.",
                ) % {"number": number, "entry": source_id})

    def _kingdee_apply_receive_bill(self, client, map_row, number, master_id,
                                    targets, entries_by_id):
        """Align the converted receive notice with the Odoo receipt.

        The account accepts line quantity, batch and warehouse updates on an
        audited notice without un-auditing it, and refuses to un-audit a notice
        that already has a downstream inspection or stock-in.  The entry rows
        therefore omit ``FMaterialId``: sending the material makes the account
        re-resolve the line and clear its quantities, which fails with
        "quantities must be greater than zero".
        """
        self.ensure_one()
        data = self._kingdee_view_receive_bill(client, master_id, number)
        entries = data.get("PUR_ReceiveEntry") or []
        if not isinstance(entries, list):
            entries = []
        by_source = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source = entry.get("SrcEntryId")
            if source in (None, "", 0):
                for link in entry.get("FDetailEntity_Link") or []:
                    if isinstance(link, dict) and link.get("SId") not in (None, "", 0):
                        source = link.get("SId")
                        break
            if source not in (None, "", 0):
                by_source[str(source)] = entry
        matched = {}
        used_ids = set()
        for source_id, quantity in targets.items():
            entry = by_source.get(str(source_id))
            if entry is None:
                material = self._kd_ref_number(
                    (entries_by_id.get(str(source_id)) or {}).get("MaterialId"))
                candidates = [
                    candidate for candidate in entries
                    if isinstance(candidate, dict)
                    and material
                    and self._kd_ref_number(candidate.get("MaterialID")) == material
                    and str(candidate.get("Id")) not in used_ids
                ]
                if len(candidates) == 1:
                    entry = candidates[0]
            if entry is None:
                raise UserError(_(
                    "%(document)s: the Kingdee purchase order holds no open line "
                    "for receipt entry %(entry)s.",
                ) % {"document": self.display_name, "entry": source_id})
            available = self._kd_float(
                entry.get("ActReceiveQty"), entry.get("MustQty"))
            if quantity > available + QTY_EPSILON:
                raise UserError(_(
                    "%(document)s asks %(qty)s but the Kingdee purchase order holds "
                    "only %(available)s open for entry %(entry)s.",
                ) % {
                    "document": self.display_name,
                    "qty": quantity,
                    "available": available,
                    "entry": source_id,
                })
            matched[str(source_id)] = entry
            used_ids.add(str(entry.get("Id")))
        account = self._kd_account()
        supplier = (
            self._kd_partner_number(self.partner_id, "supplier")
            if self.partner_id else "")
        owner_type, owner_number = self._kd_receive_owner(account, supplier)
        org = self._kd_org("create")
        warehouse = self._kd_stock_number(self.location_dest_id)
        stock_status = (
            (account.quarantine_stock_status_number if account else "")
            or "KCZT02_SYS")
        keeper_type = account.keeper_type if account else "BD_KeeperOrg"
        order = self._kingdee_source_purchase_order()
        # The finance fields live on the FinanceEntity sub-head of the account;
        # sending them on the header is refused by the account.
        finance = {"FPricePoint": "1"}
        self._kd_put(finance, "FSettleOrgId", self._kd_ref(org))
        self._kd_put(finance, "FSettleCurrId", self._kd_ref(
            self._kd_currency_number(order.currency_id)))
        header = {
            "FID": data.get("Id"),
            "FDate": self._kd_date(self.date_done or self.scheduled_date),
            "FStockOrgId": self._kd_ref(org),
            "FPurOrgId": self._kd_ref(org),
            "FBusinessType": (map_row.business_type or "CG").strip(),
            "FOwnerTypeIdHead": owner_type,
            "FinanceEntity": finance,
        }
        if owner_number:
            header["FOwnerIdHead"] = self._kd_ref(owner_number)
        if supplier:
            header["FSupplierId"] = self._kd_ref(supplier)
        save_entries = []
        rows_by_material = {
            self._kd_product_number(row["product"]): row
            for row in self._kingdee_receive_rows()
        }
        needs_save = len(entries) != len(targets)
        for source_id, quantity in targets.items():
            entry = matched[source_id]
            original_qty = self._kd_float(
                entry.get("ActReceiveQty"), entry.get("MustQty"))
            def _scaled(view_key):
                original = self._kd_float(entry.get(view_key))
                if original and original_qty:
                    return round(quantity * original / original_qty, 6)
                return quantity
            row = {
                "FEntryID": entry.get("Id"),
                "FActReceiveQty": quantity,
                "FActlandQty": quantity,
                "FMustQty": quantity,
                "FPriceUnitQty": _scaled("PriceUnitQty"),
                "FBaseUnitQty": _scaled("BaseUnitQty"),
                "FStockQty": _scaled("StockQty"),
                "FStockBaseQty": _scaled("StockBaseQty"),
                "FOwnerTypeId": owner_type,
                "FKeeperTypeId": keeper_type,
            }
            material = self._kd_ref_number(entry.get("MaterialID"))
            odoo_row = rows_by_material.get(material)
            price = self._kd_float(entry.get("Price"))
            tax_price = self._kd_float(entry.get("TaxPrice"))
            tax_rate = self._kd_float(entry.get("TaxRate"))
            if not price and odoo_row:
                price, tax_price, tax_rate = self._kingdee_receive_price_values(
                    odoo_row)
            row["FPrice"] = price
            row["FTaxPrice"] = tax_price
            row["FEntryTaxRate"] = tax_rate
            row["FAmount"] = round(price * quantity, 2)
            row["FAllAmount"] = round(tax_price * quantity, 2)
            row["FEntryTaxAmount"] = round(
                row["FAllAmount"] - row["FAmount"], 2)
            existing_lot = self._kd_ref_number(entry.get("Lot"))
            if existing_lot:
                row["FLot"] = self._kd_ref(existing_lot)
            for save_key, view_key in (
                    ("FReceiveQty", "ReceiveQty"),
                    ("FCheckQty", "CheckQty"),
                    ("FReceiveBaseQty", "ReceiveBaseQty"),
                    ("FCheckBaseQty", "CheckBaseQty"),
                    ("FCheckJoinQty", "CheckJoinQty"),
                    ("FCheckJoinBaseQty", "CheckJoinBaseQty")):
                value = self._kd_float(entry.get(view_key))
                if value > 0:
                    row[save_key] = _scaled(view_key)
            if existing_lot and not row.get("FReceiveQty"):
                row["FReceiveQty"] = quantity
                row["FCheckQty"] = quantity
                row["FReceiveBaseQty"] = row["FBaseUnitQty"]
                row["FCheckBaseQty"] = row["FBaseUnitQty"]
            for save_key, view_key in (
                    ("FUnitId", "UnitId"),
                    ("FPriceUnitId", "PriceUnitId"),
                    ("FStockUnitID", "StockUnitID"),
                    ("FBaseUnitId", "BaseUnitId")):
                number = self._kd_ref_number(entry.get(view_key))
                if number:
                    row[save_key] = self._kd_ref(number)
            if owner_number:
                row["FOwnerId"] = self._kd_ref(owner_number)
            if org:
                row["FKeeperId"] = self._kd_ref(org)
            stock = warehouse or self._kd_ref_number(entry.get("StockID"))
            if stock:
                row["FStockID"] = self._kd_ref(stock)
            if stock_status:
                row["FStockStatusId"] = self._kd_ref(stock_status)
            save_entries.append(row)
        # Only the lines and the document id: sending the header fields again
        # makes the account recompute and clear the changed line quantities. The
        # creator and approver are the exception: a receive notice converted from
        # a purchase order is created and audited by the WebAPI session user, so
        # the Odoo validator is written by the same update when it is missing.
        header = {"FID": data.get("Id"), "FDetailEntity": save_entries}
        creator_ref = self._kd_creator_ref()
        creator_mismatch = bool(creator_ref) and (
            self._kingdee_document_creator_id(data)
            != str(creator_ref.get("FUserId") or "").strip())
        approver_ref = self._kd_approver_ref()
        approver_mismatch = bool(approver_ref) and (
            self._kingdee_document_approver_id(data)
            != str(approver_ref.get("FUserId") or "").strip())
        if not needs_save:
            for source_id, quantity in targets.items():
                entry = matched[source_id]
                current = self._kd_float(
                    entry.get("ActReceiveQty"), entry.get("MustQty"))
                if abs(current - quantity) > QTY_EPSILON:
                    needs_save = True
                    break
                if warehouse and self._kd_ref_number(
                        entry.get("StockID")) != warehouse:
                    needs_save = True
                    break
                if stock_status and self._kd_ref_number(
                        entry.get("StockStatusId")) != stock_status:
                    needs_save = True
                    break
        if creator_mismatch:
            header["FCreatorId"] = creator_ref
            needs_save = True
        if approver_mismatch:
            header["FApproverId"] = approver_ref
            needs_save = True
        if needs_save:
            # First update the kept lines without deleting the converted ones:
            # the account validates a line whose quantity changes only on an
            # update that is not combined with deleting other lines.
            client.save(
                map_row.form_id, header, res_record=self, IsDeleteEntry="False")
            if len(entries) != len(targets):
                client.save(
                    map_row.form_id, header, res_record=self, IsDeleteEntry="True")
            data = self._kingdee_view_receive_bill(client, master_id, number)
            entries = data.get("PUR_ReceiveEntry") or []
            if not isinstance(entries, list):
                entries = []
        self._kingdee_verify_receive_entries(entries, targets, matched, number)
        self._kingdee_check_creator_applied(data, creator_ref, number)
        self._kingdee_check_approver_applied(data, approver_ref, number)
        return data

    def _kingdee_push_receive_bill(self):
        """Convert the receipt into receive notice(s) and align their lines."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled receipt is not pushed to Kingdee.",
            ) % self.display_name)
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        order = self._kingdee_source_purchase_order()
        entries_by_id, line_entries = self._kingdee_po_entry_map(client, order)
        targets = self._kingdee_receive_targets(
            client, order, entries_by_id, line_entries)
        groups = self._kingdee_receive_source_groups(targets, entries_by_id)
        multi = len(groups) > 1 or bool(self.kingdee_receive_links)
        group_keys = [
            self._kingdee_po_source_key(group["master_id"], group["number"])
            for group in groups
        ]
        known = {}
        for link in self._kingdee_receive_notice_links():
            key = self._kingdee_po_source_key(
                link.get("source_master_id"), link.get("source_number"))
            if key and key not in known:
                known[key] = dict(link)
        legacy_links = [
            link for link in self._kingdee_receive_notice_links()
            if not self._kingdee_po_source_key(
                link.get("source_master_id"), link.get("source_number"))
        ]
        if legacy_links:
            if not multi:
                known.setdefault(group_keys[0], dict(legacy_links[0]))
            else:
                header_key = self._kingdee_po_source_key(
                    order.kingdee_master_id, order.kingdee_number)
                fallback_key = header_key if header_key in group_keys \
                    else group_keys[0]
                known.setdefault(fallback_key, dict(legacy_links[0]))

        def _ordered_links():
            ordered = []
            seen = set()
            for key in group_keys:
                link = known.get(key)
                if link is not None and key not in seen:
                    ordered.append(link)
                    seen.add(key)
            for key, link in known.items():
                if key not in seen:
                    ordered.append(link)
                    seen.add(key)
            return ordered

        number = ""
        master_id = ""
        created = False
        try:
            for group in groups:
                key = self._kingdee_po_source_key(
                    group["master_id"], group["number"])
                link = known.get(key)
                number = str(link.get("number") or "").strip() if link else ""
                master_id = str(link.get("master_id") or "").strip() if link else ""
                if link is not None and not self._kingdee_po_source_key(
                        link.get("source_master_id"), link.get("source_number")):
                    link["source_master_id"] = group["master_id"]
                    link["source_number"] = group["number"]
                converted = not (number or master_id)
                if converted:
                    pushed = self._kingdee_push_down_receive_bill(
                        client, order, group["targets"],
                        group["master_id"], group["number"])
                    number = pushed["BillNo"]
                    master_id = pushed["Id"]
                    link = {
                        "source_master_id": group["master_id"],
                        "source_number": group["number"],
                        "number": number,
                        "master_id": master_id,
                        "quantity": sum(group["targets"].values()),
                        "state": "saved",
                    }
                    known[key] = link
                    created = True
                    if not multi:
                        converted_values = {
                            "kingdee_number": number,
                            "kingdee_master_id": master_id,
                            "kingdee_sync_state": "saved",
                            "kingdee_sync_message": _(
                                "Converted from the purchase order: %(number)s.",
                            ) % {"number": number},
                        }
                        if self._kingdee_can_take_number_as_name(number):
                            converted_values["name"] = number
                        self.with_context(
                            sn_kingdee_syncing=True,
                            sn_kingdee_skip_numbering=True,
                        ).write(converted_values)
                data = self._kingdee_apply_receive_bill(
                    client, map_row, number, master_id, group["targets"],
                    entries_by_id)
                if map_row.auto_audit:
                    status = str(data.get("DocumentStatus") or "").strip()
                    if status != "C":
                        self._kingdee_submit_audit(client, map_row, number)
                        data = self._kingdee_view_receive_bill(
                            client, master_id, number)
                if self._kd_approver_is_required():
                    self._kingdee_ensure_approver(
                        client, map_row.form_id, master_id, number)
                    data = self._kingdee_view_receive_bill(
                        client, master_id, number)
                status = str(data.get("DocumentStatus") or "").strip()
                link.update({
                    "number": str(data.get("BillNo") or number).strip(),
                    "master_id": str(data.get("Id") or master_id).strip(),
                    "quantity": sum(group["targets"].values()),
                    "state": {
                        "C": "audited", "B": "submitted",
                    }.get(status, "saved"),
                    "document_status": status,
                })
                known[key] = link
            ordered_links = _ordered_links()
            states = {link.get("state") for link in ordered_links}
            if len(states) == 1 and "audited" in states:
                state = "audited"
            elif states and states <= {"audited", "submitted"}:
                state = "submitted"
            else:
                state = "saved"
            primary = ordered_links[0] if ordered_links else {}
            numbers = [
                str(link.get("number") or "").strip()
                for link in ordered_links
                if str(link.get("number") or "").strip()
            ]
            statuses = [
                str(link.get("document_status") or "").strip()
                for link in ordered_links
                if str(link.get("document_status") or "").strip()
            ]
            now = fields.Datetime.now()
            values = {
                "kingdee_number": primary.get("number") or number,
                "kingdee_master_id": str(
                    primary.get("master_id") or master_id),
                "kingdee_sync_state": state,
                "kingdee_pushed_at": now,
                "kingdee_last_sync_at": now,
                "kingdee_verified_at": now,
                "kingdee_pushed_qty": sum(targets.values()),
                "kingdee_push_attempts": 0,
                "kingdee_next_retry_at": False,
                "kingdee_sync_message": _(
                    "Read back from Kingdee: %(number)s, status %(status)s.",
                ) % {
                    "number": ", ".join(numbers),
                    "status": ", ".join(statuses),
                },
            }
            if multi:
                values["kingdee_receive_links"] = ordered_links
                if numbers and self._kingdee_can_take_number_as_name(numbers[0]):
                    values["name"] = numbers[0]
            self.with_context(
                sn_kingdee_syncing=True, sn_kingdee_skip_numbering=True,
            ).write(values)
            self._kingdee_post_message(_(
                "Pushed to Kingdee: %(number)s (%(state)s).",
            ) % {
                "number": ", ".join(numbers) or values["kingdee_number"],
                "state": self._kingdee_state_label(values["kingdee_sync_state"]),
            })
            return values
        except Exception as err:
            ordered_links = _ordered_links()
            if multi:
                if ordered_links:
                    err.kingdee_receive_links = [
                        dict(link) for link in ordered_links]
                    first = ordered_links[0]
                    if first.get("number") and first.get("master_id"):
                        err.kingdee_notice_number = first["number"]
                        err.kingdee_master_id = str(first["master_id"])
            elif created and number and master_id:
                err.kingdee_notice_number = number
                err.kingdee_master_id = master_id
            raise

    # ---- purchase receipt (storage transfer of a reception) ---------------
    def _kingdee_reception_receipt_pickings(self):
        """All receipt transfers upstream of this storage transfer."""
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if not warehouse or not warehouse.in_type_id:
            return self.env["stock.picking"]
        visited = self.env["stock.move"]
        pending = self.move_ids
        receipts = self.env["stock.picking"]
        while pending:
            origins = pending.move_orig_ids - visited
            if not origins:
                break
            visited |= origins
            receipts |= origins.picking_id.filtered(
                lambda picking: picking.picking_type_id == warehouse.in_type_id)
            pending = origins
        return receipts.sorted("id")

    def _kingdee_reception_receipt_picking(self):
        """First receipt transfer the storage transfer belongs to."""
        return self._kingdee_reception_receipt_pickings()[:1]

    def _kingdee_stock_in_rows_by_receipt(self, receipts):
        """Done rows of the storage transfer attributed to each receipt.

        A storage transfer can merge the quality output of several receipts.
        Each receipt's done quantities are distributed over the storage picking
        quantities per material, scaled when part of the receipt was not stored.
        """
        self.ensure_one()
        receipts = receipts.sorted("id")
        receipt_rows = {
            receipt.id: receipt._kingdee_move_lines() for receipt in receipts
        }
        storage_qty = {}
        for row in self._kingdee_move_lines():
            material = self._kd_product_number(row["product"])
            storage_qty[material] = storage_qty.get(material, 0.0) + row["quantity"]
        rows_by_material = {}
        for receipt in receipts:
            for row in receipt_rows.get(receipt.id, []):
                material = self._kd_product_number(row["product"])
                rows_by_material.setdefault(material, []).append(
                    (receipt.id, dict(row)))
        unmatched = [
            material for material, quantity in storage_qty.items()
            if quantity > QTY_EPSILON and material not in rows_by_material
        ]
        if unmatched:
            raise UserError(_(
                "%(document)s stores materials no upstream receipt holds: %(materials)s.",
            ) % {
                "document": self.display_name,
                "materials": ", ".join(unmatched),
            })
        result = {receipt.id: [] for receipt in receipts}
        for material, entries in rows_by_material.items():
            target_total = storage_qty.get(material, 0.0)
            if target_total <= QTY_EPSILON:
                continue
            source_total = sum(item["quantity"] for _rid, item in entries)
            if target_total > source_total + QTY_EPSILON:
                raise UserError(_(
                    "%(document)s stores %(qty)s %(material)s but its upstream "
                    "receipts hold only %(received)s.",
                ) % {
                    "document": self.display_name,
                    "qty": target_total,
                    "material": material,
                    "received": source_total,
                })
            scale = target_total / source_total if source_total else 0.0
            allocated = 0.0
            last = None
            for receipt_id, item in entries:
                quantity = round(item["quantity"] * scale, 6)
                if quantity <= QTY_EPSILON:
                    continue
                new_row = dict(item)
                new_row["quantity"] = quantity
                result[receipt_id].append(new_row)
                allocated += quantity
                last = (receipt_id, new_row)
            if last and abs(target_total - allocated) > QTY_EPSILON:
                last[1]["quantity"] = round(
                    last[1]["quantity"] + target_total - allocated, 6)
        return result

    def _kingdee_find_existing_stock_in(self, client, receive_number, targets):
        """Purchase receipt the account already converted from these entries.

        An operator may have created the purchase receipt in Kingdee before the
        storage transfer was pushed. Converting again is refused by the account
        (the receive entry has no open stock-in quantity left), so the existing
        receipt is adopted when its source links cover every receive entry this
        transfer stores.
        """
        self.ensure_one()
        receive_number = (receive_number or "").strip()
        required = {
            str(target["receive_entry_id"]) for target in targets
            if target.get("receive_entry_id")
        }
        if not receive_number or not required:
            return {}
        escaped = receive_number.replace("'", "''")
        rows = list(client.iter_bill_query(
            "STK_InStock", "FID,FBillNo,FDocumentStatus,FSrcBillNo",
            filter_string="FSrcBillNo = '%s'" % escaped, page_size=50))
        best = None
        for row in rows:
            master_id = str(row.get("FID") or "").strip()
            number = str(row.get("FBillNo") or "").strip()
            if not master_id or not number:
                continue
            taken = self.search([
                ("id", "!=", self.id),
                ("kingdee_master_id", "=", master_id),
            ])
            same_kind = False
            for other in taken:
                try:
                    if other._kingdee_bill_kind() == self._kingdee_bill_kind():
                        same_kind = True
                        break
                except Exception:  # noqa: BLE001 - unrelated kind, ignore
                    continue
            if same_kind:
                continue
            try:
                data = self._kingdee_view_stock_in(client, master_id, number)
            except UserError:
                continue
            sources = set()
            for entry in self._kingdee_stock_in_entries(data):
                for link in entry.get("FInStockEntry_Link") or []:
                    if not isinstance(link, dict):
                        continue
                    source_id = link.get("SId")
                    if source_id not in (None, "", 0):
                        sources.add(str(source_id))
            if not required.issubset(sources):
                continue
            extra = len(sources - required)
            if best is None or extra < best["extra"]:
                best = {"data": data, "master_id": master_id,
                        "number": number, "extra": extra}
        return best or {}

    def _kingdee_view_stock_in(self, client, master_id, number):
        if master_id:
            data = client.get_response_data(client.view(
                "STK_InStock", record_id=str(master_id), res_record=self))
        else:
            data = client.get_response_data(client.view(
                "STK_InStock", number=number, res_record=self))
        if not data.get("Id") or not data.get("BillNo"):
            raise UserError(_(
                "Kingdee did not return the purchase receipt %s.",) % number)
        if data.get("CancelStatus") == "B":
            raise UserError(_(
                "The Kingdee purchase receipt %s is voided.",) % number)
        return data

    def _kingdee_stock_in_entries(self, data):
        entries = data.get("InStockEntry") or data.get("FInStockEntry") or []
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_resolve_stock_in_lot(self, client, material, warehouse,
                                      status, odoo_lot, cache):
        """Kingdee batch holding the material, not the long Odoo lot name."""
        if not material:
            return ""
        key = (material, warehouse, status, odoo_lot)
        if key in cache:
            return cache[key]
        resolved = ""
        if client is not None and warehouse:
            rows = list(client.iter_bill_query(
                INVENTORY_FORM_ID, INVENTORY_QUERY_FIELDS,
                filter_string=(
                    "FMaterialId.FNumber = '%s' AND FStockId.FNumber = '%s'"
                ) % (
                    material.replace("'", "''"),
                    warehouse.replace("'", "''"),
                ),
                page_size=200))
            by_status = {}
            any_status = {}
            for row in rows:
                lot = str(row.get("FLot.FNumber") or "").strip()
                try:
                    quantity = float(row.get("FBaseQty") or 0.0)
                except (TypeError, ValueError):
                    quantity = 0.0
                if not lot or quantity <= 0:
                    continue
                row_status = str(row.get("FStockStatusId.FNumber") or "").strip()
                any_status[lot] = any_status.get(lot, 0.0) + quantity
                if not status or row_status == status:
                    by_status[lot] = by_status.get(lot, 0.0) + quantity
            candidates = by_status or any_status
            if candidates:
                if odoo_lot and odoo_lot in candidates:
                    resolved = odoo_lot
                elif len(candidates) == 1:
                    resolved = next(iter(candidates))
                else:
                    resolved = sorted(
                        candidates.items(), key=lambda item: (-item[1], item[0])
                    )[0][0]
        if not resolved and client is not None:
            rows = list(client.iter_bill_query(
                BATCH_FORM_ID, BATCH_QUERY_FIELDS,
                filter_string="FMaterialID.FNumber = '%s'"
                % material.replace("'", "''"),
                page_size=200))
            numbers = sorted({
                str(row.get("FNumber") or "").strip()
                for row in rows if row.get("FNumber")
            })
            if len(numbers) == 1:
                resolved = numbers[0]
            elif odoo_lot and odoo_lot in numbers:
                resolved = odoo_lot
            elif "1" in numbers:
                resolved = "1"
            elif numbers:
                resolved = numbers[0]
            else:
                resolved = self._kingdee_create_default_batch(
                    client, material)
        cache[key] = resolved
        return resolved

    def _kingdee_create_default_batch(self, client, material, number="1"):
        """Create the placeholder Kingdee batch of a batch-managed material.

        A material first received from Odoo has no batch master in the account.
        Kingdee requires a batch on the receive entry before it converts it into
        a purchase receipt; when the material has no batch yet, the account's
        usual placeholder batch ``1`` is created so the conversion can proceed.
        """
        if not material:
            return ""
        existing = list(client.iter_bill_query(
            BATCH_FORM_ID, BATCH_QUERY_FIELDS,
            filter_string=(
                "FMaterialID.FNumber = '%s' AND FNumber = '%s'"
            ) % (
                material.replace("'", "''"),
                number.replace("'", "''"),
            ),
            page_size=2))
        for row in existing:
            if str(row.get("FNumber") or "").strip() == number:
                return number
        org = self._kd_org("create")
        if not org:
            raise UserError(_(
                "Cannot create the Kingdee batch %(batch)s of %(material)s: "
                "the account has no create organization.",
            ) % {"batch": number, "material": material})
        model = {
            "FNumber": number,
            "FName": number,
            "FMaterialID": self._kd_ref(material),
            "FCreateOrgId": self._kd_ref(org),
            "FUseOrgId": self._kd_ref(org),
            "FBizType": "1",
            "FLotStatus": "1",
        }
        try:
            client.save(BATCH_FORM_ID, model, res_record=self)
        except UserError:
            rows = list(client.iter_bill_query(
                BATCH_FORM_ID, BATCH_QUERY_FIELDS,
                filter_string=(
                    "FMaterialID.FNumber = '%s' AND FNumber = '%s'"
                ) % (
                    material.replace("'", "''"),
                    number.replace("'", "''"),
                ),
                page_size=2))
            if any(str(row.get("FNumber") or "").strip() == number
                   for row in rows):
                return number
            raise
        return number

    def _kingdee_receive_entry_update_row(self, entry, lot="",
                                          qualified_qty=0.0,
                                          stock_location_value=None):
        """Full receive entry row preserved while changing batch or quantity."""
        original_qty = self._kd_float(
            entry.get("ActReceiveQty"), entry.get("MustQty"))
        row = {
            "FEntryID": entry.get("Id"),
            "FActReceiveQty": original_qty,
            "FActlandQty": self._kd_float(
                entry.get("ActlandQty"), original_qty),
            "FMustQty": self._kd_float(entry.get("MustQty"), original_qty),
            "FPriceUnitQty": self._kd_float(
                entry.get("PriceUnitQty"), original_qty),
            "FBaseUnitQty": self._kd_float(
                entry.get("BaseUnitQty"), original_qty),
            "FStockQty": self._kd_float(entry.get("StockQty"), original_qty),
            "FStockBaseQty": self._kd_float(
                entry.get("StockBaseQty"), original_qty),
            "FPrice": self._kd_float(entry.get("Price")),
            "FTaxPrice": self._kd_float(entry.get("TaxPrice")),
            "FEntryTaxRate": self._kd_float(entry.get("TaxRate")),
        }
        for save_key, view_key in (
                ("FUnitId", "UnitId"),
                ("FPriceUnitId", "PriceUnitId"),
                ("FStockUnitID", "StockUnitID"),
                ("FBaseUnitId", "BaseUnitId")):
            number = self._kd_ref_number(entry.get(view_key))
            if number:
                row[save_key] = self._kd_ref(number)
        owner_type = entry.get("OwnerTypeId") or ""
        owner_id = self._kd_ref_number(entry.get("OwnerId"))
        keeper_type = entry.get("KeeperTypeId") or ""
        keeper_id = self._kd_ref_number(entry.get("KeeperId"))
        if owner_type:
            row["FOwnerTypeId"] = owner_type
        if owner_id:
            row["FOwnerId"] = self._kd_ref(owner_id)
        if keeper_type:
            row["FKeeperTypeId"] = keeper_type
        if keeper_id:
            row["FKeeperId"] = self._kd_ref(keeper_id)
        stock = self._kd_ref_number(entry.get("StockID"))
        if not stock:
            stock = self._kd_stock_number(self.location_dest_id)
        if stock:
            row["FStockID"] = self._kd_ref(stock)
            if stock_location_value:
                # A warehouse with bin management refuses the update without
                # its bin; the dynamic dimension fields follow the warehouse.
                row["FStockLocId"] = dict(stock_location_value)
        status = self._kd_ref_number(entry.get("StockStatusId"))
        if status:
            row["FStockStatusId"] = self._kd_ref(status)
        base_original = self._kd_float(
            entry.get("BaseUnitQty"), original_qty)
        for save_key, view_key in (
                ("FReceiveQty", "ReceiveQty"),
                ("FCheckQty", "CheckQty"),
                ("FReceiveBaseQty", "ReceiveBaseQty"),
                ("FCheckBaseQty", "CheckBaseQty"),
                ("FCheckJoinQty", "CheckJoinQty"),
                ("FCheckJoinBaseQty", "CheckJoinBaseQty")):
            if qualified_qty > 0 and save_key in (
                    "FReceiveQty", "FCheckQty", "FReceiveBaseQty",
                    "FCheckBaseQty"):
                if save_key in ("FReceiveBaseQty", "FCheckBaseQty"):
                    if original_qty:
                        value = round(
                            qualified_qty * base_original / original_qty, 6)
                    else:
                        value = qualified_qty
                else:
                    value = qualified_qty
            else:
                value = self._kd_float(entry.get(view_key))
            if value > 0:
                row[save_key] = value
        lot_number = (lot or "").strip() or self._kd_ref_number(
            entry.get("Lot"))
        if lot_number:
            row["FLot"] = self._kd_ref(lot_number)
        return row

    def _kingdee_prepare_stock_in_lots(self, client, map_row,
                                       receive_master_id, receive_number,
                                       targets, receive_data):
        """Qualify the receive entry and set its batch before stock-in.

        Kingdee requires the batch on the receive entry for a batch managed
        material, and a qualified quantity above the linked stock-in quantity
        for a material that needs incoming inspection.
        """
        grouped = {}
        for target in targets:
            entry_id = str(target["receive_entry_id"])
            item = grouped.setdefault(entry_id, {
                "entry": target["entry"],
                "lot": "",
                "qty": 0.0,
            })
            item["qty"] += target["quantity"]
            lot = (target.get("kingdee_lot") or "").strip()
            if lot and not item["lot"]:
                item["lot"] = lot
        updates = {}
        location_cache = {}
        for entry_id, item in grouped.items():
            entry = item["entry"]
            lot = item["lot"]
            current_lot = self._kd_ref_number(entry.get("Lot"))
            lot_changed = bool(lot) and current_lot != lot
            desired_qty = min(
                self._kd_float(entry.get("ActReceiveQty"), item["qty"]),
                item["qty"])
            current_receive = self._kd_float(entry.get("ReceiveQty"))
            current_check = self._kd_float(entry.get("CheckQty"))
            needs_qualified = desired_qty > 0 and (
                current_receive + QTY_EPSILON < desired_qty
                or current_check + QTY_EPSILON < desired_qty)
            entry_stock = self._kd_ref_number(entry.get("StockID"))
            target_stock = self._kd_stock_number(self.location_dest_id)
            needs_stock = bool(target_stock) and not entry_stock
            if not lot_changed and not needs_qualified and not needs_stock:
                continue
            stock_location_value = None
            if needs_stock and target_stock:
                stock_location_value = self._kingdee_fg_receipt_location(
                    client, target_stock, location_cache)
            updates[entry_id] = self._kingdee_receive_entry_update_row(
                entry,
                lot if lot_changed else (current_lot or lot),
                desired_qty if needs_qualified else 0.0,
                stock_location_value=stock_location_value)
        if not updates:
            return receive_data
        # The account accepts the quantity/batch/warehouse update on an audited
        # notice.  It refuses to un-audit a notice that already has a downstream
        # inspection or stock-in, so the save must not be preceded by UnAudit.
        client.save(
            "PUR_ReceiveBill",
            {"FID": receive_data.get("Id"),
             "FDetailEntity": list(updates.values())},
            res_record=self, IsDeleteEntry="False")
        data = client.get_response_data(client.view(
            "PUR_ReceiveBill", record_id=str(receive_master_id), res_record=self))
        if str(data.get("DocumentStatus") or "").strip() != "C":
            self._kingdee_submit_audit(
                client, map_row, receive_number, form_id="PUR_ReceiveBill")
            data = client.get_response_data(client.view(
                "PUR_ReceiveBill", record_id=str(receive_master_id), res_record=self))
        if not data.get("Id") or data.get("CancelStatus") == "B":
            raise UserError(_(
                "The Kingdee receive notice %s is missing or voided after "
                "setting its batches.",
            ) % receive_number)
        return data

    def _kingdee_stock_in_targets(self, receive_data, client=None, rows=None):
        """Desired purchase receipt lines, linked to receive notice entries.

        A row is split over the open entries of the same material, so one Odoo
        receipt line can cover several Kingdee receive notice entries.
        """
        self.ensure_one()
        entries = receive_data.get("PUR_ReceiveEntry") or []
        if not isinstance(entries, list):
            entries = []
        rows = list(rows) if rows is not None else self._kingdee_move_lines()
        if not rows:
            raise UserError(_(
                "%s has no completed quantities to push.",
            ) % self.display_name)
        entries_by_material = {}
        remaining = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            material = self._kd_ref_number(entry.get("MaterialID"))
            entries_by_material.setdefault(material, []).append(entry)
            act_qty = self._kd_float(
                entry.get("ActReceiveQty"), entry.get("MustQty"))
            open_qty = act_qty - self._kd_float(entry.get("InStockQty"))
            if open_qty <= QTY_EPSILON:
                open_qty = act_qty
            remaining[str(entry.get("Id"))] = open_qty
        targets = []
        cache = {}
        warehouse = self._kd_stock_number(self.location_dest_id)
        batch_managed = (
            self._kingdee_linked_issue_batch_flags(
                client, {self._kd_product_number(row["product"]) for row in rows})
            if client is not None else {})
        for row in rows:
            material = self._kd_product_number(row["product"])
            candidates = entries_by_material.get(material, [])
            if not candidates:
                raise UserError(_(
                    "%(document)s: the Kingdee receive notice has no line for "
                    "%(product)s.",
                ) % {
                    "document": self.display_name,
                    "product": row["product"].display_name,
                })
            qty_left = row["quantity"]
            if qty_left <= QTY_EPSILON:
                continue
            for entry in candidates:
                if qty_left <= QTY_EPSILON:
                    break
                entry_id = str(entry.get("Id"))
                available = remaining.get(entry_id, 0.0)
                if available <= QTY_EPSILON:
                    continue
                alloc_qty = min(qty_left, available)
                if alloc_qty <= QTY_EPSILON:
                    continue
                target_row = dict(row)
                target_row["quantity"] = alloc_qty
                existing_lot = self._kd_ref_number(entry.get("Lot"))
                status = self._kd_stock_status(row["lot"])
                if existing_lot:
                    kingdee_lot = existing_lot
                elif client is None or batch_managed.get(material):
                    kingdee_lot = self._kingdee_resolve_stock_in_lot(
                        client, material, warehouse, status,
                        self._kd_lot_number(row["lot"]), cache)
                else:
                    kingdee_lot = ""
                targets.append({
                    "row": target_row,
                    "entry": entry,
                    "receive_entry_id": entry_id,
                    "material": material,
                    "quantity": alloc_qty,
                    "kingdee_lot": kingdee_lot,
                })
                remaining[entry_id] = available - alloc_qty
                qty_left -= alloc_qty
            if qty_left > QTY_EPSILON:
                raise UserError(_(
                    "%(document)s asks %(qty)s %(product)s but the Kingdee "
                    "receive notice holds no open quantity for it.",
                ) % {
                    "document": self.display_name,
                    "qty": row["quantity"],
                    "product": row["product"].display_name,
                })
        return targets

    def _kingdee_push_down_stock_in(self, client, receive_master_id, targets):
        entry_ids = []
        for target in targets:
            if target["receive_entry_id"] not in entry_ids:
                entry_ids.append(target["receive_entry_id"])
        draft_conversion = False
        try:
            answer = client.push(
                "PUR_ReceiveBill", receive_master_id, entry_ids,
                "PUR_ReceiveBill-STK_InStock", "STK_InStock", self)
        except UserError as err:
            if "批号为空" not in str(err):
                raise
            # A source batch that never had a stock-in date is not carried over
            # as the stock batch of the converted receipt; convert as draft and
            # write the batch on the receipt entries before saving it.
            draft_conversion = True
            answer = client.push(
                "PUR_ReceiveBill", receive_master_id, entry_ids,
                "PUR_ReceiveBill-STK_InStock", "STK_InStock", self,
                draft_when_save_fail=True)
        result = client.get_result(answer)
        status = result.get("ResponseStatus")
        if not isinstance(status, dict):
            status = {}
        entities = status.get("SuccessEntitys") or []
        if not status.get("IsSuccess") or not entities:
            raise UserError(_(
                "Kingdee refused the conversion of the receive notice into a "
                "purchase receipt: %(message)s",
            ) % {
                "message": status.get("Message") or status.get("Errors")
                or _("no status"),
            })
        if len(entities) != 1 or not isinstance(entities[0], dict):
            raise UserError(_(
                "Kingdee returned %(count)s purchase receipts from the receive "
                "notice: the conversion must create one.",
            ) % {"count": len(entities)})
        entity = entities[0]
        target_id = str(entity.get("Id") or "").strip()
        number = str(entity.get("Number") or "").strip()
        if not target_id:
            raise UserError(_(
                "Kingdee converted the receive notice without returning the "
                "purchase receipt number and internal id.",
            ))
        if draft_conversion or not number:
            number = self._kingdee_fill_converted_stock_in_lots(
                client, target_id, targets)
        return {"Id": target_id, "BillNo": number}

    def _kingdee_fill_converted_stock_in_lots(self, client, master_id, targets):
        """Complete batches of a purchase receipt converted as a draft.

        Kingdee refuses the conversion when the source batch is not accepted as
        the stock batch of an entry (a batch that was never stocked in has no
        stock-in date, for example). Converting with ``IsDraftWhenSaveFail``
        returns the receipt with the source batch in ``ReceiveLot`` but an empty
        ``FLot``; writing the batch back and saving the draft numbers the
        receipt so the normal alignment can continue.
        """
        self.ensure_one()
        master_id = str(master_id or "").strip()
        data = client.get_response_data(client.view(
            "STK_InStock", record_id=master_id, res_record=self))
        if not data.get("Id"):
            raise UserError(_(
                "Kingdee did not return the purchase receipt %s.",
            ) % master_id)
        lots_by_entry = {}
        for target in targets:
            source_id = str(target.get("receive_entry_id") or "")
            entry = target.get("entry") or {}
            lot = (target.get("kingdee_lot") or "").strip() or self._kd_ref_number(
                entry.get("Lot"))
            if source_id and lot:
                lots_by_entry.setdefault(source_id, lot)
        rows = []
        for entry in self._kingdee_stock_in_entries(data):
            lot = ""
            for link in entry.get("FInStockEntry_Link") or []:
                if not isinstance(link, dict):
                    continue
                source_id = link.get("SId")
                if source_id not in (None, "", 0):
                    lot = lots_by_entry.get(str(source_id), "")
                    if lot:
                        break
            if not lot:
                lot = self._kd_ref_number(entry.get("ReceiveLot"))
            if not lot:
                continue
            quantity = self._kd_float(entry.get("RealQty"), entry.get("BaseUnitQty"))
            rows.append({
                "FEntryID": entry.get("Id"),
                "FRealQty": quantity,
                "FMustQty": self._kd_float(entry.get("MustQty"), quantity),
                "FPriceUnitQty": self._kd_float(
                    entry.get("PriceUnitQty"), quantity),
                "FBaseUnitQty": self._kd_float(
                    entry.get("BaseUnitQty"), quantity),
                "FLot": self._kd_ref(lot),
            })
        if rows:
            client.save(
                "STK_InStock",
                {"FID": int(master_id), "FInStockEntry": rows},
                res_record=self, IsDeleteEntry="False")
        data = client.get_response_data(client.view(
            "STK_InStock", record_id=master_id, res_record=self))
        number = str(data.get("BillNo") or "").strip()
        if not number:
            raise UserError(_(
                "Kingdee converted the receive notice without returning the "
                "purchase receipt number and internal id.",
            ))
        return number

    def _kingdee_new_stock_in_entry(self, base_entry, target, warehouse, lot,
                                    status, receive_number,
                                    stock_location_value=None):
        """Additional purchase receipt line for another batch of the same entry."""
        entry = {
            "FMaterialId": self._kd_ref(target["material"]),
            "FRealQty": target["quantity"],
            "FMustQty": target["quantity"],
            "FPriceUnitQty": target["quantity"],
            "FBaseUnitQty": target["quantity"],
        }
        stock = self._kd_ref_number(base_entry.get("StockId")) or warehouse
        if stock:
            entry["FStockId"] = self._kd_ref(stock)
        stock_loc_id = (
            base_entry.get("StockLocId_Id")
            or (base_entry.get("StockLocId") or {}).get("Id"))
        if stock_loc_id:
            if not stock_location_value:
                raise UserError(_(
                    "%(document)s: the Kingdee stock location %(location)s has no "
                    "configured bin dimensions.",
                ) % {"document": self.display_name, "location": stock_loc_id})
            # The warehouse is written before the bin: the account clears the
            # bin when the warehouse field is filled.
            entry["FStockLocId"] = dict(stock_location_value)
        status_number = status or self._kd_ref_number(
            base_entry.get("StockStatusId"))
        if status_number:
            entry["FStockStatusId"] = self._kd_ref(status_number)
        if lot:
            entry["FLot"] = self._kd_ref(lot)
        else:
            base_lot = self._kd_ref_number(base_entry.get("Lot"))
            if base_lot:
                entry["FLot"] = self._kd_ref(base_lot)
        for save_key, view_key in (
                ("FUnitID", "UnitID"),
                ("FBaseUnitID", "BaseUnitID"),
                ("FPriceUnitID", "PriceUnitID"),
                ("FRemainInStockUnitId", "RemainInStockUnitId")):
            number = self._kd_ref_number(base_entry.get(view_key))
            if number:
                entry[save_key] = self._kd_ref(number)
        account = self._kd_account()
        owner_type = (
            base_entry.get("OWNERTYPEID") or self._kd_owner_type(account))
        owner_id = (
            self._kd_ref_number(base_entry.get("OWNERID"))
            or self._kd_org("create"))
        keeper_type = (
            base_entry.get("KeeperTypeID")
            or self._kd_owner_type(account, keeper=True))
        keeper_id = (
            self._kd_ref_number(base_entry.get("KeeperID"))
            or self._kd_org("create"))
        if owner_type:
            entry["FOwnerTypeId"] = owner_type
        if owner_id:
            entry["FOwnerId"] = self._kd_ref(owner_id)
        if keeper_type:
            entry["FKeeperTypeId"] = keeper_type
        if keeper_id:
            entry["FKeeperId"] = self._kd_ref(keeper_id)
        if base_entry.get("Price") is not None:
            entry["FPrice"] = self._kd_float(base_entry.get("Price"))
        if base_entry.get("TaxPrice") is not None:
            entry["FTaxPrice"] = self._kd_float(base_entry.get("TaxPrice"))
        if base_entry.get("TaxRate") is not None:
            entry["FEntryTaxRate"] = self._kd_float(base_entry.get("TaxRate"))
        entry["FSRCBILLTYPEID"] = "PUR_ReceiveBill"
        if receive_number:
            entry["FSRCBillNo"] = receive_number
        if base_entry.get("POORDERENTRYID") not in (None, "", 0):
            entry["FPOORDERENTRYID"] = base_entry.get("POORDERENTRYID")
        note = target["row"].get("note") or ""
        if note:
            entry["FNote"] = note
        return entry

    def _kingdee_verify_stock_in_entries(self, entries, targets, number):
        if len(entries) != len(targets):
            raise UserError(_(
                "The Kingdee purchase receipt %(number)s holds %(read)s lines "
                "instead of %(expected)s.",
            ) % {
                "number": number,
                "read": len(entries),
                "expected": len(targets),
            })
        expected = {}
        for target in targets:
            key = (
                target["material"],
                target["kingdee_lot"] if "kingdee_lot" in target
                else self._kd_lot_number(target["row"]["lot"]),
            )
            expected[key] = expected.get(key, 0.0) + target["quantity"]
        actual = {}
        for entry in entries:
            material = self._kd_ref_number(entry.get("MaterialId"))
            lot = (
                self._kd_ref_number(entry.get("Lot"))
                or str(entry.get("Lot_Text") or "").strip())
            key = (material, lot)
            actual[key] = actual.get(key, 0.0) + self._kd_float(
                entry.get("RealQty"))
        if set(expected) != set(actual) or any(
                abs(expected[key] - actual[key]) > 1e-4 for key in expected):
            raise UserError(_(
                "The Kingdee purchase receipt %(number)s quantities, materials or "
                "batches do not match the storage transfer.",
            ) % {"number": number})

    def _kingdee_apply_stock_in(self, client, map_row, number, master_id,
                                targets, receive_number, approver_ref=None,
                                adopted=False):
        """Align the converted purchase receipt with the storage transfer."""
        self.ensure_one()
        data = self._kingdee_view_stock_in(client, master_id, number)
        entries = self._kingdee_stock_in_entries(data)
        if adopted:
            # A purchase receipt already entered in the account is adopted as
            # it is when its lines already carry the transfer's quantities and
            # batches; do not rewrite its creator or audit state here.
            self._kingdee_verify_stock_in_entries(entries, targets, number)
            return data
        flex_ids = set()
        for entry in entries:
            flex = (
                entry.get("StockLocId_Id")
                or (entry.get("StockLocId") or {}).get("Id"))
            if flex and str(flex).strip().isdigit():
                flex_ids.add(int(flex))
        flex_refs = self._kingdee_stock_location_refs(
            client, sorted(flex_ids)) if flex_ids else {}
        groups = {}
        for target in targets:
            groups.setdefault(target["receive_entry_id"], []).append(target)
        existing_by_source = {}
        unlinked = []
        for entry in entries:
            source = ""
            for link in entry.get("FInStockEntry_Link") or []:
                if isinstance(link, dict) and link.get("SId") not in (None, "", 0):
                    source = str(link.get("SId"))
                    break
            if not source:
                unlinked.append(entry)
                continue
            existing_by_source.setdefault(source, []).append(entry)
        for entry in unlinked:
            material = self._kd_ref_number(entry.get("MaterialId"))
            candidates = [
                source for source, items in groups.items()
                if not existing_by_source.get(source)
                and any(target["material"] == material for target in items)
            ]
            if candidates:
                existing_by_source.setdefault(candidates[0], []).append(entry)
            else:
                existing_by_source.setdefault("__extra__", []).append(entry)
        warehouse = self._kd_stock_number(self.location_dest_id)
        save_entries = []
        needs_save = len(entries) != len(targets)
        for source, items in groups.items():
            existing = existing_by_source.get(source, [])
            if not existing:
                raise UserError(_(
                    "%(document)s: the Kingdee purchase receipt %(number)s has no "
                    "line linked to receive notice entry %(entry)s.",
                ) % {
                    "document": self.display_name,
                    "number": number,
                    "entry": source,
                })
            base_entry = existing[0]
            for index, target in enumerate(items):
                row = target["row"]
                quantity = target["quantity"]
                lot = (
                    target["kingdee_lot"] if "kingdee_lot" in target
                    else self._kd_lot_number(row["lot"]))
                status = self._kd_stock_status(row["lot"])
                if index < len(existing):
                    entry = existing[index]
                    values = {
                        "FEntryID": entry.get("Id"),
                        "FRealQty": quantity,
                        "FMustQty": quantity,
                        "FPriceUnitQty": quantity,
                        "FBaseUnitQty": quantity,
                    }
                    stock_location_value = None
                    stock_loc_id = (
                        entry.get("StockLocId_Id")
                        or (entry.get("StockLocId") or {}).get("Id"))
                    if stock_loc_id:
                        parts = flex_refs.get(int(stock_loc_id))
                        if not parts:
                            raise UserError(_(
                                "%(document)s: the Kingdee stock location "
                                "%(location)s of the purchase receipt %(number)s "
                                "has no bin dimensions.",
                            ) % {
                                "document": self.display_name,
                                "location": stock_loc_id,
                                "number": number,
                            })
                        stock_location_value = self._kingdee_stock_location_value(
                            "FStockLocId", parts)
                    if entry.get("Price") is not None:
                        values["FPrice"] = self._kd_float(entry.get("Price"))
                    if entry.get("TaxPrice") is not None:
                        values["FTaxPrice"] = self._kd_float(
                            entry.get("TaxPrice"))
                    if entry.get("TaxRate") is not None:
                        values["FEntryTaxRate"] = self._kd_float(
                            entry.get("TaxRate"))
                    # Do not resend FMaterialId on an existing entry: Kingdee
                    # re-resolves the line and clears its quantities and bin.
                    for save_key, view_key in (
                            ("FUnitID", "UnitID"),
                            ("FBaseUnitID", "BaseUnitID"),
                            ("FPriceUnitID", "PriceUnitID"),
                            ("FRemainInStockUnitId", "RemainInStockUnitId")):
                        unit_number = self._kd_ref_number(entry.get(view_key))
                        if unit_number:
                            values[save_key] = self._kd_ref(unit_number)
                    account = self._kd_account()
                    owner_type = (
                        entry.get("OWNERTYPEID")
                        or self._kd_owner_type(account))
                    owner_id = (
                        self._kd_ref_number(entry.get("OWNERID"))
                        or self._kd_org("create"))
                    keeper_type = (
                        entry.get("KeeperTypeID")
                        or self._kd_owner_type(account, keeper=True))
                    keeper_id = (
                        self._kd_ref_number(entry.get("KeeperID"))
                        or self._kd_org("create"))
                    if owner_type:
                        values["FOwnerTypeId"] = owner_type
                    if owner_id:
                        values["FOwnerId"] = self._kd_ref(owner_id)
                    if keeper_type:
                        values["FKeeperTypeId"] = keeper_type
                    if keeper_id:
                        values["FKeeperId"] = self._kd_ref(keeper_id)
                    if lot:
                        values["FLot"] = self._kd_ref(lot)
                    current_stock = self._kd_ref_number(
                        entry.get("StockId"))
                    stock = current_stock or warehouse
                    # Resending the unchanged warehouse triggers the account's
                    # warehouse change rule, which clears the bin.
                    if stock and stock != current_stock:
                        values["FStockId"] = self._kd_ref(stock)
                    if stock_location_value:
                        # The bin must follow the warehouse in the Save row.
                        values["FStockLocId"] = stock_location_value
                    if status:
                        values["FStockStatusId"] = self._kd_ref(status)
                    current_qty = self._kd_float(entry.get("RealQty"))
                    current_lot = (
                        self._kd_ref_number(entry.get("Lot"))
                        or str(entry.get("Lot_Text") or "").strip())
                    current_status = self._kd_ref_number(
                        entry.get("StockStatusId"))
                    if (abs(current_qty - quantity) > QTY_EPSILON
                            or (lot and current_lot != lot)
                            or (stock and current_stock != stock)
                            or (status and current_status != status)):
                        needs_save = True
                else:
                    base_loc_id = (
                        base_entry.get("StockLocId_Id")
                        or (base_entry.get("StockLocId") or {}).get("Id"))
                    base_location_value = None
                    if base_loc_id:
                        parts = flex_refs.get(int(base_loc_id))
                        if parts:
                            base_location_value = self._kingdee_stock_location_value(
                                "FStockLocId", parts)
                    values = self._kingdee_new_stock_in_entry(
                        base_entry, target, warehouse, lot, status,
                        receive_number,
                        stock_location_value=base_location_value)
                    needs_save = True
                save_entries.append(values)
        status = str(data.get("DocumentStatus") or "").strip()
        if status in ("B", "C") and not needs_save:
            # The account copy already carries this transfer's lines, batches
            # and warehouse: keep it (the approver is corrected after audit).
            return data
        creator_ref = self._kd_creator_ref()
        creator_mismatch = bool(creator_ref) and (
            self._kingdee_document_creator_id(data)
            != str(creator_ref.get("FUserId") or "").strip())
        if creator_mismatch:
            needs_save = True
        approver_ref = approver_ref or self._kd_approver_ref()
        approver_mismatch = bool(approver_ref) and (
            self._kingdee_document_approver_id(data)
            != str(approver_ref.get("FUserId") or "").strip())
        if approver_mismatch:
            needs_save = True
        if needs_save:
            status = str(data.get("DocumentStatus") or "").strip()
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", map_row.form_id, numbers=[number], res_record=self)
            header = {"FID": data.get("Id"), "FInStockEntry": [
                self._kingdee_location_after_warehouse(row)
                for row in save_entries
            ]}
            if creator_mismatch:
                header["FCreatorId"] = creator_ref
            if approver_mismatch:
                header["FApproverId"] = approver_ref
            client.save(
                map_row.form_id, header, res_record=self, IsDeleteEntry="False")
            if len(entries) != len(targets):
                client.save(
                    map_row.form_id, header, res_record=self, IsDeleteEntry="True")
            data = self._kingdee_view_stock_in(client, master_id, number)
            entries = self._kingdee_stock_in_entries(data)
        self._kingdee_verify_stock_in_entries(entries, targets, number)
        self._kingdee_check_creator_applied(data, creator_ref, number)
        self._kingdee_check_approver_applied(data, approver_ref, number)
        return data

    def _kingdee_receive_notice_data(self, client, receipt, notice=None):
        """Kingdee receive notice of one upstream Odoo receipt."""
        self.ensure_one()
        if notice:
            receive_master_id = str(notice.get("master_id") or "").strip()
            receive_number = str(notice.get("number") or "").strip()
        else:
            receive_master_id = (receipt.kingdee_master_id or "").strip()
            receive_number = (receipt.kingdee_number or "").strip()
        if not receive_master_id:
            if receive_number:
                rows = client.query_rows(
                    client.bill_query(
                        "PUR_ReceiveBill", "FID,FBillNo",
                        filter_string="FBillNo = '%s'"
                        % receive_number.replace("'", "''"), limit=1),
                    "FID,FBillNo")
                if rows:
                    receive_master_id = str(rows[0].get("FID") or "")
            if not receive_master_id:
                raise UserError(_(
                    "The receipt %(receipt)s is not in Kingdee yet: push it before "
                    "the storage transfer %(document)s.",
                ) % {
                    "receipt": receipt.display_name,
                    "document": self.display_name,
                })
        receive_data = client.get_response_data(client.view(
            "PUR_ReceiveBill", record_id=receive_master_id, res_record=self))
        if not receive_data.get("Id") or not receive_data.get("BillNo"):
            raise UserError(_(
                "Kingdee did not return the receive notice %s.",
            ) % (receive_number or receive_master_id))
        if receive_data.get("CancelStatus") == "B":
            raise UserError(_(
                "The Kingdee receive notice %s is voided.",
            ) % (receive_data.get("BillNo") or receive_number))
        receive_number = (
            receive_data.get("BillNo") or receive_number).strip()
        return receive_master_id, receive_number, receive_data

    def _kingdee_push_stock_in_receipt(self, client, map_row, receipt, rows,
                                       known=None, notice=None):
        """Convert one receive notice into its purchase receipt and align it."""
        self.ensure_one()
        known = known or {}
        receive_master_id, receive_number, receive_data = (
            self._kingdee_receive_notice_data(client, receipt, notice=notice))
        targets = self._kingdee_stock_in_targets(
            receive_data, client, rows=rows)
        number = str(known.get("stock_in_number") or "").strip()
        master_id = str(known.get("stock_in_master_id") or "").strip()
        if number or master_id:
            try:
                self._kingdee_view_stock_in(client, master_id, number)
            except Exception:  # noqa: BLE001 - a stale link is converted again
                number = ""
                master_id = ""
        converted = not (number or master_id)
        quantity = sum(target["quantity"] for target in targets)
        link = {
            "receipt_id": receipt.id,
            "receipt_name": receipt.name,
            "receipt_kingdee_number": receive_number,
            "receipt_kingdee_master_id": str(receive_master_id),
            "stock_in_number": number or False,
            "stock_in_master_id": master_id or False,
            "quantity": quantity,
            "state": "error",
        }
        try:
            adopted = False
            if converted:
                existing = self._kingdee_find_existing_stock_in(
                    client, receive_number, targets)
                if existing:
                    master_id = existing["master_id"]
                    number = existing["number"]
                    adopted = True
                    link.update({
                        "stock_in_number": number,
                        "stock_in_master_id": master_id,
                        "state": "saved",
                    })
                else:
                    by_entry = {}
                    for target in targets:
                        by_entry.setdefault(
                            target["receive_entry_id"], []).append(target)
                    for entry_id, items in by_entry.items():
                        entry = items[0]["entry"]
                        open_qty = (
                            self._kd_float(entry.get("ActReceiveQty"))
                            - self._kd_float(entry.get("InStockQty")))
                        if open_qty <= QTY_EPSILON:
                            open_qty = self._kd_float(entry.get("ActReceiveQty"))
                        total = sum(item["quantity"] for item in items)
                        if total > open_qty + QTY_EPSILON:
                            raise UserError(_(
                                "%(document)s asks %(qty)s but the Kingdee receive "
                                "notice %(number)s holds only %(open)s open for "
                                "stock-in.",
                            ) % {
                                "document": self.display_name,
                                "qty": total,
                                "number": receive_number,
                                "open": open_qty,
                            })
                    receive_data = self._kingdee_prepare_stock_in_lots(
                        client, map_row, receive_master_id, receive_number,
                        targets, receive_data)
                    pushed = self._kingdee_push_down_stock_in(
                        client, receive_master_id, targets)
                    master_id = pushed["Id"]
                    number = pushed["BillNo"]
                    link.update({
                        "stock_in_number": number,
                        "stock_in_master_id": master_id,
                        "state": "saved",
                    })
            data = self._kingdee_apply_stock_in(
                client, map_row, number, master_id, targets, receive_number,
                approver_ref=receipt._kd_approver_ref(), adopted=adopted)
            if map_row.auto_audit:
                status = str(data.get("DocumentStatus") or "").strip()
                if status != "C":
                    self._kingdee_submit_audit(client, map_row, number)
                    data = self._kingdee_view_stock_in(
                        client, master_id, number)
            if receipt._kd_approver_is_required():
                self._kingdee_ensure_approver(
                    client, map_row.form_id, master_id, number,
                    approver_ref=receipt._kd_approver_ref())
                data = self._kingdee_view_stock_in(client, master_id, number)
            status = str(data.get("DocumentStatus") or "").strip()
            link.update({
                "stock_in_number": data.get("BillNo") or number,
                "stock_in_master_id": str(data.get("Id") or master_id),
                "quantity": quantity,
                "state": {"C": "audited", "B": "submitted"}.get(
                    status, "saved"),
                "document_status": status,
            })
            return link
        except Exception as err:
            err.kingdee_stock_in_link = link
            raise

    def _kingdee_push_receipt_split(self, client, map_row, receipts):
        """Push a merged storage transfer once per upstream receipt."""
        self.ensure_one()
        rows_by_receipt = self._kingdee_stock_in_rows_by_receipt(receipts)
        known = {}
        stored_links = self.kingdee_split_links
        if isinstance(stored_links, list):
            for item in stored_links:
                if not isinstance(item, dict):
                    continue
                try:
                    receipt_id = int(item.get("receipt_id"))
                except (TypeError, ValueError):
                    continue
                notice_id = str(
                    item.get("receipt_kingdee_master_id") or "").strip()
                known[(receipt_id, notice_id)] = item
        stored_by_id = dict(known)
        pushed = []
        for receipt in receipts:
            rows = rows_by_receipt.get(receipt.id) or []
            if not rows:
                continue
            refs = receipt._kingdee_receive_notice_refs(client)
            if not refs:
                self._kingdee_receive_notice_data(client, receipt)
            notice_payloads = []
            for master_id, number in refs:
                resolved_id, resolved_number, notice_data = (
                    self._kingdee_receive_notice_data(
                        client, receipt,
                        notice={"master_id": master_id, "number": number}))
                materials = {}
                for entry in notice_data.get("PUR_ReceiveEntry") or []:
                    if not isinstance(entry, dict):
                        continue
                    material = self._kd_ref_number(entry.get("MaterialID"))
                    if not material:
                        continue
                    materials[material] = materials.get(material, 0.0) \
                        + self._kd_float(
                            entry.get("ActReceiveQty"), entry.get("MustQty"))
                notice_payloads.append((
                    {"master_id": resolved_id, "number": resolved_number},
                    materials,
                ))
            units = []
            if len(notice_payloads) == 1:
                notice, _materials = notice_payloads[0]
                units.append((rows, notice))
            else:
                rows_by_notice = [[] for _ in notice_payloads]
                for row in rows:
                    material = self._kd_product_number(row["product"])
                    weights = [
                        (index, materials.get(material, 0.0))
                        for index, (_notice, materials) in enumerate(notice_payloads)
                        if material in materials
                    ]
                    if not weights:
                        # Let the regular conversion report the missing line.
                        rows_by_notice[0].append(row)
                        continue
                    total_weight = sum(
                        weight for _index, weight in weights) or len(weights)
                    remaining_qty = row["quantity"]
                    for position, (index, weight) in enumerate(weights):
                        if position == len(weights) - 1:
                            quantity = remaining_qty
                        else:
                            quantity = round(
                                row["quantity"] * (weight if weight else 1.0)
                                / total_weight, 6)
                            if quantity > remaining_qty:
                                quantity = remaining_qty
                            remaining_qty -= quantity
                        if quantity <= QTY_EPSILON:
                            continue
                        new_row = dict(row)
                        new_row["quantity"] = quantity
                        rows_by_notice[index].append(new_row)
                for index, (notice, _materials) in enumerate(notice_payloads):
                    if rows_by_notice[index]:
                        units.append((rows_by_notice[index], notice))
            for unit_rows, notice in units:
                key = (receipt.id, str(notice.get("master_id") or "").strip())
                try:
                    link = self._kingdee_push_stock_in_receipt(
                        client, map_row, receipt, unit_rows,
                        known.get(key), notice=notice)
                except Exception as err:
                    partial = getattr(err, "kingdee_stock_in_link", None)
                    if partial:
                        stored_by_id[key] = dict(partial)
                    failed_links = [
                        dict(stored_by_id[item]) for item in sorted(stored_by_id)]
                    if failed_links:
                        err.kingdee_split_links = failed_links
                    raise
                stored_by_id[key] = dict(link)
                pushed.append(dict(link))
        if not pushed:
            raise UserError(_(
                "%s has no upstream receipt quantities to push.",
            ) % self.display_name)
        states = {link.get("state") for link in pushed}
        if states == {"audited"}:
            state = "audited"
        elif states <= {"audited", "submitted"}:
            state = "submitted"
        else:
            state = "saved"
        now = fields.Datetime.now()
        details = []
        for link in pushed:
            details.append(
                "%(receive)s -> %(stock_in)s: %(qty)s (%(state)s)" % {
                    "receive": link.get("receipt_kingdee_number")
                    or link.get("receipt_name") or "",
                    "stock_in": link.get("stock_in_number") or "",
                    "qty": link.get("quantity") or 0.0,
                    "state": self._kingdee_state_label(link.get("state")),
                })
        values = {
            "kingdee_number": False,
            "kingdee_master_id": False,
            "kingdee_split_links": pushed,
            "kingdee_sync_state": state,
            "kingdee_pushed_at": now,
            "kingdee_last_sync_at": now,
            "kingdee_verified_at": now,
            "kingdee_pushed_qty": round(
                sum(link.get("quantity") or 0.0 for link in pushed), 6),
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
            "kingdee_sync_message": _(
                "Split pushed to Kingdee by receive notice:\n%(details)s",
            ) % {"details": "\n".join(details)},
        }
        self.with_context(
            sn_kingdee_syncing=True, sn_kingdee_skip_numbering=True,
        ).write(values)
        self._kingdee_post_message(_(
            "Pushed %(count)s stock-ins to Kingdee: %(details)s",
        ) % {
            "count": len(pushed),
            "details": ", ".join(
                "%s (%s)" % (link.get("stock_in_number"), link.get("state"))
                for link in pushed),
        })
        return values

    def _kingdee_push_receipt(self):
        """Convert the receive notice(s) into purchase receipt(s) of the account."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled transfer is not pushed to Kingdee.",
            ) % self.display_name)
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        receipts = self._kingdee_reception_receipt_pickings()
        if not receipts:
            raise UserError(_(
                "%s has no receipt: validate and push the receipt before its "
                "storage transfer.",
            ) % self.display_name)
        if len(receipts) > 1 or any(
                len(receipt._kingdee_receive_notice_refs(client)) > 1
                for receipt in receipts):
            return self._kingdee_push_receipt_split(client, map_row, receipts)
        receipt = receipts[:1]
        refs = receipt._kingdee_receive_notice_refs(client)
        notice = {
            "master_id": refs[0][0], "number": refs[0][1],
        } if refs else None
        rows = self._kingdee_move_lines()
        known = {}
        if self.kingdee_number or self.kingdee_master_id:
            known = {
                "stock_in_number": self.kingdee_number,
                "stock_in_master_id": self.kingdee_master_id,
            }
        converted = not (self.kingdee_number or self.kingdee_master_id)
        try:
            link = self._kingdee_push_stock_in_receipt(
                client, map_row, receipt, rows, known, notice=notice)
        except Exception as err:
            partial = getattr(err, "kingdee_stock_in_link", {}) or {}
            if partial.get("stock_in_number") and partial.get(
                    "stock_in_master_id"):
                err.kingdee_notice_number = partial["stock_in_number"]
                err.kingdee_master_id = partial["stock_in_master_id"]
            raise
        number = link["stock_in_number"]
        master_id = link["stock_in_master_id"]
        status = link.get("document_status") or ""
        now = fields.Datetime.now()
        values = {
            "kingdee_number": number,
            "kingdee_master_id": master_id,
            "kingdee_split_links": False,
            "kingdee_sync_state": link["state"],
            "kingdee_pushed_at": now,
            "kingdee_last_sync_at": now,
            "kingdee_verified_at": now,
            "kingdee_pushed_qty": link["quantity"],
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
            "kingdee_sync_message": _(
                "Read back from Kingdee: %(number)s, status %(status)s.",
            ) % {
                "number": number,
                "status": status,
            },
        }
        if converted and number and not self.search_count([
                ("name", "=", number),
                ("company_id", "=", self.company_id.id),
                ("id", "!=", self.id)]):
            values["name"] = number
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
        self._kd_put(header, "FOwnerIdHead", owner)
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
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FEntryNote", row["note"])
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
        self._kd_put(header, "FOwnerIdHead", owner)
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
            self._kd_put(entry, "FEntryNote", row["note"])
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
            self._kd_put(entry, "FNoteEntry", row["note"])
            entries.append(entry)
        self._kd_put(header, "FBillEntry", entries)
        return header

    # ---- production transfers ---------------------------------------------
    def _kd_production_for_move(self, move):
        """Manufacturing order of one stock move, including a named origin."""
        self.ensure_one()
        production = move.raw_material_production_id | move.production_id
        if production:
            return production[:1]
        names = set()
        for text in (move.origin, self.origin):
            for part in str(text or "").split(","):
                part = part.strip()
                if part:
                    names.add(part)
        if not names:
            return self.env["mrp.production"]
        productions = self.env["mrp.production"].search([
            ("name", "in", list(names)),
            ("company_id", "=", self.company_id.id),
        ])
        if len(productions) > 1:
            matching = productions.filtered(
                lambda candidate: candidate.product_id == move.product_id)
            if matching:
                productions = matching
        return productions[:1]

    def _kd_production(self):
        """Manufacturing order behind a production transfer, if any.

        The link is the one the native manufacturing carries on its moves: the
        moves of a material issue or return name the order they feed
        (``raw_material_production_id``), the moves of a finished goods receipt
        the order they close (``production_id``). A three-step store finished
        product picking generated from the manufacturing work order carries the
        order names in its origin string instead of the move relation. A
        production return also names its order on the picking itself.
        """
        self.ensure_one()
        productions = self.sn_return_production_id \
            | self.move_ids.mapped("raw_material_production_id") \
            | self.move_ids.mapped("production_id")
        if self._kingdee_picking_kind() in ("mes_issue", "mes_over_pick"):
            productions |= self.move_ids.mapped("mes_supply_production_id")
            if len(productions) > 1:
                raise UserError(_("Use a separate transfer for each manufacturing order."))
        if productions:
            return productions[:1]
        if self._kingdee_picking_kind() == "mes_fg_receipt":
            for move in self.move_ids:
                production = self._kd_production_for_move(move)
                if production:
                    return production
        return self.env["mrp.production"]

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

    def _kd_return_employee(self, employee=None):
        """Employee returning the components: the returner of the document."""
        self.ensure_one()
        return getattr(self, "sn_return_employee_id", False) or employee

    def _sn_is_production_return(self):
        """Whether the transfer is a production return of its warehouse."""
        self.ensure_one()
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id
        return bool(
            warehouse
            and warehouse.sn_production_return_type_id
            and picking_type == warehouse.sn_production_return_type_id)

    def _kingdee_parts_mes_return(self, map_row, account):
        """``PRD_ReturnMtrl``: components sent back from a manufacturing order.

        The account requires the production and receiving organizations, the
        warehouse keeper (``FSTOCKERID``) and the returner (``FReturnerId``) on
        the header, and the material, unit, return type, warehouse, stock
        status, owner and keeper and the source bill type on every line. The
        line names the production order by its Kingdee number
        (``FMoBillNo``) and, when known, its internal id and entry
        (``FMoId``, ``FMoEntryId``, ``FMoEntrySeq``). The material issue the
        components came from is filled by ``_kingdee_fill_mes_return``.
        """
        self.ensure_one()
        production = self._kd_production()
        header = self._kd_production_header(map_row, account)
        self._kd_put(header, "FStockOrgId", self._kd_ref(self._kd_org("create")))
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        self._kd_put(header, "FOwnerTypeId0", owner_type)
        self._kd_put(header, "FOwnerId0", owner)
        employee = self._kd_document_employee()
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(employee, "stocker")))
        self._kd_put(header, "FReturnerId", self._kd_ref(
            self._kd_employee_number(self._kd_return_employee(employee))))
        mo_number = self._kd_mo_number(production)
        mo_id = (production.kingdee_master_id or "").strip()
        mo_entry_id = (production.kingdee_mo_entry_id or "").strip()
        workshop = production._kingdee_workshop_number()
        return_type = "1"
        if "sn_return_type" in self._fields:
            return_type = (self.sn_return_type or "1").strip()
        warehouse = self._kd_stock_number(self.location_dest_id)
        entries = []
        for row in self._kingdee_move_lines():
            quantity = row["quantity"]
            base_qty = row["uom"]._compute_quantity(
                quantity, row["product"].uom_id)
            entry = self._kingdee_entry(
                row, qty_key="FQty", material_key="FMaterialId",
                uom_key="FUnitID")
            entry["FQty"] = quantity
            entry["FAppQty"] = quantity
            entry["FBaseQty"] = base_qty
            entry["FBaseAppQty"] = base_qty
            entry["FStockQty"] = quantity
            entry["FStockAppQty"] = quantity
            self._kd_put(entry, "FStockUnitId", self._kd_ref(
                self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FStockId", self._kd_ref(warehouse))
            self._kd_put(entry, "FStockStatusId", self._kd_ref(
                self._kd_stock_status(row["lot"])))
            # 1 良品退料, 2 来料不良退料 (the two return types of the account).
            entry["FReturnType"] = return_type
            entry["FSrcBillType"] = "PRD_PickMtrl"
            entry["FMoBillNo"] = mo_number
            if mo_id.isdigit():
                entry["FMoId"] = int(mo_id)
            if mo_entry_id.isdigit():
                entry["FMoEntryId"] = int(mo_entry_id)
            entry["FMoEntrySeq"] = 1
            self._kd_put(entry, "FWorkShopId1", self._kd_ref(workshop))
            entry["FOwnerTypeId"] = owner_type
            self._kd_put(entry, "FOwnerId", owner)
            entry["FKeeperTypeId"] = self._kd_owner_type(account, keeper=True)
            self._kd_put(entry, "FKeeperId", owner)
            entry["FParentOwnerTypeId"] = owner_type
            self._kd_put(entry, "FParentOwnerId", owner)
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    def _kd_return_material_issues(self):
        """Material issues the returned components came from.

        A return created by the return wizard points at the issue moves
        (``origin_returned_move_id``); a return created from the menu falls
        back on the completed pick components transfers of its order. Only the
        issues present in Kingdee can be the source of the production return.
        """
        self.ensure_one()
        issues = self.env["stock.picking"]
        for move in self.move_ids:
            if move.origin_returned_move_id:
                issues |= move.origin_returned_move_id.picking_id
        issues = issues.filtered(
            lambda picking: picking._kingdee_picking_kind() == "mes_issue")
        if not issues:
            production = self._kd_production()
            warehouse = self.picking_type_id.warehouse_id
            if production and warehouse and warehouse.pbm_type_id:
                issues = production.picking_ids.filtered(
                    lambda picking: picking.picking_type_id == warehouse.pbm_type_id
                    and picking.state == "done")
        return issues.filtered(
            lambda picking: (picking.kingdee_number or picking.kingdee_master_id)
        ).sorted("id", reverse=True)

    def _kd_view_issue_data(self, client, issue):
        """Read-back of a material issue of the account, empty when missing."""
        self.ensure_one()
        master_id = (issue.kingdee_master_id or "").strip()
        number = (issue.kingdee_number or "").strip()
        attempts = []
        if master_id.isdigit():
            attempts.append({"record_id": master_id})
        if number:
            attempts.append({"number": number})
        for kwargs in attempts:
            try:
                data = client.get_response_data(client.view(
                    "PRD_PickMtrl", res_record=self, **kwargs))
            except UserError:
                continue
            if data and data.get("Id") and data.get("BillNo"):
                return data
        return {}

    def _kingdee_fill_mes_return(self, client, payload, rows):
        """Name the Kingdee material issues and their entries on the return.

        A production return of the account is linked to the material issue
        lines it gives back (``FSrcBillType`` = ``PRD_PickMtrl``,
        ``FSrcBillNo``, ``FEntrySrcInterId``, ``FEntrySrcEnteryId``,
        ``FEntrySrcEntrySeq``, ``FPPBomEntryId``). Each returned material is
        matched to the issue entry of the same material and batch.
        """
        self.ensure_one()
        entries = payload.get("FEntity")
        if not isinstance(entries, list) or not entries or len(entries) != len(rows):
            return payload
        issues = self._kd_return_material_issues()
        if not issues:
            raise UserError(_(
                "%(document)s has no material issue pushed to Kingdee: push the "
                "material issue of the manufacturing order before its production "
                "return.",
            ) % {"document": self.display_name})
        candidates = {}
        fallback = None
        for issue in issues:
            master_id = (issue.kingdee_master_id or "").strip()
            number = (issue.kingdee_number or "").strip()
            if not fallback and number:
                fallback = (issue, master_id, number)
            data = self._kd_view_issue_data(client, issue)
            if not data:
                continue
            for entry in data.get("Entity") or []:
                if not isinstance(entry, dict):
                    continue
                material = self._kd_ref_number(
                    entry.get("MaterialId") or entry.get("MaterialID"))
                if not material:
                    continue
                lot = self._kd_ref_number(entry.get("Lot"))
                candidates.setdefault(material, []).append(
                    (issue, master_id, number, entry, lot))
        if not fallback and candidates:
            first = next(iter(candidates.values()))[0]
            fallback = (first[0], first[1], first[2])
        for row, entry in zip(rows, entries):
            material = self._kd_product_number(row["product"])
            odoo_lot = self._kd_lot_number(row.get("lot"))
            matches = candidates.get(material) or []
            chosen = None
            if odoo_lot:
                chosen = next(
                    (item for item in matches if item[4] == odoo_lot), None)
            if not chosen and matches:
                chosen = matches[0]
            source = chosen[:3] if chosen else fallback
            if not source:
                raise UserError(_(
                    "The material issue of %(document)s is not in Kingdee: push "
                    "it before the production return.",
                ) % {"document": self.display_name})
            issue, master_id, number = source
            entry["FSrcBillType"] = "PRD_PickMtrl"
            entry["FSrcBillNo"] = number
            if master_id.isdigit():
                entry["FEntrySrcInterId"] = int(master_id)
            if chosen:
                issue_entry = chosen[3]
                entry_id = issue_entry.get("Id")
                if entry_id not in (None, "", 0):
                    entry["FEntrySrcEnteryId"] = int(entry_id)
                seq = issue_entry.get("Seq")
                if seq not in (None, "", 0):
                    entry["FEntrySrcEntrySeq"] = int(seq)
                ppbom_entry_id = issue_entry.get("PPBomEntryId")
                if ppbom_entry_id not in (None, "", 0):
                    entry["FPPBOMEntryId"] = int(ppbom_entry_id)
                lot = chosen[4]
                if lot:
                    entry["FLot"] = self._kd_ref(lot)
            else:
                raise UserError(_(
                    "The Kingdee material issue %(number)s has no line for the "
                    "material %(material)s.",
                ) % {"number": number, "material": material})
        return payload

    def _kingdee_enrich_inventory_entries(self, client, entries, rows,
                                          warehouse):
        """Resolve the Kingdee batch and bin of stock document lines.

        The account holds its stock on its own batches (``1`` or ``2`` when
        Odoo tracks finer lots) and requires the bin of a warehouse that
        enables stock locations. The batch and bin are read from the account's
        inventory for the material and warehouse of every line, preferring
        the line's own batch when the account holds it. A material whose
        Kingdee master does not manage batches carries no batch.
        """
        self.ensure_one()
        if not entries or not warehouse or len(entries) != len(rows):
            return entries
        materials = {
            self._kd_product_number(row["product"])
            for row in rows if row.get("product")
        }
        materials.discard("")
        if not materials:
            return entries
        batch_managed = self._kingdee_linked_issue_batch_flags(
            client, materials)

        def _in_clause(values):
            return ",".join(
                "'%s'" % value.replace("'", "''") for value in sorted(values))

        inventory = {}
        for row in client.iter_bill_query(
                INVENTORY_FORM_ID, INVENTORY_QUERY_FIELDS + ",FStockLocId",
                filter_string=(
                    "FMaterialId.FNumber in (%s) AND FStockId.FNumber = '%s'"
                ) % (
                    _in_clause(materials),
                    warehouse.replace("'", "''"),
                ),
                page_size=2000):
            material = str(row.get("FMaterialId.FNumber") or "").strip()
            lot = str(row.get("FLot.FNumber") or "").strip()
            status = str(row.get("FStockStatusId.FNumber") or "").strip()
            try:
                quantity = float(row.get("FBaseQty") or 0.0)
            except (TypeError, ValueError):
                quantity = 0.0
            flex_value = row.get("FStockLocId")
            try:
                flex = int(flex_value) if str(flex_value or "").strip().isdigit() else 0
            except (TypeError, ValueError):
                flex = 0
            if not material or quantity <= 0:
                continue
            inventory.setdefault(material, []).append({
                "lot": lot, "status": status, "quantity": quantity,
                "flex": flex,
            })
        resolved = []
        flex_ids = set()
        for row in rows:
            material = self._kd_product_number(row["product"])
            managed = batch_managed.get(material, True)
            odoo_lot = self._kd_lot_number(row.get("lot"))
            status = self._kd_stock_status(row.get("lot"))
            stock_rows = inventory.get(material) or []
            preferred = [item for item in stock_rows
                         if item["status"] == status] or stock_rows
            chosen = None
            if managed:
                matching = [
                    item for item in preferred
                    if odoo_lot and item["lot"] == odoo_lot
                ]
                candidates = matching or [
                    item for item in preferred if item["lot"]]
                candidates.sort(
                    key=lambda item: (-item["quantity"], item["lot"],
                                      item["flex"] or 0))
                if candidates:
                    chosen = candidates[0]
                lot = chosen["lot"] if chosen else ("" if not stock_rows else odoo_lot)
                if not chosen and not stock_rows:
                    lot = odoo_lot
            else:
                candidates = [item for item in preferred if item["lot"]]
                candidates.sort(
                    key=lambda item: (-item["quantity"], item["flex"] or 0,
                                      item["lot"]))
                if candidates:
                    chosen = candidates[0]
                lot = ""
            flex = (chosen or {}).get("flex") or 0
            if flex:
                flex_ids.add(flex)
            resolved.append((lot, flex))
        refs = self._kingdee_stock_location_refs(
            client, sorted(flex_ids)) if flex_ids else {}
        for entry, (lot, flex) in zip(entries, resolved):
            if lot:
                entry["FLot"] = self._kd_ref(lot)
            else:
                entry.pop("FLot", None)
            if flex and refs.get(int(flex)):
                entry["FStockLocId"] = self._kingdee_stock_location_value(
                    "FStockLocId", refs[int(flex)])
        return entries

    def _kingdee_parts_mes_fg_receipt(self, map_row, account):
        """``PRD_INSTOCK``: finished goods entering the stock.

        Header of the receipt. The entries need the production order read from
        the account (its entries, workshop, report type and batch), so they are
        completed by ``_kingdee_fill_fg_receipt()`` during the payload build.
        """
        header = self._kd_production_header(map_row, account)
        self._kd_put(header, "FOwnerId0", self._kd_owner(account))
        self._kd_put(header, "FSTOCKERID", self._kd_ref(
            self._kd_employee_number(self._kd_document_employee(), "stocker")))
        return header

    def _kingdee_enrich_bill_payload(self, client, payload):
        payload = super()._kingdee_enrich_bill_payload(client, payload)
        kind = self._kingdee_bill_kind()
        if kind == "mes_fg_receipt":
            self._kingdee_fill_fg_receipt(client, payload)
            return payload
        if kind in ("other_in", "other_out", "mes_return") and client is not None:
            rows = self._kingdee_move_lines()
            entries = payload.get("FEntity")
            if kind == "mes_return":
                self._kingdee_fill_mes_return(client, payload, rows)
            if kind == "other_out":
                warehouse = self._kd_stock_number(self.location_id)
            else:
                warehouse = self._kd_stock_number(self.location_dest_id)
            self._kingdee_enrich_inventory_entries(
                client, entries, rows, warehouse)
        return payload

    def _kingdee_fg_receipt_mo_data(self, client, production, cache):
        """Kingdee production order (header and entries) of a receipt line."""
        self.ensure_one()
        if production.id in cache:
            return cache[production.id]
        master_id = (production.kingdee_master_id or "").strip()
        entry_id = (production.kingdee_mo_entry_id or "").strip()
        if not master_id.isdigit() or not entry_id.isdigit():
            raise UserError(_(
                "The manufacturing order %s is not synchronized to Kingdee yet: "
                "push it before its finished goods receipt.",
            ) % production.display_name)
        data = client.get_response_data(client.view(
            "PRD_MO", record_id=str(int(master_id)), res_record=self))
        if not data.get("Id"):
            raise UserError(_(
                "The Kingdee production order %s is missing.",
            ) % production.display_name)
        cache[production.id] = data
        return data

    def _kingdee_fg_receipt_lots(self, client, lines, batch_managed):
        """Kingdee batch written on each finished goods receipt line.

        The account does not subdivide its stock by the fine batches Odoo keeps:
        a batch-managed material is received on an existing placeholder batch
        (``1`` or ``2``). Sending the Odoo lot name would reference a batch the
        account does not hold, so the Odoo lot is kept only when the account
        already knows it; otherwise the placeholder ``1`` (or the first existing
        batch) is used. A material whose Kingdee master does not enable batch
        management gets no batch.
        """
        resolved = {line.id: "" for line in lines}
        materials = set()
        for line in lines:
            material = self._kd_product_number(line.product_id)
            if material and batch_managed.get(material, True):
                materials.add(material)
        if not materials:
            return resolved

        def _in_clause(values):
            return ",".join(
                "'%s'" % value.replace("'", "''") for value in sorted(values))

        batches = {}
        for row in client.iter_bill_query(
                BATCH_FORM_ID, BATCH_QUERY_FIELDS,
                filter_string="FMaterialID.FNumber in (%s)" % _in_clause(materials),
                page_size=2000):
            material = str(row.get("FMaterialID.FNumber") or "").strip()
            number = str(row.get("FNumber") or "").strip()
            if material and number:
                batches.setdefault(material, set()).add(number)
        for line in lines:
            material = self._kd_product_number(line.product_id)
            if not material or not batch_managed.get(material, True):
                continue
            odoo_lot = self._kd_lot_number(line.lot_id)
            options = batches.get(material) or set()
            if odoo_lot and odoo_lot in options:
                resolved[line.id] = odoo_lot
            elif "1" in options:
                resolved[line.id] = "1"
            elif options:
                resolved[line.id] = sorted(options)[0]
            else:
                resolved[line.id] = odoo_lot
        return resolved

    def _kingdee_fg_receipt_location(self, client, warehouse_number, cache):
        """Kingdee stock-location value of a finished goods receipt warehouse.

        A warehouse that enables stock location dimensions requires the bin on
        the receipt entry (``FStockLocId``). The warehouse default bin is used
        when configured; otherwise the placeholder ``A000`` (or the first bin)
        of every dimension of the warehouse, the bin the existing production
        receipts carry.
        """
        self.ensure_one()
        key = (warehouse_number or "").strip()
        if not key:
            return False
        if key in cache:
            return cache[key]
        cache[key] = False
        data = client.get_response_data(client.view(
            "BD_STOCK", number=key, res_record=self))
        if not data.get("Id"):
            return False
        default_id = data.get("F_QNBG_Flex_Id") or (
            data.get("F_QNBG_Flex") or {}).get("Id")
        try:
            default_id = int(default_id or 0)
        except (TypeError, ValueError):
            default_id = 0
        if default_id:
            refs = self._kingdee_stock_location_refs(client, [default_id])
            parts = refs.get(default_id)
            if parts:
                cache[key] = self._kingdee_stock_location_value("FStockLocId", parts)
                return cache[key]
        if not data.get("IsOpenLocation"):
            return False
        parts = {}
        for item in data.get("StockFlexItem") or []:
            flex = item.get("FlexId") or {}
            try:
                flex_id = int(flex.get("Id") or 0)
            except (TypeError, ValueError):
                flex_id = 0
            if flex_id <= 0:
                continue
            numbers = []
            for detail in item.get("StockFlexDetail") or []:
                number = str(
                    (detail.get("FlexEntryId") or {}).get("Number") or "").strip()
                if number:
                    numbers.append(number)
            if not numbers:
                continue
            value = "A000" if "A000" in numbers else numbers[0]
            parts["FF%06d" % flex_id] = {"FNumber": value}
        if parts:
            cache[key] = self._kingdee_stock_location_value("FStockLocId", parts)
        return cache[key]

    def _kingdee_fill_fg_receipt(self, client, payload):
        """Build the ``PRD_INSTOCK`` entries from the linked production orders.

        A production receipt saved through the WebAPI must name the production
        order entries it closes before the material (``FMoId``, ``FMoEntryId``,
        ``FMoEntrySeq``, ``FMOMAINENTRYID``, the ``FSrc*`` fields and the
        ``PRD_MO2INSTOCK`` link); without them the account refuses the material,
        the production order and the workshop of the entry. The must quantity
        and the workshop are mandatory as well, and the receipt bill type
        follows the production order (``RECEIPT_BILL_BY_PRODUCTION_BILL``).
        """
        self.ensure_one()
        client = client or self.env[CLIENT_MODEL].with_company(self.company_id)
        map_row = self._kingdee_bill_map()
        account = self._kd_account()
        lines = self.move_line_ids.filtered(lambda line: line.quantity > 0)
        if not lines:
            raise UserError(_("The transfer has no completed quantities to push."))
        materials = {self._kd_product_number(line.product_id) for line in lines}
        batch_managed = self._kingdee_linked_issue_batch_flags(client, materials)
        receipt_lots = self._kingdee_fg_receipt_lots(client, lines, batch_managed)
        lots_by_key = {
            (line.product_id.id, line.lot_id.id): receipt_lots.get(line.id) or ""
            for line in lines
        }
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        keeper_type = self._kd_owner_type(account, keeper=True)
        production_cache = {}
        warehouse_number = self._kd_stock_number(self.location_dest_id)
        location_cache = {}
        location_value = self._kingdee_fg_receipt_location(
            client, warehouse_number, location_cache)
        entries = []
        bill_types = set()
        for row in self._kingdee_move_lines():
            production = self.env["mrp.production"]
            for move in (row.get("moves") or self.move_ids):
                production = self._kd_production_for_move(move)
                if production:
                    break
            if not production:
                production = self._kd_production()
            mo_number = self._kd_mo_number(production)
            mo_data = self._kingdee_fg_receipt_mo_data(
                client, production, production_cache)
            tree = [entry for entry in (mo_data.get("TreeEntity") or [])
                    if entry.get("Id")]
            main_entry = next(
                (entry for entry in tree
                 if str(entry.get("Id")) == str(production.kingdee_mo_entry_id)),
                None) or next(
                (entry for entry in tree
                 if str(entry.get("ProductType") or "") == "1"),
                tree[0] if tree else None)
            material = self._kd_product_number(row["product"])
            line_entry = next(
                (entry for entry in tree
                 if (entry.get("MaterialId") or {}).get("Number") == material),
                None)
            if not main_entry or not line_entry:
                raise UserError(_(
                    "The Kingdee production order %(order)s has no entry for the "
                    "product %(material)s.",
                ) % {"order": mo_number, "material": material})
            bill_type = mo_data.get("BillType") or {}
            mo_bill_number = (bill_type.get("Number") or "").strip()
            production_type = ""
            for name in (bill_type.get("Name") or []):
                if isinstance(name, dict) and name.get("Key") == 2052:
                    production_type = (name.get("Value") or "").strip()
                    break
            receipt_bill = RECEIPT_BILL_BY_PRODUCTION_BILL.get(
                mo_bill_number, (map_row.bill_type_number or "").strip())
            if receipt_bill:
                bill_types.add(receipt_bill)
            qty = row["quantity"]
            base_qty = row["uom"]._compute_quantity(qty, row["product"].uom_id)
            workshop = production._kingdee_workshop_number()
            product_type = str(line_entry.get("ProductType") or "1")
            seq = str(line_entry.get("Seq") or "1")
            mo_id = int(production.kingdee_master_id)
            entry_id = int(line_entry["Id"])
            entry = {
                "FInStockType": "1",
                "FIsNew": "false" if product_type == "1" else "true",
                "FProductType": product_type,
                "FMoId": mo_id,
                "FMoEntryId": entry_id,
                "FMoEntrySeq": seq,
                "FMOMAINENTRYID": int(main_entry["Id"]),
                "FSrcEntryId": entry_id,
                "FSrcInterId": mo_id,
                "FSrcBillType": "PRD_MO",
                "FSrcBillNo": mo_number,
                "FSrcEntrySeq": seq,
                "FMoBillNo": mo_number,
                "FMustQty": qty,
                "FRealQty": qty,
                "FBaseMustQty": base_qty,
                "FBaseRealQty": base_qty,
                "FStockRealQty": qty,
                "FBasePrdRealQty": base_qty,
            }
            self._kd_put(entry, "FWorkShopId1", self._kd_ref(workshop))
            self._kd_put(entry, "F_SCDDLX", production_type)
            self._kd_put(entry, "FMaterialId", self._kd_ref(material))
            self._kd_put(entry, "FUnitID", self._kd_ref(
                self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FStockUnitId", self._kd_ref(
                self._kd_uom_number(row["uom"])))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(row["product"].uom_id)))
            self._kd_put(entry, "FLot", self._kd_ref(
                lots_by_key.get((row["product"].id, row["lot"].id)) or ""))
            self._kd_put(entry, "FStockId", self._kd_ref(warehouse_number))
            self._kd_put(entry, "FStockStatusId", self._kd_ref(
                self._kd_stock_status(row["lot"])))
            if location_value:
                entry["FStockLocId"] = dict(location_value)
            self._kd_put(entry, "FOwnerTypeId", owner_type)
            self._kd_put(entry, "FOwnerId", owner)
            self._kd_put(entry, "FKeeperTypeId", keeper_type)
            self._kd_put(entry, "FKeeperId", owner)
            entry["FEntity_Link"] = [{
                "FEntity_Link_FRuleId": "PRD_MO2INSTOCK",
                "FEntity_Link_FSTableName": "T_PRD_MOENTRY",
                "FEntity_Link_FSBillId": mo_id,
                "FEntity_Link_FSId": entry_id,
            }]
            entries.append(entry)
        if len(bill_types) > 1:
            raise UserError(_(
                "Use separate transfers for manufacturing orders with different "
                "Kingdee receipt types."))
        if bill_types:
            payload["FBillType"] = self._kd_ref(next(iter(bill_types)))
        payload["FEntity"] = entries
        return payload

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
            self._kd_put(entry, "FEntrynote", row["note"])
            # A row shipped only from gift lines of the sales order is a gift:
            # a row mixing gift and paid moves keeps the paid amount and is
            # not flagged. The gift field is optional on the sale order line
            # (sn_wsd_sale), read the same way as its other line fields.
            sale_lines = (
                row["moves"].sale_line_id
                if "sale_line_id" in row["moves"]._fields else False)
            entry["FIsFree"] = bool(sale_lines) and all(
                getattr(line, "sn_is_gift", False) for line in sale_lines)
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
            self._kd_put(entry, "FNote", row["note"])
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
        if kind == "mes_return":
            if self._sn_is_production_return():
                production = self._kd_production()
                checks.extend([
                    (_("manufacturing order in Kingdee"),
                     production and production.kingdee_number),
                    (_("handling employee"), self._kd_employee_number(
                        self._kd_return_employee(employee))),
                    (_("warehouse keeper"), self._kd_employee_number(
                        employee, "stocker")),
                    (_("receiving warehouse"),
                     self._kd_stock_number(self.location_dest_id)),
                ])
            else:
                checks.extend([
                    (_("department"), self._kd_department_number(
                        getattr(self, "sn_issue_department_id", False)
                        or getattr(self, "sn_receive_department_id", False))),
                    (_("handling employee"),
                     self._kd_employee_number(employee)),
                    (_("warehouse keeper"),
                     self._kd_employee_number(employee, "stocker")),
                    (_("manufacturing order in Kingdee"),
                     self._kd_production() and self._kd_production().kingdee_number),
                ])
        if kind in ("other_in", "other_out"):
            checks.extend([
                (_("department"), self._kd_department_number(
                    getattr(self, "sn_issue_department_id", False)
                    or getattr(self, "sn_receive_department_id", False))),
                (_("handling employee"), self._kd_employee_number(employee)),
                (_("warehouse keeper"), self._kd_employee_number(employee, "stocker")),
                (_("other operation type"),
                 self._kingdee_other_operation_code()),
            ])
        if kind in ("receipt", "vendor_return", "receive_bill",
                    "subcontract_receive_bill", "subcontract_receipt"):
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
        if kind in ("mes_issue", "mes_over_pick", "mes_fg_receipt"):
            production = self._kd_production()
            checks.append((_("manufacturing order in Kingdee"),
                           production and production.kingdee_number))
        if kind == "mes_fg_receipt":
            checks.append((_("warehouse keeper"),
                           self._kd_employee_number(
                               self._kd_document_employee(), "stocker")))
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
        kind = self._kingdee_picking_kind()
        if self._kingdee_linked_mode():
            if kind == "mes_issue":
                return self._kingdee_push_linked_issue()
            if kind == "mes_over_pick":
                raise UserError(_("This transfer is outside the linked manufacturing workflow."))
        if kind == "subcontract_issue":
            return self._kingdee_push_subcontract_issue()
        if kind in ("receive_bill", "subcontract_receive_bill"):
            return self._kingdee_push_receive_bill()
        if kind in ("receipt", "subcontract_receipt") \
                and self._kingdee_reception_steps() != "one_step":
            return self._kingdee_push_receipt()
        if kind in ("other_in", "other_out"):
            self.lock_for_update(allow_referencing=True)
        return super()._kingdee_push_one()

    # ------------------------------------------------------------------
    # Subcontract material issue: convert the Kingdee SUB_PPBOM into SUB_PickMtrl
    # ------------------------------------------------------------------
    def _kingdee_subcontract_production(self):
        self.ensure_one()
        if "subcontractor_id" not in self.env["mrp.production"]._fields:
            raise UserError(_(
                "Subcontracting is not installed: this transfer cannot be pushed "
                "as a Kingdee subcontract material issue."))
        moves = self.move_ids
        productions = (
            moves.mapped("raw_material_production_id")
            | moves.mapped("production_id")
            | moves.mapped("move_dest_ids.raw_material_production_id")
        ).filtered(lambda production: production.subcontractor_id)
        if not productions and self.origin:
            productions = self.env["mrp.production"].search([
                ("name", "=", (self.origin or "").strip()),
                ("subcontractor_id", "!=", False),
            ])
        if len(productions) != 1:
            raise UserError(_(
                "%(document)s must link to exactly one subcontracting "
                "manufacturing order (found %(count)s).",
            ) % {"document": self.display_name, "count": len(productions)})
        return productions[:1]

    def _kingdee_subcontract_ppbom(self, client, production):
        number = (production.kingdee_number or "").strip()
        if not number:
            raise UserError(_(
                "The subcontracting manufacturing order %s is not in Kingdee yet: "
                "push it before its material issue.",) % production.display_name)
        rows = list(client.iter_bill_query(
            "SUB_PPBOM",
            "FID,FBillNo,FDocumentStatus,FSubReqBillNO,FSubReqEntrySeq",
            filter_string="FSubReqBillNO = '%s'" % number.replace("'", "''"),
            page_size=50,
        ))
        rows = [row for row in rows if row.get("FID")]
        if not rows:
            raise UserError(_(
                "Kingdee has no subcontract material list for order %s: push the "
                "subcontract order first.",) % number)
        chosen = next(
            (row for row in rows
             if str(row.get("FDocumentStatus") or row.get("DocumentStatus") or "").strip() == "C"),
            None)
        if not chosen:
            raise UserError(_(
                "Kingdee has no audited subcontract material list for order %s.",
            ) % number)
        data = client.get_response_data(client.view(
            "SUB_PPBOM", record_id=str(chosen["FID"]), res_record=self))
        entries = data.get("PPBomEntry") or data.get("FPPBomEntry") or []
        if not isinstance(entries, list) or not entries:
            raise UserError(_(
                "The Kingdee subcontract material list of order %s has no entries.",
            ) % number)
        return chosen, data, [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_ppbom_entry_key(self, entry):
        material = entry.get("MaterialID") or entry.get("MaterialId")
        unit = entry.get("UnitID") or entry.get("UnitId")
        return (
            self._kd_ref_number(material),
            self._kd_ref_number(unit),
        )

    def _kingdee_push_subcontract_issue(self):
        """Convert the linked subcontract material list into SUB_PickMtrl."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled transfer is not pushed to Kingdee.",
            ) % self.display_name)
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        production = self._kingdee_subcontract_production()
        if (production.kingdee_sync_state != "audited"
                or not (production.kingdee_master_id or "").strip()):
            try:
                production._kingdee_push_one()
            except UserError as error:
                raise UserError(_(
                    "Subcontracting manufacturing order %(mo)s could not be "
                    "synchronized to Kingdee: %(error)s",
                ) % {"mo": production.display_name, "error": error}) from error
        chosen, ppbom_data, ppbom_entries = self._kingdee_subcontract_ppbom(
            client, production)
        entries_by_key = {}
        by_material = {}
        for entry in ppbom_entries:
            key = self._kingdee_ppbom_entry_key(entry)
            entries_by_key.setdefault(key, []).append(entry)
            by_material.setdefault(key[0], []).append(entry)
        wanted = {}
        move_rows = self._kingdee_move_lines()
        materials = {
            self._kd_product_number(row["product"]) for row in move_rows
        }
        batch_managed = self._kingdee_linked_issue_batch_flags(client, materials)
        resolved_lots, _resolved_locations = self._kingdee_linked_issue_stock(
            client, batch_managed)
        line_lots = {}
        for line in self.move_line_ids.filtered(lambda line: line.quantity > 0):
            key = (line.product_id.id, line.lot_id.id)
            line_lots.setdefault(key, resolved_lots.get(line.id) or "")
        for row in move_rows:
            material = self._kd_product_number(row["product"])
            unit = self._kd_uom_number(row["uom"])
            managed = batch_managed.get(material, True)
            kingdee_lot = line_lots.get(
                (row["product"].id, row["lot"].id), "") if managed else ""
            if managed and not kingdee_lot:
                raise UserError(_(
                    "The Kingdee material %(material)s is batch managed but the "
                    "batch of %(product)s could not be resolved in the account: "
                    "check the Kingdee stock of %(warehouse)s.",
                ) % {
                    "material": material,
                    "product": row["product"].display_name,
                    "warehouse": self._kd_stock_number(row["location"]),
                })
            row_warehouse = self._kd_stock_number(row["location"])
            if not row_warehouse:
                raise UserError(_(
                    "The source location of %(product)s in %(document)s has no "
                    "Kingdee warehouse number.",
                ) % {
                    "product": row["product"].display_name,
                    "document": self.display_name,
                })
            matches = entries_by_key.get((material, unit)) or by_material.get(material) or []
            if not matches:
                raise UserError(_(
                    "The Kingdee subcontract material list of order %(order)s has no "
                    "entry for %(product)s.",
                ) % {"order": production.kingdee_number or production.display_name,
                     "product": row["product"].display_name})
            remaining = row["quantity"]
            for entry in sorted(matches, key=lambda item: (
                    item.get("Seq") or 0, item.get("Id") or 0)):
                if remaining <= QTY_EPSILON:
                    break
                allowance = max(
                    self._kd_float(entry.get("MustQty"), entry.get("NeedQty"))
                    - self._kd_float(entry.get("PickedQty"))
                    - self._kd_float(entry.get("RePickedQty")), 0.0)
                if allowance <= QTY_EPSILON:
                    continue
                take = min(remaining, allowance)
                entry_id = str(entry.get("Id") or "")
                if not entry_id:
                    continue
                info = wanted.get(entry_id)
                if not info:
                    info = wanted[entry_id] = {
                        "entry": entry,
                        "entry_id": entry_id,
                        "quantity": 0.0,
                        "warehouse": row_warehouse,
                        "status": self._kd_stock_status(row["lot"]),
                        "lot": kingdee_lot,
                        "lots": set(),
                        "warehouses": set(),
                        "note": row["note"],
                        "product": row["product"],
                        "uom": row["uom"],
                    }
                info["quantity"] += take
                if kingdee_lot:
                    info["lots"].add(kingdee_lot)
                if row_warehouse:
                    info["warehouses"].add(row_warehouse)
                remaining -= take
            if remaining > QTY_EPSILON:
                raise UserError(_(
                    "%(document)s asks more than the open quantity of the Kingdee "
                    "subcontract material list of order %(order)s for %(product)s.",
                ) % {"document": self.display_name,
                     "order": production.kingdee_number or production.display_name,
                     "product": row["product"].display_name})
        if not wanted:
            raise UserError(_("%s has no quantity to push to Kingdee.") % self.display_name)
        for info in wanted.values():
            if len(info["lots"]) > 1 or len(info["warehouses"]) > 1:
                raise UserError(_(
                    "%(document)s mixes several batches or source warehouses on one "
                    "subcontract material list entry (%(product)s): split the "
                    "transfer before pushing.",
                ) % {"document": self.display_name,
                     "product": info["product"].display_name})
        target_id = (self.kingdee_master_id or "").strip()
        number = (self.kingdee_number or "").strip()
        if not target_id:
            target_id = str(chosen["FID"])
            # The material issue is always converted from the subcontract material
            # list, never saved on its own: the conversion writes the source links.
            target = self._kingdee_convert_manufacturing(
                client, "SUB_PPBOM", target_id,
                sorted(wanted.keys(), key=lambda value: int(value)),
                SUBCONTRACT_PICK_CONVERSION_RULE, map_row.form_id)
            target_id = str(target["Id"])
            number = str(target.get("BillNo") or number)
            converted_values = {
                "kingdee_number": number,
                "kingdee_master_id": target_id,
            }
            if self._kingdee_can_take_number_as_name(number):
                converted_values["name"] = number
            self.with_context(sn_kingdee_syncing=True).write(converted_values)
        data = client.get_response_data(client.view(
            map_row.form_id, record_id=target_id, res_record=self))
        target_entries = data.get("Entity") or data.get("FEntity") or []
        if not isinstance(target_entries, list):
            target_entries = []
        by_source = {}
        for entry in target_entries:
            if not isinstance(entry, dict):
                continue
            source_id = ""
            for link in entry.get("FEntity_Link") or entry.get("Entity_Link") or []:
                if isinstance(link, dict):
                    source = link.get("SId") or link.get("FSId") or link.get("SId_Id")
                    if source not in (None, "", 0):
                        source_id = str(source)
                        break
            if not source_id:
                source = entry.get("PPbomEntryId") or entry.get("FPPbomEntryId")
                if source not in (None, "", 0):
                    source_id = str(source)
            if source_id:
                by_source.setdefault(source_id, entry)
        save_entries = []
        for entry_id, info in wanted.items():
            entry = by_source.get(str(entry_id))
            if entry is None:
                raise UserError(_(
                    "%(document)s: the Kingdee material issue has no line for "
                    "subcontract material list entry %(entry)s.",
                ) % {"document": self.display_name, "entry": entry_id})
            quantity = info["quantity"]
            values = {
                "FEntryID": entry.get("Id"),
                "FAppQty": quantity,
                "FActualQty": quantity,
                "FBaseAppQty": quantity,
                "FBaseActualQty": quantity,
                "FStockAppQty": quantity,
                "FStockActualQty": quantity,
            }
            if info.get("warehouse"):
                values["FStockId"] = self._kd_ref(info["warehouse"])
            if info.get("status"):
                values["FStockStatusId"] = self._kd_ref(info["status"])
            if info.get("lot"):
                values["FLot"] = self._kd_ref(info["lot"])
            save_entries.append(values)
        if save_entries:
            status = str(data.get("DocumentStatus") or "").strip()
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", map_row.form_id, numbers=[number], res_record=self)
            client.save(map_row.form_id, {
                "FID": data.get("Id"),
                "FDate": self._kd_date(self.date_done or self.scheduled_date),
                "FEntity": save_entries,
            }, res_record=self, IsDeleteEntry="False")
        data = client.get_response_data(client.view(
            map_row.form_id, record_id=target_id, res_record=self))
        if map_row.auto_audit and str(data.get("DocumentStatus") or "").strip() != "C":
            self._kingdee_submit_audit(client, map_row, number)
            data = client.get_response_data(client.view(
                map_row.form_id, record_id=target_id, res_record=self))
        if str(data.get("DocumentStatus") or "").strip() != "C" or data.get("CancelStatus") == "B":
            raise UserError(_(
                "Kingdee did not confirm the subcontract material issue %s after "
                "synchronization.",) % (number or target_id))
        total = sum(info["quantity"] for info in wanted.values())
        now = fields.Datetime.now()
        values = {
            "kingdee_number": number or data.get("BillNo") or target_id,
            "kingdee_master_id": target_id,
            "kingdee_sync_state": "audited",
            "kingdee_pushed_at": now,
            "kingdee_last_sync_at": now,
            "kingdee_verified_at": now,
            "kingdee_pushed_qty": total,
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
            "kingdee_sync_message": _(
                "Read back from Kingdee: %(number)s, status C.",
            ) % {"number": number or target_id},
        }
        if ("name" in self._fields
                and (self.name or "").strip() != values["kingdee_number"]
                and self._kingdee_can_take_number_as_name(values["kingdee_number"])):
            values["name"] = values["kingdee_number"]
        self.with_context(
            sn_kingdee_syncing=True, sn_kingdee_skip_numbering=True,
        ).write(values)
        return values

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

    def _kingdee_stock_location_refs(self, client, flex_ids, dimensions=None):
        """Value of the Kingdee stock location dimension for each flex id.

        A warehouse that enables stock location dimensions (02.04 for example
        requires the 板表铭牌 bin) needs the bin written on the stock document:
        the converted production picking otherwise keeps the default bin, which
        holds no stock, and its audit fails with "更新库存出现异常情况". The
        inventory query returns the internal id of the bin, and the flex value
        master (``BD_FLEXVALUESDETAIL``) turns it into the dimension values the
        Save payload expects (``{"FStockLocId__FF100009": {"FNumber": "Y-4"}}``).
        """
        self.ensure_one()
        ids = sorted({
            int(value) for value in flex_ids
            if str(value or "").strip().isdigit() and int(value)
        })
        if not ids:
            return {}
        dims = list(dimensions or STOCK_FLEX_DIMENSIONS)
        keys = "FID," + ",".join("%s.FNumber" % dim for dim in dims)
        refs = {}
        for row in client.iter_bill_query(
                STOCK_FLEX_FORM_ID, keys,
                filter_string="FID in (%s)" % ",".join(str(value) for value in ids),
                page_size=500):
            flex_id = row.get("FID")
            try:
                flex_id = int(flex_id)
            except (TypeError, ValueError):
                continue
            parts = {}
            for dim in dims:
                number = str(row.get("%s.FNumber" % dim) or "").strip()
                if number:
                    parts[dim] = {"FNumber": number}
            if parts:
                refs[flex_id] = parts
        return refs

    @staticmethod
    def _kingdee_stock_location_value(field_name, parts):
        """Save value of a dynamic location field (``FStockLocId`` style).

        Kingdee publishes the dynamic field key in upper case in the form
        metadata (``FSTOCKLOCID__FF100009``).
        """
        prefix = (field_name or "").upper()
        return {
            "%s__%s" % (prefix, dim): value
            for dim, value in (parts or {}).items()
        }

    @staticmethod
    def _kingdee_location_after_warehouse(entry):
        """Move ``FStockLocId`` after ``FStockId`` in a Save row.

        Kingdee fills a Save payload field by field and its warehouse
        value-update service clears the bin when ``FStockId`` is written, so a
        row carrying the bin before the warehouse is validated with an empty
        bin dimension (``第N行物料...的仓位维度【...】不能为空``).
        """
        if "FStockLocId" in entry:
            location = entry.pop("FStockLocId")
            entry["FStockLocId"] = location
        return entry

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
        dest_stock = self._kingdee_surplus_dest_stock_number()
        if any(row.get("warehouse") == dest_stock for row in rows):
            raise UserError(_(
                "The workshop destination warehouse %(stock)s equals the source "
                "warehouse: configure a different Kingdee workshop stock on the "
                "workshop.",
            ) % {"stock": dest_stock})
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

    def _kingdee_surplus_payload(self, map_row, account, number, rows, stock_locations=None):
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
            stock_loc_id = row.get("stock_loc_id")
            parts = (stock_locations or {}).get(int(stock_loc_id)) if stock_loc_id else None
            if parts:
                entry["FSrcStockLocId"] = self._kingdee_stock_location_value(
                    "FSrcStockLocId", parts)
            lot = row["kingdee_lot"] if "kingdee_lot" in row else self._kd_lot_number(row["lot"])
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
            self._kd_put(entry, "FNoteEntry", row.get("note"))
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
                row["kingdee_lot"] if "kingdee_lot" in row else self._kd_lot_number(row["lot"]),
                row["warehouse"],
                row["status"],
                int(row.get("stock_loc_id") or 0),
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
            src_loc = entry.get("SrcStockLocId") or {}
            src_loc_id = int((src_loc.get("Id") or 0) if isinstance(src_loc, dict) else 0)
            key = (
                self._kingdee_dict_number(entry.get("MaterialId")),
                self._kingdee_dict_number(entry.get("Lot")),
                self._kingdee_dict_number(entry.get("SrcStockId")),
                self._kingdee_dict_number(entry.get("SrcStockStatusId")),
                src_loc_id,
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
        stock_locations = self._kingdee_stock_location_refs(
            client, [row.get("stock_loc_id") for row in rows])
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
                payload = self._kingdee_surplus_payload(
                    map_row, account, number, rows, stock_locations)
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
            payload = self._kingdee_surplus_payload(
                map_row, account, number, rows, stock_locations)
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

    def _kingdee_linked_issue_batch_flags(self, client, materials):
        """Whether each material of the transfer is batch managed in Kingdee.

        Odoo traces every material by lot while Kingdee only enables batch
        management on some materials: sending ``FLot`` for a material whose
        Kingdee master does not manage batches is refused by Save
        ("没有启用批号管理，不允许录入批号"). The flag comes from the account's own
        material master, so the payload follows the account and never the other
        way around.
        """
        self.ensure_one()
        numbers = sorted({number for number in materials if number})
        if not numbers:
            return {}

        def _in_clause(values):
            return ",".join("'%s'" % value.replace("'", "''") for value in values)

        flags = {}
        for row in client.iter_bill_query(
                MATERIAL_FORM_ID, MATERIAL_BATCH_QUERY_FIELDS,
                filter_string="FNumber in (%s)" % _in_clause(numbers),
                page_size=1000):
            number = str(row.get("FNumber") or "").strip()
            if not number:
                continue
            raw = row.get("FIsBatchManage")
            if isinstance(raw, str):
                managed = raw.strip().lower() in ("true", "1", "b", "yes")
            else:
                managed = bool(raw)
            flags[number] = managed
        return flags

    def _kingdee_linked_issue_stock(self, client, batch_managed=None):
        """Kingdee batch and stock-location id for each line of a linked issue.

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
        A material whose Kingdee master does not enable batch management gets an
        empty batch: the account does not know batches for it, and a line grouped
        only by different Odoo lots is one Kingdee line.
        The same stock row also gives the stock location (flex id) when the
        warehouse enables stock locations (02.04 requires a bin); the line then
        carries that bin instead of the converted default.
        """
        self.ensure_one()
        batch_managed = batch_managed or {}
        lines = self.move_line_ids.filtered(lambda line: line.quantity > 0)
        resolved_lots = {line.id: "" for line in lines}
        resolved_locations = {line.id: False for line in lines}
        base = {}
        materials, warehouses = set(), set()
        for line in lines:
            material = self._kd_product_number(line.product_id)
            warehouse = self._kd_stock_number(line.location_id)
            managed = batch_managed.get(material, True)
            base[line.id] = (
                material, warehouse, self._kd_stock_status(line.lot_id),
                self._kd_lot_number(line.lot_id), managed,
            )
            if warehouse:
                materials.add(material)
                warehouses.add(warehouse)
        if not materials or not warehouses:
            return resolved_lots, resolved_locations

        def _in_clause(values):
            return ",".join("'%s'" % value.replace("'", "''") for value in sorted(values))

        inventory = {}
        for row in client.iter_bill_query(
                INVENTORY_FORM_ID, INVENTORY_QUERY_FIELDS + ",FStockLocId",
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
            flex = row.get("FStockLocId")
            try:
                flex_id = int(flex) if str(flex or "").strip().isdigit() else False
            except (TypeError, ValueError):
                flex_id = False
            if not material or not warehouse or quantity <= 0:
                continue
            inventory.setdefault((material, warehouse), []).append({
                "lot": lot, "status": status, "quantity": quantity, "flex": flex_id,
            })

        missing = set()
        for line in lines:
            material, warehouse, status, odoo_lot, managed = base[line.id]
            rows = inventory.get((material, warehouse)) or []
            preferred = [row for row in rows if row["status"] == status] or rows
            if managed:
                matching = [
                    row for row in preferred
                    if odoo_lot and row["lot"] == odoo_lot
                ]
                candidates = matching or [row for row in preferred if row["lot"]]
                candidates.sort(
                    key=lambda row: (-row["quantity"], row["lot"], row["flex"] or 0))
                if candidates:
                    resolved_lots[line.id] = candidates[0]["lot"]
                    resolved_locations[line.id] = candidates[0]["flex"]
                elif material:
                    missing.add(material)
            else:
                candidates = [row for row in preferred if row["quantity"] > 0]
                candidates.sort(
                    key=lambda row: (-row["quantity"], row["flex"] or 0, row["lot"]))
                if candidates:
                    resolved_locations[line.id] = candidates[0]["flex"]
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
                material, _warehouse, _status, odoo_lot, managed = base[line.id]
                if managed and not resolved_lots[line.id]:
                    batches = unique_batches.get(material) or set()
                    resolved_lots[line.id] = (
                        next(iter(batches)) if len(batches) == 1 else odoo_lot)
        flex_ids = [value for value in resolved_locations.values() if value]
        if flex_ids:
            refs = self._kingdee_stock_location_refs(client, flex_ids)
            for line_id, flex_id in list(resolved_locations.items()):
                if flex_id and not refs.get(int(flex_id)):
                    resolved_locations[line_id] = False
        return resolved_lots, resolved_locations

    def _kingdee_linked_issue_lot_numbers(self, client, batch_managed=None):
        """Kingdee batch number sent for every line of a linked material issue."""
        return self._kingdee_linked_issue_stock(client, batch_managed)[0]

    def _kingdee_split_linked_issue(self, wanted, bom_rows):
        """Split the completed Odoo lines into Kingdee material issue and surplus.

        ``wanted`` holds one entry per (material list line, warehouse, batch,
        stock status): a material list line may therefore receive several rows
        when the transfer covers several batches or warehouses. The material
        issue takes at most the quantity the production material list still
        allows (``NoPickedQty``), allocated over the rows of the line in order;
        every quantity above it is returned as the lines of the direct transfer
        to the workshop store.
        """
        pick_rows = []
        surplus_rows = []
        by_entry = {}
        for info in wanted.values():
            by_entry.setdefault(info["entry_id"], []).append(info)
        for entry_id, items in by_entry.items():
            entry_row = bom_rows.get(entry_id) or items[0]["entry"]
            remaining = self._kingdee_ppbom_entry_allowance(entry_row)
            for info in items:
                quantity = info["quantity"]
                pick_qty = min(quantity, remaining) if remaining > QTY_EPSILON else 0.0
                remaining = max(0.0, remaining - pick_qty)
                surplus_qty = quantity - pick_qty
                warehouse, kingdee_lot, status = info["identity"]
                common = {
                    "entry_id": entry_id,
                    "entry": info["entry"],
                    "product": info["product"],
                    "lot": info["lot"],
                    "kingdee_lot": kingdee_lot,
                    "stock_loc_id": info.get("stock_loc_id"),
                    "uom": info["uom"],
                    "warehouse": warehouse,
                    "status": status,
                    "note": info["note"],
                }
                if pick_qty > QTY_EPSILON:
                    pick_rows.append(dict(common, quantity=pick_qty))
                if surplus_qty > QTY_EPSILON:
                    surplus_rows.append(dict(common, quantity=surplus_qty))
        return pick_rows, surplus_rows

    def _kingdee_linked_issue_new_entry(self, row, mo_number, account, stock_locations=None):
        """``PRD_PickMtrl`` entry added for an additional batch, warehouse or bin."""
        self.ensure_one()
        owner = self._kd_owner(account)
        owner_type = self._kd_owner_type(account)
        entry_id = row["entry_id"]
        entry = {
            "FMaterialId": self._kd_ref(self._kd_product_number(row["product"])),
            "FStockId": self._kd_ref(row["warehouse"]),
            "FStockStatusId": self._kd_ref(row["status"]),
            "FMoBillNo": mo_number,
            "FPPBomEntryId": int(entry_id) if str(entry_id).isdigit() else entry_id,
            "FOwnerTypeId": owner_type,
            "FAppQty": row["quantity"],
            "FActualQty": row["quantity"],
            "FUnitID": self._kd_ref(self._kd_uom_number(row["uom"])),
            "FBaseUnitId": self._kd_ref(self._kd_uom_number(row["product"].uom_id)),
            "FStockUnitId": self._kd_ref(self._kd_uom_number(row["uom"])),
            "FKeeperTypeId": self._kd_owner_type(account, keeper=True),
            "FKeeperId": owner,
            "FOwnerId": owner,
            "FParentOwnerTypeId": owner_type,
            "FParentOwnerId": owner,
        }
        if row.get("kingdee_lot"):
            entry["FLot"] = self._kd_ref(row["kingdee_lot"])
        stock_loc_id = row.get("stock_loc_id")
        parts = (stock_locations or {}).get(int(stock_loc_id)) if stock_loc_id else None
        if parts:
            entry["FStockLocId"] = self._kingdee_stock_location_value(
                "FStockLocId", parts)
        return entry

    def _kingdee_linked_issue_save_entries(self, client, mapping, target, pick_rows, mo, account):
        """Align the converted picking with the rows of this transfer.

        Existing entries are reused by their ``FEntryID`` (exact batch/warehouse
        match first); an additional batch or warehouse of the same material list
        line becomes a new entry. ``IsDeleteEntry`` removes the entries of the
        material list lines this transfer does not cover (a transfer may only
        cover the components supplied by the warehouse).
        """
        self.ensure_one()
        existing = list(target.get("Entity") or [])
        by_entry = {}
        for entry in existing:
            by_entry.setdefault(str(entry.get("PPBomEntryId")), []).append(entry)
        used = set()
        mo_number = self._kd_mo_number(mo)
        save_entries = []
        dimensions = set()
        for entry in existing:
            location = entry.get("StockLocId") or {}
            for key, value in location.items():
                if isinstance(value, dict) or value is None:
                    if key.startswith("F") and key[1:].isdigit():
                        dimensions.add("F" + key)
        stock_locations = self._kingdee_stock_location_refs(
            client, [row.get("stock_loc_id") for row in pick_rows],
            dimensions=sorted(dimensions) if dimensions else None)

        def _identity(entry):
            location = entry.get("StockLocId") or {}
            return (
                self._kingdee_dict_number(entry.get("StockId")),
                self._kingdee_dict_number(entry.get("StockStatusId")),
                self._kingdee_dict_number(entry.get("Lot")),
                int(location.get("Id") or 0) if isinstance(location, dict) else 0,
            )

        for row in pick_rows:
            entry_id = str(row["entry_id"])
            identity = (
                row["warehouse"], row["status"], row.get("kingdee_lot") or "",
                int(row.get("stock_loc_id") or 0),
            )
            candidates = [
                entry for entry in by_entry.get(entry_id, [])
                if entry.get("Id") not in used
            ]
            matching = [entry for entry in candidates if _identity(entry) == identity]
            base = matching[0] if matching else (candidates[0] if candidates else None)
            if base is None:
                save_entries.append(self._kingdee_linked_issue_new_entry(
                    row, mo_number, account, stock_locations))
                continue
            used.add(base.get("Id"))
            payload = {
                "FEntryID": base.get("Id"),
                "FAppQty": row["quantity"],
                "FActualQty": row["quantity"],
                "FStockId": self._kd_ref(row["warehouse"]),
                "FStockStatusId": self._kd_ref(row["status"]),
            }
            if row.get("kingdee_lot"):
                payload["FLot"] = self._kd_ref(row["kingdee_lot"])
            stock_loc_id = row.get("stock_loc_id")
            parts = (stock_locations or {}).get(int(stock_loc_id)) if stock_loc_id else None
            if parts:
                payload["FStockLocId"] = self._kingdee_stock_location_value(
                    "FStockLocId", parts)
            save_entries.append(payload)
        if not save_entries:
            raise UserError(_("The Kingdee issue has no entries to fill."))
        doc_date = self._kd_date(self.date_done)
        target_date = str(target.get("Date") or "")[:10]
        if target_date and doc_date and doc_date < target_date:
            # A transfer completed before the Kingdee production order existed
            # keeps the date of the converted copy: the account refuses a
            # material issue dated before the order release date.
            doc_date = target_date
        client.save(mapping.form_id, {
            "FID": target["Id"], "FDate": doc_date,
            "FEntity": save_entries,
        }, res_record=self, IsDeleteEntry="True")

    def _kingdee_verify_linked_issue_entries(self, target, pick_rows):
        """Check the converted picking lines against the rows sent."""
        entries = list(target.get("Entity") or [])
        if len(entries) != len(pick_rows):
            raise UserError(_(
                "The Kingdee issue holds %(read)s lines instead of %(expected)s.",
            ) % {"read": len(entries), "expected": len(pick_rows)})
        expected = {}
        for row in pick_rows:
            key = (
                str(row["entry_id"]), row["warehouse"], row["status"],
                row.get("kingdee_lot") or "",
                int(row.get("stock_loc_id") or 0),
            )
            expected[key] = expected.get(key, 0.0) + row["quantity"]
        actual = {}
        for entry in entries:
            location = entry.get("StockLocId") or {}
            key = (
                str(entry.get("PPBomEntryId")),
                self._kingdee_dict_number(entry.get("StockId")),
                self._kingdee_dict_number(entry.get("StockStatusId")),
                self._kingdee_dict_number(entry.get("Lot")),
                int(location.get("Id") or 0) if isinstance(location, dict) else 0,
            )
            actual[key] = actual.get(key, 0.0) + float(entry.get("ActualQty") or 0.0)
        if set(expected) != set(actual) or any(
                abs(expected[key] - actual[key]) > 1e-6 for key in expected):
            raise UserError(_(
                "The Kingdee issue quantities, warehouses or batches do not match "
                "the transfer."))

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
        lines = self.move_line_ids.filtered(lambda move_line: move_line.quantity > 0)
        if not lines:
            raise UserError(_("The transfer has no completed quantities to push."))
        materials = {
            self._kd_product_number(line.product_id)
            for line in lines if line.product_id
        }
        batch_managed = self._kingdee_linked_issue_batch_flags(client, materials)
        kingdee_lots, stock_locations = self._kingdee_linked_issue_stock(
            client, batch_managed)
        entries_by_key = {}
        for row in bom.get("PPBomEntry", []):
            key = (
                (row.get("MaterialID") or {}).get("Number"),
                (row.get("UnitID") or {}).get("Number"),
            )
            entries_by_key.setdefault(key, []).append(row)
        allocated_by_entry = {}
        wanted = {}
        missing_batches = set()
        for line in lines:
            material = self._kd_product_number(line.product_id)
            unit = self._kd_uom_number(line.product_uom_id)
            matches = entries_by_key.get((material, unit)) or []
            if not matches:
                raise UserError(_("The Kingdee material list has no entry for %s.", material))
            warehouse = self._kd_stock_number(line.location_id)
            if not warehouse:
                raise UserError(_(
                    "The source location of %s has no Kingdee warehouse number.", material))
            managed = batch_managed.get(material, True)
            odoo_lot = self._kd_lot_number(line.lot_id)
            kingdee_lot = (kingdee_lots.get(line.id) or "") if managed else ""
            if managed and not kingdee_lot:
                missing_batches.add(material)
                continue
            stock_loc_id = stock_locations.get(line.id) or False
            identity = (warehouse, kingdee_lot, self._kd_stock_status(line.lot_id))
            note = (getattr(line.move_id, "reference", "") or line.move_id.origin
                    or "")
            if len(matches) == 1:
                allocations = [(str(matches[0]["Id"]), matches[0], line.quantity)]
            else:
                ordered = sorted(matches, key=lambda row: int(row.get("Id") or 0))
                remaining = line.quantity
                allocations = []
                for entry_row in ordered:
                    entry_id = str(entry_row["Id"])
                    allowance = self._kingdee_ppbom_entry_allowance(entry_row)
                    used = allocated_by_entry.get(entry_id, 0.0)
                    available = max(0.0, allowance - used)
                    if available <= QTY_EPSILON:
                        continue
                    take = min(remaining, available)
                    if take > QTY_EPSILON:
                        allocations.append((entry_id, entry_row, take))
                        allocated_by_entry[entry_id] = used + take
                        remaining -= take
                    if remaining <= QTY_EPSILON:
                        break
                if remaining > QTY_EPSILON:
                    last_row = ordered[-1]
                    entry_id = str(last_row["Id"])
                    allocations.append((entry_id, last_row, remaining))
                    allocated_by_entry[entry_id] = (
                        allocated_by_entry.get(entry_id, 0.0) + remaining)
            for entry_id, entry_row, quantity in allocations:
                key = (entry_id, identity, stock_loc_id)
                info = wanted.get(key)
                if not info:
                    wanted[key] = {
                        "entry_id": entry_id,
                        "entry": entry_row,
                        "identity": identity,
                        "quantity": quantity,
                        "product": line.product_id,
                        "lot": line.lot_id,
                        "kingdee_lot": kingdee_lot,
                        "stock_loc_id": stock_loc_id,
                        "uom": line.product_uom_id or line.product_id.uom_id,
                        "note": note,
                    }
                else:
                    info["quantity"] += quantity
        if missing_batches:
            raise UserError(_(
                "These Kingdee materials are batch managed but the transfer has no "
                "batch for them: %s.",
            ) % ", ".join(sorted(missing_batches)))
        if not wanted:
            raise UserError(_("The transfer has no completed quantities to push."))
        pick_rows, surplus_rows = self._kingdee_split_linked_issue(wanted, bom_rows)
        surplus_map = self._kingdee_surplus_mapping() if surplus_rows \
            else self.env["sn.wsd.kingdee.bill.map"]
        if surplus_rows:
            self._kingdee_surplus_check_ready(surplus_rows, surplus_map)

        account = self._kd_account()
        pick_total = 0.0
        pick_values = {}
        if pick_rows:
            if self.kingdee_master_id:
                target = client.get_response_data(client.view(
                    mapping.form_id, record_id=self.kingdee_master_id, res_record=self,
                ))
            else:
                source_entry_ids = list(dict.fromkeys(
                    row["entry_id"] for row in pick_rows))
                target = self._kingdee_convert_manufacturing(
                    client, "PRD_PPBOM", source_id, source_entry_ids,
                    "PRD_PPBOM2PICKMTRL_NORMAL", mapping.form_id,
                )
            if target.get("DocumentStatus") in ("A", "D", "Z"):
                self._kingdee_linked_issue_save_entries(
                    client, mapping, target, pick_rows, mo, account)
                target = client.get_response_data(client.view(
                    mapping.form_id, record_id=str(target["Id"]), res_record=self,
                ))
            self._kingdee_verify_linked_issue_entries(target, pick_rows)
            pick_total = sum(row["quantity"] for row in pick_rows)
            pick_values = self._kingdee_finish_manufacturing(
                client, mapping, target, pick_total,
            )

        surplus_total = 0.0
        surplus_values = {}
        if surplus_rows:
            number = self._kingdee_surplus_number_allocate(surplus_map)
            surplus_values = self._kingdee_push_surplus_transfer(
                client, surplus_map, account, number, surplus_rows,
            )
            surplus_total = sum(row["quantity"] for row in surplus_rows)

        total = pick_total + surplus_total
        now = fields.Datetime.now()
        if pick_rows:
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

    def _kingdee_return_source_receipts(self):
        """Receipt pickings whose receive notice a return changes."""
        self.ensure_one()
        receipts = self.env["stock.picking"]
        visited = set()
        stack = [
            move.origin_returned_move_id for move in self.move_ids
            if move.origin_returned_move_id]
        while stack:
            move = stack.pop()
            if not move or move.id in visited:
                continue
            visited.add(move.id)
            picking = move.picking_id
            if picking:
                try:
                    kind = picking._kingdee_picking_kind()
                except Exception:  # noqa: BLE001 - a non-pushed type ends the path
                    kind = False
                if kind in ("receive_bill", "subcontract_receive_bill"):
                    receipts |= picking
                elif kind in ("receipt", "subcontract_receipt"):
                    try:
                        receipts |= picking._kingdee_reception_receipt_pickings()
                    except Exception:  # noqa: BLE001
                        pass
            if move.origin_returned_move_id:
                stack.append(move.origin_returned_move_id)
            stack.extend(move.move_orig_ids)
        if self.return_id:
            picking = self.return_id
            try:
                kind = picking._kingdee_picking_kind()
            except Exception:  # noqa: BLE001
                kind = False
            if kind in ("receive_bill", "subcontract_receive_bill"):
                receipts |= picking
            elif kind in ("receipt", "subcontract_receipt"):
                try:
                    receipts |= picking._kingdee_reception_receipt_pickings()
                except Exception:  # noqa: BLE001
                    pass
        return receipts

    def _kingdee_resync_returned_receipts(self):
        """Update the Kingdee receive notice after returned goods change it."""
        self.ensure_one()
        receipts = self._kingdee_return_source_receipts().filtered(
            lambda receipt: receipt._kingdee_primary_known()
            and not receipt.kingdee_skip_push
            and not receipt._kingdee_is_cancelled())
        if not receipts:
            return False
        ids = receipts.ids
        registry = self.env.registry

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    pending = env["stock.picking"].browse(ids).filtered(
                        lambda receipt: receipt._kingdee_primary_known()
                        and not receipt.kingdee_skip_push
                        and not receipt._kingdee_is_cancelled())
                    if pending:
                        pending._kingdee_push_records()
            except Exception:  # noqa: BLE001 - never break the return validation
                _logger.exception(
                    "Deferred Kingdee receive notice resync failed for %s", ids)

        self.env.cr.postcommit.add(_run)
        return True

    def button_validate(self):
        """Push the transfer to Kingdee once it is done."""
        reopened = self.filtered(lambda p: p.state != "done" and p.sn_reversal_history_ids)
        result = super().button_validate()
        reopened.filtered(lambda p: p.state == "done").write({
            "kingdee_sync_state": "not_synced",
            "kingdee_push_attempts": 0,
            "kingdee_next_retry_at": False,
        })
        done = self.filtered(lambda p: p.state == "done")
        for picking in done:
            picking._kingdee_resync_returned_receipts()
        done._kingdee_auto_push()
        return result
