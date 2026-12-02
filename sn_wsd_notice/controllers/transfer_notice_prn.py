from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.transfer_notice_prn import render_transfer_notices


class TransferNoticePrn(SnPrnController):

    @http.route('/sn_wsd_notice/transfer_notice/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def transfer_notice_prn(self, ids=None, **kwargs):
        """ESC/P attachment of the consolidated transfer notice, for the bridge."""
        notices = self._sn_prn_records('sn.transfer.notice', ids)
        data = render_transfer_notices(notices)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Transfer-Notice', notices))
