from odoo import api, models, tools


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _with_valuation_context(self):
        """Same context as stock_account, with the valued locations cached.

        stock_account searches every valued location again each time a quant,
        a lot or a product is valued: the Locations report values each quant of
        the page one by one, so a page of 80 quants ran 80 searches returning
        every internal location. With tens of thousands of pick-light slots
        this search is most of the time the report takes to open. The ids only
        change when a location is created, archived or moved to another usage
        or company, which clears the cache.
        """
        location_ids = self._sn_valued_location_ids(
            self.env.uid, tuple(self.env.companies.ids))
        return self.with_context(
            location=list(location_ids),
            owners=[False, self.env.company.partner_id.id],
            strict=True,
        )

    @api.model
    @tools.ormcache('uid', 'company_ids')
    def _sn_valued_location_ids(self, uid, company_ids):
        locations = self.env['stock.location'].with_context(
            active_test=False).search([('is_valued_internal', '=', True)])
        return tuple(locations.ids)
