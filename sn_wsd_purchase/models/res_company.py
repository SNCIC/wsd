from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sn_replenishment_purchase_request = fields.Boolean(
        string='Replenishment Creates Purchase Requests',
        default=True,
        help='Buy procurements of replenishment rules create a purchase '
             'request instead of a request for quotation.',
    )
    sn_purchase_request_approver_id = fields.Many2one(
        'res.users',
        string='Purchase Request Approver',
        domain=[('share', '=', False)],
        help='Approver assigned to new purchase requests of this company.',
    )
