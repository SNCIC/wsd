# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class ReflowDataRecord(models.Model):
    """One data packet pushed by a reflow soldering device."""
    _name = 'sn.wsd.device.reflow.record'
    _description = 'Reflow Soldering Data Record'
    _order = 'collect_time desc, id desc'
    _rec_name = 'device_sn'

    device_sn = fields.Char(string='Device SN', required=True, index=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        index=True,
        help='Company of the matched equipment ledger. Records pushed by '
             'login-free devices without a matched equipment stay empty '
             '(False), i.e. shared across companies.')
    collect_time = fields.Datetime(
        string='Collection Time', required=True,
        help='Timestamp reported by the device (stored as UTC).')
    equipment_id = fields.Many2one(
        'maintenance.equipment',
        string='Equipment',
        ondelete='set null',
        index=True,
        help='Optional EAM ledger entry matched from device_sn (equipment '
             'code). The device code itself is always stored, so packets '
             'are never rejected when no equipment has been created yet.')
    zone_line_ids = fields.One2many(
        'sn.wsd.device.reflow.zone', 'reflow_record_id',
        string='Temperature Data')
    zone_count = fields.Integer(
        string='Zone Count', compute='_compute_zone_count')

    def _compute_zone_count(self):
        for record in self:
            record.zone_count = len(record.zone_line_ids)

    @api.model_create_multi
    def create(self, vals_list):
        """Best-effort link to the EAM equipment ledger; never blocks saving."""
        equipment = self.env['maintenance.equipment']
        matched = {}
        for vals in vals_list:
            code = str(vals.get('device_sn') or '').strip()
            if not vals.get('equipment_id') and code and code not in matched:
                matched[code] = equipment._eam_match_equipment_code(code)
        for vals in vals_list:
            code = str(vals.get('device_sn') or '').strip()
            if not vals.get('equipment_id') and matched.get(code):
                vals['equipment_id'] = matched[code].id
        # Company backfill: inherit the matched equipment's company only
        # when the caller did not pass one explicitly. Packets without a
        # matched equipment stay company-less (False) instead of being
        # rejected, so login-free collection keeps working.
        equip_ids = {
            vals['equipment_id'] for vals in vals_list
            if not vals.get('company_id')
            and isinstance(vals.get('equipment_id'), int)
        }
        equip_companies = {
            eq.id: eq.company_id.id
            for eq in equipment.browse(equip_ids)
        } if equip_ids else {}
        for vals in vals_list:
            if not vals.get('company_id'):
                company = equip_companies.get(vals.get('equipment_id'))
                if company:
                    vals['company_id'] = company
        return super().create(vals_list)


class ReflowZone(models.Model):
    """Temperature of one heating zone inside a reflow data packet.

    The number of zones is decided by the device payload, hence stored as
    one line per zone instead of fixed columns.
    """
    _name = 'sn.wsd.device.reflow.zone'
    _description = 'Reflow Soldering Zone Temperature'
    _order = 'id'
    _rec_name = 'zone_name'

    reflow_record_id = fields.Many2one(
        'sn.wsd.device.reflow.record', string='Reflow Record',
        required=True, ondelete='cascade', index=True)
    zone_name = fields.Char(string='Zone', required=True)
    temperature = fields.Float(string='Temperature', digits=(10, 2))
