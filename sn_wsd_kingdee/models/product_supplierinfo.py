# -*- coding: utf-8 -*-
"""The entries of a purchase price list (采购价目表).

``product.supplierinfo`` is the only store of a vendor price Odoo has - its
``_description`` is literally "Supplier Pricelist" - and ``_select_seller()``
reads nothing else when a purchase order line looks for its unit price:

``_get_filtered_sellers()`` keeps the rows whose ``date_start``/``date_end``
contain the order date and whose ``min_qty`` the ordered quantity reaches, then
``_select_seller()`` sorts them by discounted price. A Kingdee price list holds
exactly that shape: one row per material, unit and quantity range, with dated
versions of the price (``FEntryEffectiveDate``/``FEntryExpiryDate``).

A Kingdee price list is therefore **not** mirrored into a second model. Its
header is ``sn.purchase.price.list`` and its entries are rows of this model,
linked back through ``sn_price_list_id``. Two consequences worth knowing:

* a row **without** ``sn_price_list_id`` is an ordinary vendor price (the
  "Vendors" tab of a product, the row a purchase order creates on its own): it is
  never sent to Kingdee;
* a row **with** it belongs to the price list, is sent with it, and is changed
  through a price adjustment (``sn.purchase.price.adjust``) rather than edited in
  place - that is the rule of the account, where a price only moves through a
  调价单.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

# Fields whose change needs a new approval before the price reaches Kingdee.
APPROVAL_RESET_FIELDS = (
    "partner_id", "product_tmpl_id", "product_id", "product_uom_id",
    "currency_id", "company_id", "min_qty", "price", "discount",
    "date_start", "date_end", "sn_to_qty", "sn_tax_price",
    "sn_price_exclude_tax", "sn_tax_rate", "sn_up_price", "sn_down_price",
    "sn_disabled", "sn_note", "sn_price_coefficient",
)
APPROVAL_FIELDS = ("sn_approved", "sn_approved_by", "sn_approved_at")

# Ratio of the floor of the accepted price band (FDownPrice), applied to the
# tax included price when the entry leaves the bounds empty. Measured on the
# account: most entries keep the ceiling at the tax included price and the floor
# at 81 % of it (see ``_kingdee_price_band``).
PRICE_BAND_FLOOR_RATIO = 0.81


def _sn_percent_tax_rate(taxes):
    """Sum of the percent rates of ``taxes``, tax groups flattened."""
    rate = 0.0
    for tax in taxes:
        if tax.amount_type == "percent":
            rate += tax.amount
        elif tax.amount_type == "group":
            rate += _sn_percent_tax_rate(tax.children_tax_ids)
    return rate


class ProductSupplierinfo(models.Model):
    """A vendor price row, optionally owned by a purchase price list."""

    _inherit = "product.supplierinfo"
    # The picker of an adjustment searches the material, the vendor code and the
    # vendor, not only the vendor (the default ``_rec_name``).
    _rec_names_search = [
        "product_tmpl_id.name",
        "product_tmpl_id.default_code",
        "product_code",
        "sn_material_specification",
        "partner_id.name",
    ]

    sn_price_list_id = fields.Many2one(
        "sn.purchase.price.list",
        string="Price List",
        ondelete="cascade",
        index=True,
        copy=False,
        help="Purchase price list this vendor price belongs to. Empty for a vendor "
             "price maintained by hand on the product: only the rows of a price list "
             "are synchronized with Kingdee.",
    )
    sn_material_specification = fields.Char(
        string="Material Specification",
        related="product_tmpl_id.material_specification",
        store=True, readonly=True,
        help="Specification of the material (Kingdee FSpecification), kept on the row "
             "so the price lists can show and search it without opening the product.",
    )
    sn_to_qty = fields.Float(
        string="To Quantity",
        digits="Product Unit",
        help="Upper bound of the quantity range of this price (FToQty). 0 means the "
             "price applies from the minimum quantity upwards, which is what Odoo "
             "itself reads.",
    )
    sn_tax_price = fields.Float(
        string="Tax Included Price",
        digits="Product Price",
        help="Unit price with its tax, as the account keeps it (FTaxPrice). It is the "
             "same figure as the price, because the taxes of this database are "
             "included in the price.",
    )
    sn_price_exclude_tax = fields.Float(
        string="Price Without Tax",
        digits="Product Price",
        compute="_compute_sn_price_exclude_tax", store=True, readonly=False,
        precompute=True,
        help="Unit price without its tax, as the account keeps it (FPrice). Kept "
             "beside the price, which holds the tax included figure the purchase "
             "flow reads. Derived from the price and the tax rate when missing.",
    )
    sn_tax_rate = fields.Float(
        string="Tax Rate (%)",
        digits=(16, 4),
        compute="_compute_sn_tax_rate", store=True, readonly=False,
        precompute=True,
        help="Tax rate of the price, in percent (FTaxRate). Taken from the "
             "purchase taxes of the product when the entry is created or its "
             "product changes.",
    )
    sn_up_price = fields.Float(
        string="Price Ceiling", digits="Product Price",
        compute="_compute_sn_price_band", store=True, readonly=False,
        precompute=True,
        help="Highest price accepted for this material (FUpPrice). The account "
             "requires it: left at 0, the entry is sent with the tax included price, "
             "which is the band the account itself keeps. Defaults to the tax "
             "included price.",
    )
    sn_down_price = fields.Float(
        string="Price Floor", digits="Product Price",
        compute="_compute_sn_price_band", store=True, readonly=False,
        precompute=True,
        help="Lowest price accepted for this material (FDownPrice). The account "
             "requires it: left at 0, the entry is sent with 81 % of the tax included "
             "price, which is the band the account itself keeps. Defaults to 81 % "
             "of the tax included price.",
    )
    sn_disabled = fields.Boolean(
        string="Entry Disabled",
        help="Whether the account holds this entry as disabled (FDisableStatus). A "
             "disabled entry still prices nothing: its end date is what stops it.",
    )
    sn_note = fields.Char(string="Entry Note", help="Note of the entry (FNote).")
    sn_price_coefficient = fields.Float(
        string="Price Coefficient", digits=(16, 6), default=1.0,
        help="Multiplier the account applies to the price (FPriceCoefficient).",
    )
    sn_approved = fields.Boolean(
        string="Approved", default=False, copy=False, readonly=True,
        help="Whether the price list entry is approved to be synchronized with "
             "Kingdee. New or changed entries wait for a Purchase Manager to "
             "approve them; entries read from the account are approved.",
    )
    sn_approved_by = fields.Many2one(
        "res.users", string="Approved By", copy=False, readonly=True,
        help="Purchase Manager who approved the vendor price for Kingdee.",
    )
    sn_approved_at = fields.Datetime(
        string="Approved At", copy=False, readonly=True,
        help="When the vendor price was approved for Kingdee.",
    )

    def _sn_purchase_tax_rate(self):
        """Purchase tax rate in percent of the product of the entry's company."""
        self.ensure_one()
        if not self.product_tmpl_id:
            return 0.0
        company = self.company_id or self.env.company
        # Product supplier taxes may carry taxes of another company: read them
        # as sudo so filtering by company does not hit the multi-company record
        # rule of account.tax.
        taxes = self.product_tmpl_id.with_company(company).supplier_taxes_id.sudo().filtered(
            lambda tax: not tax.company_id or tax.company_id == company)
        return _sn_percent_tax_rate(taxes)

    @api.depends("product_tmpl_id", "company_id")
    def _compute_sn_tax_rate(self):
        for line in self:
            line.sn_tax_rate = line._sn_purchase_tax_rate()

    @api.depends("price", "sn_tax_price", "sn_tax_rate")
    def _compute_sn_price_exclude_tax(self):
        for line in self:
            base = line.price or line.sn_tax_price
            rate = line.sn_tax_rate or 0.0
            line.sn_price_exclude_tax = (
                round(base / (1.0 + rate / 100.0), 6) if rate else base)

    @api.depends("price", "sn_tax_price")
    def _compute_sn_price_band(self):
        for line in self:
            base = line.price or line.sn_tax_price
            line.sn_up_price = base
            line.sn_down_price = (
                round(base * PRICE_BAND_FLOOR_RATIO, 6) if base else 0.0)

    @api.constrains("sn_price_list_id", "partner_id")
    def _check_sn_price_list_vendor(self):
        """Keep an entry on the vendor of its price list.

        A price list is the price file of **one** supplier: a row pointing at another
        one would be sent to the account under the wrong supplier and would price a
        purchase from a vendor that never quoted it.
        """
        for line in self:
            price_list = line.sn_price_list_id
            if price_list and line.partner_id and line.partner_id != price_list.partner_id:
                raise ValidationError(_(
                    "The entry of %(product)s belongs to the price list of "
                    "%(list_vendor)s and cannot name %(vendor)s.",
                    product=line.product_tmpl_id.display_name,
                    list_vendor=price_list.partner_id.display_name,
                    vendor=line.partner_id.display_name,
                ))

    @api.depends("product_tmpl_id", "partner_id", "product_uom_id", "price",
                 "currency_id", "date_start", "date_end", "min_qty")
    def _compute_display_name(self):
        """Label of a vendor price: material, unit, price and validity.

        The default label is the vendor alone (``_rec_name``), which says nothing
        when a buyer picks the price to adjust: one vendor holds dozens of them.
        """
        for line in self:
            parts = [line.product_tmpl_id.display_name or line.product_name or "-"]
            if line.product_uom_id:
                parts.append(line.product_uom_id.name)
            if line.currency_id:
                parts.append("%s %s" % (line.price, line.currency_id.name))
            else:
                parts.append(str(line.price))
            if line.date_start or line.date_end:
                parts.append("%s -> %s" % (line.date_start or "-", line.date_end or "-"))
            line.display_name = " · ".join(parts)

    def _sn_is_price_list_entry(self):
        """Whether this row is part of a price list (and therefore synchronized)."""
        self.ensure_one()
        return bool(self.sn_price_list_id)

    def _sn_reset_price_list_approval_request(self):
        """A changed entry sends its list back to the submission step."""
        price_lists = self.mapped("sn_price_list_id").sudo().filtered(
            lambda price_list: price_list.sn_approval_requested)
        if price_lists:
            price_lists.write({
                "sn_approval_requested": False,
                "sn_approval_requested_by": False,
                "sn_approval_requested_at": False,
            })

    def action_sn_submit_approval(self):
        """Submit the price lists of these entries for approval.

        The standard Vendor Pricelists screen offers the same next step as the
        price list form: a price added or changed there is filed under the list of
        its supplier, and the buyer submits it to the Purchase Managers instead of
        leaving it silently out of Kingdee.
        """
        return self.mapped("sn_price_list_id").action_sn_submit_approval()

    # ------------------------------------------------------------------
    # Defaults taken from the price list
    # ------------------------------------------------------------------
    def _sn_price_list_defaults(self, values):
        """Complete an entry with what its price list already knows.

        An entry is created from the price list form, where the vendor, the currency
        and the company are the ones of the list: asking for them again on every line
        would be both tedious and a source of mismatches. A value given explicitly
        always wins.
        """
        price_list_id = values.get("sn_price_list_id")
        if not price_list_id:
            return values
        price_list = self.env["sn.purchase.price.list"].browse(price_list_id)
        if not price_list:
            return values
        values.setdefault("partner_id", price_list.partner_id.id)
        values.setdefault("currency_id", price_list.currency_id.id)
        values.setdefault("company_id", price_list.company_id.id)
        if not values.get("date_start"):
            # A price the account cannot date is a price it cannot use: the account
            # requires the start of the validity, and a version without one would be
            # valid from the beginning of time here and rejected there.
            values["date_start"] = fields.Date.context_today(self)
        return values

    def _sn_supplier_price_list(self, partner, company):
        """Price list a new vendor price of this supplier belongs to.

        A price a buyer adds in the standard Vendor Pricelists screen has no list of
        its own, and the account only knows prices inside a list (PUR_PriceCategory).
        The list of the supplier is reused, or created on the first price so the row
        has somewhere to be synchronized from.
        """
        price_list = self.env["sn.purchase.price.list"].search([
            ("partner_id", "=", partner.id),
            ("company_id", "=", company.id),
        ], order="is_default_price_list desc, id", limit=1)
        if price_list:
            return price_list
        return self.env["sn.purchase.price.list"].create({
            "name": partner.display_name,
            "partner_id": partner.id,
            "currency_id": company.currency_id.id,
            "company_id": company.id,
            "is_default_price_list": True,
        })

    def _sn_attach_price_list(self, values):
        """File a new vendor price under its supplier's price list."""
        if values.get("sn_price_list_id") or not values.get("partner_id"):
            return values
        partner = self.env["res.partner"].browse(values["partner_id"])
        company = self.env["res.company"].browse(
            values.get("company_id") or self.env.company.id)
        price_list = self._sn_supplier_price_list(partner, company)
        if price_list:
            values["sn_price_list_id"] = price_list.id
        return values

    def _sn_defer_price_list_push(self):
        """Send the price list again once the transaction commits.

        The account holds prices per list, so a row added, changed or removed in the
        standard screen is synchronized by saving its list again. The console switch
        of the object decides whether that happens at all (see
        ``_kingdee_auto_push_enabled``), and the push runs after the commit so the
        account can never roll the business write back.

        A list holding an entry that is not approved yet is left alone: the change
        waits for the Purchase Manager to approve it, as a purchase order waits for
        its approval before it is pushed.
        """
        if self.env.context.get("sn_kingdee_no_auto_push") or self.env.context.get(
            "sn_approval_write"
        ):
            return False
        price_lists = self.mapped("sn_price_list_id").filtered(
            lambda price_list: price_list._sn_all_entries_approved())
        if not price_lists:
            return False
        return price_lists._kingdee_defer_save(force=True)

    def _sn_check_approval_rights(self):
        if (
            self.env.user.has_group("purchase.group_purchase_manager")
            or self.env.context.get("sn_approval_write")
            or self.env.context.get("sn_kingdee_syncing")
        ):
            return
        raise AccessError(_("Only a Purchase Manager can approve vendor prices."))

    def action_sn_approve(self):
        """Approve the vendor prices and push their lists to Kingdee.

        A new or changed vendor price of the standard Vendor Pricelists screen stays
        out of the account until a Purchase Manager approves it, the way a purchase
        order is only pushed once it is approved. A row without a price list is
        filed under the list of its supplier first, then the list is sent as a
        whole so the account receives the new entry.
        """
        if not self.env.user.has_group("purchase.group_purchase_manager"):
            raise AccessError(_("Only a Purchase Manager can approve vendor prices."))
        approved_lists = self.env["sn.purchase.price.list"]
        for line in self:
            if not line.partner_id:
                raise UserError(_(
                    "Vendor is required before approving a vendor price."))
            values = {
                "sn_approved": True,
                "sn_approved_by": self.env.user.id,
                "sn_approved_at": fields.Datetime.now(),
            }
            if not line.sn_price_list_id:
                company = line.company_id or self.env.company
                price_list = line._sn_supplier_price_list(line.partner_id, company)
                values["sn_price_list_id"] = price_list.id
                if not line.date_start:
                    values["date_start"] = fields.Date.context_today(line)
            line.with_context(sn_approval_write=True).write(values)
            approved_lists |= line.sn_price_list_id
        price_lists = approved_lists.filtered(
            lambda price_list: price_list._sn_all_entries_approved())
        if price_lists:
            price_lists._sn_clear_approval_request()
        if price_lists and self.env["sn.wsd.kingdee.client"].is_enabled():
            return price_lists.action_kingdee_save()
        return True

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            if any(field in values for field in APPROVAL_FIELDS):
                self._sn_check_approval_rights()
            self._sn_price_list_defaults(values)
            self._sn_attach_price_list(values)
        records = super().create(vals_list)
        records.filtered(lambda line: not line.sn_approved)._sn_reset_price_list_approval_request()
        records._sn_defer_price_list_push()
        return records

    def write(self, values):
        if values.get("sn_price_list_id"):
            self._sn_price_list_defaults(values)
        if any(field in values for field in APPROVAL_FIELDS):
            self._sn_check_approval_rights()
        if (
            any(field in values for field in APPROVAL_RESET_FIELDS)
            and "sn_approved" not in values
            and not self.env.context.get("sn_approval_write")
            and not self.env.context.get("sn_kingdee_syncing")
        ):
            values = dict(values)
            values.update({
                "sn_approved": False,
                "sn_approved_by": False,
                "sn_approved_at": False,
            })
        reset_approval = (
            "sn_approved" in values and not values["sn_approved"]
            and not self.env.context.get("sn_approval_write")
            and not self.env.context.get("sn_kingdee_syncing")
        )
        result = super().write(values)
        if reset_approval:
            self._sn_reset_price_list_approval_request()
        self._sn_defer_price_list_push()
        return result

    def unlink(self):
        price_lists = self.mapped("sn_price_list_id")
        if not self.env.context.get("sn_kingdee_syncing"):
            self._sn_reset_price_list_approval_request()
        result = super().unlink()
        # After the removal, so the payload the account receives no longer holds the
        # rows that were deleted.
        if price_lists and not self.env.context.get("sn_kingdee_no_auto_push"):
            price_lists._kingdee_defer_save(force=True)
        return result
