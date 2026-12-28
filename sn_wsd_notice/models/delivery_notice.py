from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_compare

from ..report.delivery_notice_prn import preview_delivery_notices
from ..report.sales_sheet_prn import preview_sales_sheets
from .notice_mixin import SN_DELIVERY_NOTICE_PRN_ROWS, SN_SALES_SHEET_ROWS


class SnDeliveryNotice(models.Model):
    """Notice the sales staff sends to the warehouse for a shipment.

    The sales staff selects the order lines to ship in the order details, the
    notice groups the deliveries of those lines and the keeper validates them
    in one action: the quantities are set on the delivery moves and the
    deliveries are done, whatever the number of delivery orders they belong to.
    """

    _name = 'sn.delivery.notice'
    _description = 'Sales Delivery Notice'
    _inherit = ['sn.notice.mixin']

    # Item rows of the consolidated sheet, which carries the seal of the
    # physical issue above its signature line.
    _sn_prn_rows = SN_DELIVERY_NOTICE_PRN_ROWS

    _sn_sequence_code = 'sn.delivery.notice'
    _sn_print_route = '/sn_wsd_notice/delivery_notice/prn'

    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Customer',
        required=True,
        check_company=True,
        tracking=True,
        help='Customer of the order lines of the notice. One notice carries '
             'the lines of one customer only, so the sheet it prints has one '
             'signature.',
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sale Order',
        compute='_compute_sale_order_id',
        store=True,
        help='Order of the lines of the notice, when they all belong to the '
             'same order.',
    )
    date_delivery = fields.Date(
        string='Delivery Date',
        default=fields.Date.context_today,
    )
    sn_delivery_code = fields.Char(
        string='Delivery Code',
        compute='_compute_delivery_data',
        store=True,
        readonly=False,
        help='Code the customer uses to identify its delivery site, read from '
             'the customer profile. Printed on the consolidated sheet.',
    )
    sn_delivery_address = fields.Char(
        string='Delivery Address',
        compute='_compute_delivery_data',
        store=True,
        readonly=False,
        help='Site the goods are sent to, read from the customer profile. '
             'Printed on the consolidated sheet.',
    )
    line_ids = fields.One2many(
        comodel_name='sn.delivery.notice.line',
        inverse_name='notice_id',
        string='Delivery Lines',
        copy=True,
    )
    picking_ids = fields.Many2many(
        comodel_name='stock.picking',
        string='Delivery Orders',
        compute='_compute_picking_ids',
        store=True,
        help='Delivery orders of the notice lines: the notice validates the '
             'lines of all of them in one action.',
    )
    picking_count = fields.Integer(
        string='Deliveries',
        compute='_compute_picking_count',
    )

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for notice in self:
            notice.picking_count = len(notice.picking_ids)

    @api.depends('partner_id')
    def _compute_delivery_data(self):
        """Delivery code and address of the customer profile of the notice."""
        for notice in self:
            partner = notice.partner_id
            notice.sn_delivery_code = partner.sn_delivery_code or ''
            notice.sn_delivery_address = partner.sn_delivery_address or ''

    @api.depends('line_ids.sale_line_id')
    def _compute_sale_order_id(self):
        for notice in self:
            orders = notice.line_ids.sudo().sale_line_id.order_id
            notice.sale_order_id = orders if len(orders) == 1 else False

    @api.depends('line_ids.picking_id')
    def _compute_picking_ids(self):
        for notice in self:
            notice.picking_ids = notice.line_ids.picking_id

    def _sn_check_closed_orders(self):
        """Refuse a notice whose order has been closed in the meantime."""
        self.ensure_one()
        orders = self.line_ids.sale_line_id.order_id.filtered('sn_closed')
        if orders:
            raise UserError(_(
                'The order %(order)s is closed: a delivery notice cannot be '
                'confirmed or validated.',
                order=orders[:1].name,
            ))

    def _sn_check_before_confirm(self):
        super()._sn_check_before_confirm()
        self._sn_check_closed_orders()
        lines = self.line_ids
        cancelled_lines = lines.filtered(
            lambda line: line.move_id.state == 'cancel')
        if cancelled_lines:
            raise UserError(_(
                'The following deliveries are already done or cancelled: '
                '%(lines)s',
                lines=', '.join(cancelled_lines.mapped('picking_name')),
            ))
        # A delivery already completed before the notice (shipped while the
        # goods were available, for instance) stays on the notice as a
        # delivered line: the notice records it without shipping it again.
        for line in lines.filtered(lambda line: line.move_id.state == 'done'):
            rounding = line.product_uom_id.rounding or 0.01
            if line.quantity and float_compare(
                    line.quantity, line.move_id.quantity,
                    precision_rounding=rounding) > 0:
                raise UserError(_(
                    'Line %(product)s: the delivery is already done with '
                    '%(delivered)s; the notice cannot carry %(quantity)s.',
                    product=line.product_id.display_name,
                    delivered=line.move_id.quantity,
                    quantity=line.quantity,
                ))
        if not lines.filtered(lambda line: line.quantity > 0):
            raise UserError(_(
                'Set a quantity on at least one line of the notice %(name)s.',
                name=self.name,
            ))

    def _sn_check_validate(self):
        super()._sn_check_validate()
        self._sn_check_closed_orders()
        for line in self.line_ids:
            move = line.move_id
            if not move or move.state == 'cancel':
                raise UserError(_(
                    'The delivery of %(product)s is already done or '
                    'cancelled.',
                    product=line.product_id.display_name,
                ))
            rounding = line.product_uom_id.rounding or 0.01
            if move.state == 'done':
                delivered = move.quantity
                if line.quantity and float_compare(
                        line.quantity, delivered,
                        precision_rounding=rounding) > 0:
                    raise UserError(_(
                        'Line %(product)s: the delivery is already done with '
                        '%(delivered)s; the notice cannot carry %(quantity)s.',
                        product=line.product_id.display_name,
                        delivered=delivered,
                        quantity=line.quantity,
                    ))
                continue
            demand = move.product_uom_qty
            if line.quantity and float_compare(
                    line.quantity, demand, precision_rounding=rounding) > 0:
                raise UserError(_(
                    'Line %(product)s: the quantity to deliver (%(quantity)s) '
                    'is above the ordered quantity (%(demand)s).',
                    product=line.product_id.display_name,
                    quantity=line.quantity,
                    demand=demand,
                ))

    def _sn_confirm(self):
        """Prepare the deliveries of a notice sent to the warehouse.

        A notice covering part of a delivery move keeps the part it carries
        and splits the rest of the demand onto a backorder delivery: the
        remainder can be notified again without waiting for the first notice
        to be validated.
        """
        super()._sn_confirm()
        zero_lines = self.line_ids.filtered(lambda line: line.quantity <= 0)
        if zero_lines:
            zero_lines.unlink()
        self._sn_split_partial_deliveries(self.line_ids)

    @api.model
    def _sn_split_partial_deliveries(self, lines):
        """Split the remainder of the moves carried by partial notice lines.

        Each move is reduced to the quantity of its notice line and the rest
        of its demand becomes a new move on a backorder delivery of the same
        picking. The split uses the API of the stock module, so the new move
        keeps the order line, the locations and the procurement values of the
        delivery it comes from and is reserved on its own.
        """
        Move = self.env['stock.move']
        splits_by_picking = {}
        for line in lines:
            move = line.move_id
            if not move or move.state in ('draft', 'done', 'cancel'):
                continue
            rounding = move.product_uom.rounding or 0.01
            if line.quantity <= 0 or float_compare(
                    line.quantity, move.product_uom_qty,
                    precision_rounding=rounding) >= 0:
                continue
            remainder = move.product_uom_qty - line.quantity
            if move.picked:
                move.picked = False
            move._do_unreserve()
            remainder_base = move.product_uom._compute_quantity(
                remainder, move.product_id.uom_id,
                rounding_method='HALF-UP')
            vals_list = move._split(remainder_base)
            if not vals_list:
                continue
            entry = splits_by_picking.setdefault(
                move.picking_id.id,
                {'picking': move.picking_id, 'moves': []})
            entry['moves'].extend(vals_list)
        for entry in splits_by_picking.values():
            picking = entry['picking']
            backorder = picking._create_backorder_picking()
            new_moves = Move.create([
                dict(vals, picking_id=backorder.id) for vals in entry['moves']
            ])
            new_moves.with_context(
                bypass_entire_pack=True
            )._action_confirm(merge=False, create_proc=False)
            backorder.action_assign()
            picking.action_assign()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_validate(self):
        """Validate the deliveries, then print the consolidated note.

        The keeper validates the notice when the goods leave the warehouse: the
        sheet handed to the carrier is the consolidated note of the notice.
        """
        super().action_validate()
        return self.action_print()

    # ------------------------------------------------------------------
    # Data of the consolidated sheet
    # ------------------------------------------------------------------
    def _sn_get_prn_rows(self):
        """Rows of the consolidated sheet, in the order of the deliveries."""
        self.ensure_one()
        rows = []
        lines = self.line_ids.sorted(
            lambda line: (line.picking_name or '', line.sequence, line.id))
        for index, line in enumerate(lines, start=1):
            rows.append({
                'sequence': index,
                'delivery': line.picking_name or '',
                'product_code': line.product_code or '',
                'product_name': line.product_name or '',
                'specification': line.material_specification or '',
                'uom': line.product_uom_id.name or '',
                'quantity': self._sn_prn_number(line.quantity),
                'note': line.note or '',
            })
        return rows

    def _sn_get_prn_total(self, decimals=None):
        """Total quantity of the notice, printed in the total row.

        The consolidated sheet keeps the six decimals of the delivery sheet,
        where the quantity is booked by the inventory system; the billing sheet
        prints the quantity as the customer reads it, without them.
        """
        self.ensure_one()
        return self._sn_prn_number(
            sum(self.line_ids.mapped('quantity')), decimals)

    def _sn_get_prn_maker(self):
        """Name printed on the maker line of the consolidated sheet."""
        self.ensure_one()
        return self.create_uid.name or ''

    def _sn_get_prn_approver(self):
        """Name printed on the approval line of the consolidated sheet."""
        self.ensure_one()
        return self.sn_prn_reviewer_id.name or ''

    # ------------------------------------------------------------------
    # Data of the sales billing sheet
    # ------------------------------------------------------------------
    def _sn_get_sales_sheet_rows(self):
        """Rows of the sales billing sheet, one per notice line.

        The sheet is the one the customer signs: it carries the material, the
        specification and the quantity of every line, with the price the line
        was sold at, read on the order line of the delivery.
        """
        self.ensure_one()
        rows = []
        lines = self.line_ids.sorted(
            lambda line: (line.picking_name or '', line.sequence, line.id))
        for index, line in enumerate(lines, start=1):
            rows.append({
                'sequence': index,
                'product_name': line.product_name or '',
                'specification': line.material_specification or '',
                'uom': line.product_uom_id.name or '',
                'quantity': self._sn_prn_number(line.quantity),
                'unit_price': self._sn_prn_price(line.price_unit),
                'amount': self._sn_prn_number(line.price_total, 2),
                'note': line.note or '',
            })
        return rows

    def _sn_prn_price(self, value):
        """Unit price of the sheet with the decimals the price needs.

        A price like 0.095 is what the order holds and what the customer checks
        against: the two decimals of an amount would print 0.10, a different
        price from the one that produced the amount.
        """
        text = self._sn_prn_number(value, 3).rstrip('0').rstrip('.')
        return text or '0'

    def _sn_get_sales_sheet_pages(self):
        """Split the item rows into the bands of the continuous form."""
        self.ensure_one()
        rows = self._sn_get_sales_sheet_rows()
        start = range(0, max(len(rows), 1), SN_SALES_SHEET_ROWS)
        return [rows[index:index + SN_SALES_SHEET_ROWS] for index in start]

    def _sn_get_sales_sheet_amount_total(self):
        """Tax included amount of the notice, printed in the amount row."""
        self.ensure_one()
        return sum(self.line_ids.mapped('price_total'))

    def _sn_get_sales_sheet_currency(self):
        """Currency of the amounts of the sheet, read on its lines."""
        self.ensure_one()
        return (self.line_ids[:1].currency_id
                or self.company_id.currency_id
                or self.env.company.currency_id)

    # ------------------------------------------------------------------
    # Print actions
    # ------------------------------------------------------------------
    def action_print_sales_sheet(self):
        """Download the ESC/P billing sheet of the selection for the bridge."""
        return self._sn_prn_action(
            '/sn_wsd_notice/delivery_notice/sales_sheet/prn')

    def _sn_get_sales_sheet_preview(self):
        """Data of the preview page of the billing sheet.

        The page shows the rasters of the printer stream and carries the link
        that hands the same sheet to the printer bridge.
        """
        self.ensure_one()
        return {
            'images': preview_sales_sheets(self),
            'print_url': '/sn_wsd_notice/delivery_notice/sales_sheet/prn?ids=%s'
                         % self.id,
            'print_label': self.env._('Print'),
        }

    def action_preview_sales_sheet(self):
        """Show the report page of the billing sheet, before it is printed."""
        return self.env.ref(
            'sn_wsd_notice.action_report_sales_sheet_preview'
        ).report_action(self, config=False)

    def _sn_get_consolidated_preview(self):
        """Data of the preview page of the consolidated sheet.

        The page shows the rasters of the printer stream and carries the link
        that hands the same sheet to the printer bridge.
        """
        self.ensure_one()
        return {
            'images': preview_delivery_notices(self),
            'print_url': '/sn_wsd_notice/delivery_notice/prn?ids=%s' % self.id,
            'print_label': self.env._('Print'),
        }

    def action_preview(self):
        """Show the report page of the consolidated note, before printing."""
        return self.env.ref(
            'sn_wsd_notice.action_report_delivery_notice_preview'
        ).report_action(self, config=False)


