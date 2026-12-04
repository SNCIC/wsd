# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError

MACHINE_TOOLING_TYPES = ('stencil', 'squeegee', 'test_fixture')
CARRIER_TOOLING_TYPES = ('smt_carrier', 'wave_pallet', 'aging_rack')


class MesTooling(models.Model):
    _name = 'mes.tooling'
    _description = 'MES Tooling & Carrier Master (Stencil / Squeegee / Carrier / Pallet)'
    _inherit = ['mail.thread']
    _order = 'code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'Tooling code must be unique per company.',
    )

    code = fields.Char(string='Tooling Code', required=True, index=True, copy=False, tracking=True)
    name = fields.Char(string='Tooling Name', required=True, tracking=True)
    tooling_type = fields.Selection(
        [
            ('stencil', 'Stencil'),
            ('squeegee', 'Squeegee'),
            ('test_fixture', 'Test Fixture'),
            ('smt_carrier', 'SMT Carrier'),
            ('wave_pallet', 'Wave Solder Pallet'),
            ('aging_rack', 'Aging Rack'),
        ],
        string='Tooling Type',
        required=True,
        default='stencil',
        index=True,
        tracking=True,
    )
    product_ids = fields.Many2many(
        'product.product',
        'mes_tooling_product_rel',
        'tooling_id',
        'product_id',
        string='Applicable Products',
        check_company=True,
    )
    mount_side = fields.Selection(
        [
            ('top', 'SMT TOP (A-Side)'),
            ('bot', 'SMT BOT (B-Side)'),
            ('both', 'Both / N/A'),
        ],
        string='Mount Side',
        default='both',
        required=True,
    )
    state = fields.Selection(
        [
            ('available', 'Available'),
            ('in_use', 'In Use'),
            ('cleaning_required', 'Cleaning Required'),
            ('maintenance', 'In Maintenance'),
            ('scrapped', 'Scrapped'),
        ],
        string='Status',
        default='available',
        required=True,
        index=True,
        tracking=True,
    )
    total_use_count = fields.Integer(string='Total Use Count', default=0)
    max_use_count = fields.Integer(
        string='Max Lifetime Uses',
        default=50000,
        help='Maximum lifetime prints or oven cycles; 0 means unlimited.',
    )
    since_clean_count = fields.Integer(string='Uses Since Last Clean', default=0)
    clean_interval = fields.Integer(
        string='Cleaning Interval',
        default=500,
        help='Trigger cleaning lock after this many uses; 0 disables cleaning cycle.',
    )
    min_tension = fields.Float(string='Min Tension (N/cm)', default=35.0)
    max_tension = fields.Float(string='Max Tension (N/cm)', default=50.0)
    capacity = fields.Integer(
        string='Carrier Capacity (Units)',
        default=1,
        help='Maximum number of boards/units that can be bound to a Type B carrier at once.',
    )
    current_mo_id = fields.Many2one('mrp.production', string='Current MO', check_company=True)
    current_workcenter_id = fields.Many2one('mrp.workcenter', string='Current Work Center', check_company=True)
    location_code = fields.Char(string='Storage Location')
    log_ids = fields.One2many('mes.tooling.log', 'tooling_id', string='Tooling Logs')
    binding_ids = fields.One2many('mes.carrier.binding', 'tooling_id', string='Carrier Bindings')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    def _log_tooling(self, action, tension_values=False, mo=False, workcenter=False, note=False, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        return self.env['mes.tooling.log'].create({
            'tooling_id': self.id,
            'action': action,
            'tension_values': tension_values or False,
            'mo_id': mo.id if mo else False,
            'workcenter_id': workcenter.id if workcenter else False,
            'operator_id': self.env.user.id,
            'timestamp': now,
            'note': note or False,
            'company_id': self.company_id.id,
        })

    @staticmethod
    def _parse_tension_values(tension_values):
        if tension_values is None:
            return []
        if isinstance(tension_values, str):
            parts = [p.strip() for p in tension_values.split(',') if p.strip()]
            return [float(p) for p in parts]
        return [float(v) for v in tension_values]

    # =========================================================================
    # Type A: Machine Tooling (Stencil / Squeegee / Test Fixture)
    # =========================================================================

    def action_mount_machine_tooling(self, mo, workcenter, mount_side=False, tension_values=None, now=None):
        """Mount machine tooling onto a workcenter with product, side, lifetime & 5-pt tension poka-yoke."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.tooling_type not in MACHINE_TOOLING_TYPES:
            raise UserError(_('Tooling %s is not a machine tooling type.', self.code))
        if self.state != 'available':
            raise UserError(_(
                'Tooling %(code)s cannot be mounted because its state is "%(state)s".',
                code=self.code, state=self.state,
            ))
        if self.max_use_count > 0 and self.total_use_count >= self.max_use_count:
            raise UserError(_(
                'Tooling %(code)s has reached its lifetime limit (%(used)s/%(max)s).',
                code=self.code, used=self.total_use_count, max=self.max_use_count,
            ))
        if self.product_ids and mo.product_id not in self.product_ids:
            raise UserError(_(
                'Product mismatch: tooling %(code)s does not support MO product %(prod)s.',
                code=self.code, prod=mo.product_id.display_name,
            ))
        if mount_side and self.mount_side != 'both' and self.mount_side != mount_side:
            raise UserError(_(
                'Side mismatch: tooling %(code)s is for %(t_side)s, cannot mount for %(req_side)s.',
                code=self.code, t_side=self.mount_side.upper(), req_side=mount_side.upper(),
            ))

        tension_str = False
        if self.tooling_type == 'stencil':
            values = self._parse_tension_values(tension_values)
            if len(values) != 5:
                raise UserError(_(
                    'Stencil %(code)s requires exactly 5 tension inspection points before mounting (got %(cnt)s).',
                    code=self.code, cnt=len(values),
                ))
            tension_str = ','.join(f'{v:.1f}' for v in values)
            out_of_spec = [v for v in values if v < self.min_tension or v > self.max_tension]
            if out_of_spec:
                raise UserError(_(
                    'Stencil %(code)s tension out of spec [%(min)s, %(max)s] N/cm: %(vals)s.',
                    code=self.code, min=self.min_tension, max=self.max_tension, vals=tension_str,
                ))

        self.write({
            'state': 'in_use',
            'current_mo_id': mo.id,
            'current_workcenter_id': workcenter.id,
        })
        self._log_tooling('mount', tension_values=tension_str, mo=mo, workcenter=workcenter, now=now)
        return True

    def action_unmount_machine_tooling(self, now=None):
        """Unmount machine tooling from its current workcenter."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        old_mo = self.current_mo_id
        old_wc = self.current_workcenter_id
        new_state = 'available' if self.state == 'in_use' else self.state
        self.write({
            'state': new_state,
            'current_mo_id': False,
            'current_workcenter_id': False,
        })
        self._log_tooling('unmount', mo=old_mo, workcenter=old_wc, now=now)
        return True

    def action_record_use(self, count=1, now=None):
        """Increment usage counters and trigger cleaning or lifetime scrap lock automatically."""
        now = now or fields.Datetime.now()
        for tooling in self:
            new_total = tooling.total_use_count + count
            new_since_clean = tooling.since_clean_count + count
            vals = {
                'total_use_count': new_total,
                'since_clean_count': new_since_clean,
            }
            if tooling.max_use_count > 0 and new_total >= tooling.max_use_count:
                vals.update({
                    'state': 'scrapped',
                    'current_mo_id': False,
                    'current_workcenter_id': False,
                })
                tooling.write(vals)
                tooling._log_tooling('scrap', note='Lifetime limit reached', now=now)
            elif tooling.clean_interval > 0 and new_since_clean >= tooling.clean_interval:
                vals['state'] = 'cleaning_required'
                tooling.write(vals)
                tooling._log_tooling('clean_alert', note='Cleaning interval reached', now=now)
            else:
                tooling.write(vals)

    def action_clean(self, now=None):
        """Record tooling cleaning and clear cleaning lock."""
        now = now or fields.Datetime.now()
        for tooling in self:
            vals = {'since_clean_count': 0}
            if tooling.state == 'cleaning_required':
                vals['state'] = 'in_use' if tooling.current_workcenter_id else 'available'
            tooling.write(vals)
            tooling._log_tooling('clean', now=now)
        return True

    def action_set_maintenance(self, note=False, now=None):
        now = now or fields.Datetime.now()
        for tooling in self:
            tooling.write({
                'state': 'maintenance',
                'current_mo_id': False,
                'current_workcenter_id': False,
            })
            tooling._log_tooling('maintenance', note=note or 'Sent to maintenance', now=now)
        return True

    def action_complete_maintenance(self, note=False, now=None):
        now = now or fields.Datetime.now()
        for tooling in self:
            if tooling.state != 'maintenance':
                raise UserError(_('Tooling %s is not in maintenance.', tooling.code))
            tooling.write({'state': 'available'})
            tooling._log_tooling('maintenance', note=note or 'Maintenance completed', now=now)
        return True

    def action_scrap(self, note=False, now=None):
        now = now or fields.Datetime.now()
        for tooling in self:
            tooling.write({
                'state': 'scrapped',
                'current_mo_id': False,
                'current_workcenter_id': False,
            })
            tooling._log_tooling('scrap', note=note or 'Manual scrap', now=now)
        return True

    # =========================================================================
    # Type B: Board-Following Carriers (SMT Carrier / Wave Pallet / Aging Rack)
    # =========================================================================

    def action_bind_units(self, units, slot_nos=None, now=None):
        """Dynamically bind 1..N mes.unit records to a carrier with product & lifetime poka-yoke."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.tooling_type not in CARRIER_TOOLING_TYPES:
            raise UserError(_('Tooling %s is not a carrier tooling type.', self.code))
        if self.state not in ('available', 'in_use'):
            raise UserError(_(
                'Carrier %(code)s is locked in state "%(state)s" and cannot bind boards.',
                code=self.code, state=self.state,
            ))
        if self.max_use_count > 0 and self.total_use_count >= self.max_use_count:
            raise UserError(_(
                'Carrier %(code)s reached its max oven cycle limit (%(used)s/%(max)s).',
                code=self.code, used=self.total_use_count, max=self.max_use_count,
            ))
        if not units:
            raise UserError(_('At least one unit must be provided to bind to carrier %s.', self.code))

        binding_model = self.env['mes.carrier.binding']
        active_count = binding_model.search_count([
            ('tooling_id', '=', self.id),
            ('is_active', '=', True),
        ])
        if self.capacity > 0 and (active_count + len(units)) > self.capacity:
            raise UserError(_(
                'Carrier %(code)s capacity exceeded: %(cur)s active + %(add)s new > capacity %(cap)s.',
                code=self.code, cur=active_count, add=len(units), cap=self.capacity,
            ))

        existing_unit_bindings = binding_model.search([
            ('unit_id', 'in', units.ids),
            ('is_active', '=', True),
        ])
        if existing_unit_bindings:
            raise UserError(_(
                'Unit(s) %(sns)s are already actively bound to another carrier.',
                sns=', '.join(existing_unit_bindings.mapped('unit_id.sn')),
            ))

        vals_list = []
        for idx, unit in enumerate(units):
            if self.product_ids and unit.product_id not in self.product_ids:
                raise UserError(_(
                    'Carrier %(code)s is not compatible with product %(prod)s (SN %(sn)s).',
                    code=self.code, prod=unit.product_id.display_name, sn=unit.sn,
                ))
            slot_no = slot_nos[idx] if (slot_nos and idx < len(slot_nos)) else str(active_count + idx + 1)
            vals_list.append({
                'tooling_id': self.id,
                'unit_id': unit.id,
                'slot_no': slot_no,
                'bound_at': now,
                'is_active': True,
                'operator_id': self.env.user.id,
                'company_id': self.company_id.id,
            })
        bindings = binding_model.create(vals_list)
        self.write({'state': 'in_use'})
        self._log_tooling(
            'bind',
            note=_('Bound %s unit(s): %s', len(bindings), ', '.join(bindings.mapped('unit_id.sn'))),
            now=now,
        )
        return bindings

    def action_carrier_pass(self, node, workcenter, result='pass', **kwargs):
        """Scan carrier barcode to batch-pass all currently bound units through a station."""
        self.ensure_one()
        active_bindings = self.env['mes.carrier.binding'].search([
            ('tooling_id', '=', self.id),
            ('is_active', '=', True),
        ])
        if not active_bindings:
            raise UserError(_('Carrier %s has no actively bound units.', self.code))
        results = []
        for binding in active_bindings:
            results.append(binding.unit_id.action_pass(
                node=node,
                workcenter=workcenter,
                result=result,
                **kwargs,
            ))
        return results

    def action_unbind_all(self, increment_use=True, now=None):
        """Unbind all units from carrier after exiting oven/rack and increment oven cycle count."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        active_bindings = self.env['mes.carrier.binding'].search([
            ('tooling_id', '=', self.id),
            ('is_active', '=', True),
        ])
        if active_bindings:
            active_bindings.write({
                'is_active': False,
                'unbound_at': now,
            })
        if self.state == 'in_use':
            self.write({'state': 'available'})
        self._log_tooling('unbind', note=f'Unbound {len(active_bindings)} unit(s)', now=now)
        if increment_use:
            self.action_record_use(count=1, now=now)
        return True


