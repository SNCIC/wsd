from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sn_replenishment_purchase_request = fields.Boolean(
        string='Replenishment Creates Purchase Requests',
        default=True,
        help='Buy procurements of replenishment rules create a purchase '
             'request instead of a request for quotation.',
    )
