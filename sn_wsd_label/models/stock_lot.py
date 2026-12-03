from odoo import api, fields, models


class StockLot(models.Model):
    """Reprint-facing helper on the batch/material SN.

    ``label_current_location`` feeds label faces that must show where the
    reel is *now*: incoming labels print the receipt-time location, while a
    reprinted label (the outer label is often lost once the reel is opened)
    must point at the location actually holding the remaining quantity.
    Reprint templates bind core ``product_qty`` for the current on-hand
    quantity, so no alias is needed for the numbers.
    """

    _inherit = 'stock.lot'

    label_current_location = fields.Char(
        string='Current Label Location',
        compute='_compute_label_current_location',
        help='Locations currently holding a positive on-hand quantity of '
             'this lot (internal locations, plus company transit), as shown '
             'on reprint label faces.')

    @api.depends('quant_ids.quantity', 'quant_ids.location_id')
    def _compute_label_current_location(self):
        companies = self.env.companies
        for lot in self:
            names = []
            for quant in lot.quant_ids:
                if quant.quantity <= 0:
                    continue
                location = quant.location_id
                if not (location.usage == 'internal' or (
                        location.usage == 'transit'
                        and location.company_id in companies)):
                    continue
                name = location.display_name
                if name not in names:
                    names.append(name)
            lot.label_current_location = ', '.join(names) or False
