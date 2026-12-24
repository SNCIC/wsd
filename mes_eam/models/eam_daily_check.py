# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class EamDailyCheckTemplate(models.Model):
    _name = 'eam.daily.check.template'
    _description = 'EAM Daily Check Template'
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
        'eam.daily.check.template.item',
        'template_id',
        string='Check Items',
        copy=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )


class EamDailyCheckTemplateItem(models.Model):
    _name = 'eam.daily.check.template.item'
    _description = 'EAM Daily Check Template Item'
    _order = 'sequence, id'

    template_id = fields.Many2one(
        'eam.daily.check.template',
        string='Template',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    name = fields.Char(string='Check Item', required=True)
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


class EamDailyCheck(models.Model):
    _name = 'eam.daily.check'
    _description = 'EAM Equipment Daily Check Order'
    _inherit = ['mail.thread']
    _order = 'check_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Check Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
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
        index='btree_not_null',
    )
    template_id = fields.Many2one(
        'eam.daily.check.template',
        string='Check Template',
        check_company=True,
    )
    check_date = fields.Date(
        string='Check Date',
        default=fields.Date.context_today,
        required=True,
        index=True,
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
        index=True,
    )
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
        required=True,
    )
    checked_at = fields.Datetime(string='Submitted At', readonly=True)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('passed', 'Passed'),
            ('failed', 'Failed'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    line_ids = fields.One2many('eam.daily.check.line', 'check_id', string='Check Lines')
    note = fields.Text(string='Remarks')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.onchange('template_id')
    def _onchange_template_id(self):
        """Bring template items into the check lines as soon as the template is picked."""
        if self.state != 'draft':
            return
        self.line_ids = [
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
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('eam.daily.check') or _('New')
            if not vals.get('template_id') and vals.get('equipment_id'):
                eq = self.env['maintenance.equipment'].browse(vals['equipment_id'])
                if eq.check_template_id:
                    vals['template_id'] = eq.check_template_id.id
            if not vals.get('line_ids') and vals.get('template_id'):
                template = self.env['eam.daily.check.template'].browse(vals['template_id'])
                vals['line_ids'] = [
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

    def action_submit(self):
        """Submit daily check results and update equipment readiness state."""
        now = fields.Datetime.now()
        for check in self:
            if check.state != 'draft':
                continue
            for line in check.line_ids:
                if line.value_type == 'numeric' and line.has_measured_val:
                    line.result = 'pass' if line.min_val <= line.measured_val <= line.max_val else 'fail'
                if line.is_mandatory and line.result == 'pending':
                    raise UserError(_(
                        'Mandatory check item "%(item)s" on %(check)s has not been completed.',
                        item=line.name,
                        check=check.name,
                    ))
            has_fail = any(line.result == 'fail' for line in check.line_ids)
            if has_fail:
                check.write({'state': 'failed', 'checked_at': now})
                if check.equipment_id.eam_state in ('idle', 'running'):
                    check.equipment_id.eam_state = 'daily_check_pending'
            else:
                check.write({'state': 'passed', 'checked_at': now})
                eq_vals = {
                    'last_daily_check_id': check.id,
                    'last_daily_check_date': check.check_date,
                    'last_daily_check_shift': check.shift,
                }
                if check.equipment_id.eam_state in ('idle', 'daily_check_pending'):
                    eq_vals['eam_state'] = 'running'
                check.equipment_id.write(eq_vals)

    def action_reset_draft(self):
        self.write({'state': 'draft', 'checked_at': False})


class EamDailyCheckLine(models.Model):
    _name = 'eam.daily.check.line'
    _description = 'EAM Daily Check Line'
    _order = 'sequence, id'

    check_id = fields.Many2one(
        'eam.daily.check',
        string='Daily Check',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    name = fields.Char(string='Check Item', required=True)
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
    has_measured_val = fields.Boolean(string='Value Entered', default=False)
    measured_val = fields.Float(string='Measured Value', digits=(16, 4))
    result = fields.Selection(
        [
            ('pending', 'Pending'),
            ('pass', 'Pass'),
            ('fail', 'Fail'),
        ],
        string='Result',
        default='pass',
        required=True,
        help='Defaults to Pass: operators only mark the items that fail.',
    )
    note = fields.Char(string='Note')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'measured_val' in vals and vals['measured_val'] is not False and vals['measured_val'] is not None:
                vals['has_measured_val'] = True
        return super().create(vals_list)

    def write(self, vals):
        if 'measured_val' in vals and vals['measured_val'] is not False and vals['measured_val'] is not None:
            vals = dict(vals, has_measured_val=True)
        res = super().write(vals)
        if 'measured_val' in vals and 'result' not in vals:
            for line in self.filtered(lambda l: l.value_type == 'numeric' and l.has_measured_val):
                line.result = 'pass' if line.min_val <= line.measured_val <= line.max_val else 'fail'
        return res
