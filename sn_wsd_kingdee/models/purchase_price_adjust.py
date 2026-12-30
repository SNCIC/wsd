# -*- coding: utf-8 -*-
"""Purchase price adjustments (采购调价表, ``PUR_PAT``).

The account never lets a price be edited in a price list: a price moves through an
adjustment document, which names the price list, the material, the price before
and the price after, the kind of change (``FAdjustType``: A add, B modify, D
delete) and the validity range of the new price. The document is saved, submitted
and audited, and only then **made effective** (operation ``Effectitve``, the
spelling of the account) - which is what actually writes the new price into the
price list.

This model reproduces that lifecycle:

``draft``
    the proposal, editable;
``effective``
    applied to the Odoo price list (``action_apply()``), then pushed to the account
    as Save -> Submit -> Audit -> Effectitve.

Applying a line follows the account, which keeps **dated versions** of a price
rather than overwriting one row:

* **A (add)** opens a version at the start date of the line and closes the version
  it supersedes on that same day, exactly the way ``05.012`` holds
  ``J.04.001.0003`` until 2023-12-06 and the new price from 2023-12-06;
* **B (modify)** rewrites the price of the version in force at that date;
* **D (delete)** ends the version in force at that date, so it stops pricing
  without losing its history.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import PRICE_ADJUST_FORM_ID, PRICE_ADJUST_REASONS
from .kingdee_sync_mixin import (
    CLIENT_MODEL,
    KINGDEE_DOCUMENT_STATE,
    KINGDEE_PENDING_STATES,
    KINGDEE_SYNCED_STATES,
)
from .purchase_price_list import LONG_TERM_DATE

_logger = logging.getLogger(__name__)

# Number an adjustment created here takes. The account numbers its own with the
# ``CGTJ`` series; an Odoo document keeps its own prefix so the two never collide.
PRICE_ADJUST_SEQUENCE_CODE = "sn.purchase.price.adjust"

# Highest number of adjustments one console click sends.
PUSH_BATCH_LIMIT = 50

# Kind of change of one line (FAdjustType).
ADJUST_TYPE_SELECTION = [
    ("A", "Add"),
    ("B", "Modify"),
    ("D", "Delete"),
]

# States of the document here (the Kingdee status is kept beside, on
# ``kingdee_sync_state``).
ADJUST_STATE_SELECTION = [
    ("draft", "Draft"),
    ("effective", "Effective"),
]

# Answers of the account that mean "the document is already where we want it".
BENIGN_ACTION_ERRORS = (
    "已提交", "已经提交", "已审核", "已经审核", "已生效", "重复提交", "重复审核",
    "already submitted", "already audited",
)


class SnPurchasePriceAdjust(models.Model):
    """An adjustment of the prices of one or more price lists."""

    _name = "sn.purchase.price.adjust"
    _description = "Purchase Price Adjustment"
    _inherit = ["sn.wsd.kingdee.sync.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "date desc, id desc"
    _check_company_auto = True

    _kingdee_form_id = PRICE_ADJUST_FORM_ID
    _kingdee_number_field = None

    name = fields.Char(
        string="Adjustment Number", required=True, copy=False, readonly=True, index=True,
        default=lambda self: _("New"),
        help="Document number of the adjustment (FBillNo). It is the identity of the "
             "document in the account.",
    )
    description = fields.Char(
        string="Name", required=True, tracking=True,
        help="Name of the adjustment in the account (FName): what the change is about.",
    )
    date = fields.Date(
        string="Date", required=True, default=fields.Date.context_today, tracking=True,
        help="Date of the document (FDate).",
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
        default=lambda self: self.env.company,
    )
    reason = fields.Selection(
        PRICE_ADJUST_REASONS, string="Adjustment Reason", required=True,
        default="TJYY03_SYS", tracking=True,
        help="Reason of the change (FPaReason), from the list the account publishes.",
    )
    note = fields.Text(string="Note", help="Description of the document (FDescription).")
    state = fields.Selection(
        ADJUST_STATE_SELECTION, string="Status", default="draft", required=True,
        copy=False, readonly=True, tracking=True, index=True,
    )
    is_effective = fields.Boolean(
        string="Effective in Kingdee", copy=False, readonly=True,
        help="Whether the account made the adjustment effective (FEffectiveStatus).",
    )
    effective_at = fields.Datetime(
        string="Applied At", copy=False, readonly=True,
        help="When the new prices were written into the price lists here.",
    )
    line_ids = fields.One2many(
        "sn.purchase.price.adjust.line", "adjust_id", string="Prices", copy=True,
    )
    line_count = fields.Integer(string="Price Count", compute="_compute_line_count")

    @api.depends("line_ids")
    def _compute_line_count(self):
        for adjust in self:
            adjust.line_count = len(adjust.line_ids)

    # ------------------------------------------------------------------
    # Identity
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
                company, PRICE_ADJUST_FORM_ID, "",
                document_date=vals.get("date"),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
            elif not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    PRICE_ADJUST_SEQUENCE_CODE) or "/"
        return super().create(vals_list)

    def _kingdee_number(self):
        self.ensure_one()
        return (self.kingdee_number or self.name or "").strip()

    def _kingdee_ensure_numbering(self):
        self.ensure_one()
        if (self.kingdee_sync_state not in KINGDEE_PENDING_STATES
                or (self.kingdee_master_id or "").strip()):
            return False
        return self.env["sn.wsd.kingdee.number.rule"].sudo(
        )._sn_ensure_document_number(
            self, PRICE_ADJUST_FORM_ID, "",
            document_date=self.date,
            target_field="name")

    def _kingdee_status_number_field(self):
        """The number of the adjustment is ``FBillNo``, not ``FNumber``."""
        return "FBillNo"

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kingdee_check_ready(self):
        """Refuse a document the account cannot accept, before calling it."""
        self.ensure_one()
        if not self.line_ids:
            raise UserError(_("%s has no price to adjust.", self.display_name))
        not_in_kingdee = self.line_ids.filtered(
            lambda line: not line.price_list_id
            or not (line.price_list_id.kingdee_number or "").strip()
            or line.price_list_id.kingdee_sync_state not in KINGDEE_SYNCED_STATES)
        if not_in_kingdee:
            names = sorted({
                line.price_list_id.display_name for line in not_in_kingdee
                if line.price_list_id
            })
            raise UserError(_(
                "%(document)s cannot be pushed, these price lists are not in Kingdee "
                "yet: %(lists)s.",
                document=self.display_name,
                lists=", ".join(names) or "-",
            ))
        missing = self.line_ids.filtered(
            lambda line: not line.product_tmpl_id
            or not line.product_uom_id
            or not line.date_start
            or not (line.product_tmpl_id.kingdee_number or "").strip()
            or not (line.product_uom_id.kingdee_number or "").strip())
        if missing:
            names = sorted({
                line.product_tmpl_id.display_name for line in missing
                if line.product_tmpl_id
            })
            raise UserError(_(
                "%(document)s cannot be pushed, these entries lack a product, a unit "
                "with its Kingdee number or a start date: %(lines)s.",
                document=self.display_name,
                lines=", ".join(names) or "-",
            ))
        return True

    def _kingdee_ensure_price_lists(self):
        """Push the referenced price lists that are not in Kingdee yet.

        An adjustment names a price list by number (``FPriceListId``); asking the
        account to save one whose list does not exist there fails deep in the
        field resolution ("请选择价目表"). The lists are pushed here first (which
        also prepares and saves their supplier), and a list that still cannot be
        synchronized stops the adjustment with the reason it carries.
        """
        for adjust in self:
            price_lists = adjust.line_ids.mapped("price_list_id")
            pending = price_lists.filtered(
                lambda price_list: (
                    price_list.kingdee_sync_state not in KINGDEE_SYNCED_STATES
                    or not (price_list.kingdee_number or "").strip()))
            for price_list in pending:
                price_list.action_kingdee_save()
            failed = price_lists.filtered(
                lambda price_list: (
                    price_list.kingdee_sync_state not in KINGDEE_SYNCED_STATES
                    or not (price_list.kingdee_number or "").strip()))
            if failed:
                details = "; ".join(
                    "%s: %s" % (
                        price_list.display_name,
                        price_list.kingdee_sync_message or _("Unknown error"))
                    for price_list in failed)
                raise UserError(_(
                    "%(document)s cannot be pushed, these price lists are not in Kingdee "
                    "yet: %(lists)s.",
                    document=adjust.display_name,
                    lists=details,
                ))
        return True

    def _kingdee_line_payload(self, line):
        """One ``FPUR_PATENTRY`` of the payload."""
        entry = {
            "FPriceListId": {"FNumber": line.price_list_id.kingdee_number},
            "FMaterialId": {
                "FNumber": (line.product_tmpl_id.kingdee_number or "").strip()},
            "FUnitID": {"FNumber": (line.product_uom_id.kingdee_number or "").strip()},
            "FAdjustType": line.adjust_type,
            # The line shows the tax included price (the taxes of this database are
            # included in the price); the account keeps the tax excluded one beside
            # it, in its own fields.
            "FBeforePrice": line.before_tax_price,
            "FAfterPrice": line.after_tax_price,
            "FBeforeTaxPrice": line.before_price,
            "FAfterTaxPrice": line.after_price,
            "FBeforeTaxRate": line.before_tax_rate,
            "FAfterTaxRate": line.after_tax_rate,
            "FEffectiveDate": fields.Date.to_string(line.date_start),
            "FExpiryDate": fields.Date.to_string(line.date_end) or LONG_TERM_DATE,
        }
        if line.from_qty:
            entry["FFROMQTY"] = line.from_qty
        if line.note:
            entry["FNote"] = line.note
        return entry

    def _kingdee_payload(self, client):
        """``Save`` model of the adjustment: header flat, prices nested."""
        self.ensure_one()
        header = {
            "FBillNo": self._kingdee_number(),
            "FName": self.description,
            "FDate": fields.Date.to_string(self.date),
            "FPaReason": {"FNumber": self.reason},
        }
        org = client.get_default_org("create")
        if org:
            header["FPurchaseOrgId"] = {"FNumber": org}
        if self.note:
            header["FDescription"] = self.note
        header["FPUR_PATENTRY"] = [
            self._kingdee_line_payload(line) for line in self.line_ids]
        return header

    # ------------------------------------------------------------------
    # Applying the prices
    # ------------------------------------------------------------------
    def action_apply(self):
        """Write the new prices into the price lists, then push the document.

        The prices are written first: the user asked for the change, so it must not
        depend on the availability of the account. The push then runs in its own
        transaction (``_kingdee_run`` isolates each document) and a refusal leaves the
        document effective here with the reason on ``kingdee_sync_message``.
        """
        self.ensure_one()
        if self.state == "effective":
            raise UserError(_("%s is already effective.", self.display_name))
        if not self.line_ids:
            raise UserError(_("%s has no price to adjust.", self.display_name))
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        if client.is_enabled():
            self._kingdee_ensure_price_lists()
        self.line_ids._apply()
        self.write({
            "state": "effective",
            "effective_at": fields.Datetime.now(),
        })
        if self._kingdee_sync_disabled():
            return self._kingdee_notify(_("Kingdee"), _(
                "The prices were applied. Synchronization is disabled for the Kingdee "
                "account of %(company)s, so nothing was pushed.",
                company=self._kingdee_company().display_name))
        if not client.is_enabled():
            return self._kingdee_notify(_("Kingdee"), _(
                "The prices were applied. The Kingdee integration is not configured, "
                "so nothing was pushed."))
        return self.action_kingdee_push()

    def action_reset_draft(self):
        """Bring a document that was not applied back to draft."""
        for adjust in self:
            if adjust.state == "effective":
                raise UserError(_(
                    "%s is effective: its prices are in the price lists and cannot be "
                    "withdrawn by resetting the status.",
                    adjust.display_name,
                ))
        self.write({"state": "draft"})

    def unlink(self):
        """Refuse to delete a document whose prices are already in the lists.

        Deleting it would leave the new prices in the price lists (here and in the
        account) with no document explaining them. A wrong price is corrected by
        another adjustment, which is also how the account works.
        """
        effective = self.filtered(lambda record: record.state == "effective")
        if effective:
            raise UserError(_(
                "%(documents)s is effective: its prices are in the price lists. "
                "Correct them with another adjustment instead of deleting the "
                "document.",
                documents=", ".join(effective.mapped("display_name")),
            ))
        return super().unlink()

    # ------------------------------------------------------------------
    # Push
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_target_domain(self, form_id=None):
        """Only the applied documents are concerned by the synchronization.

        A draft adjustment changes nothing here and nothing in the account: counting
        it as "pending" would promise a push that must not happen.
        """
        return [("state", "=", "effective")]

    @api.model
    def _kingdee_push_price_adjusts(self, filter_string="", limit=0, dry_run=False,
                                    **_ignored):
        """Push the applied adjustments the account does not hold yet."""
        records = self.search([
            ("state", "=", "effective"),
            ("kingdee_sync_state", "in", KINGDEE_PENDING_STATES),
        ] + self._kingdee_company_domain(), limit=limit or PUSH_BATCH_LIMIT, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s adjustment(s) to send.") % len(records))
        if not records:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every adjustment is already in sync."))
        return records.action_kingdee_push()

    def action_kingdee_push(self):
        """Save, submit, audit and make the document effective in the account."""
        errors = {}
        for adjust in self:
            if adjust._kingdee_sync_disabled():
                raise UserError(_(
                    "Synchronization is disabled for the Kingdee account of "
                    "%(company)s. Enable it in Settings > Kingdee > Accounts before "
                    "synchronizing.",
                    company=adjust._kingdee_company().display_name,
                ))
        if any(self.env[CLIENT_MODEL].with_company(
                adjust.company_id or self.env.company).is_enabled() for adjust in self):
            for adjust in self:
                if not self.env[CLIENT_MODEL].with_company(
                        adjust.company_id or self.env.company).is_enabled():
                    continue
                try:
                    adjust._kingdee_ensure_price_lists()
                except Exception as err:  # noqa: BLE001 - reported on the record
                    errors[adjust.id] = str(err)

        def worker(record):
            if record.id in errors:
                raise UserError(errors[record.id])
            record._kingdee_push_one()

        return self._kingdee_run(_("Push to Kingdee"), worker)

    def _kingdee_push_one(self):
        """Drive one document through the four steps the account requires."""
        self.ensure_one()
        client = self.env[CLIENT_MODEL]
        number, model = self._kingdee_prepare_save()
        payload = client.save(PRICE_ADJUST_FORM_ID, model, res_record=self)
        result = client.get_result(payload)
        for api_name in ("Submit", "Audit", "Effectitve"):
            try:
                client.bill_action(
                    api_name, PRICE_ADJUST_FORM_ID, numbers=[number], res_record=self)
            except UserError as err:
                if not self._kingdee_is_benign_action_error(err):
                    raise
                _logger.info("Kingdee %s of %s: %s", api_name, number, err)
        self._kingdee_mark_done(
            "audited", _("Pushed to Kingdee and made effective."), number=number,
            master_id=result.get("Id"))
        self.write({"is_effective": True})

    def action_kingdee_pull(self):
        """Read the document status and the effective flag back from Kingdee.

        An adjustment is created here and never imported (the account's history of
        721 documents would replay old prices), so the read-back only fetches what
        the account decided about this document: its document status and whether
        it is effective. A document that was never saved there is reported instead
        of asking ``View`` for a number the account does not hold.
        """
        def worker(record):
            client = record.env[CLIENT_MODEL]
            number = record._kingdee_number()
            if not number:
                raise UserError(_("The record has no Kingdee number to identify it in Kingdee."))
            keys = "FBillNo,FDocumentStatus,FEffectiveStatus"
            payload = client.bill_query(
                PRICE_ADJUST_FORM_ID, keys,
                filter_string="FBillNo = '%s'" % number.replace("'", "''"),
                limit=1)
            rows = client.query_rows(payload, keys)
            if not rows:
                raise UserError(_(
                    "%(record)s has not been saved to Kingdee yet (number %(number)s): "
                    "push it before refreshing.",
                    record=record.display_name,
                    number=number,
                ))
            row = rows[0]
            status = str(row.get("FDocumentStatus") or "").strip()
            state = KINGDEE_DOCUMENT_STATE.get(status, "saved")
            effective = str(row.get("FEffectiveStatus") or "").strip() == "A"
            record._kingdee_mark_done(
                state, _("Refreshed from Kingdee."), number=number)
            record.write({"is_effective": effective})

        return self._kingdee_run(_("Refresh from Kingdee"), worker)

    @staticmethod
    def _kingdee_is_benign_action_error(error):
        text = str(error)
        return any(token in text for token in BENIGN_ACTION_ERRORS)


class SnPurchasePriceAdjustLine(models.Model):
    """One price of an adjustment: what it was, what it becomes."""

    _name = "sn.purchase.price.adjust.line"
    _description = "Purchase Price Adjustment Line"
    _order = "adjust_id, sequence, id"
    _check_company_auto = True

    adjust_id = fields.Many2one(
        "sn.purchase.price.adjust", string="Adjustment", required=True,
        ondelete="cascade", index=True,
    )
    sequence = fields.Integer(default=10)
    price_entry_id = fields.Many2one(
        "product.supplierinfo", string="Vendor Price", required=True,
        check_company=True, ondelete="restrict", index=True,
        domain="[('sn_price_list_id', '!=', False)]",
        help="Vendor price the adjustment changes. The price list, the material, "
             "the unit, the quantity range and the price before all come from it, "
             "so the buyer picks one row instead of a list and a product.",
    )
    price_list_id = fields.Many2one(
        "sn.purchase.price.list", string="Price List", store=True, readonly=True,
        related="price_entry_id.sn_price_list_id",
        help="Price list the price belongs to (FPriceListId), taken from the vendor "
             "price.",
    )
    partner_id = fields.Many2one(
        related="price_entry_id.partner_id", string="Vendor", store=True,
        index=True, readonly=True,
    )
    currency_id = fields.Many2one(
        related="price_entry_id.currency_id", string="Currency", readonly=True,
    )
    company_id = fields.Many2one(
        related="adjust_id.company_id", string="Company", store=True, index=True,
        readonly=True,
    )
    product_tmpl_id = fields.Many2one(
        related="price_entry_id.product_tmpl_id", string="Product", store=True,
        readonly=True,
    )
    product_uom_id = fields.Many2one(
        related="price_entry_id.product_uom_id", string="Pricing Unit",
        store=True, readonly=True,
    )
    sn_material_specification = fields.Char(
        string="Material Specification",
        related="price_entry_id.sn_material_specification",
        store=True, readonly=True,
    )
    adjust_type = fields.Selection(
        ADJUST_TYPE_SELECTION, string="Adjustment Type", required=True, default="A",
        help="Add a new price (the price becomes valid from the date of the line and "
             "the previous one ends that day), modify the price in force (the version "
             "is rewritten, dates included, as the account does), or delete it.",
    )
    from_qty = fields.Float(
        string="From Quantity", digits="Product Unit", readonly=True,
        related="price_entry_id.min_qty",
        help="Lower bound of the quantity range the price applies to (FFROMQTY), "
             "taken from the vendor price.",
    )
    before_price = fields.Float(
        string="Price Before", digits="Product Price", readonly=True,
        help="Tax included unit price the price list holds before the change "
             "(FBeforeTaxPrice).",
    )
    after_price = fields.Float(
        string="Price After", digits="Product Price", required=True,
        help="Tax included unit price the price list holds after the change "
             "(FAfterTaxPrice).",
    )
    before_tax_price = fields.Float(
        string="Price Without Tax Before", digits="Product Price", readonly=True,
        help="Tax excluded unit price before the change (FBeforePrice).",
    )
    after_tax_price = fields.Float(
        string="Price Without Tax After", digits="Product Price",
        help="Tax excluded unit price after the change (FAfterPrice).",
    )
    before_tax_rate = fields.Float(
        string="Tax Rate Before (%)", digits=(16, 4), readonly=True,
        help="Tax rate before the change (FBeforeTaxRate).",
    )
    after_tax_rate = fields.Float(
        string="Tax Rate After (%)", digits=(16, 4),
        help="Tax rate after the change (FAfterTaxRate).",
    )
    adjust_range = fields.Float(
        string="Change (%)", digits=(16, 4), compute="_compute_adjust_range",
        help="Percentage of the change, computed from the two prices.",
    )
    date_start = fields.Date(
        string="Valid From", required=True, default=fields.Date.context_today,
        help="Start of the validity of the new price (FEffectiveDate).",
    )
    date_end = fields.Date(
        string="Valid To",
        help="End of the validity of the new price (FExpiryDate). Empty means the "
             "price never expires.",
    )
    note = fields.Char(string="Note", help="Note of the line (FNote).")

    @api.depends("before_price", "after_price")
    def _compute_adjust_range(self):
        for line in self:
            if not line.before_price:
                line.adjust_range = 0.0
                continue
            line.adjust_range = (
                (line.after_price - line.before_price) / line.before_price * 100.0)

    def _tax_factor(self):
        """Multiplier between the tax excluded and the tax included price."""
        self.ensure_one()
        return 1.0 + (self.after_tax_rate or 0.0) / 100.0

    @api.onchange("after_price")
    def _onchange_after_price(self):
        """Fill the tax excluded price from the price the buyer types.

        The price of the line is the tax included one, the way this database prices
        its purchases (Settings > Taxes > Price = tax included); the tax excluded
        figure follows it at the rate of the line, which is the pair the account
        stores (``FTaxPrice`` and ``FPrice``).
        """
        for line in self:
            factor = line._tax_factor() or 1.0
            line.after_tax_price = round(line.after_price / factor, 6)

    @api.onchange("after_tax_price")
    def _onchange_after_tax_price(self):
        """Fill the price back from a tax excluded figure the buyer typed."""
        for line in self:
            line.after_price = round(
                line.after_tax_price * (line._tax_factor() or 1.0), 6)

    @api.onchange("after_tax_rate")
    def _onchange_after_tax_rate(self):
        """A new rate moves the tax excluded price, the price staying the base."""
        for line in self:
            factor = line._tax_factor() or 1.0
            line.after_tax_price = round(line.after_price / factor, 6)

    @api.onchange("price_entry_id")
    def _onchange_price_entry(self):
        """Carry the chosen vendor price into the adjustment.

        One pick fills the list, the material, the unit, the quantity range, the
        price before and the validity; the buyer only types the new price.
        """
        for line in self:
            entry = line.price_entry_id
            if not entry:
                continue
            factor = 1.0 + (entry.sn_tax_rate or 0.0) / 100.0
            exclude_tax = entry.sn_price_exclude_tax or round(
                entry.price / factor, 6)
            line.before_price = entry.price
            line.before_tax_price = exclude_tax
            line.before_tax_rate = entry.sn_tax_rate
            line.after_price = entry.price
            line.after_tax_rate = entry.sn_tax_rate
            line.after_tax_price = exclude_tax
            # The change takes effect today by default: an added price opens a
            # version from today and closes the one it supersedes the same day, so
            # the history of the list stays readable. A version that already ended
            # is not reopened.
            today = fields.Date.context_today(line)
            line.date_start = today
            line.date_end = entry.date_end if (entry.date_end or today) >= today else False

    def _find_version(self):
        """The vendor price the line changes: the one the buyer picked.

        Picking the row makes the change unambiguous when the list holds several
        versions of the same material (the old lookup took the version in force on
        the start date, which is only a guess).
        """
        self.ensure_one()
        return self.price_entry_id

    @api.model_create_multi
    def create(self, vals_list):
        """Keep the "before" prices when a caller creates a line directly.

        The onchange fills them in the form, but a caller that creates the line
        without the form (an import, an adjustment prepared by a purchase order)
        only names the vendor price: the figures the document changes are read
        from it here, the way the form would.
        """
        for vals in vals_list:
            if not vals.get("price_entry_id"):
                continue
            if (vals.get("before_price") and vals.get("before_tax_price")
                    and vals.get("before_tax_rate")):
                continue
            entry = self.env["product.supplierinfo"].browse(vals["price_entry_id"])
            rate = vals.get("before_tax_rate")
            if rate is None:
                rate = entry.sn_tax_rate or 0.0
                vals["before_tax_rate"] = rate
            if not vals.get("before_price"):
                vals["before_price"] = entry.price
            if not vals.get("before_tax_price"):
                factor = 1.0 + (rate or 0.0) / 100.0
                vals["before_tax_price"] = entry.sn_price_exclude_tax or round(
                    entry.price / factor, 6)
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------
    def _version_values(self):
        """Values a new or updated price version carries."""
        self.ensure_one()
        values = {
            # The price of a row is the tax included one (see the taxes of this
            # database); the tax excluded figure sits beside it.
            "price": self.after_price,
            "sn_tax_price": self.after_price,
            "sn_price_exclude_tax": self.after_tax_price,
            "sn_tax_rate": self.after_tax_rate,
            "date_start": self.date_start,
            "date_end": self.date_end or False,
            "sn_disabled": False,
            "sn_approved": True,
        }
        if self.note:
            values["sn_note"] = self.note
        return values

    def _apply(self):
        """Write the change of this line into its price list."""
        for line in self.with_context(sn_approval_write=True):
            version = line._find_version()
            if version:
                missing = {}
                if not line.before_price:
                    missing["before_price"] = version.price
                if not line.before_tax_price:
                    rate = version.sn_tax_rate or 0.0
                    missing["before_tax_price"] = (
                        version.sn_price_exclude_tax
                        or round(version.price / (1.0 + rate / 100.0), 6))
                if not line.before_tax_rate:
                    missing["before_tax_rate"] = version.sn_tax_rate
                if missing:
                    # The document has to say what it changes: the "before" prices
                    # are read from the version in force, so a document created
                    # without the onchange (an import, an adjustment created by a
                    # purchase order) is still complete when it is pushed.
                    line.write(missing)
            if line.adjust_type == "D":
                if version:
                    # A deleted price is not removed: its validity ends where the
                    # adjustment says, so the history of the list stays readable.
                    version.write({
                        "date_end": line.date_start,
                        "sn_approved": True,
                    })
                continue
            if line.adjust_type == "A":
                # An added price is a **new** version, unless one already starts that
                # very day: the account then only fills it in.
                same_day = version.filtered(
                    lambda entry: entry.date_start == line.date_start)
                if same_day:
                    same_day.write(line._version_values())
                else:
                    line._open_version()
                continue
            if version:
                version.write(line._version_values())
            else:
                line._open_version()

    def _open_version(self):
        """Open a new price version, closing the one it supersedes."""
        self.ensure_one()
        price_list = self.price_list_id
        # The version still open on the start date ends that day: the account keeps
        # consecutive ranges (2023-05-22 -> 2023-12-06, then 2023-12-06 -> ...), and
        # two overlapping versions would make the purchase flow pick the cheaper one.
        superseded = price_list.line_ids.filtered(
            lambda line: line.product_tmpl_id == self.product_tmpl_id
            and (not line.product_uom_id
                 or line.product_uom_id == self.product_uom_id)
            and float(line.min_qty or 0.0) == float(self.from_qty or 0.0)
            and (not line.date_start or line.date_start < self.date_start)
            and (not line.date_end or line.date_end >= self.date_start),
        )
        for line in superseded:
            line.write({
                "date_end": self.date_start,
                "sn_approved": True,
            })
        values = dict(
            self._version_values(),
            sn_price_list_id=price_list.id,
            partner_id=price_list.partner_id.id,
            currency_id=price_list.currency_id.id,
            company_id=price_list.company_id.id,
            product_tmpl_id=self.product_tmpl_id.id,
            product_uom_id=self.product_uom_id.id,
            min_qty=self.from_qty or 0.0,
        )
        self.env["product.supplierinfo"].create(values)
