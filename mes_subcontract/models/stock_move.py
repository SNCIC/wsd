# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _get_subcontract_bom(self):
        """Find the subcontract BOM even when it names a manufacturing operation type.

        Odoo passes the receipt operation type to ``_bom_subcontract_find``, whose
        domain only accepts a BOM with that operation type or none. A subcontract
        BOM prepared for the workshop keeps its operation type for planning, so the
        receipt could not find it and never created the subcontracting order. Fall
        back to the same lookup without the operation type filter.
        """
        bom = super()._get_subcontract_bom()
        if bom:
            return bom
        self.ensure_one()
        return self.env['mrp.bom'].sudo()._bom_subcontract_find(
            self.product_id,
            company_id=self.company_id.id,
            bom_type='subcontract',
            subcontractor=self.picking_id.partner_id,
        )
