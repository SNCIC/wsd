from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    """Default keeper of the notices, in the sales settings."""

    _inherit = 'res.config.settings'

    sn_notice_keeper_id = fields.Many2one(
        comodel_name='res.users',
        string='Default Warehouse Keeper',
        related='company_id.sn_notice_keeper_id',
        readonly=False,
        help='Warehouse keeper assigned by default to the delivery and '
             'transfer notices.',
    )
