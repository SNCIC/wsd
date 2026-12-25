from odoo import api, fields, models, _
from odoo.exceptions import UserError

# Item rows of the purchase receipt sheet. One band of the three-part form
# carries five materials; a longer receipt continues on the next part, the same
# way the inspection request of the quality module does.
SN_GOODS_RECEIPT_ROWS = 5


class StockPicking(models.Model):
    """Data of the dot-matrix purchase receipt sheet."""

    _name = 'stock.picking'
    _inherit = ['stock.picking', 'sn.prn.mixin']

    sn_prn_goods_receipt = fields.Boolean(
        string='Purchase Receipt Sheet',
        compute='_compute_sn_prn_goods_receipt',
        store=True,
        help='The transfer is a purchase receipt: it is printed on the '
             'purchase receipt sheet.',
    )
    sn_prn_validated_by_id = fields.Many2one(
        'res.users',
        string='Validated By',
        copy=False,
        readonly=True,
        help='User who validated the transfer.',
    )
    sn_prn_vendor_return = fields.Boolean(
        string='Vendor Return',
        compute='_compute_sn_prn_vendor_return',
        store=True,
        help='The transfer sends goods back to a vendor: it is printed on the '
             'purchase return sheet.',
    )

    @api.depends('picking_type_id.code', 'move_ids.purchase_line_id')
    def _compute_sn_prn_goods_receipt(self):
        for picking in self:
            picking.sn_prn_goods_receipt = picking._sn_is_goods_receipt_prn()

    @api.depends('picking_type_id', 'location_dest_id')
    def _compute_sn_prn_vendor_return(self):
        for picking in self:
            picking.sn_prn_vendor_return = bool(
                picking.picking_type_id.code == 'outgoing'
                and picking.location_dest_id.usage == 'supplier')

    def _action_done(self):
        result = super()._action_done()
        done = self.filtered(lambda picking: picking.state == 'done')
        if done:
            done.write({'sn_prn_validated_by_id': self.env.user.id})
        return result

    def _sn_is_goods_receipt_prn(self):
        """Whether the transfer is a purchase receipt of the paper form."""
        self.ensure_one()
        return (self.picking_type_id.code == 'incoming'
                and any(self.move_ids.mapped('purchase_line_id')))

    def _sn_get_goods_receipt_prn_moves(self):
        """Moves reported on the sheet, in the order of the paper form."""
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state != 'cancel' and move.product_id
        ).sorted(lambda move: (move.sequence, move.id))

    def _sn_get_goods_receipt_prn_lines(self):
        """Rows of the item table, one per received material."""
        self.ensure_one()
        rows = []
        for index, move in enumerate(self._sn_get_goods_receipt_prn_moves(),
                                     start=1):
            quantity = move.quantity or move.product_uom_qty
            price_incl, tax_rate = self._sn_get_goods_receipt_price(
                move.purchase_line_id)
            note = self._sn_prn_move_note(move)
            if index == 1 and self.sn_prn_note:
                note = self.sn_prn_note
            rows.append({
                'sequence': index,
                'product_code': move.product_id.default_code or '',
                'product_name': move.product_id.name or '',
                'material_specification':
                    move.product_id.material_specification or '',
                'uom': move.product_uom.name or '',
                'quantity': self._sn_prn_number(quantity),
                'unit_price': self._sn_prn_number(price_incl, 4),
                'tax_rate': tax_rate,
                'amount': self._sn_prn_number(price_incl * quantity, 2),
                'warehouse': self._sn_prn_move_warehouse(move),
                'note': note,
            })
        return rows

    @api.model
    def _sn_prn_move_note(self, move):
        """Remark of a line: the description of the move when someone wrote
        one. The default description repeats the product, which the code and
        name columns already print, so it is left out."""
        note = (move.description_picking or '').strip()
        product = move.product_id
        if not note or note in (product.display_name, product.name,
                                product.description_pickingin,
                                product.description_picking):
            return ''
        return note

    def _sn_get_goods_receipt_prn_number(self):
        """Number of the sheet: the purchase receipt (storage step) number as
        Kingdee knows it, not the number of the receiving step."""
        self.ensure_one()
        storage = self._sn_get_goods_receipt_prn_storage_pickings()
        numbers = [(getattr(picking, 'kingdee_number', False)
                    or picking.name or '').strip() for picking in storage]
        return ', '.join(number for number in numbers if number) or (
            getattr(self, 'kingdee_number', False) or self.name or '')

    def _sn_prn_move_warehouse(self, move):
        """Warehouse printed on the line of a move: its owning warehouse when
        the stock sheets module defines one (putaway and location setting),
        else the warehouse of the operation type."""
        if hasattr(move, '_sn_print_warehouse_name'):
            name = move._sn_print_warehouse_name()
            if name:
                return name
        return (self.picking_type_id.warehouse_id.name
                or move.location_dest_id.display_name or '')

    def _sn_get_goods_receipt_prn_pages(self):
        """Split the item rows into the parts of the continuous form."""
        self.ensure_one()
        rows = self._sn_get_goods_receipt_prn_lines()
        start = range(0, max(len(rows), 1), SN_GOODS_RECEIPT_ROWS)
        return [rows[index:index + SN_GOODS_RECEIPT_ROWS] for index in start]

    def _sn_get_goods_receipt_prn_totals(self):
        """Quantity and tax included amount of the whole receipt."""
        self.ensure_one()
        quantity = 0.0
        amount = 0.0
        for move in self._sn_get_goods_receipt_prn_moves():
            line_quantity = move.quantity or move.product_uom_qty
            price_incl, _rate = self._sn_get_goods_receipt_price(
                move.purchase_line_id)
            quantity += line_quantity
            amount += price_incl * line_quantity
        return {
            'quantity': self._sn_prn_number(quantity, 2),
            'amount': self._sn_prn_number(amount, 2),
        }

    @api.model
    def _sn_get_goods_receipt_price(self, line):
        """Tax included unit price of a purchase line and its tax rate.

        The sheet is a receipt of the receiving warehouse: the amount column is
        the value booked on the stock, tax included, so the price is the tax
        included price of the purchase line.
        """
        if not line:
            return 0.0, ''
        price = line.price_unit
        taxes = line.tax_ids
        price_incl = price
        if taxes:
            currency = line.order_id.currency_id or line.currency_id
            computed = taxes.compute_all(
                price, currency, 1.0, product=line.product_id,
                partner=line.order_id.partner_id)
            price_incl = computed['total_included']
        rate = sum(tax.amount for tax in taxes
                   if tax.amount_type == 'percent')
        return price_incl, self._sn_prn_number(rate) if rate else ''

    def _sn_get_goods_receipt_prn_storage_pickings(self):
        """Final storage pickings linked downstream to this receipt.

        A multi-step reception chains the receipt to the quality control and
        storage transfers through the push rules. The storage transfer is the
        operation that books the goods into stock: its validator is the maker
        printed on the purchase receipt sheet.
        """
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if not warehouse:
            return self.browse()
        if warehouse.reception_steps == 'one_step':
            return self
        store_type = warehouse.store_type_id
        if not store_type:
            return self.browse()
        storage = self.env['stock.picking']
        visited = self.env['stock.picking']
        frontier = self
        while frontier:
            frontier = frontier - visited
            if not frontier:
                break
            visited |= frontier
            downstream = frontier.move_ids.move_dest_ids.picking_id
            storage |= downstream.filtered(
                lambda picking: picking.picking_type_id == store_type)
            frontier = downstream - storage
        return storage

    def _sn_get_goods_receipt_prn_prepared_by(self):
        """Validator of the storage step, or refuse an unvalidated receipt."""
        self.ensure_one()
        storage_pickings = self._sn_get_goods_receipt_prn_storage_pickings()
        if not storage_pickings:
            raise UserError(_('Warehouse receipt has not been validated.'))
        validators = self.env['res.users']
        for picking in storage_pickings:
            if picking.state != 'done' or not picking.sn_prn_validated_by_id:
                raise UserError(_('Warehouse receipt has not been validated.'))
            validators |= picking.sn_prn_validated_by_id
        return ', '.join(validators.mapped('name'))

    def _sn_get_goods_receipt_prn_approved_by(self):
        """Validator of the current receipt, printed on the approval line."""
        self.ensure_one()
        return self.sn_prn_validated_by_id.name or ''

    def action_print_goods_receipt_prn(self):
        """Download the ESC/P stream of the receipt for the print bridge."""
        if any(not picking._sn_is_goods_receipt_prn() for picking in self):
            raise UserError(_(
                'Only purchase receipts can be printed on the purchase '
                'receipt sheet.'))
        for picking in self:
            picking._sn_get_goods_receipt_prn_prepared_by()
        return self._sn_prn_action('/sn_wsd_purchase/goods_receipt/prn')
