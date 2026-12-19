# -*- coding: utf-8 -*-
"""Purchase orders pushed to ``PUR_PurchaseOrder``.

The account requires twelve values on a standard purchase order and four of them
are its own data: the purchase organization, the supplier number, the bill type
(``CGDD01_SYS`` standard) and the business type (``CG`` standard). The three
entities of the object are used as the account expects them:

``FBillHead``
    flat fields (date, organization, supplier, bill type, business type);
``FPOOrderFinance``
    the settlement currency and the pricing point, one per document;
``FPOOrderEntry``
    one row per order line, with the three units the account insists on (purchase,
    pricing and stock unit), the tax rate and the amount.

The tax rate is computed from the taxes of the Odoo line, so an account that books
the purchase tax from the line rate gets the same figure as the order. The prices,
however, are read from the amounts of the line and not from its unit price: this
database records its purchase prices **tax included**, so ``price_unit`` already
carries the tax and sending it as the tax excluded price of the account books the
tax twice (the P00270 case, see docs/kingdee-接入SOP.md).
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class PurchaseOrder(models.Model):
    """A purchase order of the MES, pushed as ``PUR_PurchaseOrder``."""

    _name = "purchase.order"
    _inherit = ["purchase.order", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "purchase_order"

    # Header fields the Kingdee payload reads: a write of one of them on an order
    # the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "partner_id", "currency_id", "date_order", "date_approve",
        "company_id", "user_id", "order_line",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new order the way the Kingdee account does."""
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=vals.get("date_approve") or vals.get("date_order"),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = sum(self.order_line.mapped("product_qty"))
        amount = sum(self.order_line.mapped("price_subtotal"))
        return quantity, amount

    def _kingdee_bill_amounts(self):
        """Amount without tax and amount with tax of the whole order."""
        self.ensure_one()
        return (
            sum(self.order_line.mapped("price_subtotal")),
            sum(self.order_line.mapped("price_total")),
        )

    def _kingdee_readback_amounts(self, data):
        """Amounts the account holds on the lines of the order.

        ``Amount`` is the amount without tax and ``AllAmount`` the amount with tax,
        the two figures the push writes on every line.
        """
        entries = data.get("POOrderEntry") or data.get("FPOOrderEntry") or []
        if not entries:
            return None, None
        return (
            sum(entry.get("Amount") or 0.0 for entry in entries),
            sum(entry.get("AllAmount") or 0.0 for entry in entries),
        )

    def _kingdee_bill_unit_prices(self):
        """Prices of the order lines in the order they are sent."""
        self.ensure_one()
        return [
            self._kd_line_unit_prices(line, line.product_qty)
            for line in self.order_line if line.product_qty
        ]

    def _kingdee_bill_tax_rates(self):
        """Tax rates of the lines that are sent, in the order they are sent."""
        self.ensure_one()
        return [
            self._kingdee_tax_rate(line)
            for line in self.order_line if line.product_qty
        ]

    def _kingdee_readback_tax_rates(self, data):
        """Tax rates the account holds on the lines of the order."""
        entries = data.get("POOrderEntry") or data.get("FPOOrderEntry") or []
        if not entries:
            return None
        ordered = sorted(entries, key=lambda entry: entry.get("Seq") or 0)
        return [
            self._kd_readback_float(entry, "FEntryTaxRate", "TaxRate")
            for entry in ordered
        ]

    def _kingdee_readback_unit_prices(self, data):
        """Prices the account holds on the lines of the order."""
        entries = data.get("POOrderEntry") or data.get("FPOOrderEntry") or []
        if not entries:
            return None
        ordered = sorted(entries, key=lambda entry: entry.get("Seq") or 0)
        return [
            (
                self._kd_readback_float(entry, "Price", "FPrice"),
                self._kd_readback_float(entry, "TaxPrice", "FTaxPrice"),
            )
            for entry in ordered
        ]

    def _kingdee_bill_entry_materials(self):
        """Materials of the lines that are sent, with the code they mirror."""
        self.ensure_one()
        entries = []
        for line in self.order_line:
            if not line.product_qty:
                continue
            product = line.product_id
            entries.append((
                product.display_name,
                self._kd_product_number(product),
                (product.default_code or "").strip(),
            ))
        return entries

    def _kingdee_bill_entry_count(self):
        """Lines the order is sent with: the ones carrying a quantity."""
        self.ensure_one()
        return len([line for line in self.order_line if line.product_qty])

    def _kingdee_readback_entry_count(self, data):
        """Lines the account holds on the order."""
        return len(data.get("POOrderEntry") or data.get("FPOOrderEntry") or [])

    def _kingdee_tax_rate(self, line):
        """Tax rate in percent of an order line (0 when it carries no tax)."""
        rate = 0.0
        for tax in line.tax_ids:
            if tax.amount_type == "percent":
                rate += tax.amount
        return rate

    def _kd_purchase_date(self, value):
        """Business date of a purchase datetime in the local ledger timezone.

        Odoo stores datetimes in UTC while the operators plan in their own
        timezone: a date-only planning date (for example one created by the
        purchase request wizard) is stored as local midnight, which in UTC falls
        on the previous day. Formatting the raw UTC value sent a delivery date
        one day earlier than the date the buyer saw (P00377). Background pushes
        run as the superuser without a timezone, so the order's user timezone is
        the fallback instead of ``env.tz``.
        """
        if not value:
            return ""
        tz_name = (
            self.env.context.get("tz")
            or (self.user_id.partner_id.tz if self.user_id else False)
            or (self.create_uid.partner_id.tz if self.create_uid else False)
            or "Asia/Shanghai"
        )
        local_value = fields.Datetime.context_timestamp(
            self.with_context(tz=tz_name), value)
        return local_value.strftime("%Y-%m-%d")

    def _kingdee_delivery_date(self, line, purchase_date):
        """Delivery date of an order line, never before the purchase date.

        Kingdee refuses to save a purchase order whose entry delivery date is
        earlier than the document date (``FDeliveryDate < FDate``). Odoo allows
        a planned date before the confirmation date (an overdue purchase
        request, for example), so the payload falls back to the purchase date
        when the line is earlier.
        """
        planned_date = self._kd_purchase_date(
            line.date_planned or self.date_approve or self.date_order)
        if purchase_date and planned_date:
            return max(planned_date, purchase_date)
        return planned_date or purchase_date

    def _kingdee_bill_parts(self, kind, map_row, account):
        header = {"FBillNo": self._kingdee_number()}
        # ``date_order`` is the RFQ deadline (Order Deadline) in Odoo 19, not the
        # purchase date: ``date_approve`` is the date the order was confirmed and
        # is the purchase date the account expects (P00270, P00280).
        purchase_date = self._kd_purchase_date(
            self.date_approve or self.date_order or fields.Datetime.now())
        self._kd_put(header, "FDate", purchase_date)
        self._kd_put(header, "FPurchaseOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBillTypeID", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FBusinessType", (map_row.business_type or "").strip())
        # The buyer of the order, as the account staffs it: an employee (BD_Empinfo),
        # not a user, so an operator who has no Kingdee login can still be named. This
        # account does not write the field back yet (measured on P00283: the payload
        # carried CG0005 and the bill stayed empty), so the creator is the operator a
        # reader sees.
        self._kd_put(header, "FPurchaserId", self._kd_ref(
            self._kd_employee_number(getattr(self.user_id, "employee_id", False))))
        self._kd_put(header, "FSupplierId", self._kd_ref(
            self._kd_partner_number(self.partner_id, "supplier")))
        header["FPOOrderFinance"] = {
            "FSettleCurrId": self._kd_ref(self._kd_currency_number(self.currency_id)),
            "FPriceTimePoint": "1",
        }
        entries = []
        for line in self.order_line:
            if not line.product_qty:
                continue
            entry = {}
            self._kd_put(entry, "FMaterialId",
                         self._kd_ref(self._kd_product_number(line.product_id)))
            entry["FQty"] = line.product_qty
            uom_number = self._kd_uom_number(line.product_uom_id)
            self._kd_put(entry, "FUnitId", self._kd_ref(uom_number))
            self._kd_put(entry, "FPriceUnitId", self._kd_ref(uom_number))
            self._kd_put(entry, "FStockUnitID", self._kd_ref(uom_number))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(line.product_id.uom_id)))
            self._kd_put(entry, "FEntrySettleOrgId", self._kd_ref(self._kd_org("create")))
            price, tax_price = self._kd_line_unit_prices(line, line.product_qty)
            entry["FPrice"] = price
            rate = self._kingdee_tax_rate(line)
            # Both figures are sent even when the line carries no tax: the account
            # treats an omitted FTaxPrice as zero, so a tax-free line (rate 0) was
            # shown with an empty tax included price although that price equals the
            # tax excluded one (P00364).
            entry["FEntryTaxRate"] = rate
            entry["FTaxPrice"] = tax_price
            entry["FEntryAmount"] = line.price_subtotal
            entry["FAllAmount"] = line.price_total
            self._kd_put(
                entry, "FDeliveryDate",
                self._kingdee_delivery_date(line, purchase_date))
            entry["FEntryNote"] = self._kd_note_text()
            entries.append(entry)
        self._kd_put(header, "FPOOrderEntry", entries)
        return header

    def _kingdee_bill_required_settings(self):
        return [
            (_("supplier"), self.partner_id and self._kd_partner_number(
                self.partner_id, "supplier")),
        ]

    def _kingdee_is_existing_document(self):
        """Whether the account already holds a copy of this order."""
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip()
        )

    def _kingdee_prepare_existing_document(self, client, map_row, number):
        """Un-close and un-audit the copy before saving an update.

        Kingdee refuses a Save on an audited or a closed purchase order. A copy
        that was closed is re-opened first; an audited one is un-audited so the
        Save lands the new prices, tax rates and amounts. The document is audited
        again by the push itself (``auto_audit``). A failed un-audit re-closes the
        copy it had re-opened, so the account is left as it was found.
        """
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
                "Kingdee or cancel it in Odoo before updating it.",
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

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in self._kingdee_change_watched_fields)):
            orders = self.filtered(
                lambda order: order.state in ("purchase", "done"))
            if orders:
                orders._kingdee_mark_modified()
        return result

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def button_confirm(self):
        """Push the order to Kingdee once it is confirmed.

        With a two or three step validation the confirmation only moves the order
        to "to approve", so this hook stays silent there and the approval below
        does the push.
        """
        result = super().button_confirm()
        self.filtered(lambda order: order.state == "purchase")._kingdee_auto_push()
        return result

    def button_approve(self, force=False):
        """Push the order once the approval makes it a purchase order.

        A company with at least two validation steps confirms the order into
        ``to approve`` and only the approval turns it into a purchase order: the
        document of P00327 sat outside the account for forty minutes because the
        push hung on the confirmation alone (see docs/kingdee-接入SOP.md).
        """
        result = super().button_approve(force=force)
        self.filtered(lambda order: order.state == "purchase")._kingdee_auto_push()
        return result

    def button_cancel(self):
        """Settle the copy of the order in Kingdee when it is cancelled.

        A cancelled order must not survive audited in the account: the purchase
        staff would keep receiving against it and the finance team would book the
        bill. The call runs inside the transaction of the cancellation, so an
        account that refuses (a receipt or a bill already exists) rolls the
        cancellation back instead of leaving the two systems apart.
        """
        result = super().button_cancel()
        self._kingdee_auto_cancel()
        return result

    def button_draft(self):
        """Reopen the copy of the order in Kingdee when the order goes back to draft."""
        result = super().button_draft()
        self.filtered(
            lambda order: order.kingdee_sync_state == "cancelled"
        )._kingdee_auto_reopen()
        return result

    def _kingdee_is_cancelled(self):
        """A cancelled order is never pushed (its copy is voided instead)."""
        return self.state == "cancel"


class PurchaseOrderLine(models.Model):
    """A purchase order line: its price, tax or date changes the order payload."""

    _inherit = "purchase.order.line"

    # Fields the purchase order payload reads from a line (the two display price
    # fields belong to sn_wsd_purchase: editing them rewrites price_unit).
    _kingdee_change_watched_fields = (
        "product_id", "product_qty", "product_uom_id", "price_unit", "tax_ids",
        "discount", "date_planned", "price_unit_tax_included",
        "price_unit_tax_excluded",
    )

    def _kingdee_mark_orders_modified(self):
        orders = self.mapped("order_id").filtered(
            lambda order: order.state in ("purchase", "done"))
        if orders:
            orders._kingdee_mark_modified()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            changed = lines.filtered(
                lambda line: not line.display_type
                and (line.product_id or line.product_qty))
            changed._kingdee_mark_orders_modified()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in self._kingdee_change_watched_fields)):
            self._kingdee_mark_orders_modified()
        return result

    def unlink(self):
        orders = self.mapped("order_id").filtered(
            lambda order: order.state in ("purchase", "done"))
        result = super().unlink()
        if orders and not self.env.context.get("sn_kingdee_syncing"):
            orders._kingdee_mark_modified()
        return result
