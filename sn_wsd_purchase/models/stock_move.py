from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import float_compare


class StockMove(models.Model):
    _inherit = 'stock.move'

    sn_bill_line_ids = fields.One2many(
        comodel_name='account.move.line',
        inverse_name='sn_stock_move_id',
        string='Bill Lines',
        copy=False,
    )
    sn_invoiced_qty = fields.Float(
        string='Billed Quantity',
        compute='_compute_sn_bill_quantities',
        store=True,
        digits='Product Unit',
        help="Quantity of this receipt line already billed to the vendor.",
    )
    sn_to_bill_qty = fields.Float(
        string='Quantity to Bill',
        compute='_compute_sn_bill_quantities',
        store=True,
        digits='Product Unit',
        help="Quantity received and still waiting for a vendor bill.",
    )
    sn_bill_status = fields.Selection(
        selection=[
            ('to_bill', 'To Bill'),
            ('partial', 'Partially Billed'),
            ('billed', 'Billed'),
            ('closed', 'Billing Closed'),
        ],
        string='Billing Status',
        compute='_compute_sn_bill_status',
        store=True,
        help="Billing state of the receipt line. A line is closed by hand when "
             "no bill is expected from the vendor.",
    )
    sn_bill_names = fields.Char(
        string='Vendor Bills',
        compute='_compute_sn_bill_names',
        help="Vendor bills that consumed this receipt line.",
    )
    sn_picking_partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Vendor',
        related='picking_id.partner_id',
        store=True,
        readonly=True,
        help="Vendor of the receipt the line belongs to.",
    )
    sn_receipt_date = fields.Datetime(
        string='Receipt Validation Date',
        related='picking_id.date_done',
        store=True,
        readonly=True,
        help="Date the receipt was validated, used to bill the lines of a month.",
    )
    sn_billing_closed = fields.Boolean(
        string='Billing Closed',
        copy=False,
        help="Set when the receipt line is not billed on purpose: free samples "
             "or goods the vendor does not invoice.",
    )
    sn_billing_close_date = fields.Date(
        string='Billing Close Date',
        copy=False,
        readonly=True,
    )
    sn_billing_close_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Billing Closed by',
        copy=False,
        readonly=True,
    )

    @api.depends(
        'quantity',
        'state',
        'product_uom',
        'sn_bill_line_ids.quantity',
        'sn_bill_line_ids.product_uom_id',
        'sn_bill_line_ids.display_type',
        'sn_bill_line_ids.move_id.state',
        'sn_bill_line_ids.move_id.move_type',
    )
    def _compute_sn_bill_quantities(self):
        for move in self:
            billed = 0.0
            for line in move.sn_bill_line_ids:
                if line.display_type not in (False, 'product') or line.move_id.state == 'cancel':
                    continue
                qty = line.quantity
                if line.move_id.move_type == 'in_refund':
                    qty = -qty
                if line.product_uom_id and move.product_uom and line.product_uom_id != move.product_uom:
                    qty = line.product_uom_id._compute_quantity(
                        qty, move.product_uom, rounding_method='HALF-UP')
                billed += qty
            move.sn_invoiced_qty = billed
            remaining = move.quantity - billed if move.state == 'done' else 0.0
            move.sn_to_bill_qty = max(remaining, 0.0)

    @api.depends(
        'sn_invoiced_qty',
        'sn_to_bill_qty',
        'state',
        'sn_billing_closed',
        'purchase_line_id',
    )
    def _compute_sn_bill_status(self):
        for move in self:
            if move.sn_billing_closed:
                move.sn_bill_status = 'closed'
                continue
            if move.state != 'done' or not move.purchase_line_id:
                move.sn_bill_status = False
                continue
            rounding = move.product_uom.rounding or 0.01
            if float_compare(move.sn_invoiced_qty, 0.0, precision_rounding=rounding) <= 0:
                move.sn_bill_status = 'to_bill'
            elif float_compare(move.sn_to_bill_qty, 0.0, precision_rounding=rounding) > 0:
                move.sn_bill_status = 'partial'
            else:
                move.sn_bill_status = 'billed'

    @api.depends(
        'sn_bill_line_ids.move_id.name',
        'sn_bill_line_ids.move_id.state',
    )
    def _compute_sn_bill_names(self):
        for move in self:
            names = move.sn_bill_line_ids.move_id.filtered(
                lambda move: move.state != 'cancel').mapped('name')
            move.sn_bill_names = ', '.join(sorted({name for name in names if name}))

    def action_sn_open_bill_wizard(self):
        """Open the billing wizard on the receipt lines selected in the list."""
        moves = self.filtered(
            lambda move: move.state == 'done' and move.sn_to_bill_qty > 0)
        if not moves:
            raise UserError(_("The selected receipt lines have nothing left to bill."))
        partners = moves.picking_id.partner_id
        if len(partners) != 1:
            raise UserError(_("Select the receipt lines of a single vendor."))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Create Vendor Bill'),
            'res_model': 'sn.vendor.bill.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_partner_id': partners.id,
                'default_picking_ids': [(6, 0, moves.picking_id.ids)],
                'default_date_mode': 'custom',
                'default_include_open_from_previous_periods': False,
            },
        }

    def action_sn_close_billing(self):
        """Stop billing the selected receipt lines without billing them.

        The line leaves the billing pool the same way it does in the vendor
        system this module follows: the quantity stays received, only the
        billing is closed.
        """
        moves = self.filtered(lambda move: move.state == 'done' and not move.sn_billing_closed)
        if not moves:
            raise UserError(_("Only done receipt lines can be closed for billing."))
        moves.write({
            'sn_billing_closed': True,
            'sn_billing_close_date': fields.Date.context_today(self),
            'sn_billing_close_user_id': self.env.user.id,
        })
        return True

    def action_sn_reopen_billing(self):
        moves = self.filtered('sn_billing_closed')
        moves.write({
            'sn_billing_closed': False,
            'sn_billing_close_date': False,
            'sn_billing_close_user_id': False,
        })
        return True

    def action_sn_view_bills(self):
        bills = self.sn_bill_line_ids.move_id
        action = {
            'type': 'ir.actions.act_window',
            'name': _('Vendor Bills'),
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', bills.ids)],
        }
        if len(bills) == 1:
            action.update({'view_mode': 'form', 'res_id': bills.id})
        return action

    def _sn_get_origin_purchase_lines(self):
        """Purchase order lines whose reception chain owns these moves."""
        lines = self.env['purchase.order.line']
        pending = set(self.ids)
        seen = set()
        while pending:
            moves = self.env['stock.move'].browse(list(pending))
            pending.clear()
            for move in moves:
                if move.id in seen:
                    continue
                seen.add(move.id)
                lines |= move.purchase_line_id
                parents = (
                    move.move_orig_ids | move.origin_returned_move_id)
                pending.update(set(parents.ids) - seen)
        return lines

    def _sn_refresh_reception_tracking(self, lines=None):
        """Recompute the quantities derived from the reception chain."""
        lines = lines or self._sn_get_origin_purchase_lines()
        if not lines:
            return
        # These compute methods are called explicitly, outside the ORM
        # protected compute flow: assigning a computed field then goes through
        # write/check_access. A receipt validator such as the purchase request
        # / material control staff has no purchase or accounting access, so
        # compute as superuser and refresh the caller's cache from the
        # persisted values. sudo() keeps the validating user's uid, so chatter
        # messages remain authored by that user.
        tracked = lines.sudo()
        tracked.invalidate_recordset([
            'qty_received', 'qc_qty', 'stocked_qty',
            'qty_invoiced', 'qty_to_invoice',
        ])
        tracked._compute_qty_received()
        tracked._compute_qty_invoiced()
        tracked._compute_reception_step_quantities()
        tracked.flush_recordset([
            'qty_received', 'qty_invoiced', 'qty_to_invoice',
        ])
        lines.invalidate_recordset([
            'qty_received', 'qc_qty', 'stocked_qty',
            'qty_invoiced', 'qty_to_invoice',
        ])
        orders = tracked.order_id
        orders.invalidate_recordset(['sn_missing_receipt'])
        orders._compute_sn_missing_receipt()
        request_lines = tracked.purchase_request_lines
        if 'purchase_request_allocation_ids' in lines._fields:
            request_lines |= tracked.mapped(
                'purchase_request_allocation_ids.purchase_request_line_id')
        if request_lines:
            request_lines.invalidate_recordset([
                'qty_done',
                'qty_in_progress',
                'receipt_status',
                'qc_qty',
                'stocked_qty',
                'purchase_state',
                'qty_to_buy',
                'pending_qty_to_receive',
            ])
            request_lines._compute_qty()
            request_lines._compute_reception_step_quantities()
            request_lines._compute_receipt_status()
            request_lines._compute_purchase_state()
            request_lines._compute_qty_to_buy()
            request_lines.mapped('request_id')._auto_set_done()

    def _action_done(self, cancel_backorder=False):
        lines = self._sn_get_origin_purchase_lines()
        result = super()._action_done(cancel_backorder=cancel_backorder)
        if lines:
            self._sn_refresh_reception_tracking(lines)
        return result

    def _action_cancel(self):
        lines = self._sn_get_origin_purchase_lines()
        result = super()._action_cancel()
        if lines:
            self._sn_refresh_reception_tracking(lines)
        return result
