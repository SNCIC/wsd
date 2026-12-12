# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MaintenanceEquipment(models.Model):
    _inherit = 'maintenance.equipment'

    _equipment_code_company_uniq = models.Constraint(
        'unique (equipment_code, company_id)',
        'Equipment code must be unique per company.',
    )

    # Labels of the two catalog fields the equipment ledger shares with the
    # maintenance module: a device is identified by its model / specification
    # and by the serial number stamped by its factory.
    model = fields.Char(
        string='Model / Specification',
        help='Model or specification of the equipment.',
    )
    serial_no = fields.Char(
        string='Factory Serial Number',
        copy=False,
        help='Serial number stamped by the manufacturer.',
    )

    equipment_code = fields.Char(
        string='Equipment Code',
        copy=False,
        index='btree_not_null',
        help='Unique code used by shopfloor terminals and test benches.',
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Bound Work Center',
        index='btree_not_null',
        check_company=True,
        tracking=True,
        help='Work center or station interlocked with this equipment.',
    )
    manufacturer_id = fields.Many2one(
        'eam.manufacturer',
        string='Manufacturer',
        index='btree_not_null',
        check_company=True,
        tracking=True,
        help='Maker of the equipment. A manufacturer that carries a default '
             'supplier pre-fills the vendor of the equipment.',
    )
    # State Grid / Southern Grid naming, restored from the retired device ledger.
    is_state_grid_bid = fields.Boolean(
        string='State Grid Bid Equipment',
        tracking=True,
        help='Equipment proposed for a State Grid bid: the State Grid naming '
             'below is the identity printed on the bid documents.',
    )
    name_sgcc = fields.Char(string='State Grid Equipment Name')
    model_sgcc = fields.Char(string='State Grid Equipment Model')
    manufacturer_sgcc = fields.Char(string='State Grid Manufacturer')
    serial_no_sgcc = fields.Char(string='State Grid Serial Number')
    is_southern_grid_bid = fields.Boolean(
        string='Southern Grid Bid Equipment',
        tracking=True,
        help='Equipment proposed for a Southern Grid bid: the Southern Grid '
             'naming below is the identity printed on the bid documents.',
    )
    name_csg = fields.Char(string='Southern Grid Equipment Name')
    model_csg = fields.Char(string='Southern Grid Equipment Model')
    manufacturer_csg = fields.Char(string='Southern Grid Manufacturer')
    serial_no_csg = fields.Char(string='Southern Grid Serial Number')

    # ===== Ledger identity restored from the retired device module =====
    image = fields.Image(
        string='Equipment Picture',
        max_width=1920,
        max_height=1920,
    )
    equipment_kind = fields.Selection(
        [
            ('device', 'Equipment'),
            ('tooling', 'Tooling'),
        ],
        string='Equipment Kind',
        default='device',
    )
    equipment_grade = fields.Selection(
        [
            ('a', 'Class A (Critical)'),
            ('b', 'Class B (Important)'),
            ('c', 'Class C (General)'),
        ],
        string='Equipment Grade',
    )
    asset_status = fields.Selection(
        [
            ('enabled', 'In Use'),
            ('repair', 'Under Repair'),
            ('sealed', 'Sealed'),
            ('scrapped', 'Scrapped'),
        ],
        string='Asset Status',
        default='enabled',
        index=True,
        help='Lifecycle state of the asset. The EAM status drives the station '
             'interlock; this one is the ledger view of the device.',
    )
    applicable_product_category_id = fields.Many2one(
        'product.category',
        string='Applicable Product Category',
    )
    position_count = fields.Integer(string='Meter Position Count')
    commissioning_date = fields.Date(string='Commissioning Date')
    original_value = fields.Float(string='Original Value', digits=(16, 2))
    length_cm = fields.Float(string='Length (cm)', digits=(10, 1))
    width_cm = fields.Float(string='Width (cm)', digits=(10, 1))
    height_cm = fields.Float(string='Height (cm)', digits=(10, 1))
    weight_kg = fields.Float(string='Weight (kg)', digits=(10, 2))
    total_power_kw = fields.Float(string='Total Power (kW)', digits=(10, 2))
    air_consumption = fields.Float(string='Air Consumption (m3/h)', digits=(10, 2))
    eam_location_id = fields.Many2one(
        'eam.location',
        string='Installation Location',
        index='btree_not_null',
    )
    usage_user_id = fields.Many2one(
        'res.users',
        string='Usage Responsible',
        check_company=True,
    )
    maintenance_user_id = fields.Many2one(
        'res.users',
        string='Maintenance Responsible',
        check_company=True,
    )
    calibration_user_id = fields.Many2one(
        'res.users',
        string='Calibration Responsible',
        check_company=True,
    )
    last_internal_calibration_date = fields.Datetime(
        string='Last Internal Calibration',
    )
    last_external_calibration_date = fields.Datetime(
        string='Last Certified Calibration',
    )
    last_spot_check_date = fields.Datetime(string='Last Spot Check')
    last_maintenance_date = fields.Datetime(string='Last Maintenance')
    last_repair_date = fields.Datetime(string='Last Repair')

    # ===== Invoice and contract of the purchase =====
    invoice_number = fields.Char(string='Invoice Number')
    invoice_equipment_name = fields.Char(string='Invoice Equipment Name')
    contract_number = fields.Char(string='Contract Number')
    contract_equipment_name = fields.Char(string='Contract Equipment Name')

    # ===== Archived documents (invoices, contracts, certificates...) =====
    document_ids = fields.One2many(
        'eam.equipment.document',
        'equipment_id',
        string='Equipment Documents',
    )
    document_count = fields.Integer(
        string='Document Count',
        compute='_compute_document_count',
    )
    asset_class = fields.Selection(
        [
            ('production', 'Production Equipment'),
            ('metrology', 'Metrology / Calibration Instrument'),
            ('fixture', 'Fixture / Tooling'),
            ('auxiliary', 'Auxiliary / Utility'),
        ],
        string='Asset Class',
        default='production',
        required=True,
        tracking=True,
        index=True,
    )
    is_metrology = fields.Boolean(
        string='Metrology Instrument',
        compute='_compute_is_metrology',
        store=True,
        readonly=False,
        help='Enable calibration certificate tracking and expiry station lock.',
    )
    eam_state = fields.Selection(
        [
            ('running', 'Running'),
            ('idle', 'Idle'),
            ('daily_check_pending', 'Daily Check Pending'),
            ('pm', 'Under PM'),
            ('repair', 'Under Repair'),
            ('cal_expired', 'Calibration Expired (Locked)'),
            ('scrapped', 'Scrapped'),
        ],
        string='EAM Status',
        default='idle',
        required=True,
        tracking=True,
        index=True,
    )

    # Daily check opt-in interlock
    require_daily_check = fields.Boolean(
        string='Require Daily Check',
        default=False,
        help='When enabled, passing units on the bound work center is blocked until the current shift daily check passes.',
    )
    check_template_id = fields.Many2one(
        'eam.daily.check.template',
        string='Daily Check Template',
        check_company=True,
    )
    last_daily_check_id = fields.Many2one(
        'eam.daily.check',
        string='Last Daily Check',
        readonly=True,
    )
    last_daily_check_date = fields.Date(string='Last Daily Check Date', readonly=True)
    last_daily_check_shift = fields.Selection(
        [
            ('day', 'Day Shift'),
            ('night', 'Night Shift'),
            ('mid', 'Mid Shift'),
        ],
        string='Last Checked Shift',
        readonly=True,
    )
    daily_check_ids = fields.One2many('eam.daily.check', 'equipment_id', string='Daily Checks')
    daily_check_count = fields.Integer(string='Daily Checks Count', compute='_compute_eam_counts')

    # Counter-based PM tracking
    counter_uom = fields.Selection(
        [
            ('cycles', 'Cycles / Shots'),
            ('points', 'Placement Points'),
            ('hours', 'Running Hours'),
            ('boards', 'Boards Passed'),
        ],
        string='Counter Unit',
        default='cycles',
    )
    total_counter = fields.Float(
        string='Cumulative Counter',
        default=0.0,
        tracking=True,
        help='Cumulative operating counter (e.g. placement points, cycles, running hours).',
    )
    counter_per_pass = fields.Float(
        string='Counter Per Pass',
        default=0.0,
        help='Counter amount automatically added each time a unit passes the bound work center.',
    )
    pm_plan_ids = fields.One2many('eam.pm.plan', 'equipment_id', string='PM Plans')
    pm_plan_count = fields.Integer(string='PM Plans Count', compute='_compute_eam_counts')
    pm_overdue_locked = fields.Boolean(
        string='PM Overdue Lock',
        default=False,
        tracking=True,
        help='Set automatically when an overdue PM plan enforces station lock.',
    )

    # Metrology calibration management
    cal_cert_no = fields.Char(string='Calibration Certificate No.', tracking=True)
    cal_agency = fields.Char(string='Calibration Agency')
    last_calibration_date = fields.Date(string='Last Calibration Date', tracking=True)
    next_calibration_date = fields.Date(
        string='Next Calibration Date',
        tracking=True,
        index='btree_not_null',
    )
    cal_warning_days = fields.Integer(string='Calibration Warning Days', default=15)
    cal_lock_on_expire = fields.Boolean(
        string='Lock Station on Calibration Expiry',
        default=True,
        help='Block passing and test uploads on the bound station once calibration is overdue.',
    )
    cal_status = fields.Selection(
        [
            ('not_applicable', 'N/A'),
            ('valid', 'Valid'),
            ('expiring_soon', 'Expiring Soon'),
            ('expired', 'Expired'),
        ],
        string='Calibration Status',
        compute='_compute_cal_status',
    )
    calibration_ids = fields.One2many('eam.calibration.record', 'equipment_id', string='Calibration Records')
    calibration_count = fields.Integer(string='Calibration Records Count', compute='_compute_eam_counts')

    # Station interlock & OEE reliability metrics
    is_station_locked = fields.Boolean(
        string='Station Locked',
        compute='_compute_is_station_locked',
        store=True,
    )
    lock_reason = fields.Char(
        string='Lock Reason',
        compute='_compute_is_station_locked',
        store=True,
    )
    eam_mttr_min = fields.Float(
        string='EAM MTTR (min)',
        compute='_compute_eam_reliability',
        help='Mean Time To Repair in minutes from closed corrective maintenance requests.',
    )
    eam_mtbf_hours = fields.Float(
        string='EAM MTBF (hours)',
        compute='_compute_eam_reliability',
        help='Mean Time Between Failures in hours based on corrective maintenance history.',
    )

    @api.onchange('manufacturer_id')
    def _onchange_manufacturer_id(self):
        """Pull the default supplier of the chosen manufacturer onto the equipment.

        Only a user action on the manufacturer replaces the vendor; the ledger
        records stay untouched otherwise (imports never lose a vendor this
        way).
        """
        supplier = self.manufacturer_id.supplier_id
        if supplier and supplier != self.partner_id:
            self.partner_id = supplier

    @api.depends('asset_class')
    def _compute_is_metrology(self):
        for eq in self:
            if eq.asset_class == 'metrology':
                eq.is_metrology = True

    @api.depends('is_metrology', 'next_calibration_date', 'cal_warning_days')
    def _compute_cal_status(self):
        today = fields.Date.context_today(self)
        for eq in self:
            if not eq.is_metrology or not eq.next_calibration_date:
                eq.cal_status = 'not_applicable'
            elif eq.next_calibration_date < today:
                eq.cal_status = 'expired'
            elif eq.next_calibration_date <= today + timedelta(days=max(0, eq.cal_warning_days)):
                eq.cal_status = 'expiring_soon'
            else:
                eq.cal_status = 'valid'

    @api.depends('eam_state', 'pm_overdue_locked')
    def _compute_is_station_locked(self):
        for eq in self:
            reasons = []
            if eq.eam_state == 'cal_expired':
                reasons.append(_('Calibration expired'))
            elif eq.eam_state == 'repair':
                reasons.append(_('Under breakdown repair'))
            elif eq.eam_state == 'pm':
                reasons.append(_('Under preventive maintenance'))
            elif eq.eam_state == 'scrapped':
                reasons.append(_('Equipment scrapped'))
            if eq.pm_overdue_locked:
                reasons.append(_('PM overdue'))
            eq.is_station_locked = bool(reasons)
            eq.lock_reason = '; '.join(reasons) if reasons else False

    @api.depends('document_ids')
    def _compute_document_count(self):
        groups = self.env['eam.equipment.document']._read_group(
            [('equipment_id', 'in', self.ids)], ['equipment_id'], ['__count'])
        counts = {equipment.id: count for equipment, count in groups}
        for eq in self:
            eq.document_count = counts.get(eq.id, 0)

    def _compute_eam_counts(self):
        check_data = self.env['eam.daily.check']._read_group(
            [('equipment_id', 'in', self.ids)], ['equipment_id'], ['__count']
        )
        pm_data = self.env['eam.pm.plan']._read_group(
            [('equipment_id', 'in', self.ids)], ['equipment_id'], ['__count']
        )
        cal_data = self.env['eam.calibration.record']._read_group(
            [('equipment_id', 'in', self.ids)], ['equipment_id'], ['__count']
        )
        check_map = {eq.id: count for eq, count in check_data}
        pm_map = {eq.id: count for eq, count in pm_data}
        cal_map = {eq.id: count for eq, count in cal_data}
        for eq in self:
            eq.daily_check_count = check_map.get(eq.id, 0)
            eq.pm_plan_count = pm_map.get(eq.id, 0)
            eq.calibration_count = cal_map.get(eq.id, 0)

    def _compute_eam_reliability(self):
        today = fields.Date.context_today(self)
        for eq in self:
            done_corrective = eq.maintenance_ids.filtered(
                lambda r: r.maintenance_type == 'corrective' and r.done
            )
            if not done_corrective:
                eq.eam_mttr_min = 0.0
                eq.eam_mtbf_hours = 0.0
                continue
            durations = []
            for req in done_corrective:
                if req.downtime_log_id and req.downtime_log_id.duration_min > 0:
                    durations.append(req.downtime_log_id.duration_min)
                elif req.mttr_minutes > 0:
                    durations.append(req.mttr_minutes)
            eq.eam_mttr_min = sum(durations) / len(durations) if durations else 0.0
            span_days = max(1, (today - (eq.effective_date or today)).days)
            eq.eam_mtbf_hours = (span_days * 24.0) / len(done_corrective)

    @api.model
    def _eam_match_equipment_code(self, code, company_id=False):
        """Best-effort ledger lookup behind a shop-floor device code.

        Used by the login-free collection endpoints (reflow / wave / aging):
        the device code string is always stored first, so packets are never
        rejected just because no equipment has been created yet. Returns an
        empty recordset when no equipment carries this code.
        """
        code = str(code or '').strip()
        if not code:
            return self.env['maintenance.equipment']
        domain = [('equipment_code', '=', code)]
        if company_id:
            if hasattr(company_id, 'id'):
                company_id = company_id.id
            domain.append(('company_id', 'in', [company_id, False]))
        return self.search(domain, limit=1)

    def _check_metrology_guard(self, check_date=None):
        """Raise UserError if a metrology instrument is expired or locked."""
        today = check_date or fields.Date.context_today(self)
        for eq in self:
            if not eq.active:
                continue
            if eq.eam_state == 'cal_expired':
                raise UserError(_(
                    'Equipment %(name)s is locked due to expired calibration (due %(due)s). '
                    'Complete recalibration before operating.',
                    name=eq.name,
                    due=eq.next_calibration_date or _('N/A'),
                ))
            if (
                eq.is_metrology
                and eq.cal_lock_on_expire
                and eq.next_calibration_date
                and eq.next_calibration_date < today
            ):
                # State persistence is handled by action_check_calibration_status / cron;
                # a write here would be rolled back by the UserError anyway.
                raise UserError(_(
                    'Metrology instrument %(name)s calibration expired on %(due)s and is now locked.',
                    name=eq.name,
                    due=eq.next_calibration_date,
                ))

    def _check_station_guard(self, shift='day', check_date=None):
        """Validate all opt-in EAM interlocks before allowing station pass."""
        today = check_date or fields.Date.context_today(self)
        for eq in self:
            if not eq.active:
                continue
            if eq.eam_state == 'scrapped':
                raise UserError(_('Equipment %s is scrapped and cannot be used.', eq.name))
            if eq.eam_state == 'repair':
                raise UserError(_('Equipment %s is currently under breakdown repair.', eq.name))
            if eq.eam_state == 'pm':
                raise UserError(_('Equipment %s is currently under preventive maintenance.', eq.name))
            eq._check_metrology_guard(check_date=today)
            if eq.pm_overdue_locked:
                raise UserError(_(
                    'Equipment %s is locked due to overdue preventive maintenance (PM).',
                    eq.name,
                ))
            if eq.require_daily_check:
                domain = [
                    ('equipment_id', '=', eq.id),
                    ('check_date', '=', today),
                    ('state', '=', 'passed'),
                ]
                if shift:
                    domain.append(('shift', '=', shift))
                passed_check = self.env['eam.daily.check'].search(domain, limit=1)
                if not passed_check:
                    raise UserError(_(
                        'Daily check required: equipment %(name)s has not passed the %(shift)s shift '
                        'daily check for %(date)s.',
                        name=eq.name,
                        shift=shift or _('current'),
                        date=today,
                    ))

    def action_add_counter(self, delta):
        """Increment equipment operating counter and evaluate counter-based PM plans."""
        if delta <= 0:
            return
        for eq in self:
            eq.total_counter += delta
            counter_plans = eq.pm_plan_ids.filtered(
                lambda p: p.active and p.trigger_type in ('counter', 'both')
            )
            if counter_plans:
                counter_plans.action_check_and_trigger()

    def action_check_calibration_status(self, check_date=None):
        """Lock expired metrology instruments and return counts of locked/warning records."""
        today = check_date or fields.Date.context_today(self)
        locked = self.env['maintenance.equipment']
        warning = self.env['maintenance.equipment']
        for eq in self.filtered(lambda e: e.active and e.is_metrology and e.next_calibration_date):
            if eq.next_calibration_date < today:
                if eq.cal_lock_on_expire and eq.eam_state != 'cal_expired':
                    eq.eam_state = 'cal_expired'
                    locked |= eq
            elif eq.next_calibration_date <= today + timedelta(days=max(0, eq.cal_warning_days)):
                warning |= eq
        return {'locked': locked, 'warning': warning}

    @api.model
    def _cron_check_calibration_expiry(self):
        metrology_eqs = self.search([
            ('active', '=', True),
            ('is_metrology', '=', True),
            ('next_calibration_date', '!=', False),
        ])
        metrology_eqs.action_check_calibration_status()

    def action_create_daily_check(self):
        self.ensure_one()
        shift = self.workcenter_id.current_shift if self.workcenter_id else 'day'
        check = self.env['eam.daily.check'].create({
            'equipment_id': self.id,
            'template_id': self.check_template_id.id if self.check_template_id else False,
            'shift': shift,
            'company_id': self.company_id.id or self.env.company.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'eam.daily.check',
            'res_id': check.id,
            'view_mode': 'form',
        }

    def action_report_breakdown(self, description=False, mo_id=False):
        """Quick helper to open a corrective maintenance request and OEE downtime log."""
        self.ensure_one()
        vals = {
            'name': _('Breakdown: %s', self.name),
            'equipment_id': self.id,
            'maintenance_type': 'corrective',
            'auto_create_downtime': True,
            'company_id': self.company_id.id or self.env.company.id,
        }
        if description:
            vals['description'] = description
        if mo_id:
            vals['mo_id'] = mo_id
        return self.env['maintenance.request'].create(vals)

    def action_open_documents(self):
        self.ensure_one()
        return {
            'name': _('Equipment Documents'),
            'type': 'ir.actions.act_window',
            'res_model': 'eam.equipment.document',
            'view_mode': 'list,form',
            'domain': [('equipment_id', '=', self.id)],
            'context': {'default_equipment_id': self.id},
        }

    def action_open_daily_checks(self):
        self.ensure_one()
        return {
            'name': _('Daily Checks'),
            'type': 'ir.actions.act_window',
            'res_model': 'eam.daily.check',
            'view_mode': 'list,form',
            'domain': [('equipment_id', '=', self.id)],
            'context': {'default_equipment_id': self.id},
        }

    def action_open_pm_plans(self):
        self.ensure_one()
        return {
            'name': _('PM Plans'),
            'type': 'ir.actions.act_window',
            'res_model': 'eam.pm.plan',
            'view_mode': 'list,form',
            'domain': [('equipment_id', '=', self.id)],
            'context': {'default_equipment_id': self.id},
        }

    def action_open_calibrations(self):
        self.ensure_one()
        return {
            'name': _('Calibration Records'),
            'type': 'ir.actions.act_window',
            'res_model': 'eam.calibration.record',
            'view_mode': 'list,form',
            'domain': [('equipment_id', '=', self.id)],
            'context': {'default_equipment_id': self.id},
        }
