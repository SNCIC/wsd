# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

KNOWLEDGE_TYPE_SELECTION = [
    ('case', 'Fault Case'),
    ('sop', 'Standard Operating Procedure'),
    ('tip', 'Repair Tip'),
    ('faq', 'FAQ'),
]


class EamKnowledge(models.Model):
    """Equipment knowledge base: fault cases, SOPs, repair tips and FAQs."""

    _name = 'eam.knowledge'
    _description = 'Equipment Knowledge'
    _order = 'id desc'

    kb_code = fields.Char(
        string='Knowledge Reference',
        default='/',
        copy=False,
        readonly=True,
        index=True,
    )
    name = fields.Char(string='Knowledge Title', required=True)
    knowledge_type = fields.Selection(
        KNOWLEDGE_TYPE_SELECTION,
        string='Knowledge Type',
        required=True,
        default='case',
        index=True,
    )
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        index=True,
        ondelete='set null',
    )
    equipment_category_id = fields.Many2one(
        'maintenance.equipment.category',
        string='Applicable Equipment Category',
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    summary = fields.Char(string='Summary')
    content = fields.Html(string='Content')

    fault_phenomenon = fields.Html(string='Fault Phenomenon')
    fault_cause = fields.Html(string='Fault Cause')
    solution = fields.Html(string='Solution')
    preventive_measures = fields.Html(string='Preventive Measures')

    step_ids = fields.One2many(
        'eam.knowledge.step',
        'knowledge_id',
        string='SOP Steps',
    )
    sop_tools = fields.Char(string='Required Tools')
    sop_spare_parts = fields.Char(string='Required Spare Parts')
    sop_safety_notes = fields.Html(string='Safety Notes')

    tip_scenario = fields.Char(string='Applicable Scenario')
    faq_answer = fields.Html(string='Answer')

    view_count = fields.Integer(string='Views', readonly=True, copy=False, default=0)
    like_user_ids = fields.Many2many(
        'res.users',
        relation='eam_knowledge_like_rel',
        string='Liked By',
        copy=False,
    )
    favorite_user_ids = fields.Many2many(
        'res.users',
        relation='eam_knowledge_favorite_rel',
        string='Favorited By',
        copy=False,
    )
    like_count = fields.Integer(string='Likes', compute='_compute_counts')
    favorite_count = fields.Integer(string='Favorites', compute='_compute_counts')
    liked_by_me = fields.Boolean(compute='_compute_counts')
    favorited_by_me = fields.Boolean(compute='_compute_counts')

    version = fields.Char(string='Version', default='1.0', required=True)
    parent_id = fields.Many2one(
        'eam.knowledge',
        string='Parent Knowledge',
        index=True,
        ondelete='set null',
    )
    note = fields.Char(string='Notes')

    _name_company_uniq = models.Constraint(
        'unique (name, company_id)',
        'A knowledge entry with this title already exists for the company.',
    )

    @api.depends('like_user_ids', 'favorite_user_ids')
    def _compute_counts(self):
        for knowledge in self:
            knowledge.like_count = len(knowledge.like_user_ids)
            knowledge.favorite_count = len(knowledge.favorite_user_ids)
            knowledge.liked_by_me = self.env.user in knowledge.like_user_ids
            knowledge.favorited_by_me = self.env.user in knowledge.favorite_user_ids

    @api.constrains('knowledge_type', 'fault_phenomenon', 'fault_cause', 'solution')
    def _check_case_fields(self):
        for knowledge in self:
            if knowledge.knowledge_type != 'case':
                continue
            if not (knowledge.fault_phenomenon and knowledge.fault_cause
                    and knowledge.solution):
                raise ValidationError(_(
                    'A fault case requires the fault phenomenon, the fault '
                    'cause and the solution.'))

    @api.constrains('knowledge_type', 'step_ids', 'faq_answer')
    def _check_type_content(self):
        for knowledge in self:
            if knowledge.knowledge_type == 'sop' and not knowledge.step_ids:
                raise ValidationError(_(
                    'A standard operating procedure requires at least one step.'))
            if knowledge.knowledge_type == 'faq' and not knowledge.faq_answer:
                raise ValidationError(_('An FAQ requires an answer.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('kb_code') or vals['kb_code'] == '/':
                vals['kb_code'] = self.env['ir.sequence'].next_by_code(
                    'eam.knowledge') or '/'
        return super().create(vals_list)

    def action_view(self):
        self.ensure_one()
        self.view_count += 1
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'eam.knowledge',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_toggle_like(self):
        for knowledge in self:
            if self.env.user in knowledge.like_user_ids:
                knowledge.like_user_ids = [fields.Command.unlink(self.env.user.id)]
            else:
                knowledge.like_user_ids = [fields.Command.link(self.env.user.id)]

    def action_toggle_favorite(self):
        for knowledge in self:
            if self.env.user in knowledge.favorite_user_ids:
                knowledge.favorite_user_ids = [fields.Command.unlink(self.env.user.id)]
            else:
                knowledge.favorite_user_ids = [fields.Command.link(self.env.user.id)]


class EamKnowledgeStep(models.Model):
    _name = 'eam.knowledge.step'
    _description = 'Equipment Knowledge Step'
    _order = 'sequence, id'

    knowledge_id = fields.Many2one(
        'eam.knowledge',
        string='Knowledge',
        required=True,
        index=True,
        ondelete='cascade',
    )
    sequence = fields.Integer(default=10)
    name = fields.Char(string='Step', required=True)
    instruction = fields.Char(string='Instruction')
    image = fields.Image(string='Picture', max_width=1280, max_height=1280)
    warning = fields.Char(string='Warning')
