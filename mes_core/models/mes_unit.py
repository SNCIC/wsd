# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesUnit(models.Model):
    _name = 'mes.unit'
    _description = 'MES Tracked Unit / Container (Panel / PCBA / FG / Lot)'
    _order = 'id desc'
    _check_company_auto = True

    # Above this count, range generation switches from the ORM create() path
    # to the single-statement bulk INSERT (_create_units_by_range). Production
    # orders routinely generate 20k-30k serialized units, which the ORM path
    # cannot do in a reasonable request time.
    BULK_CREATE_THRESHOLD = 2000

    # One physical SN may travel through several manufacturing orders (SMT ->
    # DIP one-code-through): uniqueness is scoped per order, the global sn
    # unique index is dropped in init().
    _sn_mo_uniq = models.UniqueIndex(
        '(sn, mo_id)',
        'The same serial number can only exist once per manufacturing order.',
    )
    # NOTE: partial unique index on external_sn is created in init() (raw SQL with WHERE
    # clause) instead of models.UniqueIndex for Odoo 19 compatibility.
    _qty_positive = models.Constraint(
        'CHECK (qty > 0)',
        'Unit quantity must be greater than zero.',
    )

    sn = fields.Char(string='Internal SN', required=True, copy=False, index=True)
    external_sn = fields.Char(
        string='Nameplate / External SN',
        copy=False,
        index='btree_not_null',
        help='Customer or manufacturer nameplate serial number bound at packing.',
    )
    unit_type = fields.Selection(
        [
            ('panel', 'Panel'),
            ('pcba', 'PCBA'),
            ('fg', 'Finished Goods'),
            ('lot', 'Lot / Flow Card'),
        ],
        string='Unit Type',
        default='pcba',
        required=True,
        index=True,
    )
    qty = fields.Float(string='Quantity', default=1.0, required=True)
    initial_qty = fields.Float(string='Initial Quantity', default=1.0, readonly=True)
    split_from_id = fields.Many2one(
        'mes.unit',
        string='Split From Lot',
        readonly=True,
        index='btree_not_null',
        ondelete='set null',
        check_company=True,
    )
    split_child_ids = fields.One2many('mes.unit', 'split_from_id', string='Split Child Lots')
    parent_id = fields.Many2one(
        'mes.unit',
        string='Parent Panel',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
    )
    child_ids = fields.One2many('mes.unit', 'parent_id', string='Child Boards')
    is_xout = fields.Boolean(
        string='X-Out Bad Board',
        default=False,
        help='Bad sub-board on a panel that is skipped during panel passing.',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        ondelete='restrict',
        check_company=True,
    )
    source_unit_id = fields.Many2one(
        'mes.unit',
        string='Source Unit (Claimed From)',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
        help='Upstream (SMT) unit this unit was dynamically claimed from at this '
             'order\'s first station; the SN continues through both orders.',
    )
    downstream_unit_ids = fields.One2many(
        'mes.unit',
        'source_unit_id',
        string='Downstream Claimed Units',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        index=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    route_id = fields.Many2one(
        'mes.route',
        string='MES Route',
        required=True,
        check_company=True,
    )
    current_node_id = fields.Many2one(
        'mes.route.node',
        string='Current Node',
        index='btree_not_null',
    )
    allowed_next_node_ids = fields.Many2many(
        'mes.route.node',
        'mes_unit_allowed_next_node_rel',
        'unit_id',
        'node_id',
        string='Allowed Next Nodes',
    )
    return_node_id = fields.Many2one(
        'mes.route.node',
        string='Return Test Node',
        help='Node to return to after repair completes.',
    )
    package_id = fields.Many2one(
        'mes.package',
        string='Package / Box',
        index='btree_not_null',
        check_company=True,
    )
    state = fields.Selection(
        [
            ('new', 'New'),
            ('in_progress', 'In Progress'),
            ('ng', 'NG (Blocked)'),
            ('in_repair', 'In Repair'),
            ('hold', 'Quality Hold'),
            ('done', 'Done'),
            ('scrapped', 'Scrapped'),
            ('merged', 'Merged'),
        ],
        string='Status',
        default='new',
        required=True,
        index=True,
    )
    hold_previous_state = fields.Char(
        string='State Before Hold',
        readonly=True,
        copy=False,
    )
    hold_reason = fields.Text(string='Hold Reason', readonly=True, copy=False)
    hold_by_id = fields.Many2one('res.users', string='Held By', readonly=True, copy=False)
    hold_at = fields.Datetime(string='Held At', readonly=True, copy=False)
    release_note = fields.Text(string='Release Note', readonly=True, copy=False)
    released_by_id = fields.Many2one('res.users', string='Released By', readonly=True, copy=False)
    released_at = fields.Datetime(string='Released At', readonly=True, copy=False)
    repair_count = fields.Integer(string='Repair Count', default=0)
    aging_checkin_at = fields.Datetime(string='Aging Check-In Time')
    is_frozen = fields.Boolean(
        string='Frozen',
        default=False,
        help='Frozen units are blocked from passing any station until they are unfrozen.',
    )
    freeze_reason = fields.Char(
        string='Freeze Reason',
        help='Reason recorded when the unit was frozen (quality hold, traceability audit, etc.).',
    )
    synced_to_erp = fields.Boolean(string='Synced to ERP', default=False, index=True)
    erp_lot_id = fields.Many2one(
        'stock.lot',
        string='ERP Lot / Batch',
        copy=False,
        index='btree_not_null',
        readonly=True,
        help='ERP lot this unit was received under when its order was manually '
             'posted to ERP (the SMT batch a DIP order consumes when claiming this unit).',
    )
    pass_log_ids = fields.One2many('mes.pass.log', 'unit_id', string='Pass Logs')
    component_ids = fields.One2many('mes.unit.component', 'parent_unit_id', string='Assembled Components')
    test_record_ids = fields.One2many('mes.test.record', 'unit_id', string='Test Records')
    repair_order_ids = fields.One2many('mes.repair.order', 'unit_id', string='Repair Orders')
    binding_log_ids = fields.One2many(
        'mes.code.binding.log',
        'unit_id',
        string='3-Code Binding Audit Logs',
        readonly=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    _rec_name = 'sn'

    def init(self):
        """Index migration for cross-order SN claiming + external_sn partial index.

        ``DROP INDEX IF EXISTS mes_unit_sn_uniq`` removes the retired global SN
        unique index (the ORM does not drop class-attribute indexes that were
        removed from the model): one physical SN may now exist on several
        manufacturing orders, uniqueness being enforced per (sn, mo_id) by
        ``_sn_mo_uniq``. The partial unique index on external_sn is kept as raw
        SQL (CREATE UNIQUE INDEX ... WHERE ...) for Odoo 19 compatibility; its
        name follows the ORM convention ``{table}_{attribute}`` so databases
        migrated from Odoo 20 keep their existing index untouched.
        """
        self.env.cr.execute("DROP INDEX IF EXISTS mes_unit_sn_uniq")
        self.env.cr.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS mes_unit_external_sn_uniq "
            "ON mes_unit (external_sn) WHERE external_sn IS NOT NULL"
        )

    @api.constrains('parent_id')
    def _check_parent_id(self):
        if self._has_cycle():
            raise ValidationError(_('You cannot create recursive panel hierarchies.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'initial_qty' not in vals or vals['initial_qty'] is False:
                vals['initial_qty'] = vals.get('qty', 1.0)
        return super().create(vals_list)

    def _mes_has_execution_trace(self):
        """True when this unit carries records that must survive order cancellation.

        Any of these means the code left the planning stage: station passes,
        tests, repairs, 3-code bindings, nameplate / packing bindings, ERP
        sync, cross-order claims (as claimed or as source), lot splits, or a
        manual freeze. Units without any trace are pure pre-assigned plan
        data and may be recycled when their order is cancelled.
        """
        self.ensure_one()
        return bool(
            self.pass_log_ids
            or self.test_record_ids
            or self.repair_order_ids
            or self.binding_log_ids
            or self.synced_to_erp
            or self.external_sn
            or self.package_id
            or self.source_unit_id
            or self.downstream_unit_ids
            or self.split_from_id
            or self.split_child_ids
            or self.is_frozen
        )

    @api.model
    def _find_sn_range_conflicts(self, sn_prefix, sn_start, sn_end):
        """Return the existing SNs whose number collides with ``sn_start``..``sn_end``.

        Prefix families (``sn_prefix`` truthy): every SN of the family is
        ``sn_prefix`` immediately followed by digits (the number is glued to the
        prefix with no separator). The family is fetched with an exact
        ``left(sn, N) = prefix`` match -- deliberately NOT a string-range bound:
        under non-C database collations punctuation sorts before digits, so a
        bound like ``sn < prefix || ':'`` silently excludes the whole family.
        Numeric suffixes are then compared against the requested range: this
        flags logical collisions across different paddings (``PREFIX5`` vs
        ``PREFIX00005``), not just exact string duplicates.

        Plain-number families (``sn_prefix`` falsy, complete numeric SNs such as
        ``126120000001``): digit-only SNs are compared numerically, so cross-width
        variants (``42`` vs ``000000000042``) are flagged too.
        """
        self.env['mes.unit'].flush_model(['sn'])
        if not sn_prefix:
            self.env.cr.execute(
                "SELECT sn FROM mes_unit "
                "WHERE sn ~ '^[0-9]+$' AND sn::bigint >= %s AND sn::bigint <= %s",
                (sn_start, sn_end),
            )
            return [sn for (sn,) in self.env.cr.fetchall()]
        self.env.cr.execute(
            "SELECT sn FROM mes_unit WHERE left(sn, %s) = %s",
            (len(sn_prefix), sn_prefix),
        )
        wanted = range(sn_start, sn_end + 1)
        conflicts = []
        for (sn,) in self.env.cr.fetchall():
            suffix = sn[len(sn_prefix):]
            if suffix.isdigit() and int(suffix) in wanted:
                conflicts.append(sn)
        return conflicts

    @api.model
    def _create_units_by_range(self, sn_prefix, sn_start, sn_end, padding, unit_type, mo, start_node_ids):
        """Bulk-create single units covering the explicit SN number range.

        One ``INSERT .. generate_series`` statement for the units plus one
        ``INSERT .. unnest`` for the allowed-node relation: 30k units insert in
        about a second where the ORM path would need minutes.

        With a prefix the SN is ``prefix || zero-padded number``; without one
        (full-SN numbering) it is the zero-padded number itself.

        This deliberately bypasses ``create()``: range generation is pure data
        insertion (``initial_qty`` mirrors the ORM create() override above and
        state/qty defaults are written explicitly). Keep this method in sync
        with ``create()`` if hooks or defaults are ever added. The sn unique
        index still applies, and callers pre-check conflicts through
        ``_find_sn_range_conflicts``.
        """
        cr = self.env.cr
        now = fields.Datetime.now()
        uid = self.env.uid
        sn_expr = "%(prefix)s || lpad(n::text, %(padding)s, '0')" if sn_prefix \
            else "lpad(n::text, %(padding)s, '0')"
        cr.execute(
            f"""
            INSERT INTO mes_unit
                (sn, unit_type, qty, initial_qty, mo_id, product_id, route_id,
                 company_id, state, create_uid, create_date, write_uid, write_date)
            SELECT {sn_expr},
                   %(unit_type)s, 1.0, 1.0, %(mo_id)s, %(product_id)s, %(route_id)s,
                   %(company_id)s, 'new', %(uid)s, %(now)s, %(uid)s, %(now)s
            FROM generate_series(%(start)s, %(end)s) AS n(n)
            RETURNING id
            """,
            {
                'prefix': sn_prefix or '',
                'padding': padding,
                'unit_type': unit_type,
                'mo_id': mo.id,
                'product_id': mo.product_id.id,
                'route_id': mo.mes_route_id.id,
                'company_id': mo.company_id.id,
                'uid': uid,
                'now': now,
                'start': sn_start,
                'end': sn_end,
            },
        )
        ids = [row[0] for row in cr.fetchall()]
        if start_node_ids:
            cr.execute(
                """
                INSERT INTO mes_unit_allowed_next_node_rel (unit_id, node_id)
                SELECT t.unit_id, n.node_id
                FROM unnest(%s::int[]) AS t(unit_id)
                CROSS JOIN unnest(%s::int[]) AS n(node_id)
                """,
                (ids, list(start_node_ids)),
            )
        units = self.browse(ids)
        # raw SQL bypassed the ORM cache; drop it so the next read sees the new
        # units (o2m caches on the MO, counters, ...)
        self.env.invalidate_all()
        return units

    def action_split(self, split_qty, new_sn=False):
        """Split a portion of a lot carrier into a new child lot carrier."""
        self.ensure_one()
        if self.unit_type != 'lot':
            raise UserError(_('Only Lot / Flow Card units can be split (unit %s is %s).', self.sn, self.unit_type))
        if self.state not in ('new', 'in_progress', 'ng', 'in_repair'):
            raise UserError(_('Cannot split lot %(sn)s in state %(state)s.', sn=self.sn, state=self.state))
        split_qty = float(split_qty or 0.0)
        if split_qty <= 1e-9 or split_qty >= self.qty - 1e-9:
            raise UserError(_(
                'Split quantity (%(split)s) must be strictly between 0 and current lot quantity (%(qty)s).',
                split=split_qty,
                qty=self.qty,
            ))

        if not new_sn:
            seq = len(self.split_child_ids) + 1
            while True:
                candidate = f'{self.sn}-S{seq}'
                if not self.sudo().search_count([('sn', '=', candidate)]):
                    new_sn = candidate
                    break
                seq += 1
        else:
            new_sn = new_sn.strip()
            if not new_sn:
                raise UserError(_('Split SN cannot be empty.'))
            if self.sudo().search_count([('sn', '=', new_sn)]):
                raise UserError(_('Serial / Lot number %s already exists.', new_sn))

        self.qty = self.qty - split_qty
        return self.create({
            'sn': new_sn,
            'unit_type': 'lot',
            'qty': split_qty,
            'initial_qty': split_qty,
            'split_from_id': self.id,
            'mo_id': self.mo_id.id,
            'product_id': self.product_id.id,
            'route_id': self.route_id.id,
            'current_node_id': self.current_node_id.id if self.current_node_id else False,
            'allowed_next_node_ids': [fields.Command.set(self.allowed_next_node_ids.ids)],
            'return_node_id': self.return_node_id.id if self.return_node_id else False,
            'aging_checkin_at': self.aging_checkin_at,
            'state': self.state,
            'company_id': self.company_id.id,
        })

    def action_merge(self, other_units):
        """Merge compatible lot carriers into this lot carrier and mark merged lots as 'merged'."""
        self.ensure_one()
        if isinstance(other_units, (list, tuple)):
            other_units = self.browse(other_units)
        if self.unit_type != 'lot':
            raise UserError(_('Only Lot / Flow Card units can be merged (unit %s is %s).', self.sn, self.unit_type))
        if not other_units:
            raise UserError(_('Please select at least one lot to merge into %s.', self.sn))
        if self in other_units:
            raise UserError(_('Cannot merge lot %s into itself.', self.sn))
        if self.state not in ('new', 'in_progress'):
            raise UserError(_('Target lot %(sn)s must be New or In Progress to merge (current: %(state)s).', sn=self.sn, state=self.state))

        self_next_ids = set(self.allowed_next_node_ids.ids)
        for other in other_units:
            if other.unit_type != 'lot':
                raise UserError(_('Cannot merge non-lot unit %s into lot %s.', other.sn, self.sn))
            if other.mo_id != self.mo_id or other.product_id != self.product_id or other.route_id != self.route_id:
                raise UserError(_('Lot %s must share the same MO, product, and route as %s.', other.sn, self.sn))
            if other.state != self.state or other.current_node_id != self.current_node_id:
                raise UserError(_('Lot %s must have the same status and current node as %s.', other.sn, self.sn))
            if set(other.allowed_next_node_ids.ids) != self_next_ids:
                raise UserError(_('Lot %s does not have matching next allowed nodes with %s.', other.sn, self.sn))

        self.qty += sum(other_units.mapped('qty'))
        other_units.write({
            'state': 'merged',
            'allowed_next_node_ids': [fields.Command.clear()],
        })
        return self

    def _resolve_lot_pass_quantities(self, result, qty_good, qty_ng, qty_scrap):
        """Resolve (good, ng, scrap) pass quantities for SN vs Lot carriers."""
        self.ensure_one()
        if self.unit_type != 'lot':
            return (
                1.0 if result == 'pass' else 0.0,
                1.0 if result == 'fail' else 0.0,
                0.0,
            )
        if qty_good is None and qty_ng is None and qty_scrap is None:
            if result == 'pass':
                return self.qty, 0.0, 0.0
            return 0.0, self.qty, 0.0
        good = float(qty_good or 0.0)
        ng = float(qty_ng or 0.0)
        scrap = float(qty_scrap or 0.0)
        if good < 0 or ng < 0 or scrap < 0:
            raise UserError(_('Good, NG, and Scrap quantities cannot be negative.'))
        if abs((good + ng + scrap) - self.qty) > 1e-6:
            raise UserError(_(
                'Good (%(good)s) + NG (%(ng)s) + Scrap (%(scrap)s) must equal lot quantity (%(qty)s).',
                good=good,
                ng=ng,
                scrap=scrap,
                qty=self.qty,
            ))
        return good, ng, scrap

    @api.model
    def _find_unit_by_barcode(self, code, mo=False):
        """Locate a single mes.unit by Internal SN (sn) or External Nameplate SN (external_sn).

        With ``mo`` the lookup is scoped to that manufacturing order's units
        (the same physical SN exists once per order in cross-order claiming).

        Without ``mo`` the lookup stays global for legacy callers: the newest
        in-flight record wins (the DIP unit once claimed, not its done SMT
        ancestor); when every record is terminal (done / scrapped / merged)
        the newest record is returned, so 'already completed' style errors
        still point at a real unit.
        """
        clean = (code or '').strip()
        if not clean:
            return self.env['mes.unit']
        if mo:
            return self.search([
                ('mo_id', '=', mo.id),
                '|', ('sn', '=', clean), ('external_sn', '=', clean),
            ], limit=1)
        unit = self.search([
            ('sn', '=', clean),
            ('state', 'not in', ('done', 'scrapped', 'merged')),
        ], limit=1)
        if not unit:
            unit = self.search([
                ('external_sn', '=', clean),
                ('state', 'not in', ('done', 'scrapped', 'merged')),
            ], limit=1)
        if not unit:
            unit = self.search([('sn', '=', clean)], limit=1)
        if not unit:
            unit = self.search([('external_sn', '=', clean)], limit=1)
        return unit

    def _on_external_sn_unbound(self, old_external_sn, disposition, reason=''):
        """Extension hook invoked after external_sn is unbound from this unit (e.g. SN pool sync)."""
        self.ensure_one()
        return True

    def action_bind_external_sn(self, external_sn, node=False, workcenter=False, reason=False):
        """Single Source of Truth for binding or verifying Internal SN <-> External Nameplate SN.

        - If unit has no external_sn: validates uniqueness & not voided, binds it, and logs audit.
        - If unit already has external_sn:
          * Same code -> verification passes (idempotent, no duplicate overwrite).
          * Different code -> raises UserError (forbids silent overwrite).
        """
        self.ensure_one()
        ext_clean = (external_sn or '').strip()
        if not ext_clean:
            raise UserError(_('External nameplate SN cannot be empty.'))
        if self.state == 'scrapped':
            raise UserError(_('Unit %s is scrapped and cannot be bound to a nameplate SN.', self.sn))
        if self.synced_to_erp:
            raise UserError(_('Unit %s is already synced to ERP and cannot change nameplate binding.', self.sn))

        # Verification mode when already bound
        if self.external_sn:
            if self.external_sn == ext_clean:
                return {'unit_id': self.id, 'sn': self.sn, 'external_sn': self.external_sn, 'verified': True}
            raise UserError(_(
                'Nameplate verification failed for unit %(sn)s: already bound to %(existing)s, '
                'cannot overwrite with %(incoming)s. Use controlled unbind/rebind first.',
                sn=self.sn,
                existing=self.external_sn,
                incoming=ext_clean,
            ))

        # Block any previously voided/destroyed nameplate SN (even if not from SN pool)
        void_log = self.env['mes.code.binding.log'].search([
            ('action', '=', 'unbind_nameplate'),
            ('disposition', '=', 'void'),
            ('old_value', '=', ext_clean),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if void_log:
            raise UserError(_(
                'Nameplate SN %(ext)s has been voided/destroyed and cannot be bound again.',
                ext=ext_clean,
            ))

        # Global uniqueness check
        existing = self.env['mes.unit'].search([
            ('external_sn', '=', ext_clean),
            ('id', '!=', self.id),
        ], limit=1)
        if existing:
            raise UserError(_('Nameplate SN %(ext)s is already bound to %(sn)s.', ext=ext_clean, sn=existing.sn))

        self.write({'external_sn': ext_clean})
        self.env['mes.code.binding.log'].create({
            'action': 'bind_nameplate',
            'unit_id': self.id,
            'package_id': self.package_id.id if self.package_id else False,
            'mo_id': self.mo_id.id,
            'old_value': False,
            'new_value': ext_clean,
            'reason': reason or _('Normal nameplate binding'),
            'node_id': node.id if node else False,
            'workcenter_id': workcenter.id if workcenter else False,
            'company_id': self.company_id.id,
        })
        return {'unit_id': self.id, 'sn': self.sn, 'external_sn': self.external_sn, 'verified': False}

    def action_unbind_external_sn(self, disposition='release', reason='', node=False, workcenter=False):
        """Controlled unbinding of External Nameplate SN with permission, state guards, and audit log."""
        self.ensure_one()
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES Managers / Engineers are allowed to unbind nameplate SNs.'))
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise UserError(_('A reason is required to unbind a nameplate SN.'))
        if disposition not in ('release', 'void'):
            raise UserError(_('Disposition must be either "release" or "void".'))
        if not self.external_sn:
            raise UserError(_('Unit %s has no external nameplate SN bound.', self.sn))
        if self.synced_to_erp:
            raise UserError(_('Unit %s is already synced to ERP and cannot be unbound in MES.', self.sn))
        if self.state == 'scrapped' and disposition == 'release':
            raise UserError(_(
                'Unit %s is scrapped. Its nameplate SN cannot be released for reuse; choose "void" instead.',
                self.sn,
            ))

        old_ext = self.external_sn
        self.write({'external_sn': False})
        self.env['mes.code.binding.log'].create({
            'action': 'unbind_nameplate',
            'unit_id': self.id,
            'package_id': self.package_id.id if self.package_id else False,
            'mo_id': self.mo_id.id,
            'old_value': old_ext,
            'new_value': False,
            'disposition': disposition,
            'reason': reason_clean,
            'node_id': node.id if node else False,
            'workcenter_id': workcenter.id if workcenter else False,
            'company_id': self.company_id.id,
        })
        self._on_external_sn_unbound(old_ext, disposition, reason_clean)
        return {'unit_id': self.id, 'sn': self.sn, 'old_external_sn': old_ext, 'disposition': disposition}

    def action_rebind_external_sn(self, new_external_sn, old_disposition='void', reason='', node=False, workcenter=False):
        """Controlled label replacement: unbind old nameplate SN then bind new nameplate SN."""
        self.ensure_one()
        if self.external_sn:
            self.action_unbind_external_sn(
                disposition=old_disposition,
                reason=reason,
                node=node,
                workcenter=workcenter,
            )
        return self.action_bind_external_sn(
            new_external_sn,
            node=node,
            workcenter=workcenter,
            reason=reason,
        )

    def action_freeze(self, reason=''):
        """Freeze the units so they are blocked from passing any station.

        An explicit ``reason`` (e.g. via RPC or button context) takes precedence;
        otherwise any reason already typed on the record is kept.
        """
        for unit in self:
            if not unit.is_frozen:
                unit.write({
                    'is_frozen': True,
                    'freeze_reason': reason or unit.freeze_reason or False,
                })
        return True

    def action_unfreeze(self):
        """Unfreeze the units and clear the freeze reason."""
        for unit in self:
            if unit.is_frozen:
                unit.write({'is_frozen': False, 'freeze_reason': False})
        return True

    @api.model
    def _claim_unit_for_mo(self, source_unit, target_mo, node):
        """Claim a done upstream (SMT) unit onto ``target_mo`` (DIP first station).

        Creates the target order's own unit carrying the same SN (one code
        through both orders), linked back to the source unit, plus the as-built
        component row keeping the genealogy queryable from the new unit.
        Runs the six cross-order claim guards in order; the first failure
        raises UserError and leaves nothing behind.
        """
        source_unit.ensure_one()
        # 0. structural preconditions of the target order
        if target_mo.state in ('done', 'cancel'):
            raise UserError(_(
                'Manufacturing order %s is closed and cannot claim serial numbers.',
                target_mo.name,
            ))
        if not target_mo.mes_route_id:
            raise UserError(_('Manufacturing order %s has no MES route.', target_mo.name))
        # 1. upstream state: only finished, unfrozen boards may cross orders
        if source_unit.state != 'done':
            raise UserError(_(
                'Serial number %(sn)s has not completed manufacturing order '
                '%(mo)s yet (state: %(state)s) and cannot be claimed by %(target)s.',
                sn=source_unit.sn,
                mo=source_unit.mo_id.name,
                state=source_unit.state,
                target=target_mo.name,
            ))
        if source_unit.is_frozen:
            raise UserError(_(
                'Serial number %(sn)s is frozen and cannot be claimed by %(target)s. '
                'Unfreeze it first. (Freeze reason: %(reason)s)',
                sn=source_unit.sn,
                target=target_mo.name,
                reason=source_unit.freeze_reason or _('N/A'),
            ))
        # 2. one claim per board ( scrapped downstream claims do not count )
        claimed = source_unit.downstream_unit_ids.filtered(lambda u: u.state != 'scrapped')
        if claimed:
            raise UserError(_(
                'Serial number %(sn)s has already been claimed by manufacturing '
                'order %(mo)s and cannot be claimed again by %(target)s.',
                sn=source_unit.sn,
                mo=claimed[0].mo_id.name,
                target=target_mo.name,
            ))
        # 3. optional source-order binding (mes_source_mo_ids)
        if target_mo.mes_source_mo_ids and source_unit.mo_id not in target_mo.mes_source_mo_ids:
            raise UserError(_(
                'Serial number %(sn)s comes from manufacturing order %(source)s, '
                'which is not among the source orders allowed for %(target)s.',
                sn=source_unit.sn,
                source=source_unit.mo_id.name,
                target=target_mo.name,
            ))
        # 4. BOM: the claimed board must be a component of the target order
        if source_unit.product_id not in target_mo.move_raw_ids.mapped('product_id'):
            raise UserError(_(
                'Product %(product)s of serial number %(sn)s is not a component of '
                'manufacturing order %(target)s (BOM mismatch).',
                product=source_unit.product_id.display_name,
                sn=source_unit.sn,
                target=target_mo.name,
            ))
        # 5. optional issued-lot check (multi-lot issuance with per-lot cap)
        if target_mo.mes_check_issued_lot:
            lot = source_unit.erp_lot_id
            if not lot:
                raise UserError(_(
                    'Serial number %(sn)s has no ERP lot yet (its manufacturing '
                    'order is not synced to ERP); lot-checked claiming is '
                    'impossible. Disable "Check Issued Lot on Claim" or sync the '
                    'source order first.',
                    sn=source_unit.sn,
                ))
            lot_qty_map = target_mo._get_mes_issued_lot_qty_map(source_unit.product_id)
            issued_qty = lot_qty_map.get(lot.id, 0.0)
            if issued_qty <= 0.0:
                raise UserError(_(
                    'ERP lot %(lot)s of serial number %(sn)s is not among the lots '
                    'issued to manufacturing order %(target)s.',
                    lot=lot.name,
                    sn=source_unit.sn,
                    target=target_mo.name,
                ))
            claimed_same_lot = self.search_count([
                ('mo_id', '=', target_mo.id),
                ('source_unit_id', '!=', False),
                ('source_unit_id.erp_lot_id', '=', lot.id),
            ])
            if claimed_same_lot + 1e-9 >= issued_qty:
                raise UserError(_(
                    'ERP lot %(lot)s of manufacturing order %(target)s is '
                    'exhausted: %(issued)s issued, %(claimed)s already claimed. '
                    'Serial number %(sn)s cannot be claimed from this lot.',
                    lot=lot.name,
                    target=target_mo.name,
                    issued=issued_qty,
                    claimed=claimed_same_lot,
                    sn=source_unit.sn,
                ))
        # 6. plan cap of the target order. Counted live (search_count), not
        # through the cached mes_unit_count compute: several claims inside
        # one transaction must each see the previous ones.
        unit_count = self.search_count([
            ('mo_id', '=', target_mo.id),
            ('unit_type', '!=', 'panel'),
        ])
        if unit_count >= target_mo.product_qty:
            raise UserError(_(
                'Manufacturing order %(target)s reached its planned quantity '
                '(%(count)s/%(planned)s) and cannot claim serial number %(sn)s.',
                target=target_mo.name,
                count=unit_count,
                planned=target_mo.product_qty,
                sn=source_unit.sn,
            ))
        start_nodes = target_mo.mes_route_id._get_start_nodes()
        new_unit = self.create({
            'sn': source_unit.sn,
            'unit_type': 'pcba',
            'qty': 1.0,
            'initial_qty': 1.0,
            'mo_id': target_mo.id,
            'product_id': target_mo.product_id.id,
            'route_id': target_mo.mes_route_id.id,
            'source_unit_id': source_unit.id,
            'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
            'company_id': target_mo.company_id.id,
        })
        self.env['mes.unit.component'].create({
            'parent_unit_id': new_unit.id,
            'child_unit_id': source_unit.id,
            'product_id': source_unit.product_id.id,
            'lot_id': source_unit.erp_lot_id.id,
        })
        return new_unit

    @api.model
    def _resolve_or_claim_unit_for_mo(self, sn, mo, node):
        """Resolve the unit a scan on the explicitly selected ``mo`` refers to.

        The unit is either already registered on the order (found by SN or
        nameplate SN within the order), dynamically claimed from a done unit of
        a previous (SMT) order, or -- for a source-unbound dynamic order within
        its plan cap -- freshly registered on the order. Pre-assigned orders
        reject every SN they do not own.
        """
        if mo.mes_sn_mode == 'pre_assigned':
            raise UserError(_(
                'Serial number %(sn)s does not belong to manufacturing order '
                '%(mo)s: the order runs with pre-assigned SNs and only accepts '
                'its own units.',
                sn=sn,
                mo=mo.name,
            ))
        if not mo.mes_route_id:
            raise UserError(_('Manufacturing order %s has no MES route.', mo.name))
        start_nodes = mo.mes_route_id._get_start_nodes()
        if node not in start_nodes:
            raise UserError(_(
                'Serial number %(sn)s is not registered on manufacturing order '
                '%(mo)s and node %(node)s is not one of its start nodes '
                '(%(starts)s): claim or register it at a start node first.',
                sn=sn,
                mo=mo.name,
                node=node.name,
                starts=', '.join(start_nodes.mapped('name')) or _('None'),
            ))
        source_unit = self.search([
            ('sn', '=', sn),
            ('mo_id', '!=', mo.id),
            ('state', '=', 'done'),
        ], limit=1)
        if source_unit:
            return self._claim_unit_for_mo(source_unit, mo, node)
        if mo.mes_source_mo_ids:
            raise UserError(_(
                'Source SMT serial number %(sn)s not found: manufacturing order '
                '%(mo)s expects done units from %(sources)s.',
                sn=sn,
                mo=mo.name,
                sources=', '.join(mo.mes_source_mo_ids.mapped('name')),
            ))
        live_foreign = self.search([
            ('sn', '=', sn),
            ('mo_id', '!=', mo.id),
            ('state', 'not in', ('done', 'scrapped', 'merged')),
        ], limit=1)
        if live_foreign:
            raise UserError(_(
                'Serial number %(sn)s is still in progress on manufacturing '
                'order %(mo)s and cannot be registered on %(target)s.',
                sn=sn,
                mo=live_foreign.mo_id.name,
                target=mo.name,
            ))
        # live count: the cached mes_unit_count compute stays stale within a
        # transaction that just registered other SNs
        unit_count = self.search_count([
            ('mo_id', '=', mo.id),
            ('unit_type', '!=', 'panel'),
        ])
        if unit_count >= mo.product_qty:
            raise UserError(_(
                'Manufacturing order %(mo)s reached its planned quantity '
                '(%(count)s/%(planned)s): cannot register new serial number %(sn)s.',
                mo=mo.name,
                count=unit_count,
                planned=mo.product_qty,
                sn=sn,
            ))
        return self.create({
            'sn': sn,
            'unit_type': 'pcba',
            'qty': 1.0,
            'initial_qty': 1.0,
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': mo.mes_route_id.id,
            'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
            'company_id': mo.company_id.id,
        })

    @api.model
    def action_scan_pass(
        self,
        sn,
        node_id,
        workcenter_id,
        result='pass',
        defect_code_id=False,
        aging_action=False,
        test_items=None,
        equipment_code=False,
        channel_no=False,
        note=False,
        qty_good=None,
        qty_ng=None,
        qty_scrap=None,
        mo_id=False,
    ):
        """Main shopfloor RPC entry point for scanning a unit SN, External Nameplate SN, or Lot at a station.

        ``mo_id`` explicitly names the manufacturing order the scan runs on
        (PDA / PC workbench first-priority selector, device API MO number).
        With it the unit is resolved strictly within that order -- found, or
        dynamically claimed / registered at a start node; the station's
        current-MO binding is not consulted. Without it the legacy global
        SN lookup applies.
        """
        if not sn:
            raise UserError(_('Serial number is required.'))
        node = self.env['mes.route.node'].browse(node_id)
        if not node.exists():
            raise UserError(_('Process node not found.'))
        workcenter = self.env['mrp.workcenter'].browse(workcenter_id)
        if not workcenter.exists():
            raise UserError(_('Work center not found.'))
        defect_code = self.env['mes.defect.code'].browse(defect_code_id) if defect_code_id else False
        mo = self.env['mrp.production']
        if mo_id:
            mo = self.env['mrp.production'].browse(mo_id)
            if not mo.exists():
                raise UserError(_('Manufacturing order not found.'))
            unit = self._find_unit_by_barcode(sn, mo=mo)
            if not unit:
                unit = self._resolve_or_claim_unit_for_mo(sn, mo, node)
            pass_result = unit.with_context(mes_explicit_mo=True).action_pass(
                node=node,
                workcenter=workcenter,
                result=result,
                defect_code=defect_code,
                aging_action=aging_action,
                test_items=test_items,
                equipment_code=equipment_code,
                channel_no=channel_no,
                note=note,
                qty_good=qty_good,
                qty_ng=qty_ng,
                qty_scrap=qty_scrap,
            )
            if unit.source_unit_id:
                pass_result['claimed_from_mo'] = unit.source_unit_id.mo_id.name
            return pass_result
        unit = self._find_unit_by_barcode(sn)
        if not unit:
            raise UserError(_('Serial number %s does not exist.', sn))
        return unit.action_pass(
            node=node,
            workcenter=workcenter,
            result=result,
            defect_code=defect_code,
            aging_action=aging_action,
            test_items=test_items,
            equipment_code=equipment_code,
            channel_no=channel_no,
            note=note,
            qty_good=qty_good,
            qty_ng=qty_ng,
            qty_scrap=qty_scrap,
        )

    def action_unclaim_from_mo(self):
        """Manager-only rollback of a mis-scanned cross-order claim.

        Deletes this claimed unit (with its first-station pass log) and thereby
        releases the source unit for a correct claim. Only allowed while the
        unit has not passed beyond the route's first station and has not been
        synced to ERP.
        """
        self.ensure_one()
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES Managers / Engineers are allowed to revoke a claim.'))
        if not self.source_unit_id:
            raise UserError(_('Serial number %s is not a claimed unit.', self.sn))
        if self.synced_to_erp:
            raise UserError(_(
                'Serial number %s is already synced to ERP; its claim can no longer be revoked.',
                self.sn,
            ))
        start_nodes = self.route_id._get_start_nodes() if self.route_id else self.env['mes.route.node']
        beyond = self.pass_log_ids.filtered(lambda log: log.node_id not in start_nodes)
        if beyond:
            raise UserError(_(
                'Serial number %(sn)s already passed beyond the first station(s) '
                'of its route (%(nodes)s); revoking the claim is only allowed '
                'while it passed the first station at most.',
                sn=self.sn,
                nodes=', '.join(beyond.mapped('node_id.name')),
            ))
        self.component_ids.filtered(
            lambda comp: comp.child_unit_id == self.source_unit_id).unlink()
        self.unlink()
        return True

    def _create_ng_repair_order(self, node, defect_code, qty_ng=1.0, repair_mode='single_sn'):
        self.ensure_one()
        return self.env['mes.repair.order'].create({
            'repair_mode': repair_mode,
            'mo_id': self.mo_id.id,
            'product_id': self.product_id.id,
            'unit_id': self.id,
            'trigger_node_id': node.id,
            'return_node_id': node.id,
            'defect_code_id': defect_code.id if defect_code else False,
            'qty_ng': qty_ng,
            'company_id': self.company_id.id,
        })

    @api.model
    def _pass_log_team_vals(self, workcenter):
        """Extra values stamped on the pass log created by ``action_pass``.

        Team-agnostic fallback: mes_core alone has no production teams, the
        hook is overridden by the production team module (on-duty team of the
        work center).
        """
        return {}

    def _count_node_pass_logs(self, node):
        """Number of pass logs this unit already has at ``node`` (first test included)."""
        self.ensure_one()
        return self.env['mes.pass.log'].search_count([
            ('unit_id', '=', self.id),
            ('node_id', '=', node.id),
        ])

    def _admit_same_node_retest(self, node):
        """Admit a same-node retest upload for a single unit whose last action was a PASS
        at this node and that has not been processed downstream yet.

        Requires inline retest enabled at the node (``inline_retest_limit`` > 0) and the
        retest count within the limit: with N existing tests at this node, uploading test
        N+1 is retest number N, admitted while N <= limit (limit = 1 allows one retest on
        top of the first test). Exceeding the limit raises a dedicated error so operators
        can tell an over-retested unit from a route-skip.
        """
        self.ensure_one()
        if self.unit_type in ('panel', 'lot'):
            return False
        if node.inline_retest_limit <= 0 or node != self.current_node_id:
            return False
        done_count = self._count_node_pass_logs(node)
        if done_count > node.inline_retest_limit:
            raise UserError(_(
                'Retest limit reached for SN %(sn)s at %(node)s: %(done)s tests already '
                'recorded, limit is %(limit)s. Pull it back via rework release or send it '
                'to repair.',
                sn=self.sn,
                node=node.name,
                done=done_count,
                limit=node.inline_retest_limit,
            ))
        return True


    def action_pass(
        self,
        node,
        workcenter,
        result='pass',
        defect_code=False,
        aging_action=False,
        test_items=None,
        equipment_code=False,
        channel_no=False,
        note=False,
        qty_good=None,
        qty_ng=None,
        qty_scrap=None,
    ):
        """Execute pass validation engine and state transition for a unit, panel, or lot."""
        self.ensure_one()
        if result not in ('pass', 'fail'):
            raise UserError(_('Invalid pass result: %s', result))

        # 0. Freeze guard: frozen units may not pass any station
        if self.is_frozen:
            raise UserError(_(
                'SN %(sn)s is frozen and cannot pass any station. Unfreeze it first. '
                '(Freeze reason: %(reason)s)',
                sn=self.sn,
                reason=self.freeze_reason or _('N/A'),
            ))

        now = fields.Datetime.now()
        is_panel = self.unit_type == 'panel'
        is_lot = self.unit_type == 'lot'
        is_panel_child = bool(self.env.context.get('mes_in_panel_pass'))
        exec_mode = 'lot_pass' if is_lot else 'sn_pass'
        guard_qty = self.qty if is_lot else 1.0
        workcenter._mes_check_execution_guards(
            mo=self.mo_id,
            node=node,
            qty=guard_qty,
            mode=exec_mode,
            unit=self,
            result=result,
            is_panel=is_panel,
            is_panel_child=is_panel_child,
            now=now,
        )

        # 1. MO binding validation on workcenter. An explicitly selected order
        # (scan carried mo_id: PDA selector / device MO number) overrides the
        # station binding -- DIP stations routinely carry a stale SMT order.
        if (workcenter.current_mo_id and workcenter.current_mo_id != self.mo_id
                and not self.env.context.get('mes_explicit_mo')):
            raise UserError(_(
                'MO mismatch: station %(wc)s is running %(wc_mo)s, but SN %(sn)s belongs to %(unit_mo)s.',
                wc=workcenter.name,
                wc_mo=workcenter.current_mo_id.name,
                sn=self.sn,
                unit_mo=self.mo_id.name,
            ))

        # 2. Anti-bounce / idempotency check (2-second window)
        recent_log = self.env['mes.pass.log'].search([
            ('unit_id', '=', self.id),
            ('node_id', '=', node.id),
            ('workcenter_id', '=', workcenter.id),
            ('result', '=', result),
            ('pass_time', '>=', now - timedelta(seconds=2)),
        ], limit=1)
        if recent_log and not aging_action:
            return {
                'status': 'duplicate',
                'pass_log_id': recent_log.id,
                'unit_id': self.id,
                'sn': self.sn,
                'state': self.state,
                'next_nodes': self.allowed_next_node_ids.mapped('name'),
            }

        # 3. Panel batch pass handling
        if self.unit_type == 'panel':
            active_children = self.child_ids.filtered(
                lambda c: not c.is_xout and c.state != 'scrapped'
            )
            if not active_children:
                raise UserError(_('Panel %s has no active child boards.', self.sn))
            results = []
            for child in active_children:
                results.append(child.with_context(mes_in_panel_pass=True).action_pass(
                    node=node,
                    workcenter=workcenter,
                    result=result,
                    defect_code=defect_code,
                    aging_action=aging_action,
                    test_items=test_items,
                    equipment_code=equipment_code,
                    channel_no=channel_no,
                    note=note,
                ))
            panel_vals = {'current_node_id': node.id}
            if node.is_panel_split:
                panel_vals['state'] = 'done'
                panel_vals['allowed_next_node_ids'] = [fields.Command.clear()]
            else:
                panel_vals['state'] = 'in_progress' if result == 'pass' else 'ng'
            self.write(panel_vals)
            ok_count = float(sum(1 for r in results if r.get('status') == 'ok'))
            workcenter._mes_on_execution_completed(
                mo=self.mo_id,
                node=node,
                qty_good=ok_count if result == 'pass' else 0.0,
                qty_ng=ok_count if result == 'fail' else 0.0,
                qty_scrap=0.0,
                mode='sn_pass',
                unit=self,
                result=result,
                is_panel=True,
                is_panel_child=False,
                now=now,
            )
            return {
                'status': 'ok',
                'unit_id': self.id,
                'sn': self.sn,
                'panel_children_count': len(results),
                'state': self.state,
            }

        # 4. State block check (Hold / NG / In Repair / Scrapped / Done / Merged)
        if self.state == 'hold':
            raise UserError(_(
                'Unit %(sn)s is on Quality Hold and cannot be processed. Reason: %(reason)s',
                sn=self.sn,
                reason=self.hold_reason or _('Unspecified'),
            ))
        if self.state == 'scrapped':
            raise UserError(_('Unit %s is scrapped and cannot be processed.', self.sn))
        if self.state == 'done':
            raise UserError(_('Unit %s is already completed.', self.sn))
        if self.state == 'merged':
            raise UserError(_('Lot %s has already been merged into another lot and cannot be processed.', self.sn))
        if self.state in ('ng', 'in_repair'):
            if node not in self.allowed_next_node_ids:
                raise UserError(_(
                    'Unit %(sn)s is currently %(state)s and blocked from entering %(node)s. '
                    'Send it to %(expected)s.',
                    sn=self.sn,
                    state=self.state,
                    node=node.name,
                    expected=', '.join(self.allowed_next_node_ids.mapped('name')) or _('Repair Station'),
                ))

        # 5. Route sequence check (anti-skip), with same-node retest admission
        retest_admitted = False
        if node not in self.allowed_next_node_ids:
            # Whole-group retest scenario: the unit already PASSed this node and has not
            # been processed downstream; the tester re-uploads an OK for the group.
            retest_admitted = self._admit_same_node_retest(node)
            if not retest_admitted:
                expected_names = ', '.join(self.allowed_next_node_ids.mapped('name')) or _('None')
                raise UserError(_(
                    'Step sequence error for SN %(sn)s: expected [%(expected)s], got [%(actual)s].',
                    sn=self.sn,
                    expected=expected_names,
                    actual=node.name,
                ))

        # 6. Aging check-in / check-out dwell time guard
        if node.min_stay_minutes > 0:
            if aging_action == 'check_in':
                self.write({'aging_checkin_at': now, 'state': 'in_progress'})
                return {
                    'status': 'checked_in',
                    'unit_id': self.id,
                    'sn': self.sn,
                    'aging_checkin_at': fields.Datetime.to_string(now),
                    'min_stay_minutes': node.min_stay_minutes,
                }
            if not self.aging_checkin_at:
                raise UserError(_(
                    'Unit %(sn)s has not checked into %(node)s yet (minimum stay %(mins)s min).',
                    sn=self.sn,
                    node=node.name,
                    mins=node.min_stay_minutes,
                ))
            elapsed_min = (now - self.aging_checkin_at).total_seconds() / 60.0
            if elapsed_min < node.min_stay_minutes:
                raise UserError(_(
                    'Aging time insufficient for SN %(sn)s: %(elapsed).1f min elapsed, '
                    'minimum %(required)s min required.',
                    sn=self.sn,
                    elapsed=elapsed_min,
                    required=node.min_stay_minutes,
                ))

        # 7. Resolve quantities & detect whether this pass is a rework re-test at this node
        pass_good, pass_ng, pass_scrap = self._resolve_lot_pass_quantities(result, qty_good, qty_ng, qty_scrap)
        effective_result = 'pass' if pass_good > 0 else 'fail'
        is_rework = bool(self.env['mes.pass.log'].search_count([
            ('unit_id', '=', self.id),
            ('node_id', '=', node.id),
        ])) or (self.repair_count > 0 and self.return_node_id == node)
        # Confirmation retest: admitted past the anti-skip guard because the unit already
        # PASSed this node (whole-group retest until all units pass). Traceability-only:
        # excluded from work report aggregation and piece-rate pay. A retest FAIL is a real
        # defect and stays unflagged so it flows into the classic NG path.
        is_retest = retest_admitted and effective_result == 'pass'

        # 8. Mixed-route upstream batch waterline check
        if pass_good > 0:
            node._check_upstream_batch_gates(
                self.mo_id,
                incoming_qty=pass_good,
                unit=self,
                is_rework=is_rework,
            )

        # 9. Append-only pass log
        pass_log = self.env['mes.pass.log'].create({
            'unit_id': self.id,
            'mo_id': self.mo_id.id,
            'node_id': node.id,
            'workcenter_id': workcenter.id,
            **self._pass_log_team_vals(workcenter),
            'result': effective_result,
            'qty_good': pass_good,
            'qty_ng': pass_ng,
            'qty_scrap': pass_scrap,
            'is_rework': is_rework,
            'is_retest': is_retest,
            'operator_id': self.env.user.id,
            'pass_time': now,
            'note': note or False,
            'company_id': self.company_id.id,
        })

        # 10. Optional structured test record
        test_record = False
        if test_items is not None or equipment_code or channel_no:
            test_record = self.env['mes.test.record'].create_from_pass(
                pass_log=pass_log,
                items=test_items or [],
                equipment_code=equipment_code,
                channel_no=channel_no,
            )

        # 11. Compute state transition, partial NG/scrap split (for lots), and next allowed nodes
        repair_order = False
        ng_lot = self.env['mes.unit']
        scrap_lot = self.env['mes.unit']
        update_vals = {
            'current_node_id': node.id,
            'aging_checkin_at': False,
        }
        if not is_lot:
            if effective_result == 'pass':
                next_nodes = node._resolve_next_sn_nodes(condition='pass', unit=self)
                if self.return_node_id == node:
                    update_vals['return_node_id'] = False
                if next_nodes:
                    update_vals['state'] = 'in_progress'
                    update_vals['allowed_next_node_ids'] = [fields.Command.set(next_nodes.ids)]
                else:
                    update_vals['state'] = 'done'
                    update_vals['allowed_next_node_ids'] = [fields.Command.clear()]
            else:
                # Check if inline retest is allowed at this node (misjudged FAIL can re-scan
                # PASS here, PASS confirmation retests share the same limit counter). The
                # count below includes the FAIL log just written in step 9, so this upload
                # is retest number (count - 1): admitted while count <= limit + 1.
                fail_nodes = node._resolve_next_sn_nodes(condition='fail', unit=self)
                inline_retest_ok = False
                if node.inline_retest_limit > 0:
                    if self._count_node_pass_logs(node) <= node.inline_retest_limit + 1:
                        inline_retest_ok = True

                if inline_retest_ok:
                    # Stay in_progress and allow re-scanning at the same node (and optional fail branch nodes)
                    update_vals['state'] = 'in_progress'
                    update_vals['return_node_id'] = node.id
                    allowed_ids = list(dict.fromkeys([node.id] + fail_nodes.ids))
                    update_vals['allowed_next_node_ids'] = [fields.Command.set(allowed_ids)]
                else:
                    # FAIL -> block unit, record return_node_id, route to fail branch / repair
                    update_vals['state'] = 'ng'
                    update_vals['return_node_id'] = node.id
                    update_vals['allowed_next_node_ids'] = [fields.Command.set(fail_nodes.ids)]
                    if not fail_nodes or any(n.node_type == 'repair' for n in fail_nodes):
                        repair_order = self._create_ng_repair_order(node, defect_code, qty_ng=1.0, repair_mode='single_sn')
        else:
            if pass_good > 0:
                if pass_ng > 0:
                    ng_lot = self.action_split(pass_ng)
                    ng_fail_nodes = node._resolve_next_sn_nodes(condition='fail', unit=ng_lot)
                    ng_lot.write({
                        'state': 'ng',
                        'current_node_id': node.id,
                        'return_node_id': node.id,
                        'aging_checkin_at': False,
                        'allowed_next_node_ids': [fields.Command.set(ng_fail_nodes.ids)],
                    })
                    if not ng_fail_nodes or any(n.node_type == 'repair' for n in ng_fail_nodes):
                        repair_order = ng_lot._create_ng_repair_order(node, defect_code, qty_ng=pass_ng, repair_mode='batch')
                if pass_scrap > 0:
                    scrap_lot = self.action_split(pass_scrap)
                    scrap_lot.write({
                        'state': 'scrapped',
                        'current_node_id': node.id,
                        'aging_checkin_at': False,
                        'allowed_next_node_ids': [fields.Command.clear()],
                    })
                next_nodes = node._resolve_next_sn_nodes(condition='pass', unit=self)
                if self.return_node_id == node:
                    update_vals['return_node_id'] = False
                if next_nodes:
                    update_vals['state'] = 'in_progress'
                    update_vals['allowed_next_node_ids'] = [fields.Command.set(next_nodes.ids)]
                else:
                    update_vals['state'] = 'done'
                    update_vals['allowed_next_node_ids'] = [fields.Command.clear()]
            elif pass_ng > 0:
                if pass_scrap > 0:
                    scrap_lot = self.action_split(pass_scrap)
                    scrap_lot.write({
                        'state': 'scrapped',
                        'current_node_id': node.id,
                        'aging_checkin_at': False,
                        'allowed_next_node_ids': [fields.Command.clear()],
                    })
                update_vals['state'] = 'ng'
                update_vals['return_node_id'] = node.id
                fail_nodes = node._resolve_next_sn_nodes(condition='fail', unit=self)
                update_vals['allowed_next_node_ids'] = [fields.Command.set(fail_nodes.ids)]
                if not fail_nodes or any(n.node_type == 'repair' for n in fail_nodes):
                    repair_order = self._create_ng_repair_order(node, defect_code, qty_ng=pass_ng, repair_mode='batch')
            else:
                # Entire lot scrapped (pass_good == 0, pass_ng == 0, pass_scrap > 0)
                update_vals['state'] = 'scrapped'
                update_vals['allowed_next_node_ids'] = [fields.Command.clear()]

        self.write(update_vals)
        workcenter._mes_on_execution_completed(
            mo=self.mo_id,
            node=node,
            qty_good=pass_good,
            qty_ng=pass_ng,
            qty_scrap=pass_scrap,
            mode=exec_mode,
            unit=self,
            result=effective_result,
            is_panel=False,
            is_panel_child=is_panel_child,
            now=now,
        )
        return {
            'status': 'ok',
            'pass_log_id': pass_log.id,
            'test_record_id': test_record.id if test_record else False,
            'repair_order_id': repair_order.id if repair_order else False,
            'unit_id': self.id,
            'sn': self.sn,
            'qty': self.qty,
            'ng_split_sn': ng_lot.sn if ng_lot else False,
            'scrap_split_sn': scrap_lot.sn if scrap_lot else False,
            'state': self.state,
            'is_rework': is_rework,
            'is_retest': is_retest,
            'next_nodes': self.allowed_next_node_ids.mapped('name'),
        }

    def action_bind_component(self, product_id, child_unit_id=False, lot_id=False, component_sn=False):
        """Bind a key component (PCBA unit, lot, or external component SN) to this unit."""
        self.ensure_one()
        return self.env['mes.unit.component'].create({
            'parent_unit_id': self.id,
            'product_id': product_id,
            'child_unit_id': child_unit_id,
            'lot_id': lot_id,
            'component_sn': component_sn,
            'operator_id': self.env.user.id,
            'assembled_at': fields.Datetime.now(),
        })

    def action_quality_hold(self, reason):
        """Place one or more units on Quality Hold (freeze) to block further pass/packing."""
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise UserError(_('A hold reason is required to place units on Quality Hold.'))
        now = fields.Datetime.now()
        affected = self.env['mes.unit']
        for unit in self:
            if unit.state in ('scrapped', 'merged'):
                raise UserError(_(
                    'Unit %(sn)s is %(state)s and cannot be placed on Quality Hold.',
                    sn=unit.sn,
                    state=unit.state,
                ))
            if unit.state == 'hold':
                continue
            unit.write({
                'hold_previous_state': unit.state,
                'state': 'hold',
                'hold_reason': reason_clean,
                'hold_by_id': self.env.user.id,
                'hold_at': now,
            })
            affected |= unit
            if unit.unit_type == 'panel' and unit.child_ids:
                eligible_children = unit.child_ids.filtered(
                    lambda c: not c.is_xout and c.state not in ('hold', 'scrapped', 'merged')
                )
                if eligible_children:
                    affected |= eligible_children.action_quality_hold(reason_clean)
        return affected

    def action_quality_release(self, release_note):
        """Release one or more held units back to their pre-hold state."""
        note_clean = (release_note or '').strip()
        if not note_clean:
            raise UserError(_('A release note is required to release units from Quality Hold.'))
        now = fields.Datetime.now()
        affected = self.env['mes.unit']
        for unit in self:
            if unit.state != 'hold':
                continue
            restored_state = unit.hold_previous_state or 'in_progress'
            unit.write({
                'state': restored_state,
                'release_note': note_clean,
                'released_by_id': self.env.user.id,
                'released_at': now,
            })
            affected |= unit
            if unit.unit_type == 'panel' and unit.child_ids:
                held_children = unit.child_ids.filtered(lambda c: c.state == 'hold')
                if held_children:
                    affected |= held_children.action_quality_release(note_clean)
        return affected

    def action_open_hold_wizard(self):
        self.ensure_one()
        return {
            'name': _('Quality Hold'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.unit.hold.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_action_type': 'hold',
                'default_unit_ids': [fields.Command.set([self.id])],
            },
        }

    def action_open_release_wizard(self):
        self.ensure_one()
        return {
            'name': _('Release Quality Hold'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.unit.hold.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_action_type': 'release',
                'default_unit_ids': [fields.Command.set([self.id])],
            },
        }


class MesUnitComponent(models.Model):
    _name = 'mes.unit.component'
    _description = 'MES Unit As-Built Component'
    _order = 'assembled_at desc, id desc'

    parent_unit_id = fields.Many2one(
        'mes.unit',
        string='Parent Unit',
        required=True,
        ondelete='cascade',
        index=True,
    )
    product_id = fields.Many2one('product.product', string='Component Product', required=True)
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    child_unit_id = fields.Many2one('mes.unit', string='Child Unit (PCBA)', index='btree_not_null')
    lot_id = fields.Many2one('stock.lot', string='Component Lot / Reel', index='btree_not_null')
    component_sn = fields.Char(string='Component SN / IMEI / MAC', index='btree_not_null')
    assembled_at = fields.Datetime(string='Assembled At', default=fields.Datetime.now, required=True)
    operator_id = fields.Many2one('res.users', string='Operator', default=lambda self: self.env.user)


class MesPassLog(models.Model):
    _name = 'mes.pass.log'
    _description = 'MES Station Pass Log (Append-Only)'
    _order = 'pass_time desc, id desc'
    _check_company_auto = True

    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit',
        required=True,
        index=True,
        ondelete='cascade',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        ondelete='restrict',
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        index=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        required=True,
        index=True,
    )
    result = fields.Selection(
        [
            ('pass', 'PASS'),
            ('fail', 'FAIL / NG'),
        ],
        string='Result',
        required=True,
        index=True,
    )
    qty_good = fields.Float(string='Good Qty', default=1.0)
    qty_ng = fields.Float(string='NG Qty', default=0.0)
    qty_scrap = fields.Float(string='Scrap Qty', default=0.0)
    reported = fields.Boolean(string='Reported to Work Report', default=False, index=True)
    work_report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        readonly=True,
        index='btree_not_null',
        check_company=True,
    )
    is_rework = fields.Boolean(string='Is Rework Pass', default=False, index=True)
    is_retest = fields.Boolean(
        string='Is Confirmation Retest',
        default=False,
        index=True,
        help='Same-node re-test uploaded after a PASS (whole-group retest until every unit '
             'passes). Traceability-only: excluded from work report aggregation, so it never '
             'counts toward MO output or piece-rate pay.',
    )
    operator_id = fields.Many2one('res.users', string='Operator', default=lambda self: self.env.user)
    pass_time = fields.Datetime(string='Pass Time', default=fields.Datetime.now, required=True, index=True)
    note = fields.Char(string='Note')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('unit_id.sn', 'node_id.name', 'pass_time')
    def _compute_display_name(self):
        for log in self:
            pass_time = fields.Datetime.context_timestamp(log, log.pass_time) if log.pass_time else False
            log.display_name = ' @ '.join(filter(None, [
                log.unit_id.sn,
                log.node_id.name,
                pass_time.strftime('%Y-%m-%d %H:%M') if pass_time else '',
            ]))
