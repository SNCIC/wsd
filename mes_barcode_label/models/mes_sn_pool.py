# Part of Odoo. See LICENSE file for full copyright and licensing details.

import csv
import io

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesSnPool(models.Model):
    _name = 'mes.sn.pool'
    _description = 'MES External Nameplate / SN Pool'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'
    _check_company_auto = True

    _code_company_uniq = models.UniqueIndex('(code, company_id)')
    _low_watermark_non_negative = models.Constraint(
        'CHECK (low_watermark >= 0)',
        'Low watermark threshold cannot be negative.',
    )

    name = fields.Char(string='Pool Name', required=True, tracking=True)
    code = fields.Char(string='Pool Code', required=True, copy=False, index=True)
    active = fields.Boolean(default=True)
    pool_type = fields.Selection(
        [
            ('nameplate', 'External Nameplate SN'),
            ('sn', 'Internal SN'),
            ('imei', 'IMEI / Telecom ID'),
            ('mac', 'MAC Address'),
            ('box', 'Box / Carton Code'),
            ('other', 'Other'),
        ],
        string='Pool Type',
        default='nameplate',
        required=True,
        index=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer / Issuer',
        index='btree_not_null',
        tracking=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        index='btree_not_null',
        check_company=True,
        tracking=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    barcode_rule_id = fields.Many2one(
        'mes.barcode.rule',
        string='Barcode Rule',
        check_company=True,
    )
    low_watermark = fields.Integer(
        string='Low Watermark Alert',
        default=10,
        required=True,
        help='Trigger a low-stock alert when available SN count falls to or below this threshold.',
    )
    is_low_watermark = fields.Boolean(
        string='Low Watermark Reached',
        compute='_compute_pool_counts',
        store=True,
        index=True,
    )
    line_ids = fields.One2many('mes.sn.pool.line', 'pool_id', string='SN Pool Entries')
    total_count = fields.Integer(string='Total SNs', compute='_compute_pool_counts', store=True)
    available_count = fields.Integer(string='Available', compute='_compute_pool_counts', store=True)
    assigned_count = fields.Integer(string='Assigned', compute='_compute_pool_counts', store=True)
    bound_count = fields.Integer(string='Bound', compute='_compute_pool_counts', store=True)
    void_count = fields.Integer(string='Void', compute='_compute_pool_counts', store=True)
    import_text = fields.Text(
        string='Quick Import SNs',
        help='Paste serial numbers separated by newlines or commas, then click Import SNs.',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends('line_ids.state', 'low_watermark')
    def _compute_pool_counts(self):
        grouped = self.env['mes.sn.pool.line']._read_group(
            domain=[('pool_id', 'in', self.ids)],
            groupby=['pool_id', 'state'],
            aggregates=['__count'],
        )
        counts_by_pool = {pool.id: {} for pool in self}
        for pool, state, count in grouped:
            counts_by_pool[pool.id][state] = count

        for pool in self:
            state_map = counts_by_pool.get(pool.id, {})
            avail = state_map.get('available', 0)
            assigned = state_map.get('assigned', 0)
            bound = state_map.get('bound', 0)
            void = state_map.get('void', 0)
            total = avail + assigned + bound + void
            pool.total_count = total
            pool.available_count = avail
            pool.assigned_count = assigned
            pool.bound_count = bound
            pool.void_count = void
            pool.is_low_watermark = bool(total > 0 and avail <= pool.low_watermark)

    def _parse_sn_text(self, raw_text):
        cleaned = []
        reader = csv.reader(io.StringIO(raw_text or ''))
        for row in reader:
            for cell in row:
                token = cell.strip()
                if token:
                    cleaned.append(token)
        return cleaned

    def action_import_lines(self, sn_list=None):
        """Bulk import serial numbers with global duplicate prevention."""
        self.ensure_one()
        if sn_list is None:
            sn_list = self._parse_sn_text(self.import_text)
        else:
            sn_list = [str(s).strip() for s in sn_list if str(s).strip()]

        if not sn_list:
            raise UserError(_('No valid serial numbers provided for import.'))

        seen = set()
        duplicates_in_batch = []
        for sn in sn_list:
            if sn in seen:
                duplicates_in_batch.append(sn)
            seen.add(sn)
        if duplicates_in_batch:
            raise ValidationError(_(
                'Duplicate serial numbers found in import batch: %s',
                ', '.join(sorted(set(duplicates_in_batch))[:10]),
            ))

        existing = self.env['mes.sn.pool.line'].search([('sn', 'in', sn_list)])
        if existing:
            raise ValidationError(_(
                'Serial numbers already exist in SN pools: %s',
                ', '.join(existing.mapped('sn')[:10]),
            ))

        lines = self.env['mes.sn.pool.line'].create([
            {'pool_id': self.id, 'sn': sn, 'state': 'available'}
            for sn in sn_list
        ])
        if self.import_text:
            self.write({'import_text': False})
        return lines

    def action_generate_range(self, prefix, start_num, end_num, padding=6, suffix=''):
        """Generate sequential external SNs from start_num to end_num inclusive."""
        self.ensure_one()
        if start_num > end_num:
            raise UserError(_('Start number cannot be greater than end number.'))
        if end_num - start_num + 1 > 10000:
            raise UserError(_('Cannot generate more than 10,000 serial numbers in a single batch.'))
        sn_list = [
            f'{prefix or ""}{str(num).zfill(padding)}{suffix or ""}'
            for num in range(start_num, end_num + 1)
        ]
        return self.action_import_lines(sn_list)

    def action_generate_from_rule(self, count=10):
        """Generate SNs using the linked dynamic barcode rule and store them in this pool."""
        self.ensure_one()
        if not self.barcode_rule_id:
            raise UserError(_('Please configure a Barcode Rule on pool %s first.', self.name))
        codes = self.barcode_rule_id.action_generate_codes(
            count=count,
            product=self.product_id,
            partner=self.partner_id,
        )
        return self.action_import_lines(codes)

    def _check_low_watermark(self):
        for pool in self:
            if pool.total_count > 0 and pool.available_count <= pool.low_watermark:
                pool.message_post(
                    body=_(
                        'Low watermark alert for SN pool %(pool)s: %(avail)s available (threshold: %(thresh)s).',
                        pool=pool.name,
                        avail=pool.available_count,
                        thresh=pool.low_watermark,
                    ),
                    subtype_xmlid='mail.mt_note',
                )

    def action_allocate(self, count=1, mo=False, unit=False, package=False):
        """Atomically allocate available SN(s) from this pool and optionally bind to unit/package."""
        self.ensure_one()
        if count < 1:
            raise UserError(_('Allocation count must be at least 1.'))
        if (unit or package) and count != 1:
            raise UserError(_('Direct binding to a unit or package requires count=1.'))

        self.env.cr.execute(
            """
            SELECT id FROM mes_sn_pool_line
            WHERE pool_id = %s AND state = 'available'
            ORDER BY id ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            [self.id, count],
        )
        line_ids = [row[0] for row in self.env.cr.fetchall()]
        if len(line_ids) < count:
            raise UserError(_(
                'Insufficient available SNs in pool %(pool)s: requested %(req)s, available %(avail)s.',
                pool=self.name,
                req=count,
                avail=len(line_ids),
            ))

        lines = self.env['mes.sn.pool.line'].browse(line_ids)
        now = fields.Datetime.now()
        lines.write({
            'state': 'assigned',
            'assigned_by': self.env.user.id,
            'assigned_at': now,
            'mo_id': mo.id if mo else (self.mo_id.id or False),
        })

        if unit:
            lines.action_bind_unit(unit)
        elif package:
            lines.action_bind_package(package)

        self._check_low_watermark()
        return lines


class MesSnPoolLine(models.Model):
    _name = 'mes.sn.pool.line'
    _description = 'MES SN Pool Entry'
    _order = 'id asc'
    _rec_name = 'sn'
    _check_company_auto = True

    _sn_uniq = models.UniqueIndex('(sn)')

    pool_id = fields.Many2one(
        'mes.sn.pool',
        string='SN Pool',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sn = fields.Char(string='Serial Number', required=True, copy=False, index=True)
    state = fields.Selection(
        [
            ('available', 'Available'),
            ('assigned', 'Assigned'),
            ('bound', 'Bound'),
            ('void', 'Void'),
        ],
        string='Status',
        default='available',
        required=True,
        index=True,
    )
    partner_id = fields.Many2one(
        related='pool_id.partner_id',
        store=True,
        index='btree_not_null',
    )
    product_id = fields.Many2one(
        related='pool_id.product_id',
        store=True,
        index='btree_not_null',
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='pool_id.material_specification',
        readonly=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Bound Unit',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
    )
    package_id = fields.Many2one(
        'mes.package',
        string='Bound Package',
        index='btree_not_null',
        ondelete='restrict',
        check_company=True,
    )
    assigned_by = fields.Many2one('res.users', string='Assigned By', readonly=True)
    assigned_at = fields.Datetime(string='Assigned At', readonly=True)
    bound_at = fields.Datetime(string='Bound At', readonly=True)
    void_reason = fields.Char(string='Void Reason')
    company_id = fields.Many2one(
        related='pool_id.company_id',
        store=True,
        index=True,
    )

    def action_bind_unit(self, unit):
        """Bind this pool SN to a mes.unit and sync external_sn."""
        self.ensure_one()
        unit.ensure_one()
        if self.state == 'bound':
            raise UserError(_('SN %s is already bound and cannot be reused.', self.sn))
        if self.state == 'void':
            raise UserError(_('SN %s is void and cannot be bound.', self.sn))
        if unit.external_sn and unit.external_sn != self.sn:
            raise UserError(_(
                'Unit %(unit)s is already bound to external SN %(ext)s.',
                unit=unit.sn,
                ext=unit.external_sn,
            ))

        now = fields.Datetime.now()
        unit.action_bind_external_sn(self.sn, reason=_('Bound from SN Pool %s', self.pool_id.name))
        vals = {
            'state': 'bound',
            'unit_id': unit.id,
            'mo_id': unit.mo_id.id,
            'bound_at': now,
        }
        if not self.assigned_at:
            vals['assigned_at'] = now
            vals['assigned_by'] = self.env.user.id
        self.write(vals)
        self.pool_id._check_low_watermark()
        return True

    def action_bind_package(self, package):
        """Bind this pool SN to a mes.package."""
        self.ensure_one()
        package.ensure_one()
        if self.state == 'bound':
            raise UserError(_('SN %s is already bound and cannot be reused.', self.sn))
        if self.state == 'void':
            raise UserError(_('SN %s is void and cannot be bound.', self.sn))

        now = fields.Datetime.now()
        vals = {
            'state': 'bound',
            'package_id': package.id,
            'mo_id': package.mo_id.id if package.mo_id else self.mo_id.id,
            'bound_at': now,
        }
        if not self.assigned_at:
            vals['assigned_at'] = now
            vals['assigned_by'] = self.env.user.id
        self.write(vals)
        self.pool_id._check_low_watermark()
        return True

    def action_release(self):
        """Release an assigned (unbound) SN back to available state."""
        for line in self:
            if line.state != 'assigned':
                raise UserError(_('Only assigned (unbound) SNs can be released (SN %s is %s).', line.sn, line.state))
            line.write({
                'state': 'available',
                'assigned_by': False,
                'assigned_at': False,
                'mo_id': False,
            })

    def action_void(self, reason=False):
        """Void an available or assigned SN so it can never be allocated."""
        for line in self:
            if line.state == 'bound':
                raise UserError(_('Bound SN %s cannot be voided.', line.sn))
            if line.state == 'void':
                continue
            line.write({
                'state': 'void',
                'void_reason': reason or line.void_reason or _('Voided by operator'),
            })
        self.mapped('pool_id')._check_low_watermark()
