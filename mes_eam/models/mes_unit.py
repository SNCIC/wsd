# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, models


class MesTestRecord(models.Model):
    _inherit = 'mes.test.record'

    @api.model
    def create_from_pass(self, pass_log, items=None, equipment_code=False, channel_no=False, raw_payload=None):
        if equipment_code:
            equipment = self.env['maintenance.equipment'].search([
                ('equipment_code', '=', equipment_code),
                ('company_id', 'in', [pass_log.company_id.id, False]),
            ], limit=1)
            if equipment:
                equipment._check_metrology_guard()
        return super().create_from_pass(
            pass_log=pass_log,
            items=items,
            equipment_code=equipment_code,
            channel_no=channel_no,
            raw_payload=raw_payload,
        )
