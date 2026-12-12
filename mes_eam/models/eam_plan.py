# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re
from datetime import timedelta, timezone

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

CHECK_TRIGGER_KEY = 'eam_check_trigger_time'
CAL_TRIGGER_KEY = 'eam_cal_trigger_time'
TIME_PATTERN = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
GENERATION_WINDOW = 15  # minutes after the trigger time a run still counts


class EamPlanGenerationLog(models.Model):
    """Audit trail of one automatic plan run (spot check / calibration / PM)."""

    _name = 'eam.plan.generation.log'
    _description = 'EAM Plan Generation Log'
    _order = 'id desc'

    plan_kind = fields.Selection(
        [
            ('check', 'Spot Check'),
            ('cal', 'Calibration'),
            ('pm', 'Preventive Maintenance'),
        ],
        string='Plan Kind',
        required=True,
        index=True,
    )
    plan_label = fields.Char(string='Plan')
    generation_date = fields.Date(string='Generation Date', required=True, index=True)
    trigger_time = fields.Char(string='Trigger Time')
    expected_count = fields.Integer(string='Expected Count')
    generated_count = fields.Integer(string='Generated Count')
    skipped_count = fields.Integer(string='Skipped Count')
    failed_count = fields.Integer(string='Failed Count')
    run_status = fields.Selection(
        [
            ('success', 'Success'),
            ('partial', 'Partial'),
            ('failed', 'Failed'),
        ],
        string='Run Status',
        required=True,
    )
    error_detail = fields.Text(string='Error Detail')
    execution_time = fields.Datetime(string='Execution Time')
    company_id = fields.Many2one('res.company', string='Company', index=True)

    @api.model
    def _trigger_datetime(self, key, now):
        """Parse the business trigger time (local wall clock) into a UTC datetime."""
        raw = self.env['ir.config_parameter'].sudo().get_param(key, '08:00')
        try:
            hour_str, minute_str = (raw or '08:00').strip().split(':')
            hour, minute = int(hour_str), int(minute_str)
            assert 0 <= hour <= 23 and 0 <= minute <= 59
        except (ValueError, AssertionError):
            hour, minute = 8, 0
        tz_name = (
            self.env.context.get('tz')
            or self.env.user.tz
            or self.env.ref('base.user_admin').sudo().tz
            or 'UTC'
        )
        local_now = fields.Datetime.context_timestamp(self.with_context(tz=tz_name), now)
        trigger_local = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return trigger_local.astimezone(timezone.utc).replace(tzinfo=None)

    @api.model
    def _trigger_time_display(self, key):
        raw = self.env['ir.config_parameter'].sudo().get_param(key, '08:00')
        return (raw or '08:00').strip()

    @api.model
    def _in_window(self, key, now):
        """Whether now is in the once-a-day window right after the trigger time."""
        trigger = self._trigger_datetime(key, now)
        return trigger <= now <= trigger + timedelta(minutes=GENERATION_WINDOW)

    @api.model
    def _log(self, kind, label, today, trigger, **values):
        values.update({
            'plan_kind': kind,
            'plan_label': label,
            'generation_date': today,
            'trigger_time': trigger,
            'run_status': values.get('run_status', 'success'),
            'company_id': values.get('company_id') or self.env.company.id,
        })
        return self.create(values)


