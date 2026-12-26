# -*- coding: utf-8 -*-
"""Purchase expense payables (费用应付单, pushed to ``AP_Payable`` / ``YFD02_SYS``).

The account keeps its expense accruals as an **expense payable bill**: an
``AP_Payable`` document whose bill type is ``YFD02_SYS`` (费用应付单) and whose
business type is ``FY`` (费用采购). This is a purchase document of its own rather
than a vendor bill: the purchase staff records the expense (supplier, business
date, due date, expense items, cost departments, amounts, payment condition) and
the account books the payable when the document is saved, submitted and audited.

Studied on the account (2026-12-18):

* Header: ``FBillTypeID = YFD02_SYS``, ``FBUSINESSTYPE = FY``,
  ``FSetAccountType = 1`` (业务应付), ``FISTAX`` true (按含税单价录入),
  ``FISPRICEEXCLUDETAX`` true (价外税), ``FISTAXINCOST`` false,
  ``FIsGeneratePlanByCostItem`` false. The three organizations (settlement,
  purchase, payment) all point at the company organization (``100``).
* Amounts: lines are **expense items** (``FCOSTID``, ``BD_Expense``) with an
  optional material, pricing unit, ``FPrice`` (tax excluded) and ``FTaxPrice``
  (tax included), ``FEntryTaxRate``, ``FPriceQty`` and the three amounts
  ``FNoTaxAmountFor_D`` / ``FTAXAMOUNTFOR_D`` / ``FALLAMOUNTFOR_D``. The live
  bills enter the **tax included** price (30 with 13% gives 26.54867257 + tax =
  72.00 for 2.4 units), so ``FPrice`` is derived from ``FTaxPrice`` instead of
  applying the tax twice.
* Cost: every line names the department charged (``FCOSTDEPARTMENTID``) and an
  optional ``FINCLUDECOST``.
* Finance block (``FsubHeadFinc``): settlement method (``FSettleTypeID``,
  ``JSFS04_SYS`` 电汇 in the samples), standard currency (``PRE001``), exchange
  rate type ``HLTX01_SYS`` and rate 1.0, due-date calculation date = business
  date, and the base-currency amounts.
* Payment plan (``FEntityPlan``): the live bills carry one 100% row whose due
  date is the header due date (``FENDDATE_H``). When
  ``FIsGeneratePlanByCostItem`` is checked the plan is split by expense item and
  cost department.
* Lifecycle: ``Save`` → ``Submit``; finance audits the bill in Kingdee
  (``submit_only`` on the mapping row, 2026-12-25), so the copy waits in
  审核中. A submitted, audited or closed copy is un-closed / withdrawn /
  un-audited before an update. Cancelling the Odoo document voids,
  closes or deletes the copy as the bill mapping row configures.
"""

import logging

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Prefix of the Odoo number. The account numbers its own expense payable bills
# in the ``AP`` series; an Odoo-created bill keeps its own prefix so the two
# series never collide while ``FBillNo`` stays the identity of the document.
EXPENSE_PAYABLE_SEQUENCE_CODE = "sn.purchase.expense.payable"

# Exchange type of the account (1 / HLTX01_SYS, 固定汇率), measured on live
# AP_Payable expense bills.
KINGDEE_EXCHANGE_TYPE = "HLTX01_SYS"

STATE_SELECTION = [
    ("draft", "Draft"),
    ("confirmed", "Confirmed"),
    ("cancel", "Cancelled"),
]

BILL_TYPE_SELECTION = [
    ("expense_payable", "Expense Payable"),
]

ACCRUAL_TYPE_SELECTION = [
    ("1", "Business Payable"),
    ("2", "Estimated Payable"),
    ("3", "Financial Payable"),
]

INVOICE_STATUS_SELECTION = [
    ("0", "Not Invoiced, Not Paid"),
    ("1", "Invoiced, Not Paid"),
    ("2", "Expense Type"),
]

EXCHANGE_TYPE_SELECTION = [
    ("HLTX01_SYS", "Fixed Rate"),
]


