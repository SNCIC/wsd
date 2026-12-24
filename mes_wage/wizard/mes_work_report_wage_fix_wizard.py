# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.mes_team.models.mes_team import WEIGHT_TOLERANCE, WEIGHT_TOTAL

# wage-relevant fields the wizard may touch; quantities that already reached
# ERP (qty_good / qty_ng / qty_scrap / machine_hours...) are out of scope
WAGE_FIELDS = ('weight', 'piece_unit_price', 'work_hours')


class MesWorkReportWageFixWizard(models.TransientModel):
    """Controlled wage correction for confirmed / cancelled work reports.

    The piece-rate data (weight / unit price / hours) lives in MES only and
    never posts to ERP, so it stays correctable after confirmation — but only
    through this wizard: values, before/after diff and operator land in the
    report chatter, and the action is restricted to MES managers. Draft
    reports are edited directly (the wizard refuses them)."""

    _name = 'mes.work.report.wage.fix.wizard'
    _description = 'Work Report Wage Correction Wizard'

    report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        required=True,
        readonly=True,
    )
    report_name = fields.Char(related='report_id.name', string='Report Reference')
    report_state = fields.Selection(related='report_id.state', string='Report State')
    report_synced = fields.Boolean(related='report_id.synced_to_erp', string='Synced to ERP')
    refresh_node_price = fields.Boolean(
        string='Refresh Unit Price from Node',
        help='Fill every line with the current piece unit price of the '
             "report's process node (for cases where the node price was "
             'maintained wrong after reporting).',
    )
    reallocate = fields.Boolean(
        string='Re-run Allocation',
        help='After applying, redistribute the worked hours across the lines '
             'with the report allocation mode (overrides the hours typed in '
             'this wizard).',
    )
    line_ids = fields.One2many(
        'mes.work.report.wage.fix.wizard.line',
        'wizard_id',
        string='Operator Lines',
    )

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if vals.get('report_id') or self.env.context.get('default_report_id'):
            report = self.env['mes.work.report'].browse(
                vals.get('report_id') or self.env.context['default_report_id'])
            if report.state == 'draft':
                raise UserError(_(
                    'Report %s is still a draft: edit the operator lines '
                    'directly instead of using the wage correction wizard.',
                    report.display_name))
            vals.setdefault('line_ids', self._wage_line_commands(report))
        return vals

    @api.model
    def _wage_line_commands(self, report):
        """One wizard line per operator line, copied from the reported values
        (onchange does not run on create, so the copies must be explicit)."""
        return [
            fields.Command.create({
                'line_id': line.id,
                'weight': line.weight,
                'piece_unit_price': line.piece_unit_price,
                'work_hours': line.work_hours,
            })
            for line in report.line_ids
        ]

    @api.model_create_multi
    def create(self, vals_list):
        """Programmatic creates (tests / RPC) bypass default_get's context
        path: build the copied lines here as well and keep the draft refusal"""
        for vals in vals_list:
            report = self.env['mes.work.report'].browse(
                vals.get('report_id') or self.env.context.get('default_report_id')
            )[:1]
            if not report:
                continue
            if report.state == 'draft':
                raise UserError(_(
                    'Report %s is still a draft: edit the operator lines directly.',
                    report.display_name))
            if not vals.get('line_ids'):
                vals['line_ids'] = self._wage_line_commands(report)
        return super().create(vals_list)

    @api.onchange('refresh_node_price')
    def _onchange_refresh_node_price(self):
        """Checking the box pre-fills each line's new unit price with the
        node's current price so the operator sees the outcome before applying."""
        if self.refresh_node_price and self.report_id and self.report_id.node_id:
            node_price = self.report_id.node_id.piece_unit_price or 0.0
            for line in self.line_ids:
                line.piece_unit_price = node_price

    def action_apply(self):
        self.ensure_one()
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES managers can correct reported wages.'))
        report = self.report_id
        if report.state == 'draft':
            raise UserError(_(
                'Report %s is still a draft: edit the operator lines directly.',
                report.display_name))
        # weights are percentages: the corrected lines must still cover 100%
        # of the report good quantity
        if self.line_ids:
            total_weight = sum(self.line_ids.mapped('weight'))
            if abs(total_weight - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                raise UserError(_(
                    'The operator weights must add up to 100%% (current total: %s).',
                    f'{total_weight:.3f}',
                ))

        changed = []
        old_amounts = {}
        for wline in self.line_ids:
            # snapshot the old amount BEFORE the write: piece_amount_old is a
            # related field and would read back the corrected value afterwards
            old_amounts[wline.id] = wline.piece_amount_old
            vals = {}
            for fname in WAGE_FIELDS:
                if wline[fname] != wline[f'{fname}_old']:
                    vals[fname] = wline[fname]
            if vals:
                wline.line_id.write(vals)
                changed.append((wline, vals))

        if self.reallocate:
            report._allocate_team_lines()

        if not changed and not self.reallocate:
            raise UserError(_('Nothing to correct: no wage field was changed.'))

        if report.state in ('confirmed', 'cancelled') and changed:
            report.message_post(body=self._render_diff_message(changed, old_amounts))
        return {
            'type': 'ir.actions.act_window_close',
        }

    def _render_diff_message(self, changed, old_amounts):
        def fmt(value):
            return f'{value:,.4f}'.rstrip('0').rstrip('.') or '0'
        labels = {
            'weight': _('Weight (%)'),
            'piece_unit_price': _('Unit Price'),
            'work_hours': _('Work Hours'),
        }
        rows = []
        for wline, vals in changed:
            parts = []
            for fname, new_value in vals.items():
                old_value = wline[f'{fname}_old']
                parts.append(f'{labels[fname]}: {fmt(old_value)} → {fmt(new_value)}')
            amount = f'{wline.piece_amount_new:,.2f}'
            rows.append(
                _('%(employee)s (%(old_amount)s → %(new_amount)s): %(changes)s',
                  employee=wline.employee_id.display_name,
                  old_amount=fmt(old_amounts.get(wline.id, 0.0)),
                  new_amount=amount,
                  changes='; '.join(parts)))
        header = _('Wage correction by %(user)s on report %(report)s:',
                   user=self.env.user.display_name,
                   report=self.report_id.display_name)
        return header + '<br/>' + '<br/>'.join(rows)


class MesWorkReportWageFixWizardLine(models.TransientModel):
    _name = 'mes.work.report.wage.fix.wizard.line'
    _description = 'Work Report Wage Correction Wizard Line'

    wizard_id = fields.Many2one(
        'mes.work.report.wage.fix.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade',
    )
    line_id = fields.Many2one(
        'mes.work.report.line',
        string='Report Line',
        required=True,
        readonly=True,
    )
    employee_id = fields.Many2one(
        related='line_id.employee_id',
        string='Employee',
        readonly=True,
    )
    piece_qty = fields.Float(related='line_id.piece_qty', string='Piece Qty', readonly=True)
    piece_rate_factor = fields.Float(
        related='line_id.piece_rate_factor',
        string='Rate Factor',
        readonly=True,
    )
    qty_calc_mode = fields.Selection(
        related='line_id.qty_calc_mode',
        string='Qty Calc Mode',
    )
    # before (snapshot) / after (editable) pairs
    weight_old = fields.Float(related='line_id.weight', string='Old Weight')
    weight = fields.Float(string='New Weight (%)', digits=(16, 3))
    piece_unit_price_old = fields.Float(related='line_id.piece_unit_price', string='Old Unit Price')
    piece_unit_price = fields.Float(string='New Unit Price')
    work_hours_old = fields.Float(related='line_id.work_hours', string='Old Work Hours')
    work_hours = fields.Float(string='New Work Hours')
    piece_amount_old = fields.Float(
        related='line_id.piece_amount',
        string='Old Amount',
    )
    piece_amount_new = fields.Float(
        string='New Amount',
        compute='_compute_piece_amount_new',
    )

    @api.depends('piece_qty', 'piece_unit_price', 'piece_rate_factor', 'weight',
                 'qty_calc_mode')
    def _compute_piece_amount_new(self):
        """Same formula as the stored amount: quantity x unit price x factor,
        x the operator weight as well for lines split by weight.

        By-quantity lines ignore the weight (it stays the crew allocation
        reference); split-by-weight lines follow it, so the manager can fix a
        wrong share by editing the weight directly.
        """
        for line in self:
            factor = line.weight / 100.0 if line.qty_calc_mode == 'weight' else 1.0
            line.piece_amount_new = round(
                line.piece_qty * line.piece_unit_price * line.piece_rate_factor * factor, 2)

    @api.onchange('line_id')
    def _onchange_line_id(self):
        """New wizard lines start as copies of the reported values."""
        if self.line_id:
            self.weight = self.line_id.weight
            self.piece_unit_price = self.line_id.piece_unit_price
            self.work_hours = self.line_id.work_hours
