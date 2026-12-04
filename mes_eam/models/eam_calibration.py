# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class EamCalibrationRecord(models.Model):
    _name = 'eam.calibration.record'
    _description = 'EAM Metrology Calibration Record'
    _inherit = ['mail.thread']
    _order = 'calibration_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Calibration Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Metrology Instrument',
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
    calibration_date = fields.Date(
        string='Calibration Date',
        default=fields.Date.context_today,
        required=True,
        index=True,
    )
    next_calibration_date = fields.Date(
        string='Next Calibration Due Date',
        required=True,
        index=True,
    )
    cert_no = fields.Char(string='Certificate No.', required=True, tracking=True)
    agency = fields.Char(string='Calibration Agency / Lab')
    result = fields.Selection(
        [
            ('pass', 'Pass (Qualified)'),
            ('fail', 'Fail (Out of Tolerance)'),
        ],
        string='Calibration Result',
        default='pass',
        required=True,
        tracking=True,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    deviation_note = fields.Text(string='Measurement / Deviation Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.constrains('calibration_date', 'next_calibration_date')
    def _check_dates(self):
        for rec in self:
            if rec.calibration_date and rec.next_calibration_date and rec.next_calibration_date <= rec.calibration_date:
                raise ValidationError(_('Next calibration due date must be after calibration date.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('eam.calibration.record') or _('New')
        return super().create(vals_list)

    def action_confirm(self):
        """Confirm calibration record, update equipment certificate dates, and unlock/lock station."""
        today = fields.Date.context_today(self)
        for rec in self:
            if rec.state != 'draft':
                continue
            eq = rec.equipment_id
            eq_vals = {
                'is_metrology': True,
                'cal_cert_no': rec.cert_no,
                'cal_agency': rec.agency,
                'last_calibration_date': rec.calibration_date,
                'next_calibration_date': rec.next_calibration_date,
            }
            if rec.result == 'pass' and rec.next_calibration_date >= today:
                if eq.eam_state == 'cal_expired':
                    eq_vals['eam_state'] = 'idle'
            else:
                if eq.cal_lock_on_expire:
                    eq_vals['eam_state'] = 'cal_expired'
            eq.write(eq_vals)
            rec.state = 'confirmed'

    def action_reset_draft(self):
        for rec in self:
            if rec.state != 'confirmed':
                continue
            rec.state = 'draft'
