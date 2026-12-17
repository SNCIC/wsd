from collections import defaultdict

from odoo import SUPERUSER_ID, api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tools import float_compare


class PurchaseRequestLine(models.Model):
    _inherit = 'purchase.request.line'

    approved_qty = fields.Float(
        string='Approved Quantity',
        digits='Product Unit of Measure',
        copy=False,
        tracking=True,
        default=0.0,
        help='Quantity approved for purchasing. It defaults to the requested quantity when approval is requested.',
    )
    approved_pending_qty = fields.Float(
        string='Approved Quantity to Purchase',
        digits='Product Unit of Measure',
        compute='_compute_approved_pending_qty',
    )
    # The module computes the ordered quantity without storing it, which keeps
    # the column out of the list sorting: a computed field is sortable only when
    # it is stored. The split quantity is stored here so the detail reports can
    # be ordered and aggregated on it; the dependencies below follow every value
    # the split reads.
    purchased_qty = fields.Float(
        string='RFQ/PO Qty',
        digits='Product Unit of Measure',
        compute='_compute_purchased_qty',
        store=True,
        readonly=True,
    )
    create_user_id = fields.Many2one(
        related='create_uid',
        string='Created By',
        readonly=True,
    )
    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
        readonly=True,
    )
    # Demand snapshot of the shortage. The procurement of a replenishment rule
    # is a make to stock procurement and carries no downstream move, so the
    # sale orders behind the request cannot be rebuilt later: the replenishment
    # report snapshots them on the line when the request is generated.
    sn_sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        relation='sn_purchase_request_line_sale_order_rel',
        column1='line_id',
        column2='sale_id',
        string='Source Sales Orders',
        copy=False,
        readonly=True,
        help='Sales orders of the demand that generated this request line.',
    )
    sn_mo_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='sn_purchase_request_line_mo_rel',
        column1='line_id',
        column2='mo_id',
        string='Source Productions',
        copy=False,
        readonly=True,
        help='Manufacturing orders consuming the requested material.',
    )
    sn_source_contracts = fields.Char(
        string='Source Contracts',
        copy=False,
        readonly=True,
        help='Contract numbers of the sales orders, the order number when the '
             'order carries no contract.',
    )
    sn_source_customers = fields.Char(
        string='Source Customers',
        copy=False,
        readonly=True,
    )
    sn_source_supply_numbers = fields.Char(
        string='Source Supply Orders',
        copy=False,
        readonly=True,
        help='Supply order numbers the customer gave for the demand.',
    )
    sn_source_asset_numbers = fields.Char(
        string='Source Asset Numbers',
        copy=False,
        readonly=True,
        help='Asset numbers the customer gave for the demand.',
    )
    sn_required_date = fields.Date(
        string='Required Date',
        copy=False,
        readonly=True,
        help='Earliest date the demand needs the material.',
    )
    sn_source_count = fields.Integer(
        string='Source Documents',
        compute='_compute_sn_source_count',
        store=True,
        help='Number of sale and manufacturing documents behind the request '
             'line. More than one means the quantity is shared by several '
             'documents.',
    )
    requested_qty = fields.Float(
        related='product_qty',
        string='Requested Quantity',
        readonly=True,
    )
    received_qty = fields.Float(
        related='qty_done',
        string='Received Quantity',
        readonly=True,
    )
    tax_included_unit_price = fields.Monetary(
        string='Tax Included Unit Price',
        currency_field='currency_id',
        compute='_compute_tax_included_amounts',
    )
    tax_included_amount = fields.Monetary(
        string='Tax Included Amount',
        currency_field='currency_id',
        compute='_compute_tax_included_amounts',
    )
    purchase_order_ids = fields.Many2many(
        comodel_name='purchase.order',
        string='Purchase Orders',
        compute='_compute_purchase_order_ids',
        store=True,
        readonly=True,
    )
    expected_arrival_date = fields.Datetime(
        compute='_compute_expected_arrival_date',
        string='Expected Arrival',
        readonly=True,
    )
    receipt_status = fields.Selection(
        selection=[
            ('not_received', 'Not Received'),
            ('partially_received', 'Partially Received'),
            ('fully_received', 'Fully Received'),
        ],
        string='Receipt Status',
        compute='_compute_receipt_status',
        store=True,
        readonly=True,
    )
    po_supplier_id = fields.Many2one(
        comodel_name='res.partner',
        string='Supplier',
        compute='_compute_po_supplier_id',
        help='Supplier of the purchase order this request line was ordered on; '
             'empty until a purchase order is placed.',
    )
    qc_qty = fields.Float(
        string='Quality Control Quantity',
        digits='Product Unit of Measure',
        compute='_compute_reception_step_quantities',
        help='Quantity that has completed the quality control step of the reception.',
    )
    stocked_qty = fields.Float(
        string='Stocked Quantity',
        digits='Product Unit of Measure',
        compute='_compute_reception_step_quantities',
        help='Quantity that has completed the storage step of the reception.',
    )
    # The module reports a fully received line as 'done', a state the purchase
    # order no longer has in Odoo 19 (a completed order is a 'purchase' order
    # flagged as locked), so the selection is rebuilt with that value. A value
    # missing from the selection makes the web client fail to render the field.
    purchase_state = fields.Selection(selection='_selection_purchase_state')
    sn_business_closed = fields.Boolean(
        string='Business Closed',
        copy=False,
        tracking=True,
        help="Set when the quantity left to purchase is not needed anymore. "
             "The line leaves the purchasing pool and the quantity already "
             "ordered keeps being received.",
    )
    sn_business_close_status = fields.Selection(
        selection=[
            ('normal', 'Normal'),
            ('closed', 'Business Closed'),
        ],
        string='Business Closed Status',
        compute='_compute_sn_business_close_status',
        store=True,
        readonly=True,
        help="Business closing state of the line, the one the vendor system "
             "reports as the business close status.",
    )
    sn_business_close_date = fields.Date(
        string='Business Close Date',
        copy=False,
        readonly=True,
    )
    sn_business_close_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Business Closed by',
        copy=False,
        readonly=True,
    )
    sn_business_close_qty = fields.Float(
        string='Quantity Closed',
        digits='Product Unit of Measure',
        copy=False,
        readonly=True,
        help="Quantity left to purchase when the line was business closed.",
    )
    sn_business_close_reason = fields.Text(
        string='Business Close Reason',
        copy=False,
    )

    _check_approved_qty = models.Constraint(
        'CHECK(approved_qty >= 0 AND approved_qty <= product_qty)',
        'The approved quantity must be between zero and the requested quantity.',
    )

    @api.model
    def _selection_purchase_state(self):
        """Purchase status, including the receiving state of the line.

        The selection is the one of the purchase order, completed with the
        'done' state that the module still reports for a fully received line.
        That state is inserted before the cancelled one, so the choices read in
        the order the purchase goes through.
        """
        states = self.env['purchase.order']._fields['state']._description_selection(self.env)
        cancelled = [state for state in states if state[0] == 'cancel']
        options = [state for state in states if state[0] != 'cancel']
        options.append(('done', _('Fully Received')))
        options.extend(cancelled)
        return options

    @api.depends('sn_sale_order_ids', 'sn_mo_ids')
    def _compute_sn_source_count(self):
        for line in self:
            line.sn_source_count = len(line.sn_sale_order_ids) + len(line.sn_mo_ids)

    @api.depends(
        'approved_qty',
        'product_qty',
        'purchase_request_allocation_ids',
        'purchase_request_allocation_ids.requested_product_uom_qty',
        'purchase_request_allocation_ids.product_uom_id',
        'purchase_request_allocation_ids.purchase_line_id',
        'purchase_request_allocation_ids.purchase_line_id.product_qty',
        'purchase_request_allocation_ids.purchase_line_id.product_uom_id',
        'purchase_request_allocation_ids.purchase_line_id.state',
        'purchase_lines',
        'purchase_lines.product_qty',
        'purchase_lines.product_uom_id',
        'purchase_lines.state',
        'purchase_lines.purchase_request_allocation_ids',
        'purchase_lines.purchase_request_allocation_ids.requested_product_uom_qty',
        'purchase_lines.purchase_request_allocation_ids.product_uom_id',
        'purchase_lines.purchase_request_allocation_ids.purchase_request_line_id',
        'purchase_lines.purchase_request_lines',
        'purchase_lines.purchase_request_lines.approved_qty',
        'purchase_lines.purchase_request_lines.product_qty',
        'product_uom_id',
    )
    def _compute_purchased_qty(self):
        """Ordered quantity, split between the lines sharing a purchase line.

        The module counts the whole quantity of a purchase order line on every
        request line linked to it, which counts the same goods once per line as
        soon as several request lines share an order line. The quantity is
        split between them here instead, and stored so the detail reports can
        be ordered on it.
        """
        quantities = self._get_ordered_quantities()
        by_line = defaultdict(float)
        for (line_id, _purchase_line_id), quantity in quantities.items():
            by_line[line_id] += quantity
        for line in self:
            line.purchased_qty = by_line.get(line.id, 0.0)

    @api.depends(
        'purchase_lines',
        'purchase_lines.state',
        'purchase_lines.order_id.state',
        'purchase_lines.product_qty',
        'purchase_lines.qty_received',
        'purchase_request_allocation_ids',
        'purchase_request_allocation_ids.requested_product_uom_qty',
        'product_qty',
        'product_uom_id',
        'purchased_qty',
        'qty_done',
        'sn_business_closed',
    )
    def _compute_purchase_state(self):
        """Follow the receipt as well as the state of the purchase order.

        The module only depends on the state of the purchase order, which does
        not change when the goods are received, so a fully received line kept
        the status of its order. The quantities the computation compares are
        added to its dependencies, and a line is only received in full when the
        request line itself is served, not when one of the purchase order lines
        it is split on happens to be received.
        """
        quantities = self._get_ordered_quantities()
        for line in self:
            line.purchase_state = line._get_purchase_state(quantities)

    def _get_purchase_state(self, quantities):
        """Purchase status of the line, given its split quantities.

        Same states as the module: the line follows the state of its orders,
        and 'done' is reported only when the request line is served as a whole
        (received full target, or full ordered quantity when business closed).
        A line may be split over several purchase orders, so one fully received
        order line does not complete a request line that still has a pending
        approved quantity (PR00049, line 114).
        """
        self.ensure_one()
        purchase_lines = self.purchase_lines
        if not purchase_lines:
            return False
        if all(purchase_line.state == 'cancel' for purchase_line in purchase_lines):
            return 'cancel'
        received_purchase_lines = purchase_lines.filtered(
            lambda purchase_line: purchase_line.state == 'purchase'
            and quantities.get((self.id, purchase_line.id))
        )
        if received_purchase_lines and self._sn_is_purchase_complete():
            return 'done'
        if any(purchase_line.state == 'purchase' for purchase_line in purchase_lines):
            return 'purchase'
        if any(purchase_line.state == 'to approve' for purchase_line in purchase_lines):
            return 'to approve'
        if any(purchase_line.state == 'sent' for purchase_line in purchase_lines):
            return 'sent'
        if all(purchase_line.state in ('draft', 'cancel') for purchase_line in purchase_lines):
            return 'draft'
        return False

    @api.depends('approved_qty', 'purchased_qty', 'sn_business_closed')
    def _compute_approved_pending_qty(self):
        # A business closed line is not purchased anymore: the quantity left to
        # buy is reported as zero, so the reports and the purchase wizard
        # agree with the closing.
        for line in self:
            if line.sn_business_closed:
                line.approved_pending_qty = 0.0
                continue
            line.approved_pending_qty = max(line.approved_qty - line.purchased_qty, 0.0)

    @api.depends('sn_business_closed')
    def _compute_qty_to_buy(self):
        # The pending quantity of the module drives its "to buy" filters; a
        # business closed line must not show up as a line still to purchase.
        super()._compute_qty_to_buy()
        for line in self:
            if line.sn_business_closed:
                line.qty_to_buy = False
                line.pending_qty_to_receive = 0.0

    @api.depends('sn_business_closed')
    def _compute_sn_business_close_status(self):
        for line in self:
            line.sn_business_close_status = (
                'closed' if line.sn_business_closed else 'normal'
            )

    @api.depends(
        'purchase_request_allocation_ids',
        'purchase_request_allocation_ids.requested_product_uom_qty',
        'purchase_request_allocation_ids.purchase_line_id',
        'purchase_lines',
        'purchase_lines.state',
        'purchase_lines.price_total',
        'purchase_lines.tax_ids',
        'purchase_lines.discount',
        'purchase_lines.product_qty',
        'purchase_lines.product_uom_id',
        'purchase_lines.order_id',
        'purchase_lines.order_id.currency_id',
        'purchase_lines.order_id.date_order',
        'currency_id',
        'product_uom_id',
    )
    def _compute_tax_included_amounts(self):
        """Tax included amounts of the quantities ordered for the line.

        The module keeps the whole amount of a purchase order line, which is
        counted once per request line when several request lines share the same
        order line. The amount follows the split quantities instead.
        """
        quantities = self._get_ordered_quantities()
        for line in self:
            tax_included_amount = 0.0
            ordered_qty = 0.0
            for purchase_line in line.purchase_lines.filtered(
                lambda purchase_line: purchase_line.state != 'cancel'
            ):
                quantity = quantities.get((line.id, purchase_line.id), 0.0)
                if not quantity or not purchase_line.product_qty:
                    continue
                ordered_qty += quantity
                order = purchase_line.order_id
                amount = self._quantity_in_uom(
                    quantity,
                    line.product_uom_id,
                    purchase_line.product_uom_id,
                ) * (purchase_line.price_total / purchase_line.product_qty)
                if order.currency_id != line.currency_id:
                    amount = order.currency_id._convert(
                        amount,
                        line.currency_id,
                        line.company_id,
                        (order.date_order or fields.Datetime.now()).date(),
                        round=False,
                    )
                tax_included_amount += amount
            line.tax_included_amount = tax_included_amount
            line.tax_included_unit_price = (
                tax_included_amount / ordered_qty if ordered_qty else 0.0
            )

    def _quantity_in_uom(self, quantity, from_uom, to_uom):
        """Quantity converted between two UoMs, kept as is when one is missing."""
        if not from_uom or not to_uom or from_uom == to_uom:
            return quantity
        return from_uom._compute_quantity(quantity, to_uom)

    def _get_ordered_quantities(self):
        """Quantity ordered for each request line, per purchase order line.

        A purchase order line is shared by every request line it was created
        for, so its quantity is split between them in the order the allocations
        were created, and capped by the quantity of the order line: the order
        may have been reduced after the request, in which case the quantities
        of the request lines no longer add up to the ordered one. The quantities
        are given in the UoM of the request line, keyed by request line and
        purchase order line.

        Request lines linked to the order line without an allocation take what
        is left, so the split still adds up to the ordered quantity.
        """
        quantities = defaultdict(float)
        purchase_lines = self.purchase_lines.filtered(lambda line: line.state != 'cancel')
        for purchase_line in purchase_lines:
            purchase_uom = purchase_line.product_uom_id
            remaining = purchase_line.product_qty
            covered = set()
            for allocation in purchase_line.purchase_request_allocation_ids.sorted('id'):
                request_line = allocation.purchase_request_line_id
                requested = self._quantity_in_uom(
                    allocation.requested_product_uom_qty,
                    allocation.product_uom_id,
                    purchase_uom,
                )
                quantity = min(requested, remaining)
                if quantity <= 0.0:
                    continue
                quantities[(request_line.id, purchase_line.id)] += self._quantity_in_uom(
                    quantity,
                    purchase_uom,
                    request_line.product_uom_id,
                )
                remaining -= quantity
                covered.add(request_line.id)
            if remaining <= 0.0:
                continue
            for request_line in purchase_line.purchase_request_lines.filtered(
                lambda line: line.id not in covered
            ).sorted('id'):
                requested = self._quantity_in_uom(
                    request_line.approved_qty or request_line.product_qty,
                    request_line.product_uom_id,
                    purchase_uom,
                )
                quantity = min(requested, remaining)
                if quantity <= 0.0:
                    continue
                quantities[(request_line.id, purchase_line.id)] += self._quantity_in_uom(
                    quantity,
                    purchase_uom,
                    request_line.product_uom_id,
                )
                remaining -= quantity
        return quantities

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'approved_qty' not in vals and 'product_qty' in vals:
                vals['approved_qty'] = vals['product_qty']
        return super().create(vals_list)

    @api.onchange('product_qty')
    def _onchange_product_qty_set_approved_qty(self):
        for line in self:
            if line.request_state in ('draft', 'to_approve'):
                line.approved_qty = line.product_qty

    @api.onchange('product_id')
    def onchange_product_id(self):
        result = super().onchange_product_id()
        for line in self:
            if line.request_state in ('draft', 'to_approve'):
                line.approved_qty = line.product_qty
        return result

    @api.depends('purchase_lines.order_id.partner_id')
    def _compute_po_supplier_id(self):
        # Supplier of the purchase order, not the product default vendor: a
        # request line shows a supplier only once it has been ordered.
        for line in self:
            line.po_supplier_id = line.purchase_lines.order_id.partner_id[:1]

    @api.depends('purchase_lines.order_id')
    def _compute_purchase_order_ids(self):
        for line in self:
            line.purchase_order_ids = line.purchase_lines.mapped('order_id')

    @api.depends('purchase_lines.date_planned')
    def _compute_expected_arrival_date(self):
        for line in self:
            dates = line.purchase_lines.mapped('date_planned')
            line.expected_arrival_date = min(dates) if dates else False

    @api.depends(
        'purchase_request_allocation_ids',
        'purchase_request_allocation_ids.stock_move_id',
        'purchase_request_allocation_ids.stock_move_id.state',
        'purchase_request_allocation_ids.stock_move_id.move_orig_ids',
        'purchase_request_allocation_ids.stock_move_id.location_id',
        'purchase_request_allocation_ids.stock_move_id.picking_type_id',
        'purchase_request_allocation_ids.allocated_product_qty',
        'purchase_request_allocation_ids.open_product_qty',
        'purchase_lines',
        'purchase_lines.qty_received',
        'purchase_lines.product_uom_id',
        'purchase_lines.state',
        'product_uom_id',
    )
    def _compute_qty(self):
        """Received and in-progress quantities, counted once per reception.

        The module adds up the allocated quantity of every allocation of the
        line. A reception in several steps chains the moves with push rules
        (vendors -> input -> quality -> stock), and the module copies the
        allocation of the receipt move onto the move of the next step. Both
        allocations are then allocated when their move is validated, so the
        received quantity reports the same goods twice and can exceed the
        quantity that was ordered.

        Only the allocations of the move that brings the goods in are counted
        here; the copies made on the moves of the following steps are ignored.
        A line without such an allocation keeps the module fallback on the
        received quantity of its purchase lines.
        """
        for line in self:
            allocations = line.purchase_request_allocation_ids.filtered(
                line._is_receipt_allocation
            )
            if allocations:
                line.qty_done = sum(allocations.mapped('allocated_product_qty'))
                line.qty_in_progress = sum(allocations.mapped('open_product_qty'))
                continue
            received_qty = sum(
                purchase_line.product_uom_id._compute_quantity(
                    purchase_line.qty_received,
                    line.product_uom_id,
                    rounding_method='HALF-UP',
                )
                for purchase_line in line.purchase_lines
                if purchase_line.state != 'cancel' and purchase_line.qty_received
            )
            line.qty_done = received_qty
            line.qty_in_progress = max(line.purchased_qty - received_qty, 0.0)

    def _is_receipt_allocation(self, allocation):
        """Whether the allocation belongs to the move that receives the goods.

        An allocation without a stock move is the one of a service line, which
        is filled from the received quantity of the purchase line. Otherwise
        the move must bring the goods in: a move of a following reception step
        is fed by the receipt move, which is what tells the copies apart.
        """
        self.ensure_one()
        move = allocation.stock_move_id
        if not move:
            return True
        if move.move_orig_ids:
            return False
        return move.location_id.usage == 'supplier' or move.picking_code == 'incoming'

    @api.depends(
        'purchased_qty',
        'qty_done',
    )
    def _compute_receipt_status(self):
        """Receipt status follows the quantity received on the receipt.

        Odoo updates that quantity when the receipt operation is validated. On a
        three-step reception this means the goods have reached the input
        location; inspection and putaway are tracked by the quality-control and
        storage steps.
        """
        for line in self:
            if not line.purchased_qty or not line.qty_done:
                line.receipt_status = 'not_received'
            elif line.qty_done >= line.purchased_qty:
                line.receipt_status = 'fully_received'
            else:
                line.receipt_status = 'partially_received'

    @api.depends('purchase_lines', 'qty_done', 'product_uom_id')
    def _compute_reception_step_quantities(self):
        quantities = self._get_reception_step_quantities()
        for line in self:
            line_quantities = quantities.get(line.id, {})
            line.qc_qty = line_quantities.get('qc', 0.0)
            line.stocked_qty = line_quantities.get('storage', 0.0)

    def _get_reception_step(self, move):
        """Return the reception step a move of this line belongs to.

        ``'qc'`` and ``'storage'`` are the two steps that follow the receipt of
        a three steps reception; both are created by push rules, so the
        operation types tell them apart. Those operation types only exist once
        the warehouse reception is set to three steps, which is the same
        condition the other modules of this project use to decide whether the
        receipt already reaches the stock by itself.
        """
        self.ensure_one()
        picking_type = move.picking_type_id
        warehouse = picking_type.warehouse_id
        if not warehouse:
            return False
        qc_type = warehouse.qc_type_id
        if qc_type.active and picking_type == qc_type:
            return 'qc'
        store_type = warehouse.store_type_id
        if store_type.active:
            return 'storage' if picking_type == store_type else False
        return 'storage' if picking_type.code == 'incoming' else False

    def _get_reception_step_quantities(self):
        """Quantity of the quality control and the storage steps, per line.

        A three steps reception chains the moves with push rules
        (vendors -> input -> quality -> stock). Only the receipt move carries
        the purchase line, and the push rules clear it on the copies they
        create, so the downstream moves are walked down from the receipt move
        and attributed back to the request line through that origin move.

        Each quantity is capped by the quantity this line has allocated on the
        receipt move, so the three steps of the reception compare with each
        other (and with the received quantity) instead of reporting a
        downstream step higher than the receipt it comes from.

        Returns a dict of ``{line id: {'qc': quantity, 'storage': quantity}}``.
        """
        lines = self
        receipt_moves = self.env['stock.move'].search([
            ('purchase_line_id', 'in', lines.purchase_lines.ids),
        ])
        if not receipt_moves:
            return {}
        origin_moves = {move.id: move for move in receipt_moves}
        chain = receipt_moves
        frontier = receipt_moves
        while frontier:
            frontier = self.env['stock.move'].search([
                ('move_orig_ids', 'in', frontier.ids),
                ('id', 'not in', chain.ids),
            ])
            for move in frontier:
                parent = (move.move_orig_ids & chain)[:1]
                origin_moves[move.id] = origin_moves.get(parent.id, move)
            chain |= frontier
        allocations = defaultdict(float)
        for allocation in receipt_moves.purchase_request_allocation_ids:
            if allocation.purchase_request_line_id in lines:
                key = (allocation.stock_move_id.id,
                       allocation.purchase_request_line_id.id)
                allocations[key] += allocation.allocated_product_qty
        quantities = defaultdict(lambda: defaultdict(float))
        for move in chain:
            if move.state != 'done' or move.quantity <= 0.0:
                continue
            origin_move = origin_moves.get(move.id, move)
            for line in origin_move.purchase_line_id.purchase_request_lines & lines:
                step = line._get_reception_step(move)
                if not step:
                    continue
                uom = line.product_uom_id or move.product_uom
                quantity = move.product_uom._compute_quantity(
                    move.quantity, uom, rounding_method='HALF-UP')
                cap = allocations.get((origin_move.id, line.id))
                if cap is not None:
                    quantity = min(quantity, cap)
                quantities[line.id][step] += quantity
        return quantities

    def write(self, vals):
        if set(vals) & {'product_id', 'product_qty', 'product_uom_id'}:
            closed = self.filtered('sn_business_closed')
            if closed:
                raise ValidationError(
                    _('Reopen the business closed line before changing its product or quantity.')
                )
        if 'product_qty' in vals and 'approved_qty' not in vals:
            vals = dict(vals)
            vals['approved_qty'] = vals['product_qty']
        if 'approved_qty' in vals and not self.env.context.get('skip_approved_qty_lock'):
            for line in self:
                if line.request_state not in ('draft', 'to_approve'):
                    raise ValidationError(
                        _('Approved quantity can only be changed before the request is approved.')
                    )
        return super().write(vals)

    def _sn_is_purchase_complete(self):
        """Whether the line is served, business closing taken into account.

        A business closed line is never received in full: the quantity left to
        purchase is not ordered anymore, so the line is served once the
        quantity ordered for it is received.
        """
        self.ensure_one()
        target = self.purchased_qty if self.sn_business_closed else self.product_qty
        uom = self.product_uom_id or self.product_id.uom_id
        return float_compare(
            self.qty_done,
            target,
            precision_rounding=uom.rounding or 0.01,
        ) >= 0

    def action_sn_close_business(self):
        """Stop purchasing the quantity left on the selected lines.

        The lines leave the purchasing pool the way they do in the vendor
        system this module follows: the quantity already ordered keeps being
        received and billed, only the quantity left to purchase is dropped.
        """
        closable = self.filtered(
            lambda line: not line.sn_business_closed
            and not line.cancelled
            and line.request_state in ('approved', 'in_progress')
        )
        if not closable:
            raise UserError(
                _('Only open lines of an approved or in-progress request can be business closed.')
            )
        fully_received = closable.filtered(
            lambda line: line.product_qty and line.qty_done >= line.product_qty
        )
        if fully_received:
            raise UserError(_('Lines already fully received cannot be business closed.'))
        for line in closable:
            line.write({
                'sn_business_closed': True,
                'sn_business_close_date': fields.Date.context_today(line),
                'sn_business_close_user_id': line.env.user.id,
                'sn_business_close_qty': line.approved_pending_qty,
            })
        return True

    def action_sn_reopen_business(self):
        """Put the selected lines back into the purchasing pool."""
        reopened = self.filtered('sn_business_closed')
        if not reopened:
            raise UserError(_('The selected lines are not business closed.'))
        reopened.write({
            'sn_business_closed': False,
            'sn_business_close_date': False,
            'sn_business_close_user_id': False,
            'sn_business_close_qty': 0.0,
        })
        return True

    def action_open_request(self):
        """Open the purchase request of the line.

        The purchase detail reports (Purchase Request Lines, Summary Details)
        list the request lines one line per material: clicking a line opens the
        request it belongs to, which is the document the merged cells of the
        report print once and the line itself is maintained on.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'purchase.request',
            'res_id': self.request_id.id,
            'view_mode': 'form',
        }

    def _calc_new_qty(self, request_line, po_line=None, new_pr_line=False):
        quantity = super()._calc_new_qty(
            request_line,
            po_line=po_line,
            new_pr_line=new_pr_line,
        )
        if not po_line:
            return quantity
        purchase_uom = po_line.product_uom_id or request_line.product_id.uom_id
        supplier_min_qty = self._get_supplier_min_qty(
            po_line.product_id,
            po_line.order_id.partner_id,
        ) if not po_line.order_id.dest_address_id else 0.0
        if new_pr_line:
            # The wizard already carries the quantity left to buy (the approved
            # pending quantity of the request line). Replacing it with the full
            # approved quantity would order the already purchased quantity again
            # (PR00049, line 114: 109011 ordered, 390989 left).
            initial_quantity = po_line.product_uom_id._compute_quantity(
                po_line.product_qty, purchase_uom
            )
            return max(initial_quantity, supplier_min_qty)
        approved_quantity = 0.0
        for line in po_line.purchase_request_lines.exists():
            quantities = line._get_ordered_quantities()
            ordered_elsewhere = sum(
                line_quantity
                for (line_id, purchase_line_id), line_quantity in quantities.items()
                if line_id == line.id and purchase_line_id != po_line.id
            )
            remaining = max(line.approved_qty - ordered_elsewhere, 0.0)
            approved_quantity += line.product_uom_id._compute_quantity(
                remaining, purchase_uom
            )
        return max(approved_quantity, supplier_min_qty)


class PurchaseRequestLineMakePurchaseOrder(models.TransientModel):
    _inherit = 'purchase.request.line.make.purchase.order'

    @api.model
    def _sn_open_lines(self, request_line_ids):
        """Request lines the wizard may purchase, business closed ones left out.

        The module brings every selected line into the wizard without checking
        whether the line can still be ordered. A business closed line must not
        be ordered again: it is dropped from the selection here, before the
        module validates and prepares the items.
        """
        lines = self.env['purchase.request.line'].browse(request_line_ids)
        open_lines = lines.filtered(lambda line: not line.sn_business_closed)
        if lines and not open_lines:
            raise UserError(
                _('The selected purchase request lines are business closed and cannot be purchased.')
            )
        return open_lines

    @api.model
    def get_items(self, request_line_ids):
        return super().get_items(self._sn_open_lines(request_line_ids).ids)

    @api.model
    def _check_valid_request_line(self, request_line_ids):
        closed = self.env['purchase.request.line'].browse(
            request_line_ids
        ).filtered('sn_business_closed')
        if closed:
            raise UserError(
                _(
                    'Purchase request line %(line)s is business closed and cannot be purchased.',
                    line=closed[0].product_id.display_name or closed[0].name,
                )
            )
        return super()._check_valid_request_line(request_line_ids)

    @api.model
    def _prepare_item(self, line):
        item = super()._prepare_item(line)
        item['product_qty'] = 0.0 if line.sn_business_closed else line.approved_pending_qty
        return item

    @api.model
    def _prepare_purchase_order_line(self, po, item):
        vals = super()._prepare_purchase_order_line(po, item)
        product = item.product_id
        official_vals = self.env['purchase.order.line']._prepare_purchase_order_line(
            product,
            vals['product_qty'],
            product.uom_id,
            po.company_id,
            po.partner_id,
            po,
        )
        vals.update({
            'price_unit': official_vals['price_unit'],
            'tax_ids': official_vals['tax_ids'],
            'discount': official_vals['discount'],
        })
        # The demand snapshot of the request line follows the quantity to the
        # purchase order: purchasing chases the vendor with the sale order,
        # contract and customer of the request, not with the request number.
        line = item.line_id
        vals.update({
            'orderpoint_id': line.orderpoint_id.id,
            'sn_sale_order_ids': [Command.set(line.sn_sale_order_ids.ids)],
            'sn_mo_ids': [Command.set(line.sn_mo_ids.ids)],
            'sn_source_contracts': line.sn_source_contracts,
            'sn_source_customers': line.sn_source_customers,
            'sn_source_supply_numbers': line.sn_source_supply_numbers,
            'sn_source_asset_numbers': line.sn_source_asset_numbers,
            'sn_required_date': line.sn_required_date,
        })
        return vals


class PurchaseRequest(models.Model):
    """Code a request the way the coding rules of the project do.

    The coding rule engine resets its counter on the period its sequence
    segment asks for, which the plain sequence of the module cannot do: the
    requests are numbered per month (PR-2026-10-0001). The sequence stays the
    fallback for a database where no rule is configured for the model.
    """

    _inherit = 'purchase.request'

    def _sn_is_system_actor(self):
        return self.env.is_superuser() or self.env.uid == SUPERUSER_ID

    def _sn_can_manage_state(self):
        return self._sn_is_system_actor() or self.env.user.has_group(
            'purchase_request.group_purchase_request_manager')

    @api.model
    def _get_organizational_approver(self, requested_by, company=None):
        """Return the configured approver when the company sets one.

        The setting fixes the approver of every purchase request of the company;
        otherwise the official manager hierarchy decides. The requester is never
        returned as approver.
        """
        company = company or self.env.company
        approver = company.sn_purchase_request_approver_id
        if approver and approver != requested_by:
            return approver
        fallback = super()._get_organizational_approver(requested_by, company)
        if fallback and fallback != requested_by:
            return fallback
        return self.env['res.users']

    @api.model
    def _sn_validate_approver(self, requested_by_id, assigned_to_id, creator_id=None):
        """Refuse an approver that is the requester or the creator."""
        if not assigned_to_id or self.env.is_superuser() or self.env.uid == SUPERUSER_ID:
            return
        creator_id = creator_id or self.env.uid
        if assigned_to_id == requested_by_id:
            raise UserError(_(
                "The approver cannot be the requester of the purchase request."))
        if assigned_to_id == creator_id:
            raise UserError(_(
                "The approver cannot be the creator of the purchase request."))

    @api.constrains('requested_by', 'assigned_to')
    def _check_sn_approver_not_self(self):
        for request in self:
            self._sn_validate_approver(
                request.requested_by.id,
                request.assigned_to.id if request.assigned_to else False,
                request.create_uid.id,
            )

    @api.model_create_multi
    def create(self, vals_list):
        """Give every new request the configured approver when none is named.

        Requests created by code (replenishment, planning) do not go through the
        form default, so the configured approver is filled here as well. The
        requester and the creator are never assigned as their own approver.
        """
        for vals in vals_list:
            requested_by_id = vals.get('requested_by') or self.env.uid
            requested_by = self.env['res.users'].browse(requested_by_id)
            company = self.env['res.company'].browse(
                vals.get('company_id') or self.env.company.id)
            if not vals.get('assigned_to'):
                approver = self._get_organizational_approver(requested_by, company)
                if approver and approver.id == self.env.uid:
                    fallback = super()._get_organizational_approver(
                        requested_by, company)
                    approver = fallback if fallback and fallback.id != self.env.uid \
                        else self.env['res.users']
                if approver:
                    vals['assigned_to'] = approver.id
            self._sn_validate_approver(
                requested_by_id, vals.get('assigned_to'), self.env.uid)
        return super().create(vals_list)

    def _check_approval_user(self):
        if self._sn_is_system_actor():
            return
        for request in self:
            if self.env.uid in (request.requested_by.id, request.create_uid.id):
                raise UserError(_(
                    "The creator or requester of Purchase Request %(name)s cannot "
                    "approve or reject it.",
                    name=request.name,
                ))
            if not request.assigned_to:
                raise UserError(_(
                    "No approver is configured for Purchase Request %(name)s. "
                    "Set the requester's manager and link that manager to a user.",
                    name=request.name,
                ))
            if request.assigned_to != self.env.user:
                raise UserError(_(
                    "Only the assigned approver can approve or reject Purchase "
                    "Request %(name)s.",
                    name=request.name,
                ))

    def write(self, vals):
        if 'state' in vals:
            target = vals['state']
            if target in ('approved', 'rejected'):
                self._check_approval_user()
            elif target == 'in_progress':
                if not (
                    self._sn_can_manage_state()
                    or self.env.user.has_group('purchase.group_purchase_user')
                ):
                    raise UserError(_(
                        "Only a purchase user or Purchase Request Manager can start "
                        "a purchase request."))
            elif target == 'done':
                if not self._sn_can_manage_state():
                    raise UserError(_(
                        "Only a Purchase Request Manager can complete a purchase request."))
            elif target == 'draft':
                if not self._sn_can_manage_state():
                    raise UserError(_(
                        "Only a Purchase Request Manager can reopen a purchase request."))
        if any(field in vals for field in ('assigned_to', 'requested_by')):
            for request in self:
                if (
                    'assigned_to' in vals
                    and request.state != 'draft'
                    and not self._sn_can_manage_state()
                    and vals.get('assigned_to') != (
                        request.assigned_to.id if request.assigned_to else False)
                ):
                    raise UserError(_(
                        "Only a Purchase Request Manager can change the approver "
                        "after the request is submitted."))
                self._sn_validate_approver(
                    vals.get('requested_by', request.requested_by.id),
                    vals.get('assigned_to', request.assigned_to.id
                             if request.assigned_to else False),
                    request.create_uid.id,
                )
        return super().write(vals)

    def button_to_approve(self):
        for request in self:
            self._sn_validate_approver(
                request.requested_by.id,
                request.assigned_to.id if request.assigned_to else False,
                request.create_uid.id,
            )
        return super().button_to_approve()

    def button_draft(self):
        if not self._sn_can_manage_state():
            raise UserError(_(
                "Only a Purchase Request Manager can reopen a purchase request."))
        return super().button_draft()

    def button_in_progress(self):
        if not (
            self._sn_can_manage_state()
            or self.env.user.has_group('purchase.group_purchase_user')
        ):
            raise UserError(_(
                "Only a purchase user or Purchase Request Manager can start a purchase request."))
        return super().button_in_progress()

    def button_done(self):
        if not self._sn_can_manage_state():
            raise UserError(_(
                "Only a Purchase Request Manager can complete a purchase request."))
        return super().button_done()

    def check_auto_reject(self):
        """Reject a request whose lines are all cancelled, as the system."""
        for request in self:
            if not request.line_ids.filtered(lambda line: line.cancelled is False):
                request.sudo().write({"state": "rejected"})

    @api.model
    def _get_default_name(self):
        proxy = self.new({})
        rule = self.env['sn.code.rule'].sudo()._find_rule(proxy)
        if rule:
            return rule.render(proxy)
        return self.env['ir.sequence'].sudo().next_by_code('purchase.request')

    def _auto_set_done(self):
        """Complete the request once every line is served.

        The module compares the received quantity with the requested one, which
        a business closed line never reaches: the quantity left to purchase is
        not ordered anymore. Such a line is served as soon as the quantity
        ordered for it is received, so the closing does not keep the request
        open forever.
        """
        for request in self.filtered(
            lambda rec: rec.state in ('approved', 'in_progress')
        ):
            active_lines = request.line_ids.filtered(lambda line: not line.cancelled)
            if active_lines and all(
                line._sn_is_purchase_complete() for line in active_lines
            ):
                request.sudo().button_done()


class PurchaseRequestAllocation(models.Model):
    """Material code and name columns of the allocation list."""

    _inherit = 'purchase.request.allocation'

    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )


class PurchaseRequestLineMakePurchaseOrderItem(models.TransientModel):
    """Material code and name columns of the request-to-order wizard."""

    _inherit = 'purchase.request.line.make.purchase.order.item'

    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
