# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesPackage(models.Model):
    _name = 'mes.package'
    _description = 'MES Package (Box / Pallet)'
    _order = 'id desc'
    _check_company_auto = True

    _code_uniq = models.UniqueIndex('(code)')
    _capacity_positive = models.Constraint(
        'CHECK (capacity > 0)',
        'Package capacity must be strictly positive.',
    )

    code = fields.Char(
        string='Package Code',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    package_type = fields.Selection(
        [
            ('box', 'Carton / Box'),
            ('pallet', 'Pallet'),
        ],
        string='Package Type',
        default='box',
        required=True,
    )
    parent_id = fields.Many2one(
        'mes.package',
        string='Parent Pallet',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
    )
    child_ids = fields.One2many('mes.package', 'parent_id', string='Child Packages')
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    capacity = fields.Integer(string='Capacity', default=10, required=True)
    unit_ids = fields.One2many('mes.unit', 'package_id', string='Packed Units')
    packed_qty = fields.Integer(
        string='Packed Qty',
        compute='_compute_packed_qty',
        store=True,
        recursive=True,
    )
    state = fields.Selection(
        [
            ('open', 'Open'),
            ('sealed', 'Sealed'),
        ],
        string='Status',
        default='open',
        required=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    binding_log_ids = fields.One2many(
        'mes.code.binding.log',
        'package_id',
        string='3-Code Binding Audit Logs',
        readonly=True,
    )
    stock_package_id = fields.Many2one(
        'stock.package',
        string='ERP Stock Package',
        readonly=True,
        copy=False,
        index='btree_not_null',
        check_company=True,
    )
    synced_to_erp = fields.Boolean(
        string='Synced to ERP',
        default=False,
        readonly=True,
        copy=False,
        index=True,
    )
    sync_batch_id = fields.Many2one(
        'mes.erp.sync.batch',
        string='ERP Sync Batch',
        readonly=True,
        copy=False,
        index='btree_not_null',
    )

    _rec_name = 'code'

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == _('New'):
                vals['code'] = self.env['ir.sequence'].next_by_code('mes.package') or _('New')
        return super().create(vals_list)

    @api.depends('unit_ids', 'child_ids.packed_qty', 'package_type')
    def _compute_packed_qty(self):
        for pkg in self:
            if pkg.package_type == 'pallet':
                pkg.packed_qty = sum(pkg.child_ids.mapped('packed_qty')) + len(pkg.unit_ids)
            else:
                pkg.packed_qty = len(pkg.unit_ids)

    @api.constrains('parent_id')
    def _check_parent_id(self):
        if self._has_cycle():
            raise ValidationError(_('You cannot create recursive package hierarchies.'))

    def action_seal(self):
        self.write({'state': 'sealed'})

    def action_reopen(self, reason=False):
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES Managers / Engineers are allowed to reopen a sealed package.'))
        for pkg in self:
            if pkg.parent_id and pkg.parent_id.state == 'sealed':
                raise UserError(_(
                    'Package %(box)s belongs to sealed pallet %(pallet)s. Reopen the parent pallet first.',
                    box=pkg.code,
                    pallet=pkg.parent_id.code,
                ))
        self.write({'state': 'open'})
        for pkg in self:
            self.env['mes.code.binding.log'].create({
                'action': 'reopen_package',
                'package_id': pkg.id,
                'mo_id': pkg.mo_id.id if pkg.mo_id else False,
                'old_value': 'sealed',
                'new_value': 'open',
                'reason': (reason or '').strip() or _('Controlled package reopen'),
                'company_id': pkg.company_id.id,
            })

    def action_bind_unit(self, unit, external_sn=False):
        """3-code binding: Internal SN <-> Nameplate External SN <-> Box Code.

        - If unit already bound external_sn upstream and external_sn is omitted -> keeps existing external_sn.
        - If external_sn is provided -> delegates to unit.action_bind_external_sn (verifies match, forbids overwrite).
        """
        self.ensure_one()
        if self.state == 'sealed':
            raise UserError(_('Package %s is already sealed.', self.code))
        if unit.state in ('ng', 'in_repair', 'hold', 'scrapped'):
            raise UserError(_('Unit %(sn)s is in state %(state)s and cannot be packed.', sn=unit.sn, state=unit.state))
        if unit.package_id and unit.package_id != self:
            raise UserError(_('Unit %(sn)s is already packed in %(box)s.', sn=unit.sn, box=unit.package_id.code))
        if self.product_id and unit.product_id != self.product_id:
            raise UserError(_(
                'Mixed product prevented: box %(box)s is for %(box_prod)s, but SN %(sn)s is %(unit_prod)s.',
                box=self.code,
                box_prod=self.product_id.display_name,
                sn=unit.sn,
                unit_prod=unit.product_id.display_name,
            ))
        if self.mo_id and unit.mo_id != self.mo_id:
            raise UserError(_(
                'Mixed MO prevented: box %(box)s is for %(box_mo)s, but SN %(sn)s belongs to %(unit_mo)s.',
                box=self.code,
                box_mo=self.mo_id.name,
                sn=unit.sn,
                unit_mo=unit.mo_id.name,
            ))
        if self.packed_qty >= self.capacity:
            raise UserError(_('Package %(box)s has reached capacity %(cap)s.', box=self.code, cap=self.capacity))

        if external_sn:
            unit.action_bind_external_sn(external_sn)

        if unit.package_id != self:
            unit.write({'package_id': self.id})
            self.env['mes.code.binding.log'].create({
                'action': 'bind_package',
                'unit_id': unit.id,
                'package_id': self.id,
                'mo_id': unit.mo_id.id,
                'old_value': False,
                'new_value': self.code,
                'reason': _('Normal box packing'),
                'company_id': self.company_id.id,
            })

        if self.packed_qty >= self.capacity:
            self.action_seal()
        return {
            'package_id': self.id,
            'package_code': self.code,
            'packed_qty': self.packed_qty,
            'capacity': self.capacity,
            'state': self.state,
            'unit_sn': unit.sn,
            'external_sn': unit.external_sn,
        }

    def action_unbind_unit(self, unit, reason=''):
        """Controlled unpacking: removes unit from box WITHOUT clearing unit.external_sn."""
        self.ensure_one()
        unit.ensure_one()
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES Managers / Engineers are allowed to unpack units from a box.'))
        reason_clean = (reason or '').strip()
        if not reason_clean:
            raise UserError(_('A reason is required to unpack a unit from a box.'))
        if self.state == 'sealed':
            raise UserError(_('Package %s is sealed. Reopen the package before unpacking units.', self.code))
        if self.parent_id and self.parent_id.state == 'sealed':
            raise UserError(_(
                'Package %(box)s belongs to sealed pallet %(pallet)s. Reopen the pallet first.',
                box=self.code,
                pallet=self.parent_id.code,
            ))
        if unit.package_id != self:
            raise UserError(_('Unit %(sn)s is not packed in %(box)s.', sn=unit.sn, box=self.code))
        if unit.synced_to_erp:
            raise UserError(_('Unit %s is already synced to ERP and cannot be unpacked in MES.', unit.sn))

        unit.write({'package_id': False})
        self.env['mes.code.binding.log'].create({
            'action': 'unbind_package',
            'unit_id': unit.id,
            'package_id': self.id,
            'mo_id': unit.mo_id.id,
            'old_value': self.code,
            'new_value': False,
            'reason': reason_clean,
            'company_id': self.company_id.id,
        })
        return {
            'package_id': self.id,
            'package_code': self.code,
            'packed_qty': self.packed_qty,
            'unit_sn': unit.sn,
            'external_sn': unit.external_sn,
        }

    def _get_all_units(self):
        """Recursively collect all MES units inside this package (box or pallet)."""
        self.ensure_one()
        units = self.unit_ids
        for child in self.child_ids:
            units |= child._get_all_units()
        return units

    def _get_or_create_stock_package(self):
        """Find or create the corresponding Odoo stock.package for this MES package."""
        self.ensure_one()
        if self.stock_package_id:
            return self.stock_package_id
        StockPackage = self.env['stock.package']
        stock_pkg = StockPackage.search([
            ('name', '=', self.code),
            ('company_id', 'in', [self.company_id.id, False]),
        ], limit=1)
        if not stock_pkg:
            stock_pkg = StockPackage.create({
                'name': self.code,
                'company_id': self.company_id.id,
            })
        self.write({'stock_package_id': stock_pkg.id})
        return stock_pkg

    def action_pallet_receive_to_erp(self, auto_validate_store=False):
        """Receive a pallet (or box) into ERP by expanding all units and posting their nameplate SNs as stock.lot (qty=1)."""
        self.ensure_one()
        if self.synced_to_erp:
            raise UserError(_('Package %s has already been received to ERP.', self.code))
        units = self._get_all_units()
        if not units:
            raise UserError(_('Package %s contains no units to receive.', self.code))

        non_done = units.filtered(lambda u: u.state != 'done')
        if non_done:
            raise UserError(_(
                'Cannot receive package %(pkg)s: units %(sns)s are not in Done state.',
                pkg=self.code,
                sns=', '.join(non_done.mapped('sn')[:10]),
            ))

        missing_nameplate = units.filtered(lambda u: not (u.external_sn or '').strip())
        if missing_nameplate:
            raise UserError(_(
                'Cannot receive package %(pkg)s: units %(sns)s are missing a bound nameplate SN (external_sn).',
                pkg=self.code,
                sns=', '.join(missing_nameplate.mapped('sn')[:10]),
            ))

        mos = units.mapped('mo_id')
        if len(mos) != 1:
            raise UserError(_(
                'Package %(pkg)s must belong to a single Manufacturing Order (found: %(mos)s).',
                pkg=self.code,
                mos=', '.join(mos.mapped('name')) or _('None'),
            ))
        mo = mos[0]
        if self.mo_id and self.mo_id != mo:
            raise UserError(_(
                'Package %(pkg)s is assigned to %(pkg_mo)s, but its units belong to %(unit_mo)s.',
                pkg=self.code,
                pkg_mo=self.mo_id.name,
                unit_mo=mo.name,
            ))

        # Check Odoo live internal inventory for duplicate nameplate SNs (allows rework secondary receipt when qty == 0)
        StockLot = self.env['stock.lot']
        StockQuant = self.env['stock.quant']
        for unit in units:
            existing_lot = StockLot.search([
                ('name', '=', unit.external_sn),
                ('product_id', '=', unit.product_id.id),
                ('company_id', '=', mo.company_id.id),
            ], limit=1)
            if existing_lot:
                quants = StockQuant.search([
                    ('lot_id', '=', existing_lot.id),
                    ('location_id.usage', '=', 'internal'),
                ])
                if sum(quants.mapped('quantity')) > 0:
                    raise UserError(_(
                        'Nameplate SN %(ext)s (unit %(sn)s) already has on-hand inventory in ERP. '
                        'It must be issued/consumed for rework before it can be received again.',
                        ext=unit.external_sn,
                        sn=unit.sn,
                    ))

        sync_batch = self.env['mes.erp.sync.batch'].create({
            'mo_id': mo.id,
            'package_id': self.id,
            'sync_mode': 'complete_mo',
            'auto_validate_store': bool(auto_validate_store),
            'qty_done': sum(u.qty or 1.0 for u in units),
            'company_id': mo.company_id.id,
        })
        units.write({'sync_batch_id': sync_batch.id})
        sync_batch.action_sync_to_erp()

        all_pkgs = self | self.child_ids
        all_pkgs.write({
            'synced_to_erp': True,
            'sync_batch_id': sync_batch.id,
        })
        self._get_or_create_stock_package()

        pending_store = mo._get_mes_pending_store_pickings()
        return {
            'package_id': self.id,
            'package_code': self.code,
            'mo_id': mo.id,
            'mo_name': mo.name,
            'sync_batch_id': sync_batch.id,
            'lot_names': units.mapped('external_sn'),
            'unit_count': len(units),
            'pending_store_picking_ids': pending_store.ids,
            'store_validated': not bool(pending_store),
        }

    def action_confirm_store_picking(self):
        """Confirm pending 3-step Store Finished Product picking(s) associated with this pallet's MO."""
        self.ensure_one()
        mo = self.mo_id or (self._get_all_units()[:1].mo_id)
        if not mo:
            raise UserError(_('Package %s is not linked to a Manufacturing Order.', self.code))
        pickings = mo._get_mes_pending_store_pickings()
        if not pickings:
            raise UserError(_('No pending 3-step Store Finished Product picking found for MO %s.', mo.name))
        for picking in pickings:
            for move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                move.picked = True
            picking.button_validate()
        return {
            'package_code': self.code,
            'mo_name': mo.name,
            'validated_picking_ids': pickings.ids,
            'validated_picking_names': pickings.mapped('name'),
        }

    @api.model
    def action_scan_pallet_receive(self, pallet_code, auto_validate_store=False):
        """PDA RPC entry point: scan a pallet code to receive all bound nameplate SNs into ERP."""
        code = (pallet_code or '').strip()
        if not code:
            raise UserError(_('Pallet code is required.'))
        pkg = self.search([('code', '=', code)], limit=1)
        if not pkg:
            raise UserError(_('Package / Pallet %s does not exist.', code))
        return pkg.action_pallet_receive_to_erp(auto_validate_store=auto_validate_store)
