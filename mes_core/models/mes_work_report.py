# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .mes_team import WEIGHT_TOLERANCE, WEIGHT_TOTAL, equal_split_weights


class MesWorkReport(models.Model):
    _name = 'mes.work.report'
    _description = 'MES Shopfloor Work Report (Normal / Rework)'
    _inherit = ['mail.thread']
    _order = 'start_time desc, id desc'
    _check_company_auto = True

    _qty_non_negative = models.Constraint(
        'CHECK (qty_good >= 0 AND qty_ng >= 0 AND qty_scrap >= 0)',
        'Reported quantities cannot be negative.',
    )

    name = fields.Char(
        string='Report Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        check_company=True,
    )
    route_id = fields.Many2one(
        'mes.route',
        string='MES Route',
        related='mo_id.mes_route_id',
        readonly=True,
        help='Route of the reported manufacturing order: the process node '
             'dropdown only offers the nodes of this route.',
    )
    material_code = fields.Char(
        string='Material Code',
        related='mo_id.product_id.default_code',
        readonly=True,
    )
    material_name = fields.Char(
        string='Material Name',
        related='mo_id.product_id.name',
        readonly=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='mo_id.product_id.material_specification',
        readonly=True,
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        index=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        required=True,
        index=True,
        check_company=True,
    )
    team_id = fields.Many2one(
        'mes.team',
        string='Production Team',
        index='btree_not_null',
        check_company=True,
        help='If reported by a crew/team, select the team to auto-allocate hours and piece quantities.',
    )
    allocation_mode = fields.Selection(
        [
            ('equal', 'Equal Split by Headcount'),
            ('weight', 'Proportional by Member Weight'),
            ('hours', 'Proportional by Worked Hours'),
        ],
        string='Allocation Mode',
        default='weight',
        required=True,
    )
    report_type = fields.Selection(
        [
            ('normal', 'Normal Production'),
            ('rework', 'Rework / Secondary Report'),
        ],
        string='Report Type',
        default='normal',
        required=True,
        index=True,
    )
    origin_report_id = fields.Many2one(
        'mes.work.report',
        string='Origin Report',
        domain="[('mo_id', '=', mo_id), ('node_id', '=', node_id), ('report_type', '=', 'normal')]",
        help='Original normal report whose NG units are being reworked.',
    )
    shift = fields.Selection(
        [
            ('day', 'Day Shift'),
            ('night', 'Night Shift'),
            ('mid', 'Mid Shift'),
        ],
        string='Shift',
        default='day',
        required=True,
    )
    start_time = fields.Datetime(string='Start Time', default=fields.Datetime.now, required=True)
    end_time = fields.Datetime(string='End Time', default=fields.Datetime.now)
    machine_hours = fields.Float(
        string='Machine Hours',
        compute='_compute_hours',
        store=True,
        readonly=False,
    )
    labor_hours = fields.Float(
        string='Total Labor Hours',
        compute='_compute_labor_hours',
        store=True,
    )
    qty_good = fields.Float(string='Good Qty', default=0.0)
    qty_ng = fields.Float(string='NG Qty', default=0.0)
    qty_scrap = fields.Float(string='Scrap Qty', default=0.0)
    pending_ng_pool = fields.Float(
        string='Pending NG Pool',
        compute='_compute_pending_ng_pool',
        help='Remaining un-reworked NG quantity on this MO and process node.',
    )
    mo_product_qty = fields.Float(
        string='Total Qty',
        related='mo_id.product_qty',
        readonly=True,
        digits='Product Unit',
        help='Planned quantity of the reported manufacturing order.',
    )
    mo_qty_stocked = fields.Float(
        string='Stocked-in Qty',
        related='mo_id.qty_produced',
        readonly=True,
        digits='Product Unit',
        help='Quantity of the reported order already posted to stock (ERP '
             'completion basis: picked qty of the order finished moves).',
    )
    remaining_report_qty = fields.Float(
        string='Remaining Reportable Qty',
        compute='_compute_remaining_report_qty',
        digits='Product Unit',
        help='Order qty minus the good + scrap qty already confirmed on the '
             'terminal batch report nodes of the order: the scope the ERP sync '
             'posts to stock (capped at the order qty).',
    )
    qty_budget_applies = fields.Boolean(
        string='Qty Budget Applies',
        compute='_compute_qty_budget_applies',
        help='True when this report sits on a terminal batch report node of '
             'the order route: such reports post to ERP and consume the order '
             'quantity budget.',
    )
    downtime_minutes = fields.Float(
        string='Downtime (min)',
        compute='_compute_oee',
        store=True,
    )
    oee_availability = fields.Float(
        string='Availability (%)',
        compute='_compute_oee',
        store=True,
    )
    oee_quality = fields.Float(
        string='Quality Rate (%)',
        compute='_compute_oee',
        store=True,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    line_ids = fields.One2many('mes.work.report.line', 'report_id', string='Team / Operator Allocation')
    total_weight = fields.Float(
        string='Total Weight (%)',
        compute='_compute_total_weight',
        digits=(16, 2),
        help='Sum of the operator weights. The weights are percentages, so '
             'confirming a report with operator lines requires a total of 100.00%.',
    )
    downtime_ids = fields.One2many('mes.downtime.log', 'report_id', string='Downtime Logs')
    scrapped_unit_ids = fields.Many2many(
        'mes.unit',
        'mes_work_report_scrap_unit_rel',
        'report_id',
        'unit_id',
        string='Scrapped SN Units',
        help='Optional SN units physically scrapped during this batch operation.',
    )
    synced_to_erp = fields.Boolean(string='Synced to ERP', default=False, index=True, copy=False)
    is_aggregated_from_pass = fields.Boolean(
        string='Aggregated from Pass Logs',
        default=False,
        readonly=True,
        copy=False,
    )
    sync_batch_id = fields.Many2one(
        'mes.erp.sync.batch',
        string='ERP Sync Batch',
        readonly=True,
        index='btree_not_null',
        copy=False,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Finished Lot / Batch',
        readonly=True,
        copy=False,
        index='btree_not_null',
        check_company=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('mes.work.report') or _('New')
        return super().create(vals_list)

    @api.depends('start_time', 'end_time')
    def _compute_hours(self):
        for rep in self:
            if rep.start_time and rep.end_time and rep.end_time > rep.start_time:
                rep.machine_hours = (rep.end_time - rep.start_time).total_seconds() / 3600.0
            else:
                rep.machine_hours = 0.0

    @api.depends('line_ids.work_hours')
    def _compute_labor_hours(self):
        for rep in self:
            rep.labor_hours = sum(rep.line_ids.mapped('work_hours'))

    @api.depends('line_ids.weight')
    def _compute_total_weight(self):
        for rep in self:
            rep.total_weight = sum(rep.line_ids.mapped('weight'))

    @api.depends('machine_hours', 'downtime_ids.duration_min', 'qty_good', 'qty_ng', 'qty_scrap')
    def _compute_oee(self):
        for rep in self:
            down_min = sum(rep.downtime_ids.mapped('duration_min'))
            rep.downtime_minutes = down_min
            total_min = rep.machine_hours * 60.0
            if total_min > 0:
                rep.oee_availability = max(0.0, min(100.0, ((total_min - down_min) / total_min) * 100.0))
            else:
                rep.oee_availability = 100.0 if down_min == 0 else 0.0
            total_qty = rep.qty_good + rep.qty_ng + rep.qty_scrap
            rep.oee_quality = (rep.qty_good / total_qty * 100.0) if total_qty > 0 else 0.0

    def _compute_pending_ng_pool(self):
        for rep in self:
            if rep.mo_id and rep.node_id:
                rep.pending_ng_pool = self._get_pending_ng_qty(
                    rep.mo_id,
                    rep.node_id,
                    exclude_report_id=rep.id if rep.state != 'confirmed' else False,
                )
            else:
                rep.pending_ng_pool = 0.0

    @api.depends('mo_id', 'mo_id.mes_route_id', 'node_id', 'node_id.track_mode')
    def _compute_qty_budget_applies(self):
        for rep in self:
            route = rep.mo_id.mes_route_id
            rep.qty_budget_applies = bool(
                route
                and rep.node_id.track_mode == 'batch_report'
                and rep.node_id in route._get_terminal_nodes()
            )

    @api.depends('mo_id', 'mo_id.product_qty', 'mo_id.mes_route_id', 'node_id', 'state')
    def _compute_remaining_report_qty(self):
        for rep in self:
            if rep.qty_budget_applies:
                reported = self._get_terminal_reported_qty(rep.mo_id)
                rep.remaining_report_qty = max(0.0, rep.mo_id.product_qty - reported)
            else:
                rep.remaining_report_qty = 0.0

    @api.model
    def _get_terminal_reported_qty(self, mo):
        """Good + scrap qty already confirmed on the MO terminal batch report nodes.

        Mirrors the ERP sync collection scope (mes.erp.sync.batch
        action_collect_units / _cron_auto_sync_to_erp): only reports on
        terminal nodes tracked as batch_report post to ERP, so only they
        consume the order quantity budget. Upstream batch nodes report the
        same physical pass again and must stay out of the total.
        """
        route = mo.mes_route_id
        if not route:
            return 0.0
        terminal_batch_nodes = route._get_terminal_nodes().filtered(
            lambda n: n.track_mode == 'batch_report')
        if not terminal_batch_nodes:
            return 0.0
        confirmed = self.search([
            ('mo_id', '=', mo.id),
            ('node_id', 'in', terminal_batch_nodes.ids),
            ('state', '=', 'confirmed'),
        ])
        return sum(confirmed.mapped('qty_good')) + sum(confirmed.mapped('qty_scrap'))

    @api.model
    def _get_pending_ng_qty(self, mo, node, exclude_report_id=False):
        """Compute remaining pending NG pool for an MO and node."""
        domain = [
            ('mo_id', '=', mo.id),
            ('node_id', '=', node.id),
            ('state', '=', 'confirmed'),
        ]
        if exclude_report_id:
            domain.append(('id', '!=', exclude_report_id))
        confirmed = self.search(domain)
        normal_ng = sum(confirmed.filtered(lambda r: r.report_type == 'normal').mapped('qty_ng'))
        rework_resolved = sum(
            r.qty_good + r.qty_scrap
            for r in confirmed.filtered(lambda r: r.report_type == 'rework')
        )
        return max(0.0, normal_ng - rework_resolved)

    @api.onchange('team_id')
    def _onchange_team_id(self):
        if self.team_id:
            self.shift = self.team_id.shift
            self.allocation_mode = self.team_id.default_allocation_mode
            self._onchange_load_team_lines()

    def _onchange_load_team_lines(self):
        """选班组即带出在岗成员，无需再点"载入班组并分摊"按钮。

        Form-level counterpart of action_load_team_members(): members land as
        one2many commands on the in-memory record, so nothing is written to
        the database until the report is saved. Confirmation still runs the
        allocation when quantities arrive later.
        """
        active_members = self.team_id.member_ids.filtered('active')
        if not active_members:
            raise UserError(_(
                'Team %s has no active on-duty members.', self.team_id.name))
        self.line_ids = [fields.Command.clear()] + [
            fields.Command.create(vals)
            for vals in self._team_member_line_vals(active_members)
        ]
        # mirror the button's immediate allocation so the form shows the
        # split as soon as the team is picked (qty is usually still 0 here;
        # confirm() re-allocates once the operator enters quantities)
        self._allocate_team_lines()

    def _piece_rate_date(self):
        """Business date that resolves the piece rate version of the report."""
        self.ensure_one()
        if self.start_time:
            return fields.Date.context_today(self, self.start_time)
        return fields.Date.context_today(self)

    def _piece_rate(self):
        """Piece rate version in force on the business date of the report."""
        self.ensure_one()
        if not self.node_id:
            return self.env['mes.node.rate']
        return self.env['mes.node.rate'].sudo()._rate_for(
            self.node_id, self._piece_rate_date())

    def _team_member_line_vals(self, members):
        """One operator line dict per active team member: the team is the
        template, so weight / weight_fixed are copied as-is and the piece
        unit price defaults from the rate version in force on the report date
        (rework reports start at 0.0: no piece-rate on a rework)."""
        rework = self.report_type == 'rework'
        factor = 0.0 if rework else 1.0
        rate = self.env['mes.node.rate'].browse() if rework else self._piece_rate()
        unit_price = 0.0 if rework else (
            rate.price if rate else (self.node_id.piece_unit_price or 0.0))
        return [
            {
                'employee_id': member.employee_id.id,
                'weight': member.weight,
                'weight_fixed': member.weight_fixed,
                'work_hours': self.machine_hours or 0.0,
                'piece_rate_factor': factor,
                'piece_unit_price': unit_price,
                'node_rate_id': rate.id if rate else False,
            }
            for member in members
        ]

    @api.onchange('node_id')
    def _onchange_node_id(self):
        """Default the work center to the node's first preferred station;
        any work center stays selectable (the list is a preference, not a
        restriction)."""
        if self.node_id and self.node_id.workcenter_ids:
            self.workcenter_id = self.node_id.workcenter_ids[:1]

    @api.onchange('mo_id')
    def _onchange_mo_id(self):
        """Switching the order drops process node values that do not belong
        to the new order's route, so a report can never carry a leftover
        node from another product's route."""
        if self.node_id and self.route_id and self.node_id.route_id != self.route_id:
            self.node_id = False

    @api.onchange('qty_good', 'qty_ng', 'qty_scrap')
    def _oncheck_qty_budget(self):
        """Instant feedback while typing quantities: a report on a terminal
        batch report node cannot push the confirmed good + scrap total past
        the order quantity, otherwise the ERP sync would silently cap the
        posted qty at the order quantity (min(product_qty, ...))."""
        for rep in self:
            if rep.state != 'draft' or rep.is_aggregated_from_pass or not rep.qty_budget_applies:
                continue
            plan = rep.mo_id.product_qty
            reported = self._get_terminal_reported_qty(rep.mo_id)
            total = rep.qty_good + rep.qty_scrap
            if reported + total - plan > 1e-6:
                raise UserError(_(
                    'Good + scrap qty (%(total)s) exceeds the remaining reportable qty '
                    'of order %(mo)s: total %(plan)s, already confirmed %(reported)s, '
                    'remaining %(remaining)s.',
                    total=total,
                    mo=rep.mo_id.display_name,
                    plan=plan,
                    reported=reported,
                    remaining=max(0.0, plan - reported),
                ))

    @api.constrains('mo_id', 'node_id')
    def _check_node_belongs_to_mo_route(self):
        """One product, one route: the reported node must sit on the route of
        the reported order (guards API calls and imports that bypass the
        form's filtered dropdown)."""
        for rep in self:
            route = rep.mo_id.mes_route_id
            if not route:
                raise ValidationError(_(
                    'Manufacturing Order %s has no MES Route; assign one before reporting work.',
                    rep.mo_id.display_name,
                ))
            if rep.node_id.route_id != route:
                raise ValidationError(_(
                    'Process node %(node)s does not belong to route %(route)s of order %(mo)s.',
                    node=rep.node_id.display_name,
                    route=route.display_name,
                    mo=rep.mo_id.display_name,
                ))

    @api.constrains('qty_good', 'qty_scrap', 'state')
    def _check_qty_budget(self):
        """Same order quantity budget as action_confirm, enforced on every
        write path (API calls, imports, direct edits of confirmed reports):
        the confirmed good + scrap total of the terminal batch report nodes
        may not exceed the order quantity."""
        for rep in self:
            if rep.state != 'confirmed' or rep.is_aggregated_from_pass or not rep.qty_budget_applies:
                continue
            reported = self._get_terminal_reported_qty(rep.mo_id)
            if reported - rep.mo_id.product_qty > 1e-6:
                raise ValidationError(_(
                    'Confirmed good + scrap qty (%(reported)s) on the terminal batch '
                    'report nodes of order %(mo)s exceeds the order quantity %(plan)s.',
                    reported=reported,
                    mo=rep.mo_id.display_name,
                    plan=rep.mo_id.product_qty,
                ))

    @api.onchange('line_ids')
    def _onchange_line_ids(self):
        """Same smart split as the team form: the operator lines whose weight
        was typed are locked (weight_fixed is set by the line onchange), the
        remaining percentage is shared evenly between the other lines so the
        report keeps totaling 100%."""
        self._apply_weight_autosplit()

    def _apply_weight_autosplit(self):
        """Share the weight left over by the fixed lines evenly between the
        unfixed lines (2-decimal split, the last line absorbs the rounding
        residual). Works on in-memory records (form onchange) and on saved
        records (action buttons)."""
        for rep in self:
            lines = rep.line_ids
            if not lines:
                continue
            fixed = lines.filtered('weight_fixed')
            unfixed = lines - fixed
            if not unfixed:
                continue
            remaining = round(WEIGHT_TOTAL - sum(fixed.mapped('weight')), 2)
            for line, share in zip(unfixed, equal_split_weights(remaining, len(unfixed))):
                if line.weight != share:
                    line.weight = share

    def action_equal_split_weights(self):
        """'Equal Split' button: drop every lock and give each operator line
        the same percentage of the 100%."""
        for rep in self:
            for line, share in zip(rep.line_ids, equal_split_weights(WEIGHT_TOTAL, len(rep.line_ids))):
                line.write({'weight': share, 'weight_fixed': False})

    def _allocate_team_lines(self):
        """Propagate the report machine hours to operator lines that have no
        typed hours yet.

        Piece quantities are no longer split across operators: piece_qty is
        the report good quantity on every line (see _compute_piece_qty) and
        the weight percentage allocates the piece amount directly."""
        for rep in self:
            if rep.allocation_mode == 'hours':
                continue
            default_hours = rep.machine_hours if rep.machine_hours > 0 else 0.0
            if default_hours <= 0:
                continue
            for line in rep.line_ids:
                if line.work_hours <= 0:
                    line.work_hours = round(default_hours, 4)

    def action_load_team_members(self):
        """Populate line_ids from team_id active members and run allocation."""
        for rep in self:
            if not rep.team_id:
                raise UserError(_('Please select a Production Team first.'))
            active_members = rep.team_id.member_ids.filtered('active')
            if not active_members:
                raise UserError(_('Team %s has no active on-duty members.', rep.team_id.name))
            rep.line_ids.unlink()
            self.env['mes.work.report.line'].create([
                dict(vals, report_id=rep.id)
                for vals in self._team_member_line_vals(active_members)
            ])
            rep._allocate_team_lines()

    def action_confirm(self):
        now = fields.Datetime.now()
        for rep in self:
            if rep.state != 'draft':
                continue
            total_qty = rep.qty_good + rep.qty_ng + rep.qty_scrap
            if total_qty <= 0:
                raise UserError(_('Please enter at least one quantity before confirming report %s.', rep.name))
            # Qty budget: terminal batch reports post to ERP capped at the order
            # qty; block the over-report here instead of letting the sync silently
            # truncate it (min(product_qty, ...)).
            if rep.qty_budget_applies and not rep.is_aggregated_from_pass:
                plan = rep.mo_id.product_qty
                reported = self._get_terminal_reported_qty(rep.mo_id)
                if reported + rep.qty_good + rep.qty_scrap - plan > 1e-6:
                    raise UserError(_(
                        'Over-report prevented on order %(mo)s: good + scrap of this report '
                        '(%(total)s) plus already confirmed %(reported)s exceeds the order '
                        'quantity %(plan)s (remaining reportable qty: %(remaining)s).',
                        mo=rep.mo_id.display_name,
                        total=rep.qty_good + rep.qty_scrap,
                        reported=reported,
                        plan=plan,
                        remaining=max(0.0, plan - reported),
                    ))
            if not rep.is_aggregated_from_pass:
                rep.workcenter_id._mes_check_execution_guards(
                    mo=rep.mo_id,
                    node=rep.node_id,
                    qty=total_qty,
                    mode='batch_report',
                    report=rep,
                    report_type=rep.report_type,
                    now=now,
                )
            if rep.report_type == 'rework':
                pending_ng = rep._get_pending_ng_qty(rep.mo_id, rep.node_id, exclude_report_id=rep.id)
                rework_total = rep.qty_good + rep.qty_scrap
                if rework_total > pending_ng:
                    raise UserError(_(
                        'Rework over-report prevented on %(node)s: rework good + scrap (%(total)s) '
                        'exceeds pending NG pool (%(pool)s).',
                        node=rep.node_id.name,
                        total=rework_total,
                        pool=pending_ng,
                    ))
            # Auto-populate & allocate team members if a team is selected
            if rep.team_id and not rep.line_ids:
                rep.action_load_team_members()
            elif rep.line_ids:
                rep._allocate_team_lines()
            # Weights are percentages of the report good quantity: the operator
            # lines must cover exactly 100% before wages can be computed
            if rep.line_ids:
                total_weight = sum(rep.line_ids.mapped('weight'))
                if abs(total_weight - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                    raise UserError(_(
                        'The operator weights of report %s must add up to 100%% '
                        '(current total: %s). Lock the operators whose share is '
                        'decided and let the others split the remainder, or use '
                        'the Equal Split button.',
                        rep.name,
                        f'{total_weight:.2f}',
                    ))
            # Mark any physically scrapped SN units during a batch operation as scrapped
            if rep.scrapped_unit_ids:
                rep.scrapped_unit_ids.write({
                    'state': 'scrapped',
                    'allowed_next_node_ids': [fields.Command.clear()],
                })
            rep.state = 'confirmed'
            if not rep.is_aggregated_from_pass:
                rep.workcenter_id._mes_on_execution_completed(
                    mo=rep.mo_id,
                    node=rep.node_id,
                    qty_good=rep.qty_good,
                    qty_ng=rep.qty_ng,
                    qty_scrap=rep.qty_scrap,
                    mode='batch_report',
                    report=rep,
                    report_type=rep.report_type,
                    now=now,
                )

    @api.model
    def action_create_and_confirm(self, vals):
        """Create and confirm a work report atomically; no draft is left behind on failure."""
        with self.env.cr.savepoint():
            report = self.create(vals)
            report.action_confirm()
        return {'id': report.id, 'name': report.name, 'state': report.state}

    def action_cancel(self):
        if any(r.synced_to_erp for r in self):
            raise UserError(_('Cannot cancel work reports that have already been synced to ERP.'))
        self.write({'state': 'cancelled'})
        linked_logs = self.env['mes.pass.log'].sudo().search([
            ('work_report_id', 'in', self.ids),
        ])
        if linked_logs:
            linked_logs.write({'reported': False, 'work_report_id': False})

    def action_reset_draft(self):
        if any(r.synced_to_erp for r in self):
            raise UserError(_('Cannot reset work reports to draft after they have been synced to ERP.'))
        self.write({'state': 'draft'})

    def action_open_wage_fix_wizard(self):
        """Controlled correction of piece-rate data on confirmed/cancelled
        reports (wages live in MES only, so this stays available after the
        ERP sync; the wizard leaves a before/after trail in the chatter)."""
        self.ensure_one()
        if self.state == 'draft':
            raise UserError(_(
                'Report %s is still a draft: edit the operator lines directly.',
                self.display_name,
            ))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Wage Correction'),
            'res_model': 'mes.work.report.wage.fix.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_report_id': self.id},
        }

    @api.model
    def _aggregate_pass_log_qty(self, logs):
        """Sum good/ng/scrap quantities from pass logs with fallback for legacy records."""
        qty_good = sum(logs.mapped('qty_good'))
        qty_ng = sum(logs.mapped('qty_ng'))
        qty_scrap = sum(logs.mapped('qty_scrap'))
        if qty_good == 0.0 and qty_ng == 0.0 and qty_scrap == 0.0 and logs:
            qty_good = float(len(logs.filtered(lambda l: l.result == 'pass')))
            qty_ng = float(len(logs.filtered(lambda l: l.result == 'fail')))
        return qty_good, qty_ng, qty_scrap

    @api.model
    def action_generate_from_pass_logs(self, mo_id, node_id, workcenter_id, start_time, end_time, shift='day', team_id=False):
        """Aggregate unreported mes.pass.log into draft normal and/or rework work reports idempotently."""
        logs = self.env['mes.pass.log'].search([
            ('mo_id', '=', mo_id),
            ('node_id', '=', node_id),
            ('workcenter_id', '=', workcenter_id),
            ('pass_time', '>=', start_time),
            ('pass_time', '<=', end_time),
            ('unit_id.unit_type', '!=', 'panel'),
            ('reported', '=', False),
        ])
        if not logs:
            return self.env['mes.work.report']
        if not team_id:
            wc = self.env['mrp.workcenter'].browse(workcenter_id)
            team_id = (logs.mapped('team_id')[:1].id if logs.mapped('team_id') else False) or wc.current_team_id.id
        team = self.env['mes.team'].browse(team_id) if team_id else self.env['mes.team']
        alloc_mode = team.default_allocation_mode if team else 'weight'

        normal_logs = logs.filtered(lambda l: not l.is_rework)
        rework_logs = logs.filtered(lambda l: l.is_rework)
        created = self.env['mes.work.report']

        for report_type, bucket_logs in (('normal', normal_logs), ('rework', rework_logs)):
            if not bucket_logs:
                continue
            qty_good, qty_ng, qty_scrap = self._aggregate_pass_log_qty(bucket_logs)
            rep = self.create({
                'mo_id': mo_id,
                'node_id': node_id,
                'workcenter_id': workcenter_id,
                'team_id': team_id or False,
                'allocation_mode': alloc_mode,
                'report_type': report_type,
                'shift': shift,
                'start_time': start_time,
                'end_time': end_time,
                'qty_good': qty_good,
                'qty_ng': qty_ng,
                'qty_scrap': qty_scrap,
                'is_aggregated_from_pass': True,
            })
            if rep.team_id and rep.team_id.member_ids.filtered('active'):
                rep.action_load_team_members()
            # Least-privilege sudo: operators lack write access on mes.pass.log directly.
            bucket_logs.sudo().write({'reported': True, 'work_report_id': rep.id})
            created |= rep
        return created


class MesWorkReportLine(models.Model):
    _name = 'mes.work.report.line'
    _description = 'MES Work Report Operator Allocation'
    _order = 'id'

    report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        required=True,
        ondelete='cascade',
        index=True,
    )
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    weight = fields.Float(
        string='Weight (%)',
        default=0.0,
        digits=(16, 2),
        help='Share of the report piece-rate in percent (0 < weight <= 100). '
             'Lines with a fixed weight keep their exact value; the others '
             'automatically share the remaining percentage evenly.',
    )
    weight_fixed = fields.Boolean(
        string='Fixed Weight',
        default=False,
        help='Lock this operator weight: editing a weight locks it, clearing it '
             'unlocks it so the operator shares the remaining percentage again.',
    )
    work_hours = fields.Float(string='Work Hours', default=0.0)
    piece_qty = fields.Float(
        string='Piece Qty',
        compute='_compute_piece_qty',
        store=True,
        help='Piece quantity = good quantity of the report: every operator line '
             'carries the full good qty and the weight percentage allocates '
             'the piece amount (no per-operator quantity split anymore).',
    )
    piece_unit_price = fields.Float(
        string='Unit Price',
        digits='Product Price',
        default=0.0,
        help='Piece-rate unit price defaulted from the rate version of the '
             'process node in force on the report date.',
    )
    node_rate_id = fields.Many2one(
        'mes.node.rate',
        string='Piece Rate Version',
        readonly=True,
        index=True,
        ondelete='set null',
        copy=False,
        help='Version that priced this line: a used version keeps its price.',
    )
    piece_amount = fields.Float(
        string='Piece Amount',
        digits='Product Price',
        compute='_compute_piece_amount',
        store=True,
        help='Piece amount = good qty x (weight / 100) x unit price.',
    )
    piece_rate_factor = fields.Float(
        string='Piece Rate Factor',
        default=1.0,
        help='Multiplier for piece-rate payroll (e.g. 0.0 or 0.5 for rework reports).',
    )

    @api.depends('report_id.qty_good')
    def _compute_piece_qty(self):
        for line in self:
            line.piece_qty = line.report_id.qty_good

    @api.depends('report_id.qty_good', 'weight', 'piece_unit_price')
    def _compute_piece_amount(self):
        for line in self:
            line.piece_amount = round(
                line.report_id.qty_good * (line.weight / 100.0) * line.piece_unit_price,
                2,
            )

    @api.onchange('weight')
    def _onchange_weight(self):
        """Manual edit on the form: typing a weight locks the operator line
        (its value is kept exactly as typed), clearing it unlocks the line (it
        then gets an even share of the remaining percentage)."""
        self.weight_fixed = (self.weight or 0.0) > 0

    @api.onchange('report_id')
    def _onchange_report_id(self):
        """Default the line unit price from the rate version of the report's
        process node when the line is added manually."""
        for line in self:
            if not (line.report_id and line.report_id.node_id):
                continue
            rate = line.report_id._piece_rate()
            line.node_rate_id = rate
            line.piece_unit_price = rate.price if rate else (
                line.report_id.node_id.piece_unit_price or 0.0)


