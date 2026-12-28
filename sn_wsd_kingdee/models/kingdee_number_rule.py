# -*- coding: utf-8 -*-
"""Numbering rules of the documents pushed to Kingdee.

Kingdee numbers a document with its own coding rule: a prefix, sometimes the
year and month of the document, and a serial. The account keeps those rules per
Kingdee object and bill type, and the two accounts number their documents
independently. Odoo therefore carries the same rules as data and allocates the
number when the document is created, so the Odoo number and the ``FBillNo``
sent to the account are the same string.

The serial is kept in a counter per rule, company and period. The first time a
period is used the counter is aligned with the highest number the account
already holds for that series; otherwise an Odoo document could take a number
Kingdee already gave to a document created there. A refresh after a day aligns
the counter again, and the rule form offers a manual re-alignment.

A rule is looked up by Kingdee object and bill type, then by the company: a
company-specific row wins over the row without company. All Odoo document kinds
that land on one Kingdee object and bill type share the rule and the counter
(for example the material issue and the over-pick are both ``PRD_PickMtrl``).
"""

import logging
import re
from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

CLIENT_MODEL = "sn.wsd.kingdee.client"

RESET_SELECTION = [
    ("month", "Monthly"),
    ("none", "Never"),
]

DATE_SOURCE_SELECTION = [
    ("document", "Document Date"),
    ("create", "Creation Date"),
]

NUMBER_FIELD_SELECTION = [
    ("FBillNo", "FBillNo"),
    ("FNumber", "FNumber"),
]

# The account is read again after this delay before a number is allocated, so a
# document entered directly in Kingdee does not stay invisible for long.
KINGDEE_REFRESH_DELAY = timedelta(hours=24)


