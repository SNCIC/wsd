# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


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

    def _allocate_team_lines(self):
        """Distribute machine_hours and qty_good across line_ids with zero rounding drift."""
        for rep in self:
            lines = rep.line_ids
            if not lines:
                continue
            mode = rep.allocation_mode or 'equal'
            if mode == 'hours':
                weights = [max(l.work_hours, 0.0) for l in lines]
                if sum(weights) <= 0:
                    weights = [1.0] * len(lines)
            elif mode == 'weight':
                weights = [max(l.weight or 1.0, 0.0) for l in lines]
            else:
                weights = [1.0] * len(lines)

            total_w = sum(weights) or 1.0
            remaining_qty = round(rep.qty_good, 4)
            default_hours = rep.machine_hours if rep.machine_hours > 0 else 0.0

            for idx, (line, w) in enumerate(zip(lines, weights)):
                if idx == len(lines) - 1:
                    share_qty = round(remaining_qty, 4)
                else:
                    share_qty = round(rep.qty_good * (w / total_w), 4)
                    remaining_qty = round(remaining_qty - share_qty, 4)
                vals = {'piece_qty': share_qty}
                if mode != 'hours' and line.work_hours <= 0 and default_hours > 0:
                    vals['work_hours'] = round(default_hours, 4)
                line.write(vals)

    def action_load_team_members(self):
        """Populate line_ids from team_id active members and run allocation."""
        for rep in self:
            if not rep.team_id:
                raise UserError(_('Please select a Production Team first.'))
            active_members = rep.team_id.member_ids.filtered('active')
            if not active_members:
                raise UserError(_('Team %s has no active on-duty members.', rep.team_id.name))
            rep.line_ids.unlink()
            factor = 0.0 if rep.report_type == 'rework' else 1.0
            node_unit_price = rep.node_id.piece_unit_price or 0.0
            self.env['mes.work.report.line'].create([
                {
                    'report_id': rep.id,
                    'employee_id': m.employee_id.id,
                    'weight': m.weight,
                    'work_hours': rep.machine_hours or 0.0,
                    'piece_rate_factor': factor,
                    'piece_unit_price': node_unit_price,
                }
                for m in active_members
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
            elif rep.line_ids and all(l.piece_qty == 0 for l in rep.line_ids) and rep.qty_good > 0:
                rep._allocate_team_lines()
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
    weight = fields.Float(string='Weight', default=1.0)
    work_hours = fields.Float(string='Work Hours', default=0.0)
    piece_qty = fields.Float(string='Piece Qty', default=0.0)
    piece_unit_price = fields.Float(
        string='Unit Price',
        digits='Product Price',
        default=0.0,
        help='Piece-rate unit price defaulted from the process node of the work report.',
    )
    piece_amount = fields.Float(
        string='Piece Amount',
        digits='Product Price',
        compute='_compute_piece_amount',
        store=True,
        help='Piece amount = piece qty x unit price x piece rate factor.',
    )
    piece_rate_factor = fields.Float(
        string='Piece Rate Factor',
        default=1.0,
        help='Multiplier for piece-rate payroll (e.g. 0.0 or 0.5 for rework reports).',
    )

    @api.depends('piece_qty', 'piece_unit_price', 'piece_rate_factor')
    def _compute_piece_amount(self):
        for line in self:
            line.piece_amount = line.piece_qty * line.piece_unit_price * line.piece_rate_factor

    @api.onchange('report_id')
    def _onchange_report_id(self):
        """Default the line unit price from the report's process node when added manually."""
        for line in self:
            if line.report_id and line.report_id.node_id:
                line.piece_unit_price = line.report_id.node_id.piece_unit_price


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
