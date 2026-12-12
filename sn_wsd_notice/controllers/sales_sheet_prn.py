from odoo import http
from odoo.http import request

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.sales_sheet_prn import preview_sales_sheets, render_sales_sheets


class DeliveryNoticeSalesSheetPrn(SnPrnController):

    @http.route('/sn_wsd_notice/delivery_notice/sales_sheet/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def sales_sheet_prn(self, ids=None, **kwargs):
        """ESC/P attachment of the sales billing sheet, for the bridge."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        data = render_sales_sheets(notices)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Sales-Sheet', notices))

    @http.route('/sn_wsd_notice/delivery_notice/sales_sheet/preview',
                type='http', auth='user', methods=['GET'], csrf=False)
    def sales_sheet_preview(self, ids=None, **kwargs):
        """Preview of the sales billing sheet, before it is printed."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        return self._sn_preview_response(
            preview_sales_sheets(notices),
            title=', '.join(notices.mapped('name')),
            subtitle=request.env._('Sales Billing Sheet'),
            print_url='/sn_wsd_notice/delivery_notice/sales_sheet/prn?ids=%s'
                      % ','.join(str(notice.id) for notice in notices),
            print_label=request.env._('Print'))
