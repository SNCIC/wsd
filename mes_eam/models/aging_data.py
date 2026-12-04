# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class AgingDataRecord(models.Model):
    """One temperature point pushed by an aging-room device.

    Written by the login-free endpoint POST /api/device/aging (one row per
    packet: device_sn + collect_time + temperature). No product SN is
    involved -- the room temperature is an environment time series keyed
    by device; EIP collection (sn_wsd_eip) joins it on device + the
    pass enter/leave time window.
    """
    _name = 'sn.wsd.device.aging.record'
    _description = 'Aging Room Temperature Record'
    _order = 'collect_time desc, id desc'
    _rec_name = 'device_sn'
    _check_company_auto = True

    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    device_sn = fields.Char(string='Device SN', required=True, index=True)
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        ondelete='set null',
        index=True,
        help='Optional EAM ledger entry matched from device_sn (equipment '
             'code). The device code itself is always stored, so packets '
             'are never rejected when no equipment has been created yet.')
    temperature = fields.Float(string='Temperature', digits=(10, 1))
    collect_time = fields.Datetime(
        string='Collection Time',
        required=True,
        index=True,
        help='Timestamp reported by the device (stored as UTC).')

    @api.model_create_multi
    def create(self, vals_list):
        """Best-effort link to the EAM equipment ledger; never blocks saving."""
        equipment = self.env['maintenance.equipment']
        matched = {}
        for vals in vals_list:
            code = str(vals.get('device_sn') or '').strip()
            if not vals.get('equipment_id') and code and code not in matched:
                matched[code] = equipment._eam_match_equipment_code(
                    code, company_id=vals.get('company_id'))
        for vals in vals_list:
            code = str(vals.get('device_sn') or '').strip()
            if not vals.get('equipment_id') and matched.get(code):
                vals['equipment_id'] = matched[code].id
        return super().create(vals_list)