class SnPurchaseExpensePayable(models.Model):
    """A purchase expense payable bill (费用应付单)."""

    _name = "sn.purchase.expense.payable"
    _description = "Purchase Expense Payable"
    _inherit = ["sn.wsd.kingdee.bill.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "date desc, id desc"
    _check_company_auto = True
    _kingdee_bill_kind_default = "expense_payable"

    name = fields.Char(
        string="Bill Number", required=True, copy=False, readonly=True,
        index=True, default=lambda self: _("New"),
        help="Number of the document (FBillNo), which identifies it in Kingdee.",
    )
    bill_type = fields.Selection(
        BILL_TYPE_SELECTION, string="Bill Type", default="expense_payable",
        required=True, readonly=True, copy=False,
        help="单据类型 of the document: Expense Payable (YFD02_SYS).",
    )
    state = fields.Selection(
        STATE_SELECTION, string="Status", default="draft", required=True,
        readonly=True, copy=False, tracking=True, index=True,
    )
    partner_id = fields.Many2one(
        "res.partner", string="Vendor", required=True, check_company=True,
        index=True, tracking=True, domain="[('supplier_rank', '>', 0)]",
        help="Supplier of the expense (FSUPPLIERID).",
    )
    supplier_code = fields.Char(
        string="Supplier Code", related="partner_id.kingdee_supplier_number",
        readonly=True,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
        default=lambda self: self.env.company,
    )
    purchase_org_id = fields.Many2one(
        "res.company", string="Purchase Organization",
        related="company_id", readonly=True,
        help="Purchase organization sent to Kingdee (FPURCHASEORGID), the "
             "company organization of the account.",
    )
    pay_org_id = fields.Many2one(
        "res.company", string="Payment Organization",
        related="company_id", readonly=True,
        help="Payment organization sent to Kingdee (FPAYORGID), the company "
             "organization of the account.",
    )
    settle_org_id = fields.Many2one(
        "res.company", string="Settlement Organization",
        related="company_id", readonly=True,
        help="Settlement organization sent to Kingdee (FSETTLEORGID), the "
             "company organization of the account.",
    )
    date = fields.Date(
        string="Business Date", required=True,
        default=fields.Date.context_today, tracking=True,
        help="Business date of the document (FDATE).",
    )
    due_date = fields.Date(
        string="Due Date", required=True, default=fields.Date.context_today,
        tracking=True, help="Due date of the document (FENDDATE_H).",
    )
    payment_term_id = fields.Many2one(
        "account.payment.term", string="Payment Terms",
        help="Payment condition sent as FPayConditon (its Kingdee payment "
             "condition number).",
    )
    currency_id = fields.Many2one(
        "res.currency", string="Currency", required=True, tracking=True,
        default=lambda self: self.env.company.currency_id,
        help="Settlement currency of the document (FCURRENCYID).",
    )
    company_currency_id = fields.Many2one(
        "res.currency", string="Standard Currency",
        related="company_id.currency_id", readonly=True,
        help="Accounting standard currency of the company (FMAINBOOKSTDCURRID).",
    )
    exchange_type = fields.Selection(
        EXCHANGE_TYPE_SELECTION, string="Exchange Rate Type",
        default=KINGDEE_EXCHANGE_TYPE, required=True,
        help="Exchange rate type of the finance block (FEXCHANGETYPE); the "
             "account uses the fixed rate type HLTX01_SYS.",
    )
    exchange_rate = fields.Float(
        string="Exchange Rate", digits=(12, 6),
        compute="_compute_exchange_rate", store=True, readonly=False,
        precompute=True, default=1.0, required=True,
        help="Company currency units per one unit of the document currency "
             "(FExchangeRate).",
    )
    due_calc_date = fields.Date(
        string="Due Date Calculation Date", required=True,
        default=fields.Date.context_today,
        help="Reference date the account uses to calculate the due date "
             "(FACCNTTIMEJUDGETIME).",
    )
    settlement_type_id = fields.Many2one(
        "sn.wsd.kingdee.settle.type", string="Settlement Method",
        help="Settlement method of the finance block (FSettleTypeID). Empty "
             "uses the settlement method of the supplier.",
    )
    accrual_type = fields.Selection(
        ACCRUAL_TYPE_SELECTION, string="Accrual Type", default="1",
        required=True, tracking=True,
        help="立账类型: 1 business payable, 2 estimated payable, 3 financial "
             "payable (FSetAccountType).",
    )
    purchase_department_id = fields.Many2one(
        "hr.department", string="Purchase Department", check_company=True,
        domain="[('kingdee_number', '!=', False)]",
        help="Purchase department (FPURCHASEDEPTID).",
    )
    purchaser_id = fields.Many2one(
        "hr.employee", string="Purchaser",
        help="Optional purchaser (FPURCHASERID).",
    )
    is_tax_included = fields.Boolean(
        string="Enter Price Tax Included", default=True,
        help="按含税单价录入 (FISTAX): the line price entered is the tax "
             "included unit price.",
    )
    is_price_excluded_tax = fields.Boolean(
        string="Price Excludes Tax", default=True,
        help="价外税 (FISPRICEEXCLUDETAX): the price is booked outside the tax.",
    )
    is_tax_in_costs = fields.Boolean(
        string="Tax Included in Cost", default=False,
        help="税额计入成本 (FISTAXINCOST): the tax is capitalised in the cost.",
    )
    generate_plan_by_cost_item = fields.Boolean(
        string="Generate Plan by Expense Item", default=False,
        help="按费用项目生成计划 (FIsGeneratePlanByCostItem): split the payment "
             "plan by expense item and cost department.",
    )
    remark = fields.Text(
        string="Remark", help="Remark of the document (FAP_Remark).",
    )
    invoice_status = fields.Selection(
        INVOICE_STATUS_SELECTION, string="Invoice Status",
        help="发票状态 of the document (F_QNBG_Combo).",
    )
    invoice_number = fields.Char(
        string="Invoice Number", help="发票号码 of the document (F_QNBG_Text).",
    )
    line_ids = fields.One2many(
        "sn.purchase.expense.payable.line", "payable_id", string="Lines",
        copy=True,
    )
    payment_plan_ids = fields.One2many(
        "sn.purchase.expense.payable.plan", "payable_id", string="Payment Plan",
        copy=True, readonly=True,
        help="Payment plan of the document (FEntityPlan), derived from the lines "
             "and the due date.",
    )
    line_count = fields.Integer(string="Line Count", compute="_compute_line_count")
    amount_untaxed = fields.Monetary(
        string="Untaxed Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_tax = fields.Monetary(
        string="Tax Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_total = fields.Monetary(
        string="Total Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_untaxed_base = fields.Monetary(
        string="Untaxed Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )
    amount_tax_base = fields.Monetary(
        string="Tax Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )
    amount_total_base = fields.Monetary(
        string="Total Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )

    _PLAN_REGEN_FIELDS = (
        "line_ids", "due_date", "generate_plan_by_cost_item",
        "is_tax_included", "currency_id", "exchange_rate",
    )

    @api.depends("line_ids")
    def _compute_line_count(self):
        for payable in self:
            payable.line_count = len(payable.line_ids)

    @api.depends("line_ids.amount_untaxed", "line_ids.amount_tax",
                 "line_ids.amount_total", "line_ids.amount_untaxed_base",
                 "line_ids.amount_tax_base", "line_ids.amount_total_base",
                 "currency_id", "company_currency_id")
    def _compute_amounts(self):
        for payable in self:
            currency = payable.currency_id or payable.company_currency_id
            base_currency = payable.company_currency_id or currency
            payable.amount_untaxed = (
                currency.round(sum(payable.line_ids.mapped("amount_untaxed")))
                if currency else 0.0)
            payable.amount_tax = (
                currency.round(sum(payable.line_ids.mapped("amount_tax")))
                if currency else 0.0)
            payable.amount_total = (
                currency.round(sum(payable.line_ids.mapped("amount_total")))
                if currency else 0.0)
            payable.amount_untaxed_base = (
                base_currency.round(sum(
                    payable.line_ids.mapped("amount_untaxed_base")))
                if base_currency else 0.0)
            payable.amount_tax_base = (
                base_currency.round(sum(payable.line_ids.mapped("amount_tax_base")))
                if base_currency else 0.0)
            payable.amount_total_base = (
                base_currency.round(sum(payable.line_ids.mapped("amount_total_base")))
                if base_currency else 0.0)

    @api.depends("currency_id", "company_id", "date")
    def _compute_exchange_rate(self):
        for payable in self:
            company_currency = payable.company_currency_id or (
                payable.company_id.currency_id if payable.company_id else False)
            if (not payable.currency_id or payable.currency_id == company_currency
                    or not payable.date):
                payable.exchange_rate = 1.0
                continue
            payable.exchange_rate = self.env["res.currency"]._get_conversion_rate(
                payable.currency_id, company_currency, payable.company_id,
                payable.date)

    def _amount_in_base_currency(self, amount):
        self.ensure_one()
        currency = self.company_currency_id or self.company_id.currency_id
        return currency.round((amount or 0.0) * (self.exchange_rate or 1.0))

    # ------------------------------------------------------------------
    # Numbering and payment plan
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals["name"] != _("New"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, "AP_Payable", "YFD02_SYS",
                document_date=vals.get("date"),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
            elif not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    EXPENSE_PAYABLE_SEQUENCE_CODE) or "/"
        records = super().create(vals_list)
        records._regenerate_payment_plan()
        return records

    def write(self, vals):
        vals = dict(vals)
        regenerate = any(key in vals for key in self._PLAN_REGEN_FIELDS)
        result = super().write(vals)
        if regenerate:
            self._regenerate_payment_plan()
        return result

    def _payment_plan_commands(self):
        """Payment plan rows derived from the lines and the due date."""
        self.ensure_one()
        currency = self.currency_id or self.company_currency_id
        if not self.line_ids:
            return [Command.clear()]
        total = currency.round(sum(self.line_ids.mapped("amount_total"))) if currency else 0.0
        commands = [Command.clear()]
        if self.generate_plan_by_cost_item:
            groups = []
            index_by_key = {}
            for line in self.line_ids:
                key = (line.cost_item_id.id, line.cost_department_id.id)
                if key not in index_by_key:
                    index_by_key[key] = len(groups)
                    groups.append({
                        "cost_item_id": line.cost_item_id.id,
                        "cost_department_id": line.cost_department_id.id,
                        "amount": 0.0,
                    })
                groups[index_by_key[key]]["amount"] += line.amount_total
            for group in groups:
                amount = currency.round(group["amount"]) if currency else group["amount"]
                rate = round(100.0 * amount / total, 6) if total else 0.0
                commands.append(Command.create({
                    "due_date": self.due_date,
                    "rate": rate,
                    "amount": amount,
                    "cost_item_id": group["cost_item_id"],
                    "cost_department_id": group["cost_department_id"],
                }))
            return commands
        commands.append(Command.create({
            "due_date": self.due_date,
            "rate": 100.0,
            "amount": total,
        }))
        return commands

    def _regenerate_payment_plan(self):
        for payable in self:
            if payable.state == "cancel":
                continue
            payable.with_context(sn_plan_regen=True).write({
                "payment_plan_ids": payable._payment_plan_commands(),
            })

    @api.onchange("partner_id")
    def _onchange_partner_id(self):
        for payable in self:
            partner = payable.partner_id
            if not partner:
                continue
            if not payable.payment_term_id:
                payable.payment_term_id = partner.property_supplier_payment_term_id
            if not payable.settlement_type_id:
                payable.settlement_type_id = partner.kingdee_settle_type_id

    @api.onchange("due_date", "generate_plan_by_cost_item", "line_ids")
    def _onchange_payment_plan(self):
        for payable in self:
            payable.payment_plan_ids = payable._payment_plan_commands()

    @api.onchange("is_tax_included")
    def _onchange_is_tax_included(self):
        for payable in self:
            payable.line_ids._sync_price_fields()

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def _check_confirm_ready(self):
        self.ensure_one()
        if not self.partner_id:
            raise UserError(_("%s has no vendor.") % self.display_name)
        if not self.line_ids:
            raise UserError(_("%s has no expense line.") % self.display_name)
        if not self.date or not self.due_date:
            raise UserError(_("%s has no business date or due date.") % self.display_name)
        missing_items = self.line_ids.filtered(
            lambda line: not line.cost_item_id)
        if missing_items:
            raise UserError(_(
                "%(document)s cannot be confirmed: these lines have no expense "
                "item.",
            ) % {"document": self.display_name})
        missing_departments = self.line_ids.filtered(
            lambda line: not line.cost_department_id
            or not (line.cost_department_id.kingdee_number or "").strip())
        if missing_departments:
            raise UserError(_(
                "%(document)s cannot be confirmed: these lines have no cost "
                "department with a Kingdee number: %(lines)s.",
            ) % {
                "document": self.display_name,
                "lines": ", ".join(missing_departments.mapped("display_name")),
            })
        return True

    def action_confirm(self):
        """Lock the document and send it to Kingdee after the commit."""
        for payable in self:
            if payable.state != "draft":
                raise UserError(_(
                    "%s can only be confirmed from the draft status."
                ) % payable.display_name)
            payable._check_confirm_ready()
            if not payable.payment_plan_ids:
                payable._regenerate_payment_plan()
        self.write({"state": "confirmed"})
        self._kingdee_auto_push()
        return True

    def action_cancel(self):
        """Cancel the document and settle the Kingdee copy when pushed."""
        for payable in self:
            if payable.state == "cancel":
                raise UserError(_("%s is already cancelled.") % payable.display_name)
        self._kingdee_auto_cancel()
        self.write({"state": "cancel"})
        return True

    def action_draft(self):
        """Reopen a cancelled document; the Kingdee copy is reopened as well."""
        for payable in self:
            if payable.state != "cancel":
                raise UserError(_(
                    "%s can only be reset to draft when it is cancelled."
                ) % payable.display_name)
        self._kingdee_auto_reopen()
        self.write({"state": "draft"})
        return True

    def _kingdee_is_cancelled(self):
        return self.state == "cancel"

    def _kingdee_note_trace(self):
        """An empty remark stays empty: the remark is a business field."""
        return False

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def _kingdee_pay_condition_number(self):
        self.ensure_one()
        term = self.payment_term_id or (
            self.partner_id.property_supplier_payment_term_id
            if self.partner_id else False)
        return (getattr(term, "kingdee_pay_condition_number", "") or "").strip()

    def _kingdee_settle_type_number(self):
        self.ensure_one()
        settle_type = self.settlement_type_id or (
            self.partner_id.kingdee_settle_type_id if self.partner_id else False)
        return (getattr(settle_type, "kingdee_number", "") or "").strip()

    def _kingdee_bill_required_settings(self):
        return [
            (_("supplier Kingdee number"),
             self._kd_partner_number(self.partner_id, "supplier")),
            (_("currency Kingdee number"),
             self._kd_currency_number(self.currency_id)),
            (_("business date"), self.date),
            (_("due date"), self.due_date),
            (_("due date calculation date"), self.due_calc_date),
            (_("exchange rate"), self.exchange_rate),
        ]

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if self.state != "confirmed":
            raise UserError(_(
                "%s must be confirmed before it is pushed to Kingdee."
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
            label for label, value in self._kingdee_bill_required_settings()
            if not value
        ]
        if missing:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee, these values are missing: "
                "%(missing)s.",
            ) % {"document": self.display_name, "missing": ", ".join(missing)})
        if not self.line_ids:
            raise UserError(_("%s has no lines to push to Kingdee.") % self.display_name)
        missing_items = [
            line.cost_item_id.display_name if line.cost_item_id else line.display_name
            for line in self.line_ids
            if not line.cost_item_id
            or not (line.cost_item_id.kingdee_number or "").strip()
        ]
        if missing_items:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these expense items have "
                "no Kingdee number: %(items)s.",
            ) % {"document": self.display_name, "items": ", ".join(missing_items)})
        missing_departments = [
            line.display_name for line in self.line_ids
            if not line.cost_department_id
            or not (line.cost_department_id.kingdee_number or "").strip()
        ]
        if missing_departments:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "cost department or the department has no Kingdee number: "
                "%(departments)s.",
            ) % {
                "document": self.display_name,
                "departments": ", ".join(missing_departments),
            })
        zero_qty = [line.display_name for line in self.line_ids if not line.quantity]
        if zero_qty:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "quantity: %(lines)s.",
            ) % {"document": self.display_name, "lines": ", ".join(zero_qty)})
        self._kingdee_bill_check_materials()
        self._kingdee_bill_check_creator()
        self._kingdee_bill_check_approver()
        return True

    def _kingdee_bill_parts(self, kind, map_row, account):
        self.ensure_one()
        date = self.date or fields.Date.context_today(self)
        due_date = self.due_date or date
        calc_date = self.due_calc_date or date
        org = self._kd_org("create")
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDATE", self._kd_date(date))
        self._kd_put(header, "FENDDATE_H", self._kd_date(due_date))
        self._kd_put(header, "FSETTLEORGID", self._kd_ref(org))
        self._kd_put(header, "FPURCHASEORGID", self._kd_ref(org))
        self._kd_put(header, "FPAYORGID", self._kd_ref(org))
        self._kd_put(header, "FSUPPLIERID", self._kd_ref(
            self._kd_partner_number(self.partner_id, "supplier")))
        self._kd_put(header, "FCURRENCYID", self._kd_ref(
            self._kd_currency_number(self.currency_id)))
        self._kd_put(header, "FBillTypeID", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FBUSINESSTYPE", (map_row.business_type or "FY").strip())
        pay_condition = self._kingdee_pay_condition_number()
        if pay_condition:
            header["FPayConditon"] = {"FNumber": pay_condition}
        header["FSetAccountType"] = self.accrual_type or "1"
        header["FISTAX"] = bool(self.is_tax_included)
        header["FISPRICEEXCLUDETAX"] = bool(self.is_price_excluded_tax)
        header["FISTAXINCOST"] = bool(self.is_tax_in_costs)
        header["FIsGeneratePlanByCostItem"] = bool(self.generate_plan_by_cost_item)
        header["FRedBlue"] = "0"
        if self.invoice_status:
            header["F_QNBG_Combo"] = self.invoice_status
        self._kd_put(header, "F_QNBG_Text", self.invoice_number)
        self._kd_put(header, "FAP_Remark", (self.remark or "").strip())
        if self.purchaser_id:
            self._kd_put(header, "FPURCHASERID", self._kd_ref(
                (getattr(self.purchaser_id, "kingdee_number", False) or "").strip()))
        if self.purchase_department_id:
            self._kd_put(header, "FPURCHASEDEPTID", self._kd_ref(
                (getattr(self.purchase_department_id, "kingdee_number", False)
                 or "").strip()))

        finance = {
            "FMAINBOOKSTDCURRID": self._kd_ref(
                self._kd_currency_number(self.company_currency_id)),
            "FEXCHANGETYPE": self._kd_ref(
                self.exchange_type or KINGDEE_EXCHANGE_TYPE),
            "FACCNTTIMEJUDGETIME": self._kd_date(calc_date),
            "FExchangeRate": self.exchange_rate or 1.0,
            "FNoTaxAmountFor": self.amount_untaxed,
            "FTaxAmountFor": self.amount_tax,
            "FNoTaxAmount": self.amount_untaxed_base,
            "FTaxAmount": self.amount_tax_base,
            "FALLAMOUNT": self.amount_total_base,
        }
        settle_number = self._kingdee_settle_type_number()
        if settle_number:
            finance["FSettleTypeID"] = self._kd_ref(settle_number)
        header["FsubHeadFinc"] = finance

        entries = []
        for line in self.line_ids:
            entry = {}
            entry["FCOSTID"] = self._kd_ref(
                (line.cost_item_id.kingdee_number or "").strip())
            if line.product_id:
                material_number = self._kd_product_number(line.product_id)
                if material_number:
                    entry["FMATERIALID"] = self._kd_ref(material_number)
            if line.product_uom_id:
                unit_number = self._kd_uom_number(line.product_uom_id)
                if unit_number:
                    entry["FPRICEUNITID"] = self._kd_ref(unit_number)
            price, tax_price = line._kingdee_unit_prices()
            entry["FPrice"] = price
            entry["FTaxPrice"] = tax_price
            entry["FPriceCoefficient"] = 1.0
            entry["FPriceWithTax"] = tax_price
            entry["FPriceQty"] = line.quantity
            entry["FEntryTaxRate"] = line.tax_rate or 0.0
            entry["FNoTaxAmountFor_D"] = line.amount_untaxed
            entry["FTAXAMOUNTFOR_D"] = line.amount_tax
            entry["FALLAMOUNTFOR_D"] = line.amount_total
            entry["FNOTAXAMOUNT_D"] = line.amount_untaxed_base
            entry["FTAXAMOUNT_D"] = line.amount_tax_base
            entry["FALLAMOUNT_D"] = line.amount_total_base
            if line.discount_rate:
                entry["FEntryDiscountRate"] = line.discount_rate
                entry["FDISCOUNTAMOUNTFOR"] = line.discount_amount
                entry["FDISCOUNTAMOUNT"] = self._amount_in_base_currency(
                    line.discount_amount)
            if line.cost_department_id:
                entry["FCOSTDEPARTMENTID"] = self._kd_ref(
                    (line.cost_department_id.kingdee_number or "").strip())
            entry["FINCLUDECOST"] = bool(line.include_cost)
            if (line.comment or "").strip():
                entry["FComment"] = line.comment.strip()
            entries.append(entry)
        header["FEntityDetail"] = entries

        plan_entries = []
        for plan in self.payment_plan_ids:
            entry = {
                "FENDDATE": self._kd_date(plan.due_date or due_date),
                "FPAYAMOUNTFOR": plan.amount,
                "FPAYAMOUNT": plan.base_amount,
                "FPAYRATE": plan.rate or 0.0,
            }
            if plan.cost_item_id:
                entry["FCOSTID_P"] = self._kd_ref(
                    (plan.cost_item_id.kingdee_number or "").strip())
            if plan.cost_department_id:
                entry["FCOSTDEPARTMENTID_P"] = self._kd_ref(
                    (plan.cost_department_id.kingdee_number or "").strip())
            if (plan.remark or "").strip():
                entry["FREMARK"] = plan.remark.strip()
            plan_entries.append(entry)
        if not plan_entries:
            plan_entries.append({
                "FENDDATE": self._kd_date(due_date),
                "FPAYAMOUNTFOR": self.amount_total,
                "FPAYAMOUNT": self.amount_total_base,
                "FPAYRATE": 100.0,
            })
        header["FEntityPlan"] = plan_entries
        return header

    # ------------------------------------------------------------------
    # Readback comparisons
    # ------------------------------------------------------------------
    def _kingdee_bill_entry_materials(self):
        entries = []
        for line in self.line_ids:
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
        return len(self.line_ids)

    def _kingdee_readback_entry_count(self, data):
        entries = data.get("AP_PAYABLEENTRY") or data.get("FEntityDetail")
        if entries is None:
            return None
        return len(entries)

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = sum(self.line_ids.mapped("quantity"))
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
                sum(self._kd_readback_float(entry, "FNoTaxAmountFor_D",
                                            "NoTaxAmountFor_D")
                    for entry in entries),
                sum(self._kd_readback_float(entry, "FALLAMOUNTFOR_D",
                                            "ALLAMOUNTFOR_D")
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
        return [line._kingdee_unit_prices() for line in self.line_ids]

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
        return [line.tax_rate or 0.0 for line in self.line_ids]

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
        """Un-close and un-audit the copy before saving an update."""
        self.ensure_one()
        if not self._kingdee_is_existing_document():
            return False
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(self.kingdee_master_id or "").strip() or None)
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
            self._kingdee_revert_to_created(client, map_row.form_id, number, status)
        except UserError:
            if closed:
                try:
                    client.bill_action(
                        "BillClose", map_row.form_id, numbers=[number], res_record=self)
                except Exception:  # noqa: BLE001 - keep the original refusal
                    pass
            raise
        return True


class SnPurchaseExpensePayableLine(models.Model):
    """One expense line of an expense payable bill."""

    _name = "sn.purchase.expense.payable.line"
    _description = "Purchase Expense Payable Line"
    _order = "sequence, id"
    _check_company_auto = True

    payable_id = fields.Many2one(
        "sn.purchase.expense.payable", string="Expense Payable", required=True,
        ondelete="cascade", index=True,
    )
    sequence = fields.Integer(default=10)
    cost_item_id = fields.Many2one(
        "sn.expense.item", string="Expense Item", required=True,
        ondelete="restrict", index="btree_not_null",
        help="费用项目编码 (FCOSTID), from the account's BD_Expense list.",
    )
    cost_item_code = fields.Char(
        string="Expense Item Code", related="cost_item_id.kingdee_number",
        readonly=True,
    )
    cost_item_name = fields.Char(
        string="Expense Item Name", related="cost_item_id.name", readonly=True,
    )
    product_id = fields.Many2one(
        "product.product", string="Material",
        help="Optional material of the line (FMATERIALID).",
    )
    product_uom_id = fields.Many2one(
        "uom.uom", string="Unit of Measure",
        help="Pricing unit of the line (FPRICEUNITID).",
    )
    quantity = fields.Float(
        string="Quantity", digits="Product Unit of Measure", required=True,
        default=1.0, help="计价数量 (FPriceQty).",
    )
    price_unit = fields.Float(
        string="Unit Price", digits="Product Price",
        help="Tax excluded unit price (FPrice).",
    )
    tax_price = fields.Float(
        string="Price with Tax", digits="Product Price",
        help="Tax included unit price (FTaxPrice).",
    )
    tax_rate = fields.Float(
        string="Tax Rate (%)", digits=(16, 4),
        help="税率(%) (FEntryTaxRate).",
    )
    discount_rate = fields.Float(
        string="Discount (%)", digits=(16, 4),
        help="折扣额(%) (FEntryDiscountRate).",
    )
    discount_amount = fields.Monetary(
        string="Discount Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_untaxed = fields.Monetary(
        string="Untaxed Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_tax = fields.Monetary(
        string="Tax Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_total = fields.Monetary(
        string="Total Amount", compute="_compute_amounts", store=True,
        currency_field="currency_id",
    )
    amount_untaxed_base = fields.Monetary(
        string="Untaxed Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )
    amount_tax_base = fields.Monetary(
        string="Tax Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )
    amount_total_base = fields.Monetary(
        string="Total Amount (Standard)", compute="_compute_amounts", store=True,
        currency_field="company_currency_id",
    )
    cost_department_id = fields.Many2one(
        "hr.department", string="Cost Department", required=True,
        check_company=True,
        domain="[('kingdee_number', '!=', False)]",
        default=lambda self: self._default_cost_department_id(),
        help="Department the expense is charged to (FCOSTDEPARTMENTID).",
    )
    include_cost = fields.Boolean(
        string="Include in Purchase Cost", default=False,
        help="计入采购成本 (FINCLUDECOST).",
    )
    comment = fields.Char(
        string="Remark", help="Remark of the line (FComment).",
    )

    def _default_cost_department_id(self):
        """Department of the user, when it carries its Kingdee number."""
        department = self.env.user.employee_id.department_id
        if department and (department.kingdee_number or "").strip():
            return department
        return self.env["hr.department"]

    @api.depends("sequence", "cost_item_id", "cost_department_id", "comment")
    def _compute_display_name(self):
        """Identify a line by its expense item, department and comment."""
        for line in self:
            parts = [
                value for value in (
                    line.cost_item_id.display_name if line.cost_item_id else "",
                    line.cost_department_id.display_name
                    if line.cost_department_id else "",
                    (line.comment or "").strip(),
                ) if value
            ]
            line.display_name = " - ".join(parts) if parts else "#%s" % (
                line.sequence or line.id or "")
    company_id = fields.Many2one(
        "res.company", related="payable_id.company_id", store=True, readonly=True,
        index=True,
    )
    currency_id = fields.Many2one(
        "res.currency", related="payable_id.currency_id", store=True,
        readonly=True,
    )
    company_currency_id = fields.Many2one(
        "res.currency", related="payable_id.company_currency_id", store=True,
        readonly=True,
    )

    def _kingdee_unit_prices(self):
        """Tax excluded and tax included unit prices (FPrice / FTaxPrice)."""
        self.ensure_one()
        rate = (self.tax_rate or 0.0) / 100.0
        if self.payable_id and self.payable_id.is_tax_included:
            tax_price = self.tax_price or 0.0
            price = tax_price / (1.0 + rate) if rate else tax_price
        else:
            price = self.price_unit or 0.0
            tax_price = price * (1.0 + rate)
        return round(price, 8), round(tax_price, 8)

    def _sync_price_fields(self):
        for line in self:
            rate = (line.tax_rate or 0.0) / 100.0
            if line.payable_id and line.payable_id.is_tax_included:
                line.price_unit = (
                    line.tax_price / (1.0 + rate) if rate else line.tax_price)
            else:
                line.tax_price = line.price_unit * (1.0 + rate)

    @api.onchange("price_unit", "tax_price", "tax_rate")
    def _onchange_price_fields(self):
        self._sync_price_fields()

    @api.depends("quantity", "price_unit", "tax_price", "tax_rate",
                 "discount_rate", "payable_id.is_tax_included",
                 "payable_id.exchange_rate", "payable_id.currency_id",
                 "payable_id.company_currency_id")
    def _compute_amounts(self):
        for line in self:
            payable = line.payable_id
            currency = (payable.currency_id if payable else False) or (
                line.currency_id or self.env.company.currency_id)
            base_currency = (payable.company_currency_id if payable else False) or (
                line.company_currency_id or self.env.company.currency_id)
            included = payable.is_tax_included if payable else True
            rate = (line.tax_rate or 0.0) / 100.0
            qty = line.quantity or 0.0
            discount = min(max(line.discount_rate or 0.0, 0.0), 100.0) / 100.0
            if included:
                gross_unit = line.tax_price or 0.0
            else:
                gross_unit = (line.price_unit or 0.0) * (1.0 + rate)
            gross_before_discount = gross_unit * qty
            total = gross_before_discount * (1.0 - discount)
            untaxed = total / (1.0 + rate) if rate else total
            discount_amount = gross_before_discount - total
            line.amount_untaxed = currency.round(untaxed)
            line.amount_total = currency.round(total)
            line.amount_tax = currency.round(
                line.amount_total - line.amount_untaxed)
            line.discount_amount = currency.round(discount_amount)
            rate_exchange = payable.exchange_rate if payable else 1.0
            line.amount_untaxed_base = base_currency.round(
                line.amount_untaxed * (rate_exchange or 1.0))
            line.amount_total_base = base_currency.round(
                line.amount_total * (rate_exchange or 1.0))
            line.amount_tax_base = base_currency.round(
                line.amount_total_base - line.amount_untaxed_base)


class SnPurchaseExpensePayablePlan(models.Model):
    """One payment plan row of an expense payable bill."""

    _name = "sn.purchase.expense.payable.plan"
    _description = "Purchase Expense Payable Payment Plan"
    _order = "sequence, id"

    payable_id = fields.Many2one(
        "sn.purchase.expense.payable", string="Expense Payable", required=True,
        ondelete="cascade", index=True,
    )
    sequence = fields.Integer(default=10)
    due_date = fields.Date(string="Due Date", required=True)
    rate = fields.Float(
        string="Payment Rate (%)", digits=(16, 4), default=100.0,
    )
    amount = fields.Monetary(
        string="Payable Amount", currency_field="currency_id", required=True,
    )
    base_amount = fields.Monetary(
        string="Payable Amount (Standard)", compute="_compute_base_amount",
        store=True, currency_field="company_currency_id",
    )
    cost_item_id = fields.Many2one(
        "sn.expense.item", string="Expense Item",
        help="Expense item of the plan row (FCOSTID_P).",
    )
    cost_department_id = fields.Many2one(
        "hr.department", string="Cost Department", check_company=True,
        help="Cost department of the plan row (FCOSTDEPARTMENTID_P).",
    )
    remark = fields.Char(string="Remark", help="Remark of the plan row (FREMARK).")
    company_id = fields.Many2one(
        "res.company", related="payable_id.company_id", store=True, readonly=True,
        index=True,
    )
    currency_id = fields.Many2one(
        "res.currency", related="payable_id.currency_id", store=True,
        readonly=True,
    )
    company_currency_id = fields.Many2one(
        "res.currency", related="payable_id.company_currency_id", store=True,
        readonly=True,
    )

    @api.depends("amount", "payable_id.amount_total",
                 "payable_id.amount_total_base", "payable_id.exchange_rate")
    def _compute_base_amount(self):
        for plan in self:
            payable = plan.payable_id
            base_currency = payable.company_currency_id if payable else self.env.company.currency_id
            if not payable:
                plan.base_amount = plan.amount or 0.0
            elif payable.amount_total:
                plan.base_amount = base_currency.round(
                    (plan.amount or 0.0) * (payable.amount_total_base or 0.0)
                    / payable.amount_total)
            else:
                plan.base_amount = base_currency.round(
                    (plan.amount or 0.0) * (payable.exchange_rate or 1.0))
