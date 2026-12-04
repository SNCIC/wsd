# Part of Odoo. See LICENSE file for full copyright and licensing details.

import zlib

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

BASE36_ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'

BARCODE_SCENE_SELECTION = [
    ('reel', 'IQC Material Reel ID'),
    ('sn', 'Internal Board / Unit SN'),
    ('panel', 'Panel SN'),
    ('nameplate', 'External Nameplate SN'),
    ('box', 'Carton / Box Code'),
    ('pallet', 'Pallet Code'),
    ('lot', 'Production Lot / Batch Code'),
    ('customer_material', 'Customer-Supplied Material'),
]


def _encode_base36(number):
    if number < 0:
        raise ValueError('Base36 encoding requires a non-negative integer.')
    if number == 0:
        return '0'
    chars = []
    while number:
        number, rem = divmod(number, 36)
        chars.append(BASE36_ALPHABET[rem])
    return ''.join(reversed(chars))


def _compute_luhn_digit(payload):
    digits = []
    for ch in payload.upper():
        if ch.isdigit():
            digits.append(int(ch))
        elif 'A' <= ch <= 'Z':
            digits.append(ord(ch) - ord('A') + 10)
    total = 0
    for idx, val in enumerate(reversed(digits)):
        if idx % 2 == 0:
            doubled = val * 2
            total += doubled // 10 + doubled % 10
        else:
            total += val
    return str((10 - (total % 10)) % 10)


def _compute_mod10_digit(payload):
    digits = [int(ch) for ch in payload if ch.isdigit()]
    if not digits:
        digits = [ord(ch) % 10 for ch in payload]
    weighted = sum(val * (3 if idx % 2 == 0 else 1) for idx, val in enumerate(reversed(digits)))
    return str((10 - (weighted % 10)) % 10)


def _compute_crc8_hex(payload):
    crc = 0
    for byte in payload.encode('utf-8'):
        crc ^= byte
        for _bit in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return f'{crc:02X}'


def _compute_crc16_hex(payload):
    crc = zlib.crc32(payload.encode('utf-8')) & 0xFFFF
    return f'{crc:04X}'


