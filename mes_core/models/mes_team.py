# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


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
        string='Allocation Weight',
        default=1.0,
        required=True,
        help='Relative weight used for piece-rate allocation (e.g. leader 1.2, operator 1.0, trainee 0.8).',
    )
    active = fields.Boolean(string='On Duty', default=True)

    @api.constrains('weight')
    def _check_weight(self):
        for member in self:
            if member.weight <= 0:
                raise ValidationError(_('Member allocation weight must be greater than zero.'))
