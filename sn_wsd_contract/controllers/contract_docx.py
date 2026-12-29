"""Download of the editable Word copy of the sales contracts.

The Word contract is not a report action of the module: it is streamed by this
route, called by the button of the sale order and by the server action bound to
the order list. The file carries the same page geometry and the same wording as
the printed contract (see ``report/sale_contract_docx.py``).
"""

from werkzeug.exceptions import BadRequest, NotFound

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.http.stream import content_disposition
from odoo.tools import osutil

DOCX_MIMETYPE = ('application/vnd.openxmlformats-officedocument'
                 '.wordprocessingml.document')


class SnSaleContractDocx(http.Controller):
    """Stream the .docx contract of the selected sales orders."""

    @http.route('/sn_wsd_contract/contract/docx', type='http', auth='user',
                methods=['GET'])
    def sale_contract_docx(self, order_ids=None, **kwargs):
        identifiers = [int(token) for token in str(order_ids or '').split(',')
                       if token.strip().isdigit()]
        if not identifiers:
            raise BadRequest("No sales order to export")
        orders = request.env['sale.order'].browse(identifiers).exists()
        if not orders:
            raise NotFound()
        orders.check_access('read')
        try:
            from ..report.sale_contract_docx import build_sale_contract_docx
        except ImportError:
            raise UserError(request.env._(
                "The Word export requires the python-docx library. Install it "
                "on the server: pip install python-docx"))
        content = build_sale_contract_docx(orders)
        if len(orders) == 1:
            name = 'Sales Contract - %s.docx' % (
                orders.contract_number or orders.name)
        else:
            name = 'Sales Contracts.docx'
        return request.make_response(content, headers=[
            ('Content-Type', DOCX_MIMETYPE),
            ('Content-Disposition', content_disposition(
                osutil.clean_filename(name))),
        ])
