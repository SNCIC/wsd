# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.mes_core.models.mes_work_report import QTY_CALC_MODES
from odoo.addons.mes_team.models.mes_team import (
    WEIGHT_TOLERANCE,
    WEIGHT_TOTAL,
    equal_split_weights,
)

ALLOCATION_MODES = [
    ('equal', 'Equal Split by Headcount'),
    ('weight', 'Proportional by Member Weight'),
    ('hours', 'Proportional by Worked Hours'),
]

SHIFTS = [
    ('day', 'Day Shift'),
    ('night', 'Night Shift'),
    ('mid', 'Mid Shift'),
]


def _trim_line_qty(line, cap):
    """Trim a report line total (good, then ng, then scrap) down to ``cap``.

    Good is trimmed first: it is the auto-filled flow quantity, while ng
    and scrap are explicit operator input. Returns True when trimmed.
    """
    total = line.qty_good + line.qty_ng + line.qty_scrap
    if total <= cap + 1e-6:
        return False
    excess = total - max(cap, 0.0)
    for fname in ('qty_good', 'qty_ng', 'qty_scrap'):
        if excess <= 1e-9:
            break
        current = line[fname]
        if current <= 0.0:
            continue
        if current > excess:
            line[fname] = current - excess
            excess = 0.0
        else:
            line[fname] = 0.0
            excess -= current
    return True