class EamCheckPlan(models.Model):
    """Spot check plan, one per equipment category.

    The shared cron generates the day's ``eam.daily.check`` for every
    equipment of the category whose cycle is due.
    """

    _name = 'eam.check.plan'
    _description = 'Equipment Spot Check Plan'
    _order = 'equipment_category_id, id'
    _check_company_auto = True

    equipment_category_id = fields.Many2one(
        'maintenance.equipment.category',
        string='Equipment Category',
        required=True,
        index=True,
        check_company=True,
    )
    template_id = fields.Many2one(
        'eam.daily.check.template',
        string='Check Template',
        check_company=True,
        help='Template copied onto the generated daily check. Defaults to the '
             'template of the same equipment category.',
    )
    cycle_type = fields.Selection(
        [
            ('daily', 'Daily'),
            ('weekly', 'Weekly'),
            ('monthly', 'Monthly'),
            ('quarterly', 'Quarterly'),
            ('custom', 'Custom'),
        ],
        string='Cycle Type',
        required=True,
        default='daily',
    )
    custom_cycle_days = fields.Integer(
        string='Custom Cycle (days)',
        help='Used with the Custom cycle: due every N days from the last check.',
    )
    start_date = fields.Date(
        string='Start Date',
        required=True,
        default=fields.Date.context_today,
    )
    last_generation_date = fields.Date(string='Last Generation Date', readonly=True)
    note = fields.Text(string='Notes')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        index=True,
    )

    _category_uniq = models.Constraint(
        'unique (equipment_category_id)',
        'Only one spot check plan is allowed per equipment category.',
    )

    @api.constrains('cycle_type', 'custom_cycle_days')
    def _check_custom_cycle(self):
        for plan in self:
            if plan.cycle_type == 'custom' and plan.custom_cycle_days < 1:
                raise ValidationError(_('The custom cycle must be at least 1 day.'))

    def _is_equipment_due_today(self, equipment, today):
        """Due rule anchored on the last check, falling back to the start date."""
        self.ensure_one()
        start = self.start_date
        if today < start:
            return False
        last = equipment.last_daily_check_date
        anchor = last if last else start
        if self.cycle_type == 'daily':
            return today > anchor if last else today >= anchor
        if self.cycle_type == 'weekly':
            days = (today - anchor).days
            return days % 7 == 0 and (not last or days >= 7)
        if self.cycle_type == 'custom':
            days = (today - anchor).days
            cycle = self.custom_cycle_days
            return days % cycle == 0 and (not last or days >= cycle)
        months_step = 1 if self.cycle_type == 'monthly' else 3
        month_index = (today.year - anchor.year) * 12 + (today.month - anchor.month)
        if month_index % months_step:
            return False
        return anchor + relativedelta(months=month_index) == today

    def _get_template(self):
        self.ensure_one()
        return self.template_id or self.env['eam.daily.check.template'].search(
            [('equipment_category_id', '=', self.equipment_category_id.id)],
            limit=1,
        )

    def _generate_for_today(self, today, now, trigger):
        self.ensure_one()
        log_model = self.env['eam.plan.generation.log']
        label = self.equipment_category_id.display_name
        template = self._get_template()
        if not template:
            log_model._log(
                'check', label, today, trigger,
                run_status='failed',
                failed_count=1,
                error_detail=_('No check template for the equipment category.'),
            )
            return
        equipments = self.env['maintenance.equipment'].search([
            ('category_id', '=', self.equipment_category_id.id),
            ('active', '=', True),
            ('asset_status', 'in', ['enabled', 'repair']),
        ]).filtered(lambda eq: self._is_equipment_due_today(eq, today))
        if not equipments:
            return
        Check = self.env['eam.daily.check']
        generated = skipped = 0
        for equipment in equipments:
            already = Check.search_count([
                ('equipment_id', '=', equipment.id),
                ('check_date', '=', today),
            ])
            if already:
                skipped += 1
                continue
            Check.create({
                'equipment_id': equipment.id,
                'template_id': template.id,
                'check_date': today,
                'shift': 'day',
                'company_id': equipment.company_id.id or self.env.company.id,
            })
            generated += 1
        self.last_generation_date = today
        log_model._log(
            'check', label, today, trigger,
            expected_count=len(equipments),
            generated_count=generated,
            skipped_count=skipped,
            run_status='success' if generated else 'partial',
        )

    @api.model
    def _cron_generate_check_tasks(self):
        now = fields.Datetime.now()
        log_model = self.env['eam.plan.generation.log']
        if not log_model._in_window(CHECK_TRIGGER_KEY, now):
            return
        today = fields.Date.context_today(self)
        trigger = log_model._trigger_time_display(CHECK_TRIGGER_KEY)
        for plan in self.search([('active', '=', True)]):
            if plan.last_generation_date == today:
                continue
            plan._generate_for_today(today, now, trigger)