class SnWsdKingdeeNumberRule(models.Model):
    """One Kingdee coding rule, used to number the documents created here."""

    _name = "sn.wsd.kingdee.number.rule"
    _description = "Kingdee Document Numbering Rule"
    _order = "form_id, bill_type_number, company_id, id"

    name = fields.Char(string="Name", required=True, translate=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        "res.company", string="Company", index=True,
        help="Leave empty to apply to every company. A rule of the company wins "
             "over a rule without company.",
    )
    form_id = fields.Char(
        string="Kingdee Object", required=True, index=True,
        help="Form id of the Kingdee object, e.g. PUR_PurchaseOrder.",
    )
    bill_type_number = fields.Char(
        string="Kingdee Bill Type", default="", index=True,
        help="Number of the Kingdee bill type (FBillTypeID.FNumber), e.g. "
             "CGDD01_SYS. Leave empty for an object numbered without bill type "
             "(purchase price lists).",
    )
    prefix = fields.Char(
        string="Prefix", required=True,
        help="Fixed text before the date and the serial, e.g. CGDD or XSDD.",
    )
    date_format = fields.Char(
        string="Date Format", default="%y%m",
        help="Python strftime pattern for the date part of the number, e.g. "
             "%%y%%m gives 2612. Leave empty for a number without date.",
    )
    date_source = fields.Selection(
        DATE_SOURCE_SELECTION, string="Date Source",
        default="document", required=True,
        help="Document date: the business date of the document. Creation date: "
             "the date the record was created here (work reports).",
    )
    serial_padding = fields.Integer(
        string="Serial Width", default=4, required=True,
    )
    serial_reset = fields.Selection(
        RESET_SELECTION, string="Serial Reset",
        default="month", required=True,
        help="Monthly: the serial restarts each month. Never: one series across "
             "months and years.",
    )
    start_number = fields.Integer(
        string="Start Number", default=1, required=True,
    )
    kingdee_number_field = fields.Selection(
        NUMBER_FIELD_SELECTION, string="Kingdee Number Field",
        default="FBillNo", required=True,
        help="Field carrying the number on the Kingdee object: FBillNo on a "
             "document, FNumber on a purchase price list.",
    )
    counter_ids = fields.One2many(
        "sn.wsd.kingdee.number.counter", "rule_id", string="Counters",
    )

    @api.constrains("serial_padding", "start_number")
    def _check_serial_settings(self):
        for rule in self:
            if rule.serial_padding < 1:
                raise ValidationError(_("The serial width of a numbering rule "
                                        "must be at least 1."))
            if rule.start_number < 1:
                raise ValidationError(_("The start number of a numbering rule "
                                        "must be at least 1."))

    @api.constrains("active", "company_id", "form_id", "bill_type_number")
    def _check_rule_unique(self):
        for rule in self:
            if not rule.active:
                continue
            domain = [
                ("id", "!=", rule.id),
                ("active", "=", True),
                ("company_id", "=", rule.company_id.id or False),
                ("form_id", "=", rule.form_id),
                ("bill_type_number", "=", (rule.bill_type_number or "").strip()),
            ]
            if self.search_count(domain):
                raise ValidationError(_(
                    "A numbering rule already exists for %(form)s / %(bill_type)s "
                    "(%(company)s).",
                    form=rule.form_id,
                    bill_type=rule.bill_type_number or "-",
                    company=rule.company_id.display_name or _("All companies"),
                ))

    # ------------------------------------------------------------------
    # Company and rule lookup
    # ------------------------------------------------------------------
    @api.model
    def _sn_company_has_account(self, company):
        """Whether a company has an active Kingdee account to receive documents."""
        if not company:
            return False
        return bool(self.env["sn.wsd.kingdee.account"].sudo().search_count([
            ("active", "=", True),
            ("company_ids", "in", company.id),
        ]))

    @api.model
    def _sn_find_rule(self, form_id, bill_type_number=None, company=None):
        """Rule of a Kingdee object and bill type for a company."""
        company = company or self.env.company
        bill_type_number = (bill_type_number or "").strip()
        base = [
            ("active", "=", True),
            ("form_id", "=", form_id),
            ("bill_type_number", "=", bill_type_number),
        ]
        rule = self.search(base + [("company_id", "=", company.id)], limit=1)
        if rule:
            return rule
        return self.search(base + [("company_id", "=", False)], limit=1)

    @api.model
    def _sn_mark_unsynced(self, form_id, company=None):
        """Require the next allocation to read the account again.

        Called after a record was imported from Kingdee: the imported number may
        be higher than the counter, so the account is read before the next one.
        """
        company = company or self.env.company
        Counter = self.env["sn.wsd.kingdee.number.counter"].sudo()
        rules = self.sudo().search([
            ("active", "=", True),
            ("form_id", "=", form_id),
            "|", ("company_id", "=", False), ("company_id", "=", company.id),
        ])
        counters = Counter.search([
            ("rule_id", "in", rules.ids),
            ("company_id", "=", company.id),
        ])
        if counters:
            counters.write({"synced": False})

    @api.model
    def _sn_allocate_number(self, company, form_id, bill_type_number=None,                            document_date=None, create_date=None):
        """Next Kingdee number for a document, or ``False`` when not configured.

        A company without a Kingdee account keeps the native Odoo sequence, and
        a context flag lets an import or a conversion skip the allocation.
        """
        company = company or self.env.company
        if not self._sn_company_has_account(company):
            return False
        if self.env.context.get("sn_kingdee_skip_numbering"):
            return False
        rule = self._sn_find_rule(form_id, bill_type_number, company)
        if not rule:
            return False
        return rule._sn_next_number(
            company, document_date=document_date, create_date=create_date)

    def _sn_number_matches(self, number, company, document_date=None,
                           create_date=None):
        """Whether ``number`` follows this rule for the given dates."""
        self.ensure_one()
        number = (number or "").strip()
        if not number:
            return False
        company = self._sn_company_target(company or self.env.company)
        date_part, _period_key = self._sn_number_parts(
            company, document_date=document_date, create_date=create_date)
        return bool(self._sn_number_regex(date_part).match(number))

    @api.model
    def _sn_ensure_document_number(self, record, form_id, bill_type_number=None,
                                   document_date=None, target_field="name",
                                   force_new=False, force_sync=False):
        """Renumber a document not yet in Kingdee when its number is not a rule.

        Documents created before the numbering rules were configured still carry
        their Odoo sequence. When one of them is about to be saved to Kingdee for
        the first time, its number is replaced by a Kingdee-rule number so the
        account never receives an Odoo-style document number. Documents already
        in the account are never touched here.

        ``force_new`` allocates another number even when the current one already
        matches the rule (used after the account reported a number collision),
        and ``force_sync`` refreshes the counter from the account first.
        """
        if self.env.context.get("sn_kingdee_skip_numbering"):
            return False
        record.ensure_one()
        company = (
            record.company_id if "company_id" in record._fields and record.company_id
            else self.env.company)
        if not self._sn_company_has_account(company):
            return False
        rule = self._sn_find_rule(form_id, bill_type_number, company)
        if not rule:
            return False
        create_date = record.create_date or fields.Datetime.now()
        current = getattr(record, target_field, False) or ""
        if not force_new and rule._sn_number_matches(
                current, company, document_date=document_date,
                create_date=create_date):
            return False
        number = rule._sn_next_number(
            company, document_date=document_date, create_date=create_date,
            force_sync=force_sync)
        record.with_context(
            sn_kingdee_skip_numbering=True,
            tracking_disable=True,
        ).write({target_field: number})
        return number

    # ------------------------------------------------------------------
    # Allocation
    # ------------------------------------------------------------------
    def _sn_company_target(self, company):
        """Company record with its partner's timezone available."""
        return self.env["res.company"].sudo().browse(company.id)

    def _sn_local_date(self, company, value):
        """Local date of a date or datetime value, in the company's timezone."""
        if not value:
            value = fields.Datetime.now()
        if isinstance(value, str):
            text = value.strip()
            value = fields.Datetime.to_datetime(text) if (
                " " in text or "T" in text) else fields.Date.to_date(text)
        if isinstance(value, datetime):
            tz_name = (
                self.env.context.get("tz")
                or getattr(getattr(company, "partner_id", False), "tz", False)
                or "Asia/Shanghai"
            )
            local_value = fields.Datetime.context_timestamp(
                self.with_context(tz=tz_name), value)
            return local_value.date()
        return fields.Date.to_date(value)

    def _sn_number_parts(self, company, document_date=None, create_date=None):
        """``(date_part, period_key)`` of a number."""
        document = self._sn_local_date(company, document_date)
        created = self._sn_local_date(company, create_date) if create_date \
            else document
        base_date = created if self.date_source == "create" else document
        date_format = (self.date_format or "").strip()
        date_part = base_date.strftime(date_format) if date_format else ""
        period_key = base_date.strftime("%Y%m") if self.serial_reset == "month" \
            else ""
        return date_part, period_key

    def _sn_next_number(self, company, document_date=None, create_date=None,
                        force_sync=False):
        """Allocate and return the next number of this rule for ``company``."""
        self.ensure_one()
        company = self._sn_company_target(company or self.env.company)
        date_part, period_key = self._sn_number_parts(
            company, document_date=document_date, create_date=create_date)
        lock_key = "sn_kingdee_number:%s:%s:%s" % (
            self.id, company.id, period_key)
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))
        Counter = self.env["sn.wsd.kingdee.number.counter"].sudo()
        counter = Counter.search([
            ("rule_id", "=", self.id),
            ("company_id", "=", company.id),
            ("period_key", "=", period_key),
        ], limit=1)
        now = fields.Datetime.now()
        stale = bool(
            counter and counter.last_kingdee_sync
            and now - counter.last_kingdee_sync > KINGDEE_REFRESH_DELAY)
        need_sync = (
            force_sync or not counter or not counter.synced or stale
            or not counter.last_kingdee_sync)
        kingdee_max = 0
        synced = bool(counter and counter.synced)
        sync_disabled = self.env["sn.wsd.kingdee.account"].sudo(
        )._sync_disabled_for_company(company)
        if need_sync and not sync_disabled:
            try:
                kingdee_max = self._sn_kingdee_max_serial(
                    company, date_part, period_key)
                synced = True
            except Exception as error:  # noqa: BLE001 - keep the document creatable
                _logger.warning(
                    "Kingdee maximum number of %s / %s could not be read for %s: %s",
                    self.form_id, self.bill_type_number, company.name, error)
                synced = False
        current = counter.value if counter else 0
        base = max(current, kingdee_max)
        value = base + 1
        if value < (self.start_number or 1):
            value = self.start_number or 1
        values = {
            "value": value,
            "synced": synced,
            "last_kingdee_sync": now if synced else (
                counter.last_kingdee_sync if counter else False),
            "last_kingdee_max": max(kingdee_max, counter.last_kingdee_max
                                     if counter else 0),
        }
        if counter:
            counter.write(values)
        else:
            Counter.create({
                "rule_id": self.id,
                "company_id": company.id,
                "period_key": period_key,
                "value": value,
                "synced": synced,
                "last_kingdee_sync": values["last_kingdee_sync"],
                "last_kingdee_max": values["last_kingdee_max"],
            })
        padding = max(self.serial_padding or 1, 1)
        prefix = self.prefix or ""
        return "%s%s%s" % (prefix, date_part, str(value).zfill(padding))

    # ------------------------------------------------------------------
    # Reading the account's existing numbers
    # ------------------------------------------------------------------
    def _sn_number_regex(self, date_part):
        """Pattern matching a number of this rule, capturing the serial."""
        prefix = re.escape(self.prefix or "")
        date_format = (self.date_format or "").strip()
        if not date_format:
            return re.compile(r"^%s(\d+)$" % prefix)
        if self.serial_reset == "month":
            return re.compile(r"^%s%s(\d+)$" % (
                prefix, re.escape(date_part or "")))
        date_len = len(date_part or "")
        if not date_len:
            return re.compile(r"^%s(\d+)$" % prefix)
        date_pattern = (r"\d{%d}" % date_len if (date_part or "").isdigit()
                        else r".{%d}" % date_len)
        return re.compile(r"^%s%s(\d+)$" % (prefix, date_pattern))

    def _sn_kingdee_max_serial(self, company, date_part, period_key):
        """Highest serial the account already holds for this series."""
        client = self.env[CLIENT_MODEL].with_company(company)
        if not client.is_enabled():
            raise UserError(_("The Kingdee integration is not configured for %s.")
                            % company.display_name)
        field_name = self.kingdee_number_field or "FBillNo"
        if self.serial_reset == "month" and date_part:
            like_value = "%s%s%%" % (self.prefix or "", date_part)
        else:
            like_value = "%s%%" % (self.prefix or "")
        filter_string = "%s like '%s'" % (
            field_name, like_value.replace("'", "''"))
        regex = self._sn_number_regex(date_part)
        highest = 0
        for row in client.iter_bill_query(
                self.form_id, field_name, filter_string=filter_string,
                page_size=2000):
            number = str(row.get(field_name) or "").strip()
            if not number:
                continue
            match = regex.match(number)
            if not match:
                continue
            try:
                serial = int(match.group(1))
            except (TypeError, ValueError):
                continue
            highest = max(highest, serial)
        return highest

    # ------------------------------------------------------------------
    # Manual re-alignment
    # ------------------------------------------------------------------
    def action_sn_sync_counters(self):
        """Align the counters of this rule with the numbers of the account."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        for company in self.env["res.company"].sudo().search(
                [("active", "=", True)]):
            if self.company_id and company.id != self.company_id.id:
                continue
            if not self._sn_company_has_account(company):
                continue
            if self.env["sn.wsd.kingdee.account"].sudo(
                    )._sync_disabled_for_company(company):
                continue
            date_part, period_key = self._sn_number_parts(
                company, document_date=today, create_date=fields.Datetime.now())
            try:
                highest = self._sn_kingdee_max_serial(
                    company, date_part, period_key)
            except Exception as error:  # noqa: BLE001 - report per company
                raise UserError(_(
                    "The Kingdee numbers of %(company)s could not be read: "
                    "%(error)s",
                ) % {"company": company.display_name, "error": error})
            Counter = self.env["sn.wsd.kingdee.number.counter"].sudo()
            counter = Counter.search([
                ("rule_id", "=", self.id),
                ("company_id", "=", company.id),
                ("period_key", "=", period_key),
            ], limit=1)
            values = {
                "synced": True,
                "last_kingdee_sync": fields.Datetime.now(),
                "last_kingdee_max": highest,
            }
            if not counter:
                Counter.create({
                    "rule_id": self.id,
                    "company_id": company.id,
                    "period_key": period_key,
                    "value": max(highest, self.start_number - 1),
                    **values,
                })
            else:
                if highest > counter.value:
                    values["value"] = highest
                elif counter.value < self.start_number - 1:
                    values["value"] = self.start_number - 1
                counter.write(values)
        return True


class SnWsdKingdeeNumberCounter(models.Model):
    """Last serial allocated for a numbering rule, company and period."""

    _name = "sn.wsd.kingdee.number.counter"
    _description = "Kingdee Document Number Counter"
    _order = "rule_id, company_id, period_key"

    rule_id = fields.Many2one(
        "sn.wsd.kingdee.number.rule", string="Rule", required=True,
        ondelete="cascade", index=True,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
    )
    period_key = fields.Char(string="Period", default="", index=True)
    value = fields.Integer(string="Last Serial", default=0, required=True)
    synced = fields.Boolean(
        string="Aligned with Kingdee", default=False,
        help="Whether the counter was read against the account. A counter that "
             "is not aligned is aligned before its next number is allocated.",
    )
    last_kingdee_sync = fields.Datetime(string="Last Kingdee Read", readonly=True)
    last_kingdee_max = fields.Integer(string="Kingdee Maximum", readonly=True)

    _counter_unique = models.Constraint(
        "unique(rule_id, company_id, period_key)",
        "A numbering counter must be unique per rule, company and period.",
    )