class SnDeliveryNoticeLine(models.Model):
    """One delivery line of the notice, read on a delivery move.

    The line is kept on the stock move rather than on the sale order line: an
    order line delivered in several deliveries gives one notice line per
    delivery, which is what lets one notice cover several delivery orders.
    """

    _name = 'sn.delivery.notice.line'
    _description = 'Sales Delivery Notice Line'
    _order = 'notice_id, sequence, id'
    _check_company_auto = True

    notice_id = fields.Many2one(
        comodel_name='sn.delivery.notice',
        string='Notice',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        related='notice_id.company_id',
        store=True,
        index=True,
    )
    # Header information of the notice, carried on its lines so the detail
    # report can print it once per notice (see the merged cells list of
    # sn_wsd_list).
    notice_name = fields.Char(
        string='Notice No.',
        related='notice_id.name',
        store=True,
        index=True,
        help='Number of the notice, the one the detail report sorts on.',
    )
    notice_date = fields.Date(
        string='Delivery Date',
        related='notice_id.date_delivery',
        store=True,
    )
    notice_state = fields.Selection(
        string='Status',
        related='notice_id.state',
        store=True,
        index=True,
    )
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Customer',
        related='notice_id.partner_id',
        store=True,
        index=True,
    )
    keeper_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Warehouse Keeper',
        related='notice_id.keeper_user_id',
        store=True,
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sale Order',
        related='sale_line_id.order_id',
        store=True,
        index=True,
    )
    move_id = fields.Many2one(
        comodel_name='stock.move',
        string='Delivery Move',
        required=True,
        ondelete='restrict',
        check_company=True,
        index=True,
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Order Line',
        ondelete='restrict',
        index=True,
    )
    picking_id = fields.Many2one(
        comodel_name='stock.picking',
        string='Delivery Order',
        related='move_id.picking_id',
        store=True,
        index=True,
    )
    picking_name = fields.Char(
        string='Delivery No.',
        related='picking_id.name',
        store=True,
        help='Number of the delivery order the line is shipped with. Printed '
             'on the line of the consolidated sheet.',
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        related='move_id.product_id',
        store=True,
    )
    product_code = fields.Char(
        string='Product Code',
        related='product_id.default_code',
        store=True,
    )
    product_name = fields.Char(
        string='Product Name',
        related='product_id.name',
    )
    material_specification = fields.Char(
        string='Specification',
        related='product_id.material_specification',
        store=True,
    )
    product_uom_id = fields.Many2one(
        comodel_name='uom.uom',
        string='Unit',
        related='move_id.product_uom',
        store=True,
    )
    product_uom_qty = fields.Float(
        string='Ordered',
        related='move_id.product_uom_qty',
        store=True,
        help='Quantity ordered on the delivery move.',
    )
    quantity = fields.Float(
        string='Deliver Now',
        digits='Product Unit',
        default=0.0,
        help='Quantity the keeper validates on this line. Left below the '
             'ordered quantity, the rest stays on a backorder delivery.',
    )
    done_quantity = fields.Float(
        string='Delivered',
        compute='_compute_done_quantity',
        help='Quantity actually booked on the line once the notice is '
             'validated.',
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Currency',
        compute='_compute_currency_id',
        store=True,
        help='Currency of the order line, the one the amounts are read in.',
    )
    price_unit = fields.Float(
        string='Tax Included Price',
        digits='Product Price',
        compute='_compute_price_data',
        help='Unit price of the order line, tax included, at the precision of the '
             'price (0.095). A currency rounding would turn it into 0.10 and the '
             'printed amount would no longer match the order.',
    )
    price_total = fields.Monetary(
        string='Tax Included Amount',
        currency_field='currency_id',
        compute='_compute_price_data',
        store=True,
        help='Tax included amount of the quantity the notice delivers.',
    )
    note = fields.Char(string='Remark')

    _move_uniq = models.Constraint(
        'unique(notice_id, move_id)',
        'A delivery line can be carried by its notice once only.',
    )

    @api.depends('move_id.quantity', 'move_id.state')
    def _compute_done_quantity(self):
        for line in self:
            move = line.sudo().move_id
            line.done_quantity = move.quantity if move else 0.0

    def _sn_get_sale_line(self):
        """Order line the price and the currency of the line are read on."""
        self.ensure_one()
        return self.sale_line_id or self.move_id.sale_line_id

    @api.depends('sale_line_id.order_id.currency_id',
                 'move_id.sale_line_id.order_id.currency_id',
                 'notice_id.company_id.currency_id')
    def _compute_currency_id(self):
        """Currency of the order line, or the company one without order."""
        for line in self:
            sale_line = line._sn_get_sale_line()
            line.currency_id = (sale_line.order_id.currency_id
                                or line.notice_id.company_id.currency_id
                                or line.env.company.currency_id)

    @api.depends('sale_line_id.price_total',
                 'sale_line_id.product_uom_qty',
                 'move_id.sale_line_id.price_total',
                 'move_id.sale_line_id.product_uom_qty',
                 'quantity')
    def _compute_price_data(self):
        """Tax included unit price and amount of the delivered quantity.

        The amount is read on the tax included total of the order line rather
        than on its unit price: the prices of this database are entered tax
        included for some taxes only, so the unit price alone does not carry
        the tax. The amount is computed straight from that total: deriving it
        from the unit price first rounds that price to the currency (0.095
        becomes 0.10) and inflates the amount of the delivered quantity.
        """
        for line in self:
            sale_line = line._sn_get_sale_line()
            ordered = sale_line.product_uom_qty if sale_line else 0.0
            if not ordered:
                line.price_unit = 0.0
                line.price_total = 0.0
                continue
            line.price_total = sale_line.price_total * line.quantity / ordered
            line.price_unit = sale_line.price_total / ordered

    def action_open_notice(self):
        """Open the notice of the line.

        The delivery notice detail report lists the lines of the notices and
        prints the notice header once per notice: clicking a line opens the
        notice it belongs to, which the line is maintained on.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sn.delivery.notice',
            'res_id': self.notice_id.id,
            'view_mode': 'form',
        }

    @api.constrains('notice_id', 'sale_line_id')
    def _check_same_customer(self):
        for line in self:
            order = line.sudo().sale_line_id.order_id
            notice = line.notice_id
            if not order:
                continue
            if (notice.partner_id
                    and order.partner_id.commercial_partner_id
                    != notice.partner_id.commercial_partner_id):
                raise ValidationError(_(
                    'The order line %(line)s belongs to the customer '
                    '%(customer)s, not to %(notice_customer)s: one notice '
                    'carries the lines of one customer.',
                    line=line.sale_line_id.display_name,
                    customer=order.partner_id.display_name,
                    notice_customer=notice.partner_id.display_name,
                ))
            if notice.company_id and order.company_id != notice.company_id:
                raise ValidationError(_(
                    'The order line %(line)s belongs to the company '
                    '%(company)s, not to %(notice_company)s.',
                    line=line.sale_line_id.display_name,
                    company=order.company_id.display_name,
                    notice_company=notice.company_id.display_name,
                ))

    @api.constrains('move_id', 'notice_id')
    def _check_move_notice(self):
        for line in self:
            if not line.move_id:
                continue
            other = self.sudo().search_count([
                ('id', '!=', line.id),
                ('move_id', '=', line.move_id.id),
                ('notice_id', '!=', line.notice_id.id),
                ('notice_id.state', 'in', ('draft', 'confirmed')),
            ])
            if other:
                raise ValidationError(_(
                    'The delivery of %(product)s is already carried by '
                    'another notice. Cancel that notice before shipping the '
                    'line again.',
                    product=line.product_id.display_name,
                ))