class MesBatchWorkReportWizard(models.TransientModel):
    _name = 'mes.batch.work.report.wizard'
    _description = 'MES Batch Work Report Wizard'

    mo_ids = fields.Many2many(
        'mrp.production',
        string='Manufacturing Orders',
        required=True,
        domain="[('state', 'in', ['confirmed', 'progress', 'to_close']), ('mes_route_id', '!=', False)]",
    )
    company_id = fields.Many2one(
        'res.company',
        default=lambda self: self.env.company,
        required=True,
    )
    route_id = fields.Many2one('mes.route', string='MES Route', readonly=True)
    team_id = fields.Many2one(
        'mes.team',
        string='Default Team (applies to all lines)',
        domain="[('company_id', 'in', [company_id, False])]",
        help='Batch default: picking a team fills the team, allocation mode and '
             'shift of every order line, and rebuilds the employee allocation. '
             'Each line can still be changed afterwards.',
    )
    allocation_mode = fields.Selection(
        ALLOCATION_MODES,
        string='Allocation Mode',
        default='weight',
        required=True,
    )
    qty_calc_mode = fields.Selection(
        QTY_CALC_MODES,
        string='Qty Calc Mode',
        default='qty',
        required=True,
        help='How the operator piece amount is derived from the reported good '
             'quantity, for every order of this batch: by quantity (amount = '
             'qty x unit price) or split by weight (amount = qty x unit price '
             'x operator weight%). One mode per wizard: report orders needing '
             'the other mode in a separate wizard.',
    )
    shift = fields.Selection(
        SHIFTS,
        string='Shift',
        default='day',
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
    )
    start_time = fields.Datetime(string='Start Time', default=fields.Datetime.now, required=True)
    end_time = fields.Datetime(string='End Time', default=fields.Datetime.now)
    line_ids = fields.One2many(
        'mes.batch.work.report.line',
        'wizard_id',
        string='Orders',
    )
    employee_line_ids = fields.One2many(
        'mes.batch.work.report.employee',
        'wizard_id',
        string='Employees',
    )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @api.model
    def _mes_open_wizard_action(self):
        """Menu entry: create an empty wizard and open it as a full page."""
        wizard = self.create({})
        return {
            'name': _('批量报工'),
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def _mes_batch_nodes(self, route):
        """All reportable (non-repair) operations of the route, in process order."""
        nodes = route.node_ids.filtered(lambda node: node.node_type != 'repair')
        return nodes.sorted(lambda node: (node.sequence, node.id))

    @staticmethod
    def _mes_is_pass_node(node):
        return bool(node and node.track_mode in ('sn_pass', 'lot_pass'))

    @staticmethod
    def _mes_pass_log_qty(log):
        """Effective (good, ng, scrap) quantities of a single pass log."""
        good = float(log.qty_good or 0.0)
        ng = float(log.qty_ng or 0.0)
        scrap = float(log.qty_scrap or 0.0)
        if good == 0.0 and ng == 0.0 and scrap == 0.0:
            if log.result == 'pass':
                good = 1.0
            elif log.result == 'fail':
                ng = 1.0
        return good, ng, scrap

    def _mes_unreported_pass_logs(self, mo, node, report_type=None):
        """Unreported non-panel pass logs for ``mo`` / ``node`` in FIFO order.

        Confirmation retests (is_retest) are traceability-only and never reportable."""
        if not mo or not node:
            return self.env['mes.pass.log']
        rtype = report_type or self.report_type or 'normal'
        return self.env['mes.pass.log'].search([
            ('mo_id', '=', mo.id),
            ('node_id', '=', node.id),
            ('unit_id.unit_type', '!=', 'panel'),
            ('reported', '=', False),
            ('is_rework', '=', rtype == 'rework'),
            ('is_retest', '=', False),
        ], order='pass_time asc, id asc')

    def _mes_unreported_pass_qty(self, mo, node, report_type=None):
        """Total unreported (good, ng, scrap) quantities from pass logs."""
        logs = self._mes_unreported_pass_logs(mo, node, report_type=report_type)
        good = ng = scrap = 0.0
        for log in logs:
            g, n, s = self._mes_pass_log_qty(log)
            good += g
            ng += n
            scrap += s
        return good, ng, scrap

    def _mes_select_pass_logs_to_consume(self, mo, node, qty_good, qty_ng, qty_scrap):
        """Pick unreported pass logs in FIFO order matching the requested quantities."""
        logs = self._mes_unreported_pass_logs(mo, node)
        rem_good = float(qty_good or 0.0)
        rem_ng = float(qty_ng or 0.0)
        rem_scrap = float(qty_scrap or 0.0)
        selected = self.env['mes.pass.log']
        for log in logs:
            if rem_good <= 1e-6 and rem_ng <= 1e-6 and rem_scrap <= 1e-6:
                break
            g, n, s = self._mes_pass_log_qty(log)
            if g <= 0.0 and n <= 0.0 and s <= 0.0:
                continue
            if (
                g <= rem_good + 1e-6
                and n <= rem_ng + 1e-6
                and s <= rem_scrap + 1e-6
                and (
                    (g > 0.0 and rem_good > 1e-6)
                    or (n > 0.0 and rem_ng > 1e-6)
                    or (s > 0.0 and rem_scrap > 1e-6)
                )
            ):
                selected |= log
                rem_good = max(0.0, rem_good - g)
                rem_ng = max(0.0, rem_ng - n)
                rem_scrap = max(0.0, rem_scrap - s)
        if rem_good > 1e-6 or rem_ng > 1e-6 or rem_scrap > 1e-6:
            raise UserError(_(
                'Cannot match unreported pass logs for %(mo)s / %(node)s '
                'without splitting a single lot pass log (remaining unmatched: '
                'good %(g)g / NG %(n)g / scrap %(s)g). Please report quantities '
                'that align with complete pass log records.',
                mo=mo.display_name,
                node=node.display_name,
                g=max(0.0, rem_good),
                n=max(0.0, rem_ng),
                s=max(0.0, rem_scrap),
            ))
        return selected

    def _mes_check_pass_node_caps(self, lines):
        """Forbid negative or over-reported quantities on sn_pass / lot_pass lines."""
        for line in self.line_ids:
            if not self._mes_is_pass_node(line.node_id):
                continue
            if line.qty_good < -1e-6 or line.qty_ng < -1e-6 or line.qty_scrap < -1e-6:
                raise UserError(_(
                    'Quantities on %(mo)s / %(node)s cannot be negative.',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                ))
        for line in lines:
            if not self._mes_is_pass_node(line.node_id):
                continue
            mo = line.mo_id._origin or line.mo_id
            max_good, max_ng, max_scrap = self._mes_unreported_pass_qty(mo, line.node_id)
            if (
                line.qty_good - max_good > 1e-6
                or line.qty_ng - max_ng > 1e-6
                or line.qty_scrap - max_scrap > 1e-6
            ):
                raise UserError(_(
                    'Over-report prevented on pass operation %(mo)s / %(node)s: '
                    'entered (good %(g)g / NG %(n)g / scrap %(s)g) exceeds '
                    'unreported pass logs (good %(mg)g / NG %(mn)g / scrap %(ms)g).',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                    g=line.qty_good,
                    n=line.qty_ng,
                    s=line.qty_scrap,
                    mg=max_good,
                    mn=max_ng,
                    ms=max_scrap,
                ))

    def _mes_validate_mos(self, mos):
        if not mos:
            raise UserError(_('Please select at least one manufacturing order.'))
        invalid = mos.filtered(
            lambda mo: mo.state not in ('confirmed', 'progress', 'to_close') or not mo.mes_route_id
        )
        if invalid:
            raise UserError(_(
                'Batch work report is only available on confirmed or in-progress '
                'orders with an MES route: %s',
                ', '.join(invalid.mapped('name')[:5]),
            ))
        if len(mos.company_id) > 1:
            raise UserError(_('Selected manufacturing orders must belong to the same company.'))
        routes = mos.mapped('mes_route_id')
        if len(routes) > 1:
            raise UserError(_('Selected manufacturing orders must use the same MES route.'))
        return routes

    def _mes_chain_upstream_cap(self, mo, node, extra_lines=()):
        """Good-output cap a line of ``node`` may carry, or None.

        The cap is the smallest cumulative good output of the reported
        ancestors of ``node`` for the MO (confirmed reports + the wizard
        lines). An ancestor without any report for the MO is opaque: it
        does not cap (multi-MO wizards report one MO per node anyway).
        """
        ancestors = self._mes_node_ancestors(node)
        if not ancestors:
            return None
        mos = [mo] if mo else []
        caps = []
        for ancestor in ancestors:
            ancestor_total = 0.0
            has_data = False
            for current_mo in mos:
                reports = self.env['mes.work.report'].search([
                    ('mo_id', '=', current_mo.id),
                    ('node_id', '=', ancestor.id),
                    ('state', '=', 'confirmed'),
                ])
                if reports:
                    has_data = True
                    ancestor_total += sum(reports.mapped('qty_good'))
            for line in extra_lines:
                line_mo = line.mo_id._origin or line.mo_id
                if line.node_id == ancestor and (not mo or line_mo == mo):
                    has_data = True
                    ancestor_total += line.qty_good
            if has_data:
                caps.append(ancestor_total)
        return min(caps) if caps else None

    def _mes_node_ancestors(self, node):
        """All upstream nodes of ``node`` on 'pass' edges (any node type)."""
        if not node.route_id:
            return self.env['mes.route.node']
        upstream_map = {}
        for edge in node.route_id.edge_ids:
            if edge.condition_type == 'pass':
                upstream_map.setdefault(edge.to_node_id.id, []).append(
                    edge.from_node_id)
        ancestors = set()
        queue = [node.id]
        seen = {node.id}
        while queue:
            current = queue.pop()
            for parent in upstream_map.get(current, []):
                if parent.id not in seen:
                    seen.add(parent.id)
                    ancestors.add(parent.id)
                    queue.append(parent.id)
        return node.browse(ancestors)

    def _mes_line_vals(self, mo, node):
        reported = self.env['mes.work.report']._get_mo_reported_qty(mo, node)
        remaining = max(0.0, mo.product_qty - reported)
        if self._mes_is_pass_node(node):
            logs = self._mes_unreported_pass_logs(mo, node)
            good = ng = scrap = 0.0
            for log in logs:
                g, n, s = self._mes_pass_log_qty(log)
                good += g
                ng += n
                scrap += s
            if self.report_type != 'rework':
                good = min(good, remaining)
                upstream_cap = self._mes_chain_upstream_cap(mo, node, extra_lines=())
                if upstream_cap is not None and upstream_cap < good:
                    good = upstream_cap
            wc_id = node.workcenter_ids[:1].id
            if not wc_id and logs:
                wc_id = logs[0].workcenter_id.id
            return {
                'mo_id': mo.id,
                'node_id': node.id,
                'workcenter_id': wc_id,
                'qty_good': good,
                'qty_ng': ng,
                'qty_scrap': scrap,
                'team_id': self.team_id.id if self.team_id else False,
                'allocation_mode': self.allocation_mode,
                'qty_calc_mode': self.qty_calc_mode,
                'shift': self.shift,
            }
        # The default of a downstream line is also capped by the upstream
        # confirmed good output: nothing may flow past a short operation.
        upstream_cap = self._mes_chain_upstream_cap(mo, node, extra_lines=())
        if upstream_cap is not None and upstream_cap < remaining:
            remaining = upstream_cap
        return {
            'mo_id': mo.id,
            'node_id': node.id,
            'workcenter_id': node.workcenter_ids[:1].id,
            'qty_good': remaining,
            'team_id': self.team_id.id if self.team_id else False,
            'allocation_mode': self.allocation_mode,
            'qty_calc_mode': self.qty_calc_mode,
            'shift': self.shift,
        }

    def _mes_origin_mos(self):
        """Database records behind the order selection.

        The x2many values of a ``new()`` wizard are in-memory copies whose
        ``state`` falls back to the field default (draft); validating or
        building lines from them wrongly rejects confirmed orders.
        """
        return self.mo_ids._origin

    def _mes_apply_team_to_lines(self):
        for line in self.line_ids:
            line.team_id = self.team_id
            line.allocation_mode = self.allocation_mode
            line.qty_calc_mode = self.qty_calc_mode
            line.shift = self.shift

    def _mes_rebuild_employees(self, lines=None):
        """Rebuild the employee allocation of ``lines`` from their team.

        A line without team (or whose team has no on-duty member) simply gets
        no employee row: the report is then created without operator lines.

        During onchange the wizard (and its lines) are virtual records: the
        rows are then rebuilt in memory via one2many commands instead of
        hitting the database with ``wizard_id``/``line_id`` set to NewIds
        (which used to raise NOT NULL on ``wizard_id``).
        """
        lines = self.line_ids if lines is None else lines
        if not lines:
            return
        vals_list = []
        for line in lines:
            members = line.team_id.member_ids.filtered('active')
            if not members:
                continue
            rate, price, factor = line._mes_rate_and_price()
            for member in members:
                vals_list.append({
                    'wizard_id': self.id,
                    'line_id': line.id,
                    'employee_id': member.employee_id.id,
                    'qty': line.qty_good or 0.0,
                    'weight': member.weight,
                    'weight_fixed': member.weight_fixed,
                    'work_hours': 0.0,
                    'wage_type': 'piece',
                    'piece_unit_price': price,
                    'piece_rate_factor': factor,
                    'node_rate_id': rate.id if rate else False,
                })
        Employee = self.env['mes.batch.work.report.employee']
        if not isinstance(self.id, int):
            # Virtual record (onchange). The client stores the onchange diff
            # in each field's own slot and replays BOTH on save: a create
            # command returned by the wizard-level employee_line_ids *and*
            # by the line-embedded employee_line_ids would create the row
            # twice. So emit deletes on the wizard-level field (the employees
            # page) and let the line-embedded field carry the creates: the
            # embedded spec re-serializes the rows that keep their parents
            # from the rebuild below.
            line_origin_ids = {
                line._origin.id for line in lines if line._origin.id
            }
            keep = []
            commands = []
            for row in self.employee_line_ids:
                row_line_id = row.line_id.id
                if not isinstance(row_line_id, int):
                    row_line_id = row.line_id._origin.id if row.line_id else False
                if row_line_id not in line_origin_ids:
                    keep.append((4, row.id))
                else:
                    commands.append(Command.delete(row.id))
            self.employee_line_ids = commands + keep
            # Create the new rows on each line's own field, so both views of
            # the same rows stay consistent (and the creates travel in the
            # embedded field of the orders list).
            for line in lines:
                line._mes_rebuild_line_employees()
            return
        existing = self.employee_line_ids.filtered(lambda row: row.line_id in lines)
        if existing:
            existing.unlink()
        if vals_list:
            Employee.create(vals_list)

    def _mes_check_employee_weights(self, lines):
        for line in lines:
            rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
            if not rows:
                continue
            total = sum(rows.mapped('weight'))
            if abs(total - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                raise UserError(_(
                    'The operator weights of %(mo)s / %(node)s must add up to '
                    '100%% (current total: %(total)s).',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                    total=f'{total:.3f}',
                ))

    def _mes_check_employee_qty(self, lines):
        """Each operator quantity is capped by the good quantity its line
        reports this time. Operators of one line may each go up to that
        quantity, so their quantities may add up to more than it (500
        reported, one operator 500 and another 300)."""
        for line in lines:
            good = line.qty_good or 0.0
            rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
            for row in rows:
                if row.qty < 0:
                    raise UserError(_(
                        'The quantity of %(employee)s on %(mo)s / %(node)s '
                        'cannot be negative.',
                        employee=row.employee_id.display_name,
                        mo=line.mo_id.display_name,
                        node=line.node_id.display_name,
                    ))
                if row.qty - good > 1e-6:
                    raise UserError(_(
                        'The quantity of %(employee)s on %(mo)s / %(node)s '
                        'cannot exceed the good quantity reported this time '
                        '(%(good)s).',
                        employee=row.employee_id.display_name,
                        mo=line.mo_id.display_name,
                        node=line.node_id.display_name,
                        good=f'{good:.2f}',
                    ))

    def write(self, vals):
        res = super().write(vals)
        # Saving edited rows (web client or API) writes the line values
        # as-is; clamp them against the chain cap right away so a
        # downstream row can never store more than its upstream produced.
        # Trimming only: the skip check runs on submit.
        if 'line_ids' in vals and self.report_type != 'rework':
            self._mes_chain_trim_lines()
        return res

    def _mes_chain_trim_lines(self):
        """Clamp every wizard line against its upstream good output."""
        if self.report_type == 'rework' or not self.line_ids:
            return
        for line in self.line_ids:
            cap = self._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(self.line_ids))
            if cap is not None:
                _trim_line_qty(line, cap)

    def _mes_apply_chain_caps(self, lines):
        """Chain propagation on submit: clamp the lines, then reject a
        report whose upstream produced nothing (skipped operation).

        The skip check inspects the original line quantities *before*
        trimming (a line trimmed to zero proves the operator asked for
        quantity upstream never provided) and scans every wizard line,
        not only the submitted ones.
        """
        skipped = []
        for line in self.line_ids:
            if line.qty_good + line.qty_ng + line.qty_scrap <= 0:
                continue
            cap = self._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(self.line_ids))
            if cap is not None and cap <= 0.0:
                skipped.append(line)
        if skipped:
            details = []
            for line in skipped[:5]:
                ancestors = self._mes_node_ancestors(line.node_id)
                upstream_names = ', '.join(
                    ancestors.mapped('display_name')) or '-'
                details.append(_(
                    '%(mo)s / %(node)s: no upstream good output to work on '
                    '(%(upstream)s). Report the upstream operations first.',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                    upstream=upstream_names,
                ))
            raise UserError(_(
                'Operations cannot be skipped in the process chain:\n%s',
                '\n'.join(details),
            ))
        self._mes_chain_trim_lines()

    # ------------------------------------------------------------------
    # Onchanges
    # ------------------------------------------------------------------
    @api.onchange('mo_ids')
    def _onchange_mo_ids(self):
        self.line_ids = [Command.clear()]
        self.employee_line_ids = [Command.clear()]
        self.route_id = False
        if not self.mo_ids:
            return
        mos = self._mes_origin_mos()
        route = self._mes_validate_mos(mos)
        nodes = self._mes_batch_nodes(route)
        if not nodes:
            raise UserError(_(
                'Route %s has no reportable operation to report.', route.display_name
            ))
        self.route_id = route
        if not self.team_id:
            first_wc = nodes[:1].workcenter_ids[:1]
            if first_wc:
                self.team_id = first_wc.current_team_id
        if self.team_id:
            self.shift = self.team_id.shift
            self.allocation_mode = self.team_id.default_allocation_mode
        self.line_ids = [
            Command.create(self._mes_line_vals(mo, node))
            for mo in mos
            for node in nodes
        ]
        if self.report_type != 'rework':
            self._mes_chain_trim_lines()
        self._mes_rebuild_employees()

    @api.onchange('report_type')
    def _onchange_report_type(self):
        for line in self.line_ids:
            if not self._mes_is_pass_node(line.node_id):
                continue
            mo = line.mo_id._origin or line.mo_id
            vals = self._mes_line_vals(mo, line.node_id)
            line.qty_good = vals['qty_good']
            line.qty_ng = vals['qty_ng']
            line.qty_scrap = vals['qty_scrap']
        if self.report_type != 'rework':
            self._mes_chain_trim_lines()

    @api.onchange('team_id')
    def _onchange_team_id(self):
        if self.team_id:
            self.shift = self.team_id.shift
            self.allocation_mode = self.team_id.default_allocation_mode
        self._mes_apply_team_to_lines()
        self._mes_rebuild_employees()

    @api.onchange('qty_calc_mode')
    def _onchange_qty_calc_mode(self):
        """One calc mode per wizard: push it to every order line. The employee
        rows follow through their related field and their piece amount simply
        recomputes (it depends on the line mode), so no row sync is needed."""
        for line in self.line_ids:
            line.qty_calc_mode = self.qty_calc_mode

    @api.onchange('line_ids.qty_good')
    def _onchange_line_qty_good(self):
        """Keep the employee quantities in step with their line: a row never
        carries more good pieces than its line reports this time. Rows below
        the line quantity are left alone (they may have been split or lowered
        by hand)."""
        for row in self.employee_line_ids:
            line = row.line_id
            if not line:
                continue
            good = line.qty_good or 0.0
            if row.qty - good > 1e-6:
                row.qty = good

    # ------------------------------------------------------------------
    # Employee allocation buttons
    # ------------------------------------------------------------------
    def action_reset_employees(self):
        self.ensure_one()
        self._mes_rebuild_employees()
        return True

    def action_equal_split_employees(self):
        self.ensure_one()
        for line in self.line_ids:
            rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
            if not rows:
                continue
            for row, share in zip(rows, equal_split_weights(WEIGHT_TOTAL, len(rows))):
                row.weight = share
                row.weight_fixed = False
        return True

    def action_cancel(self):
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'mrp.production',
            'view_mode': 'list,form',
            'target': 'current',
        }

    # ------------------------------------------------------------------
    # Submit
    # ------------------------------------------------------------------
    def action_submit(self):
        self.ensure_one()
        route = self._mes_validate_mos(self._mes_origin_mos())
        if not self.route_id:
            self.route_id = route
        lines = self.line_ids.filtered(
            lambda line: line.qty_good + line.qty_ng + line.qty_scrap > 0
        )
        if not lines:
            raise UserError(_('Please enter at least one quantity before submitting.'))
        missing = lines.filtered(lambda line: not line.node_id or not line.workcenter_id)
        if missing:
            raise UserError(_(
                'Please set a process node and a work center on every reported line: %s',
                ', '.join(
                    f'{line.mo_id.display_name} / {line.node_id.display_name or "-"}'
                    for line in missing[:5]
                ),
            ))
        self._mes_check_pass_node_caps(lines)
        self._mes_check_employee_weights(lines)
        self._mes_check_employee_qty(lines)
        self._mes_apply_chain_caps(lines)
        # The caps may have trimmed a line below its operator quantities:
        # clamp the rows to the final line quantity so the report is born
        # consistent with the constraint above.
        for row in self.employee_line_ids:
            line = row.line_id
            good = (line.qty_good or 0.0) if line else 0.0
            if row.qty - good > 1e-6:
                row.qty = good
        # Recompute after the caps may have zeroed some lines.
        lines = self.line_ids.filtered(
            lambda line: line.qty_good + line.qty_ng + line.qty_scrap > 0
        )
        reports = self.env['mes.work.report']
        with self.env.cr.savepoint():
            for line in lines:
                is_pass_node = self._mes_is_pass_node(line.node_id)
                logs_to_consume = self.env['mes.pass.log']
                if is_pass_node:
                    logs_to_consume = self._mes_select_pass_logs_to_consume(
                        line.mo_id,
                        line.node_id,
                        line.qty_good,
                        line.qty_ng,
                        line.qty_scrap,
                    )
                report = self.env['mes.work.report'].with_context(
                    mes_from_pass_log_aggregation=True,
                ).create({
                    'mo_id': line.mo_id.id,
                    'node_id': line.node_id.id,
                    'workcenter_id': line.workcenter_id.id,
                    'team_id': line.team_id.id if line.team_id else False,
                    'allocation_mode': line.allocation_mode,
                    'shift': line.shift,
                    'report_type': self.report_type,
                    'start_time': self.start_time,
                    'end_time': self.end_time,
                    'qty_good': line.qty_good,
                    'qty_ng': line.qty_ng,
                    'qty_scrap': line.qty_scrap,
                    # on a pass node the entered quantities are FIFO-matched
                    # against real unreported pass logs below, so the report
                    # counts as aggregated from them
                    'is_aggregated_from_pass': is_pass_node,
                })
                if logs_to_consume:
                    logs_to_consume.sudo().write({
                        'reported': True,
                        'work_report_id': report.id,
                    })
                rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
                if rows:
                    rate = report._piece_rate()
                    self.env['mes.work.report.line'].create([{
                        'report_id': report.id,
                        'employee_id': row.employee_id.id,
                        'wage_type': row.wage_type,
                        'qty_calc_mode': line.qty_calc_mode,
                        'piece_qty': row.qty,
                        'weight': row.weight,
                        'weight_fixed': row.weight_fixed,
                        'work_hours': row.work_hours,
                        'piece_rate_factor': row.piece_rate_factor,
                        'piece_unit_price': row.piece_unit_price,
                        'node_rate_id': rate.id if rate else False,
                    } for row in rows])
                reports |= report
            action = reports.with_context(mes_auto_receipt=True).action_confirm()
        if action:
            return action
        return {
            'name': _('Work Reports'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.work.report',
            'domain': [('id', 'in', reports.ids)],
            'view_mode': 'list,form',
            'target': 'current',
        }


class MesBatchWorkReportLine(models.TransientModel):
    _name = 'mes.batch.work.report.line'
    _description = 'MES Batch Work Report Order Line'
    _order = 'id'

    wizard_id = fields.Many2one(
        'mes.batch.work.report.wizard',
        required=True,
        ondelete='cascade',
        index=True,
    )
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', required=True)
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        domain="[('route_id', '=', wizard_id.route_id)]",
    )
    piece_unit_price = fields.Float(
        string='Process Unit Price',
        digits='Product Price',
        compute='_compute_piece_unit_price',
        help='Piece-rate unit price of the process node: the rate version in '
             'force on the wizard report date, or the node price when no '
             'version exists. The created work reports price their operator '
             'lines from the same source.',
    )
    track_mode = fields.Selection(
        related='node_id.track_mode',
        string='Track Mode',
        readonly=True,
    )
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center')
    product_id = fields.Many2one(related='mo_id.product_id', string='Product', readonly=True)
    plan_qty = fields.Float(string='Planned Qty', related='mo_id.product_qty', readonly=True)
    reported_qty = fields.Float(string='Reported Qty', compute='_compute_reported_qty')
    remaining_qty = fields.Float(string='Remaining Qty', compute='_compute_reported_qty')
    qty_good = fields.Float(string='Good Qty', default=0.0)
    qty_ng = fields.Float(string='NG Qty', default=0.0)
    qty_scrap = fields.Float(string='Scrap Qty', default=0.0)
    team_id = fields.Many2one('mes.team', string='Team')
    allocation_mode = fields.Selection(ALLOCATION_MODES, string='Allocation Mode', default='weight')
    qty_calc_mode = fields.Selection(
        QTY_CALC_MODES,
        string='Qty Calc Mode',
        default='qty',
        help='Carried from the wizard calc mode; the employee rows of this '
             'line price their piece amount from it.',
    )
    shift = fields.Selection(SHIFTS, string='Shift', default='day')
    is_terminal = fields.Boolean(string='Counts as Finished Goods', compute='_compute_is_terminal')
    employee_line_ids = fields.One2many(
        'mes.batch.work.report.employee',
        'line_id',
        string='Employee Allocation',
    )
    employee_summary = fields.Char(string='Employees', compute='_compute_employee_summary')

    @api.depends('node_id', 'wizard_id.start_time')
    def _compute_piece_unit_price(self):
        """Show the price the line will be paid at: the rate version in force
        on the wizard report date (the same source the created work reports
        price their operator lines from), falling back to the node price."""
        for line in self:
            if line.wizard_id and line.wizard_id.start_time:
                date = fields.Date.context_today(
                    line, line.wizard_id.start_time)
            else:
                date = fields.Date.context_today(line)
            rate = self.env['mes.node.rate'].sudo()._rate_for(
                line.node_id, date) if line.node_id else self.env['mes.node.rate']
            line.piece_unit_price = rate.price if rate else (
                line.node_id.piece_unit_price or 0.0)

    @api.depends('mo_id', 'node_id')
    def _compute_reported_qty(self):
        for line in self:
            if not line.mo_id:
                line.reported_qty = 0.0
                line.remaining_qty = 0.0
                continue
            if not line.node_id:
                line.reported_qty = 0.0
                line.remaining_qty = line.mo_id.product_qty
                continue
            reported = self.env['mes.work.report']._get_mo_reported_qty(
                line.mo_id, line.node_id
            )
            line.reported_qty = reported
            line.remaining_qty = max(0.0, line.mo_id.product_qty - reported)

    @api.depends('node_id', 'wizard_id.route_id')
    def _compute_is_terminal(self):
        for line in self:
            route = line.wizard_id.route_id or line.node_id.route_id
            if not line.node_id or not route:
                line.is_terminal = False
                continue
            line.is_terminal = line.node_id in route._get_terminal_nodes()

    @api.depends('employee_line_ids.employee_id', 'employee_line_ids.weight')
    def _compute_employee_summary(self):
        for line in self:
            line.employee_summary = ', '.join(
                f'{row.employee_id.name} {row.weight:g}%'
                for row in line.employee_line_ids
                if row.employee_id
            )

    @api.depends('mo_id', 'node_id')
    def _compute_display_name(self):
        for line in self:
            line.display_name = ' / '.join(
                part for part in (
                    line.mo_id.display_name,
                    line.node_id.display_name,
                ) if part
            )

    @api.onchange('node_id')
    def _onchange_node_id(self):
        """Default the work center of the line from the chosen process node.

        A node does not have to carry a work center (that list only defaults
        the shop floor selections), so the field is left for the user to fill
        when the node declares none; the work report itself still needs one.
        """
        if self.node_id and not self.workcenter_id:
            self.workcenter_id = self.node_id.workcenter_ids[:1]

    @api.onchange('qty_good', 'qty_ng', 'qty_scrap')
    def _onchange_chain_cap_qty(self):
        """Instant cap while typing: pass nodes are clamped to unreported pass
        logs, and non-rework lines may not carry more than their reported
        upstream ancestors produced."""
        if not self.wizard_id or not self.mo_id or not self.node_id:
            return
        wizard = self.wizard_id
        mo = self.mo_id._origin if not isinstance(self.id, int) else self.mo_id
        if wizard._mes_is_pass_node(self.node_id):
            max_good, max_ng, max_scrap = wizard._mes_unreported_pass_qty(
                mo, self.node_id,
            )
            self.qty_good = min(max(self.qty_good, 0.0), max_good)
            self.qty_ng = min(max(self.qty_ng, 0.0), max_ng)
            self.qty_scrap = min(max(self.qty_scrap, 0.0), max_scrap)
        if wizard.report_type == 'rework':
            return
        if not isinstance(self.id, int):
            # Virtual line (onchange): its own qty already reflects the
            # user's edit; the parent state carries the sibling lines.
            siblings = wizard.line_ids._origin.filtered(
                lambda l: l.id != self._origin.id)
        else:
            siblings = wizard.line_ids.filtered(lambda l: l.id != self.id)
        cap = wizard._mes_chain_upstream_cap(
            mo, self.node_id, extra_lines=tuple(siblings))
        if cap is not None:
            _trim_line_qty(self, cap)

    @api.onchange('team_id')
    def _onchange_team_id(self):
        if self.team_id:
            self.allocation_mode = self.team_id.default_allocation_mode
            self.shift = self.team_id.shift
        # Line-level onchange: the diff sent back to the web client only
        # covers the line's own fields (the wizard's employee_line_ids is
        # the parent's field and its changes would be dropped from the
        # result). Rebuild this line's employee rows on ``self`` so the
        # commands travel in the line's own ``employee_line_ids`` field.
        self._mes_rebuild_line_employees()
        # Force the summary to be computed so the onchange result carries it.
        _summary = self.employee_summary

    def _mes_rate_and_price(self):
        """Current piece rate, unit price and factor of this line.

        Shared by the team rebuild and by the defaults of a row added by hand,
        so both carry the same pay: the node rate in force on the report date,
        or the node price when no rate covers it, and a factor of 1.0 (rework
        reports pay the normal node price).
        """
        wizard = self.wizard_id._origin if self.wizard_id else self.wizard_id
        today = fields.Date.context_today(self, wizard.start_time if wizard else False)
        rate = (
            self.env['mes.node.rate'].sudo()._rate_for(self.node_id, today)
            if self.node_id else self.env['mes.node.rate']
        )
        price = rate.price if rate else (self.node_id.piece_unit_price or 0.0)
        return rate, price, 1.0

    def _mes_rebuild_line_employees(self):
        """Rebuild this line's employee rows from its team (virtual-safe).

        The rows are matched through the parent ``wizard_id`` only to find
        the wizard-level context (report type, start date); the commands
        are applied on the line's own ``employee_line_ids`` one2many so
        they are returned by the line's onchange RPC.
        """
        members = self.team_id.member_ids.filtered('active') if self.team_id \
            else self.env['mes.team.member']
        self.employee_line_ids = [Command.delete(row.id) for row in self.employee_line_ids]
        if not members:
            return
        wizard = self.wizard_id._origin if self.wizard_id else self.wizard_id
        rate, price, factor = self._mes_rate_and_price()
        self.employee_line_ids = [Command.create({
            # The client applies the create command as-is on save: without
            # the parent wizard_id the new row fails the required check.
            'wizard_id': wizard.id if wizard else False,
            'employee_id': member.employee_id.id,
            'qty': self.qty_good or 0.0,
            'weight': member.weight,
            'weight_fixed': member.weight_fixed,
            'work_hours': 0.0,
            'wage_type': 'piece',
            'piece_unit_price': price,
            'piece_rate_factor': factor,
            'node_rate_id': rate.id if rate else False,
        }) for member in members]


