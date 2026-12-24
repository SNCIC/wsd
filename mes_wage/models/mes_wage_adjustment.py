# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

# float sums never land exactly on zero: allow a cent of slack
ZERO_TOLERANCE = 0.005


class MesWageAdjustment(models.Model):
    """Standalone person-level wage adjustment (red-flush and redistribute).

    No report, no MO: pick people and signed amounts. Two modes:
    'redistribute' is zero-sum (what is taken from one person is given to
    the others, the lines must add up to zero), 'increase' grants extra pay
    (lines cannot be negative and the total must be positive). The
    adjustment only applies to the current month — once a month rolls over
    its wages are closed and can no longer be adjusted."""

    _name = 'mes.wage.adjustment'
    _description = 'MES Wage Adjustment'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Reference', required=True, copy=False, index=True,
        default=lambda self: _('New'))
    date = fields.Date(
        string='Adjustment Date', required=True,
        default=lambda self: fields.Date.context_today(self),
        help='Must fall within the current month: wages from closed months '
             'can no longer be adjusted.')
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status', default='draft', required=True, index=True,
        tracking=True)
    note = fields.Text(string='Reason')
    # redistribute = zero-sum claw back and re-split; increase = net extra pay
    adjustment_type = fields.Selection(
        [
            ('redistribute', 'Redistribute'),
            ('increase', 'Increase'),
        ],
        string='Adjustment Type', default='redistribute', required=True,
        index=True, tracking=True)
    line_ids = fields.One2many(
        'mes.wage.adjustment.line', 'adjustment_id', string='Adjustment Lines')
    total_amount = fields.Float(
        string='Total', compute='_compute_total_amount', store=True,
        digits='Product Price',
        help='Sum of the line amounts; must be zero for a redistribution, '
             'and positive with no negative line for an increase.')
    # quick fill (redistribute): overpaid person + amount + people to redistribute to
    quick_employee_id = fields.Many2one(
        'hr.employee', string='Overpaid Employee',
        help='Person whose excess wage is clawed back.')
    quick_amount = fields.Float(
        string='Excess Amount', digits='Product Price',
        help='Amount wrongly allocated to the overpaid employee.')
    quick_target_ids = fields.Many2many(
        'hr.employee', 'mes_wage_adjustment_quick_rel', 'adjustment_id', 'employee_id',
        string='Redistribute To',
        help='People sharing the clawed-back amount equally.')
    # quick fill (increase): people + amount per person
    quick_add_target_ids = fields.Many2many(
        'hr.employee', 'mes_wage_adjustment_quick_add_rel', 'adjustment_id', 'employee_id',
        string='Add To',
        help='People receiving the extra pay.')
    quick_add_amount = fields.Float(
        string='Amount per Person', digits='Product Price',
        help='Extra amount paid to each selected person.')
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code(
                    'mes.wage.adjustment') or _('New')
        return super().create(vals_list)

    @api.depends('line_ids.amount')
    def _compute_total_amount(self):
        for adj in self:
            adj.total_amount = sum(adj.line_ids.mapped('amount'))

    @api.constrains('date')
    def _check_date_current_month(self):
        today = fields.Date.context_today(self)
        for adj in self:
            if adj.date:
                if (adj.date.year, adj.date.month) != (today.year, today.month):
                    raise ValidationError(_(
                        'Wage adjustments only apply to the current month: '
                        'the adjustment date %s is outside %s / %s.',
                        adj.date, today.year, today.month))

    def _check_totals(self):
        for adj in self:
            if not adj.line_ids:
                raise ValidationError(_(
                    'Adjustment %s has no lines: add at least one employee amount.',
                    adj.display_name))
            if adj.adjustment_type == 'increase':
                for line in adj.line_ids:
                    if line.amount < -ZERO_TOLERANCE:
                        raise ValidationError(_(
                            'Increase adjustments cannot contain negative amounts: '
                            'line %s for %s is %s.',
                            line.display_name, line.employee_id.display_name,
                            f'{line.amount:,.2f}'))
                if adj.total_amount <= ZERO_TOLERANCE:
                    raise ValidationError(_(
                        'Increase adjustment %s must have a positive total '
                        '(current total: %s).',
                        adj.display_name, f'{adj.total_amount:,.2f}'))
            elif abs(adj.total_amount) > ZERO_TOLERANCE:
                raise ValidationError(_(
                    'The line amounts of adjustment %s must add up to zero '
                    '(current total: %s): what is taken from one person must '
                    'be given to the others.',
                    adj.display_name, f'{adj.total_amount:,.2f}'))

    @api.onchange('adjustment_type')
    def _onchange_adjustment_type(self):
        """Clear the other mode's quick fill fields so a stale value cannot
        generate lines of the wrong kind after switching."""
        if self.adjustment_type == 'increase':
            self.update({
                'quick_employee_id': False,
                'quick_amount': 0.0,
                'quick_target_ids': [fields.Command.clear()],
            })
        else:
            self.update({
                'quick_add_target_ids': [fields.Command.clear()],
                'quick_add_amount': 0.0,
            })

    def action_quick_fill(self):
        """Generate the lines from the quick fill fields (claw-back plus
        equal-split lines when redistributing, one extra-pay line per person
        when increasing); the generated amounts stay editable afterwards."""
        for adj in self:
            if adj.state != 'draft':
                raise UserError(_('Only draft adjustments can be quick-filled.'))
            if adj.adjustment_type == 'increase':
                if adj.quick_add_amount <= 0:
                    raise UserError(_('Set a positive amount per person first.'))
                targets = adj.quick_add_target_ids
                if not targets:
                    raise UserError(_(
                        'Pick at least one employee to receive the extra pay.'))
                lines = [fields.Command.clear()]
                for emp in targets:
                    lines.append(fields.Command.create({
                        'employee_id': emp.id,
                        'amount': adj.quick_add_amount,
                        'note': _('Extra pay'),
                    }))
                adj.line_ids = lines
                continue
            if not adj.quick_employee_id or adj.quick_amount <= 0:
                raise UserError(_(
                    'Set the overpaid employee and a positive excess amount first.'))
            targets = adj.quick_target_ids - adj.quick_employee_id
            if not targets:
                raise UserError(_(
                    'Pick at least one employee to redistribute the excess to.'))
            share = adj.quick_amount / len(targets)
            share = round(share, 2)
            lines = [fields.Command.clear(), fields.Command.create({
                'employee_id': adj.quick_employee_id.id,
                'amount': -adj.quick_amount,
                'note': _('Excess claw-back'),
            })]
            for idx, emp in enumerate(targets):
                # last line absorbs the rounding cent so the total is exactly 0
                if idx < len(targets) - 1:
                    amount = share
                else:
                    amount = round(adj.quick_amount - share * (len(targets) - 1), 2)
                lines.append(fields.Command.create({
                    'employee_id': emp.id,
                    'amount': amount,
                    'note': _('Redistributed share'),
                }))
            adj.line_ids = lines

    def action_confirm(self):
        self._check_totals()
        # month may have rolled over while the draft was waiting
        self._check_date_current_month()
        self.write({'state': 'confirmed'})

    def action_cancel(self):
        self.write({'state': 'cancelled'})

    def action_reset_draft(self):
        self.write({'state': 'draft'})


class MesWageAdjustmentLine(models.Model):
    _name = 'mes.wage.adjustment.line'
    _description = 'MES Wage Adjustment Line'
    _order = 'id'

    adjustment_id = fields.Many2one(
        'mes.wage.adjustment', string='Wage Adjustment',
        required=True, ondelete='cascade', index=True)
    employee_id = fields.Many2one(
        'hr.employee', string='Employee', required=True, index=True)
    amount = fields.Float(
        string='Amount', required=True, digits='Product Price',
        help='Signed amount: negative for the clawed-back person, positive '
             'for the people receiving the redistribution.')
    note = fields.Char(string='Note')
    company_id = fields.Many2one(
        related='adjustment_id.company_id', store=True, readonly=True)
