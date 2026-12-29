"""Download of the editable Word reports and of the batch contract PDFs.

``/report/download`` of the web client only knows the PDF and the text
conversions, so the office document of the module is streamed by this route:
the handler registered in ``static/src/js/office_report_handler.js`` posts the
name of the report action and the identifiers of the selected records here.
The purchase contract PDF reports are also streamed here when several orders
are selected: each order is rendered to its own PDF and the files are packed
in a ZIP archive instead of being merged into a single PDF.
"""

import io
import json
import os
import zipfile

from werkzeug.exceptions import BadRequest

from odoo import http
from odoo.http import request
from odoo.http.stream import content_disposition
from odoo.tools import osutil
from odoo.tools.safe_eval import safe_eval, time

MIMETYPES = {
    'docx': 'application/vnd.openxmlformats-officedocument'
            '.wordprocessingml.document',
}

# Purchase contract reports that are downloaded as one PDF per order when
# several orders are selected.
CONTRACT_PDF_REPORT_NAMES = frozenset((
    'sn_wsd_purchase.report_purchase_contract',
    'sn_wsd_purchase.report_purchase_contract_default',
))


class SnOfficeReportDownload(http.Controller):
    """Stream the .docx reports of the purchase contracts."""

    @http.route('/sn_wsd_purchase/report/office_download', type='http',
                auth='user', methods=['POST'])
    def office_download(self, data=None, context=None, **kwargs):
        report_name, report_type, res_ids = self._parse_request(data)
        # Same context handling as the download route of the web client:
        # the language and the allowed companies of the user must reach the
        # rendering, the labels are translated with them.
        self._apply_context(context)
        reports = request.env['ir.actions.report']
        report = reports._get_report_from_name(report_name)
        if not report or report.report_type != report_type:
            raise BadRequest("Unknown %s report: %s" % (report_type, report_name))
        docs = request.env[report.model].browse(res_ids)
        docs.check_access('read')
        content, extension = reports._render(report_name, res_ids)
        filename = '%s.%s' % (report.name, extension)
        if report.print_report_name and len(docs) == 1:
            filename = '%s.%s' % (
                safe_eval(report.print_report_name, {'object': docs, 'time': time}),
                extension)
        filename = osutil.clean_filename(filename)
        return request.make_response(content, headers=[
            ('Content-Type', MIMETYPES[extension]),
            ('Content-Disposition', content_disposition(filename)),
        ])

    @http.route('/sn_wsd_purchase/report/contract_pdf_download', type='http',
                auth='user', methods=['POST'])
    def contract_pdf_download(self, data=None, context=None, **kwargs):
        """Stream one PDF per selected order inside a ZIP archive."""
        report_name, report_type, res_ids = self._parse_request(
            data, {'qweb-pdf'})
        self._apply_context(context)
        if report_name not in CONTRACT_PDF_REPORT_NAMES:
            raise BadRequest("Unsupported report: %s" % report_name)
        reports = request.env['ir.actions.report']
        report = reports._get_report_from_name(report_name)
        if not report or report.report_type != report_type:
            raise BadRequest("Unknown %s report: %s" % (report_type, report_name))
        docs = request.env[report.model].browse(res_ids)
        docs.check_access('read')
        archive = io.BytesIO()
        used_names = set()
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for doc in docs:
                content, extension = reports._render(report_name, doc.ids)
                filename = self._document_filename(report, doc, extension)
                bundle.writestr(
                    self._unique_filename(filename, used_names), content)
        filename = osutil.clean_filename('%s.zip' % report.name)
        return request.make_response(archive.getvalue(), headers=[
            ('Content-Type', 'application/zip'),
            ('Content-Disposition', content_disposition(filename)),
        ])

    @staticmethod
    def _apply_context(context):
        if not context:
            return
        try:
            request.update_context(**json.loads(context))
        except (TypeError, ValueError):
            raise BadRequest("Invalid context")

    @staticmethod
    def _document_filename(report, doc, extension):
        filename = '%s.%s' % (report.name, extension)
        if report.print_report_name:
            filename = '%s.%s' % (
                safe_eval(report.print_report_name, {'object': doc, 'time': time}),
                extension)
        return osutil.clean_filename(filename)

    @staticmethod
    def _unique_filename(filename, used_names):
        candidate = filename
        stem, extension = os.path.splitext(filename)
        index = 2
        while candidate in used_names:
            candidate = '%s (%s)%s' % (stem, index, extension)
            index += 1
        used_names.add(candidate)
        return candidate

    @staticmethod
    def _parse_request(data, allowed_types=None):
        """Read ``[report_name, report_type, ids]`` out of the posted payload."""
        if allowed_types is None:
            allowed_types = MIMETYPES
        try:
            payload = json.loads(data or '[]')
        except (TypeError, ValueError):
            raise BadRequest("Invalid report request")
        if not isinstance(payload, list) or len(payload) != 3:
            raise BadRequest("Invalid report request")
        report_name, report_type, res_ids = payload
        if report_type not in allowed_types:
            raise BadRequest("Unsupported report type: %s" % report_type)
        identifiers = [int(token) for token in str(res_ids).split(',')
                       if token.strip().isdigit()]
        if not identifiers:
            raise BadRequest("No record to export")
        return report_name, report_type, identifiers
