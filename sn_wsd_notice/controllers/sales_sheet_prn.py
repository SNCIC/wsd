from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.sales_sheet_prn import render_sales_sheets


class DeliveryNoticeSalesSheetPrn(SnPrnController):

    @http.route('/sn_wsd_notice/delivery_notice/sales_sheet/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def sales_sheet_prn(self, ids=None, **kwargs):
        """ESC/P attachment of the sales billing sheet, for the bridge."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        data = render_sales_sheets(notices)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Sales-Sheet', notices))