class MesDowntimeLog(models.Model):
    _name = 'mes.downtime.log'
    _description = 'MES Equipment Downtime Log (OEE)'
    _order = 'start_time desc, id desc'
    _check_company_auto = True

    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        required=True,
        index=True,
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        ondelete='set null',
        index='btree_not_null',
    )
    reason_code = fields.Selection(
        [
            ('changeover', 'Line Changeover / Setup'),
            ('material_shortage', 'Material Shortage'),
            ('equipment_fault', 'Equipment Breakdown'),
            ('quality_hold', 'Quality Hold / Andon Stop'),
            ('other', 'Other'),
        ],
        string='Downtime Reason',
        required=True,
        index=True,
    )
    start_time = fields.Datetime(string='Start Time', default=fields.Datetime.now, required=True)
    end_time = fields.Datetime(string='End Time')
    duration_min = fields.Float(
        string='Duration (min)',
        compute='_compute_duration_min',
        store=True,
        readonly=False,
    )
    note = fields.Char(string='Remarks')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('start_time', 'end_time')
    def _compute_duration_min(self):
        for log in self:
            if log.start_time and log.end_time and log.end_time > log.start_time:
                log.duration_min = (log.end_time - log.start_time).total_seconds() / 60.0
            else:
                log.duration_min = 0.0

    @api.constrains('start_time', 'end_time')
    def _check_times(self):
        for log in self:
            if log.end_time and log.start_time and log.end_time < log.start_time:
                raise ValidationError(_('Downtime end time cannot be earlier than start time.'))
