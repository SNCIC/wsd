# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import http
from odoo.http import request

from ..models.mes_smt_slot_import import build_slot_template_bytes

TEMPLATE_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class MesSmtSlotImportController(http.Controller):
    """Serve the generated feeder-slot table template."""

    @http.route('/mes_smt/slot_import/template.xlsx', type='http', auth='user')
    def slot_import_template(self, **kwargs):
        data = build_slot_template_bytes()
        return request.make_response(
            data,
            headers=[
                ('Content-Type', TEMPLATE_MIME),
                ('Content-Disposition', http.content_disposition('smt_slot_table_template.xlsx')),
                ('Content-Length', len(data)),
            ],
        )
