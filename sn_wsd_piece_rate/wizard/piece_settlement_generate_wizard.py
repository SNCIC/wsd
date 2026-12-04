from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class PieceSettlementGenerateWizard(models.TransientModel):
    """日报工工作台（report-daily-workbench，原「从报工生成计件」原地升级；
    report-daily-price-inline 简化为单页签）。

    单页签「待报工」（report_line_ids）：活跃报工单私有路线上的工序行，录
    OK/NG/报废、人员分配与单价（已配价只读、未配价现填即建主数据），
    action_submit_reports 在一个事务内逐行调 report_operation_qty（五道闸
    原样），任一行被拦整批不落库并指明行与原因；提交后尽力自动生成计件
    草稿。原「待分配」页签已删：残留（关账月/终端行/作废重开）改在报工
    台账列表勾选后批量生成（sn.wsd.mes.operation.report
    .action_generate_piece_settlement）。
    """
    _name = 'sn.wsd.piece.settlement.generate.wizard'
    _description = 'Generate Piece Settlements from Reports'

    mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='MES Order')
    workshop_id = fields.Many2one(
        'sn.mrp.workshop', string='Workshop',
        help='Filter the To Report tab by workshop.')
    production_line_id = fields.Many2one(
        'sn.mrp.production.line', string='Production Line',
        domain="[('workshop_id', '=', workshop_id)]",
        help='Filter the To Report tab by production line.')
    report_line_ids = fields.One2many(
        'sn.wsd.piece.report.wizard.line', 'wizard_id',
        string='To Report')
    active_line_id = fields.Many2one(
        'sn.wsd.piece.report.wizard.line', string='Editing Line',
        ondelete='cascade',
        help='Line selected by clicking its operation in the list: the '
             'detail panel below records everything (quantities, price, '
             'team, participants with explicit ratio locks).')
    active_line_team_id = fields.Many2one(
        'sn.mrp.team', related='active_line_id.team_id', readonly=False,
        string='Team')
    active_line_qty_ok = fields.Float(
        related='active_line_id.qty_ok', readonly=False,
        string='OK Quantity')
    active_line_qty_ng = fields.Float(
        related='active_line_id.qty_ng', readonly=False,
        string='NG Quantity')
    active_line_qty_scrap = fields.Float(
        related='active_line_id.qty_scrap', readonly=False,
        string='Scrap Quantity')
    active_line_scrap_reason_id = fields.Many2one(
        'sn.wsd.scrap.reason', related='active_line_id.scrap_reason_id',
        readonly=False, string='Scrap Reason')
    active_line_piece_price = fields.Float(
        related='active_line_id.piece_price', string='Unit Price')
    active_line_new_price = fields.Float(
        related='active_line_id.x_new_price', readonly=False,
        string='New Unit Price')
    active_line_ratio_total = fields.Float(
        related='active_line_id.ratio_total', string='Ratio Total')
    active_line_participant_ids = fields.One2many(
        related='active_line_id.participant_ids', readonly=False,
        string='Participants')

    @api.depends_context('lang')
    def _compute_display_name(self):
        """Breadcrumbs otherwise show the raw 'model,id' -- a transient
        wizard has no name field of its own."""
        for wizard in self:
            wizard.display_name = _('Daily Reporting')

    # ------------------------------------------------------------------
    # To Report tab (daily reporting entry)
    # ------------------------------------------------------------------

    @api.onchange('workshop_id', 'production_line_id', 'mes_order_id')
    def _onchange_load_report_lines(self):
        for wizard in self:
            wizard.report_line_ids = [
                (5, 0, 0)] + [
                (0, 0, vals) for vals in wizard._search_report_line_vals()]

    def action_reload_lines(self):
        """Server-side twin of the onchange, called by the menu's server
        action right after create: the wizard and its lines are persisted
        BEFORE the dialog opens, so the per-line object buttons (Fill From
        Team / Split Equally / Reuse Last Allocation) run on real records.
        Object buttons on the virtual rows of an unsaved wizard fail with
        "field wizard_id is missing" -- the client saves the line alone."""
        for wizard in self:
            wizard.report_line_ids = [
                (5, 0, 0)] + [
                (0, 0, vals) for vals in wizard._search_report_line_vals()]

    def _active_report_order_domain(self):
        domain = [
            ('x_manage_mode', '=', 'report'),
            ('state', 'in', ('released', 'picked', 'in_progress')),
        ]
        if self.mes_order_id:
            domain.append(('id', '=', self.mes_order_id.id))
        if self.production_line_id:
            domain.append(('production_line_id', '=', self.production_line_id.id))
        if self.workshop_id:
            domain.append(('x_workshop_id', '=', self.workshop_id.id))
        return domain

    def _search_report_line_vals(self):
        """One wizard line per operation row of every active report-mode
        order matching the workshop / line / order filters, participants
        prefilled (last allocation of the operation, else team normalized)."""
        self.ensure_one()
        Line = self.env['sn.wsd.piece.report.wizard.line']
        orders = self.env['sn.wsd.mes.order'].search(
            self._active_report_order_domain(), order='id asc')
        vals_list = []
        for order in orders:
            for op in order.x_route_operation_ids.sorted('sequence'):
                team = Line._default_team_for(order)
                team_id, participant_commands = Line._participant_prefill(
                    order, op, team)
                vals_list.append({
                    'sequence': op.sequence or 100,
                    'mes_order_id': order.id,
                    'route_operation_id': op.id,
                    'team_id': team_id,
                    'participant_ids': participant_commands,
                })
        return vals_list

    def _ensure_piece_rates(self, lines):
        """report-daily-price-inline: create the typed prices as a new rate
        version, get-or-create so several lines of the same tuple share one
        version and a version already in force always wins over a typed
        value. Runs in the submit transaction, before report_operation_qty:
        the auto-draft hook then resolves the price of the very row just
        created. A rate already used by settlements is closed the day before
        instead of being rewritten."""
        Rate = self.env['sn.wsd.piece.rate'].sudo()
        today = fields.Date.context_today(self)
        for line in lines:
            if line.qty_ok <= 0 or line.piece_price > 0 \
                    or line.x_new_price <= 0:
                continue
            product = line.mes_order_id.product_id
            operation = line.route_operation_id.operation_id
            # The first line of the batch that types a price wins: a version
            # already in force (created by a previous line in this same
            # submit) is kept as-is.
            if Rate._rate_for(line.company_id, product, operation, today):
                continue
            Rate._ensure_version(
                line.company_id, product, operation, line.x_new_price,
                date=today)

    def action_active_fill_from_team(self):
        """Detail panel button: fill the selected line's participants from
        its team (member ratios normalized, locks cleared)."""
        self.ensure_one()
        self.active_line_id.action_fill_from_team()

    def action_active_equal_split(self):
        """Detail panel button: equal split of the selected line's
        participants, locks cleared."""
        self.ensure_one()
        self.active_line_id.action_equal_split()

    def action_submit_reports(self):
        """Whole-batch validation first (price + allocation + quantities),
        then typed prices land in the rate table, then one transaction:
        one report_operation_qty per line (all five gates unchanged). Any
        rejection rolls the whole batch back and names the line.

        The onchange preloads every reportable operation row as a
        reference: rows the clerk never filled keep zero quantities and
        are skipped, so an untouched row never blocks the batch."""
        self.ensure_one()
        lines = self.report_line_ids.filtered(
            lambda l: l.qty_ok or l.qty_ng or l.qty_scrap)
        if not lines:
            raise UserError(_(
                'Enter at least one positive quantity on a line before '
                'submitting.'))
        count = self._submit_report_lines(lines)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _('Daily Reporting'),
                'message': _(
                    '%(count)s operation report(s) submitted.',
                    count=count),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def _submit_report_lines(self, lines):
        """Shared submit core (form button + OWL workbench): whole-batch
        validation, typed prices into the rate table, then one
        transaction of report_operation_qty per line. Returns the number
        of landed operation reports; raises with the offending line."""
        lines = lines.filtered(lambda l: l.qty_ok or l.qty_ng or l.qty_scrap)
        for index, line in enumerate(lines, start=1):
            try:
                line._validate_for_submit()
            except (UserError, ValidationError) as exc:
                raise ValidationError(_(
                    'Line %(index)s (order %(order)s, operation %(op)s): '
                    '%(reason)s', index=index,
                    order=line.mes_order_id.name,
                    op=line.route_operation_id.display_label,
                    reason=str(exc))) from exc
        self._ensure_piece_rates(lines)
        created = self.env['sn.wsd.mes.operation.report']
        for index, line in enumerate(lines, start=1):
            try:
                created |= line.mes_order_id.report_operation_qty(
                    line.route_operation_id, line.qty_ok,
                    qty_ng=line.qty_ng, qty_scrap=line.qty_scrap,
                    scrap_reason=line.scrap_reason_id,
                    participant_vals=[{
                        'employee_id': p.employee_id.id,
                        'performance_ratio': p.performance_ratio,
                        'sequence': p.sequence,
                    } for p in line.participant_ids.sorted('sequence')],
                    team_id=line.team_id.id)
            except (UserError, ValidationError) as exc:
                raise ValidationError(_(
                    'Line %(index)s (order %(order)s, operation %(op)s) was '
                    'rejected: %(reason)s', index=index,
                    order=line.mes_order_id.name,
                    op=line.route_operation_id.display_label,
                    reason=str(exc))) from exc
        return len(created)

    # ------------------------------------------------------------------
    # OWL workbench API (2026-11-01): payload in, payload out -- all
    # editing lives in the client; every gate stays server-side
    # ------------------------------------------------------------------

    @api.model
    def get_workbench_data(self, workshop_id=False,
                           production_line_id=False, mes_order_id=False):
        """Snapshot for the OWL workbench: one editable dict per active
        report-mode operation (progress, price, prefilled crew) plus the
        pickers (teams with member weights, scrap reasons). Built on real
        transient lines so every compute (quota, sequence lock, price,
        prefill) is the exact same code path as the form."""
        wizard = self.create({
            'workshop_id': workshop_id or False,
            'production_line_id': production_line_id or False,
            'mes_order_id': mes_order_id or False,
        })
        wizard.action_reload_lines()
        lines = []
        for line in wizard.report_line_ids:
            lines.append({
                'mes_order_id': line.mes_order_id.id,
                'order_name': line.mes_order_id.name,
                'workshop': line.workshop_id.name or '',
                'production_line': line.production_line_id.name or '',
                'route_operation_id': line.route_operation_id.id,
                'operation': line.route_operation_id.display_label,
                'planned_qty': line.planned_qty,
                'reported_qty': line.reported_qty,
                'remaining_qty': line.remaining_qty,
                'sequence_locked': line.sequence_locked,
                'piece_price': line.piece_price,
                'team_id': line.team_id.id or False,
                'team_name': line.team_id.name or '',
                'qty_ok': 0.0,
                'qty_ng': 0.0,
                'qty_scrap': 0.0,
                'scrap_reason_id': False,
                'x_new_price': 0.0,
                'participants': [{
                    'employee_id': p.employee_id.id,
                    'employee_name': p.employee_id.name,
                    'employee_code': p.employee_code or '',
                    'performance_ratio': p.performance_ratio,
                    'x_ratio_locked': False,
                } for p in line.participant_ids.sorted('sequence')],
            })
        Team = self.env['sn.mrp.team']
        teams = [{
            'id': team.id,
            'name': team.name,
            'line_id': team.production_line_id.id or False,
            'members': [{
                'employee_id': m.employee_id.id,
                'employee_name': m.employee_id.name,
                'employee_code': m.employee_code or '',
                'weight': m.performance_ratio,
            } for m in team.member_ids],
        } for team in Team.search([('active', '=', True)])]
        reasons = [{
            'id': reason.id,
            'name': reason.name,
        } for reason in self.env['sn.wsd.scrap.reason'].search([])]
        return {'lines': lines, 'teams': teams, 'scrap_reasons': reasons}

    @api.model
    def submit_workbench(self, lines_payload):
        """Submit the OWL workbench batch: materialize the client edits as
        transient lines and run the shared submit core (validation, rate
        creation, five gates, auto piece drafts)."""
        if not lines_payload:
            raise UserError(_('Nothing to submit.'))
        Line = self.env['sn.wsd.piece.report.wizard.line']
        wizard = self.create({})
        vals_list = []
        for payload in lines_payload:
            vals_list.append({
                'wizard_id': wizard.id,
                'mes_order_id': payload['mes_order_id'],
                'route_operation_id': payload['route_operation_id'],
                'qty_ok': payload.get('qty_ok') or 0.0,
                'qty_ng': payload.get('qty_ng') or 0.0,
                'qty_scrap': payload.get('qty_scrap') or 0.0,
                'scrap_reason_id': payload.get('scrap_reason_id') or False,
                'x_new_price': payload.get('x_new_price') or 0.0,
                'team_id': payload.get('team_id') or False,
                'participant_ids': [(0, 0, {
                    'employee_id': p['employee_id'],
                    'performance_ratio': p['performance_ratio'],
                    'x_ratio_locked': bool(p.get('x_ratio_locked')),
                    'sequence': 10 * (index + 1),
                }) for index, p in enumerate(payload.get('participants')
                                             or [])],
            })
        lines = Line.create(vals_list)
        return wizard._submit_report_lines(lines)
