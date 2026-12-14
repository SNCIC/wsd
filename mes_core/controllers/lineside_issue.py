# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import http
from odoo.http import request

from ..models.mrp_lineside_issue_export import (
    build_lineside_issue_xlsx,
    lineside_issue_filename,
)


class LinesideIssueController(http.Controller):
    """Download the lineside issue lines of a manufacturing order."""

    @http.route(
        '/mes_core/lineside_issue/<int:production_id>/lineside_issue.xlsx',
        type='http', auth='user')
    def lineside_issue_xlsx(self, production_id, **kwargs):
        production = request.env['mrp.production'].browse(production_id)
        production.check_access('read')
        data = build_lineside_issue_xlsx(production, request.env)
        return request.make_response(
            data,
            headers=[
                ('Content-Type',
                 'application/vnd.openxmlformats-officedocument.'
                 'spreadsheetml.sheet'),
                ('Content-Disposition',
                 http.content_disposition(
                     lineside_issue_filename(production))),
                ('Content-Length', len(data)),
            ],
        )
