# Part of Odoo. See LICENSE file for full copyright and licensing details.

from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# a valid set of weights always totals this value (percent)
WEIGHT_TOTAL = 100.0
# tolerance accepted when checking that weights add up to 100%
WEIGHT_TOLERANCE = 0.001


def equal_split_weights(total, count):
    """Split ``total`` into ``count`` even shares rounded to 3 decimals.

    The last share absorbs the rounding residual so the shares always add up
    exactly to ``total`` (e.g. 100 over 3 members -> 33.333 / 33.333 / 33.334).
    """
    if count <= 0:
        return []
    base = round(total / count, 3)
    shares = [base] * (count - 1)
    shares.append(round(total - base * (count - 1), 3))
    return shares


class MesTeam(models.Model):
    _name = 'mes.team'
    _description = 'MES Production Team / Crew'
    _order = 'code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'Team code must be unique per company.',
    )

    code = fields.Char(string='Team Code', required=True, index=True)
    name = fields.Char(string='Team Name', required=True)
    department_id = fields.Many2one('hr.department', string='Department', check_company=True)
    leader_id = fields.Many2one('hr.employee', string='Team Leader', check_company=True)
    shift = fields.Selection(
        [
            ('day', 'Day Shift'),
            ('night', 'Night Shift'),
            ('mid', 'Mid Shift'),
        ],
        string='Default Shift',
        default='day',
        required=True,
    )
    default_allocation_mode = fields.Selection(
        [
            ('equal', 'Equal Split by Headcount'),
            ('weight', 'Proportional by Member Weight'),
            ('hours', 'Proportional by Worked Hours'),
        ],
        string='Default Allocation Mode',
        default='weight',
        required=True,
    )
    workcenter_ids = fields.Many2many(
        'mrp.workcenter',
        'mes_team_workcenter_rel',
        'team_id',
        'workcenter_id',
        string='Assigned Work Centers',
        check_company=True,
    )
    member_ids = fields.One2many('mes.team.member', 'team_id', string='Team Members', copy=True)
    active_member_count = fields.Integer(
        string='Active Members',
        compute='_compute_active_member_count',
    )
    total_weight = fields.Float(
        string='Total Weight (%)',
        compute='_compute_total_weight',
        digits=(16, 3),
        help='Sum of the weights of the active members. The team is the template '
             'for work report lines, so a valid team always totals 100.000%.',
    )
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('member_ids.active')
    def _compute_active_member_count(self):
        for team in self:
            team.active_member_count = len(team.member_ids.filtered('active'))

    @api.depends('member_ids.weight', 'member_ids.active')
    def _compute_total_weight(self):
        for team in self:
            team.total_weight = sum(team.member_ids.filtered('active').mapped('weight'))

    @api.onchange('member_ids')
    def _onchange_member_ids(self):
        """Smart weight split on the team form ("edit one, lock one"): the
        members whose weight the user typed keep their value (weight_fixed is
        set by the line onchange), the remaining weight is shared evenly
        between the other active members so the total stays 100.000%."""
        self._apply_weight_autosplit()

    def _apply_weight_autosplit(self):
        """Share the weight left over by the fixed active members evenly
        between the unfixed active members (3-decimal split, the last member
        absorbs the rounding residual).

        Works both on in-memory records (form onchange) and on saved records
        (add / remove / on-duty toggle written through the ORM).
        """
        for team in self:
            members = team.member_ids.filtered('active')
            if not members:
                continue
            fixed = members.filtered('weight_fixed')
            unfixed = members - fixed
            if not unfixed:
                continue
            remaining = round(WEIGHT_TOTAL - sum(fixed.mapped('weight')), 3)
            for member, share in zip(unfixed, equal_split_weights(remaining, len(unfixed))):
                if member.weight != share:
                    member.weight = share

    def action_equal_split_weights(self):
        """'Equal Split' button: drop every lock and give each active member
        the same percentage of the 100%."""
        for team in self:
            members = team.member_ids.filtered('active')
            for member, share in zip(members, equal_split_weights(WEIGHT_TOTAL, len(members))):
                member.write({'weight': share, 'weight_fixed': False})

    @api.constrains('member_ids')
    def _check_member_weights(self):
        """The team is the template copied onto work report lines: when it has
        active members, each weight is a percentage in (0, 100] and together
        they must add up to 100.000%."""
        for team in self:
            members = team.member_ids.filtered('active')
            if not members:
                continue
            for member in members:
                if not (0 < member.weight <= WEIGHT_TOTAL):
                    raise ValidationError(_(
                        'The weight of %(employee)s in team %(team)s must be a '
                        'percentage between 0 and 100.',
                        employee=member.employee_id.display_name,
                        team=team.display_name,
                    ))
            total = sum(members.mapped('weight'))
            if abs(total - WEIGHT_TOTAL) > WEIGHT_TOLERANCE:
                raise ValidationError(_(
                    'The weights of the active members of team %(team)s must add up '
                    'to 100%% (current total: %(total)s). Lock the members whose share '
                    'is decided and let the others split the remainder, or use the '
                    'Equal Split button.',
                    team=team.display_name,
                    total=f'{total:.3f}',
                ))

    def action_set_on_duty(self):
        """Set this team as current_team_id on all its assigned work centers."""
        for team in self:
            if team.workcenter_ids:
                team.workcenter_ids.write({'current_team_id': team.id})


