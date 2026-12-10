# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    current_team_id = fields.Many2one(
        'mes.team',
        string='Current On-Duty Team',
        check_company=True,
        help='Production team currently operating this line or station (tagged on pass logs and reports).',
    )
