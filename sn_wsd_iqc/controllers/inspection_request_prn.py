# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.inspection_request_prn import render_inspection_request


class SnIqcInspectionRequestPrn(SnPrnController):
    """ESC/P sheet of the incoming inspection request."""

    @http.route('/sn_wsd_iqc/inspection_request/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def inspection_request_prn(self, ids=None, **kwargs):
        pickings = self._sn_prn_records('stock.picking', ids)
        data = b''.join(
            render_inspection_request(picking) for picking in pickings)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Inspection-Request', pickings))
