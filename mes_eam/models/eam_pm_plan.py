# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class EamPmTemplate(models.Model):
    _name = 'eam.pm.template'
    _description = 'EAM PM Template'
    _order = 'name, id'
    _check_company_auto = True

    name = fields.Char(string='Template Name', required=True)
    code = fields.Char(string='Template Code', copy=False, index='btree_not_null')
    active = fields.Boolean(default=True)
    equipment_category_id = fields.Many2one(
        'maintenance.equipment.category',
        string='Equipment Category',
        check_company=True,
    )
    item_ids = fields.One2many(
        'eam.pm.template.item',
        'template_id',
        string='PM Items',
        copy=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )


class EamPmTemplateItem(models.Model):
    _name = 'eam.pm.template.item'
    _description = 'EAM PM Template Item'
    _order = 'sequence, id'

    template_id = fields.Many2one(
        'eam.pm.template',
        string='Template',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    name = fields.Char(string='PM Item', required=True)
    check_method = fields.Char(string='Check Method')
    standard_desc = fields.Char(string='Standard / Criteria')
    value_type = fields.Selection(
        [
            ('pass_fail', 'Pass / Fail'),
            ('numeric', 'Numeric Range'),
        ],
        string='Input Type',
        default='pass_fail',
        required=True,
    )
    min_val = fields.Float(string='Min Value', digits=(16, 4))
    max_val = fields.Float(string='Max Value', digits=(16, 4))
    uom = fields.Char(string='Unit')
    is_mandatory = fields.Boolean(string='Mandatory', default=True)

    @api.constrains('value_type', 'min_val', 'max_val')
    def _check_numeric_range(self):
        for item in self:
            if item.value_type == 'numeric' and item.min_val > item.max_val:
                raise ValidationError(_('Min value cannot be greater than max value on item %s.', item.name))


class EamPmPlan(models.Model):
    _name = 'eam.pm.plan'
    _description = 'EAM Preventive Maintenance Plan (Calendar & Counter)'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='PM Plan Name', required=True)
    active = fields.Boolean(default=True)
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        required=True,
        index=True,
        check_company=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        related='equipment_id.workcenter_id',
        store=True,
    )
    maintenance_team_id = fields.Many2one(
        'maintenance.team',
        string='Maintenance Team',
        check_company=True,
    )
    trigger_type = fields.Selection(
        [
            ('calendar', 'Calendar Cycle'),
            ('counter', 'Operating Counter'),
            ('both', 'Calendar & Counter (Whichever Comes First)'),
        ],
        string='Trigger Mode',
        default='calendar',
        required=True,
        tracking=True,
    )
    # Calendar trigger settings
    interval_days = fields.Integer(string='Interval (Days)', default=30)
    last_pm_date = fields.Date(string='Last PM Date')
    next_pm_date = fields.Date(
        string='Next PM Due Date',
        compute='_compute_next_pm_date',
        store=True,
        readonly=False,
        index='btree_not_null',
    )
    warning_days = fields.Integer(string='Advance Warning (Days)', default=3)

    # Counter trigger settings
    counter_interval = fields.Float(
        string='Counter Interval',
        default=0.0,
        help='Trigger PM every N counter units (e.g. 1,000,000 placement points or 500 running hours).',
    )
    last_pm_counter = fields.Float(string='Last PM Counter', default=0.0)
    next_pm_counter = fields.Float(
        string='Next PM Counter Threshold',
        compute='_compute_next_pm_counter',
        store=True,
        readonly=False,
    )

    # Overdue lock settings (opt-in)
    lock_on_overdue = fields.Boolean(
        string='Lock Station When Overdue',
        default=False,
        help='When enabled, exceeding the PM threshold plus grace locks the bound work center.',
    )
    overdue_grace_days = fields.Integer(string='Overdue Grace (Days)', default=0)
    overdue_grace_counter = fields.Float(string='Overdue Grace (Counter)', default=0.0)

    instruction_text = fields.Html(string='PM Instructions')
    template_id = fields.Many2one(
        'eam.pm.template',
        string='PM Item Template',
        check_company=True,
    )
    item_ids = fields.One2many(
        'eam.pm.plan.item',
        'pm_plan_id',
        string='PM Items',
        copy=True,
    )
    request_ids = fields.One2many('maintenance.request', 'pm_plan_id', string='Generated PM Requests')
    last_request_id = fields.Many2one('maintenance.request', string='Latest PM Request', readonly=True)
    is_due = fields.Boolean(string='PM Due', compute='_compute_is_due')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.constrains('trigger_type', 'interval_days', 'counter_interval')
    def _check_intervals(self):
        for plan in self:
            if plan.trigger_type in ('calendar', 'both') and plan.interval_days <= 0:
                raise ValidationError(_('Calendar PM interval (days) must be positive.'))
            if plan.trigger_type in ('counter', 'both') and plan.counter_interval <= 0:
                raise ValidationError(_('Counter PM interval must be positive.'))

    @api.depends('last_pm_date', 'interval_days', 'trigger_type')
    def _compute_next_pm_date(self):
        for plan in self:
            if plan.trigger_type in ('calendar', 'both') and plan.last_pm_date and plan.interval_days > 0:
                plan.next_pm_date = plan.last_pm_date + timedelta(days=plan.interval_days)
            elif not plan.next_pm_date and plan.trigger_type in ('calendar', 'both') and plan.interval_days > 0:
                plan.next_pm_date = fields.Date.context_today(plan) + timedelta(days=plan.interval_days)

    @api.depends('last_pm_counter', 'counter_interval', 'trigger_type')
    def _compute_next_pm_counter(self):
        for plan in self:
            if plan.trigger_type in ('counter', 'both') and plan.counter_interval > 0:
                plan.next_pm_counter = plan.last_pm_counter + plan.counter_interval

    @api.depends(
        'trigger_type', 'next_pm_date', 'next_pm_counter',
        'equipment_id.total_counter', 'active',
    )
    def _compute_is_due(self):
        today = fields.Date.context_today(self)
        for plan in self:
            if not plan.active:
                plan.is_due = False
                continue
            cal_due = (
                plan.trigger_type in ('calendar', 'both')
                and plan.next_pm_date
                and plan.next_pm_date <= today
            )
            cnt_due = (
                plan.trigger_type in ('counter', 'both')
                and plan.next_pm_counter > 0
                and plan.equipment_id.total_counter >= plan.next_pm_counter
            )
            plan.is_due = bool(cal_due or cnt_due)

    @api.onchange('template_id')
    def _onchange_template_id(self):
        """Bring template PM items into the plan lines as soon as the template is picked."""
        self.item_ids = [
            fields.Command.create({
                'sequence': item.sequence,
                'name': item.name,
                'check_method': item.check_method,
                'standard_desc': item.standard_desc,
                'value_type': item.value_type,
                'min_val': item.min_val,
                'max_val': item.max_val,
                'uom': item.uom,
                'is_mandatory': item.is_mandatory,
            })
            for item in self.template_id.item_ids
        ] or [(5, 0, 0)]

    @api.model_create_multi
    def create(self, vals_list):
        """Fill plan items from the template as a fallback when only the template is given."""
        for vals in vals_list:
            if not vals.get('item_ids') and vals.get('template_id'):
                template = self.env['eam.pm.template'].browse(vals['template_id'])
                vals['item_ids'] = [
                    fields.Command.create({
                        'sequence': item.sequence,
                        'name': item.name,
                        'check_method': item.check_method,
                        'standard_desc': item.standard_desc,
                        'value_type': item.value_type,
                        'min_val': item.min_val,
                        'max_val': item.max_val,
                        'uom': item.uom,
                        'is_mandatory': item.is_mandatory,
                    })
                    for item in template.item_ids
                ]
        return super().create(vals_list)

    def _is_overdue_for_lock(self, check_date=None):
        self.ensure_one()
        if not self.active or not self.lock_on_overdue:
            return False
        today = check_date or fields.Date.context_today(self)
        cal_overdue = (
            self.trigger_type in ('calendar', 'both')
            and self.next_pm_date
            and today > self.next_pm_date + timedelta(days=max(0, self.overdue_grace_days))
        )
        cnt_overdue = (
            self.trigger_type in ('counter', 'both')
            and self.next_pm_counter > 0
            and self.equipment_id.total_counter >= (self.next_pm_counter + max(0.0, self.overdue_grace_counter))
        )
        return bool(cal_overdue or cnt_overdue)

    def action_check_and_trigger(self, check_date=None):
        """Evaluate calendar and counter thresholds, create PM requests, and apply overdue lock."""
        today = check_date or fields.Date.context_today(self)
        created_requests = self.env['maintenance.request']
        for plan in self.filtered('active'):
            eq = plan.equipment_id
            cal_due = (
                plan.trigger_type in ('calendar', 'both')
                and plan.next_pm_date
                and plan.next_pm_date <= today
            )
            cnt_due = (
                plan.trigger_type in ('counter', 'both')
                and plan.next_pm_counter > 0
                and eq.total_counter >= plan.next_pm_counter
            )
            if cal_due or cnt_due:
                # Odoo 19: an open request is neither in a done stage nor archived.
                open_req = plan.request_ids.filtered(lambda r: not r.done and not r.archive)
                if not open_req:
                    reason = _('Counter threshold %(cur)s / %(thr)s', cur=eq.total_counter, thr=plan.next_pm_counter) if cnt_due else _('Calendar due %(due)s', due=plan.next_pm_date)
                    req_vals = {
                        'name': _('[PM] %(plan)s - %(eq)s', plan=plan.name, eq=eq.name),
                        'equipment_id': eq.id,
                        'maintenance_type': 'preventive',
                        'pm_plan_id': plan.id,
                        'auto_create_downtime': False,
                        'instruction_text': plan.instruction_text,
                        'pm_item_ids': [
                            fields.Command.create({
                                'sequence': i.sequence,
                                'name': i.name,
                                'check_method': i.check_method,
                                'standard_desc': i.standard_desc,
                                'value_type': i.value_type,
                                'min_val': i.min_val,
                                'max_val': i.max_val,
                                'uom': i.uom,
                                'is_mandatory': i.is_mandatory,
                            })
                            for i in plan.item_ids
                        ],
                        'description': _('Auto-triggered PM (%s).', reason),
                        'company_id': plan.company_id.id,
                    }
                    if plan.maintenance_team_id:
                        req_vals['maintenance_team_id'] = plan.maintenance_team_id.id
                    req = self.env['maintenance.request'].create(req_vals)
                    plan.last_request_id = req.id
                    created_requests |= req
            if plan._is_overdue_for_lock(check_date=today) and not eq.pm_overdue_locked:
                eq.pm_overdue_locked = True
        return created_requests

    def _on_pm_request_done(self, request):
        """Roll forward PM schedule/counter thresholds and release overdue lock when PM completes."""
        today = request.close_date or fields.Date.context_today(self)
        for plan in self:
            eq = plan.equipment_id
            vals = {}
            if plan.trigger_type in ('calendar', 'both'):
                vals['last_pm_date'] = today
                vals['next_pm_date'] = today + timedelta(days=plan.interval_days)
            if plan.trigger_type in ('counter', 'both'):
                vals['last_pm_counter'] = eq.total_counter
                vals['next_pm_counter'] = eq.total_counter + plan.counter_interval
            if vals:
                plan.write(vals)
            # Release overdue lock if no active plan on this equipment remains overdue
            still_overdue = any(p._is_overdue_for_lock(check_date=today) for p in eq.pm_plan_ids)
            if not still_overdue and eq.pm_overdue_locked:
                eq.pm_overdue_locked = False

    @api.model
    def _cron_check_pm_plans(self):
        plans = self.search([('active', '=', True)])
        plans.action_check_and_trigger()


class EamPmPlanItem(models.Model):
    _name = 'eam.pm.plan.item'
    _description = 'EAM PM Plan Item'
    _order = 'sequence, id'

    pm_plan_id = fields.Many2one(
        'eam.pm.plan',
        string='PM Plan',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    name = fields.Char(string='PM Item', required=True)
    check_method = fields.Char(string='Check Method')
    standard_desc = fields.Char(string='Standard / Criteria')
    value_type = fields.Selection(
        [
            ('pass_fail', 'Pass / Fail'),
            ('numeric', 'Numeric Range'),
        ],
        string='Input Type',
        default='pass_fail',
        required=True,
    )
    min_val = fields.Float(string='Min Value', digits=(16, 4))
    max_val = fields.Float(string='Max Value', digits=(16, 4))
    uom = fields.Char(string='Unit')
    is_mandatory = fields.Boolean(string='Mandatory', default=True)

    @api.constrains('value_type', 'min_val', 'max_val')
    def _check_numeric_range(self):
        for item in self:
            if item.value_type == 'numeric' and item.min_val > item.max_val:
                raise ValidationError(_('Min value cannot be greater than max value on item %s.', item.name))