class EamCalPlan(models.Model):
    """Calibration plan of one instrument: cycle length and advance warning."""

    _name = 'eam.cal.plan'
    _description = 'Equipment Calibration Plan'
    _order = 'equipment_id, id'
    _check_company_auto = True

    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        required=True,
        index=True,
        ondelete='cascade',
        check_company=True,
    )
    company_id = fields.Many2one(
        related='equipment_id.company_id',
        string='Company',
        store=True,
        index=True,
    )
    is_certified = fields.Boolean(
        string='Certified Calibration',
        help='Anchor the cycle on the last certified calibration, otherwise on '
             'the last internal one.',
    )
    cycle_months = fields.Integer(
        string='Cycle (months)',
        required=True,
        default=12,
    )
    advance_days = fields.Integer(
        string='Advance Days',
        required=True,
        default=30,
        help='The calibration task is generated this many days before falling due.',
    )
    initial_cal_date = fields.Date(
        string='Initial Calibration Date',
        required=True,
        default=fields.Date.context_today,
        help='Anchor used while the equipment carries no calibration date of '
             'this kind yet.',
    )
    last_task_id = fields.Many2one('eam.cal.task', string='Last Task', readonly=True)
    active = fields.Boolean(default=True)
    note = fields.Text(string='Notes')

    _equipment_cert_uniq = models.Constraint(
        'unique (equipment_id, is_certified)',
        'Only one certified and one non-certified calibration plan are allowed '
        'per equipment.',
    )

    @api.constrains('cycle_months', 'advance_days')
    def _check_numbers(self):
        for plan in self:
            if plan.cycle_months < 1:
                raise ValidationError(_('The cycle must be at least 1 month.'))
            if plan.advance_days < 0:
                raise ValidationError(_('The advance days cannot be negative.'))

    def _anchor_date(self):
        self.ensure_one()
        equipment = self.equipment_id
        if self.is_certified:
            ledger_date = equipment.last_external_calibration_date
        else:
            ledger_date = equipment.last_internal_calibration_date
        return (ledger_date and ledger_date.date()) or self.initial_cal_date

    def _due_date(self):
        self.ensure_one()
        return self._anchor_date() + relativedelta(months=self.cycle_months)

    def _creation_date(self):
        self.ensure_one()
        return self._due_date() - timedelta(days=self.advance_days)

    def _is_due(self, today):
        self.ensure_one()
        return today >= self._creation_date()

    @api.model
    def _cron_generate_cal_tasks(self):
        now = fields.Datetime.now()
        log_model = self.env['eam.plan.generation.log']
        if not log_model._in_window(CAL_TRIGGER_KEY, now):
            return
        today = fields.Date.context_today(self)
        trigger = log_model._trigger_time_display(CAL_TRIGGER_KEY)
        Task = self.env['eam.cal.task']
        for plan in self.search([('active', '=', True)]):
            if not plan._is_due(today):
                continue
            equipment = plan.equipment_id
            if equipment.asset_status not in ('enabled', 'repair'):
                continue
            open_tasks = Task.search_count([
                ('plan_id', '=', plan.id),
                ('state', '=', 'pending'),
            ])
            if open_tasks:
                continue
            task = Task.create({
                'plan_id': plan.id,
                'equipment_id': equipment.id,
                'task_date': today,
                'due_date': plan._due_date(),
                'responsible_user_id': equipment.calibration_user_id.id or False,
                'next_calibration_date': today + relativedelta(months=plan.cycle_months),
                'company_id': equipment.company_id.id or self.env.company.id,
            })
            plan.last_task_id = task.id
            log_model._log(
                'cal', equipment.display_name, today, trigger,
                expected_count=1,
                generated_count=1,
                run_status='success',
            )


