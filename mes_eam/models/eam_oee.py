# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64
import csv
import io

from odoo import _, api, fields, models
from odoo.exceptions import UserError

OEE_SHIFT_SELECTION = [
    ('all', 'All Day'),
    ('day', 'Day Shift'),
    ('night', 'Night Shift'),
]

OEE_DOWNTIME_REASON_SELECTION = [
    ('breakdown', 'Equipment Breakdown'),
    ('changeover', 'Changeover / Setup'),
    ('material', 'Material Shortage'),
    ('maintenance', 'Planned Maintenance'),
    ('power', 'Power Outage'),
    ('other', 'Other'),
]


def compute_oee_metrics(planned_time, downtime_hours, design_capacity,
                        actual_output, qualified_qty):
    """Availability x Performance x Quality, shared by records and batch lines."""
    run_hours = planned_time - downtime_hours
    theoretical_output = run_hours * design_capacity
    unqualified_qty = actual_output - qualified_qty
    availability_rate = run_hours / planned_time * 100.0 if planned_time else 0.0
    performance_rate = (
        actual_output / theoretical_output * 100.0 if theoretical_output else 0.0)
    quality_rate = actual_output and qualified_qty / actual_output * 100.0 or 0.0
    return {
        'run_hours': run_hours,
        'theoretical_output': theoretical_output,
        'unqualified_qty': unqualified_qty,
        'availability_rate': availability_rate,
        'performance_rate': performance_rate,
        'quality_rate': quality_rate,
        'oee_value': availability_rate * performance_rate * quality_rate / 10000.0,
    }


class EamOeeDowntime(models.Model):
    _name = 'eam.oee.downtime'
    _description = 'Equipment OEE Downtime Line'
    _order = 'id'

    record_id = fields.Many2one(
        'eam.oee.record',
        string='OEE Record',
        required=True,
        index=True,
        ondelete='cascade',
    )
    reason = fields.Selection(
        OEE_DOWNTIME_REASON_SELECTION,
        string='Downtime Reason',
        required=True,
        index=True,
    )
    hours = fields.Float(string='Duration (h)', digits=(10, 2), required=True)
    remark = fields.Char(string='Remark')
    company_id = fields.Many2one(
        related='record_id.company_id',
        string='Company',
        store=True,
    )


class EamOeeRecord(models.Model):
    """OEE entry of one equipment, date and shift:

    OEE = availability x performance x quality
    """

    _name = 'eam.oee.record'
    _description = 'Equipment OEE Record'
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='OEE Reference', default='/', copy=False, readonly=True, index=True)
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        required=True,
        index=True,
        ondelete='restrict',
        check_company=True,
    )
    equipment_code = fields.Char(
        related='equipment_id.equipment_code', store=True, string='Equipment Code')
    date = fields.Date(
        string='Date',
        required=True,
        index=True,
        default=lambda self: fields.Date.context_today(self),
    )
    shift = fields.Selection(
        OEE_SHIFT_SELECTION, string='Shift', required=True, default='all', index=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        index=True,
        default=lambda self: self.env.company,
    )
    note = fields.Char(string='Note')

    planned_time = fields.Float(
        string='Planned Working Time (h)', digits=(10, 2), default=8.0)
    downtime_hours = fields.Float(
        string='Downtime (h)',
        digits=(10, 2),
        default=0.0,
        compute='_compute_downtime_hours',
        readonly=False,
        store=True,
        help='Sum of the downtime lines when at least one line exists, '
             'otherwise the value entered by hand.',
    )
    downtime_ids = fields.One2many(
        'eam.oee.downtime', 'record_id', string='Downtime Details', copy=True)
    actual_output = fields.Integer(string='Actual Output (pcs)')
    qualified_qty = fields.Integer(string='Qualified Qty (pcs)')
    design_capacity = fields.Float(
        string='Design Capacity (pcs/h)', digits=(10, 1))

    state = fields.Selection(
        [('draft', 'Draft'), ('done', 'Computed')],
        string='Status',
        default='draft',
        index=True,
        copy=False,
    )
    run_hours = fields.Float(
        string='Run Time (h)', digits=(10, 2), compute='_compute_oee_metrics', store=True)
    theoretical_output = fields.Float(
        string='Theoretical Output (pcs)', digits=(12, 1),
        compute='_compute_oee_metrics', store=True)
    unqualified_qty = fields.Integer(
        string='Unqualified Qty (pcs)', compute='_compute_oee_metrics', store=True)
    availability_rate = fields.Float(
        string='Availability (%)', digits=(10, 1),
        compute='_compute_oee_metrics', store=True)
    performance_rate = fields.Float(
        string='Performance (%)', digits=(10, 1),
        compute='_compute_oee_metrics', store=True)
    quality_rate = fields.Float(
        string='Quality Rate (%)', digits=(10, 1),
        compute='_compute_oee_metrics', store=True)
    oee_value = fields.Float(
        string='OEE (%)', digits=(10, 1), compute='_compute_oee_metrics',
        store=True, index=True)

    _equipment_date_shift_uniq = models.Constraint(
        'unique (equipment_id, date, shift)',
        'One OEE record per equipment, date and shift.',
    )

    @api.depends('downtime_ids.hours')
    def _compute_downtime_hours(self):
        for record in self:
            record.downtime_hours = sum(line.hours for line in record.downtime_ids)

    @api.depends('planned_time', 'downtime_hours', 'actual_output',
                 'qualified_qty', 'design_capacity')
    def _compute_oee_metrics(self):
        for record in self:
            metrics = compute_oee_metrics(
                record.planned_time, record.downtime_hours,
                record.design_capacity, record.actual_output,
                record.qualified_qty)
            for name, value in metrics.items():
                record[name] = value

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code(
                    'eam.oee.record') or '/'
        return super().create(vals_list)

    def action_compute(self):
        self.write({'state': 'done'})
        return True