class MesBarcodeRule(models.Model):
    _name = 'mes.barcode.rule'
    _description = 'MES Dynamic Barcode Rule'
    _order = 'name, id'
    _check_company_auto = True

    _code_company_uniq = models.UniqueIndex('(code, company_id)')
    _next_number_positive = models.Constraint(
        'CHECK (next_number >= 1)',
        'Next sequence number must be at least 1.',
    )

    name = fields.Char(string='Rule Name', required=True)
    code = fields.Char(string='Rule Code', required=True, copy=False, index=True)
    active = fields.Boolean(default=True)
    scene = fields.Selection(
        BARCODE_SCENE_SELECTION,
        string='Business Scene',
        required=True,
        default='sn',
        index=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        index='btree_not_null',
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer / Partner',
        index='btree_not_null',
    )
    separator = fields.Char(
        string='Segment Separator',
        default='',
        help='Optional separator placed between segments, e.g. "-".',
    )
    reset_period = fields.Selection(
        [
            ('none', 'Never Reset'),
            ('daily', 'Daily (YYYYMMDD)'),
            ('weekly', 'Weekly (ISO YYYYWW)'),
            ('monthly', 'Monthly (YYYYMM)'),
            ('yearly', 'Yearly (YYYY)'),
        ],
        string='Sequence Reset Period',
        default='daily',
        required=True,
    )
    last_reset_key = fields.Char(string='Last Reset Period Key', copy=False, readonly=True)
    next_number = fields.Integer(string='Next Sequence Number', default=1, required=True, copy=False)
    segment_ids = fields.One2many(
        'mes.barcode.rule.segment',
        'rule_id',
        string='Rule Segments',
        copy=True,
    )
    preview_code = fields.Char(
        string='Sample Preview',
        compute='_compute_preview_code',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.depends(
        'separator',
        'next_number',
        'product_id.default_code',
        'partner_id.ref',
        'segment_ids.sequence',
        'segment_ids.segment_type',
        'segment_ids.value',
        'segment_ids.date_format',
        'segment_ids.padding',
        'segment_ids.radix',
        'segment_ids.check_method',
    )
    def _compute_preview_code(self):
        today = fields.Date.context_today(self)
        for rule in self:
            if not rule.segment_ids:
                rule.preview_code = ''
                continue
            rule.preview_code = rule._format_single_code(
                seq_num=rule.next_number or 1,
                product=rule.product_id,
                partner=rule.partner_id,
                target_date=today,
            )

    def _get_period_key(self, target_date):
        self.ensure_one()
        if self.reset_period == 'daily':
            return target_date.strftime('%Y%m%d')
        if self.reset_period == 'weekly':
            iso_year, iso_week, _ = target_date.isocalendar()
            return f'{iso_year}{iso_week:02d}'
        if self.reset_period == 'monthly':
            return target_date.strftime('%Y%m')
        if self.reset_period == 'yearly':
            return target_date.strftime('%Y')
        return ''

    def _format_single_code(self, seq_num, product=False, partner=False, target_date=False):
        self.ensure_one()
        target_date = target_date or fields.Date.context_today(self)
        eff_product = product or self.product_id
        eff_partner = partner or self.partner_id
        sep = self.separator or ''

        parts = []
        ordered_segments = self.segment_ids.sorted(key=lambda s: (s.sequence, s.id))
        for seg in ordered_segments:
            if seg.segment_type == 'fixed':
                parts.append(seg.value or '')
            elif seg.segment_type == 'date':
                parts.append(seg._render_date(target_date))
            elif seg.segment_type == 'product_code':
                code = (eff_product.default_code if eff_product else '') or seg.value or ''
                parts.append(code)
            elif seg.segment_type == 'partner_code':
                code = (eff_partner.ref if eff_partner else '') or seg.value or ''
                parts.append(code)
            elif seg.segment_type == 'sequence':
                parts.append(seg._render_sequence(seq_num))
            elif seg.segment_type == 'check_digit':
                payload = sep.join(parts)
                parts.append(seg._render_check_digit(payload))
        return sep.join(parts)

    def action_generate_codes(self, count=1, product=False, partner=False, target_date=False):
        """Generate one or more barcode strings and atomically advance the sequence counter."""
        self.ensure_one()
        if count < 1:
            raise UserError(_('Generation count must be at least 1.'))
        if not self.segment_ids:
            raise UserError(_('Barcode rule %s has no segments configured.', self.name))

        target_date = target_date or fields.Date.context_today(self)
        period_key = self._get_period_key(target_date)

        # Lock rule row to keep sequence increments atomic under concurrency
        self.env.cr.execute(
            'SELECT next_number, last_reset_key FROM mes_barcode_rule WHERE id = %s FOR UPDATE',
            [self.id],
        )
        row = self.env.cr.fetchone()
        current_num = row[0] if row else self.next_number
        last_key = row[1] if row else self.last_reset_key

        if self.reset_period != 'none' and last_key != period_key:
            current_num = 1

        codes = []
        for offset in range(count):
            codes.append(self._format_single_code(
                seq_num=current_num + offset,
                product=product,
                partner=partner,
                target_date=target_date,
            ))

        # Operators only have read access on rules; advancing the counter is a system
        # action, so use a minimal sudo limited to this rule and the caller's companies.
        if self.company_id and self.company_id not in self.env.companies:
            raise AccessError(_('You are not allowed to generate codes for another company.'))
        self.check_access('read')
        self.sudo().write({
            'next_number': current_num + count,
            'last_reset_key': period_key or False,
        })
        return codes

    def action_reset_sequence(self):
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise AccessError(_('Only MES Administrators / Supervisors can reset a barcode sequence.'))
        self.write({'next_number': 1, 'last_reset_key': False})


class MesBarcodeRuleSegment(models.Model):
    _name = 'mes.barcode.rule.segment'
    _description = 'MES Barcode Rule Segment'
    _order = 'sequence, id'

    _padding_positive = models.Constraint(
        'CHECK (padding >= 1)',
        'Sequence padding must be at least 1.',
    )

    rule_id = fields.Many2one(
        'mes.barcode.rule',
        string='Barcode Rule',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Order', default=10, required=True)
    segment_type = fields.Selection(
        [
            ('fixed', 'Fixed Prefix / Literal'),
            ('date', 'Date Code'),
            ('product_code', 'Product Code'),
            ('partner_code', 'Customer / Partner Code'),
            ('sequence', 'Running Sequence'),
            ('check_digit', 'Check Digit'),
        ],
        string='Segment Type',
        required=True,
        default='fixed',
    )
    value = fields.Char(
        string='Fixed / Fallback Value',
        help='Literal text for Fixed segment, or fallback code when Product/Partner code is empty.',
    )
    date_format = fields.Selection(
        [
            ('YYMMDD', 'YYMMDD (e.g. 261127)'),
            ('YYYYMMDD', 'YYYYMMDD (e.g. 20261127)'),
            ('YYMM', 'YYMM (e.g. 2611)'),
            ('YYWW', 'YYWW (ISO Year+Week, e.g. 2648)'),
            ('YYYYWW', 'YYYYWW (ISO Year+Week, e.g. 202648)'),
            ('YYDDD', 'YYDDD (Julian Day, e.g. 26331)'),
        ],
        string='Date Format',
        default='YYMMDD',
    )
    padding = fields.Integer(string='Zero Padding', default=4, required=True)
    radix = fields.Selection(
        [
            ('10', 'Base 10 (Decimal)'),
            ('36', 'Base 36 (0-9, A-Z)'),
        ],
        string='Sequence Radix',
        default='10',
    )
    check_method = fields.Selection(
        [
            ('luhn', 'Luhn (Mod 10)'),
            ('mod10', 'Weighted Mod 10 (GS1)'),
            ('crc8', 'CRC-8 (2 Hex Chars)'),
            ('crc16', 'CRC-16 (4 Hex Chars)'),
        ],
        string='Check Digit Algorithm',
        default='luhn',
    )

    @api.constrains('segment_type', 'value')
    def _check_fixed_value(self):
        for seg in self:
            if seg.segment_type == 'fixed' and not seg.value:
                raise ValidationError(_('A Fixed segment requires a literal value.'))

    def _render_date(self, target_date):
        self.ensure_one()
        fmt = self.date_format or 'YYMMDD'
        if fmt == 'YYMMDD':
            return target_date.strftime('%y%m%d')
        if fmt == 'YYYYMMDD':
            return target_date.strftime('%Y%m%d')
        if fmt == 'YYMM':
            return target_date.strftime('%y%m')
        if fmt == 'YYWW':
            iso_year, iso_week, _ = target_date.isocalendar()
            return f'{iso_year % 100:02d}{iso_week:02d}'
        if fmt == 'YYYYWW':
            iso_year, iso_week, _ = target_date.isocalendar()
            return f'{iso_year}{iso_week:02d}'
        if fmt == 'YYDDD':
            return target_date.strftime('%y%j')
        return target_date.strftime('%y%m%d')

    def _render_sequence(self, seq_num):
        self.ensure_one()
        raw = _encode_base36(seq_num) if self.radix == '36' else str(seq_num)
        return raw.zfill(self.padding or 1)

    def _render_check_digit(self, payload):
        self.ensure_one()
        method = self.check_method or 'luhn'
        if method == 'luhn':
            return _compute_luhn_digit(payload)
        if method == 'mod10':
            return _compute_mod10_digit(payload)
        if method == 'crc8':
            return _compute_crc8_hex(payload)
        if method == 'crc16':
            return _compute_crc16_hex(payload)
        return _compute_luhn_digit(payload)
