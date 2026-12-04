# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesFeeder(models.Model):
    _name = 'mes.feeder'
    _description = 'MES SMT Feeder Master'
    _inherit = ['mail.thread']
    _order = 'code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'Feeder code must be unique per company.',
    )

    code = fields.Char(string='Feeder Code', required=True, index=True, copy=False, tracking=True)
    name = fields.Char(string='Feeder Name', required=True, tracking=True)
    feeder_type = fields.Char(
        string='Feeder Type',
        required=True,
        index=True,
        tracking=True,
        help='Tape width or feeder specification, e.g. 8mm, 12mm, 16mm, 24mm, Tray.',
    )
    brand_model = fields.Char(string='Brand / Model')
    state = fields.Selection(
        [
            ('available', 'Available'),
            ('in_use', 'In Use'),
            ('maintenance', 'In Maintenance'),
            ('scrapped', 'Scrapped'),
        ],
        string='Status',
        default='available',
        required=True,
        index=True,
        tracking=True,
    )
    last_maintenance_date = fields.Date(string='Last Maintenance Date', tracking=True)
    maintenance_interval_days = fields.Integer(
        string='Maintenance Interval (Days)',
        default=90,
        help='Calibration/maintenance interval in days; 0 disables due-date check.',
    )
    next_maintenance_date = fields.Date(string='Next Maintenance Date', tracking=True)
    current_workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Current Work Center',
        readonly=True,
        check_company=True,
    )
    current_slot_no = fields.Char(string='Current Slot No.', readonly=True)
    current_mo_id = fields.Many2one(
        'mrp.production',
        string='Current MO',
        readonly=True,
        check_company=True,
    )
    location_code = fields.Char(string='Storage Location')
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    def _mark_in_use(self, mo, workcenter, slot_no):
        self.write({
            'state': 'in_use',
            'current_mo_id': mo.id if mo else False,
            'current_workcenter_id': workcenter.id if workcenter else False,
            'current_slot_no': slot_no or False,
        })

    def _mark_released(self):
        in_use_feeders = self.filtered(lambda f: f.state == 'in_use')
        if in_use_feeders:
            in_use_feeders.write({
                'state': 'available',
                'current_mo_id': False,
                'current_workcenter_id': False,
                'current_slot_no': False,
            })

    def action_start_maintenance(self):
        for feeder in self:
            if feeder.state == 'in_use':
                raise UserError(_(
                    'Feeder %(code)s is currently in use on %(wc)s (Slot %(slot)s). Unload it before maintenance.',
                    code=feeder.code,
                    wc=feeder.current_workcenter_id.name or '-',
                    slot=feeder.current_slot_no or '-',
                ))
            if feeder.state == 'scrapped':
                raise UserError(_('Scrapped feeder %s cannot enter maintenance.', feeder.code))
            feeder.write({'state': 'maintenance'})

    def action_complete_maintenance(self, maintenance_date=None):
        today = maintenance_date or fields.Date.context_today(self)
        for feeder in self:
            if feeder.state == 'scrapped':
                raise UserError(_('Scrapped feeder %s cannot be restored to available.', feeder.code))
            if feeder.state == 'in_use':
                raise UserError(_('Feeder %s is currently in use.', feeder.code))
            next_date = (
                today + timedelta(days=feeder.maintenance_interval_days)
                if feeder.maintenance_interval_days and feeder.maintenance_interval_days > 0
                else False
            )
            feeder.write({
                'state': 'available',
                'last_maintenance_date': today,
                'next_maintenance_date': next_date,
            })

    def action_scrap(self):
        for feeder in self:
            if feeder.state == 'in_use':
                raise UserError(_(
                    'Feeder %(code)s is currently in use on %(wc)s (Slot %(slot)s). Unload it before scrapping.',
                    code=feeder.code,
                    wc=feeder.current_workcenter_id.name or '-',
                    slot=feeder.current_slot_no or '-',
                ))
            feeder.write({
                'state': 'scrapped',
                'current_mo_id': False,
                'current_workcenter_id': False,
                'current_slot_no': False,
            })
