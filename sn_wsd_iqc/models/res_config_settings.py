# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sn_iqc_default_inspector_id = fields.Many2one(
        related='company_id.sn_iqc_default_inspector_id',
        string='Default Incoming Inspector',
        readonly=False,
    )
    sn_iqc_default_reviewer_id = fields.Many2one(
        related='company_id.sn_iqc_default_reviewer_id',
        string='Default Incoming Reviewer',
        readonly=False,
    )
