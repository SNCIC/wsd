# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Weight based pricing on purchase order lines.

Some vendors, typically the surface treatment subcontractors, quote a price
per kilogram while the parts are ordered, received and stocked by the piece.
The line keeps its quantity in the product unit and carries the total weight
and the price per kilogram; the unit price is derived from them so that the
line amount equals weight x price per kilogram:

    price_unit = weight * price per kg / quantity

``price_unit`` is stored without rounding, so the amounts of the order, the
vendor bill and the Kingdee push all keep the weight based total.
"""

from odoo import api, fields, models
from odoo.tools import float_is_zero


WEIGHT_DISPLAY_FIELDS = {'sn_weight_price_tax_included', 'sn_weight_price_tax_excluded'}
WEIGHT_TRIGGER_FIELDS = WEIGHT_DISPLAY_FIELDS | {
    'sn_weight_pricing', 'sn_weight', 'sn_weight_price',
    'product_qty', 'tax_ids',
}


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    sn_weight_pricing = fields.Boolean(
        string='Priced by Weight',
        copy=True,
        help="The vendor quotes a price per kilogram. Enter the total weight "
             "and the price per kilogram; the unit price of the line is "
             "computed from them.",
    )
    sn_weight = fields.Float(
        string='Weight (kg)',
        digits='Stock Weight',
        copy=True,
        help="Total weight of the ordered quantity, in kilograms. Update it "
             "with the weight actually delivered before the vendor bill is "
             "created.",
    )
    # Stored on the same tax basis as price_unit (the company price setting).
    sn_weight_price = fields.Float(
        string='Price per kg',
        min_display_digits='Product Price',
        copy=True,
    )
    sn_weight_price_tax_included = fields.Float(
        string='Tax Included Price per kg',
        min_display_digits='Product Price',
        copy=True,
    )
    sn_weight_price_tax_excluded = fields.Float(
        string='Untaxed Price per kg',
        min_display_digits='Product Price',
        copy=True,
    )

    def _sn_weight_unit_price(self):
        """Return the unit price that makes the line amount weight x price per kg."""
        self.ensure_one()
        if float_is_zero(self.product_qty, precision_rounding=self.product_uom_id.rounding or 0.0001):
            return 0.0
        return self.sn_weight * self.sn_weight_price / self.product_qty

    def _sn_weight_price_from_display(self, included, excluded):
        """Return the price per kg on the price_unit basis from the displayed values."""
        self.ensure_one()
        if included is not None and (excluded is None or self.order_id.company_price_include == 'tax_included'):
            return self._get_price_unit_from_tax_included(included)
        return self._get_price_unit_from_tax_excluded(excluded)

    @api.onchange('sn_weight_pricing', 'sn_weight', 'product_qty', 'product_uom_id', 'tax_ids')
    def _onchange_sn_weight_price(self):
        for line in self:
            line._sn_apply_weight_price_in_cache()

    @api.onchange('sn_weight_price_tax_included')
    def _onchange_sn_weight_price_tax_included(self):
        for line in self:
            line.sn_weight_price = line._sn_weight_price_from_display(line.sn_weight_price_tax_included, None)
            line._sn_apply_weight_price_in_cache()

    @api.onchange('sn_weight_price_tax_excluded')
    def _onchange_sn_weight_price_tax_excluded(self):
        for line in self:
            line.sn_weight_price = line._sn_weight_price_from_display(None, line.sn_weight_price_tax_excluded)
            line._sn_apply_weight_price_in_cache()

    def _sn_apply_weight_price_in_cache(self):
        """Refresh the displayed prices and the unit price of the form line."""
        self.ensure_one()
        if not self.sn_weight_pricing:
            return
        self.sn_weight_price_tax_included, self.sn_weight_price_tax_excluded = (
            self._get_unit_price_values(self.sn_weight_price)
        )
        self.price_unit = self._sn_weight_unit_price()
        self.price_unit_tax_included, self.price_unit_tax_excluded = (
            self._get_display_values_from_price_unit(self.price_unit)
        )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('sn_weight_pricing') or 'sn_weight_price' in vals:
                continue
            if WEIGHT_DISPLAY_FIELDS & vals.keys():
                line = self.new(vals)
                vals['sn_weight_price'] = line._sn_weight_price_from_display(
                    vals.get('sn_weight_price_tax_included'),
                    vals.get('sn_weight_price_tax_excluded'),
                )
        lines = super().create(vals_list)
        lines._sn_sync_weight_price()
        return lines

    def write(self, vals):
        if self.env.context.get('skip_wsd_weight_sync') or not (WEIGHT_TRIGGER_FIELDS & vals.keys()):
            return super().write(vals)
        if WEIGHT_DISPLAY_FIELDS & vals.keys() and 'sn_weight_price' not in vals:
            for line in self:
                line_vals = dict(vals)
                if line_vals.get('sn_weight_pricing', line.sn_weight_pricing):
                    line_vals['sn_weight_price'] = line._sn_weight_price_from_display(
                        vals.get('sn_weight_price_tax_included'),
                        vals.get('sn_weight_price_tax_excluded'),
                    )
                super(PurchaseOrderLine, line).write(line_vals)
            result = True
        else:
            result = super().write(vals)
        self._sn_sync_weight_price()
        return result

    def _sn_sync_weight_price(self):
        """Derive the unit price of the weight priced lines and refresh their displays."""
        for line in self.filtered('sn_weight_pricing'):
            included, excluded = line._get_unit_price_values(line.sn_weight_price)
            values = {
                'sn_weight_price_tax_included': included,
                'sn_weight_price_tax_excluded': excluded,
            }
            # Once billed, the unit price belongs to the vendor bill.
            if not line.qty_invoiced:
                values['price_unit'] = line._sn_weight_unit_price()
            line.with_context(skip_wsd_weight_sync=True).write(values)

    def _sync_price_to_vendor_pricelist(self):
        # The unit price of a weight priced line depends on the weight of
        # that delivery, it is not a vendor price to remember.
        return super(PurchaseOrderLine, self.filtered(lambda line: not line.sn_weight_pricing))._sync_price_to_vendor_pricelist()
