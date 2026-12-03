# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MesPasteLog(models.Model):
    _name = 'mes.paste.log'
    _description = 'MES Solder Paste Lifecycle Log'
    _order = 'timestamp desc, id desc'
    _check_company_auto = True

    lot_id = fields.Many2one(
        'stock.lot',
        string='Solder Paste Lot',
        required=True,
        ondelete='cascade',
        index=True,
    )
    action = fields.Selection(
        [
            ('thaw_start', 'Thaw Start'),
            ('mix_start', 'Mix Start'),
            ('mix_end', 'Mix Complete'),
            ('open_use', 'Open & Load'),
            ('replenish', 'Replenish'),
            ('return_fridge', 'Return to Fridge'),
            ('exhaust', 'Exhausted / Unload'),
            ('scrap', 'Scrap'),
        ],
        string='Action',
        required=True,
        index=True,
    )
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', check_company=True)
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', check_company=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
    )
    temperature = fields.Float(string='Ambient Temp (C)')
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
