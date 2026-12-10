# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class MesWorkReportDowntime(models.Model):
    _inherit = 'mes.work.report'

    downtime_ids = fields.One2many('mes.downtime.log', 'report_id', string='Downtime Logs')
    downtime_minutes = fields.Float(
        string='Downtime (min)',
        compute='_compute_oee_availability',
        store=True,
    )
    oee_availability = fields.Float(
        string='Availability (%)',
        compute='_compute_oee_availability',
        store=True,
    )

    @api.depends('machine_hours', 'downtime_ids.duration_min')
    def _compute_oee_availability(self):
        for rep in self:
            down_min = sum(rep.downtime_ids.mapped('duration_min'))
            rep.downtime_minutes = down_min
            total_min = rep.machine_hours * 60.0
            if total_min > 0:
                rep.oee_availability = max(0.0, min(100.0, ((total_min - down_min) / total_min) * 100.0))
            else:
                rep.oee_availability = 100.0 if down_min == 0 else 0.0


class MesDowntimeLog(models.Model):
    _name = 'mes.downtime.log'
    _description = 'MES Equipment Downtime Log (OEE)'
    _order = 'start_time desc, id desc'
    _check_company_auto = True

    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        required=True,
        index=True,
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        ondelete='set null',
        index='btree_not_null',
    )
    reason_code = fields.Selection(
        [
            ('changeover', 'Line Changeover / Setup'),
            ('material_shortage', 'Material Shortage'),
            ('equipment_fault', 'Equipment Breakdown'),
            ('quality_hold', 'Quality Hold / Andon Stop'),
            ('other', 'Other'),
        ],
        string='Downtime Reason',
        required=True,
        index=True,
    )
    start_time = fields.Datetime(string='Start Time', default=fields.Datetime.now, required=True)
    end_time = fields.Datetime(string='End Time')
    duration_min = fields.Float(
        string='Duration (min)',
        compute='_compute_duration_min',
        store=True,
        readonly=False,
    )
    note = fields.Char(string='Remarks')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('start_time', 'end_time')
    def _compute_duration_min(self):
        for log in self:
            if log.start_time and log.end_time and log.end_time > log.start_time:
                log.duration_min = (log.end_time - log.start_time).total_seconds() / 60.0
            else:
                log.duration_min = 0.0

    @api.constrains('start_time', 'end_time')
    def _check_times(self):
        for log in self:
            if log.end_time and log.start_time and log.end_time < log.start_time:
                raise ValidationError(_('Downtime end time cannot be earlier than start time.'))
