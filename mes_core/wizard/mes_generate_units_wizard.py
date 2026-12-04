# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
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
        help='Leave empty to use the default MO-based SN prefix.',
    )

    def action_generate(self):
        self.ensure_one()
        if self.qty <= 0:
            raise UserError(_('Quantity to generate must be greater than zero.'))
        if self.unit_type == 'lot' and self.lot_size <= 0:
            raise UserError(_('Qty per Lot / Flow Card must be greater than zero.'))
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