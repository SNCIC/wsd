from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.mrp_production_task_order_prn import render_task_orders


class MrpProductionTaskOrderPrn(SnPrnController):
    """ESC/P download of the production task order sheets.

    SNERP intercepts the download and sends the bytes unchanged to the RAW
    queue of the dot-matrix printer, as it does for the material issue sheets.
    """

    @http.route('/sn_wsd_report/mrp_production_task_order/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def mrp_production_task_order_prn(self, ids=None, production_ids=None,
                                      **kwargs):
        records = self._sn_prn_records(
            'mrp.production', ids or production_ids)
        return self._sn_prn_response(
            render_task_orders(records),
            self._sn_prn_filename('Production-Task-Order', records))
