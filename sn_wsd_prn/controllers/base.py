import base64
import io

from markupsafe import escape

from odoo import http
from odoo.http import request
from werkzeug.exceptions import BadRequest

# The stream is ESC/P, not a document a browser can show: the RAW queue of the
# printer takes the bytes as they are.
PRN_CONTENT_TYPE = 'application/octet-stream'

# Records of one print job. A sheet is about 120 kB of graphics data, and the
# bridge hands the buffer to the spooler as a whole: the batch stays in a size
# a print queue takes without complaint.
MAX_RECORDS = 50

# Page the browser shows before the sheet is sent to the printer: the bands are
# the rasters of the print stream itself, at their size on the paper, so the
# preview and the printed sheet cannot drift apart.
PREVIEW_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<title>%(title)s</title>
<style>
  body { margin: 0; padding: 0; background: #eef1f5;
         font-family: system-ui, sans-serif; color: #222; }
  .bar { position: sticky; top: 0; z-index: 2; display: flex; gap: 14px;
         align-items: baseline; padding: 8px 16px; background: #fff;
         border-bottom: 1px solid #ccd2da; font-size: 14px; }
  .bar b { font-size: 15px; }
  .bar a { color: #7c3aed; font-weight: 600; text-decoration: none; }
  .bar .hint { color: #667; }
  .sheet { display: block; width: 200mm; height: auto; margin: 12px auto;
           background: #fff; border: 1px solid #b6bdc8;
           box-shadow: 0 1px 5px rgba(0, 0, 0, .22); }
</style>
</head>
<body>
<div class="bar">
  <b>%(title)s</b>
  <span class="hint">%(subtitle)s</span>
  <a href="%(print_url)s">%(print_label)s</a>
</div>
%(sheets)s
</body>
</html>
"""


class SnPrnController(http.Controller):
    """Plumbing shared by the dot-matrix endpoints of the modules.

    Every sheet is handed out the same way: the identifiers of one record or of
    a selection are read from the query string, the records are browsed and
    their read right is checked, and the bytes of the sheets are returned as an
    attachment with its length, which the bridge needs to hand the buffer to
    the spooler in one piece.
    """

    def _sn_prn_records(self, model_name, ids):
        """Records of one identifier or of a comma separated selection."""
        try:
            record_ids = [int(value) for value in str(ids or '').split(',')
                          if value.strip()]
        except (TypeError, ValueError):
            raise request.not_found()
        if not record_ids:
            raise request.not_found()
        if len(record_ids) > MAX_RECORDS:
            raise BadRequest('Too many records in one print job: %s at most.'
                             % MAX_RECORDS)
        records = request.env[model_name].browse(record_ids).exists()
        if len(records) != len(record_ids):
            raise request.not_found()
        records.check_access('read')
        return records

    def _sn_prn_filename(self, prefix, records):
        """Name of the attachment: a selection names its first record."""
        if len(records) == 1:
            return '%s-%s.prn' % (prefix, _clean_name(records, 0))
        return '%s-%s-%s.prn' % (prefix, len(records), _clean_name(records, 0))

    def _sn_prn_response(self, data, filename):
        """Attachment the bridge sends unchanged to the printer queue."""
        return request.make_response(
            data,
            headers=[
                ('Content-Type', PRN_CONTENT_TYPE),
                ('Content-Disposition',
                 'attachment; filename="%s"' % filename),
                # The bridge hands the length of the buffer to the spooler: a
                # chunked response would be refused by a printer queue.
                ('Content-Length', str(len(data))),
                ('Cache-Control', 'no-store'),
            ])

    def _sn_preview_response(self, images, title, subtitle='',
                             print_url=None, print_label='Print'):
        """Page showing the bands of the sheet, at their size on the paper.

        The bands are the rasters the ESC/P stream is built from, encoded as
        PNG: the browser shows exactly the dots the printer receives, and the
        print link hands the same recording to the bridge.
        """
        sheets = []
        for image in images:
            buffer = io.BytesIO()
            image.save(buffer, format='PNG')
            encoded = base64.b64encode(buffer.getvalue()).decode()
            sheets.append(
                '<img class="sheet" alt="" src="data:image/png;base64,%s"/>'
                % encoded)
        page = PREVIEW_PAGE % {
            'title': escape(title),
            'subtitle': escape(subtitle),
            'print_url': escape(print_url or '#'),
            'print_label': escape(print_label),
            'sheets': '\n'.join(sheets),
        }
        return request.make_response(
            page,
            headers=[('Content-Type', 'text/html; charset=utf-8'),
                     ('Cache-Control', 'no-store')])


def _clean_name(records, index):
    """Name of a record, without the slashes of a transfer reference."""
    record = records[index]
    return str(record.name or record.id).replace('/', '-')
