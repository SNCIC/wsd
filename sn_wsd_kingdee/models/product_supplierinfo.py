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
from odoo.exceptions import ValidationError


class ProductSupplierinfo(models.Model):
    """A vendor price row, optionally owned by a purchase price list."""

    _inherit = "product.supplierinfo"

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
        help="Unit price with its tax, as the account keeps it (FTaxPrice). The "
             "price Odoo reads stays the tax excluded one.",
    )
    sn_tax_rate = fields.Float(
        string="Tax Rate (%)",
        digits=(16, 4),
        help="Tax rate of the price, in percent (FTaxRate).",
    )
    sn_up_price = fields.Float(
        string="Price Ceiling", digits="Product Price",
        help="Highest price accepted for this material (FUpPrice). The account "
             "requires it: left at 0, the entry is sent with the tax included price, "
             "which is the band the account itself keeps.",
    )
    sn_down_price = fields.Float(
        string="Price Floor", digits="Product Price",
        help="Lowest price accepted for this material (FDownPrice). The account "
             "requires it: left at 0, the entry is sent with 81 % of the tax included "
             "price, which is the band the account itself keeps.",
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

    def _sn_is_price_list_entry(self):
        """Whether this row is part of a price list (and therefore synchronized)."""
        self.ensure_one()
        return bool(self.sn_price_list_id)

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

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            self._sn_price_list_defaults(values)
        return super().create(vals_list)

    def write(self, values):
        if values.get("sn_price_list_id"):
            self._sn_price_list_defaults(values)
        return super().write(values)
