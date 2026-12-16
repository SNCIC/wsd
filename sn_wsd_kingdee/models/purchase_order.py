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

from odoo import _, models


class PurchaseOrder(models.Model):
    """A purchase order of the MES, pushed as ``PUR_PurchaseOrder``."""

    _name = "purchase.order"
    _inherit = ["purchase.order", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "purchase_order"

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

    def _kingdee_bill_parts(self, kind, map_row, account):
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDate", self._kd_date(self.date_order or self.date_approve))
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
            self._kd_put(entry, "FDeliveryDate", self._kd_date(
                line.date_planned or self.date_order))
            entry["FEntryNote"] = self._kd_note_text()
            entries.append(entry)
        self._kd_put(header, "FPOOrderEntry", entries)
        return header

    def _kingdee_bill_required_settings(self):
        return [
            (_("supplier"), self.partner_id and self._kd_partner_number(
                self.partner_id, "supplier")),
        ]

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
