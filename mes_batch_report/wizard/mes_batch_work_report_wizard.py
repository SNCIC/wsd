# Part of Odoo. See LICENSE file for full copyright and licensing details.

import math

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.mes_core.models.mes_work_report import QTY_CALC_MODES, distribute_cents
from odoo.addons.mes_team.models.mes_team import (
    WEIGHT_TOLERANCE,
    WEIGHT_TOTAL,
    equal_split_weights,
)

SHIFTS = [
    ('day', 'Day Shift'),
    ('night', 'Night Shift'),
    ('mid', 'Mid Shift'),
]


def equal_split_quantities(total, count, rounding=1.0):
    """Share ``total`` evenly across ``count`` rows in whole ``rounding``
    steps: the last row absorbs the residual so the shares always add up to
    ``total`` (1000 over 3 -> 333 / 333 / 334; 6.6 over 4 with a 0.01 step
    -> 1.65 each)."""
    if count <= 0:
        return []
    step = float(rounding) or 1.0
    total = float(total or 0.0)
    base = round(math.floor((total + 1e-9) / (step * count)) * step, 6)
    base = max(base, 0.0)
    shares = [base] * (count - 1)
    shares.append(round(total - base * (count - 1), 6))
    return shares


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


def _weight_split_qty(good, weights):
    """Quantities sharing ``good`` the way the weights share 100%: each
    share is proportional to its weight and the last one absorbs the float
    residual, so the shares add up to ``good`` exactly."""
    count = len(weights)
    if count <= 0:
        return []
    good = good or 0.0
    total = sum(weights)
    if total <= 0.0:
        # no weight to share by: an even split keeps the rows usable
        return equal_split_weights(good, count)
    shares = [good * weight / total for weight in weights[:-1]]
    shares.append(good - sum(shares))
    return shares


def _employee_qty_shares(line, members):
    """Quantity carried by each team member row of ``line`` (same order as
    ``members``). Split-by-weight lines pay qty x unit price x weight%: every
    row carries the whole line good quantity, the weights share the amount
    (so the crew amounts add up to good qty x price when they total 100%).
    By-quantity lines pay qty x unit price: the good quantity is shared
    across the operators by their weights, so the row quantities add up to
    it, and so does the crew amount."""
    good = line.qty_good or 0.0
    if line.qty_calc_mode == 'weight':
        return [good] * len(members)
    return _weight_split_qty(good, members.mapped('weight'))


def _mes_line_origin(line):
    """Database record behind a wizard line (real or in-memory)."""
    return line._origin if not isinstance(line.id, int) else line


