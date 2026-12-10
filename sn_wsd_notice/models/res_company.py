from odoo import fields, models


class ResCompany(models.Model):
    """Default keeper of the notices, configured once per company."""

    _inherit = 'res.company'

    sn_notice_keeper_id = fields.Many2one(
        comodel_name='res.users',
        string='Default Warehouse Keeper',
        help='Warehouse keeper assigned by default to the delivery and '
             'transfer notices created from the order details. Left empty, '
             'the sales staff chooses the keeper on each notice.',
    )
