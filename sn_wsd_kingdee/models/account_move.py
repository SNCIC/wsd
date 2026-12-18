# -*- coding: utf-8 -*-
"""Vendor bills pushed to Kingdee as expense payables (``AP_Payable`` / ``YFD02_SYS``).

The account keeps its expense accrual as an **expense payable bill**: a 费用应付单
of ``AP_Payable`` with bill type ``YFD02_SYS``, business type ``FY``, the supplier
and its expense items (``BD_Expense``) booked to the cost departments. Odoo keeps
the accounting side on its native vendor bill (``account.move`` with
``move_type in ('in_invoice', 'in_refund')``): the posted journal entries, taxes,
payment terms, multi-currency and multi-company handling are the official ones,
and this adapter only maps the bill to the Kingdee document and reads it back.

What makes a bill an expense payable:

* it is a vendor bill or vendor credit note;
* ``sn_kingdee_payable_type`` is ``expense`` (the Expense Payables menu sets it
  when a bill is created; historical and standard bills stay ``none``);
* it carries no purchase order or receipt lines: a standard payable bill from a
  receipt/order is booked by the account from that document and is not an
  expense accrual (``_kingdee_has_standard_source()``).

Payload layout measured on the account metadata (``AP_Payable``):

``FBillHead``
    flat header (date, due date, supplier, currency, bill type, business type,
    accrual type, checkboxes, invoice status/number, remark);
``FsubHeadFinc``
    settlement method, standard currency, exchange type/rate, due-date
    calculation date and the amounts;
``FEntityDetail``
    one row per expense line: expense item (``FCOSTID``), optional material,
    pricing unit, quantity, prices/amounts, tax rate, cost department;
``FEntityPlan``
    payment schedule derived from the payment term lines of the posted bill.

The account's View returns entries under ``AP_PAYABLEENTRY`` with property names
(``TaxPrice``, ``EntryTaxRate``, ``Comment`` ...) while BillQuery fields carry
the ``F`` prefix; the read-back hooks below read the View shape.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

# Exchange type of the account: 1 / HLTX01_SYS (固定汇率). Measured on the
# account's existing AP_Payable bills (ExchangeType Id 1, Number HLTX01_SYS).
KINGDEE_EXCHANGE_TYPE = "HLTX01_SYS"

# Fields of a vendor bill the adapter reads; a write of one of them on a posted,
# already pushed bill flags the Kingdee copy as out of date.
_KINGDEE_BILL_WATCHED_FIELDS = (
    "partner_id", "currency_id", "invoice_date", "invoice_date_due",
    "invoice_payment_term_id", "invoice_currency_rate", "narration", "ref",
    "sn_kingdee_payable_type", "sn_accrual_type", "sn_settle_type_id",
    "sn_invoice_status", "sn_invoice_number", "sn_price_tax_included",
    "sn_price_excluded_tax", "sn_tax_in_cost", "sn_generate_plan_by_cost_item",
    "sn_purchaser_id", "sn_purchase_dept_id", "sn_remark",
)

# Line fields the payload reads.
_KINGDEE_LINE_WATCHED_FIELDS = (
    "sn_expense_item_id", "sn_cost_department_id", "sn_include_cost",
    "product_id", "product_uom_id", "quantity", "price_unit", "discount",
    "tax_ids", "name", "account_id",
)


class AccountMove(models.Model):
    """A vendor bill pushed as an expense payable bill of the account."""

    _name = "account.move"
    _inherit = ["account.move", "sn.wsd.kingdee.bill.mixin"]

    sn_kingdee_payable_type = fields.Selection(
        selection=[
            ("none", "Do Not Push"),
            ("expense", "Expense Payable"),
        ],
        string="Kingdee Payable Type",
        default="none",
        required=True,
        copy=False,
        help="Expense Payable pushes this vendor bill to Kingdee as a 费用应付单 "
             "(AP_Payable, bill type YFD02_SYS). Do Not Push leaves it out, as for "
             "historical bills and bills created from purchase orders or receipts.",
    )
    sn_accrual_type = fields.Selection(
        selection=[
            ("1", "Business Payable"),
            ("2", "Estimated Payable"),
            ("3", "Financial Payable"),
        ],
        string="Accrual Type",
        default="1",
        required=True,
        copy=False,
    )
    sn_settle_type_id = fields.Many2one(
        comodel_name="sn.wsd.kingdee.settle.type",
        string="Settlement Method",
        ondelete="restrict",
        copy=False,
        help="Settlement method sent in the finance block (FSettleTypeID). Empty: "
             "the settlement method of the supplier is used.",
    )
    sn_invoice_status = fields.Selection(
        selection=[
            ("0", "Not Invoiced, Not Paid"),
            ("1", "Invoiced, Not Paid"),
            ("2", "Expense Type"),
        ],
        string="Invoice Status",
        copy=False,
        help="Invoice status of the expense payable (F_QNBG_Combo). Empty leaves "
             "the field empty in Kingdee.",
    )
    sn_invoice_number = fields.Char(
        string="Invoice Number", copy=False,
        help="Invoice number stored on the payable (F_QNBG_Text).",
    )
    sn_price_tax_included = fields.Boolean(
        string="Enter Price Tax Included", default=True, copy=False,
        help="FISTAX: the unit price is entered tax included.",
    )
    sn_price_excluded_tax = fields.Boolean(
        string="Price Excludes Tax", default=True, copy=False,
        help="FISPRICEEXCLUDETAX: the price is booked outside the tax.",
    )
    sn_tax_in_cost = fields.Boolean(
        string="Tax Included in Cost", default=False, copy=False,
        help="FISTAXINCOST: the tax is capitalised in the cost.",
    )
    sn_generate_plan_by_cost_item = fields.Boolean(
        string="Generate Plan by Expense Item", default=False, copy=False,
        help="FIsGeneratePlanByCostItem: the payment plan is generated per expense "
             "item.",
    )
    sn_purchaser_id = fields.Many2one(
        comodel_name="hr.employee", string="Purchaser", copy=False,
        help="Optional buyer (FPURCHASERID). Empty in the account's payable bills.",
    )
    sn_purchase_dept_id = fields.Many2one(
        comodel_name="hr.department", string="Purchase Department", copy=False,
        help="Optional purchase department (FPURCHASEDEPTID). Empty in the account's "
             "payable bills.",
    )
    sn_remark = fields.Text(
        string="Kingdee Remark", copy=False,
        help="Free text sent as the header remark (FAP_Remark). When empty the "
             "bill's internal note (narration) is sent instead.",
    )
    sn_payment_plan_preview = fields.Text(
        string="Payment Schedule",
        compute="_compute_sn_payment_plan_preview",
        help="Read-only preview of the payment plan sent to Kingdee.",
    )

    # ------------------------------------------------------------------
    # Kind and eligibility
    # ------------------------------------------------------------------
    def _kingdee_bill_kind(self):
        self.ensure_one()
        if not self._kingdee_is_expense_payable():
            raise UserError(_(
                "%(document)s is not an expense payable for Kingdee. Use a vendor "
                "bill or vendor credit note, set Kingdee Payable Type to Expense "
                "Payable, and remove its purchase order or receipt lines.",
            ) % {"document": self.display_name})
        return "expense_payable"

    def _kingdee_is_expense_payable(self):
        self.ensure_one()
        return (
            self.move_type in ("in_invoice", "in_refund")
            and self.sn_kingdee_payable_type == "expense"
            and not self._kingdee_has_standard_source()
        )

    def _kingdee_has_standard_source(self):
        """Whether the bill bills a purchase order or a receipt line."""
        self.ensure_one()
        lines = self.invoice_line_ids
        if any(getattr(line, "purchase_line_id", False) for line in lines):
            return True
        if "sn_stock_move_id" in lines._fields and any(
                line.sn_stock_move_id for line in lines):
            return True
        return False

    def _kingdee_is_cancelled(self):
        return self.state == "cancel"

    def _kingdee_note_trace(self):
        """The header remark is a business field; an empty one stays empty."""
        return False

    def _kingdee_sent_lines(self):
        self.ensure_one()
        return self.invoice_line_ids.filtered(
            lambda line: line.display_type in (False, "product"))

    # ------------------------------------------------------------------
    # Company values and settings
    # ------------------------------------------------------------------
    def _kingdee_company_currency(self):
        self.ensure_one()
        return self.company_id.currency_id or self.env.company.currency_id

    def _kingdee_company_amount(self, amount):
        """Convert an amount of the bill currency into the company currency."""
        self.ensure_one()
        company_currency = self._kingdee_company_currency()
        if not amount or not self.currency_id or self.currency_id == company_currency:
            return amount
        return self.currency_id._convert(
            amount, company_currency, self.company_id,
            self.invoice_date or fields.Date.context_today(self))

    def _kingdee_exchange_rate(self, date):
        """Company currency units per one unit of the bill currency."""
        self.ensure_one()
        company_currency = self._kingdee_company_currency()
        if not self.currency_id or self.currency_id == company_currency:
            return 1.0
        return self.env["res.currency"]._get_conversion_rate(
            self.currency_id, company_currency, self.company_id,
            date or fields.Date.context_today(self))

    def _kingdee_pay_condition_number(self):
        self.ensure_one()
        partner = self.partner_id
        term = self.invoice_payment_term_id or (
            partner.property_supplier_payment_term_id if partner else False)
        return (getattr(term, "kingdee_pay_condition_number", "") or "").strip()

    def _kingdee_settle_type_number(self):
        self.ensure_one()
        partner = self.partner_id
        settle_type = self.sn_settle_type_id or (
            partner.kingdee_settle_type_id if partner else False)
        return (getattr(settle_type, "kingdee_number", "") or "").strip()

    def _kingdee_remark_text(self):
        self.ensure_one()
        remark = (self.sn_remark or "").strip()
        if remark:
            return remark
        if self.narration:
            return html2plaintext(self.narration).strip()
        return ""

    @api.depends("invoice_payment_term_id", "invoice_date", "invoice_date_due",
                 "currency_id", "amount_total", "state")
    def _compute_sn_payment_plan_preview(self):
        for move in self:
            lines = move.line_ids.filtered(
                lambda line: line.display_type == "payment_term")
            rows = []
            for line in lines:
                due = line.date_maturity or move.invoice_date_due
                amount = abs(line.amount_currency or line.balance or 0.0)
                rows.append("%s: %s" % (
                    fields.Date.to_string(due) if due else "",
                    move.currency_id.round(amount) if move.currency_id else amount,
                ))
            if not rows:
                due = move.invoice_date_due or move.invoice_date
                if due or move.amount_total:
                    rows.append("%s: %s" % (
                        fields.Date.to_string(due) if due else "",
                        move.currency_id.round(move.amount_total) if move.currency_id else move.amount_total,
                    ))
            move.sn_payment_plan_preview = "\n".join(rows)

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def _kingdee_line_tax_rate(self, line):
        rate = 0.0
        for tax in line.tax_ids:
            if tax.amount_type == "percent":
                rate += tax.amount
        return rate

    def _kingdee_plan_entries(self, due_date, amount_total, base_total):
        self.ensure_one()
        plan_lines = self.line_ids.filtered(
            lambda line: line.display_type == "payment_term")
        entries = []
        total_for_ratio = abs(amount_total or 0.0)
        for line in plan_lines:
            currency_amount = self.currency_id.round(
                abs(line.amount_currency or 0.0) or abs(line.balance or 0.0))
            base_amount = self._kingdee_company_currency().round(
                abs(line.balance or 0.0))
            entry = {
                "FENDDATE": self._kd_date(line.date_maturity or due_date),
                "FPAYAMOUNTFOR": currency_amount,
                "FPAYAMOUNT": base_amount,
            }
            if total_for_ratio:
                entry["FPAYRATE"] = round(100.0 * currency_amount / total_for_ratio, 6)
            entries.append(entry)
        if not entries:
            entries.append({
                "FENDDATE": self._kd_date(due_date),
                "FPAYAMOUNTFOR": amount_total,
                "FPAYAMOUNT": base_total,
                "FPAYRATE": 100.0,
            })
        return entries

    def _kingdee_bill_parts(self, kind, map_row, account):
        self.ensure_one()
        invoice_date = self.invoice_date or fields.Date.context_today(self)
        due_date = self.invoice_date_due or invoice_date
        partner = self.partner_id
        org = self._kd_org("create")
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDATE", self._kd_date(invoice_date))
        self._kd_put(header, "FENDDATE_H", self._kd_date(due_date))
        self._kd_put(header, "FSETTLEORGID", self._kd_ref(org))
        self._kd_put(header, "FPURCHASEORGID", self._kd_ref(org))
        self._kd_put(header, "FPAYORGID", self._kd_ref(org))
        self._kd_put(header, "FSUPPLIERID", self._kd_ref(
            self._kd_partner_number(partner, "supplier")))
        self._kd_put(header, "FCURRENCYID", self._kd_ref(
            self._kd_currency_number(self.currency_id)))
        self._kd_put(header, "FBillTypeID", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FBUSINESSTYPE", (map_row.business_type or "FY").strip())
        pay_condition = self._kingdee_pay_condition_number()
        if pay_condition:
            header["FPayConditon"] = {"FNumber": pay_condition}
        header["FSetAccountType"] = self.sn_accrual_type or "1"
        # Booleans are always sent: _kd_put skips False, and the account would
        # otherwise fall back to its own default for an unchecked box.
        header["FISTAX"] = bool(self.sn_price_tax_included)
        header["FISPRICEEXCLUDETAX"] = bool(self.sn_price_excluded_tax)
        header["FISTAXINCOST"] = bool(self.sn_tax_in_cost)
        header["FIsGeneratePlanByCostItem"] = bool(self.sn_generate_plan_by_cost_item)
        header["FRedBlue"] = "1" if self.move_type == "in_refund" else "0"
        if self.sn_invoice_status:
            header["F_QNBG_Combo"] = self.sn_invoice_status
        self._kd_put(header, "F_QNBG_Text", self.sn_invoice_number)
        remark = self._kingdee_remark_text()
        self._kd_put(header, "FAP_Remark", remark)
        if self.sn_purchaser_id:
            self._kd_put(header, "FPURCHASERID", self._kd_ref(
                (getattr(self.sn_purchaser_id, "kingdee_number", False) or "").strip()))
        if self.sn_purchase_dept_id:
            self._kd_put(header, "FPURCHASEDEPTID", self._kd_ref(
                (getattr(self.sn_purchase_dept_id, "kingdee_number", False) or "").strip()))

        amount_untaxed = self.currency_id.round(self.amount_untaxed)
        amount_tax = self.currency_id.round(self.amount_tax)
        amount_total = self.currency_id.round(self.amount_total)
        company_currency = self._kingdee_company_currency()
        base_untaxed = company_currency.round(
            self._kingdee_company_amount(amount_untaxed))
        base_tax = company_currency.round(
            self._kingdee_company_amount(amount_tax))
        base_total = company_currency.round(
            self._kingdee_company_amount(amount_total))
        finance = {
            "FMAINBOOKSTDCURRID": self._kd_ref(
                self._kd_currency_number(company_currency)),
            "FEXCHANGETYPE": self._kd_ref(KINGDEE_EXCHANGE_TYPE),
            "FACCNTTIMEJUDGETIME": self._kd_date(invoice_date),
            "FExchangeRate": self._kingdee_exchange_rate(invoice_date),
            "FNoTaxAmountFor": amount_untaxed,
            "FTaxAmountFor": amount_tax,
            "FNoTaxAmount": base_untaxed,
            "FTaxAmount": base_tax,
            "FALLAMOUNT": base_total,
        }
        settle_number = self._kingdee_settle_type_number()
        if settle_number:
            finance["FSettleTypeID"] = self._kd_ref(settle_number)
        header["FsubHeadFinc"] = finance

        entries = []
        for line in self._kingdee_sent_lines():
            expense_item = line.sn_expense_item_id
            if not expense_item or not (expense_item.kingdee_number or "").strip():
                raise UserError(_(
                    "%(document)s line %(line)s has no Kingdee expense item.",
                ) % {"document": self.display_name, "line": line.display_name})
            quantity = line.quantity
            entry = {}
            entry["FCOSTID"] = self._kd_ref(expense_item.kingdee_number.strip())
            if line.product_id:
                material_number = self._kd_product_number(line.product_id)
                if material_number:
                    entry["FMATERIALID"] = self._kd_ref(material_number)
            self._kd_put(entry, "FPRICEUNITID", self._kd_ref(
                self._kd_uom_number(line.product_uom_id)))
            entry["FPriceQty"] = quantity
            price, tax_price = self._kd_line_unit_prices(line, quantity)
            entry["FPrice"] = price
            entry["FTaxPrice"] = tax_price
            entry["FPriceCoefficient"] = 1.0
            entry["FPriceWithTax"] = tax_price
            entry["FEntryTaxRate"] = self._kingdee_line_tax_rate(line)
            subtotal = self.currency_id.round(line.price_subtotal)
            tax_amount = self.currency_id.round(
                line.price_total - line.price_subtotal)
            total_line = self.currency_id.round(line.price_total)
            entry["FNoTaxAmountFor_D"] = subtotal
            entry["FTAXAMOUNTFOR_D"] = tax_amount
            entry["FALLAMOUNTFOR_D"] = total_line
            entry["FNOTAXAMOUNT_D"] = company_currency.round(
                self._kingdee_company_amount(subtotal))
            entry["FTAXAMOUNT_D"] = company_currency.round(
                self._kingdee_company_amount(tax_amount))
            entry["FALLAMOUNT_D"] = company_currency.round(
                self._kingdee_company_amount(total_line))
            if line.discount:
                entry["FEntryDiscountRate"] = line.discount
                gross = (subtotal / (1.0 - line.discount / 100.0)
                         if line.discount < 100 else subtotal)
                entry["FDISCOUNTAMOUNTFOR"] = self.currency_id.round(
                    gross - subtotal)
            if line.sn_cost_department_id:
                self._kd_put(entry, "FCOSTDEPARTMENTID", self._kd_ref(
                    (line.sn_cost_department_id.kingdee_number or "").strip()))
            entry["FINCLUDECOST"] = bool(line.sn_include_cost)
            name = (line.name or "").strip()
            if name:
                entry["FComment"] = name
            entries.append(entry)
        header["FEntityDetail"] = entries
        header["FEntityPlan"] = self._kingdee_plan_entries(
            due_date, amount_total, base_total)
        return header

    # ------------------------------------------------------------------
    # Readiness and read-back comparisons
    # ------------------------------------------------------------------
    def _kingdee_bill_required_settings(self):
        return [
            (_("supplier Kingdee number"),
             self._kd_partner_number(self.partner_id, "supplier")),
            (_("currency Kingdee number"),
             self._kd_currency_number(self.currency_id)),
            (_("bill date"), self.invoice_date),
            (_("due date"), self.invoice_date_due or self.invoice_date),
        ]

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if not self._kingdee_is_expense_payable():
            raise UserError(_(
                "%(document)s is not an expense payable for Kingdee. Use a vendor "
                "bill or vendor credit note, set Kingdee Payable Type to Expense "
                "Payable, and remove its purchase order or receipt lines.",
            ) % {"document": self.display_name})
        if self.state != "posted":
            raise UserError(_(
                "%s must be posted before it is pushed to Kingdee."
            ) % self.display_name)
        if not self.name or self.name == "/":
            raise UserError(_(
                "%s has no bill number to identify it in Kingdee."
            ) % self.display_name)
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
        lines = self._kingdee_sent_lines()
        if not lines:
            raise UserError(_("%s has no lines to push to Kingdee.") % self.display_name)
        missing_items = [
            line.display_name for line in lines if not line.sn_expense_item_id
        ]
        if missing_items:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "expense item: %(lines)s.",
            ) % {"document": self.display_name, "lines": ", ".join(missing_items)})
        missing_numbers = [
            item.display_name for item in lines.mapped("sn_expense_item_id")
            if not (item.kingdee_number or "").strip()
        ]
        if missing_numbers:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these expense items have "
                "no Kingdee number: %(items)s.",
            ) % {"document": self.display_name, "items": ", ".join(missing_numbers)})
        zero_qty = [line.display_name for line in lines if not line.quantity]
        if zero_qty:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "quantity: %(lines)s.",
            ) % {"document": self.display_name, "lines": ", ".join(zero_qty)})
        self._kingdee_bill_check_materials()
        return True

    def _kingdee_bill_entry_materials(self):
        entries = []
        for line in self._kingdee_sent_lines():
            product = line.product_id
            if not product:
                continue
            entries.append((
                product.display_name,
                self._kd_product_number(product),
                (product.default_code or "").strip(),
            ))
        return entries

    def _kingdee_bill_entry_count(self):
        return len(self._kingdee_sent_lines())

    def _kingdee_readback_entry_count(self, data):
        entries = data.get("AP_PAYABLEENTRY") or data.get("FEntityDetail")
        if entries is None:
            return None
        return len(entries)

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = sum(self._kingdee_sent_lines().mapped("quantity"))
        return quantity, self.currency_id.round(self.amount_total)

    def _kingdee_bill_amounts(self):
        self.ensure_one()
        return (
            self.currency_id.round(self.amount_untaxed),
            self.currency_id.round(self.amount_total),
        )

    def _kingdee_readback_amounts(self, data):
        entries = data.get("AP_PAYABLEENTRY") or data.get("FEntityDetail") or []
        if entries:
            return (
                sum(self._kd_readback_float(entry, "FNoTaxAmountFor_D", "NoTaxAmountFor_D")
                    for entry in entries),
                sum(self._kd_readback_float(entry, "FALLAMOUNTFOR_D", "ALLAMOUNTFOR_D")
                    for entry in entries),
            )
        finance = data.get("AP_PAYABLEFIN") or data.get("FsubHeadFinc") or []
        if isinstance(finance, dict):
            finance = [finance]
        if finance:
            first = finance[0] if isinstance(finance[0], dict) else {}
            return (
                self._kd_readback_float(first, "NoTaxAmountFor", "FNoTaxAmountFor"),
                self._kd_readback_float(first, "FALLAMOUNT", "ALLAMOUNT"),
            )
        return None, None

    def _kingdee_bill_unit_prices(self):
        self.ensure_one()
        return [
            self._kd_line_unit_prices(line, line.quantity)
            for line in self._kingdee_sent_lines()
        ]

    def _kingdee_readback_unit_prices(self, data):
        entries = data.get("AP_PAYABLEENTRY") or data.get("FEntityDetail") or []
        if not entries:
            return None
        ordered = sorted(entries, key=lambda entry: entry.get("Seq") or 0)
        return [
            (
                self._kd_readback_float(entry, "FPrice", "Price"),
                self._kd_readback_float(entry, "TaxPrice", "FTaxPrice"),
            )
            for entry in ordered
        ]

    def _kingdee_bill_tax_rates(self):
        self.ensure_one()
        return [
            self._kingdee_line_tax_rate(line)
            for line in self._kingdee_sent_lines()
        ]

    def _kingdee_readback_tax_rates(self, data):
        entries = data.get("AP_PAYABLEENTRY") or data.get("FEntityDetail") or []
        if not entries:
            return None
        ordered = sorted(entries, key=lambda entry: entry.get("Seq") or 0)
        return [
            self._kd_readback_float(entry, "EntryTaxRate", "FEntryTaxRate")
            for entry in ordered
        ]

    # ------------------------------------------------------------------
    # Existing document update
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
        """Un-close and un-audit the copy before saving an update.

        A copy the account already holds as audited or closed refuses a Save; the
        push audits it again afterwards. A failed un-audit re-closes the copy it
        re-opened, so the account is left as it was found.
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
                    pass
            raise
        return True

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def action_post(self):
        result = super().action_post()
        bills = self.filtered(
            lambda move: move.state == "posted"
            and move._kingdee_is_expense_payable())
        if not bills:
            return result
        pending = bills.filtered(
            lambda move: move.kingdee_sync_state in (
                "not_synced", "error", "modified"))
        if pending:
            pending._kingdee_auto_push()
        reposted = bills.filtered(
            lambda move: move.kingdee_sync_state in (
                "saved", "submitted", "audited"))
        if reposted:
            reposted._kingdee_mark_modified(
                _("Posted again in Odoo: it will be sent again to Kingdee."))
        return result

    def button_cancel(self):
        result = super().button_cancel()
        self.filtered(
            lambda move: move._kingdee_is_expense_payable()
        )._kingdee_auto_cancel()
        return result

    def button_draft(self):
        result = super().button_draft()
        reopened = self.filtered(
            lambda move: move.kingdee_sync_state == "cancelled"
            and move._kingdee_is_expense_payable())
        if reopened:
            reopened._kingdee_auto_reopen()
        return result

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in _KINGDEE_BILL_WATCHED_FIELDS)):
            bills = self.filtered(
                lambda move: move.state == "posted"
                and move._kingdee_is_expense_payable())
            if bills:
                bills._kingdee_mark_modified()
        return result


