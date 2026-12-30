# -*- coding: utf-8 -*-
"""Purchase price lists (采购价目表, ``PUR_PriceCategory``).

The account keeps its purchase prices in a **price list per supplier**: a header
naming the supplier, the currency and the kind of price, and one entry per
material with its unit, its dated validity and its price. Measured on this account
on 2026-12-08: 1435 price lists, several of them for the same supplier (``01.027``
holds ``CGJM000510`` and ``CGJM000511``, each with its own materials), and each
entry repeated once per price version (``05.012`` holds ``J.04.001.0003`` at
148.67 from 2023-05-22 and at 129.20 from 2023-12-06).

Odoo has no such document: its vendor prices are the flat rows of
``product.supplierinfo``. The two shapes meet exactly - a Kingdee entry is a
supplier, a material, a unit, a quantity range and a date range, which is what a
``product.supplierinfo`` row holds - so this module adds the **header** and keeps
the entries where the purchase flow reads them (see
``models/product_supplierinfo.py``). A purchase order line then prices itself
through ``_select_seller()`` with no extra code.

Directions:

* **Kingdee to Odoo** reads the price lists and their entries, adopting a supplier,
  a material and a unit already synchronized. An entry whose material is unknown
  is reported and skipped rather than created: the catalogue belongs to the
  materials synchronization.
* **Odoo to Kingdee** saves the header and its entries (``Save``, then ``Submit``
  and ``Audit`` on request). The number is the identity, so a retry updates the
  list instead of creating a second one.
"""

import logging

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .kingdee_client import PRICE_LIST_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES
from .product_supplierinfo import PRICE_BAND_FLOOR_RATIO

_logger = logging.getLogger(__name__)

# Highest number of price lists one console click sends: a price list is one WebAPI
# call (with its entries nested), so the batch is smaller than the material one.
PUSH_BATCH_LIMIT = 50

# Header fields of a price list, as read by BillQuery. The entries are read in the
# same query: the account answers one row per **entry**, the header repeating on
# each of them (the same shape the receivable conditions have).
PRICE_LIST_HEADER_FIELDS = (
    "FID",
    "FNumber",
    "FName",
    "FSupplierID.FNumber",
    "FCurrencyID.FNumber",
    "FPriceType",
    "FPriceObject",
    "FIsIncludedTax",
    "FIsPriceExcludeTax",
    "FDefPriceListId",
    "FDescription",
    "FDocumentStatus",
    "FForbidStatus",
)

# Entry fields of a price list. ``FEntryID`` is **not** queryable (the account
# answers "输出的字段FEntryID…没有找到映射"), so an entry is identified by its
# business key: material, unit, quantity range and start date.
PRICE_LIST_ENTRY_FIELDS = (
    "FMaterialId.FNumber",
    "FMaterialId.FName",
    "FUnitID.FNumber",
    "FPrice",
    "FTaxPrice",
    "FTaxRate",
    "FUpPrice",
    "FDownPrice",
    "FFROMQTY",
    "FToQty",
    "FEntryEffectiveDate",
    "FEntryExpiryDate",
    "FDisableStatus",
    "FNote",
    "FPriceCoefficient",
)

PRICE_LIST_QUERY_FIELDS = PRICE_LIST_HEADER_FIELDS + PRICE_LIST_ENTRY_FIELDS

# A ``View`` answers the property names of the form (``Number``, ``Name``,
# ``DocumentStatus``, ``SupplierID.Number``) while a ``BillQuery`` row carries the
# field keys (``FNumber``, ``FName``, ``FDocumentStatus``, ``FSupplierID.FNumber``).
# The read-back is normalised through this table so the document status and the
# header values keep the same shape the import reads; without it a refresh of a
# price list ended in "saved" instead of "audited".
PRICE_LIST_VIEW_KEYS = {
    "FNumber": "Number",
    "FName": "Name",
    "FDescription": "NOTE",
    "FSupplierID.FNumber": "SupplierID.Number",
    "FCurrencyID.FNumber": "CurrencyID.Number",
    "FPriceType": "PriceType",
    "FPriceObject": "PriceObject",
    "FIsIncludedTax": "IsIncludedTax",
    "FIsPriceExcludeTax": "IsPriceExcludeTax",
    "FDefPriceListId": "DefPriceListId",
    "FDocumentStatus": "DocumentStatus",
    "FForbidStatus": "ForbidStatus",
}

# Kind of price a price list holds (FPriceType).
PRICE_TYPE_SELECTION = [
    ("2", "Purchase"),
    ("3", "Subcontracting"),
    ("4", "VMI"),
    ("5", "Subcontracting Operation"),
    ("6", "Operation Cooperation"),
]

# What the entries of a price list point at (FPriceObject).
PRICE_OBJECT_SELECTION = [
    ("A", "By Material"),
    ("C", "By Material Group"),
]

# Expiry date the account writes on an entry that never expires.
LONG_TERM_DATE = "2100-01-01"

# FDisableStatus of an entry: A disabled, B enabled.
ENTRY_DISABLED_STATUS = "A"
ENTRY_ENABLED_STATUS = "B"

# Number the list takes when it is created here. The account numbers its own lists
# with the ``CGJM`` series; a list created in Odoo keeps its own prefix so the two
# series never collide.
PRICE_LIST_SEQUENCE_CODE = "sn.purchase.price.list"


