from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import formatLang
from odoo.tools.misc import get_lang

from ..report.sale_order_prn import preview_sale_orders

# Item rows of the dot-matrix order sheet. The continuous form gives one 140 mm
# band per order; a longer order continues on the next band instead of losing
# its last lines, the same way the inspection request of the quality module
# continues on the next part of its three-part form.
SN_DOT_MATRIX_ROWS = 7

# Context key of the automated flows that write order lines whose price is not
# quoted to the customer (inter-company orders, imports, data migrations).
ZERO_PRICE_SKIP_CONTEXT = 'sn_skip_zero_price_check'


class SaleOrder(models.Model):
    """Fields and data of the dot-matrix order sheet."""

    _name = 'sale.order'
    _inherit = ['sale.order', 'sn.prn.mixin']

    sn_summary = fields.Char(
        string='Summary',
        copy=True,
        help='Line printed under the customer block of the dot-matrix order '
             'sheet, e.g. the subject of the order.',
    )

    # References the customer gives for the order, entered next to the
    # contract number on the Contract page. Not copied on duplication: a
    # duplicated order is a new order and does not carry the numbers the
    # customer issued for this one.
    sn_supply_order_number = fields.Char(
        string='Supply Order Number',
        copy=False,
        help='Number of the supply order the customer issued for this order.',
    )
    sn_asset_number = fields.Char(
        string='Asset Number',
        copy=False,
        help='Asset number the customer assigned to the ordered equipment.',
    )

    # Whole-order closure: the customer abandons the order while the documents
    # already produced (deliveries, invoices) stay in place. It mirrors the
    # whole-order close of the Kingdee sales order, where the document stays
    # audited and readable but no downstream document can be created any more.
    sn_closed = fields.Boolean(
        string='Order Closed',
        copy=False,
        readonly=True,
        tracking=True,
        help='The whole order is closed: the remaining deliveries are cancelled '
             'and no delivery notice can be created for the order any more.',
    )
    sn_closed_date = fields.Datetime(
        string='Closed on',
        copy=False,
        readonly=True,
    )
    sn_closed_by_id = fields.Many2one(
        comodel_name='res.users',
        string='Closed by',
        copy=False,
        readonly=True,
    )

    # ------------------------------------------------------------------
    # Dot-matrix sheet data
    # ------------------------------------------------------------------
    def _sn_get_dot_matrix_order_lines(self):
        """Order lines reported on the sheet: no section nor note line."""
        self.ensure_one()
        return self.order_line.filtered(
            lambda line: not line.display_type and line.product_uom_qty)

    def _sn_get_dot_matrix_lines(self):
        """Rows of the item table, one per reported order line."""
        self.ensure_one()
        rows = []
        for index, line in enumerate(self._sn_get_dot_matrix_order_lines(),
                                     start=1):
            rows.append({
                'sequence': index,
                'product_code': line.product_code or '',
                'product_name': line.product_name or line.name or '',
                'material_specification': line.material_specification or '',
                'uom': line.product_uom_id.name or '',
                'quantity': self._sn_format_dot_matrix_quantity(
                    line.product_uom_qty),
                'unit_price': self._sn_prn_number(line.price_unit, 2),
                'amount': self._sn_prn_number(line.price_subtotal, 2),
                'delivery_date': line._sn_get_dot_matrix_delivery_date(),
                'note': line.note or '',
            })
        return rows

    def _sn_get_dot_matrix_pages(self):
        """Split the item rows into the bands of the continuous form.

        A band is a page: the template prints one page per returned list and
        the ESC/P stream feeds one form length per list.
        """
        self.ensure_one()
        rows = self._sn_get_dot_matrix_lines()
        start = range(0, max(len(rows), 1), SN_DOT_MATRIX_ROWS)
        return [rows[index:index + SN_DOT_MATRIX_ROWS] for index in start]

    def _sn_get_dot_matrix_blank_rows(self, rows):
        """Row numbers that keep the item table of a band at its full height."""
        self.ensure_one()
        return range(max(SN_DOT_MATRIX_ROWS - len(rows), 0))

    def _sn_format_dot_matrix_quantity(self, value):
        """Quantity without trailing zeroes, as the paper form shows it."""
        precision = self.env['decimal.precision'].precision_get('Product Unit')
        formatted = formatLang(self.env, value, digits=precision)
        decimal_point = get_lang(self.env).decimal_point or '.'
        if decimal_point not in formatted:
            return formatted
        return formatted.rstrip('0').rstrip(decimal_point)

    def _sn_get_dot_matrix_total(self):
        """Total quantity of the order, printed in the total row of the sheet."""
        self.ensure_one()
        return self._sn_get_dot_matrix_totals()['quantity']

    def _sn_get_dot_matrix_totals(self):
        """Quantity total printed in the total row of the order sheet.

        The sheet carries no money: the order is agreed with the customer on
        the materials and their quantities, and prices stay in the system.
        """
        self.ensure_one()
        lines = self._sn_get_dot_matrix_order_lines()
        quantity = sum(lines.mapped('product_uom_qty'))
        return {
            'quantity': self._sn_format_dot_matrix_quantity(quantity),
        }

    # ------------------------------------------------------------------
    # Zero price check
    # ------------------------------------------------------------------
    def _sn_get_zero_price_lines(self):
        """Product lines of the quotation whose unit price is still zero.

        Section, note and combo lines carry no price of their own, and a down
        payment is an amount computed by its wizard: they are not quoted lines
        and are left out of the check. A gift line is given free of charge: its
        zero unit price is intended and the line is left out as well.
        """
        self.ensure_one()
        return self.order_line.filtered(
            lambda line: not line.display_type
            and line.product_id
            and line.product_type != 'combo'
            and not line.is_downpayment
            and not line.sn_is_gift
            and line.currency_id.is_zero(line.price_unit))

    def _sn_check_zero_price_lines(self):
        """Refuse to save a quotation that still carries a zero price line.

        A product without an applicable pricelist rule is quoted by hand: its
        line starts at zero and the order cannot be saved until the price is
        entered. The automated flows skip the check with the
        ``sn_skip_zero_price_check`` context key.
        """
        if self.env.context.get(ZERO_PRICE_SKIP_CONTEXT):
            return
        for order in self.filtered(
                lambda order: order.state in ('draft', 'sent')):
            lines = order._sn_get_zero_price_lines()
            if lines:
                raise ValidationError(_(
                    "Quotation %(order)s cannot be saved: the following lines "
                    "have a zero unit price.\n%(lines)s",
                    order=order.display_name,
                    lines='\n'.join(lines.mapped('display_name')),
                ))

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._sn_check_zero_price_lines()
        return orders

    def write(self, vals):
        res = super().write(vals)
        self._sn_check_zero_price_lines()
        return res

    def _confirmation_error_message(self):
        self.ensure_one()
        error = super()._confirmation_error_message()
        if error:
            return error
        if self.env.context.get(ZERO_PRICE_SKIP_CONTEXT):
            return False
        lines = self._sn_get_zero_price_lines()
        if lines:
            return _(
                "Quotation %(order)s cannot be confirmed: the following lines "
                "have a zero unit price.\n%(lines)s",
                order=self.display_name,
                lines='\n'.join(lines.mapped('display_name')),
            )
        return False

    # ------------------------------------------------------------------
    # Whole-order closure
    # ------------------------------------------------------------------
    def _sn_check_close_order(self):
        """Hook for the modules that refuse the closure of an order."""
        self.ensure_one()

    def _sn_check_closed_order(self):
        """Raise when one of the orders is closed."""
        closed = self.filtered('sn_closed')
        if closed:
            raise UserError(_(
                'The order %(order)s is closed: its lines cannot be changed.',
                order=closed[:1].display_name,
            ))

    def _sn_get_open_delivery_pickings(self):
        """Outgoing transfers of the order still waiting to be shipped."""
        self.ensure_one()
        return self.picking_ids.filtered(
            lambda picking: picking.picking_type_id.code == 'outgoing'
            and picking.state not in ('done', 'cancel'))

    def action_sn_close_order(self):
        """Close the whole order, cancelling what is still to be shipped.

        The order keeps its confirmed state and the deliveries already done:
        only the remaining delivery demand is cancelled and the order is marked
        closed, which stops any further delivery notice (and closes the copy in
        Kingdee when the order was pushed there).
        """
        for order in self:
            if order.sn_closed:
                raise UserError(_(
                    'The order %(order)s is already closed.',
                    order=order.display_name,
                ))
            if order.state != 'sale':
                raise UserError(_(
                    'Only a confirmed order can be closed: %(order)s is '
                    '%(state)s.',
                    order=order.display_name,
                    state=order.state,
                ))
            order._sn_check_close_order()
            pickings = order._sn_get_open_delivery_pickings()
            if pickings:
                pickings.action_cancel()
            order.write({
                'sn_closed': True,
                'sn_closed_date': fields.Datetime.now(),
                'sn_closed_by_id': self.env.user.id,
            })
        return True

    def action_sn_reopen_order(self):
        """Reopen a closed order so its remaining delivery can be handled again."""
        for order in self:
            if not order.sn_closed:
                raise UserError(_(
                    'The order %(order)s is not closed.',
                    order=order.display_name,
                ))
            order.write({
                'sn_closed': False,
                'sn_closed_date': False,
                'sn_closed_by_id': False,
            })
        return True

    def action_cancel(self):
        """A closed order has to be reopened before it can be cancelled."""
        closed = self.filtered('sn_closed')
        if closed:
            raise UserError(_(
                'The closed order %(order)s must be reopened before it can be '
                'cancelled.',
                order=closed[:1].display_name,
            ))
        return super().action_cancel()

    def action_draft(self):
        """A closed order has to be reopened before it can be reset to draft."""
        closed = self.filtered('sn_closed')
        if closed:
            raise UserError(_(
                'The closed order %(order)s must be reopened before it can be '
                'reset to draft.',
                order=closed[:1].display_name,
            ))
        return super().action_draft()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _sn_get_order_sheet_preview(self):
        """Data of the preview page of the order sheet.

        The page shows the rasters of the printer stream and carries the link
        that hands the same sheet to the printer bridge.
        """
        self.ensure_one()
        return {
            'images': preview_sale_orders(self),
            'print_url': '/sn_wsd_sale/sale_order/prn?order_ids=%s' % self.id,
            'print_label': self.env._('Print'),
        }

    def action_sale_order_prn_preview(self):
        """Show the dot-matrix sheet in the browser, before any printing."""
        self.ensure_one()
        return self.env.ref(
            'sn_wsd_sale.action_report_sale_order_prn_preview'
        ).report_action(self, config=False)

    def action_print_sale_order_prn(self):
        """Download the ESC/P stream of the selection for the print bridge.

        The whole selection goes to the bridge in one file: the sheet of every
        order takes its 140 mm band of the continuous form, so the batch is
        printed in one job.
        """
        return {
            'type': 'ir.actions.act_url',
            'url': '/sn_wsd_sale/sale_order/prn?order_ids=%s' % ','.join(
                str(order_id) for order_id in self.ids),
            'target': 'self',
        }