class MesToolingLog(models.Model):
    _name = 'mes.tooling.log'
    _description = 'MES Tooling Inspection / Cleaning / Maintenance Log'
    _order = 'timestamp desc, id desc'
    _check_company_auto = True

    tooling_id = fields.Many2one(
        'mes.tooling',
        string='Tooling',
        required=True,
        ondelete='cascade',
        index=True,
    )
    action = fields.Selection(
        [
            ('mount', 'Mount / Issue'),
            ('unmount', 'Unmount / Return'),
            ('tension_check', 'Tension Inspection'),
            ('clean', 'Cleaned'),
            ('clean_alert', 'Cleaning Required'),
            ('maintenance', 'Maintenance'),
            ('bind', 'Carrier Bind'),
            ('unbind', 'Carrier Unbind'),
            ('scrap', 'Scrap'),
        ],
        string='Action',
        required=True,
        index=True,
    )
    tension_values = fields.Char(string='5-Point Tension Values (N/cm)')
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', check_company=True)
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', check_company=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
    )
    timestamp = fields.Datetime(
        string='Timestamp',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    note = fields.Char(string='Note')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )


class MesCarrierBinding(models.Model):
    _name = 'mes.carrier.binding'
    _description = 'MES Carrier to Unit Dynamic Binding'
    _order = 'bound_at desc, id desc'
    _check_company_auto = True

    tooling_id = fields.Many2one(
        'mes.tooling',
        string='Carrier',
        required=True,
        ondelete='restrict',
        index=True,
        check_company=True,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit (SN)',
        required=True,
        ondelete='cascade',
        index=True,
        check_company=True,
    )
    slot_no = fields.Char(string='Carrier Slot')
    bound_at = fields.Datetime(
        string='Bound At',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    unbound_at = fields.Datetime(string='Unbound At')
    is_active = fields.Boolean(string='Active Binding', default=True, index=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
