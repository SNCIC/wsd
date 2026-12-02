# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class StockLocation(models.Model):
    """Storage area of a stock location.

    The site models the real stores as internal locations below the stock area
    of a warehouse (raw material store, finished goods store, pick-light shelf,
    ...). A location is therefore grouped on the direct child of the warehouse
    stock area that contains it: that child is the store or the shelf the user
    looks for, and the locations below it are its slots.
    """

    _inherit = 'stock.location'

    sn_storage_area_id = fields.Many2one(
        comodel_name='stock.location',
        string='Storage Area',
        compute='_compute_sn_storage_area_id',
        store=True,
        index=True,
        recursive=True,
        help="Store or shelf the location belongs to: the direct child of the "
             "warehouse stock area that contains it (the location itself when "
             "it is such a direct child).",
    )

    @api.depends(
        'usage',
        'location_id',
        'location_id.sn_storage_area_id',
        'warehouse_id',
        'warehouse_id.lot_stock_id',
    )
    def _compute_sn_storage_area_id(self):
        stock_area_ids = set(self.env['stock.warehouse'].search([]).lot_stock_id.ids)
        for location in self:
            if location.usage != 'internal':
                location.sn_storage_area_id = False
            elif location.id in stock_area_ids or location.location_id.id in stock_area_ids:
                location.sn_storage_area_id = location
            else:
                location.sn_storage_area_id = (
                    location.location_id.sn_storage_area_id or location
                )

    @api.model
    def search_panel_select_range(self, field_name, **kwargs):
        """Show the storage areas with their own name in the search panel.

        ``stock.location.display_name`` is the complete path, which is useless
        in a flat list of stores: the panel only needs the store name.
        """
        result = super().search_panel_select_range(field_name, **kwargs)
        if field_name == 'sn_storage_area_id':
            areas = self.env['stock.location'].browse(
                [value['id'] for value in result.get('values', [])]
            )
            names = {area.id: area.name for area in areas}
            for value in result.get('values', []):
                value['display_name'] = names.get(value['id'], value['display_name'])
        return result
