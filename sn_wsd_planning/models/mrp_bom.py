from odoo import api, models
from odoo.fields import Command


PRICELIST_SYNC_FIELDS = (
    'active',
    'type',
    'subcontractor_ids',
    'product_tmpl_id',
    'product_id',
    'company_id',
)


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    @api.model_create_multi
    def create(self, vals_list):
        boms = super().create(vals_list)
        boms._sn_sync_subcontractor_pricelist()
        return boms

    def write(self, vals):
        result = super().write(vals)
        if any(field in vals for field in PRICELIST_SYNC_FIELDS):
            self._sn_sync_subcontractor_pricelist()
        return result

    def _sn_sync_subcontractor_pricelist(self):
        """Create the vendor price missing for a subcontractor of the BoM.

        The subcontracting module only stores the subcontractors in
        ``subcontractor_ids``: it does not create the vendor pricelist rows the
        purchase flow reads through ``product.supplierinfo``. The planning
        release needs such a row for the subcontractor of the finished product,
        so add it once here without touching existing prices.
        """
        supplierinfo = self.env['product.supplierinfo'].sudo().with_context(
            sn_kingdee_no_auto_push=True)
        for bom in self.sudo():
            if (not bom.active or bom.type != 'subcontract'
                    or not bom.product_tmpl_id or not bom.subcontractor_ids):
                continue
            company = bom.company_id or self.env.company
            product = bom.product_id or bom.product_tmpl_id.product_variant_ids[:1]
            product_uom = product.uom_id or bom.product_tmpl_id.uom_id
            for subcontractor in bom.subcontractor_ids:
                if (subcontractor.company_id
                        and subcontractor.company_id != company):
                    continue
                partners = (
                    subcontractor
                    | subcontractor.parent_id
                    | subcontractor.commercial_partner_id
                )
                existing = supplierinfo.search([
                    ('product_tmpl_id', '=', bom.product_tmpl_id.id),
                    ('partner_id', 'in', partners.ids),
                    '|', ('company_id', '=', False),
                    ('company_id', '=', company.id),
                ])
                if bom.product_id:
                    existing = existing.filtered(
                        lambda seller: (
                            not seller.product_id
                            or seller.product_id == bom.product_id))
                if existing:
                    continue
                supplierinfo.create({
                    'partner_id': subcontractor.id,
                    'product_tmpl_id': bom.product_tmpl_id.id,
                    'product_id': bom.product_id.id or False,
                    'product_uom_id': product_uom.id,
                    'min_qty': 0.0,
                    'price': 0.0,
                    'currency_id': company.currency_id.id,
                    'company_id': company.id,
                })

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
        self._sn_sync_subcontractor_pricelist()
        return subcontractor
