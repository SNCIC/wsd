from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.delivery_notice_prn import render_delivery_notices


class DeliveryNoticePrn(SnPrnController):

    @http.route('/sn_wsd_notice/delivery_notice/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def delivery_notice_prn(self, ids=None, **kwargs):
        """ESC/P attachment of the consolidated delivery note, for the bridge."""
        notices = self._sn_prn_records('sn.delivery.notice', ids)
        data = render_delivery_notices(notices)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Delivery-Notice', notices))