class AccountMoveLine(models.Model):
    """Expense line of an expense payable bill."""

    _inherit = "account.move.line"

    sn_expense_item_id = fields.Many2one(
        comodel_name="sn.expense.item",
        string="Expense Item",
        ondelete="restrict",
        copy=False,
        index="btree_not_null",
        help="Expense item of the line (FCOSTID).",
    )
    sn_cost_department_id = fields.Many2one(
        comodel_name="hr.department",
        string="Cost Department",
        check_company=True,
        copy=False,
        default=lambda self: self.env.user.employee_id.department_id,
        help="Department the expense is charged to (FCOSTDEPARTMENTID).",
    )
    sn_include_cost = fields.Boolean(
        string="Include in Purchase Cost", default=False, copy=False,
        help="FINCLUDECOST of the line.",
    )
    sn_tax_price = fields.Float(
        string="Price with Tax",
        compute="_compute_sn_tax_price",
        digits="Product Price",
        help="Tax included unit price of the line, as sent to Kingdee.",
    )
    sn_tax_rate = fields.Float(
        string="Tax Rate (%)",
        compute="_compute_sn_tax_rate",
        help="Percentage tax rate of the line, as sent to Kingdee.",
    )

    @api.depends("price_total", "quantity")
    def _compute_sn_tax_price(self):
        for line in self:
            line.sn_tax_price = (
                line.price_total / line.quantity
                if line.quantity else line.price_total
            )

    @api.depends("tax_ids.amount", "tax_ids.amount_type")
    def _compute_sn_tax_rate(self):
        for line in self:
            line.sn_tax_rate = sum(
                tax.amount for tax in line.tax_ids
                if tax.amount_type == "percent"
            )

    def _kingdee_mark_moves_modified(self):
        moves = self.mapped("move_id").filtered(
            lambda move: move.state == "posted"
            and move._kingdee_is_expense_payable())
        if moves:
            moves._kingdee_mark_modified()
        return True

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            lines.filtered(lambda line: line.move_id)._kingdee_mark_moves_modified()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in _KINGDEE_LINE_WATCHED_FIELDS)):
            self._kingdee_mark_moves_modified()
        return result

    def unlink(self):
        moves = self.mapped("move_id").exists().filtered(
            lambda move: move.state == "posted"
            and move._kingdee_is_expense_payable())
        result = super().unlink()
        if moves and not self.env.context.get("sn_kingdee_syncing"):
            moves._kingdee_mark_modified()
        return result
