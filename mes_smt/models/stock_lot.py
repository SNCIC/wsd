# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .product_template import MSL_LEVEL_SELECTION


class StockLot(models.Model):
    _inherit = 'stock.lot'

    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )

    # --- Reel / Vendor Traceability ---
    vendor_lot = fields.Char(
        string='Vendor Lot / Date Code',
        index='btree_not_null',
        help='Manufacturer Date Code / Batch shared by all reels from the same vendor batch.',
    )
    vendor_id = fields.Many2one(
        'res.partner',
        string='Vendor',
        domain="[('is_company', '=', True)]",
    )
    initial_qty = fields.Float(
        string='Initial Full Reel Qty',
        help='Original quantity on a full reel upon receiving.',
    )

    # --- Solder Paste Shelf-Life State Machine ---
    is_solder_paste = fields.Boolean(
        string='Is Solder Paste / Glue',
        compute='_compute_is_solder_paste',
        store=True,
        precompute=True,
        readonly=False,
    )
    paste_state = fields.Selection(
        [
            ('refrigerated', 'Refrigerated (2-10C)'),
            ('thawing', 'Thawing'),
            ('mixing', 'Mixing'),
            ('in_use', 'In Use (Opened)'),
            ('exhausted', 'Exhausted'),
            ('scrapped', 'Scrapped'),
        ],
        string='Paste State',
        default='refrigerated',
        index=True,
    )
    thaw_start_at = fields.Datetime(string='Thaw Start Time')
    thaw_count = fields.Integer(string='Cumulative Thaw Count', default=0)
    max_thaw_count = fields.Integer(string='Max Thaw Count', default=2)
    min_thaw_hours = fields.Float(string='Min Thaw Hours', default=4.0)
    max_thaw_hours = fields.Float(string='Max Thaw Hours', default=24.0)
    mix_start_at = fields.Datetime(string='Mix Start Time')
    mix_end_at = fields.Datetime(string='Mix End Time')
    min_mix_minutes = fields.Float(string='Min Mix Minutes', default=3.0)
    opened_at = fields.Datetime(string='Opened At')
    open_expire_at = fields.Datetime(string='Open Expire At')
    max_open_hours = fields.Float(string='Max Open Hours', default=12.0)
    paste_log_ids = fields.One2many('mes.paste.log', 'lot_id', string='Solder Paste Logs')

    # --- MSD Moisture Sensitive Device Control (IPC/JEDEC J-STD-033) ---
    msl_level = fields.Selection(
        MSL_LEVEL_SELECTION,
        string='MSL Level',
        compute='_compute_msl_level',
        store=True,
        precompute=True,
        readonly=False,
        index=True,
    )
    msd_state = fields.Selection(
        [
            ('sealed', 'Vacuum Sealed'),
            ('exposed', 'Exposed (Clock Running)'),
            ('dry_cabinet', 'Dry Cabinet (Paused)'),
            ('expired', 'Floor Life Expired (Locked)'),
            ('baking', 'Baking'),
            ('scrapped', 'Scrapped'),
        ],
        string='MSD State',
        default='sealed',
        index=True,
    )
    unpacked_at = fields.Datetime(string='First Unpacked At')
    exposed_minutes = fields.Float(string='Accumulated Exposure (min)', default=0.0)
    last_expose_start_at = fields.Datetime(string='Current Exposure Start')
    bake_count = fields.Integer(string='Bake Count', default=0)
    bake_start_at = fields.Datetime(string='Bake Start Time')
    msd_remaining_minutes = fields.Float(
        string='Remaining Floor Life (min)',
        compute='_compute_msd_remaining_minutes',
    )
    msd_log_ids = fields.One2many('mes.msd.log', 'lot_id', string='MSD Logs')

    @api.depends('product_id', 'product_id.is_solder_paste')
    def _compute_is_solder_paste(self):
        for lot in self:
            lot.is_solder_paste = bool(lot.product_id.is_solder_paste)

    @api.depends('product_id', 'product_id.msl_level')
    def _compute_msl_level(self):
        for lot in self:
            lot.msl_level = lot.product_id.msl_level or 'none'

    @api.depends('msl_level', 'msd_state', 'exposed_minutes', 'last_expose_start_at')
    def _compute_msd_remaining_minutes(self):
        now = fields.Datetime.now()
        for lot in self:
            rem = lot._get_remaining_floor_life_minutes(now=now)
            lot.msd_remaining_minutes = max(rem, 0.0) if rem is not None else 0.0

    # =========================================================================
    # Solder Paste State Machine
    # =========================================================================

    def _log_paste_action(self, action, mo=False, workcenter=False, temperature=False, note=False, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        return self.env['mes.paste.log'].create({
            'lot_id': self.id,
            'action': action,
            'mo_id': mo.id if mo else False,
            'workcenter_id': workcenter.id if workcenter else False,
            'operator_id': self.env.user.id,
            'temperature': temperature or 0.0,
            'timestamp': now,
            'note': note or False,
            'company_id': self.company_id.id or self.env.company.id,
        })

    def _unload_active_paste_feeds(self, now=None):
        now = now or fields.Datetime.now()
        feeds = self.env['mes.station.feed'].search([
            ('feed_mode', '=', 'paste'),
            ('lot_id', 'in', self.ids),
            ('is_active', '=', True),
        ])
        if feeds:
            feeds.action_unload(now=now)

    def action_paste_start_thaw(self, temperature=False, now=None):
        """Take solder paste jar out of fridge and start thawing."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            raise UserError(_('Lot %s is not marked as solder paste.', self.name))
        if self.paste_state != 'refrigerated':
            raise UserError(_('Paste %(lot)s must be refrigerated to start thawing (current: %(state)s).',
                              lot=self.name, state=self.paste_state))
        if self.max_thaw_count > 0 and self.thaw_count >= self.max_thaw_count:
            raise UserError(_(
                'Paste %(lot)s has reached its maximum thaw count (%(count)s/%(max)s) and cannot be thawed again.',
                lot=self.name, count=self.thaw_count, max=self.max_thaw_count,
            ))
        if 'expiration_date' in self._fields and self.expiration_date and self.expiration_date < now:
            raise UserError(_('Paste %s is past its shelf-life expiration date.', self.name))

        self.write({
            'paste_state': 'thawing',
            'thaw_start_at': now,
            'thaw_count': self.thaw_count + 1,
        })
        self._log_paste_action('thaw_start', temperature=temperature, now=now)
        return True

    def action_paste_return_fridge(self, temperature=False, now=None):
        """Return an unopened thawing paste jar back to refrigerator."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            raise UserError(_('Lot %s is not marked as solder paste.', self.name))
        if self.paste_state != 'thawing':
            raise UserError(_(
                'Only unopened thawing paste can be returned to the fridge (lot %(lot)s is %(state)s).',
                lot=self.name, state=self.paste_state,
            ))
        if self.max_thaw_count > 0 and self.thaw_count > self.max_thaw_count:
            raise UserError(_(
                'Paste %(lot)s exceeded max thaw count (%(count)s/%(max)s).',
                lot=self.name, count=self.thaw_count, max=self.max_thaw_count,
            ))
        self.write({
            'paste_state': 'refrigerated',
            'thaw_start_at': False,
        })
        self._log_paste_action('return_fridge', temperature=temperature, now=now)
        return True

    def action_paste_start_mix(self, temperature=False, now=None):
        """Move thawed paste into mixer after enforcing min/max thaw duration poka-yoke."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            raise UserError(_('Lot %s is not marked as solder paste.', self.name))
        if self.paste_state != 'thawing' or not self.thaw_start_at:
            raise UserError(_('Paste %s must be in thawing state before mixing.', self.name))
        elapsed_hours = (now - self.thaw_start_at).total_seconds() / 3600.0
        if elapsed_hours < self.min_thaw_hours:
            raise UserError(_(
                'Insufficient thawing time for paste %(lot)s: %(elapsed).2fh elapsed, minimum %(min)sh required.',
                lot=self.name, elapsed=elapsed_hours, min=self.min_thaw_hours,
            ))
        if self.max_thaw_hours > 0 and elapsed_hours > self.max_thaw_hours:
            self.write({'paste_state': 'scrapped'})
            self._log_paste_action('scrap', temperature=temperature, note='Thaw timeout exceeded', now=now)
            raise UserError(_(
                'Paste %(lot)s exceeded maximum thaw time (%(elapsed).2fh > %(max)sh) and has been locked/scrapped.',
                lot=self.name, elapsed=elapsed_hours, max=self.max_thaw_hours,
            ))
        self.write({
            'paste_state': 'mixing',
            'mix_start_at': now,
            'mix_end_at': False,
        })
        self._log_paste_action('mix_start', temperature=temperature, now=now)
        return True

    def action_paste_finish_mix(self, temperature=False, now=None):
        """Complete solder paste mixing after enforcing minimum mix duration."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.paste_state != 'mixing' or not self.mix_start_at:
            raise UserError(_('Paste %s is not currently mixing.', self.name))
        elapsed_min = (now - self.mix_start_at).total_seconds() / 60.0
        if elapsed_min < self.min_mix_minutes:
            raise UserError(_(
                'Insufficient mixing time for paste %(lot)s: %(elapsed).1f min elapsed, minimum %(min)s min required.',
                lot=self.name, elapsed=elapsed_min, min=self.min_mix_minutes,
            ))
        self.write({'mix_end_at': now})
        self._log_paste_action('mix_end', temperature=temperature, now=now)
        return True

    def action_paste_open_use(self, mo, workcenter, temperature=False, now=None):
        """Open mixed paste jar, bind to printer + MO, and create an active mes.station.feed."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            raise UserError(_('Lot %s is not marked as solder paste.', self.name))
        if self.paste_state != 'mixing' or not self.mix_end_at:
            raise UserError(_('Paste %s must complete mixing before opening for production.', self.name))
        if workcenter.current_mo_id and workcenter.current_mo_id != mo:
            raise UserError(_(
                'MO mismatch: printer %(wc)s is running %(wc_mo)s, cannot load paste for %(mo)s.',
                wc=workcenter.name, wc_mo=workcenter.current_mo_id.name, mo=mo.name,
            ))

        expire_at = now + timedelta(hours=self.max_open_hours)
        self.write({
            'paste_state': 'in_use',
            'opened_at': now,
            'open_expire_at': expire_at,
        })
        self._log_paste_action('open_use', mo=mo, workcenter=workcenter, temperature=temperature, now=now)

        # Unload any previous active paste on this printer
        feed_model = self.env['mes.station.feed']
        prev_feeds = feed_model.search([
            ('feed_mode', '=', 'paste'),
            ('workcenter_id', '=', workcenter.id),
            ('is_active', '=', True),
        ])
        if prev_feeds:
            prev_feeds.action_unload(now=now)

        return feed_model.create({
            'feed_mode': 'paste',
            'mo_id': mo.id,
            'workcenter_id': workcenter.id,
            'product_id': self.product_id.id,
            'lot_id': self.id,
            'loaded_at': now,
            'is_active': True,
            'operator_id': self.env.user.id,
            'company_id': mo.company_id.id,
        })

    def action_paste_check_expiry(self, now=None):
        """Check if in-use solder paste has expired; lock to scrapped and unload feed if expired."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            return True
        if self.paste_state == 'in_use' and self.open_expire_at and now > self.open_expire_at:
            self.write({'paste_state': 'scrapped'})
            self._unload_active_paste_feeds(now=now)
            self._log_paste_action('scrap', note='Open shelf-life expired', now=now)
            return False
        return self.paste_state == 'in_use'

    def _check_paste_valid_for_pass(self, now=None):
        """Enforce open-time expiry lock during station pass."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self.is_solder_paste:
            return True
        if not self.action_paste_check_expiry(now=now):
            if self.open_expire_at and now > self.open_expire_at:
                raise UserError(_(
                    'Solder paste %(lot)s has exceeded its open shelf life (expired at %(exp)s) and is locked/scrapped.',
                    lot=self.name, exp=fields.Datetime.to_string(self.open_expire_at),
                ))
            raise UserError(_(
                'Solder paste %(lot)s is not in valid in_use state (current: %(state)s).',
                lot=self.name, state=self.paste_state,
            ))
        return True

    def action_paste_exhaust(self, temperature=False, now=None):
        """Mark opened solder paste jar as exhausted and close its station feed window."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.paste_state != 'in_use':
            raise UserError(_('Only in-use solder paste can be marked exhausted (current: %s).', self.paste_state))
        self.write({'paste_state': 'exhausted'})
        self._unload_active_paste_feeds(now=now)
        self._log_paste_action('exhaust', temperature=temperature, now=now)
        return True

    def action_paste_scrap(self, note=False, now=None):
        """Scrap solder paste jar and unload any active feed."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        self.write({'paste_state': 'scrapped'})
        self._unload_active_paste_feeds(now=now)
        self._log_paste_action('scrap', note=note or 'Manual scrap', now=now)
        return True

    # =========================================================================
    # MSD Moisture Sensitive Device Control (IPC/JEDEC J-STD-033)
    # =========================================================================

    def _is_msd_controlled(self):
        self.ensure_one()
        return self.msl_level not in (False, 'none', '1')

    def _get_msl_rule(self):
        self.ensure_one()
        if not self._is_msd_controlled():
            return self.env['mes.msl.rule']
        rule = self.env['mes.msl.rule'].search([('msl_level', '=', self.msl_level)], limit=1)
        if not rule:
            raise UserError(_('No MSL rule configured for level %s.', self.msl_level))
        return rule

    def _get_total_exposed_minutes(self, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        total = self.exposed_minutes or 0.0
        if self.msd_state == 'exposed' and self.last_expose_start_at:
            delta_min = (now - self.last_expose_start_at).total_seconds() / 60.0
            total += max(delta_min, 0.0)
        return total

    def _get_remaining_floor_life_minutes(self, now=None):
        self.ensure_one()
        if not self._is_msd_controlled():
            return None
        rule = self.env['mes.msl.rule'].search([('msl_level', '=', self.msl_level)], limit=1)
        if not rule or rule.floor_life_hours <= 0:
            return None
        return (rule.floor_life_hours * 60.0) - self._get_total_exposed_minutes(now=now)

    def _log_msd_action(
        self, action, cabinet_or_oven_code=False, temperature=False, humidity=False,
        remaining_minutes=None, note=False, now=None,
    ):
        self.ensure_one()
        now = now or fields.Datetime.now()
        if remaining_minutes is None:
            rem = self._get_remaining_floor_life_minutes(now=now)
            remaining_minutes = max(rem, 0.0) if rem is not None else 0.0
        return self.env['mes.msd.log'].create({
            'lot_id': self.id,
            'action': action,
            'cabinet_or_oven_code': cabinet_or_oven_code or False,
            'temperature': temperature or 0.0,
            'humidity': humidity or 0.0,
            'remaining_minutes': remaining_minutes,
            'operator_id': self.env.user.id,
            'timestamp': now,
            'note': note or False,
            'company_id': self.company_id.id or self.env.company.id,
        })

    def _unload_active_msd_feeds(self, now=None):
        now = now or fields.Datetime.now()
        feeds = self.env['mes.station.feed'].search([
            ('lot_id', 'in', self.ids),
            ('is_active', '=', True),
        ])
        if feeds:
            feeds.action_unload(now=now)

    def action_msd_unpack(self, temperature=False, humidity=False, now=None):
        """Unpack vacuum-sealed MSD reel and start floor-life clock."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self._is_msd_controlled():
            raise UserError(_('Lot %s is not an MSD-controlled component.', self.name))
        if self.msd_state != 'sealed':
            raise UserError(_('MSD lot %(lot)s must be sealed to unpack (current: %(state)s).',
                              lot=self.name, state=self.msd_state))
        self.write({
            'msd_state': 'exposed',
            'unpacked_at': self.unpacked_at or now,
            'last_expose_start_at': now,
        })
        self._log_msd_action('unpack', temperature=temperature, humidity=humidity, now=now)
        return True

    def action_msd_to_dry_cabinet(self, cabinet_code=False, temperature=False, humidity=False, now=None):
        """Store exposed MSD reel in dry cabinet (<5%RH) and pause exposure timer."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self._is_msd_controlled():
            raise UserError(_('Lot %s is not an MSD-controlled component.', self.name))
        if self.msd_state != 'exposed':
            raise UserError(_('Only exposed MSD lots can be moved to dry cabinet (current: %s).', self.msd_state))

        total_exposed = self._get_total_exposed_minutes(now=now)
        remaining = self._get_remaining_floor_life_minutes(now=now)
        if remaining is not None and remaining <= 0:
            self.write({
                'exposed_minutes': total_exposed,
                'last_expose_start_at': False,
                'msd_state': 'expired',
            })
            self._unload_active_msd_feeds(now=now)
            self._log_msd_action('expire', remaining_minutes=0.0, note='Expired prior to dry cabinet', now=now)
            raise UserError(_('MSD lot %s has already exceeded floor life and is locked for baking.', self.name))

        self.write({
            'exposed_minutes': total_exposed,
            'last_expose_start_at': False,
            'msd_state': 'dry_cabinet',
        })
        self._unload_active_msd_feeds(now=now)
        self._log_msd_action(
            'to_dry_cabinet',
            cabinet_or_oven_code=cabinet_code,
            temperature=temperature,
            humidity=humidity,
            remaining_minutes=remaining,
            now=now,
        )
        return True

    def action_msd_from_dry_cabinet(self, cabinet_code=False, temperature=False, humidity=False, now=None):
        """Remove MSD reel from dry cabinet and resume floor-life timer."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.msd_state != 'dry_cabinet':
            raise UserError(_('MSD lot %(lot)s is not in dry cabinet (current: %(state)s).',
                              lot=self.name, state=self.msd_state))
        self.write({
            'msd_state': 'exposed',
            'last_expose_start_at': now,
        })
        self._log_msd_action(
            'from_dry_cabinet',
            cabinet_or_oven_code=cabinet_code,
            temperature=temperature,
            humidity=humidity,
            now=now,
        )
        return True

    def action_msd_reseal(self, now=None):
        """Vacuum reseal an MSD reel with desiccant and fresh HIC."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.msd_state not in ('exposed', 'dry_cabinet'):
            raise UserError(_('Only exposed or dry-cabinet MSD lots can be vacuum resealed (current: %s).',
                              self.msd_state))
        total_exposed = self._get_total_exposed_minutes(now=now) if self.msd_state == 'exposed' else self.exposed_minutes
        self.write({
            'exposed_minutes': total_exposed,
            'last_expose_start_at': False,
            'msd_state': 'sealed',
        })
        self._unload_active_msd_feeds(now=now)
        self._log_msd_action('reseal', now=now)
        return True

    def action_msd_check_floor_life(self, now=None):
        """Check if exposed MSD lot has expired; lock to expired if floor life <= 0."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self._is_msd_controlled():
            return True
        if self.msd_state == 'exposed':
            remaining = self._get_remaining_floor_life_minutes(now=now)
            if remaining is not None and remaining <= 0:
                total_exposed = self._get_total_exposed_minutes(now=now)
                self.write({
                    'exposed_minutes': total_exposed,
                    'last_expose_start_at': False,
                    'msd_state': 'expired',
                })
                self._unload_active_msd_feeds(now=now)
                self._log_msd_action('expire', remaining_minutes=0.0, note='Floor life expired', now=now)
                return False
            return True
        return False

    def _check_msd_ready_for_feed(self, now=None):
        """Hard poka-yoke guard before SMT/DIP feeding or during station pass."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self._is_msd_controlled():
            return True
        if self.msd_state == 'exposed':
            if not self.action_msd_check_floor_life(now=now):
                raise UserError(_(
                    'MSD lot %(lot)s (MSL-%(msl)s) floor life has expired and is locked. Baking is required.',
                    lot=self.name, msl=self.msl_level,
                ))
            return True
        raise UserError(_(
            'MSD lot %(lot)s (MSL-%(msl)s) cannot be used in state "%(state)s". Must be unpacked/exposed with valid floor life.',
            lot=self.name, msl=self.msl_level, state=self.msd_state,
        ))

    def action_msd_start_bake(self, oven_code=False, temperature=False, now=None):
        """Place expired (or exposed) MSD lot into baking oven after checking max bake count."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if not self._is_msd_controlled():
            raise UserError(_('Lot %s is not an MSD-controlled component.', self.name))
        if self.msd_state not in ('expired', 'exposed'):
            raise UserError(_('MSD lot %(lot)s cannot start baking from state %(state)s.',
                              lot=self.name, state=self.msd_state))
        rule = self._get_msl_rule()
        if rule.max_bake_count > 0 and self.bake_count >= rule.max_bake_count:
            raise UserError(_(
                'MSD lot %(lot)s has reached max bake count (%(count)s/%(max)s). Evaluate for scrap.',
                lot=self.name, count=self.bake_count, max=rule.max_bake_count,
            ))
        total_exposed = self._get_total_exposed_minutes(now=now) if self.msd_state == 'exposed' else self.exposed_minutes
        self.write({
            'exposed_minutes': total_exposed,
            'last_expose_start_at': False,
            'msd_state': 'baking',
            'bake_start_at': now,
        })
        self._unload_active_msd_feeds(now=now)
        self._log_msd_action(
            'bake_start',
            cabinet_or_oven_code=oven_code,
            temperature=temperature or rule.bake_temp,
            now=now,
        )
        return True

    def action_msd_finish_bake(self, oven_code=False, temperature=False, now=None):
        """Complete baking after enforcing minimum bake duration, resetting floor life."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.msd_state != 'baking' or not self.bake_start_at:
            raise UserError(_('MSD lot %s is not currently baking.', self.name))
        rule = self._get_msl_rule()
        elapsed_hours = (now - self.bake_start_at).total_seconds() / 3600.0
        if elapsed_hours < rule.bake_hours:
            raise UserError(_(
                'Insufficient bake time for MSD lot %(lot)s: %(elapsed).2fh elapsed, minimum %(min)sh required.',
                lot=self.name, elapsed=elapsed_hours, min=rule.bake_hours,
            ))
        self.write({
            'exposed_minutes': 0.0,
            'bake_count': self.bake_count + 1,
            'bake_start_at': False,
            'msd_state': 'exposed',
            'last_expose_start_at': now,
        })
        self._log_msd_action(
            'bake_end',
            cabinet_or_oven_code=oven_code,
            temperature=temperature or rule.bake_temp,
            remaining_minutes=rule.floor_life_hours * 60.0,
            now=now,
        )
        return True

    def action_msd_scrap(self, note=False, now=None):
        """Scrap MSD lot (e.g. exceeded max bake count) and unlock any active feeds."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        self.write({
            'msd_state': 'scrapped',
            'last_expose_start_at': False,
        })
        self._unload_active_msd_feeds(now=now)
        self._log_msd_action('scrap', remaining_minutes=0.0, note=note or 'MSD scrapped', now=now)
        return True
