from odoo import http
from odoo.http import request

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.sales_delivery_prn import (
    preview_sales_deliveries, render_sales_deliveries)


class SalesDeliveryPrn(SnPrnController):

    @http.route('/sn_wsd_sale/sales_delivery/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def sales_delivery_prn(self, picking_id=None, picking_ids=None, **kwargs):
        """ESC/P attachment of the delivery, for the SNERP bridge."""
        pickings = self._sn_prn_records('stock.picking',
                                        picking_ids or picking_id)
        data = render_sales_deliveries(pickings)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Sales-Delivery', pickings))

    @http.route('/sn_wsd_sale/sales_delivery/preview',
                type='http', auth='user', methods=['GET'], csrf=False)
    def sales_delivery_preview(self, picking_id=None, picking_ids=None,
                               **kwargs):
        """Preview of the delivery sheet, before it is sent to the printer."""
        pickings = self._sn_prn_records('stock.picking',
                                        picking_ids or picking_id)
        ids = ','.join(str(picking.id) for picking in pickings)
        return self._sn_preview_response(
            preview_sales_deliveries(pickings),
            title=', '.join(pickings.mapped('name')),
            subtitle=request.env._('Sales Delivery'),
            print_url='/sn_wsd_sale/sales_delivery/prn?picking_ids=%s' % ids,
            print_label=request.env._('Print'))
