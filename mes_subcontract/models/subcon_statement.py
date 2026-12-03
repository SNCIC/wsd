# Part of Odoo. See LICENSE file for full copyright and licensing details.

from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesSubconStatement(models.Model):
    _name = 'mes.subcon.statement'
    _description = 'Subcontracting Monthly Reconciliation Statement'
    _inherit = ['mail.thread']
    _order = 'date_to desc, id desc'
    _rec_name = 'code'
    _check_company_auto = True

    _code_uniq = models.UniqueIndex('(code)')

    code = fields.Char(
        string='Statement No.',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Subcontractor',
        required=True,
        index=True,
        tracking=True,
    )
    date_from = fields.Date(string='Period Start', required=True, index=True)
    date_to = fields.Date(string='Period End', required=True, index=True)
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('settled', 'Settled'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        index=True,
        tracking=True,
    )
    line_ids = fields.One2many(
        'mes.subcon.statement.line',
        'statement_id',
        string='Statement Lines',
    )
    reel_ids = fields.Many2many(
        'mes.subcon.reel',
        'mes_subcon_statement_reel_rel',
        'statement_id',
        'reel_id',
        string='Included Reels',
    )
    backflush_ids = fields.Many2many(
        'mes.subcon.backflush',
        'mes_subcon_statement_backflush_rel',
        'statement_id',
        'backflush_id',
        string='Included Backflushes',
    )
    purchase_ids = fields.Many2many(
        'purchase.order',
        'mes_subcon_statement_purchase_rel',
        'statement_id',
        'purchase_id',
        string='Included Purchase Orders',
    )

    total_issued_qty = fields.Float(
        string='Total Issued Qty',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_received_good_qty = fields.Float(
        string='Total Received Good Qty',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_received_ng_qty = fields.Float(
        string='Total Received NG Qty',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_theoretical_qty = fields.Float(
        string='Total Theoretical Consumed',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_allowed_loss_qty = fields.Float(
        string='Total Allowed Loss',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_actual_loss_qty = fields.Float(
        string='Total Actual Loss',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_excess_loss_qty = fields.Float(
        string='Total Excess Loss',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    total_balance_qty = fields.Float(
        string='Total Closing Balance',
        compute='_compute_totals',
        store=True,
        digits='Product Unit',
    )
    processing_fee_amount = fields.Monetary(
        string='Processing Fee Total',
        currency_field='currency_id',
        compute='_compute_totals',
        store=True,
    )
    excess_deduction_amount = fields.Monetary(
        string='Excess Loss Deduction',
        currency_field='currency_id',
        compute='_compute_totals',
        store=True,
    )
    net_payable_amount = fields.Monetary(
        string='Net Payable Amount',
        currency_field='currency_id',
        compute='_compute_totals',
        store=True,
        tracking=True,
    )
    confirmed_by = fields.Many2one('res.users', string='Confirmed By', readonly=True)
    confirmed_at = fields.Datetime(string='Confirmed At', readonly=True)
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for rec in self:
            if rec.date_from and rec.date_to and rec.date_from > rec.date_to:
                raise ValidationError(_('Period Start cannot be later than Period End.'))

    @api.depends(
        'line_ids.line_type',
        'line_ids.qty_issued',
        'line_ids.qty_good',
        'line_ids.qty_ng',
        'line_ids.qty_theoretical',
        'line_ids.qty_allowed_loss',
        'line_ids.qty_actual_loss',
        'line_ids.qty_excess_loss',
        'line_ids.qty_balance',
        'line_ids.processing_amount',
        'line_ids.deduction_amount',
    )
    def _compute_totals(self):
        for rec in self:
            comp_lines = rec.line_ids.filtered(lambda l: l.line_type == 'component')
            proc_lines = rec.line_ids.filtered(lambda l: l.line_type == 'processing')
            rec.total_issued_qty = sum(comp_lines.mapped('qty_issued'))
            rec.total_theoretical_qty = sum(comp_lines.mapped('qty_theoretical'))
            rec.total_allowed_loss_qty = sum(comp_lines.mapped('qty_allowed_loss'))
            rec.total_actual_loss_qty = sum(comp_lines.mapped('qty_actual_loss'))
            rec.total_excess_loss_qty = sum(comp_lines.mapped('qty_excess_loss'))
            rec.total_balance_qty = sum(comp_lines.mapped('qty_balance'))
            rec.total_received_good_qty = sum(proc_lines.mapped('qty_good'))
            rec.total_received_ng_qty = sum(proc_lines.mapped('qty_ng'))
            rec.processing_fee_amount = sum(rec.line_ids.mapped('processing_amount'))
            rec.excess_deduction_amount = sum(rec.line_ids.mapped('deduction_amount'))
            rec.net_payable_amount = rec.processing_fee_amount - rec.excess_deduction_amount

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == _('New'):
                vals['code'] = self.env['ir.sequence'].next_by_code('mes.subcon.statement') or _('New')
        return super().create(vals_list)

    def action_generate_lines(self):
        """Aggregate issued reels, backflush losses, received good/NG qty, and processing fees for the period."""
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Statement %s can only be regenerated in Draft state.', rec.code))

            rec.line_ids.unlink()

            reels = self.env['mes.subcon.reel'].search([
                ('partner_id', '=', rec.partner_id.id),
                ('company_id', '=', rec.company_id.id),
                ('issue_date', '>=', rec.date_from),
                ('issue_date', '<=', rec.date_to),
            ])
            backflushes = self.env['mes.subcon.backflush'].search([
                ('partner_id', '=', rec.partner_id.id),
                ('company_id', '=', rec.company_id.id),
                ('state', '=', 'done'),
                ('backflush_date', '>=', rec.date_from),
                ('backflush_date', '<=', rec.date_to),
            ])

            # Find subcontract POs linked to backflushes or confirmed in the period
            linked_pos = backflushes.mapped('purchase_id')
            period_pos = self.env['purchase.order'].search([
                ('partner_id', '=', rec.partner_id.id),
                ('company_id', '=', rec.company_id.id),
                ('state', 'in', ('purchase', 'done')),
                ('date_order', '>=', fields.Datetime.to_datetime(rec.date_from)),
                ('date_order', '<=', fields.Datetime.to_datetime(rec.date_to).replace(hour=23, minute=59, second=59)),
            ])
            subcon_pos = linked_pos | period_pos.filtered(
                lambda po: any(
                    self.env['mrp.bom']._bom_subcontract_find(
                        line.product_id, company_id=po.company_id.id, subcontractor=po.partner_id,
                    )
                    for line in po.order_line
                )
            )

            rec.write({
                'reel_ids': [fields.Command.set(reels.ids)],
                'backflush_ids': [fields.Command.set(backflushes.ids)],
                'purchase_ids': [fields.Command.set(subcon_pos.ids)],
            })

            line_vals = []

            # 1. Component summary lines (issued, theoretical, allowed/actual/excess loss, balance, deduction)
            comp_agg = defaultdict(lambda: {
                'qty_issued': 0.0,
                'qty_theoretical': 0.0,
                'qty_allowed_loss': 0.0,
                'qty_actual_loss': 0.0,
                'qty_excess_loss': 0.0,
                'qty_balance': 0.0,
                'deduction_amount': 0.0,
                'unit_price': 0.0,
            })
            for reel in reels:
                entry = comp_agg[reel.product_id]
                entry['qty_issued'] += reel.qty_issued
                entry['qty_balance'] += reel.qty_balance
                if not entry['unit_price']:
                    entry['unit_price'] = reel.unit_price or reel.product_id.standard_price

            for bf in backflushes:
                for bfl in bf.line_ids:
                    entry = comp_agg[bfl.product_id]
                    entry['qty_theoretical'] += bfl.theoretical_qty
                    entry['qty_allowed_loss'] += bfl.allowed_loss_qty
                    entry['qty_actual_loss'] += bfl.actual_loss_qty
                    entry['qty_excess_loss'] += bfl.excess_loss_qty
                    entry['deduction_amount'] += bfl.excess_deduction_amount
                    if bfl.unit_price:
                        entry['unit_price'] = bfl.unit_price

            for product, data in comp_agg.items():
                line_vals.append({
                    'statement_id': rec.id,
                    'line_type': 'component',
                    'product_id': product.id,
                    'qty_issued': data['qty_issued'],
                    'qty_theoretical': data['qty_theoretical'],
                    'qty_allowed_loss': data['qty_allowed_loss'],
                    'qty_actual_loss': data['qty_actual_loss'],
                    'qty_excess_loss': data['qty_excess_loss'],
                    'qty_balance': data['qty_balance'],
                    'unit_price': data['unit_price'],
                    'deduction_amount': data['deduction_amount'],
                })

            # 2. Processing fee & received good/NG summary lines per subcontracted finished product
            proc_agg = defaultdict(lambda: {
                'qty_good': 0.0,
                'qty_ng': 0.0,
                'unit_price': 0.0,
                'processing_amount': 0.0,
            })
            for bf in backflushes:
                entry = proc_agg[bf.product_id]
                entry['qty_good'] += bf.good_qty
                entry['qty_ng'] += bf.ng_qty

            po_price_by_product = {}
            for po in subcon_pos:
                for pol in po.order_line:
                    if not pol.product_id:
                        continue
                    po_price_by_product[pol.product_id] = pol.price_unit
                    entry = proc_agg[pol.product_id]
                    entry['unit_price'] = pol.price_unit
                    # If backflushes exist for this product, bill on good qty or received qty; otherwise PO subtotal
                    if entry['qty_good'] > 0:
                        entry['processing_amount'] = entry['qty_good'] * pol.price_unit
                    else:
                        entry['processing_amount'] += pol.price_subtotal

            for product, data in proc_agg.items():
                if not data['processing_amount'] and data['qty_good'] > 0 and product in po_price_by_product:
                    data['unit_price'] = po_price_by_product[product]
                    data['processing_amount'] = data['qty_good'] * data['unit_price']
                line_vals.append({
                    'statement_id': rec.id,
                    'line_type': 'processing',
                    'product_id': product.id,
                    'qty_good': data['qty_good'],
                    'qty_ng': data['qty_ng'],
                    'unit_price': data['unit_price'],
                    'processing_amount': data['processing_amount'],
                })

            if line_vals:
                self.env['mes.subcon.statement.line'].create(line_vals)
        return True

    def action_confirm(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Only draft statements can be confirmed (%s).', rec.code))
            if not rec.line_ids:
                raise UserError(_('Statement %s has no lines. Generate statement lines first.', rec.code))
            rec.write({
                'state': 'confirmed',
                'confirmed_by': self.env.user.id,
                'confirmed_at': now,
            })
        return True

    def action_settle(self):
        for rec in self:
            if rec.state != 'confirmed':
                raise UserError(_('Only confirmed statements can be marked settled (%s).', rec.code))
            rec.state = 'settled'
        return True

    def action_reset_draft(self):
        for rec in self:
            if rec.state == 'settled':
                raise UserError(_('Settled statement %s cannot be reset to draft.', rec.code))
            rec.state = 'draft'
        return True

    def action_cancel(self):
        for rec in self:
            if rec.state == 'settled':
                raise UserError(_('Settled statement %s cannot be cancelled.', rec.code))
            rec.state = 'cancelled'
        return True


class MesSubconStatementLine(models.Model):
    _name = 'mes.subcon.statement.line'
    _description = 'Subcontracting Reconciliation Statement Line'
    _order = 'line_type, id'

    statement_id = fields.Many2one(
        'mes.subcon.statement',
        string='Statement',
        required=True,
        ondelete='cascade',
        index=True,
    )
    line_type = fields.Selection(
        [
            ('component', 'Component Consumption & Loss'),
            ('processing', 'Processing Fee'),
        ],
        string='Line Type',
        required=True,
        default='component',
    )
    product_id = fields.Many2one('product.product', string='Product', required=True)
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    currency_id = fields.Many2one(
        related='statement_id.currency_id',
        store=True,
    )
    qty_issued = fields.Float(string='Issued Qty', digits='Product Unit')
    qty_good = fields.Float(string='Good Qty', digits='Product Unit')
    qty_ng = fields.Float(string='NG Qty', digits='Product Unit')
    qty_theoretical = fields.Float(string='Theoretical Qty', digits='Product Unit')
    qty_allowed_loss = fields.Float(string='Allowed Loss', digits='Product Unit')
    qty_actual_loss = fields.Float(string='Actual Loss', digits='Product Unit')
    qty_excess_loss = fields.Float(string='Excess Loss', digits='Product Unit')
    qty_balance = fields.Float(string='Closing Balance', digits='Product Unit')
    unit_price = fields.Float(string='Unit Price / Cost', digits='Product Price')
    processing_amount = fields.Monetary(string='Processing Fee', currency_field='currency_id')
    deduction_amount = fields.Monetary(string='Excess Deduction', currency_field='currency_id')
    net_amount = fields.Monetary(
        string='Net Amount',
        currency_field='currency_id',
        compute='_compute_net_amount',
        store=True,
    )

    @api.depends('processing_amount', 'deduction_amount')
    def _compute_net_amount(self):
        for line in self:
            line.net_amount = line.processing_amount - line.deduction_amount
