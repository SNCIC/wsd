# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesStationFeed(models.Model):
    _name = 'mes.station.feed'
    _description = 'MES Unified Station Material Feed (Reel / Batch / Paste)'
    _order = 'loaded_at desc, id desc'
    _check_company_auto = True

    feed_mode = fields.Selection(
        [
            ('reel', 'SMT Reel'),
            ('batch', 'DIP Batch / Bag'),
            ('paste', 'Solder Paste / Glue'),
        ],
        string='Feed Mode',
        required=True,
        index=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        ondelete='restrict',
        check_company=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center / Machine',
        required=True,
        index=True,
        ondelete='restrict',
        check_company=True,
    )
    program_id = fields.Many2one(
        'mes.smt.program',
        string='SMT Program',
        index='btree_not_null',
        check_company=True,
    )
    slot_id = fields.Many2one(
        'mes.smt.slot',
        string='Feeder Slot',
        index='btree_not_null',
    )
    slot_no = fields.Char(string='Slot No.', index='btree_not_null')
    feeder_id = fields.Many2one(
        'mes.feeder',
        string='Feeder',
        index='btree_not_null',
        check_company=True,
    )
    feeder_code = fields.Char(string='Feeder Barcode')
    product_id = fields.Many2one(
        'product.product',
        string='Material Product',
        required=True,
        index=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Reel / Batch / Paste Lot',
        required=True,
        index=True,
        check_company=True,
    )
    vendor_lot = fields.Char(
        string='Vendor Lot / Date Code',
        related='lot_id.vendor_lot',
        store=True,
        index='btree_not_null',
    )
    loaded_at = fields.Datetime(
        string='Loaded At',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    unloaded_at = fields.Datetime(string='Unloaded At', index='btree_not_null')
    is_active = fields.Boolean(string='Active on Station', default=True, index=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Load Operator',
        default=lambda self: self.env.user,
    )
    unload_operator_id = fields.Many2one('res.users', string='Unload Operator')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    note = fields.Char(string='Note')

    # ------------------------------------------------------------------
    # Production-line scope resolution (SMT parallel placement lines)
    # ------------------------------------------------------------------

    @api.model
    def _get_line_scope_workcenters(self, workcenter):
        """Resolve the production line (``wc_type = 'line'``) covering ``workcenter``.

        On an SMT line only the head (SPI) and tail (AOI) stations scan boards
        while the placement machines run in parallel without scans, so
        traceability and interlock checks must be resolved at line scope:

        - ``workcenter`` is itself a line -> the line is the workcenter;
        - the direct parent of ``workcenter`` is a line -> the line is the parent;
        - otherwise the workcenter is standalone (no line attribution) and the
          caller must keep the exact single-station matching.

        :param workcenter: ``mrp.workcenter`` record (may be empty)
        :return: ``mrp.workcenter`` recordset holding the line, or an empty
            recordset when the workcenter has no line attribution
        """
        if not workcenter:
            return self.env['mrp.workcenter']
        if workcenter.wc_type == 'line':
            return workcenter
        if workcenter.parent_id and workcenter.parent_id.wc_type == 'line':
            return workcenter.parent_id
        return self.env['mrp.workcenter']

    @api.model
    def action_load_reel(self, mo, workcenter, program, slot_no, lot, feeder_code=False, now=None):
        """SMT reel loading with strict feeder-table poka-yoke and MSD floor-life check."""
        now = now or fields.Datetime.now()
        if program.state != 'active':
            raise UserError(_('SMT program %s is not active.', program.code))
        if program.product_id != mo.product_id:
            raise UserError(_(
                'SMT program %(prog)s is for %(prog_prod)s, which does not match MO %(mo)s product %(mo_prod)s.',
                prog=program.code,
                prog_prod=program.product_id.display_name,
                mo=mo.name,
                mo_prod=mo.product_id.display_name,
            ))
        # Program / machine ownership poka-yoke: a program bound to a line is
        # valid on the line itself or any of its stations, a program bound to
        # one machine cannot be picked by the parallel machine (M1 vs M2)
        if program.workcenter_id:
            if program.workcenter_id.wc_type == 'line':
                if workcenter != program.workcenter_id and workcenter.parent_id != program.workcenter_id:
                    raise UserError(_(
                        'SMT program %(prog)s is bound to line %(line)s and cannot be used on %(wc)s.',
                        prog=program.code,
                        line=program.workcenter_id.name,
                        wc=workcenter.name,
                    ))
            elif workcenter != program.workcenter_id:
                raise UserError(_(
                    'SMT program %(prog)s is bound to %(prog_wc)s and cannot be used on %(wc)s.',
                    prog=program.code,
                    prog_wc=program.workcenter_id.name,
                    wc=workcenter.name,
                ))
        # MO binding: station binding first, then fall back to the parent line
        # binding (parallel machines usually carry no own MO assignment)
        current_mo = workcenter.current_mo_id
        if not current_mo:
            current_mo = self._get_line_scope_workcenters(workcenter).current_mo_id
        if current_mo and current_mo != mo:
            raise UserError(_(
                'MO mismatch: station %(wc)s is running %(wc_mo)s, cannot load reel for %(mo)s.',
                wc=workcenter.name,
                wc_mo=current_mo.name,
                mo=mo.name,
            ))
        slot = program.slot_ids.filtered(lambda s: s.slot_no == slot_no)[:1]
        if not slot:
            raise UserError(_('Slot %(slot)s does not exist in SMT program %(prog)s.', slot=slot_no, prog=program.code))
        if not slot._is_product_allowed(lot.product_id):
            raise UserError(_(
                'Wrong material for slot %(slot)s: expected %(expected)s, scanned %(actual)s (reel %(reel)s).',
                slot=slot.slot_no,
                expected=slot.product_id.display_name,
                actual=lot.product_id.display_name,
                reel=lot.name,
            ))
        # Hard MSD poka-yoke check before allowing reel onto machine
        lot._check_msd_ready_for_feed(now=now)

        # Configurable SMT feeder poka-yoke controlled by mrp.workcenter.smt_feeder_check_mode
        feeder_token = (str(feeder_code or '')).strip() or False
        check_mode = workcenter.smt_feeder_check_mode or 'none'
        feeder = self.env['mes.feeder'].search([
            ('code', '=ilike', feeder_token),
            ('company_id', '=', mo.company_id.id),
        ], limit=1) if feeder_token else self.env['mes.feeder']

        if check_mode in ('basic', 'strict'):
            if not feeder_token:
                raise UserError(_(
                    'Feeder barcode is required on %(wc)s (Feeder Check Mode: %(mode)s).',
                    wc=workcenter.name,
                    mode=check_mode,
                ))
            active_same_feeder = self.search([
                ('feed_mode', '=', 'reel'),
                ('feeder_code', '=ilike', feeder_token),
                ('is_active', '=', True),
                ('company_id', '=', mo.company_id.id),
            ])
            other_feeder_slot = active_same_feeder.filtered(
                lambda f: f.workcenter_id != workcenter or f.slot_no != slot.slot_no
            )
            if other_feeder_slot:
                conflict = other_feeder_slot[0]
                raise UserError(_(
                    'Feeder %(feeder)s is already actively loaded on %(wc)s (Slot %(slot)s). '
                    'Please unload it before reusing.',
                    feeder=feeder_token,
                    wc=conflict.workcenter_id.name,
                    slot=conflict.slot_no or '-',
                ))

        if check_mode == 'strict':
            if not feeder:
                raise UserError(_(
                    'Feeder "%(code)s" is not registered in MES Feeder Master.',
                    code=feeder_token,
                ))
            same_slot_in_use = (
                feeder.state == 'in_use'
                and feeder.current_workcenter_id == workcenter
                and feeder.current_slot_no == slot.slot_no
            )
            if feeder.state != 'available' and not same_slot_in_use:
                raise UserError(_(
                    'Feeder %(code)s is in state "%(state)s" and cannot be loaded.',
                    code=feeder.code,
                    state=feeder.state,
                ))
            check_date = now.date() if hasattr(now, 'date') else fields.Date.context_today(self)
            if feeder.next_maintenance_date and feeder.next_maintenance_date < check_date:
                raise UserError(_(
                    'Feeder %(code)s maintenance is overdue (due date: %(due)s). '
                    'Complete maintenance before loading.',
                    code=feeder.code,
                    due=feeder.next_maintenance_date,
                ))
            if slot.feeder_type and feeder.feeder_type:
                if slot.feeder_type.strip().lower() != feeder.feeder_type.strip().lower():
                    raise UserError(_(
                        'Feeder type mismatch for slot %(slot)s: expected %(expected)s, '
                        'scanned feeder %(code)s is %(actual)s.',
                        slot=slot.slot_no,
                        expected=slot.feeder_type,
                        code=feeder.code,
                        actual=feeder.feeder_type,
                    ))

        # [Poka-yoke] Prevent the same reel lot from being simultaneously active
        # on two different machines / slots (physical reel cannot be in two places)
        active_same_lot = self.search([
            ('lot_id', '=', lot.id),
            ('is_active', '=', True),
        ])
        other_station = active_same_lot.filtered(
            lambda f: f.workcenter_id != workcenter or f.slot_no != slot.slot_no
        )
        if other_station:
            conflict = other_station[0]
            raise UserError(_(
                'Reel %(reel)s is already actively loaded on %(wc)s (Slot %(slot)s) '
                'for MO %(mo)s. Please unload it from %(wc)s before transferring it '
                'to another station.',
                reel=lot.name,
                wc=conflict.workcenter_id.name,
                slot=conflict.slot_no or '-',
                mo=conflict.mo_id.name,
            ))

        # Close any currently active reel on the same station & slot
        previous_feeds = self.search([
            ('feed_mode', '=', 'reel'),
            ('workcenter_id', '=', workcenter.id),
            ('slot_no', '=', slot.slot_no),
            ('is_active', '=', True),
        ])
        if previous_feeds:
            previous_feeds.action_unload(now=now)

        feed = self.create({
            'feed_mode': 'reel',
            'mo_id': mo.id,
            'workcenter_id': workcenter.id,
            'program_id': program.id,
            'slot_id': slot.id,
            'slot_no': slot.slot_no,
            'feeder_id': feeder.id if feeder else False,
            'feeder_code': feeder.code if feeder else feeder_token,
            'product_id': lot.product_id.id,
            'lot_id': lot.id,
            'loaded_at': now,
            'is_active': True,
            'operator_id': self.env.user.id,
            'company_id': mo.company_id.id,
        })
        if feeder and feeder.state == 'available':
            feeder._mark_in_use(mo, workcenter, slot.slot_no)
        return feed

    @api.model
    def action_load_batch(self, mo, workcenter, lot, now=None):
        """DIP batch/bag material loading with BOM poka-yoke and auto-close of previous bag."""
        now = now or fields.Datetime.now()
        if workcenter.current_mo_id and workcenter.current_mo_id != mo:
            raise UserError(_(
                'MO mismatch: station %(wc)s is running %(wc_mo)s, cannot load batch for %(mo)s.',
                wc=workcenter.name,
                wc_mo=workcenter.current_mo_id.name,
                mo=mo.name,
            ))
        # Determine allowed DIP/batch products from MO's BOM (or raw moves fallback)
        allowed_products = self.env['product.product']
        if mo.bom_id:
            dip_lines = mo.bom_id.bom_line_ids.filtered(
                lambda l: l.feed_mode == 'batch' or l.mount_side == 'dip'
            )
            allowed_products = dip_lines.mapped('product_id') if dip_lines else mo.bom_id.bom_line_ids.mapped('product_id')
        elif mo.move_raw_ids:
            allowed_products = mo.move_raw_ids.mapped('product_id')

        if allowed_products and lot.product_id not in allowed_products:
            raise UserError(_(
                'Material %(prod)s (lot %(lot)s) is not in the DIP/batch BOM list for MO %(mo)s.',
                prod=lot.product_id.display_name,
                lot=lot.name,
                mo=mo.name,
            ))

        lot._check_msd_ready_for_feed(now=now)

        # Auto-close previous active bag of the same product at this station
        previous_feeds = self.search([
            ('feed_mode', '=', 'batch'),
            ('mo_id', '=', mo.id),
            ('workcenter_id', '=', workcenter.id),
            ('product_id', '=', lot.product_id.id),
            ('is_active', '=', True),
        ])
        if previous_feeds:
            previous_feeds.action_unload(now=now)

        return self.create({
            'feed_mode': 'batch',
            'mo_id': mo.id,
            'workcenter_id': workcenter.id,
            'product_id': lot.product_id.id,
            'lot_id': lot.id,
            'loaded_at': now,
            'is_active': True,
            'operator_id': self.env.user.id,
            'company_id': mo.company_id.id,
        })

    def action_unload(self, now=None):
        """Unload active station feed(s) and close their traceability time window."""
        now = now or fields.Datetime.now()
        active_feeds = self.filtered('is_active')
        if active_feeds:
            feeders = active_feeds.mapped('feeder_id')
            active_feeds.write({
                'is_active': False,
                'unloaded_at': now,
                'unload_operator_id': self.env.user.id,
            })
            if feeders:
                still_active_feeder_ids = set(self.search([
                    ('feeder_id', 'in', feeders.ids),
                    ('is_active', '=', True),
                ]).mapped('feeder_id').ids)
                feeders.filtered(lambda f: f.id not in still_active_feeder_ids)._mark_released()

    @api.model
    def get_feeds_for_unit(self, unit):
        """Return all station feeds whose active window covers this unit's pass logs.

        Stations attributed to a production line (SPI / AOI head & tail scans
        with parallel placement machines in between) are traced at line
        granularity: the unit's pass logs on one line collapse into the window
        ``[min(pass_time), max(pass_time)]`` and every feed active on any
        station of that line (``child_of`` the line) during the window is
        matched. Pass logs on standalone stations keep the exact single-station
        point-in-time match.
        """
        feeds = self.env['mes.station.feed']
        line_groups = {}
        standalone_logs = self.env['mes.pass.log']
        for log in unit.pass_log_ids:
            line = self._get_line_scope_workcenters(log.workcenter_id)
            if line:
                line_groups.setdefault((log.mo_id.id, line.id), self.env['mes.pass.log'])
                line_groups[(log.mo_id.id, line.id)] |= log
            else:
                standalone_logs |= log
        for log in standalone_logs:
            matched = self.search([
                ('mo_id', '=', log.mo_id.id),
                ('workcenter_id', '=', log.workcenter_id.id),
                ('loaded_at', '<=', log.pass_time),
                '|',
                ('unloaded_at', '=', False),
                ('unloaded_at', '>=', log.pass_time),
            ])
            feeds |= matched
        for (mo_id, line_id), logs in line_groups.items():
            t_start = min(logs.mapped('pass_time'))
            t_end = max(logs.mapped('pass_time'))
            matched = self.search([
                ('mo_id', '=', mo_id),
                ('workcenter_id', 'child_of', line_id),
                ('loaded_at', '<=', t_end),
                '|',
                ('unloaded_at', '=', False),
                ('unloaded_at', '>=', t_start),
            ])
            feeds |= matched
        return feeds

    @api.model
    def get_affected_units_by_lot(self, lot, feed_domain=None, pass_time_domain=None):
        """Trace all mes.unit records that passed stations during a specific lot's active feed windows."""
        feeds = self.search([('lot_id', '=', lot.id)] + (feed_domain or []))
        return self._get_units_for_feeds(feeds, pass_time_domain=pass_time_domain)

    @api.model
    def get_affected_units_by_vendor_lot(self, vendor_lot, feed_domain=None, pass_time_domain=None):
        """Dual-dimension recall: find all units affected by any reel/lot sharing a vendor Date Code."""
        if not vendor_lot:
            return self.env['mes.unit']
        feeds = self.search([('vendor_lot', '=', vendor_lot)] + (feed_domain or []))
        return self._get_units_for_feeds(feeds, pass_time_domain=pass_time_domain)

    @api.model
    def _get_units_for_feeds(self, feeds, pass_time_domain=None):
        """Reverse recall of all units that ran while the given feeds were mounted.

        Symmetric to :meth:`get_feeds_for_unit`: for a feed mounted on a station
        attributed to a line, all pass logs of the MO on that line
        (``child_of``) are aggregated per unit into ``[t_start, t_end]`` and every
        unit whose window intersects ``[loaded_at, unloaded_at or +inf]`` is
        recalled. Feeds on standalone stations keep the exact single-station
        point-in-time match.
        """
        units = self.env['mes.unit']
        pass_log_model = self.env['mes.pass.log']
        for feed in feeds:
            line = self._get_line_scope_workcenters(feed.workcenter_id)
            if line:
                domain = [
                    ('mo_id', '=', feed.mo_id.id),
                    ('workcenter_id', 'child_of', line.id),
                ]
                if pass_time_domain:
                    domain += list(pass_time_domain)
                groups = pass_log_model._read_group(
                    domain,
                    groupby=['unit_id'],
                    aggregates=['pass_time:min', 'pass_time:max'],
                )
                for unit, t_start, t_end in groups:
                    intersects = t_end >= feed.loaded_at and (
                        not feed.unloaded_at or t_start <= feed.unloaded_at
                    )
                    if intersects:
                        units |= unit
                continue
            domain = [
                ('mo_id', '=', feed.mo_id.id),
                ('workcenter_id', '=', feed.workcenter_id.id),
                ('pass_time', '>=', feed.loaded_at),
            ]
            if feed.unloaded_at:
                domain.append(('pass_time', '<=', feed.unloaded_at))
            if pass_time_domain:
                domain += list(pass_time_domain)
            logs = pass_log_model.search(domain)
            units |= logs.mapped('unit_id')
        return units

    def action_view_affected_units(self):
        """Reverse traceability: open the units that passed while this feed's lot was on station."""
        self.ensure_one()
        units = self._get_units_for_feeds(self)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Affected Units for Lot %s', self.lot_id.name),
            'res_model': 'mes.unit',
            'view_mode': 'list,form',
            'domain': [('id', 'in', units.ids)],
            'context': {'create': False},
        }

    @api.model
    def action_open_pda_feed(self):
        """Open the unified Shopfloor PDA directly on SMT / DIP Material Load."""
        return {
            'type': 'ir.actions.client',
            'tag': 'mes_core_pda_workbench',
            'name': _('Shopfloor PDA Terminal'),
            'target': 'fullscreen',
            'context': {
                'default_pda_app': 'smt_feed',
            },
        }

    @api.model
    def pda_get_feed_context(self, workcenter_id=False, program_id=False):
        """Return batched MO, station, active SMT program, and active feed data for the PDA."""
        mos = self.env['mrp.production'].search(
            [('state', 'not in', ('done', 'cancel'))],
            order='id desc',
            limit=80,
        )
        wcs = self.env['mrp.workcenter'].search(
            [('wc_type', 'in', ('station', 'line'))],
            order='sequence, id',
        )
        programs = self.env['mes.smt.program'].search(
            [('state', '=', 'active')],
            order='code, id',
        )
        feed_domain = [('is_active', '=', True)]
        if workcenter_id:
            feed_domain.append(('workcenter_id', '=', int(workcenter_id)))
        if program_id:
            feed_domain.append(('program_id', '=', int(program_id)))
        active_feeds = self.search(feed_domain, order='loaded_at desc, id desc', limit=100)

        # Station -> effective current MO: station binding first, falling back
        # to the parent line binding so the PDA pre-selects the running order
        current_mo_by_wc = {}
        for wc in wcs:
            current_mo_by_wc[wc.id] = wc.current_mo_id or self._get_line_scope_workcenters(wc).current_mo_id

        return {
            'mos': [
                {
                    'id': mo.id,
                    'name': mo.name,
                    'origin': mo.origin or '',
                    'product_id': mo.product_id.id,
                    'product_name': mo.product_id.display_name,
                }
                for mo in mos
            ],
            'workcenters': [
                {
                    'id': wc.id,
                    'name': wc.name,
                    'station_code': wc.station_code or '',
                    'parent_id': wc.parent_id.id or 0,
                    'wc_type': wc.wc_type or '',
                    'current_mo_id': current_mo_by_wc[wc.id].id or 0,
                    'smt_feeder_check_mode': wc.smt_feeder_check_mode or 'none',
                }
                for wc in wcs
            ],
            'programs': [
                {
                    'id': p.id,
                    'code': p.code,
                    'name': p.name,
                    'product_id': p.product_id.id,
                    'product_name': p.product_id.display_name,
                    'mount_side': p.mount_side,
                    'workcenter_id': p.workcenter_id.id or 0,
                    'slots': [
                        {
                            'id': s.id,
                            'slot_no': s.slot_no,
                            'product_name': s.product_id.display_name,
                            'product_spec': s.product_id.material_specification or '',
                            'feeder_type': s.feeder_type or '',
                        }
                        for s in p.slot_ids
                    ],
                }
                for p in programs
            ],
            'active_feeds': [
                {
                    'id': f.id,
                    'feed_mode': f.feed_mode,
                    'mo_id': f.mo_id.id,
                    'mo_name': f.mo_id.name,
                    'workcenter_id': f.workcenter_id.id,
                    'workcenter_name': f.workcenter_id.name,
                    'program_id': f.program_id.id or 0,
                    'slot_no': f.slot_no or '',
                    'feeder_code': f.feeder_code or '',
                    'lot_name': f.lot_id.name,
                    'product_name': f.product_id.display_name,
                    'product_spec': f.product_id.material_specification or '',
                    'vendor_lot': f.vendor_lot or '',
                }
                for f in active_feeds
            ],
        }

    @api.model
    def pda_load_feed(self, feed_mode, mo_ref, workcenter_ref, lot_ref, program_ref=False, slot_no=False, feeder_code=False):
        """PDA RPC endpoint for SMT reel or DIP batch loading with full poka-yoke."""
        mo_model = self.env['mrp.production']
        if isinstance(mo_ref, int) and mo_ref > 0:
            mo = mo_model.browse(mo_ref).exists()
        else:
            token = (str(mo_ref or '')).strip()
            mo = mo_model.search(['|', ('name', '=ilike', token), ('origin', '=ilike', token)], limit=1) if token else mo_model.browse()
        if not mo:
            raise UserError(_('Manufacturing Order "%s" not found.', mo_ref))

        wc_model = self.env['mrp.workcenter']
        if isinstance(workcenter_ref, int) and workcenter_ref > 0:
            wc = wc_model.browse(workcenter_ref).exists()
        else:
            token = (str(workcenter_ref or '')).strip()
            wc = wc_model.search(['|', ('station_code', '=ilike', token), ('name', '=ilike', token)], limit=1) if token else wc_model.browse()
        if not wc:
            raise UserError(_('Work Center "%s" not found.', workcenter_ref))

        lot_model = self.env['stock.lot']
        if isinstance(lot_ref, int) and lot_ref > 0:
            lot = lot_model.browse(lot_ref).exists()
        else:
            token = (str(lot_ref or '')).strip()
            lot = lot_model.search([('name', '=ilike', token)], limit=1) if token else lot_model.browse()
        if not lot:
            raise UserError(_('Reel / Lot barcode "%s" not found.', lot_ref))

        if feed_mode == 'reel':
            prog_model = self.env['mes.smt.program']
            if isinstance(program_ref, int) and program_ref > 0:
                program = prog_model.browse(program_ref).exists()
            else:
                token = (str(program_ref or '')).strip()
                program = prog_model.search([('code', '=ilike', token)], limit=1) if token else prog_model.browse()
            if not program:
                raise UserError(_('SMT Program "%s" not found.', program_ref))
            slot_token = (str(slot_no or '')).strip()
            if not slot_token:
                raise UserError(_('Slot number is required for SMT reel loading.'))
            feed = self.action_load_reel(
                mo,
                wc,
                program,
                slot_token,
                lot,
                feeder_code=(str(feeder_code or '')).strip() or False,
            )
        elif feed_mode == 'batch':
            feed = self.action_load_batch(mo, wc, lot)
        else:
            raise UserError(_('Unsupported feed mode "%s".', feed_mode))

        return {
            'id': feed.id,
            'feed_mode': feed.feed_mode,
            'slot_no': feed.slot_no or '',
            'lot_name': feed.lot_id.name,
            'product_name': feed.product_id.display_name,
            'product_spec': feed.product_id.material_specification or '',
            'vendor_lot': feed.vendor_lot or '',
        }

    @api.model
    def pda_unload_feed(self, feed_id):
        """PDA RPC endpoint to unload an active station material feed."""
        feed = self.browse(int(feed_id)).exists()
        if not feed:
            raise UserError(_('Station feed record not found.'))
        lot_name = feed.lot_id.name
        slot_no = feed.slot_no or ''
        feed.action_unload()
        return {
            'id': feed.id,
            'lot_name': lot_name,
            'slot_no': slot_no,
        }


class MesUnitSmtTrace(models.Model):
    _inherit = 'mes.unit'

    def action_view_station_feeds(self):
        """Open all station material feeds whose active window covers this unit's pass logs."""
        self.ensure_one()
        feeds = self.env['mes.station.feed'].get_feeds_for_unit(self)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Station Feeds for %s', self.sn),
            'res_model': 'mes.station.feed',
            'view_mode': 'list,form',
            'domain': [('id', 'in', feeds.ids)],
            'context': {'create': False},
        }
