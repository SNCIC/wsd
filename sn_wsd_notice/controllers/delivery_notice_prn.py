from odoo import http
from odoo.http import request

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.delivery_notice_prn import (
    preview_delivery_notices, render_delivery_notices)


class DeliveryNoticePrn(SnPrnController):

    @http.route('/sn_wsd_notice/delivery_notice/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def delivery_notice_prn(self, ids=None, **kwargs):
        """ESC/P attachment of the consolidated delivery note, for the bridge."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        data = render_delivery_notices(notices)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Delivery-Notice', notices))

    @http.route('/sn_wsd_notice/delivery_notice/preview',
                type='http', auth='user', methods=['GET'], csrf=False)
    def delivery_notice_preview(self, ids=None, **kwargs):
        """Preview of the consolidated sheet, before it is printed."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        return self._sn_preview_response(
            preview_delivery_notices(notices),
            title=', '.join(notices.mapped('name')),
            subtitle=request.env._('Sales Delivery Note'),
            print_url='/sn_wsd_notice/delivery_notice/prn?ids=%s'
                      % ','.join(str(notice.id) for notice in notices),
            print_label=request.env._('Print'))
