# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


def distribute_cents(total, shares):
    """Split ``total`` (money) across ``shares`` without losing a cent.

    The total is rounded to cents first, every share takes its floor cents, and
    the leftover cents go to the largest fractional remainders, ties broken
    from the last share to the first (stable input order: re-sorting the
    shares never changes the result). Returns one 2-decimal amount per share,
    and the amounts always add up exactly to the rounded total.
    """
    count = len(shares)
    if count <= 0:
        return []
    total_cents = int(round(round(total or 0.0, 2) * 100))
    base = float(sum(shares))
    if base <= 0.0:
        return [0.0] * count
    if count == 1:
        return [total_cents / 100.0]
    raw = [total_cents * share / base for share in shares]
    floors = [int(cents) for cents in raw]
    leftover = total_cents - sum(floors)
    if leftover > 0:
        # largest fractional remainder first; on a tie the later share is
        # served first (stable order from the end)
        order = sorted(
            range(count), key=lambda i: (-(raw[i] - floors[i]), -i))
        for i in order[:leftover]:
            floors[i] += 1
    return [cents / 100.0 for cents in floors]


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
    piece_unit_price = fields.Float(
        string='Process Unit Price',
        digits='Product Price',
        compute='_compute_piece_unit_price',
        help='Piece-rate unit price of the reported process node: the rate '
             'version in force on the report date, or the node price when no '
             'version exists. Operator lines are priced from the same source.',
    )
    crewless_unit_price = fields.Float(
        string='Unassigned Unit Price',
        digits='Product Price',
        default=0.0,
        help='Unit price frozen at submit time for reports submitted '
             'without operator lines (no crew to price). Wage detail views '
             'must read THIS stored price instead of the live node price, '
             'so historical amounts survive later rate changes.',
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
        help='How the crew / operator lines share the reported hours and piece '
             'quantities (defaulted from the production team).',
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
    remaining_report_qty = fields.Float(
        string='Remaining Reportable Qty',
        compute='_compute_remaining_report_qty',
        digits='Product Unit',
        help='Order qty minus the good + scrap qty already confirmed by all '
             'work reports of the order.',
    )
    oee_quality = fields.Float(
        string='Quality Rate (%)',
        compute='_compute_oee_quality',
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
        digits=(16, 3),
        help='Sum of the operator weights. The weights are percentages, so '
             'confirming a report with operator lines requires a total of 100.000%.',
    )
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
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    workshop_id = fields.Many2one(
        'stock.picking.type',
        string='Workshop',
        related='mo_id.picking_type_id',
        store=True,
        readonly=True,
        index=True,
        help='Production workshop of the report, taken from the operation '
             'type of the manufacturing order. In this stack an operation '
             'type manufactures for one workshop (the Kingdee FWorkShopId of '
             'the material maps onto it, see stock.picking.type), so the '
             'order type is the workshop of the Kingdee process report.',
    )
    workshop_name = fields.Char(
        string='Workshop',
        related='workshop_id.name',
        store=True,
        readonly=True,
        help='Plain name of the workshop (no warehouse prefix), so the '
             'report lists and the workshop grouping read like the Kingdee '
             'process report.',
    )

    @api.model
    def _mes_strip_aggregated_flag(self, vals):
        """Drop a client-supplied ``is_aggregated_from_pass`` from ``vals``.

        The flag exempts a report from the hand-entered checks (qty budget,
        station guards, pending NG pool), so it must stay reserved to the
        aggregation paths, which run with the ``mes_from_pass_log_aggregation``
        context key. ``readonly`` only decorates the view: without this strip a
        plain create / write (RPC, import) could forge the exemption."""
        if 'is_aggregated_from_pass' in vals and not self.env.context.get('mes_from_pass_log_aggregation'):
            del vals['is_aggregated_from_pass']

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('mes.work.report') or _('New')
            self._mes_strip_aggregated_flag(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._mes_strip_aggregated_flag(vals)
        return super().write(vals)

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

    @api.depends('qty_good', 'qty_ng', 'qty_scrap')
    def _compute_oee_quality(self):
        for rep in self:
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

    @api.depends('mo_id', 'mo_id.product_qty', 'node_id', 'state')
    def _compute_remaining_report_qty(self):
        for rep in self:
            if rep.mo_id:
                reported = self._get_mo_reported_qty(rep.mo_id, rep.node_id)
                rep.remaining_report_qty = max(0.0, rep.mo_id.product_qty - reported)
            else:
                rep.remaining_report_qty = 0.0

    @api.model
    def _get_mo_reported_qty(self, mo, node=False):
        """Good + scrap qty already confirmed by the work reports of the MO.

        When a process node is given, only the reports of that node are
        counted: each operation of the route gets its own quantity budget
        equal to the order quantity, so a report on a later operation is
        not blocked by reports already confirmed on earlier operations."""
        domain = [
            ('mo_id', '=', mo.id),
            ('state', '=', 'confirmed'),
        ]
        if node:
            domain.append(('node_id', '=', node.id))
        confirmed = self.search(domain)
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
        # Only hand-entered rework reports consume the pool. Aggregated rework
        # reports are backed by real re-pass scans (circled re-runs included),
        # which are not NG repairs: letting them deduct from the pool would
        # starve the hand-entered path the pool is meant to bound.
        rework_resolved = sum(
            r.qty_good + r.qty_scrap
            for r in confirmed.filtered(
                lambda r: r.report_type == 'rework' and not r.is_aggregated_from_pass)
        )
        return max(0.0, normal_ng - rework_resolved)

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

    @api.depends('node_id', 'start_time')
    def _compute_piece_unit_price(self):
        """Header display of the process unit price: the same source the
        operator lines default from (rate version in force on the report
        date, falling back to the node price)."""
        for rep in self:
            rate = rep._piece_rate()
            rep.piece_unit_price = rate.price if rate else (
                rep.node_id.piece_unit_price or 0.0)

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
        """Instant feedback while typing quantities: the confirmed good +
        scrap total of the order plus this report may not exceed the order
        quantity."""
        for rep in self:
            if rep.state != 'draft' or rep.is_aggregated_from_pass or not rep.mo_id:
                continue
            plan = rep.mo_id.product_qty
            total = rep.qty_good + rep.qty_scrap
            reported = self._get_mo_reported_qty(rep.mo_id, rep.node_id)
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
        the confirmed good + scrap total of the order's work reports may not
        exceed the order quantity."""
        for rep in self:
            if rep.state != 'confirmed' or rep.is_aggregated_from_pass or not rep.mo_id:
                continue
            reported = self._get_mo_reported_qty(rep.mo_id, rep.node_id)
            if reported - rep.mo_id.product_qty > 1e-6:
                raise ValidationError(_(
                    'Confirmed good + scrap qty (%(reported)s) of order %(mo)s '
                    'exceeds the order quantity %(plan)s.',
                    reported=reported,
                    mo=rep.mo_id.display_name,
                    plan=rep.mo_id.product_qty,
                ))

    def action_confirm(self):
        now = fields.Datetime.now()
        for rep in self:
            if rep.state != 'draft':
                continue
            total_qty = rep.qty_good + rep.qty_ng + rep.qty_scrap
            if total_qty <= 0:
                raise UserError(_('Please enter at least one quantity before confirming report %s.', rep.name))
            # Qty budget: cumulative confirmed good + scrap of the order plus
            # this report may not exceed the order qty.
            if not rep.is_aggregated_from_pass and rep.mo_id:
                plan = rep.mo_id.product_qty
                reported = self._get_mo_reported_qty(rep.mo_id, rep.node_id)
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
            # Pending NG pool: only hand-entered rework reports are bound by
            # it; rework reports aggregated from pass logs are backed by real
            # scans (each rework pass is an actual SN passing the node), so
            # they are exempt.
            if rep.report_type == 'rework' and not rep.is_aggregated_from_pass:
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
        if any(r.is_aggregated_from_pass for r in self):
            raise UserError(_(
                'Reports aggregated from pass logs cannot be reset to draft (a '
                'hand edit would keep the aggregation exemptions). Cancel the '
                'report instead: cancelling releases its pass logs so the '
                'aggregation can be run again.'))
        self.write({'state': 'draft'})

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
    def _resolve_pass_log_team(self, logs, workcenter_id, team_id=False):
        """Resolve ``(team_id, allocation mode)`` for reports aggregated from
        pass logs. Team-agnostic fallback: mes_core alone has no production
        teams, the hook is overridden by the production team module."""
        return False, 'weight'

    @api.model
    def _load_pass_log_team_lines(self, rep):
        """Populate the operator lines of an aggregated report from its team.

        Empty fallback: overridden by the production team module.
        """
        return None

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
        team_id, alloc_mode = self._resolve_pass_log_team(logs, workcenter_id, team_id)

        # Confirmation retests (PASS re-uploads at the same node) are traceability-only:
        # mark them reported so they stop resurfacing, but keep them out of both buckets --
        # no work report line, no MO output, no piece-rate pay.
        retest_logs = logs.filtered(lambda l: l.is_retest)
        if retest_logs:
            retest_logs.sudo().write({'reported': True})
            logs = logs - retest_logs
            if not logs:
                return self.env['mes.work.report']

        normal_logs = logs.filtered(lambda l: not l.is_rework)
        rework_logs = logs.filtered(lambda l: l.is_rework)
        created = self.env['mes.work.report']

        for report_type, bucket_logs in (('normal', normal_logs), ('rework', rework_logs)):
            if not bucket_logs:
                continue
            qty_good, qty_ng, qty_scrap = self._aggregate_pass_log_qty(bucket_logs)
            vals = {
                'mo_id': mo_id,
                'node_id': node_id,
                'workcenter_id': workcenter_id,
                'allocation_mode': alloc_mode,
                'report_type': report_type,
                'shift': shift,
                'start_time': start_time,
                'end_time': end_time,
                'qty_good': qty_good,
                'qty_ng': qty_ng,
                'qty_scrap': qty_scrap,
                'is_aggregated_from_pass': True,
            }
            if team_id:
                # the team field only exists when the team module is installed
                vals['team_id'] = team_id
            rep = self.with_context(mes_from_pass_log_aggregation=True).create(vals)
            self._load_pass_log_team_lines(rep)
            # Least-privilege sudo: operators lack write access on mes.pass.log directly.
            bucket_logs.sudo().write({'reported': True, 'work_report_id': rep.id})
            created |= rep
        return created


QTY_CALC_MODES = [
    ('qty', 'By Quantity'),
    ('weight', 'Split by Weight'),
]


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
    wage_type = fields.Selection(
        [
            ('piece', 'Piece Rate'),
            ('hourly', 'Hourly'),
        ],
        string='Wage Type',
        default='piece',
        required=True,
        help='Wage category of the operator line: piece rate or hourly.',
    )
    qty_calc_mode = fields.Selection(
        QTY_CALC_MODES,
        string='Qty Calc Mode',
        default='qty',
        required=True,
        help='How the operator line piece amount is computed from the reported '
             'quantity: by quantity (amount = qty x unit price) or split by '
             'weight (amount = qty x unit price x weight%).',
    )
    weight = fields.Float(
        string='Weight (%)',
        default=0.0,
        digits=(16, 3),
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
        default=0.0,
        help='Quantity this operator did of the good quantity reported by '
             'the report. The piece amount is computed from this quantity '
             '(qty x unit price x rate factor, x the operator weight as '
             'well for weight-split lines). The operators of one report '
             'share the reported good quantity: the batch wizard splits it '
             'across them by their weights (By Quantity mode) or gives '
             'every row the whole quantity and splits the amount by weight '
             '(Split by Weight mode).',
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
        help='Piece amount = operator qty x unit price x rate factor, x the '
             'operator weight as well for lines split by weight.',
    )
    piece_rate_factor = fields.Float(
        string='Piece Rate Factor',
        digits=(16, 3),
        default=1.0,
        help='Multiplier for piece-rate payroll. Quantity mode and rework '
             'reports keep the default 1.0; ratio (split by weight) batch '
             'reporting stores the pay ratio of the rate version in force on '
             'the report date, so a later ratio change never rewrites the '
             'settled amounts; kept with 3 decimals so a ratio such as '
             '0.4 stays exact.',
    )

    @api.depends('piece_qty', 'piece_unit_price', 'piece_rate_factor',
                 'weight', 'qty_calc_mode',
                 'report_id.line_ids.piece_qty',
                 'report_id.line_ids.piece_unit_price',
                 'report_id.line_ids.piece_rate_factor',
                 'report_id.line_ids.weight',
                 'report_id.line_ids.qty_calc_mode')
    def _compute_piece_amount(self):
        """Crew amounts of one report are settled as a whole: the process
        amount (rounded to cents) is shared across the operator lines by
        their shares, so the amounts add up to the process amount and no
        cent is lost between the rows (largest-remainder split, ties from
        the last row to the first).

        By quantity the process amount is the sum of the row amounts; by
        ratio (weight mode) it is good qty x unit price x the pay ratio —
        the weights (which total 100% on a valid report) share that amount
        proportionally, so a row with 20% of the weights gets 20% of the
        process amount whatever the other rows carry."""
        groups = {}
        for line in self:
            key = line.report_id
            groups.setdefault(key, self.env['mes.work.report.line'])
            groups[key] |= line
        for lines in groups.values():
            shares = [
                line.piece_qty * line.piece_unit_price * line.piece_rate_factor * (
                    line.weight / 100.0 if line.qty_calc_mode == 'weight' else 1.0)
                for line in lines
            ]
            total = sum(shares)
            if lines[0].qty_calc_mode == 'weight':
                weight_total = sum(lines.mapped('weight')) / 100.0
                if weight_total > 0.0:
                    total = total / weight_total
            amounts = distribute_cents(total, shares)
            for line, amount in zip(lines, amounts):
                line.piece_amount = amount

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

