# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesSubconBackflush(models.Model):
    _name = 'mes.subcon.backflush'
    _description = 'Subcontract BOM Loss Backflush & Excess Write-Off'
    _inherit = ['mail.thread']
    _order = 'backflush_date desc, id desc'
    _rec_name = 'code'
    _check_company_auto = True

    _code_uniq = models.UniqueIndex('(code)')

    code = fields.Char(
        string='Backflush No.',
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
    picking_id = fields.Many2one(
        'stock.picking',
        string='Receipt Transfer',
        check_company=True,
        index='btree_not_null',
    )
    purchase_id = fields.Many2one(
        'purchase.order',
        string='Purchase Order',
        check_company=True,
        index='btree_not_null',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Subcontracted Product',
        required=True,
        check_company=True,
        index=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    bom_id = fields.Many2one(
        'mrp.bom',
        string='Subcontract BOM',
        required=True,
        check_company=True,
    )
    received_qty = fields.Float(
        string='Received Qty',
        required=True,
        default=1.0,
        digits='Product Unit',
        tracking=True,
    )
    good_qty = fields.Float(
        string='Good Qty',
        default=0.0,
        digits='Product Unit',
    )
    ng_qty = fields.Float(
        string='NG Qty',
        default=0.0,
        digits='Product Unit',
    )
    backflush_date = fields.Date(
        string='Backflush Date',
        required=True,
        default=fields.Date.context_today,
        index=True,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('computed', 'Calculated'),
            ('done', 'Backflushed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        index=True,
        tracking=True,
    )
    line_ids = fields.One2many(
        'mes.subcon.backflush.line',
        'backflush_id',
        string='Component Loss Lines',
    )
    has_excess_loss = fields.Boolean(
        string='Excess Loss Warning',
        compute='_compute_totals',
        store=True,
        index=True,
    )
    total_excess_cost = fields.Float(
        string='Total Excess Deduction',
        compute='_compute_totals',
        store=True,
        digits='Product Price',
    )
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )

    @api.constrains('received_qty', 'good_qty', 'ng_qty')
    def _check_quantities(self):
        for rec in self:
            if rec.received_qty <= 0:
                raise ValidationError(_('Received quantity must be positive.'))
            if rec.good_qty < 0 or rec.ng_qty < 0:
                raise ValidationError(_('Good and NG quantities cannot be negative.'))

    @api.depends('line_ids.is_excess_loss', 'line_ids.excess_deduction_amount')
    def _compute_totals(self):
        for rec in self:
            rec.has_excess_loss = any(line.is_excess_loss for line in rec.line_ids)
            rec.total_excess_cost = sum(rec.line_ids.mapped('excess_deduction_amount'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == _('New'):
                vals['code'] = self.env['ir.sequence'].next_by_code('mes.subcon.backflush') or _('New')
            if vals.get('received_qty') and not vals.get('good_qty') and not vals.get('ng_qty'):
                vals['good_qty'] = vals['received_qty']
        return super().create(vals_list)

    def _resolve_loss_rate(self, bom_line):
        """Resolve allowed loss rate (%): BOM line > BOM header > Partner > default 0.3%."""
        self.ensure_one()
        if bom_line.mes_subcon_loss_rate > 0:
            return bom_line.mes_subcon_loss_rate
        if self.bom_id.mes_subcon_loss_rate >= 0:
            return self.bom_id.mes_subcon_loss_rate
        if self.partner_id.mes_subcon_loss_rate >= 0:
            return self.partner_id.mes_subcon_loss_rate
        return 0.3

    def action_compute_lines(self):
        """Explode BOM lines, compute theoretical usage & allowed loss, and link FIFO reels."""
        for rec in self:
            if rec.state == 'done':
                raise UserError(_('Backflush %s is already completed.', rec.code))
            if not rec.bom_id or not rec.bom_id.bom_line_ids:
                raise UserError(_('Subcontract BOM %s has no component lines.', rec.bom_id.display_name))

            rec.line_ids.unlink()
            bom_base_qty = rec.bom_id.product_qty or 1.0
            line_vals = []
            for bom_line in rec.bom_id.bom_line_ids:
                qty_per_unit = bom_line.product_qty / bom_base_qty
                theoretical = rec.received_qty * qty_per_unit
                loss_rate = rec._resolve_loss_rate(bom_line)
                allowed_loss = theoretical * (loss_rate / 100.0)
                standard_consume = theoretical + allowed_loss

                # Find oldest active reel for this partner + component as default link
                reel = self.env['mes.subcon.reel'].search(
                    [
                        ('partner_id', '=', rec.partner_id.id),
                        ('product_id', '=', bom_line.product_id.id),
                        ('company_id', '=', rec.company_id.id),
                        ('qty_balance', '>', 0),
                    ],
                    order='issue_date asc, id asc',
                    limit=1,
                )
                unit_price = reel.unit_price if reel and reel.unit_price else bom_line.product_id.standard_price
                line_vals.append({
                    'backflush_id': rec.id,
                    'product_id': bom_line.product_id.id,
                    'bom_qty_per_unit': qty_per_unit,
                    'theoretical_qty': theoretical,
                    'allowed_loss_rate': loss_rate,
                    'allowed_loss_qty': allowed_loss,
                    'actual_consumed_qty': standard_consume,
                    'unit_price': unit_price,
                    'reel_id': reel.id if reel else False,
                })

            if line_vals:
                self.env['mes.subcon.backflush.line'].create(line_vals)
            rec.state = 'computed'
        return True

    def action_execute_backflush(self):
        """Execute one-click BOM loss backflush and excess loss write-off onto subcontractor reels."""
        for rec in self:
            if rec.state == 'done':
                raise UserError(_('Backflush %s is already completed.', rec.code))
            if rec.state == 'cancelled':
                raise UserError(_('Cannot execute a cancelled backflush (%s).', rec.code))
            if not rec.line_ids:
                rec.action_compute_lines()

            for line in rec.line_ids:
                rec._allocate_line_to_reels(line)

            rec.state = 'done'
            if rec.has_excess_loss:
                excess_lines = rec.line_ids.filtered('is_excess_loss')
                summary = ', '.join(
                    f"{l.product_id.display_name}: +{l.excess_loss_qty:.4f}"
                    for l in excess_lines
                )
                rec.message_post(
                    body=_(
                        'Backflush completed with EXCESS LOSS warning: %(summary)s (Deduction: %(cost).2f).',
                        summary=summary,
                        cost=rec.total_excess_cost,
                    )
                )
            else:
                rec.message_post(body=_('Backflush completed within standard allowed loss.'))
        return True

    def _allocate_line_to_reels(self, line):
        """Deduct theoretical consumption and actual loss FIFO across subcontractor reels."""
        self.ensure_one()
        rem_theoretical = line.theoretical_qty
        rem_allowed = line.allowed_loss_qty
        rem_actual_loss = line.actual_loss_qty

        reels = self.env['mes.subcon.reel']
        if line.reel_id:
            reels |= line.reel_id
        other_reels = self.env['mes.subcon.reel'].search(
            [
                ('partner_id', '=', self.partner_id.id),
                ('product_id', '=', line.product_id.id),
                ('company_id', '=', self.company_id.id),
                ('qty_balance', '>', 0),
                ('id', 'not in', reels.ids),
            ],
            order='issue_date asc, id asc',
        )
        reels |= other_reels

        if not reels:
            return

        for idx, reel in enumerate(reels):
            is_last = idx == len(reels) - 1
            avail = reel.qty_balance
            if avail <= 0 and not is_last:
                continue

            # Allocate theoretical usage first, then actual loss
            if is_last:
                alloc_theo = rem_theoretical
                alloc_allowed = rem_allowed
                alloc_loss = rem_actual_loss
            else:
                alloc_theo = min(avail, rem_theoretical)
                avail_after_theo = max(0.0, avail - alloc_theo)
                alloc_loss = min(avail_after_theo, rem_actual_loss)
                alloc_allowed = min(rem_allowed, alloc_loss) if rem_actual_loss > 0 else 0.0

            reel.write({
                'qty_theoretical_used': reel.qty_theoretical_used + alloc_theo,
                'qty_allowed_loss': reel.qty_allowed_loss + alloc_allowed,
                'qty_actual_loss': reel.qty_actual_loss + alloc_loss,
            })
            reel._refresh_state()

            rem_theoretical -= alloc_theo
            rem_allowed -= alloc_allowed
            rem_actual_loss -= alloc_loss
            if rem_theoretical <= 1e-6 and rem_actual_loss <= 1e-6:
                break

    def action_cancel(self):
        for rec in self:
            if rec.state == 'done':
                raise UserError(_('Cannot cancel a completed backflush (%s).', rec.code))
            rec.state = 'cancelled'
        return True


class MesSubconBackflushLine(models.Model):
    _name = 'mes.subcon.backflush.line'
    _description = 'Subcontract Loss Backflush Line'
    _order = 'id'

    backflush_id = fields.Many2one(
        'mes.subcon.backflush',
        string='Backflush Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Component',
        required=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    reel_id = fields.Many2one(
        'mes.subcon.reel',
        string='Primary Reel',
    )
    bom_qty_per_unit = fields.Float(
        string='BOM Qty / Unit',
        digits='Product Unit',
    )
    theoretical_qty = fields.Float(
        string='Theoretical Qty',
        digits='Product Unit',
    )
    allowed_loss_rate = fields.Float(
        string='Allowed Loss (%)',
        default=0.3,
    )
    allowed_loss_qty = fields.Float(
        string='Allowed Loss Qty',
        digits='Product Unit',
    )
    standard_consume_qty = fields.Float(
        string='Standard Consume Qty',
        compute='_compute_loss_metrics',
        store=True,
        digits='Product Unit',
    )
    actual_consumed_qty = fields.Float(
        string='Actual Consumed Qty',
        digits='Product Unit',
    )
    actual_loss_qty = fields.Float(
        string='Actual Loss Qty',
        compute='_compute_loss_metrics',
        store=True,
        digits='Product Unit',
    )
    excess_loss_qty = fields.Float(
        string='Excess Loss Qty',
        compute='_compute_loss_metrics',
        store=True,
        digits='Product Unit',
    )
    is_excess_loss = fields.Boolean(
        string='Excess Loss',
        compute='_compute_loss_metrics',
        store=True,
    )
    unit_price = fields.Float(
        string='Unit Cost',
        digits='Product Price',
    )
    excess_deduction_amount = fields.Float(
        string='Excess Deduction',
        compute='_compute_loss_metrics',
        store=True,
        digits='Product Price',
    )

    @api.depends('theoretical_qty', 'allowed_loss_qty', 'actual_consumed_qty', 'unit_price')
    def _compute_loss_metrics(self):
        for line in self:
            line.standard_consume_qty = line.theoretical_qty + line.allowed_loss_qty
            actual_loss = max(0.0, line.actual_consumed_qty - line.theoretical_qty)
            excess_loss = max(0.0, actual_loss - line.allowed_loss_qty)
            line.actual_loss_qty = actual_loss
            line.excess_loss_qty = excess_loss
            line.is_excess_loss = excess_loss > 1e-6
            line.excess_deduction_amount = excess_loss * line.unit_price
