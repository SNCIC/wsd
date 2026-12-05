# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesGenerateUnitsWizard(models.TransientModel):
    _name = 'mes.generate.units.wizard'
    _description = 'Generate MES Units Wizard'

    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        readonly=True,
    )
    mo_qty = fields.Float(
        string='MO Planned Qty',
        related='mo_id.product_qty',
        readonly=True,
    )
    existing_unit_count = fields.Integer(
        string='Already Generated Units',
        related='mo_id.mes_unit_count',
        readonly=True,
    )
    unit_type = fields.Selection(
        [
            ('pcba', 'PCBA (Single Unit SN)'),
            ('fg', 'Finished Goods (Single Unit SN)'),
            ('lot', 'Lot / Flow Card'),
        ],
        string='Unit Type',
        default='pcba',
        required=True,
    )
    sn_mode = fields.Selection(
        [
            ('auto', 'Auto (continue sequence)'),
            ('range', 'Custom SN number range'),
        ],
        string='SN Numbering',
        default='auto',
        required=True,
        help='Auto continues the sequential numbering of already generated units. '
             'Range generates an explicit start-end number range independent of '
             'the order quantity: with a prefix, SNs are prefix + zero-padded '
             'number; with the prefix left empty, the start and end numbers are '
             'the complete SNs (e.g. 126120000001-126120000012).',
    )
    sn_start = fields.Char(
        string='Start Number',
        default='1',
        help='First number of the SN range (inclusive). With no prefix this is '
             'the complete SN itself (e.g. 126120000001); its width is kept.',
    )
    sn_end = fields.Char(
        string='End Number',
        help='Last number of the SN range (inclusive). The generated unit count '
             'equals end - start + 1 and is not limited by the order quantity.',
    )
    sn_padding = fields.Integer(
        string='SN Number Padding',
        default=5,
        required=True,
        help='Number of digits used to zero-pad each SN number, e.g. 5 renders 00001.',
    )
    range_unit_count = fields.Integer(
        string='Units to Generate',
        compute='_compute_range_unit_count',
    )
    qty = fields.Float(
        string='Quantity to Generate',
        required=True,
        default=1.0,
        help='Supports partial batch generation (< MO qty) or spare SN generation (> MO qty).',
    )
    lot_size = fields.Float(
        string='Qty per Lot / Flow Card',
        default=100.0,
        help='Quantity per generated Lot / Flow Card when Unit Type is Lot / Flow Card.',
    )
    prefix = fields.Char(
        string='SN Prefix (Optional)',
        help='Range mode: leave empty to use the start and end numbers as the '
             'complete SNs. Auto mode: leave empty to use the default MO-based '
             'SN prefix.',
    )

    @api.depends('sn_mode', 'sn_start', 'sn_end')
    def _compute_range_unit_count(self):
        for wizard in self:
            start = (wizard.sn_start or '').strip()
            end = (wizard.sn_end or '').strip()
            if (
                wizard.sn_mode == 'range'
                and start.isdigit()
                and end.isdigit()
                and int(end) >= int(start) >= 1
            ):
                wizard.range_unit_count = int(end) - int(start) + 1
            else:
                wizard.range_unit_count = 0

    @api.onchange('unit_type')
    def _onchange_unit_type(self):
        """Range mode is the default for single units; switching the wizard to
        Lot / Flow Cards silently resets it to auto (the range fields are
        hidden for lots and range numbering does not apply to flow cards)."""
        if self.unit_type == 'lot' and self.sn_mode == 'range':
            self.sn_mode = 'auto'

    def _validate_sn_range(self):
        """Range mode guard clauses; there is intentionally no upper limit on
        the generated count (production orders routinely reach 20k-30k units)."""
        self.ensure_one()
        if self.unit_type == 'lot':
            raise UserError(_(
                'SN number ranges are only supported for single-unit types '
                '(PCBA / Finished Goods), not Lot / Flow Cards.'
            ))
        start = (self.sn_start or '').strip()
        end = (self.sn_end or '').strip()
        if not start or not end:
            raise UserError(_('Both start and end numbers are required for SN range generation.'))
        if not start.isdigit() or not end.isdigit():
            raise UserError(_('Start and end numbers must contain digits only.'))
        if len(start) > 18 or len(end) > 18:
            raise UserError(_('SN numbers cannot exceed 18 digits.'))
        if int(start) < 1:
            raise UserError(_('Start number must be at least 1.'))
        if int(end) < int(start):
            raise UserError(_('End number cannot be lower than start number.'))
        if (self.prefix or '').strip():
            if not 1 <= self.sn_padding <= 10:
                raise UserError(_('SN number padding must be between 1 and 10 digits.'))
            if int(end) > 10 ** self.sn_padding - 1:
                raise UserError(_(
                    'End number %(end)s does not fit in %(padding)s digit(s): '
                    'the largest representable number is %(max)s. '
                    'Increase the SN number padding.',
                    end=int(end),
                    padding=self.sn_padding,
                    max=10 ** self.sn_padding - 1,
                ))

    def action_generate(self):
        self.ensure_one()
        if self.qty <= 0:
            raise UserError(_('Quantity to generate must be greater than zero.'))
        if self.unit_type == 'lot' and self.lot_size <= 0:
            raise UserError(_('Qty per Lot / Flow Card must be greater than zero.'))

        if self.sn_mode == 'range':
            self._validate_sn_range()
            units = self.mo_id.action_generate_mes_units(
                unit_type=self.unit_type,
                prefix=(self.prefix or '').strip() or None,
                sn_start=self.sn_start.strip(),
                sn_end=self.sn_end.strip(),
                sn_padding=self.sn_padding,
            )
        else:
            units = self.mo_id.action_generate_mes_units(
                unit_type=self.unit_type,
                prefix=(self.prefix or '').strip() or None,
                qty=self.qty,
                lot_size=self.lot_size if self.unit_type == 'lot' else None,
            )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('MES Units Generated'),
                'message': _(
                    'Successfully generated %(count)s MES unit(s) for %(mo)s.',
                    count=len(units),
                    mo=self.mo_id.name,
                ),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