class MesBatchWorkReportEmployee(models.TransientModel):
    _name = 'mes.batch.work.report.employee'
    _description = 'MES Batch Work Report Employee'
    _order = 'line_id, id'

    wizard_id = fields.Many2one(
        'mes.batch.work.report.wizard',
        required=True,
        ondelete='cascade',
        index=True,
    )
    line_id = fields.Many2one(
        'mes.batch.work.report.line',
        required=True,
        ondelete='cascade',
        index=True,
    )
    mo_id = fields.Many2one(related='line_id.mo_id', string='Manufacturing Order', readonly=True)
    node_id = fields.Many2one(related='line_id.node_id', string='Process Node', readonly=True)
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    qty = fields.Float(
        string='Quantity',
        default=lambda self: self._mes_default_qty(),
        help='Quantity this operator actually did. It may go up to the good '
             'quantity its line reports this time, so the operator quantities '
             'of one process may add up to more than that quantity (e.g. 500 '
             'reported, 500 done by one operator and 300 by another).',
    )
    weight = fields.Float(
        string='Weight (%)',
        digits=(16, 3),
        default=lambda self: self._mes_default_weight(),
    )
    weight_fixed = fields.Boolean(string='Fixed Weight', default=False)
    work_hours = fields.Float(string='Work Hours', default=0.0)
    wage_type = fields.Selection(
        [
            ('piece', 'Piece Rate'),
            ('hourly', 'Hourly'),
        ],
        string='Wage Type',
        default='piece',
        required=True,
    )
    qty_calc_mode = fields.Selection(
        related='line_id.qty_calc_mode',
        string='Qty Calc Mode',
    )
    piece_unit_price = fields.Float(
        string='Unit Price',
        digits='Product Price',
        default=lambda self: self._mes_default_piece_rate()[1],
    )
    piece_rate_factor = fields.Float(
        string='Piece Rate Factor',
        digits=(16, 3),
        default=lambda self: self._mes_default_piece_rate()[2],
    )
    node_rate_id = fields.Many2one(
        'mes.node.rate',
        string='Piece Rate Version',
        readonly=True,
        ondelete='set null',
    )
    piece_amount = fields.Float(
        string='Piece Amount',
        digits='Product Price',
        compute='_compute_piece_amount',
    )
    row_number = fields.Integer(
        string='#',
        compute='_compute_row_number',
    )

    @api.depends('wizard_id.employee_line_ids', 'line_id')
    def _compute_row_number(self):
        """Row number (1, 2, 3...) restarting from 1 for each line (工序)."""
        for row in self:
            siblings = row.wizard_id.employee_line_ids.filtered(
                lambda r, lid=row.line_id: r.line_id == lid)
            row.row_number = list(siblings._ids).index(row.id) + 1 if row.id in siblings._ids else 0

    @api.model
    def _mes_default_qty(self):
        """Default quantity of a new allocation row: the good quantity its
        line reports this time (the operator starts from the whole line
        quantity and lowers it to what they actually did)."""
        line_id = self.env.context.get('default_line_id')
        if not isinstance(line_id, int):
            return 0.0
        return self.env['mes.batch.work.report.line'].browse(line_id).qty_good or 0.0

    @api.model
    def _mes_default_weight(self):
        """Default weight of a row added by hand: what is left of the 100% of
        its line (the first operator of a line without team starts at 100)."""
        line_id = self.env.context.get('default_line_id')
        if not isinstance(line_id, int):
            return 0.0
        line = self.env['mes.batch.work.report.line'].browse(line_id)
        used = sum(line.employee_line_ids.mapped('weight'))
        return max(0.0, round(WEIGHT_TOTAL - used, 3))

    @api.model
    def _mes_default_piece_rate(self):
        """Default rate of a row added by hand: the same rate the team rebuild
        would give it. Returns ``(rate, unit price, factor)``."""
        line_id = self.env.context.get('default_line_id')
        if not isinstance(line_id, int):
            return self.env['mes.node.rate'], 0.0, 1.0
        return self.env['mes.batch.work.report.line'].browse(
            line_id)._mes_rate_and_price()

    @api.model_create_multi
    def create(self, vals_list):
        """Complete a row added by hand with the rate version it is priced
        from, which the employee page does not display; the team rebuild and
        the client-sent defaults already carry it when they can."""
        for vals in vals_list:
            line_id = vals.get('line_id')
            if 'node_rate_id' in vals or not isinstance(line_id, int):
                continue
            rate = self.env['mes.batch.work.report.line'].browse(
                line_id)._mes_rate_and_price()[0]
            if rate:
                vals['node_rate_id'] = rate.id
        return super().create(vals_list)

    @api.depends('qty', 'piece_unit_price', 'piece_rate_factor', 'weight',
                 'line_id.qty_calc_mode')
    def _compute_piece_amount(self):
        for row in self:
            factor = row.weight / 100.0 if row.qty_calc_mode == 'weight' else 1.0
            row.piece_amount = round(
                row.qty * row.piece_unit_price * row.piece_rate_factor * factor,
                2,
            )

    @api.onchange('weight')
    def _onchange_weight(self):
        """Lock the edited weight and share the remainder evenly, like a team."""
        if not self.weight:
            return
        self.weight_fixed = True
        siblings = self.line_id.employee_line_ids
        fixed = siblings.filtered('weight_fixed')
        unfixed = siblings - fixed
        if not unfixed:
            return
        remaining = round(WEIGHT_TOTAL - sum(fixed.mapped('weight')), 3)
        for row, share in zip(unfixed, equal_split_weights(remaining, len(unfixed))):
            row.weight = share

    def write(self, vals):
        # The rows hang off *two* required parents (wizard_id, line_id) and
        # both sides are rendered in the form. The web client serializes a
        # row removed from one one2many as an update blanking the other
        # parent (e.g. ``{wizard_id: False}``), which violates the required
        # column. Treat any such blanking as an unlink of the row instead.
        blanked = {'wizard_id', 'line_id'} & {name for name, value in vals.items() if not value}
        if blanked:
            self.unlink()
            vals = {name: value for name, value in vals.items()
                    if name not in blanked}
            if not vals:
                return True
        return super().write(vals)