def _mes_line_crew_rows(wizard, line):
    """Employee rows of one wizard line (works on saved and on in-memory
    wizard lines: the rows of a virtual line are matched through its
    origin). On in-memory records a row created through the line's own
    field only lives there (the parent field cache does not see it), so
    both sides are unioned."""
    origin = _mes_line_origin(line)
    rows = line.employee_line_ids
    if wizard:
        rows |= wizard.employee_line_ids
    return rows.filtered(lambda row: _mes_line_origin(row.line_id) == origin)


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
            'name': _('Batch Work Report'),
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
        # Same-route restriction lifted: every order carries its own route,
        # each (order, node) line is built and validated per order route.
        return mos.mapped('mes_route_id')

    def _mes_chain_upstream_cap(self, mo, node, extra_lines=()):
        """Good-output budget a line of ``node`` may carry this run, or None.

        The budget is the smallest cumulative good output of the reported
        ancestors of ``node`` for the MO (confirmed reports + the wizard
        lines), MINUS the good quantity the node itself already confirmed
        (that output was consumed by the node's history: the budget left is
        the difference, never below zero). An ancestor without any report
        for the MO is opaque: it does not cap. Pass nodes are log-driven:
        their history is not subtracted (the unreported pass logs already
        exclude what was reported).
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
        cap = min(caps) if caps else None
        if cap is not None and mo and not self._mes_is_pass_node(node):
            consumed = self._mes_node_confirmed_good(mo, node)
            cap = max(cap - consumed, 0.0)
        return cap

    @api.model
    def _mes_node_confirmed_good(self, mo, node):
        """Confirmed good quantity already reported on this MO / node."""
        reports = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id),
            ('node_id', '=', node.id),
            ('state', '=', 'confirmed'),
        ])
        return sum(reports.mapped('qty_good'))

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
            line.qty_calc_mode = self.qty_calc_mode
            line.shift = self.shift

    def _mes_rebuild_employees(self, lines=None):
        """Rebuild the employee allocation of ``lines`` from their team.

        A line without team (or whose team has no on-duty member) simply gets
        no employee row: the report is then created without operator lines.

        The rows share the good quantity of their line the way its calc mode
        splits the pay: split-by-weight lines carry the whole quantity on
        every row (the weights share the amount), by-quantity lines split it
        across the operators by their weights.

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
            for member, qty in zip(members, _employee_qty_shares(line, members)):
                vals_list.append({
                    'wizard_id': self.id,
                    'line_id': line.id,
                    'employee_id': member.employee_id.id,
                    'qty': qty,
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
        """The operator rows of a line share the good quantity it reports
        this time. By-quantity lines pay qty x unit price per row, so the
        rows must share that quantity EXACTLY: a pending or an exceeded
        quantity blocks the submit (the operator allocates by hand, the
        server never shrinks the typed rows). Split-by-weight lines leave
        every operator the whole quantity (the weights share the amount), so
        each row is capped by it on its own."""
        for line in lines:
            rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
            message = self._mes_line_employee_error(line, rows)
            if message:
                raise UserError(_(
                    '%(mo)s / %(node)s: %(message)s',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                    message=message,
                ))

    def _mes_resplit_line_employees(self, lines):
        """Re-share the quantities of ``lines`` across their crew rows after
        the line good quantity moved (chain cap, typed quantity).

        Only the rows the operator never hand-adjusted move: hand-adjusted
        rows keep their quantity, the auto rows share whatever is left of
        the line quantity (equal split in whole unit steps). A hand total
        above the line quantity simply leaves nothing to share: the pending
        quantity check blocks the submit until the operator fixes it."""
        for line in lines:
            rows = _mes_line_crew_rows(self, line)
            if not rows:
                continue
            auto = rows.filtered(lambda row: not row.qty_hand_fixed)
            if not auto:
                continue
            if line.qty_calc_mode == 'weight':
                # ratio mode: every row carries the whole good quantity
                for row in auto:
                    row.qty = line.qty_good or 0.0
                continue
            hand_total = sum((rows - auto).mapped('qty'))
            left = (line.qty_good or 0.0) - hand_total
            rounding = line.mo_id.product_uom_id.rounding or 1.0
            for row, qty in zip(auto, equal_split_quantities(
                    max(left, 0.0), len(auto), rounding)):
                row.qty = qty

    def _mes_reapply_mode_split(self, lines):
        """Re-share every line of ``lines`` after a batch calc mode switch
        (or an explicit re-split): the crew list is kept, the hand-adjusted
        and fixed weight flags are cleared, and the rows are shared evenly
        again. By quantity the line good qty is shared in whole unit steps;
        by ratio every row carries the whole quantity and the 100% is shared
        evenly (3-decimal weights). Switching back and forth never restores
        the previous split."""
        for line in lines:
            rows = _mes_line_crew_rows(self, line)
            if not rows:
                continue
            rate, price, factor = line._mes_rate_and_price()
            weights = equal_split_weights(WEIGHT_TOTAL, len(rows))
            if line.qty_calc_mode == 'weight':
                quantities = [line.qty_good or 0.0] * len(rows)
            else:
                rounding = line.mo_id.product_uom_id.rounding or 1.0
                quantities = equal_split_quantities(
                    line.qty_good or 0.0, len(rows), rounding)
            for row, qty, weight in zip(rows, quantities, weights):
                row.qty = qty
                row.qty_hand_fixed = False
                row.weight = weight
                row.weight_fixed = False
                row.piece_unit_price = price
                row.piece_rate_factor = factor
                row.node_rate_id = rate

    def _mes_line_employee_error(self, line, rows):
        """Allocation problem of one line as a plain message (empty when the
        crew allocation of the line is consistent). Shared by the OWL
        preview and the strict submit check."""
        good = line.qty_good or 0.0
        if not rows:
            return ''
        for row in rows:
            if row.qty < 0:
                return _(
                    'The quantity of %(employee)s cannot be negative.',
                    employee=row.employee_id.display_name)
        if line.qty_calc_mode == 'weight':
            total_weight = sum(rows.mapped('weight'))
            if abs(total_weight - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                return _(
                    'The operator weights add up to %(total)s%%, not 100%%.',
                    total=f'{total_weight:.3f}')
            for row in rows:
                if row.qty - good > 1e-6:
                    return _(
                        'The quantity of %(employee)s cannot exceed the good '
                        'quantity reported this time (%(good)s).',
                        employee=row.employee_id.display_name,
                        good=f'{good:.2f}')
            return ''
        total = sum(rows.mapped('qty'))
        diff = total - good
        if diff > 1e-6:
            return _(
                'The operator quantities exceed the good quantity reported '
                'this time by %(diff)s.',
                diff=f'{diff:g}')
        if diff < -1e-6:
            return _(
                '%(diff)s still pending allocation (the operators must share '
                'the whole good quantity reported this time).',
                diff=f'{-diff:g}')
        return ''

    def write(self, vals):
        res = super().write(vals)
        # Saving edited rows (web client or API) writes the line values
        # as-is; clamp them against the chain cap right away so a
        # downstream row can never store more than its upstream produced.
        # Trimming only: the submit check never trims (the console state is
        # validated strictly instead of silently shortened).
        if ('line_ids' in vals and self.report_type != 'rework'
                and not self.env.context.get('mes_skip_chain_trim')):
            self._mes_chain_trim_lines()
        return res

    def _mes_chain_trim_lines(self):
        """Clamp every wizard line against its upstream good output, and
        re-share the auto rows of a trimmed line (the auto rows follow the
        quantity, hand-adjusted rows keep theirs)."""
        if self.report_type == 'rework' or not self.line_ids:
            return
        for line in self.line_ids:
            cap = self._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(self.line_ids))
            if cap is not None and _trim_line_qty(line, cap):
                self._mes_resplit_line_employees(line)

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
        over = []
        for line in self.line_ids:
            total = line.qty_good + line.qty_ng + line.qty_scrap
            if total <= 0:
                continue
            cap = self._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(self.line_ids))
            if cap is not None and total - cap > 1e-6:
                over.append((line, total - cap))
        if over:
            details = []
            for line, excess in over[:5]:
                ancestors = self._mes_node_ancestors(line.node_id)
                upstream_names = ', '.join(
                    ancestors.mapped('display_name')) or '-'
                details.append(_(
                    '%(mo)s / %(node)s: exceeds the reportable quantity by '
                    '%(excess)s (upstream %(upstream)s produced %(cap)s; '
                    'the same batch counts once confirmed).',
                    mo=line.mo_id.display_name,
                    node=line.node_id.display_name,
                    excess=f'{excess:g}',
                    upstream=upstream_names,
                    cap=f'{max(cap, 0.0):g}',
                ))
            raise UserError(_(
                'Over-report prevented in the process chain:\n%s',
                '\n'.join(details),
            ))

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
        routes = self._mes_validate_mos(mos)
        line_vals = []
        for mo in mos:
            # each order carries its own route: cross-route batches are fine,
            # the lines and every cap are computed per (order, node)
            nodes = self._mes_batch_nodes(mo.mes_route_id)
            if not nodes:
                raise UserError(_(
                    'Route %s has no reportable operation to report.',
                    mo.mes_route_id.display_name,
                ))
            if not self.team_id and not line_vals:
                first_wc = nodes[:1].workcenter_ids[:1]
                if first_wc:
                    self.team_id = first_wc.current_team_id
            line_vals += [
                self._mes_line_vals(mo, node) for node in nodes
            ]
        # the single-valued route field only carries a value when the batch
        # runs on one route (display purposes; validation is per order)
        self.route_id = routes if len(routes) == 1 else False
        if self.team_id:
            self.shift = self.team_id.shift
        self.line_ids = [Command.create(vals) for vals in line_vals]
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
        self._mes_apply_team_to_lines()
        self._mes_rebuild_employees()

    @api.onchange('qty_calc_mode')
    def _onchange_qty_calc_mode(self):
        """One calc mode per wizard: push it to every order line and re-share
        the whole batch evenly. The crew lists and the line quantities are
        kept; the hand-adjusted flags and the fixed weights are cleared
        (switching the mode, even back to the original one, never restores
        the previous split). The client asks for confirmation first when
        hand allocations would be reset."""
        if not self.line_ids:
            return
        for line in self.line_ids:
            line.qty_calc_mode = self.qty_calc_mode
        self._mes_reapply_mode_split(self.line_ids)

    @api.onchange('line_ids.qty_good')
    def _onchange_line_qty_good(self):
        """Keep the employee quantities in step with their line: the rows
        the operator never hand-adjusted re-share what is left of the line
        quantity (equal split in whole unit steps), hand-adjusted rows keep
        their quantity. A hand total above the line quantity simply leaves
        nothing to share: the pending check blocks the submit until fixed."""
        self._mes_resplit_line_employees(self.line_ids)

    # ------------------------------------------------------------------
    # OWL console support (read-only helpers for the batch report console)
    # ------------------------------------------------------------------
    @api.model
    def _mes_wizard_team_member_dicts(self, team):
        """Plain roster dicts of ``team`` (the per-line "add operator"
        source — with per-line teams every line carries its own roster)."""
        return [
            {
                'employee_id': member.employee_id.id,
                'employee_name': member.employee_id.name,
                'weight': member.weight,
                'weight_fixed': member.weight_fixed,
            }
            for member in team.member_ids.filtered('active')
        ] if team else []

    @api.model
    def _mes_wizard_line_dict(self, line):
        """Plain line values for the OWL batch report console."""
        rate, price, factor = line._mes_rate_and_price()
        return {
            'mo_id': line.mo_id.id,
            'mo_name': line.mo_id.display_name,
            'route_id': line.mo_route_id.id,
            'route_name': line.mo_route_id.display_name,
            'node_id': line.node_id.id,
            'node_name': line.node_id.display_name,
            'workcenter_id': line.workcenter_id.id,
            'workcenter_name': line.workcenter_id.display_name,
            'piece_unit_price': line.piece_unit_price,
            'pay_ratio': factor,
            'rate_id': rate.id if rate else False,
            'track_mode': line.track_mode,
            'product_id': line.product_id.id,
            'product_name': line.product_id.display_name,
            'plan_qty': line.plan_qty,
            'reported_qty': line.reported_qty,
            'remaining_qty': line.remaining_qty,
            'uom_rounding': line.mo_id.product_uom_id.rounding or 1.0,
            'qty_good': line.qty_good,
            'qty_ng': line.qty_ng,
            'qty_scrap': line.qty_scrap,
            'team_id': line.team_id.id,
            'team_name': line.team_id.display_name,
            'team_members': self._mes_wizard_team_member_dicts(line.team_id),
            'qty_calc_mode': line.qty_calc_mode,
            'shift': line.shift,
            'is_terminal': line.is_terminal,
        }

    @api.model
    def _mes_wizard_row_dict(self, row):
        """Plain employee allocation values for the OWL batch report console."""
        return {
            'employee_id': row.employee_id.id,
            'employee_name': row.employee_id.name,
            'qty': row.qty,
            'qty_hand_fixed': row.qty_hand_fixed,
            'weight': row.weight,
            'weight_fixed': row.weight_fixed,
            'work_hours': row.work_hours,
            'wage_type': row.wage_type,
            'piece_unit_price': row.piece_unit_price,
            'piece_rate_factor': row.piece_rate_factor,
            'piece_amount': row.piece_amount,
        }

    @api.model
    def _mes_wizard_rows_for(self, line, rate_date):
        """Employee allocation rows of ``line`` rebuilt from its team, on a
        virtual line (read-only): one row per active member — the rows share
        the line good quantity the way their calc mode splits the pay
        (split-by-weight: the whole quantity, by-quantity: split by the team
        weights) — weights carried from the team, priced by the rate
        version in force on ``rate_date`` (the same source the native
        rebuild defaults from)."""
        members = line.team_id.member_ids.filtered('active') if line.team_id \
            else self.env['mes.team.member']
        Employee = self.env['mes.batch.work.report.employee']
        if not members:
            return Employee
        rate = (
            self.env['mes.node.rate'].sudo()._rate_for(line.node_id, rate_date)
            if line.node_id else self.env['mes.node.rate']
        )
        price = rate.price if rate else (line.node_id.piece_unit_price or 0.0)
        if line.qty_calc_mode == 'weight':
            factor = rate.piece_rate_factor if rate else 0.0
        else:
            factor = 1.0
        rows = Employee
        for member, qty in zip(members, _employee_qty_shares(line, members)):
            rows |= Employee.new({
                'line_id': line.id,
                'employee_id': member.employee_id.id,
                'qty': qty,
                'qty_hand_fixed': False,
                'weight': member.weight,
                'weight_fixed': member.weight_fixed,
                'work_hours': 0.0,
                'wage_type': 'piece',
                'piece_unit_price': price,
                'piece_rate_factor': factor,
                'node_rate_id': rate.id if rate else False,
            })
        return rows

    @api.model
    def mes_wizard_load(self, mo_ids, team_id=False, qty_calc_mode='qty',
                        shift='day', report_type='normal', start_time=False,
                        current_lines=None):
        """Public RPC entry of the OWL console: order lines (with their
        employee allocation) as plain dicts, what the native wizard onchange
        builds. Read-only: everything happens on virtual records, nothing is
        stored.

        RPC-callable by design (no leading underscore) and it checks the
        caller's access to the selected orders before reading anything.

        Without ``current_lines`` the quantities are the native defaults
        (the ``mo_ids`` onchange). With ``current_lines`` the typed
        quantities and work centers are preserved and the wizard team /
        calc mode / shift are applied to every line (the native ``team_id``
        onchange).

        Cross-route batches are supported: every order carries its own
        route, the lines are built per (order, route, node) and every cap
        stays per (order, node)."""
        mos = self.env['mrp.production'].browse(mo_ids or []).exists()
        mos.check_access('read')
        routes = self._mes_validate_mos(mos)
        start_time = (
            self._mes_wizard_parse_time(start_time) or fields.Datetime.now())
        rate_date = fields.Date.context_today(self, start_time)
        team = self.env['mes.team'].browse(team_id or []).exists()
        current_map = {
            (l.get('mo_id'), l.get('node_id')): l
            for l in (current_lines or [])
        }
        if not team:
            # default team of the first station, like the native onchange
            first_nodes = self._mes_batch_nodes(mos[:1].mes_route_id)
            first_wc = first_nodes[:1].workcenter_ids[:1]
            team = first_wc.current_team_id
        if team:
            shift = team.shift
        wizard = self.new({
            'qty_calc_mode': qty_calc_mode or 'qty',
            'shift': shift or 'day',
            'report_type': report_type or 'normal',
            'start_time': start_time,
        })
        # the single-valued route field only carries a value when the batch
        # runs on one route (display purposes; validation is per order)
        wizard.route_id = routes if len(routes) == 1 else False
        wizard.team_id = team
        # per (order, route, node) lines, in process order: every order
        # carries its own route (cross-route batches)
        line_vals = []
        for mo in mos:
            nodes = self._mes_batch_nodes(mo.mes_route_id)
            if not nodes:
                raise UserError(_(
                    'Route %s has no reportable operation to report.',
                    mo.mes_route_id.display_name,
                ))
            for node in nodes:
                current = current_map.get((mo.id, node.id))
                if current:
                    # team change: keep the typed quantities and work center,
                    # apply the per-line team (fallback: the wizard default
                    # team) / calc mode / shift
                    line_vals.append({
                        'mo_id': mo.id,
                        'node_id': node.id,
                        'workcenter_id': current.get('workcenter_id'),
                        'qty_good': current.get('qty_good', 0.0) or 0.0,
                        'qty_ng': current.get('qty_ng', 0.0) or 0.0,
                        'qty_scrap': current.get('qty_scrap', 0.0) or 0.0,
                        'team_id': current.get('team_id') or team.id,
                        'qty_calc_mode': qty_calc_mode or 'qty',
                        'shift': shift or 'day',
                    })
                else:
                    # note: _mes_line_vals reads the team / mode / shift of
                    # the wizard, so it must run on the virtual wizard record
                    # (self is the empty model recordset here)
                    line_vals.append(wizard._mes_line_vals(mo, node))
        wizard.line_ids = [Command.create(vals) for vals in line_vals]
        if report_type != 'rework':
            wizard._mes_chain_trim_lines()
        lines = []
        for line in wizard.line_ids:
            lines.append(self._mes_wizard_line_dict(line))
            # status light of the tree: a line whose upstream ancestors have
            # produced nothing cannot be reported (the skip check of the
            # native submit)
            cap = wizard._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(wizard.line_ids))
            lines[-1]['upstream_ready'] = cap is None or cap > 0.0
            rows = self._mes_wizard_rows_for(line, rate_date)
            lines[-1]['employees'] = [
                self._mes_wizard_row_dict(row) for row in rows
            ]
        return {
            'route_id': routes[0].id if len(routes) == 1 else False,
            'route_name': ' / '.join(routes.mapped('display_name')),
            'team_id': team.id,
            'team_name': team.display_name,
            'shift': wizard.shift,
            'company_id': self.env.company.id,
            # the roster the console offers for "add operator" (same source
            # the rebuild uses)
            'team_members': [
                {
                    'employee_id': member.employee_id.id,
                    'employee_name': member.employee_id.name,
                    'weight': member.weight,
                    'weight_fixed': member.weight_fixed,
                }
                for member in team.member_ids.filtered('active')
            ],
            'lines': lines,
        }

    @api.model
    def _mes_wizard_line_employees(self, line_vals):
        """Employee allocation rows of a single line whose team just changed
        (the native line onchange rebuilds them from the team members)."""
        start_time = line_vals.get('start_time') or fields.Datetime.now()
        rate_date = fields.Date.context_today(self, start_time)
        line = self.env['mes.batch.work.report.line'].new({
            'mo_id': line_vals.get('mo_id'),
            'node_id': line_vals.get('node_id'),
            'workcenter_id': line_vals.get('workcenter_id'),
            'qty_good': line_vals.get('qty_good', 0.0) or 0.0,
            'qty_ng': line_vals.get('qty_ng', 0.0) or 0.0,
            'qty_scrap': line_vals.get('qty_scrap', 0.0) or 0.0,
            'team_id': line_vals.get('team_id'),
            'qty_calc_mode': line_vals.get('qty_calc_mode', 'qty'),
            'shift': line_vals.get('shift', 'day'),
        })
        rows = self._mes_wizard_rows_for(line, rate_date)
        return [self._mes_wizard_row_dict(row) for row in rows]

    @api.model
    def mes_wizard_line_team(self, line_state, team_id=False):
        """Public RPC entry: switch the team of ONE console line and rebuild
        its employee allocation from the new team's active members (the
        native line team onchange, per line). Read-only: everything happens
        on virtual records, nothing is stored. Returns the new team identity,
        its roster and the rebuilt crew rows."""
        line_state = dict(line_state or {})
        self.env['mrp.production'].browse(
            int(line_state.get('mo_id') or 0)).exists().check_access('read')
        team = self.env['mes.team'].browse(int(team_id or 0)).exists()
        line_state['team_id'] = team.id
        return {
            'team_id': team.id,
            'team_name': team.display_name,
            'team_members': self._mes_wizard_team_member_dicts(team),
            'employees': self._mes_wizard_line_employees(line_state),
        }

    @api.model
    def _mes_wizard_qty_clamp(self, lines, report_type='normal'):
        """Instant quantity clamping of the OWL console, the native line
        onchange: pass nodes are capped by their unreported pass logs, and
        non-rework lines are trimmed to the good output of their reported
        ancestors. Read-only (virtual records)."""
        wizard = self.new({'report_type': report_type or 'normal'})
        wizard.line_ids = [
            Command.create({
                'mo_id': line.get('mo_id'),
                'node_id': line.get('node_id'),
                'qty_good': line.get('qty_good', 0.0) or 0.0,
                'qty_ng': line.get('qty_ng', 0.0) or 0.0,
                'qty_scrap': line.get('qty_scrap', 0.0) or 0.0,
            })
            for line in (lines or [])
        ]
        for line in wizard.line_ids:
            if not line.mo_id or not line.node_id:
                continue
            mo = line.mo_id._origin
            if wizard._mes_is_pass_node(line.node_id):
                max_good, max_ng, max_scrap = wizard._mes_unreported_pass_qty(
                    mo, line.node_id)
                line.qty_good = min(max(line.qty_good, 0.0), max_good)
                line.qty_ng = min(max(line.qty_ng, 0.0), max_ng)
                line.qty_scrap = min(max(line.qty_scrap, 0.0), max_scrap)
        if wizard.report_type != 'rework':
            wizard._mes_chain_trim_lines()
        return [
            {
                'mo_id': line.mo_id.id,
                'node_id': line.node_id.id,
                'qty_good': line.qty_good,
                'qty_ng': line.qty_ng,
                'qty_scrap': line.qty_scrap,
            }
            for line in wizard.line_ids
        ]

    # ------------------------------------------------------------------
    # OWL workbench: server-authoritative preview & submit
    # ------------------------------------------------------------------
    @api.model
    def _mes_wizard_state_line_vals(self, line_state, wizard_vals):
        """One order line vals and its plain employee row vals from the
        console state, as ``(line_vals, employee_vals)``. The crew pay
        (unit price, pay ratio, rate version) is resolved SERVER SIDE from
        the rate version in force on the report date: the client never
        prices a row."""
        mode = wizard_vals.get('qty_calc_mode') or 'qty'
        shift = wizard_vals.get('shift') or 'day'
        # per-line team first (the console lets every line pick its own
        # team), the wizard team is only the batch default
        team_id = line_state.get('team_id') or wizard_vals.get('team_id')
        line_vals = {
            'mo_id': int(line_state['mo_id']),
            'node_id': int(line_state['node_id']),
            'workcenter_id': int(line_state.get('workcenter_id') or 0),
            'qty_good': float(line_state.get('qty_good') or 0.0),
            'qty_ng': float(line_state.get('qty_ng') or 0.0),
            'qty_scrap': float(line_state.get('qty_scrap') or 0.0),
            'team_id': int(team_id) if team_id else False,
            'qty_calc_mode': mode,
            'shift': shift,
        }
        node = self.env['mes.route.node'].browse(line_vals['node_id'])
        rate_date = fields.Date.context_today(
            self, wizard_vals.get('start_time') or fields.Datetime.now())
        rate = (
            self.env['mes.node.rate'].sudo()._rate_for(node, rate_date)
            if node else self.env['mes.node.rate']
        )
        price = rate.price if rate else (node.piece_unit_price or 0.0)
        factor = (
            (rate.piece_rate_factor if rate else 0.0)
            if mode == 'weight' else 1.0
        )
        employee_vals = []
        for emp in line_state.get('employees') or []:
            employee_vals.append({
                'employee_id': int(emp['employee_id']),
                'qty': float(emp.get('qty') or 0.0),
                'qty_hand_fixed': bool(emp.get('qty_hand_fixed')),
                'weight': float(emp.get('weight') or 0.0),
                'weight_fixed': bool(emp.get('weight_fixed')),
                'work_hours': float(emp.get('work_hours') or 0.0),
                'wage_type': emp.get('wage_type') or 'piece',
                'wage_type': 'piece',
                'piece_unit_price': price,
                'piece_rate_factor': factor,
                'node_rate_id': rate.id if rate else False,
            })
        return line_vals, employee_vals

    @api.model
    def _mes_wizard_state_vals(self, state):
        """Wizard-level vals from the console state."""
        team_id = state.get('team_id')
        wizard_vals = {
            'qty_calc_mode': state.get('qty_calc_mode') or 'qty',
            'shift': state.get('shift') or 'day',
            'report_type': state.get('report_type') or 'normal',
            'start_time': (
                self._mes_wizard_parse_time(state.get('start_time'))
                or fields.Datetime.now()),
            'end_time': (
                self._mes_wizard_parse_time(state.get('end_time'))
                or fields.Datetime.now()),
        }
        if team_id:
            wizard_vals['team_id'] = int(team_id)
        return wizard_vals

    @api.model
    def _mes_wizard_parse_time(self, value):
        """The console sends datetime-local strings (``YYYY-MM-DDTHH:MM``):
        coerce them to naive datetimes (and keep real datetimes untouched)."""
        if isinstance(value, str) and value:
            try:
                return fields.Datetime.to_datetime(value.replace('T', ' '))
            except ValueError:
                return False
        return value or False

    @api.model
    def _mes_wizard_check_state_mos(self, state):
        """Orders of a console state, checked before anything is read or
        written: they must exist and the caller must have the read access
        (preview) or the write access (submit) on every one of them."""
        mos = self.env['mrp.production'].browse(
            [int(i) for i in (state.get('mo_ids') or [])]).exists()
        mos.check_access('read')
        return mos

    @api.model
    def _mes_wizard_virtual_from_state(self, state):
        """In-memory wizard holding the console state (read-only preview:
        nothing is stored)."""
        wizard_vals = self._mes_wizard_state_vals(state)
        mos = self.env['mrp.production'].browse(
            [int(i) for i in (state.get('mo_ids') or [])]).exists()
        wizard_vals['mo_ids'] = [Command.set(mos.ids)]
        wizard = self.new(wizard_vals)
        # assigned after new(): the x2many commands only materialize into
        # records through the field setter (one level at a time, so the
        # employee rows are assigned on their line afterwards)
        state_lines = state.get('lines') or []
        built = [self._mes_wizard_state_line_vals(line, wizard_vals)
                 for line in state_lines]
        wizard.line_ids = [Command.create(line_vals) for line_vals, _e in built]
        for line, (_line_vals, employee_vals) in zip(wizard.line_ids, built):
            if employee_vals:
                line.employee_line_ids = [
                    Command.create(employee_vals) for employee_vals in employee_vals]
        return wizard

    @api.model
    def mes_wizard_preview(self, state):
        """Public RPC entry: server-authoritative preview of the console
        state — the latest upstream caps, per-line crew amounts, pending
        quantities and errors. The console only uses the last response
        (stale ones are dropped client-side by request id)."""
        self._mes_wizard_check_state_mos(state)
        wizard = self._mes_wizard_virtual_from_state(state)
        lines = []
        for line in wizard.line_ids:
            if not line.mo_id or not line.node_id:
                continue
            rows = _mes_line_crew_rows(wizard, line)
            cap = wizard._mes_chain_upstream_cap(
                line.mo_id._origin, line.node_id,
                extra_lines=tuple(wizard.line_ids))
            total = line.qty_good + line.qty_ng + line.qty_scrap
            error = ''
            if total > 0 and cap is not None and total - cap > 1e-6:
                error = _(
                    'Exceeds the reportable quantity by %(excess)s.',
                    excess=f'{total - cap:g}')
            elif total > 0 and line.remaining_qty < total - 1e-6:
                error = _(
                    'Exceeds the remaining plan quantity by %(excess)s '
                    '(plan %(plan)s, already confirmed %(reported)s).',
                    excess=f'{total - max(line.remaining_qty, 0.0):g}',
                    plan=f'{line.mo_id.product_qty:g}',
                    reported=f'{line.mo_id.product_qty - max(line.remaining_qty, 0.0):g}')
            elif rows:
                message = wizard._mes_line_employee_error(line, rows)
                if message and total > 0:
                    error = message
            shares = [
                row.qty * row.piece_unit_price * row.piece_rate_factor * (
                    row.weight / 100.0 if row.qty_calc_mode == 'weight' else 1.0)
                for row in rows
            ]
            total = sum(shares)
            if rows and rows[0].qty_calc_mode == 'weight':
                weight_total = sum(rows.mapped('weight')) / 100.0
                if weight_total > 0.0:
                    total = total / weight_total
            amounts = distribute_cents(total, shares)
            pending = 0.0
            if rows and line.qty_calc_mode != 'weight':
                pending = (line.qty_good or 0.0) - sum(rows.mapped('qty'))
            lines.append({
                'mo_id': line.mo_id.id,
                'node_id': line.node_id.id,
                'qty_good': line.qty_good,
                'qty_ng': line.qty_ng,
                'qty_scrap': line.qty_scrap,
                'max_good': cap,
                'pending_qty': pending,
                'total_amount': round(sum(amounts), 2),
                'expected_receipt_qty': (
                    line.qty_good
                    if line.is_terminal and line.qty_good > 0 else 0.0),
                'error': error,
                'employees': [
                    dict(self._mes_wizard_row_dict(row), amount=amount)
                    for row, amount in zip(rows, amounts)
                ],
            })
        return {'lines': lines}

    @api.model
    def mes_wizard_submit(self, state):
        """Public RPC entry: strict batch submit of the console state: the whole state lands on
        a real transient wizard (inside a savepoint) and runs the exact
        native validations — pending quantities, ratio totals, pay ratios,
        chain caps, per-order receipt verification. Any error rolls the
        whole batch back and leaves the console state untouched so the
        flagged order / process can be fixed and resubmitted."""
        mos = self._mes_wizard_check_state_mos(state)
        mos.check_access('write')  # reporting mutates the orders
        wizard_vals = self._mes_wizard_state_vals(state)
        wizard_vals['mo_ids'] = [Command.set(mos.ids)]
        with self.env.cr.savepoint():
            wizard = self.create(wizard_vals)
            line_commands = []
            for line_state in (state.get('lines') or []):
                line_vals, employee_vals = self._mes_wizard_state_line_vals(
                    line_state, wizard_vals)
                # the rows hang off the wizard too: stamp the parent id on
                # the nested employee creates (required parent column)
                if employee_vals:
                    line_vals['employee_line_ids'] = [
                        Command.create(dict(emp_vals, wizard_id=wizard.id))
                        for emp_vals in employee_vals
                    ]
                line_commands.append(Command.create(line_vals))
            wizard.with_context(mes_skip_chain_trim=True).write({
                'line_ids': line_commands,
            })
            action = wizard.action_submit()
        return action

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
        routes = self._mes_validate_mos(self._mes_origin_mos())
        # the wizard route field only tracks single-route batches (display
        # purposes); cross-route batches leave it empty
        if not self.route_id and len(routes) == 1:
            self.route_id = routes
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
        # the 100% weight sum only matters for split-by-weight lines: a
        # by-quantity line shares the good quantity, its rows carry no
        # meaningful weights
        self._mes_check_employee_weights(
            lines.filtered(lambda line: line.qty_calc_mode == 'weight'))
        self._mes_check_rate_factors(lines)
        # The crew rows must share their line good quantity EXACTLY: a
        # pending or exceeded quantity blocks the submit instead of being
        # silently rescaled (the input is kept, the operator allocates).
        self._mes_check_employee_qty(lines)
        # Chain checks raise on a skipped or over-reported line: the input
        # stays untouched so the flagged order / process can be fixed and
        # the whole batch resubmitted.
        self._mes_apply_chain_caps(lines)
        # Receipt bookkeeping of the batch: every order that reports good
        # quantity on its terminal process must end up with its receipt
        # posted (checked per order after the confirm below).
        produced_before = {
            mo.id: mo.qty_produced for mo in lines.mapped('mo_id')
        }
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
                else:
                    # no crew: freeze the rate price at submit time so the
                    # wage detail never drifts with later rate changes
                    report.crewless_unit_price = line.piece_unit_price
                reports |= report
            action = reports.with_context(mes_auto_receipt=True).action_confirm()
            # Per-order receipt verification inside the same savepoint: one
            # order without its expected finished-goods receipt rolls the
            # WHOLE batch back (reports, wages, pass log consumption and the
            # receipts of the other orders included).
            self._mes_verify_batch_receipts(reports, produced_before)
        if action:
            return action
        return {
            'name': _('Work Reports'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.work.report',
            'domain': [('id', 'in', reports.ids)],
            'views': [[False, 'list'], [False, 'form']],
            'view_mode': 'list,form',
            'target': 'current',
        }

    def _mes_check_rate_factors(self, lines):
        """Ratio (split by weight) reporting pays good qty x unit price x the
        pay ratio of the rate version in force on the report date. A version
        without a maintained ratio must never silently settle at 100%: the
        submit names the process and the date instead. Quantity mode ignores
        the ratio (it pays qty x price with a factor of 1.0)."""
        for line in lines:
            rows = self.employee_line_ids.filtered(lambda row: row.line_id == line)
            if not rows or line.qty_calc_mode != 'weight':
                continue
            _rate, _price, factor = line._mes_rate_and_price()
            if factor <= 0.0:
                date = fields.Date.context_today(self, self.start_time)
                raise UserError(_(
                    'The pay ratio of process %(node)s is not maintained on '
                    'the piece rate version in force on %(date)s: ratio '
                    'reporting is blocked. Maintain the pay ratio on the '
                    'version (or report this batch by quantity).',
                    node=line.node_id.display_name,
                    date=date,
                ))

    def _mes_verify_batch_receipts(self, reports, produced_before):
        """Per-order receipt check of the batch: every order reporting good
        quantity on a terminal process must have moved its produced quantity
        up accordingly. Serial-tracked orders are skipped (their receipts
        consume SN units and are covered by the picking notification path).
        Any short order fails the whole batch: the caller's savepoint rolls
        every order back."""
        errors = []
        for mo in reports.mapped('mo_id'):
            eligible = reports.filtered(
                lambda rep: rep.mo_id == mo
                and rep._mes_is_receipt_eligible()
                and rep.qty_good > 0)
            if not eligible or mo.product_id.tracking == 'serial':
                continue
            # this batch can only receipt what the plan still accepts on
            # top of what was produced before the batch (the report of a
            # round often covers the remaining plan quantity as a whole)
            expected = min(
                sum(eligible.mapped('qty_good')),
                max(mo.product_qty - produced_before.get(mo.id, 0.0), 0.0))
            gained = mo.qty_produced - produced_before.get(mo.id, 0.0)
            if gained < expected - 1e-3:
                errors.append(_(
                    '%(mo)s: expected a finished-goods receipt of %(expected)s, '
                    'only %(gained)s was posted.',
                    mo=mo.display_name,
                    expected=f'{expected:g}',
                    gained=f'{max(gained, 0.0):g}',
                ))
        if errors:
            raise UserError(_(
                'Batch rolled back, nothing was reported: the finished-goods '
                'receipt of an order is missing or short.\n%s',
                '\n'.join(errors),
            ))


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
    mo_route_id = fields.Many2one(
        'mes.route',
        related='mo_id.mes_route_id',
        string='MO Route',
        readonly=True,
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        # the node dropdown follows the route of the order of the line
        # (cross-route batches: each order carries its own route)
        domain="[('route_id', '=', mo_route_id)]",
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
        wizard._mes_resplit_line_employees(self)

    @api.onchange('team_id')
    def _onchange_team_id(self):
        if self.team_id:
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
        so both carry the same pay. By quantity pays qty x unit price with a
        factor of 1.0 (rework reports pay the normal node price too); ratio
        (split by weight) pays qty x unit price x the pay ratio of the rate
        version in force on the report date — a version without a maintained
        ratio returns 0.0 so the submit blocks instead of silently paying
        the full amount."""
        wizard = self.wizard_id._origin if self.wizard_id else self.wizard_id
        today = fields.Date.context_today(self, wizard.start_time if wizard else False)
        rate = (
            self.env['mes.node.rate'].sudo()._rate_for(self.node_id, today)
            if self.node_id else self.env['mes.node.rate']
        )
        price = rate.price if rate else (self.node_id.piece_unit_price or 0.0)
        factor = 1.0
        if self.qty_calc_mode == 'weight':
            factor = rate.piece_rate_factor if rate else 0.0
        return rate, price, factor

    def _mes_rebuild_line_employees(self):
        """Rebuild this line's employee rows from its team (virtual-safe).

        The rows share the good quantity of this line the way its calc mode
        splits the pay: split-by-weight lines carry the whole quantity on
        every row (the weights share the amount), by-quantity lines split it
        across the operators by their weights.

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
            'qty': qty,
            'weight': member.weight,
            'weight_fixed': member.weight_fixed,
            'work_hours': 0.0,
            'wage_type': 'piece',
            'piece_unit_price': price,
            'piece_rate_factor': factor,
            'node_rate_id': rate.id if rate else False,
        }) for member, qty in zip(members, _employee_qty_shares(self, members))]

    def _mes_redistribute_weights(self):
        """Share the ratio left over by the fixed rows evenly between the
        unfixed rows of each line (ratio mode only). The freed share of a
        removed row lands in the pool of its line; fixed rows keep their
        exact share."""
        for line in self:
            if line.qty_calc_mode != 'weight' or not line.employee_line_ids:
                continue
            rows = line.employee_line_ids
            fixed = rows.filtered('weight_fixed')
            unfixed = rows - fixed
            if not unfixed:
                continue
            remaining = round(WEIGHT_TOTAL - sum(fixed.mapped('weight')), 3)
            for row, share in zip(
                    unfixed, equal_split_weights(remaining, len(unfixed))):
                row.weight = share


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
        help='Quantity this operator did of the good quantity its line '
             'reports this time. The operators of one line share that '
             'quantity: the team rebuild splits it by the operator weights '
             '(By Quantity mode) or leaves every row the whole quantity and '
             'lets the weights split the amount (Split by Weight mode), and '
             'a row added by hand defaults to what its line still has left '
             'to share.',
    )
    qty_hand_fixed = fields.Boolean(
        string='Hand Adjusted Qty',
        default=False,
        help='The operator typed this quantity by hand: the row keeps it when '
             'the line quantity or the crew changes, and the rows never '
             'hand-adjusted re-share what is left.',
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
        line still has left to share (the line good quantity minus what its
        other operator rows already carry), so a row added by hand never
        starts from more than what is left of it."""
        line_id = self.env.context.get('default_line_id')
        if not isinstance(line_id, int):
            return 0.0
        line = self.env['mes.batch.work.report.line'].browse(line_id)
        used = sum(line.employee_line_ids.mapped('qty'))
        return max(0.0, (line.qty_good or 0.0) - used)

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
                 'line_id.qty_calc_mode',
                 'line_id.employee_line_ids.qty',
                 'line_id.employee_line_ids.piece_unit_price',
                 'line_id.employee_line_ids.piece_rate_factor',
                 'line_id.employee_line_ids.weight',
                 'line_id.employee_line_ids.qty_calc_mode')
    def _compute_piece_amount(self):
        """Crew amounts of one line are settled as a whole: the process
        amount (rounded to cents) is shared across the rows by their shares,
        so the amounts add up to the process amount and no cent is lost
        between the rows (largest-remainder split, ties from the last row
        to the first — the same rule the created work report lines settle
        with). By ratio the process amount is good qty x unit price x the
        pay ratio, shared proportionally by the weights."""
        groups = {}
        for row in self:
            key = row.line_id
            groups.setdefault(key, self.env['mes.batch.work.report.employee'])
            groups[key] |= row
        for rows in groups.values():
            shares = [
                row.qty * row.piece_unit_price * row.piece_rate_factor * (
                    row.weight / 100.0 if row.qty_calc_mode == 'weight' else 1.0)
                for row in rows
            ]
            total = sum(shares)
            if rows[0].qty_calc_mode == 'weight':
                weight_total = sum(rows.mapped('weight')) / 100.0
                if weight_total > 0.0:
                    total = total / weight_total
            amounts = distribute_cents(total, shares)
            for row, amount in zip(rows, amounts):
                row.piece_amount = amount

    @api.onchange('qty')
    def _onchange_qty(self):
        """A typed quantity is a hand adjustment: the row keeps its exact
        quantity when the line quantity or the crew changes (the auto rows
        re-share the rest; the pending quantity check blocks the submit
        until the whole line quantity is allocated)."""
        self.qty_hand_fixed = True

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

    def unlink(self):
        lines = self.line_id
        res = super().unlink()
        # Ratio mode: the freed share of a removed row returns to the
        # allocation pool of its line — fixed rows keep their exact share,
        # the unfixed rows share the remainder evenly (3-decimal). Quantity
        # mode just releases the quantity (the pending quantity shows it).
        lines._mes_redistribute_weights()
        return res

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
