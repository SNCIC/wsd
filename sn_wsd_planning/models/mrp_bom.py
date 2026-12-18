from odoo import api, models
from odoo.fields import Command


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    @api.model
    def _sn_subcontract_bom_for(self, product, company=False):
        """Return the active subcontracting BoM of a product for a company."""
        company = company or self.env.company
        boms = product.bom_ids.filtered(
            lambda bom: bom.active
            and bom.type == 'subcontract'
            and (not bom.company_id or bom.company_id == company)
        )
        return (
            boms.filtered(lambda bom: bom.company_id == company)[:1]
            or boms[:1]
        )

    def _sn_ensure_subcontractor(self, subcontractor):
        """Make the chosen subcontractor part of the BoM subcontractors.

        Official Odoo finds the subcontracting BoM from the purchase order
        vendor: the vendor must be listed in ``subcontractor_ids`` of the BoM.
        A planner may choose the subcontractor on the plan order when the BoM
        names none, so the chosen vendor is linked here before the purchase
        order is created instead of bypassing the official lookup.
        """
        self.ensure_one()
        if subcontractor and subcontractor not in self.subcontractor_ids:
            self.sudo().write({
                'subcontractor_ids': [Command.link(subcontractor.id)],
            })
        return subcontractor
