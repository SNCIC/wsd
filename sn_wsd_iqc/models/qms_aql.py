# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class QmsAqlPlan(models.Model):
    _inherit = 'qms.aql.plan'

    sn_iqc_sampling_standard_id = fields.Many2one(
        'sn.wsd.iqc.sampling.standard',
        string='IQC Sampling Matrix',
        check_company=True,
        help='GB/T 2828.1 matrix the incoming inspection reads its sample size '
             'and acceptance numbers from. Other inspection stages keep the '
             'built-in AQL table.',
    )

    def compute_sampling(self, lot_qty, strictness=None, product=None,
                         partner=None, stage='iqc'):
        if stage == 'iqc' and self.sn_iqc_sampling_standard_id:
            effective = strictness or self._get_effective_strictness(
                product=product, partner=partner, stage=stage)
            return self.sn_iqc_sampling_standard_id.compute_sampling(
                lot_qty,
                level_code=self.inspection_level,
                strictness=effective,
                aql_cr=self.aql_cr,
                aql_ma=self.aql_ma,
                aql_mi=self.aql_mi,
            )
        return super().compute_sampling(
            lot_qty, strictness=strictness, product=product,
            partner=partner, stage=stage,
        )
