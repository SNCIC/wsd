# Core fields of an order line whose change would alter what the customer
# ordered: a closed order keeps its lines locked.
CLOSED_ORDER_LINE_FIELDS = (
    'product_id', 'product_template_id', 'product_uom_qty', 'product_uom_id',
    'price_unit', 'discount', 'tax_ids', 'name', 'sequence', 'display_type',
    'sn_delivery_date', 'note', 'sn_is_gift',
)

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SaleOrderLine(models.Model):
    """Expose the columns the order detail report lists on every line."""

    _inherit = 'sale.order.line'

    # Standard field of sale_stock. It is only computed there, without being
    # stored: the column filter of the order details list filters and groups
    # the columns server side, which is possible only on stored fields. The
    # field keeps the standard computation, it is only stored so that the
    # filter button is offered on the To Deliver column of the detail list.
    qty_to_deliver = fields.Float(
        compute='_compute_qty_to_deliver',
        store=True,
        digits='Product Unit',
    )

    product_code = fields.Char(
        string='Material Code',
        compute='_compute_product_code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
    material_code_id = fields.Many2one(
        'product.product',
        string='Material Code',
        compute='_compute_material_code_id',
        readonly=False,
        help='Select the material by its code: the line product is set to '
             'the picked material, the same way the product field does.',
    )

    @api.depends('product_id')
    def _compute_material_code_id(self):
        for line in self:
            line.material_code_id = line.product_id

    @api.onchange('material_code_id')
    def _onchange_material_code_id(self):
        for line in self:
            line.product_id = line.material_code_id

    @api.depends('product_id.default_code', 'product_template_id.default_code')
    def _compute_product_code(self):
        """The code of the variant, or of the template while no variant is set.

        A line may carry only a product template (a product without variants);
        the code column must not stay empty in that case.
        """
        for line in self:
            line.product_code = (line.product_id.default_code
                                 or line.product_template_id.default_code)
    order_date = fields.Datetime(
        related='order_id.date_order',
        string='Order Date',
        readonly=True,
    )
    order_summary = fields.Char(
        related='order_id.sn_summary',
        string='Summary',
        readonly=True,
        help='Summary of the sales order, printed on every line of the order '
             'detail report and of the delivery detail report.',
    )
    note = fields.Char(
        string='Note',
        help='Remark written on the line, printed in the remark column of the '
             'dot-matrix order sheet.',
    )
    sn_delivery_date = fields.Date(
        string='Delivery Date',
        copy=True,
        help='Date printed in the delivery date column of the dot-matrix '
             'order sheet. Left empty, the order commitment date is printed.',
    )
    sn_is_gift = fields.Boolean(
        string='Gift',
        copy=True,
        help='Accessories such as connection fees, screws or glass given to '
             'the customer free of charge: the unit price is zero and the '
             'zero price check lets the line through.',
    )

    def action_open_order(self):
        """Open the sale order of the line.

        The order detail report lists the lines of the orders one line per
        material and prints the order header once per order: clicking a line
        opens the order it belongs to, which the line is maintained on.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order',
            'res_id': self.order_id.id,
            'view_mode': 'form',
        }

    def _sn_get_dot_matrix_delivery_date(self):
        """Delivery date of the line as the sheet prints it (YYYY-MM-DD)."""
        self.ensure_one()
        delivery_date = (self.sn_delivery_date
                         or fields.Date.to_date(self.order_id.commitment_date)
                         or fields.Date.to_date(self.order_id.date_order))
        return delivery_date.strftime('%Y-%m-%d') if delivery_date else ''

    def _get_display_price_ignore_combo(self):
        """Price of the line without a pricelist rule.

        The sales price of a product is a list price: it is quoted to the
        customer through a pricelist rule only. When the pricelist of the
        order has no applicable rule for the line, the line starts at zero and
        the salesperson enters the negotiated price by hand instead of
        inheriting the list price.
        """
        self.ensure_one()
        if not self.pricelist_item_id:
            return 0.0
        return super()._get_display_price_ignore_combo()

    @api.depends('product_id', 'product_uom_id', 'product_uom_qty', 'sn_is_gift')
    def _compute_price_unit(self):
        """A gift line is free of charge: it keeps a zero unit price.

        The standard computation quotes the product from the pricelist of the
        order; the lines flagged as gifts are taken out of it, so the price
        stays zero whatever the product, the quantity or the pricelist.
        """
        gift_lines = self.filtered(
            lambda line: line.sn_is_gift
            and not line.is_downpayment
            and not line._is_global_discount())
        for line in gift_lines:
            line.price_unit = 0.0
            line.technical_price_unit = 0.0
        remaining = self - gift_lines
        if remaining:
            super(SaleOrderLine, remaining)._compute_price_unit()

    @api.depends('product_id', 'product_uom_id', 'product_uom_qty', 'sn_is_gift')
    def _compute_discount(self):
        """A gift line carries no discount: its zero price is the discount."""
        gift_lines = self.filtered(
            lambda line: line.sn_is_gift
            and not line.is_downpayment
            and not line._is_global_discount())
        for line in gift_lines:
            line.discount = 0.0
        remaining = self - gift_lines
        if remaining:
            super(SaleOrderLine, remaining)._compute_discount()

    def _sn_check_closed_order(self):
        """Refuse a change of the lines of a closed order."""
        orders = self.mapped('order_id').filtered('sn_closed')
        if orders:
            raise UserError(_(
                'The order %(order)s is closed: its lines cannot be changed.',
                order=orders[:1].display_name,
            ))

    @api.model_create_multi
    def create(self, vals_list):
        order_ids = [vals.get('order_id') for vals in vals_list if vals.get('order_id')]
        if order_ids:
            self.env['sale.order'].browse(order_ids)._sn_check_closed_order()
        for vals in vals_list:
            if vals.get('sn_is_gift'):
                vals.update(price_unit=0.0, technical_price_unit=0.0, discount=0.0)
        return super().create(vals_list)

    def write(self, vals):
        if any(field in vals for field in CLOSED_ORDER_LINE_FIELDS):
            self._sn_check_closed_order()
        if vals.get('sn_is_gift'):
            vals = dict(vals, price_unit=0.0, technical_price_unit=0.0, discount=0.0)
        return super().write(vals)

    def unlink(self):
        self._sn_check_closed_order()
        return super().unlink()
