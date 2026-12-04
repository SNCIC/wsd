# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, fields, models
from odoo.exceptions import UserError


class MesMaterialTraceWizard(models.TransientModel):
    _name = 'mes.material.trace.wizard'
    _description = 'SMT Material Recall / Reverse Traceability Wizard'

    trace_mode = fields.Selection(
        [
            ('lot', 'By Reel / Lot'),
            ('vendor_lot', 'By Vendor Lot / Date Code'),
        ],
        string='Trace Mode',
        default='lot',
        required=True,
    )
    lot_id = fields.Many2one('stock.lot', string='Reel / Batch Lot')
    vendor_lot = fields.Char(string='Vendor Lot / Date Code')

    def action_trace(self):
        self.ensure_one()
        feed_model = self.env['mes.station.feed']
        if self.trace_mode == 'lot':
            if not self.lot_id:
                raise UserError(_('Please select a Reel / Batch Lot to trace.'))
            units = feed_model.get_affected_units_by_lot(self.lot_id)
            title = _('Affected Units for Lot %s', self.lot_id.name)
        else:
            code = (self.vendor_lot or '').strip()
            if not code:
                raise UserError(_('Please enter a Vendor Lot / Date Code to trace.'))
            units = feed_model.get_affected_units_by_vendor_lot(code)
            title = _('Affected Units for Vendor Lot %s', code)

        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': 'mes.unit',
            'view_mode': 'list,form',
            'domain': [('id', 'in', units.ids)],
            'context': {'create': False},
        }