class EamOeeBatchWizard(models.TransientModel):
    """Enter the OEE of several equipment of one date and shift at once."""

    _name = 'eam.oee.batch.wizard'
    _description = 'OEE Batch Entry'

    date = fields.Date(
        string='Date', required=True, default=lambda self: fields.Date.context_today(self))
    shift = fields.Selection(
        OEE_SHIFT_SELECTION, string='Shift', required=True, default='day')
    line_ids = fields.One2many(
        'eam.oee.batch.line', 'wizard_id', string='Lines', default=lambda self: self._default_lines())

    @api.model
    def _default_lines(self):
        equipments = self.env['maintenance.equipment'].search(
            [('active', '=', True), ('asset_status', '!=', 'scrapped')], limit=200)
        return [fields.Command.create({'equipment_id': equipment.id}) for equipment in equipments]

    def action_create(self):
        self.ensure_one()
        Record = self.env['eam.oee.record']
        created = skipped = 0
        for line in self.line_ids:
            if not line.equipment_id:
                continue
            exists = Record.search_count([
                ('equipment_id', '=', line.equipment_id.id),
                ('date', '=', self.date),
                ('shift', '=', self.shift),
            ])
            if exists:
                skipped += 1
                continue
            Record.create({
                'equipment_id': line.equipment_id.id,
                'date': self.date,
                'shift': self.shift,
                'planned_time': line.planned_time,
                'downtime_hours': line.downtime_hours,
                'actual_output': line.actual_output,
                'qualified_qty': line.qualified_qty,
                'design_capacity': line.design_capacity,
                'state': 'done',
                'company_id': line.equipment_id.company_id.id or self.env.company.id,
            })
            created += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _('OEE Batch Entry'),
                'message': _('%(created)s record(s) created, %(skipped)s skipped.',
                             created=created, skipped=skipped),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }


class EamOeeBatchLine(models.TransientModel):
    _name = 'eam.oee.batch.line'
    _description = 'OEE Batch Entry Line'

    wizard_id = fields.Many2one(
        'eam.oee.batch.wizard', string='Wizard', required=True, ondelete='cascade')
    equipment_id = fields.Many2one('maintenance.equipment', string='Equipment', required=True)
    planned_time = fields.Float(string='Planned Time (h)', digits=(10, 2), default=8.0)
    downtime_hours = fields.Float(string='Downtime (h)', digits=(10, 2), default=0.0)
    actual_output = fields.Integer(string='Actual Output (pcs)')
    qualified_qty = fields.Integer(string='Qualified Qty (pcs)')
    design_capacity = fields.Float(string='Design Capacity (pcs/h)', digits=(10, 1))


class EamOeeImportWizard(models.TransientModel):
    """Import OEE records from a CSV file."""

    _name = 'eam.oee.import.wizard'
    _description = 'OEE Import'

    file = fields.Binary(string='CSV File', required=True)
    file_name = fields.Char(string='File Name')

    def action_import(self):
        self.ensure_one()
        if not self.file:
            raise UserError(_('Choose the CSV file to import first.'))
        content = base64.b64decode(self.file).decode('utf-8-sig')
        reader = csv.DictReader(io.StringIO(content))
        required = {'equipment_code', 'date'}
        if not required.issubset({(name or '').strip() for name in (reader.fieldnames or [])}):
            raise UserError(_(
                'The CSV header must contain at least equipment_code and date.'))
        Equipment = self.env['maintenance.equipment']
        Record = self.env['eam.oee.record']
        created = skipped = failed = 0
        errors = []
        for row in reader:
            code = (row.get('equipment_code') or '').strip()
            equipment = Equipment.search([('equipment_code', '=', code)], limit=1)
            if not equipment:
                failed += 1
                errors.append(_('%s: unknown equipment code', code))
                continue
            date_value = fields.Date.to_date((row.get('date') or '').strip())
            shift = (row.get('shift') or 'all').strip() or 'all'
            if not date_value:
                failed += 1
                errors.append(_('%s: invalid date', code))
                continue
            if Record.search_count([
                ('equipment_id', '=', equipment.id),
                ('date', '=', date_value),
                ('shift', '=', shift),
            ]):
                skipped += 1
                continue
            Record.create({
                'equipment_id': equipment.id,
                'date': date_value,
                'shift': shift,
                'planned_time': float(row.get('planned_time') or 8.0),
                'downtime_hours': float(row.get('downtime_hours') or 0.0),
                'actual_output': int(float(row.get('actual_output') or 0)),
                'qualified_qty': int(float(row.get('qualified_qty') or 0)),
                'design_capacity': float(row.get('design_capacity') or 0.0),
                'state': 'done',
                'company_id': equipment.company_id.id or self.env.company.id,
            })
            created += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'warning' if failed else 'success',
                'title': _('OEE Import'),
                'message': _(
                    '%(created)s created, %(skipped)s skipped, %(failed)s failed.',
                    created=created, skipped=skipped, failed=failed),
                'sticky': bool(failed),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
