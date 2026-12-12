# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class QmsNcr(models.Model):
    _inherit = 'qms.ncr'

    def action_execute_disposition(self):
        result = super().action_execute_disposition()
        for ncr in self:
            if ncr.stage != 'iqc' or not ncr.inspection_id:
                continue
            inspection = ncr.inspection_id
            if ncr.disposition == 'concession':
                inspection._sn_iqc_release_quality_hold()
                inspection._sn_iqc_sync_picking()
            elif ncr.disposition == 'return':
                inspection._sn_iqc_sync_picking()
        return result
