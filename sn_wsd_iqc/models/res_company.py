# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    sn_iqc_default_inspector_id = fields.Many2one(
        'res.users',
        string='Default Incoming Inspector',
        help='Inspector defaulted on a new incoming inspection of this company.',
    )
    sn_iqc_default_reviewer_id = fields.Many2one(
        'res.users',
        string='Default Incoming Reviewer',
        help='Reviewer defaulted on a new incoming inspection of this company.',
    )
