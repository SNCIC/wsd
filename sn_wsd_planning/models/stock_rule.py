from odoo import api, models


class StockRule(models.Model):
    _inherit = 'stock.rule'

    @api.model
    def _prepare_purchase_request_line(self, request_id, procurement):
        """Carry the subcontractor chosen by a subcontracting replenishment."""
        values = super()._prepare_purchase_request_line(request_id, procurement)
        subcontractor_id = procurement.values.get('sn_subcontractor_id')
        if subcontractor_id:
            values['sn_subcontractor_id'] = subcontractor_id
        return values
