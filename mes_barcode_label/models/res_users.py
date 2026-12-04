# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    mes_workshop_picking_type_ids = fields.Many2many(
        'stock.picking.type',
        'mes_user_workshop_picking_type_rel',
        'user_id',
        'picking_type_id',
        string='Workshop Operation Types',
        help='Operation types (BoM / MO picking types) used to scope PDA label printing for this user. '
             'Leave empty to allow viewing all workshops.',
    )