class SnPurchasePriceList(models.Model):
    """The price file of one supplier, with its dated price versions."""

    _name = "sn.purchase.price.list"
    _description = "Purchase Price List"
    _inherit = ["sn.wsd.kingdee.sync.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "partner_id, id"
    _check_company_auto = True

    _kingdee_form_id = PRICE_LIST_FORM_ID
    _kingdee_query_fields = PRICE_LIST_QUERY_FIELDS
    # The Kingdee number is the identity and is stored on kingdee_number itself:
    # nothing else on the record mirrors it.
    _kingdee_number_field = None
    # Every company has its own Kingdee account and numbers its own list series, so
    # the same number may exist once per company (as on res.partner and
    # product.template) but never twice inside one company.
    _kingdee_number_unique = models.Constraint(
        "UNIQUE(company_id, kingdee_number)",
        "The Kingdee number must be unique per company.",
    )
    _kingdee_value_map = {
        "FName": "name",
        "FDescription": "note",
        "FPriceType": "price_type",
        "FPriceObject": "price_object",
    }

    @classmethod
    def _kingdee_data_from_view(cls, data, form_id=None):
        """Normalise a price list ``View`` answer to the query key shape."""
        values = {}
        for key in cls._kingdee_query_fields_for(form_id):
            view_key = PRICE_LIST_VIEW_KEYS.get(key, key)
            values[key] = cls._kingdee_text(cls._kingdee_nested_value(data, view_key))
        return values

    name = fields.Char(
        string="Name", required=True, tracking=True,
        help="Name of the price list in the account (FName).",
    )
    partner_id = fields.Many2one(
        "res.partner", string="Vendor", required=True, index=True,
        check_company=True, tracking=True,
        domain="[('supplier_rank', '>', 0)]",
        context={"res_partner_search_mode": "supplier"},
        help="Supplier this price file belongs to (FSupplierID).",
    )
    currency_id = fields.Many2one(
        "res.currency", string="Currency", required=True, tracking=True,
        default=lambda self: self.env.company.currency_id,
        help="Currency of every price of the list (FCurrencyID).",
    )
    price_type = fields.Selection(
        PRICE_TYPE_SELECTION, string="Price Type", required=True, default="2",
        help="Kind of price the list holds (FPriceType).",
    )
    price_object = fields.Selection(
        PRICE_OBJECT_SELECTION, string="Applies To", required=True, default="A",
        help="Whether the entries name materials or material groups (FPriceObject).",
    )
    is_included_tax = fields.Boolean(
        string="Prices Include Tax", default=True,
        help="Whether the account reads the prices of the list as tax included "
             "(FIsIncludedTax). Informative: an Odoo vendor price is always tax "
             "excluded and the entry keeps the taxed figure beside it.",
    )
    is_price_exclude_tax = fields.Boolean(
        string="Tax Outside Price", default=True,
        help="Whether the tax is added outside the price (FIsPriceExcludeTax).",
    )
    is_default_price_list = fields.Boolean(
        string="Default Price List",
        help="Whether the account uses this list when a purchase order prices a "
             "material of this supplier without naming a list (FDefPriceListId). A "
             "supplier may hold several lists; marking one moves the default of the "
             "account to it.",
    )
    note = fields.Text(string="Note", help="Note of the list (FDescription).")
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
        default=lambda self: self.env.company,
    )
    line_ids = fields.One2many(
        "product.supplierinfo", "sn_price_list_id", string="Entries", copy=True,
        help="Vendor prices of the list. They are the rows the purchase flow reads, "
             "so a price list entry and a vendor price are the same record.",
    )
    line_count = fields.Integer(string="Entry Count", compute="_compute_line_count")
    sn_all_entries_approved = fields.Boolean(
        string="Entries Approved",
        compute="_compute_sn_all_entries_approved",
        help="Whether every entry of the list is approved for Kingdee.",
    )
    sn_approval_requested = fields.Boolean(
        string="Approval Requested", copy=False, readonly=True,
        help="Whether the pending entries were submitted to a Purchase Manager "
             "for approval.",
    )
    sn_approval_requested_by = fields.Many2one(
        "res.users", string="Approval Requested By", copy=False, readonly=True,
        help="User who submitted the pending entries for approval.",
    )
    sn_approval_requested_at = fields.Datetime(
        string="Approval Requested At", copy=False, readonly=True,
        help="When the pending entries were submitted for approval.",
    )
    sn_approval_state = fields.Selection(
        [
            ("empty", "No Entries"),
            ("to_submit", "To Submit"),
            ("submitted", "Submitted for Approval"),
            ("approved", "Approved for Kingdee"),
        ],
        string="Approval Status", compute="_compute_sn_approval_state",
        store=True, index=True,
        help="Where the list stands before it can be synchronized with Kingdee.",
    )

    @api.depends("line_ids", "line_ids.sn_approved", "sn_approval_requested")
    def _compute_sn_approval_state(self):
        for price_list in self:
            if not price_list.line_ids:
                price_list.sn_approval_state = "empty"
            elif price_list._sn_all_entries_approved():
                price_list.sn_approval_state = "approved"
            elif price_list.sn_approval_requested:
                price_list.sn_approval_state = "submitted"
            else:
                price_list.sn_approval_state = "to_submit"

    @api.depends("line_ids", "line_ids.sn_approved")
    def _compute_sn_all_entries_approved(self):
        for price_list in self:
            price_list.sn_all_entries_approved = price_list._sn_all_entries_approved()

    def _sn_all_entries_approved(self):
        self.ensure_one()
        return bool(self.line_ids) and all(self.line_ids.mapped("sn_approved"))

    @api.depends("line_ids")
    def _compute_line_count(self):
        for price_list in self:
            price_list.line_count = len(price_list.line_ids)

    def _sn_notify_approval_requested(self):
        """Notify the Purchase Managers and leave an activity on the list."""
        self.ensure_one()
        pending_count = len(self.line_ids.filtered(lambda line: not line.sn_approved))
        group = self.env.ref(
            "purchase.group_purchase_manager", raise_if_not_found=False)
        managers = group.sudo().all_user_ids.filtered(
            lambda user: user.active and not user.share and user.id != SUPERUSER_ID
            and (not user.company_ids or self.company_id in user.company_ids)
        ) if group else self.env["res.users"].browse()
        self.message_post(
            body=_("%(user)s submitted %(count)s entry(ies) of this price list for "
                   "approval.") % {
                "user": self.env.user.name, "count": pending_count},
            partner_ids=managers.mapped("partner_id").ids,
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )
        activity_type = self.env.ref(
            "mail.mail_activity_data_todo", raise_if_not_found=False)
        if not activity_type or not managers:
            return
        Activity = self.env["mail.activity"].sudo()
        already = Activity.search([
            ("res_model", "=", self._name),
            ("res_id", "=", self.id),
            ("activity_type_id", "=", activity_type.id),
            ("user_id", "in", managers.ids),
        ]).mapped("user_id")
        values = [{
            "res_model_id": self.env["ir.model"]._get_id(self._name),
            "res_id": self.id,
            "activity_type_id": activity_type.id,
            "summary": _("Approve purchase price list"),
            "user_id": user.id,
            "date_deadline": fields.Date.context_today(self),
        } for user in managers - already]
        if values:
            Activity.create(values)

    def _sn_clear_approval_request(self):
        """Close the pending approval requests and their activities."""
        requested = self.filtered(lambda price_list: price_list.sn_approval_requested)
        if not requested:
            return
        requested.write({
            "sn_approval_requested": False,
            "sn_approval_requested_by": False,
            "sn_approval_requested_at": False,
        })
        activity_type = self.env.ref(
            "mail.mail_activity_data_todo", raise_if_not_found=False)
        if activity_type:
            self.env["mail.activity"].sudo().search([
                ("res_model", "=", self._name),
                ("res_id", "in", requested.ids),
                ("activity_type_id", "=", activity_type.id),
            ]).unlink()

    def action_sn_submit_approval(self):
        """Submit the pending entries to the Purchase Managers for approval.

        The buyer prepares the prices and submits the list; the Purchase Managers
        receive the request in their activities and their inbox, and approving it
        (``action_sn_approve``) is what saves the list to the account.
        """
        submitted = self.browse()
        for price_list in self:
            if not price_list.line_ids:
                raise UserError(_(
                    "%s has no entry to submit for approval.", price_list.display_name))
            if price_list._sn_all_entries_approved() or price_list.sn_approval_requested:
                continue
            price_list.write({
                "sn_approval_requested": True,
                "sn_approval_requested_by": self.env.user.id,
                "sn_approval_requested_at": fields.Datetime.now(),
            })
            price_list._sn_notify_approval_requested()
            submitted |= price_list
        if not submitted:
            return self._kingdee_notify(_("Purchase Price List"), _(
                "There is no pending entry to submit for approval."))
        return self._kingdee_notify(_("Purchase Price List"), _(
            "%(count)s price list(s) submitted for approval.") % {
            "count": len(submitted)})

    def action_sn_approve(self):
        """Approve the pending entries, then push the list to Kingdee.

        Mirrors the approval of a purchase order: the buyer prepares the prices
        and a Purchase Manager approves them, which is what sends the list to the
        account.
        """
        if not self.env.user.has_group("purchase.group_purchase_manager"):
            raise AccessError(_("Only a Purchase Manager can approve purchase price lists."))
        for price_list in self:
            pending = price_list.line_ids.filtered(lambda line: not line.sn_approved)
            if not pending:
                raise UserError(_(
                    "%s has no entry waiting for approval.", price_list.display_name))
            pending.with_context(sn_approval_write=True).write({
                "sn_approved": True,
                "sn_approved_by": self.env.user.id,
                "sn_approved_at": fields.Datetime.now(),
            })
            price_list._sn_clear_approval_request()
            price_list.message_post(
                body=_("%s approved the entries for Kingdee synchronization.") % (
                    self.env.user.name),
                message_type="comment", subtype_xmlid="mail.mt_note",
            )
        if not self.env[CLIENT_MODEL].is_enabled():
            return self._kingdee_notify(_("Kingdee"), _(
                "The entries were approved. The Kingdee integration is not configured, "
                "so nothing was pushed."))
        return self.action_kingdee_save()

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Give a new list its Kingdee number, so it can be pushed and retried.

        The number is the identity of the list in the account: allocating it at
        creation means the push of a record created here is idempotent from the
        first attempt, and a failed push is retried against the same list.
        """
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if (vals.get("kingdee_number") or "").strip():
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, PRICE_LIST_FORM_ID, "",
                document_date=fields.Date.context_today(self),
                create_date=fields.Datetime.now())
            if number:
                vals["kingdee_number"] = number
            else:
                vals["kingdee_number"] = self.env["ir.sequence"].next_by_code(
                    PRICE_LIST_SEQUENCE_CODE) or False
        return super().create(vals_list)

    def _kingdee_number(self):
        self.ensure_one()
        return (self.kingdee_number or "").strip()

    def _kingdee_ensure_numbering(self):
        self.ensure_one()
        if (self.kingdee_sync_state not in KINGDEE_PENDING_STATES
                or (self.kingdee_master_id or "").strip()):
            return False
        return self.env["sn.wsd.kingdee.number.rule"].sudo(
        )._sn_ensure_document_number(
            self, PRICE_LIST_FORM_ID, "",
            document_date=fields.Date.context_today(self),
            target_field="kingdee_number")

    # ------------------------------------------------------------------
    # Values of the record
    # ------------------------------------------------------------------
    def _kingdee_check_ready(self):
        """Refuse a list the account cannot accept, before calling it."""
        self.ensure_one()
        supplier_number = (self.partner_id.kingdee_supplier_number or "").strip()
        if not supplier_number:
            raise UserError(_(
                "%(vendor)s has no Kingdee number: synchronize the supplier before "
                "pushing its price list.",
                vendor=self.partner_id.display_name,
            ))
        if not (self._kd_currency_number(self.currency_id) or "").strip():
            raise UserError(_(
                "%s has no Kingdee number: synchronize the currencies first.",
                self.currency_id.display_name,
            ))
        if not self.line_ids:
            raise UserError(_("%s has no entry to push.", self.display_name))
        pending = self.line_ids.filtered(lambda line: not line.sn_approved)
        if pending:
            raise UserError(_(
                "%(list)s cannot be pushed, these entries are waiting for approval: "
                "%(lines)s.",
                list=self.display_name,
                lines=", ".join(pending.mapped("product_tmpl_id.display_name")) or "-",
            ))
        missing = self.line_ids.filtered(
            lambda line: not line.product_tmpl_id or not line.product_uom_id
            or not line.date_start
            or not (line.product_uom_id.kingdee_number or "").strip())
        if missing:
            raise UserError(_(
                "%(list)s cannot be pushed, these entries lack a product, a unit with "
                "its Kingdee number or a start date: %(lines)s.",
                list=self.display_name,
                lines=", ".join(missing.mapped("product_tmpl_id.display_name")) or "-",
            ))
        without_price = self.line_ids.filtered(lambda line: line.price <= 0)
        if without_price:
            raise UserError(_(
                "%(list)s cannot be pushed, these entries have no price: %(lines)s.",
                list=self.display_name,
                lines=", ".join(without_price.mapped("product_tmpl_id.display_name")) or "-",
            ))
        return True

    def _kingdee_price_band(self, line):
        """Ceiling and floor the account requires on every entry.

        Both are mandatory there and a zero counts as "not filled" ("字段价格下限是
        必填项"), so an entry that leaves them empty is sent with the band the account
        itself uses: the ceiling at the tax included price and the floor at 81 % of
        it. Measured on 25 entries of this account on 2026-12-08: 20 follow exactly
        that rule, the others widen the ceiling by 5 % or lift the floor to 95 %.
        Both values stay editable on the entry, so a tighter band is one field away.
        """
        base = line.price or line.sn_tax_price
        up_price = line.sn_up_price or base
        down_price = line.sn_down_price or round(base * PRICE_BAND_FLOOR_RATIO, 6)
        return up_price, down_price

    @staticmethod
    def _kingdee_entry_key(product_number, unit_number, min_qty, date_start):
        """Business key identifying one price list entry in the account."""
        return (
            (product_number or "").strip(),
            (unit_number or "").strip(),
            round(float(min_qty or 0.0), 6),
            str(date_start or "")[:10],
        )

    def _kingdee_existing_entry_ids(self, client):
        """Entry id (``FEntryID``) of every entry the account already holds.

        A ``Save`` of an existing bill replaces its entry collection
        (``IsDeleteEntry``): an entry sent without its ``FEntryID`` is taken as a new
        row and the existing row of the same key is deleted. The account refuses
        to delete a row that was pushed down to a purchase price adjustment
        ("不允许删除已经下推的数据行"), which made the re-save of every price list
        whose rows had been adjusted fail. ``FEntryID`` is not queryable by
        ``BillQuery``, but the ``View`` answer carries it as ``Id`` of each entry.
        """
        self.ensure_one()
        master_id = (self.kingdee_master_id or "").strip()
        if not master_id.isdigit() or not client.is_enabled():
            return {}
        payload = client.view(
            self._kingdee_active_form(), record_id=int(master_id), res_record=self)
        data = client.get_response_data(payload)
        entries = data.get("PriceListEntry") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return {}
        mapping = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("Id") or "").strip()
            if not entry_id.isdigit():
                continue
            key = self._kingdee_entry_key(
                self._kingdee_text(entry.get("MaterialId")),
                self._kingdee_text(entry.get("UnitId")),
                self._kingdee_float(entry.get("FROMQTY")),
                entry.get("EffectiveDate"),
            )
            mapping.setdefault(key, int(entry_id))
        return mapping

    def _kingdee_entry_payload(self, line, entry_id=None):
        """One ``FPriceListEntry`` of the payload."""
        product_number = (line.product_tmpl_id.kingdee_number or "").strip()
        if not product_number:
            raise UserError(_(
                "%s has no Kingdee number: synchronize the materials first.",
                line.product_tmpl_id.display_name,
            ))
        up_price, down_price = self._kingdee_price_band(line)
        # A row entered by hand may carry the price only: the account still wants
        # both figures, so the tax excluded one is derived at the rate of the row.
        rate = line.sn_tax_rate or 0.0
        price_exclude_tax = line.sn_price_exclude_tax or (
            round(line.price / (1.0 + rate / 100.0), 6) if rate else line.price)
        entry = {
            "FMaterialId": {"FNumber": product_number},
            "FUnitID": {"FNumber": (line.product_uom_id.kingdee_number or "").strip()},
            "FPrice": price_exclude_tax,
            "FTaxPrice": line.price,
            "FTaxRate": line.sn_tax_rate,
            "FUpPrice": up_price,
            "FDownPrice": down_price,
            "FFROMQTY": line.min_qty,
            "FToQty": line.sn_to_qty,
            "FEntryEffectiveDate": fields.Date.to_string(line.date_start),
            "FEntryExpiryDate": fields.Date.to_string(line.date_end)
            or LONG_TERM_DATE,
            "FDisableStatus": ENTRY_DISABLED_STATUS if line.sn_disabled
            else ENTRY_ENABLED_STATUS,
            "FPriceCoefficient": line.sn_price_coefficient or 1.0,
        }
        if line.sn_note:
            entry["FNote"] = line.sn_note
        if entry_id:
            # Existing rows are sent with their id so the account updates them
            # instead of deleting and recreating them (see
            # ``_kingdee_existing_entry_ids``).
            entry["FEntryID"] = int(entry_id)
        return entry

    def _kingdee_ensure_master_id(self):
        """Read the internal id of a list the account already holds.

        A list read from the account keeps its number and its internal id. The
        import stores the id from ``FID``; a list imported before that field was
        read has none yet, and saving it without ``FID`` makes the account treat
        the Save as a new document ("编码唯一"). The id is looked up by number the
        first time such a list is pushed and stored on the record. A list the
        account does not hold (a new list numbered here) has nothing to look up
        and is created by its Save.
        """
        self.ensure_one()
        if (self.kingdee_master_id or "").strip().isdigit():
            return self.kingdee_master_id
        number = self._kingdee_number()
        if not number:
            return False
        client = self.env[CLIENT_MODEL]
        if not client.is_enabled():
            return False
        filter_string = "FNumber = '%s'" % number.replace("'", "''")
        for row in client.iter_bill_query(
            PRICE_LIST_FORM_ID, "FID,FNumber", filter_string=filter_string,
            order_string="FNumber",
        ):
            if (self._kingdee_text(self._kingdee_row_value(row, "FNumber"))
                    or "").strip() != number:
                continue
            master_id = self._kingdee_text(self._kingdee_row_value(row, "FID"))
            if master_id.isdigit():
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": master_id,
                })
                return master_id
        return False

    def _kingdee_prepare_save(self):
        self.ensure_one()
        self._kingdee_ensure_master_id()
        return super()._kingdee_prepare_save()

    def _kingdee_payload(self, client):
        """``Save`` model of the price list: header flat, entries nested."""
        self.ensure_one()
        header = {
            "FNumber": self._kingdee_number(),
            "FName": self.name,
            "FSupplierID": {
                "FNumber": (self.partner_id.kingdee_supplier_number or "").strip()},
            "FCurrencyID": {"FNumber": self._kd_currency_number(self.currency_id)},
            "FPriceType": self.price_type,
            "FPriceObject": self.price_object,
            "FIsIncludedTax": self.is_included_tax,
            "FIsPriceExcludeTax": self.is_price_exclude_tax,
            "FDefPriceListId": self.is_default_price_list,
        }
        org = client.get_default_org("create")
        if org:
            header["FCreateOrgId"] = {"FNumber": org}
        if self.note:
            header["FDescription"] = self.note
        if (self.kingdee_master_id or "").strip().isdigit():
            # The number alone is not enough to update a bill the account holds:
            # without the internal id the save is taken as a new list and refused
            # ("编码唯一"). The id comes back from the first save.
            header["FID"] = int(self.kingdee_master_id)
        entry_ids = self._kingdee_existing_entry_ids(client)
        header["FPriceListEntry"] = [
            self._kingdee_entry_payload(line, entry_ids.get(self._kingdee_entry_key(
                line.product_tmpl_id.kingdee_number,
                line.product_uom_id.kingdee_number,
                line.min_qty, line.date_start)))
            for line in self.line_ids
        ]
        return header

    def _kingdee_watched_fields(self, form_id=None):
        """Header fields the account reads; a change to one sends the list again.

        The entries are watched on their own side (``product.supplierinfo``), which
        saves the list once the transaction commits.
        """
        return (
            "name", "partner_id", "currency_id", "price_type", "price_object",
            "is_included_tax", "is_price_exclude_tax", "is_default_price_list",
            "note",
        )

    def write(self, values):
        result = super().write(values)
        self._kingdee_auto_push_after_write(values)
        return result

    def _kingdee_auto_push_after_write(self, vals, form_id=None):
        """A list with entries waiting for approval is not pushed yet."""
        if not all(
            price_list._sn_all_entries_approved() for price_list in self
        ):
            return False
        return super()._kingdee_auto_push_after_write(vals, form_id)

    def _kingdee_visibility_api(self, api_name):
        """Disable and re-enable a price list with the numbers the account publishes.

        ``PUR_PriceCategory`` serves 禁用 as ``UnEffective`` and 取消禁用 as
        ``Effective``: the two numbers say the opposite of what they do, so the
        generic ``Forbid``/``Enable`` would be rejected (or worse, do the reverse).
        """
        return {"Forbid": "UnEffective", "Enable": "Effective"}.get(api_name, api_name)

    def _kingdee_delete_action(self, form_id):
        """Disable a price list in the account instead of deleting it.

        The account owns its price file: the 1435 lists are its history, and a list
        deleted here would take the supplier's prices with it. Deleting a list in Odoo
        therefore disables it in the account (``UnEffective``), the way a contact read
        from the account is only disabled.

        Kept for the manual ``Disable in Kingdee`` button; a deletion of the record
        itself does not reach the account (see ``_kingdee_unlink_targets``).
        """
        return "UnEffective"

    def _kingdee_unlink_targets(self):
        """Never remove a price list from the account when the record is deleted.

        The account owns its price file. Most lists here are **mirrors** of the
        account's own (1435 of them, read by the import): deleting a mirror must not
        disable or delete the list the buyers price with. An empty list means
        ``unlink()`` calls nothing, so removing a record here only removes the local
        copy - disabling or deleting a list in the account stays an explicit action
        taken there, or through the ``Disable in Kingdee`` button.
        """
        return []

    # ------------------------------------------------------------------
    # Inbound: import
    # ------------------------------------------------------------------
    @staticmethod
    def _kingdee_float(value):
        """Number of a read value, 0 when the account left it empty."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _kingdee_date(value):
        """Date of a read value (``2023-05-22T00:00:00``).

        A real date, not the text: the entry a row describes is matched on this value
        against ``date_start`` of an existing price, and a string would never equal it.
        """
        text = (value or "").strip()
        return fields.Date.to_date(text[:10]) if len(text) >= 10 else False

    @staticmethod
    def _kingdee_bool(value):
        return str(value or "").strip().lower() in ("true", "1")

    def _kingdee_entry_values(self, price_list, data):
        """Odoo values of one read entry, ready to create or update a vendor price."""
        product = self._kingdee_linked(
            "product.template", (data.get("FMaterialId.FNumber") or "").strip())
        if not product:
            return None
        unit = self._kingdee_linked(
            "uom.uom", (data.get("FUnitID.FNumber") or "").strip())
        values = {
            "sn_price_list_id": price_list.id,
            "partner_id": price_list.partner_id.id,
            "currency_id": price_list.currency_id.id,
            "company_id": price_list.company_id.id,
            "product_tmpl_id": product.id,
            "product_uom_id": (unit or product.uom_id).id,
            "min_qty": self._kingdee_float(data.get("FFROMQTY")),
            # The taxes of this database are included in the price (Settings >
            # Taxes > Price = tax included), so the price of the row is the tax
            # included figure and the tax excluded one sits beside it. Writing the
            # tax excluded price here made every request for quotation pay 13 % too
            # much.
            "price": self._kingdee_float(data.get("FTaxPrice")),
            "sn_tax_price": self._kingdee_float(data.get("FTaxPrice")),
            "sn_price_exclude_tax": self._kingdee_float(data.get("FPrice")),
            "sn_to_qty": self._kingdee_float(data.get("FToQty")),
            "sn_tax_rate": self._kingdee_float(data.get("FTaxRate")),
            "sn_up_price": self._kingdee_float(data.get("FUpPrice")),
            "sn_down_price": self._kingdee_float(data.get("FDownPrice")),
            "date_start": self._kingdee_date(data.get("FEntryEffectiveDate")),
            "date_end": self._kingdee_date(data.get("FEntryExpiryDate")),            "sn_disabled": (data.get("FDisableStatus") or "").strip()
            == ENTRY_DISABLED_STATUS,
            "sn_note": (data.get("FNote") or "").strip(),
            "sn_price_coefficient": self._kingdee_float(
                data.get("FPriceCoefficient")) or 1.0,
            "sn_approved": True,
        }
        return values

    def _kingdee_import_entry(self, price_list, data, dry_run=False):
        """Create or update the vendor price of one read entry."""
        values = self._kingdee_entry_values(price_list, data)
        if not values:
            return "skipped"
        if dry_run:
            return "updated"
        existing = price_list.line_ids.filtered(
            lambda line: line.product_tmpl_id.id == values["product_tmpl_id"]
            and line.product_uom_id.id == values["product_uom_id"]
            and float(line.min_qty or 0.0) == float(values["min_qty"] or 0.0)
            and (line.date_start or False) == (values["date_start"] or False),
        )[:1]
        if not existing:
            # A price entered by hand for the same supplier, material, unit and
            # quantity is the same price the account holds: it is adopted (linked to
            # the list and updated) instead of leaving a second row beside it. The
            # account is the reference, so its figures win.
            existing = self.env["product.supplierinfo"].search([
                ("sn_price_list_id", "=", False),
                ("partner_id", "=", price_list.partner_id.id),
                ("product_tmpl_id", "=", values["product_tmpl_id"]),
                ("product_uom_id", "=", values["product_uom_id"]),
                ("min_qty", "=", values["min_qty"]),
            ], limit=1)
        if existing:
            existing.write(values)
            return "updated"
        self.env["product.supplierinfo"].create(values)
        return "created"

    def _kingdee_supplier(self, number):
        """Partner of a Kingdee supplier number, archived records included.

        A supplier the account still prices may be archived here (this account has
        ten of them: the company is also an active customer, so the vendor record was
        archived and kept its number). The plain lookup skips archived records, which
        would leave the price lists of those suppliers without a vendor; the price is
        still imported, and the purchase flow ignores it while the vendor is archived
        (``_get_filtered_supplier()`` requires an active vendor).
        """
        supplier = self._kingdee_linked(
            "res.partner", number, field="kingdee_supplier_number")
        if supplier or not number:
            return supplier
        return self.env["res.partner"].with_context(active_test=False).search(
            [("kingdee_supplier_number", "=", number)], limit=1)

    def _kingdee_import_price_list(self, number, rows, dry_run=False):
        """Create or update the Odoo price list of one Kingdee list."""
        # The rows written here come from the account: sending them back would be a
        # push per entry, and the account is already right.
        self = self.with_context(
            sn_kingdee_no_auto_push=True, sn_kingdee_syncing=True)
        header = rows[0]
        supplier_number = (header.get("FSupplierID.FNumber") or "").strip()
        supplier = self._kingdee_supplier(supplier_number)
        if not supplier:
            raise UserError(_(
                "Supplier %s is not in Odoo: synchronize the suppliers before their "
                "price lists.", supplier_number or "?"))
        currency = self._kingdee_linked(
            "res.currency", (header.get("FCurrencyID.FNumber") or "").strip())
        values = {
            "name": (header.get("FName") or "").strip() or number,
            "partner_id": supplier.id,
            "currency_id": (currency or self.env.company.currency_id).id,
            "price_type": (header.get("FPriceType") or "2").strip() or "2",
            "price_object": (header.get("FPriceObject") or "A").strip() or "A",
            "is_included_tax": self._kingdee_bool(header.get("FIsIncludedTax")),
            "is_price_exclude_tax": self._kingdee_bool(
                header.get("FIsPriceExcludeTax")),
            "is_default_price_list": self._kingdee_bool(
                header.get("FDefPriceListId")),
            "note": (header.get("FDescription") or "").strip(),
            "kingdee_name": (header.get("FName") or "").strip(),
            "kingdee_forbidden": (header.get("FForbidStatus") or "").strip()
            == "B",
        }
        if not self._kingdee_can_store("price_type", values["price_type"]):
            values.pop("price_type")
        if not self._kingdee_can_store("price_object", values["price_object"]):
            values.pop("price_object")
        master_id = (header.get("FID") or "").strip()
        if master_id.isdigit():
            # The internal id is what lets a later Save update this list instead
            # of being taken as a new one ("编码唯一").
            values["kingdee_master_id"] = master_id
        price_list = self.search(
            [("kingdee_number", "=", number)] + self._kingdee_company_domain(),
            limit=1)
        if dry_run:
            return "updated" if price_list else "created"
        if price_list:
            price_list.write(values)
            outcome = "updated"
        else:
            values["kingdee_number"] = number
            values["kingdee_sync_state"] = self._kingdee_sync_state(header)
            price_list = self.create(values)
            outcome = "created"
        for row in rows:
            if not (row.get("FMaterialId.FNumber") or "").strip():
                # A price list read without its entries (a header only) answers one
                # row with no material: nothing to import.
                continue
            try:
                with self.env.cr.savepoint():
                    self._kingdee_import_entry(price_list, row, dry_run=dry_run)
            except Exception as err:  # noqa: BLE001 - one entry must not stop the list
                _logger.warning(
                    "Kingdee price list %s: entry %s skipped: %s",
                    number, row.get("FMaterialId.FNumber"), err,
                )
        return outcome

    @api.model
    def _kingdee_import_price_lists(self, filter_string="", limit=0, dry_run=False,
                                    **_ignored):
        """Read the price lists of the account and mirror them here.

        ``BillQuery`` answers one row per **entry**, so the rows are grouped by the
        list number before anything is written: a list of five materials is five
        rows and one price list.
        """
        client = self.env[CLIENT_MODEL]
        rows = client.iter_bill_query(
            PRICE_LIST_FORM_ID,
            ",".join(PRICE_LIST_QUERY_FIELDS),
            filter_string=(filter_string or "").strip(),
            order_string="FNumber",
        )
        groups = {}
        for row in rows:
            data = {
                key: self._kingdee_text(self._kingdee_row_value(row, key))
                for key in PRICE_LIST_QUERY_FIELDS
            }
            number = (data.get("FNumber") or "").strip()
            if number:
                groups.setdefault(number, []).append(data)

        summary = {"read": 0, "created": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": []}
        for number, group_rows in groups.items():
            if limit and summary["read"] >= limit:
                break
            summary["read"] += 1
            try:
                with self.env.cr.savepoint():
                    outcome = self._kingdee_import_price_list(
                        number, group_rows, dry_run=dry_run)
            except Exception as err:  # noqa: BLE001 - reported, the run must go on
                summary["failed"] += 1
                _logger.warning(
                    "Kingdee import failed for price list %s: %s", number, err)
                if len(summary["errors"]) < 5:
                    summary["errors"].append(_("%(number)s: %(message)s") % {
                        "number": number, "message": err})
                continue
            summary[outcome] += 1
        if not dry_run:
            self.env["sn.wsd.kingdee.number.rule"].sudo()._sn_mark_unsynced(
                PRICE_LIST_FORM_ID, self.env.company)
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Purchase Price Lists"))

    # ------------------------------------------------------------------
    # Outbound: push
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_push_price_lists(self, filter_string="", limit=0, dry_run=False,
                                  **_ignored):
        """Save the price lists that are not in sync yet, oldest first.

        A click only takes what is pending: re-sending every list would be a call per
        supplier for a catalogue the account already holds.
        """
        records = self.search(
            [("kingdee_sync_state", "in", KINGDEE_PENDING_STATES)]
            + self._kingdee_company_domain(),
            limit=limit or PUSH_BATCH_LIMIT, order="id")
        records = records.filtered(lambda record: record._sn_all_entries_approved())
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s price list(s) to send.") % len(records))
        if not records:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every price list is already in sync."))
        return records.action_kingdee_save()

    def _kingdee_ensure_suppliers(self):
        """Prepare and synchronize the vendor of each list before it is saved.

        A price list names its supplier by number (``FSupplierID``): one that has
        no number in the account cannot be pushed. The supplier itself gets its
        role, its code and its Kingdee record here, once, so the buyer does not
        have to visit the supplier screen first. Run outside ``_kingdee_run``:
        the supplier must stay saved even if the price list is refused next.
        """
        for price_list in self:
            price_list.partner_id.with_company(
                price_list.company_id)._kingdee_prepare_supplier_link()
        return True

    def _kingdee_pull_check_exists(self, client, number):
        """A price list never saved in Kingdee has nothing to refresh.

        Its number is allocated here on creation, so the ``View`` would ask the
        account for a number it does not hold and fail with "the code value does
        not exist". Check the account first and say what to do instead.
        """
        self.ensure_one()
        if (self.kingdee_sync_state in KINGDEE_PENDING_STATES
                and not (self.kingdee_master_id or "").strip()):
            status = client.document_status(PRICE_LIST_FORM_ID, number)
            if not status:
                raise UserError(_(
                    "%(record)s has not been saved to Kingdee yet (number %(number)s): "
                    "push it before refreshing.",
                    record=self.display_name,
                    number=number,
                ))
        return True

    def action_kingdee_save(self):
        """Save the list, then submit and audit it when the account needs it.

        A price list the account holds as a draft prices nothing: only an audited
        list is read when a purchase order looks for its price, and every list of
        this account is audited. The audit follows the save the way the contacts
        synchronization does it.

        A list that is **already audited** is only saved again: the account keeps the
        document audited, and submitting it once more is refused ("已提交"). The
        status is therefore read from the account instead of assumed, which is what
        makes the re-save of an entry from the standard Vendor Pricelists screen
        work.
        """
        disabled = self.filtered(lambda record: record._kingdee_sync_disabled())
        if disabled:
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account of "
                "%(company)s. Enable it in Settings > Kingdee > Accounts before "
                "synchronizing.",
                company=disabled[0]._kingdee_company().display_name,
            ))
        if self.env[CLIENT_MODEL].is_enabled():
            self._kingdee_ensure_suppliers()
        result = super().action_kingdee_save()
        saved = self.filtered(lambda record: record.kingdee_sync_state == "saved")
        if not saved:
            return result
        client = self.env[CLIENT_MODEL]
        to_audit = self.browse()
        for record in saved:
            status = client.document_status(
                self._kingdee_form_id, record._kingdee_number())
            if status == "C":
                record._kingdee_mark_done("audited", _("Saved in Kingdee."))
            else:
                to_audit |= record
        if to_audit:
            to_audit.action_kingdee_audit()
        return result

    # ------------------------------------------------------------------
    # Business helpers
    # ------------------------------------------------------------------
    def action_view_entries(self):
        """Open the entries of the list as ordinary vendor prices."""
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "sn_wsd_kingdee.action_sn_purchase_price_list_entry")
        action["domain"] = [("sn_price_list_id", "=", self.id)]
        action["context"] = {
            "default_sn_price_list_id": self.id,
            "default_partner_id": self.partner_id.id,
            "default_currency_id": self.currency_id.id,
            "default_company_id": self.company_id.id,
        }
        return action
