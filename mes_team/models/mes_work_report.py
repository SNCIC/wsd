# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .mes_team import WEIGHT_TOLERANCE, WEIGHT_TOTAL, equal_split_weights


class MesWorkReport(models.Model):
    _inherit = 'mes.work.report'

    team_id = fields.Many2one(
        'mes.team',
        string='Production Team',
        index='btree_not_null',
        check_company=True,
        help='If reported by a crew/team, select the team to auto-allocate hours and piece quantities.',
    )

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

    def _team_member_line_vals(self, members):
        """One operator line dict per active team member: the team is the
        template, so weight / weight_fixed are copied as-is and the piece
        unit price defaults from the rate version in force on the report date
        (rework reports pay the normal node price with a factor of 1.0)."""
        rate = self._piece_rate()
        unit_price = rate.price if rate else (self.node_id.piece_unit_price or 0.0)
        return [
            {
                'employee_id': member.employee_id.id,
                'weight': member.weight,
                'weight_fixed': member.weight_fixed,
                'work_hours': self.machine_hours or 0.0,
                'piece_rate_factor': 1.0,
                'piece_unit_price': unit_price,
                'node_rate_id': rate.id if rate else False,
            }
            for member in members
        ]

    @api.onchange('line_ids')
    def _onchange_line_ids(self):
        """Same smart split as the team form: the operator lines whose weight
        was typed are locked (weight_fixed is set by the line onchange), the
        remaining percentage is shared evenly between the other lines so the
        report keeps totaling 100%."""
        self._apply_weight_autosplit()

    def _apply_weight_autosplit(self):
        """Share the weight left over by the fixed lines evenly between the
        unfixed lines (3-decimal split, the last line absorbs the rounding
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
            remaining = round(WEIGHT_TOTAL - sum(fixed.mapped('weight')), 3)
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

        Piece quantities are typed per operator line: the piece amount is
        computed from that quantity (qty x unit price x rate factor), while the
        weight percentage remains the crew allocation reference and must still
        total 100% on confirm."""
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
        # Auto-populate & allocate team members if a team is selected
        for rep in self:
            if rep.state != 'draft':
                continue
            if rep.team_id and not rep.line_ids:
                rep.action_load_team_members()
            elif rep.line_ids:
                rep._allocate_team_lines()
            # The crew allocation must cover exactly 100% of the crew share
            # before the report is confirmed — but only for split-by-weight
            # lines: by-quantity lines share the good quantity instead, their
            # rows carry no meaningful weights (the weight no longer enters
            # the piece amount, which is driven by the operator quantities)
            weight_lines = rep.line_ids.filtered(
                lambda line: line.qty_calc_mode == 'weight')
            if weight_lines:
                total_weight = sum(weight_lines.mapped('weight'))
                if abs(total_weight - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                    raise UserError(_(
                        'The operator weights of report %s must add up to 100%% '
                        '(current total: %s). Lock the operators whose share is '
                        'decided and let the others split the remainder, or use '
                        'the Equal Split button.',
                        rep.name,
                        f'{total_weight:.3f}',
                    ))
        return super().action_confirm()

    @api.model
    def _resolve_pass_log_team(self, logs, workcenter_id, team_id=False):
        """Resolve the production team of reports aggregated from pass logs.

        Overrides the team-agnostic hook of mes_core: an explicit ``team_id``
        wins, then the team stamped on the pass logs, then the on-duty team
        of the work center. Returns ``(team_id, allocation_mode)``.
        """
        if not team_id:
            wc = self.env['mrp.workcenter'].browse(workcenter_id)
            team_id = (logs.mapped('team_id')[:1].id if logs.mapped('team_id') else False) or wc.current_team_id.id
        team = self.env['mes.team'].browse(team_id) if team_id else self.env['mes.team']
        return (team.id if team else False), (team.default_allocation_mode if team else 'weight')

    @api.model
    def _load_pass_log_team_lines(self, rep):
        """Populate the operator lines of an aggregated report from its team.

        Overrides the empty hook of mes_core.
        """
        if rep.team_id and rep.team_id.member_ids.filtered('active'):
            rep.action_load_team_members()