class MesTeamMember(models.Model):
    _name = 'mes.team.member'
    _description = 'MES Production Team Member'
    _order = 'role, id'

    _team_employee_uniq = models.Constraint(
        'unique (team_id, employee_id)',
        'An employee can only appear once in the same production team.',
    )

    team_id = fields.Many2one(
        'mes.team',
        string='Team',
        required=True,
        ondelete='cascade',
        index=True,
    )
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    role = fields.Selection(
        [
            ('leader', 'Team Leader'),
            ('operator', 'Operator'),
            ('tech', 'Technician'),
            ('qc', 'Line QC'),
        ],
        string='Role',
        default='operator',
        required=True,
    )
    weight = fields.Float(
        string='Weight (%)',
        default=0.0,
        required=True,
        digits=(16, 3),
        help='Share of the team piece-rate in percent (0 < weight <= 100). '
             'Members with a fixed weight keep their exact value; the others '
             'automatically share the remaining percentage evenly.',
    )
    weight_fixed = fields.Boolean(
        string='Fixed Weight',
        default=False,
        help='Lock this member weight: editing a weight locks it, clearing it '
             'unlocks it so the member shares the remaining percentage again.',
    )
    active = fields.Boolean(string='On Duty', default=True)

    @api.onchange('weight')
    def _onchange_weight(self):
        """Manual edit on the form: typing a weight locks the member (its
        value is kept exactly as typed), clearing it unlocks the member (it
        then gets an even share of the remaining percentage)."""
        self.weight_fixed = (self.weight or 0.0) > 0

    @api.model_create_multi
    def create(self, vals_list):
        # a weight provided at creation locks the member, exactly like a
        # manual edit on the form; members created without weight stay
        # unlocked and take an even share of the remainder
        for vals in vals_list:
            if 'weight' in vals and 'weight_fixed' not in vals:
                vals['weight_fixed'] = (vals['weight'] or 0.0) > 0
        # The weight constraints are validated inside create(), before the
        # rebalance below runs: give the unlocked newcomers a provisional
        # share of the remainder right away so they are born valid.
        # _apply_weight_autosplit() then re-shares the remainder exactly
        # across every unlocked active member.
        newcomers = defaultdict(int)                # {team_id: unlocked newcomers}
        for vals in vals_list:
            if vals.get('team_id') and not vals.get('weight_fixed'):
                newcomers[vals['team_id']] += 1
        for team in self.env['mes.team'].browse(newcomers).exists():
            active = team.member_ids.filtered('active')
            fixed_weight = sum(active.filtered('weight_fixed').mapped('weight'))
            unlocked = len(active.filtered(lambda m: not m.weight_fixed)) + newcomers[team.id]
            share = round((WEIGHT_TOTAL - fixed_weight) / unlocked, 3) if unlocked else 0.0
            for vals in vals_list:
                if (
                    vals.get('team_id') == team.id
                    and not vals.get('weight_fixed')
                    and (vals.get('weight') or 0.0) <= 0
                ):
                    vals['weight'] = share
        members = super().create(vals_list)
        # headcount grew: re-share the remainder so the team keeps totaling 100%
        for team in members.mapped('team_id'):
            team._apply_weight_autosplit()
        return members

    def write(self, vals):
        old_teams = self.mapped('team_id')
        res = super().write(vals)
        # on-duty toggle or team move: re-share the remainder so the team
        # keeps totaling 100% (weight-only edits are left untouched: the form
        # already redistributed them through its own onchange)
        if {'active', 'team_id'} & vals.keys():
            for team in (old_teams | self.mapped('team_id')).exists():
                team._apply_weight_autosplit()
        return res

    def unlink(self):
        teams = self.mapped('team_id')
        res = super().unlink()
        # headcount shrank: re-share the remainder so the team keeps totaling 100%
        for team in teams.exists():
            team._apply_weight_autosplit()
        return res

    @api.constrains('weight', 'active')
    def _check_weight(self):
        for member in self:
            if member.active and not (0 < member.weight <= WEIGHT_TOTAL):
                raise ValidationError(_(
                    'The weight of %(employee)s must be a percentage between 0 and 100.',
                    employee=member.employee_id.display_name,
                ))
