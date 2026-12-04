# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MesMsdLog(models.Model):
    _name = 'mes.msd.log'
    _description = 'MES MSD Exposure / Dry Cabinet / Baking Log'
    _order = 'timestamp desc, id desc'
    _check_company_auto = True

    lot_id = fields.Many2one(
        'stock.lot',
        string='MSD Reel / Lot',
        required=True,
        ondelete='cascade',
        index=True,
    )
    action = fields.Selection(
        [
            ('unpack', 'Unpack (Start Exposure)'),
            ('to_dry_cabinet', 'Store in Dry Cabinet'),
            ('from_dry_cabinet', 'Take from Dry Cabinet'),
            ('reseal', 'Vacuum Reseal'),
            ('expire', 'Floor Life Expired'),
            ('bake_start', 'Bake Start'),
            ('bake_end', 'Bake Complete'),
            ('scrap', 'Scrap'),
        ],
        string='Action',
        required=True,
        index=True,
    )
    cabinet_or_oven_code = fields.Char(string='Cabinet / Oven Code')
    temperature = fields.Float(string='Temperature (C)')
    humidity = fields.Float(string='Humidity (%RH)')
    remaining_minutes = fields.Float(string='Remaining Floor Life (min)')
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
    )
    timestamp = fields.Datetime(
        string='Timestamp',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    note = fields.Char(string='Note')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