class EamCalTask(models.Model):
    """Calibration task generated by a plan; registering it confirms a record."""

    _name = 'eam.cal.task'
    _description = 'Equipment Calibration Task'
    _order = 'task_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Task Reference',
        required=True,
        copy=False,
        default='/',
        readonly=True,
        index=True,
    )
    plan_id = fields.Many2one(
        'eam.cal.plan',
        string='Calibration Plan',
        required=True,
        index=True,
        ondelete='cascade',
    )
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        required=True,
        index=True,
        check_company=True,
    )
    task_date = fields.Date(
        string='Task Date',
        required=True,
        default=fields.Date.context_today,
        index=True,
    )
    due_date = fields.Date(string='Due Date')
    responsible_user_id = fields.Many2one(
        'res.users',
        string='Responsible',
        check_company=True,
    )
    state = fields.Selection(
        [
            ('pending', 'Pending'),
            ('done', 'Done'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='pending',
        required=True,
        index=True,
    )
    calibration_date = fields.Date(string='Calibration Date')
    cert_no = fields.Char(string='Certificate No.')
    next_calibration_date = fields.Date(string='Next Calibration Due Date')
    result = fields.Selection(
        [
            ('pass', 'Pass (Qualified)'),
            ('fail', 'Fail (Out of Tolerance)'),
        ],
        string='Result',
        default='pass',
        required=True,
    )
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code(
                    'eam.cal.task') or '/'
            if not vals.get('company_id') and vals.get('equipment_id'):
                equipment = self.env['maintenance.equipment'].browse(vals['equipment_id'])
                vals['company_id'] = equipment.company_id.id or self.env.company.id
        return super().create(vals_list)

    def action_register(self):
        """Archive the calibration certificate as a calibration record."""
        for task in self:
            if task.state != 'pending':
                raise UserError(_('Only a pending task can be registered.'))
            if not task.cert_no:
                raise UserError(_('Enter the calibration certificate number first.'))
            if not task.calibration_date or not task.next_calibration_date:
                raise UserError(_('Enter the calibration and next due dates first.'))
            record = self.env['eam.calibration.record'].create({
                'equipment_id': task.equipment_id.id,
                'calibration_date': task.calibration_date,
                'next_calibration_date': task.next_calibration_date,
                'cert_no': task.cert_no,
                'result': task.result,
                'deviation_note': task.note,
                'company_id': task.company_id.id,
            })
            record.action_confirm()
            task.state = 'done'

    def action_cancel(self):
        self.write({'state': 'cancelled'})


class EamPmPlan(models.Model):
    _inherit = 'eam.pm.plan'

    @api.model
    def _cron_check_pm_plans(self):
        plans = self.search([('active', '=', True)])
        created = plans.action_check_and_trigger()
        if not created:
            return
        now = fields.Datetime.now()
        self.env['eam.plan.generation.log']._log(
            'pm',
            ', '.join(created.mapped('equipment_id').mapped('display_name'))[:250],
            fields.Date.context_today(self),
            now.strftime('%H:%M'),
            expected_count=len(created),
            generated_count=len(created),
            run_status='success',
        )


class EamPlanConfig(models.TransientModel):
    """Settings dialog of the automatic plan generation."""

    _name = 'eam.plan.config'
    _description = 'EAM Plan Settings'

    check_trigger_time = fields.Char(
        string='Spot Check Trigger Time',
        required=True,
        help='Format HH:MM. Once reached, the daily spot check generation runs.',
    )
    cal_trigger_time = fields.Char(
        string='Calibration Trigger Time',
        required=True,
        help='Format HH:MM. Once reached, the daily calibration task generation runs.',
    )

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        params = self.env['ir.config_parameter'].sudo()
        defaults.setdefault('check_trigger_time', params.get_param(CHECK_TRIGGER_KEY, '08:00'))
        defaults.setdefault('cal_trigger_time', params.get_param(CAL_TRIGGER_KEY, '08:00'))
        return defaults

    @api.constrains('check_trigger_time', 'cal_trigger_time')
    def _check_times(self):
        for wizard in self:
            for value in (wizard.check_trigger_time, wizard.cal_trigger_time):
                if not TIME_PATTERN.match((value or '').strip()):
                    raise ValidationError(_(
                        'Invalid time format: %s. Expected HH:MM (00:00-23:59).',
                        value,
                    ))

    def action_save(self):
        self.ensure_one()
        params = self.env['ir.config_parameter'].sudo()
        params.set_param(CHECK_TRIGGER_KEY, self.check_trigger_time.strip())
        params.set_param(CAL_TRIGGER_KEY, self.cal_trigger_time.strip())
        self.env['eam.check.plan']._cron_generate_check_tasks()
        self.env['eam.cal.plan']._cron_generate_cal_tasks()
        return {'type': 'ir.actions.act_window_close'}
