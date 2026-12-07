from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.mes_issue_prn import render_mes_issue_details, render_mes_issues


class MesMaterialPrn(SnPrnController):
    """ESC/P downloads of the material issue sheets.

    The sheets are printed from the transfer form and from the print actions
    of the details list: the actions of ``sn.prn.mixin`` name the selection
    ``ids``, the form buttons and the bridge use the identifier of the model,
    so every route takes both.

    The retired MES module served the same sheets under ``/sn_wsd_mrp``; the
    routes are kept as aliases because the print bridge of a workstation may
    still name them.
    """

    def _sn_render_mes_issues(self, ids, detail=False):
        pickings = self._sn_prn_records('stock.picking', ids)
        data = (render_mes_issue_details(pickings) if detail
                else render_mes_issues(pickings))
        prefix = 'Material-Issue-Detail' if detail else 'Material-Issue'
        return self._sn_prn_response(
            data, self._sn_prn_filename(prefix, pickings))

    @http.route('/sn_wsd_stock/mes_issue/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def mes_issue_prn(self, picking_id=None, picking_ids=None, ids=None,
                      **kwargs):
        return self._sn_render_mes_issues(
            picking_ids or picking_id or ids)

    @http.route('/sn_wsd_stock/mes_issue_detail/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def mes_issue_detail_prn(self, picking_id=None, picking_ids=None,
                             ids=None, **kwargs):
        return self._sn_render_mes_issues(
            picking_ids or picking_id or ids, detail=True)

    @http.route('/sn_wsd_mrp/mes_issue/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def legacy_mes_issue_prn(self, picking_id=None, picking_ids=None, ids=None,
                             **kwargs):
        return self._sn_render_mes_issues(
            picking_ids or picking_id or ids)

    @http.route('/sn_wsd_mrp/mes_issue_detail/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def legacy_mes_issue_detail_prn(self, picking_id=None, picking_ids=None,
                                    ids=None, **kwargs):
        return self._sn_render_mes_issues(
            picking_ids or picking_id or ids, detail=True)
