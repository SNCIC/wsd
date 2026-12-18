# -*- coding: utf-8 -*-
"""FQC stage extension: upload the meter verification record Excel.

The parsed result (header info + one entry per meter SN with all dynamic check
items) is stored in a single Json field: it is never searched row by row, it is
only archived and replayed on the form tab and the report.
"""

import base64

from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from .fqc_record_parser import FqcRecordParseError, parse_fqc_record_xlsx

FAIL_SN_SUMMARY_LIMIT = 10


def _render_result_html(env, data):
    """Render the parsed verification record as a form/report friendly table.

    Badge row for the header info + an Odoo-native-looking list, so the block
    blends with the rest of the form instead of looking like pasted HTML.
    """
    if not data:
        return ''
    headers = data.get('headers') or {}
    meters = data.get('meters') or []
    parts = []
    if headers:
        badges = ''.join(
            '<span class="badge rounded-pill text-bg-light border" '
            'style="font-weight:400; margin-right:4px;">%s: %s</span>'
            % (escape(k), escape(v))
            for k, v in headers.items()
        )
        parts.append('<p class="mb-2"><b>%s</b></p><div class="mb-3">%s</div>' % (
            env._('Verification Info'), badges))
    def _meter_row(meter):
        conclusion = meter.get('conclusion')
        if conclusion == 'pass':
            conclusion_html = '<span class="text-success">√</span>'
        elif conclusion == 'fail':
            conclusion_html = '<span class="text-danger">×</span>'
        else:
            conclusion_html = escape(meter.get('conclusion_raw') or '')
        items_html = '；'.join(
            '%s=<b>%s</b>' % (escape(item['name']), escape(item['value']))
            for item in meter.get('items', [])
            if item.get('value')
        )
        return '<tr class="o_data_row"><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            escape(meter.get('sn') or ''), conclusion_html, items_html)

    table_head = (
        '<table class="table table-sm table-hover mb-0">'
        '<thead><tr>'
        '<th style="width:180px;">%s</th><th style="width:60px;">%s</th><th>%s</th>'
        '</tr></thead><tbody>'
        % (env._('SN'), env._('Conclusion'), env._('Check Items'))
    )
    unmatched = [m for m in meters if not m.get('unit_matched')]
    matched = [m for m in meters if m.get('unit_matched')]
    if unmatched:
        parts.append(
            '<div class="alert alert-warning d-flex align-items-center gap-2 p-2 mb-2">'
            '<span>%s：%s</span></div>'
            % (env._('Not Matched'), len(unmatched))
        )
        parts.append('<div class="o_field_sn_fqc_table mb-3">')
        parts.append(table_head)
        parts.append(''.join(_meter_row(m) for m in unmatched))
        parts.append('</tbody></table></div>')
    if matched:
        # Matched meters are not replayed on screen: their full Excel-style
        # sheet lives in the PDF report (Print > FQC Verification Record).
        parts.append(
            '<p class="text-muted mb-0">%s（%s）：%s</p>'
            % (env._('Matched Meters'), len(matched), env._(
                'see the PDF report for the full sheet'))
        )
    return ''.join(parts)


def _render_excel_report(env, columns, meters, printable=False):
    """Replay the original verification-record sheet as an HTML report.

    ``columns`` holds the stacked item names ("/"-joined); they are split back
    into levels and merged horizontally (same token on consecutive columns) and
    vertically (same token stacked in one column) to mirror the Excel header.
    ``printable`` switches to self-contained black-border styling for the PDF
    report (backend CSS does not load there).
    """
    if printable:
        cell_style = ('style="border:1px solid #111; padding:2px 3px; '
                      'font-size:8px; white-space:nowrap; text-align:center;"')
        first_col_style = ('style="border:1px solid #111; padding:2px 3px; '
                           'font-size:8px; white-space:nowrap; text-align:left;"')
        table_open = ('<table style="width:100%; border-collapse:collapse; '
                      'font-family:SimSun, serif; color:#111;">')
        head_cell = lambda attrs, text: '<th %s %s>%s</th>' % (cell_style, attrs, text)
    else:
        table_open = '<table class="table table-sm table-hover mb-0">'
        head_cell = lambda attrs, text: '<th%s>%s</th>' % (attrs, text)
    levels = [name.split('/') for name in columns]
    depth = max(len(tokens) for tokens in levels)
    grid = [
        [tokens[level] if level < len(tokens) else '' for tokens in levels]
        for level in range(depth)
    ]

    covered = set()
    head_rows = []
    for level in range(depth):
        row_cells = []
        col = 0
        while col < len(columns):
            if (level, col) in covered:
                col += 1
                continue
            value = grid[level][col]
            if not value:
                col += 1
                continue
            rowspan, colspan = 1, 1
            while level + rowspan < depth and grid[level + rowspan][col] == value:
                rowspan += 1
            while col + colspan < len(columns) and grid[level][col + colspan] == value:
                colspan += 1
            for down in range(1, rowspan):
                covered.add((level + down, col))
            row_cells.append(head_cell(
                '%s%s' % (
                    ' colspan="%d"' % colspan if colspan > 1 else '',
                    ' rowspan="%d"' % rowspan if rowspan > 1 else '',
                ),
                escape(value),
            ))
            col += colspan
        head_rows.append(''.join(row_cells))
    head = (
        '<thead>'
        '<tr>%s%s%s</tr>%s</thead>'
        % (
            head_cell('rowspan="%d"' % depth, escape(env._('Asset SN'))),
            head_cell('rowspan="%d"' % depth, escape(env._('Conclusion'))),
            head_rows[0] if head_rows else '',
            ''.join('<tr>%s</tr>' % r for r in head_rows[1:]),
        )
    )
    body_rows = []
    for meter in meters:
        conclusion = meter.get('conclusion')
        if conclusion == 'pass':
            conclusion_html = '<span class="text-success">√</span>' if not printable else '√'
        elif conclusion == 'fail':
            conclusion_html = '<span class="text-danger">×</span>' if not printable else '×'
        else:
            conclusion_html = escape(meter.get('conclusion_raw') or '')
        values = ''.join(
            '<td %s>%s</td>' % (cell_style if printable else '',
                                escape(item.get('value') or ''))
            for item in meter.get('items', [])
        )
        sn_cell = ('<td %s>%s</td>' % (first_col_style, escape(meter.get('sn') or ''))
                   if printable else '<td>%s</td>' % escape(meter.get('sn') or ''))
        conclusion_cell = ('<td %s>%s</td>' % (cell_style, conclusion_html)
                           if printable else '<td>%s</td>' % conclusion_html)
        body_rows.append(
            '<tr class="o_data_row">%s%s%s</tr>' % (sn_cell, conclusion_cell, values)
        )
    if printable:
        return '%s%s<tbody>%s</tbody></table>' % (table_open, head, ''.join(body_rows))
    return (
        '<div class="o_field_sn_fqc_table o_field_sn_fqc_report">'
        '<table class="table table-sm table-hover mb-0">%s<tbody>%s</tbody></table></div>'
        % (head, ''.join(body_rows))
    )


class QmsInspection(models.Model):
    _inherit = 'qms.inspection'

    sn_fqc_file = fields.Binary(
        string='Verification Record File',
        attachment=True,
        help='Verification bench export (.xlsx, one row per meter).',
    )
    sn_fqc_filename = fields.Char(string='File Name')
    sn_fqc_data = fields.Json(
        string='Verification Record Data',
        copy=False,
        help=('Parsed verification record: header info + per-meter check items. '
              'Archive-only, rendered on the form tab and the report.'),
    )
    sn_fqc_has_data = fields.Boolean(compute='_compute_sn_fqc_helpers')
    sn_fqc_fail_sns = fields.Text(compute='_compute_sn_fqc_helpers')
    sn_fqc_result_html = fields.Html(
        compute='_compute_sn_fqc_helpers',
        sanitize=True,
        sanitize_tags=False,
    )
    sn_fqc_total = fields.Integer(string='Meters', compute='_compute_sn_fqc_stats', store=True)
    sn_fqc_pass = fields.Integer(string='Pass Meters', compute='_compute_sn_fqc_stats', store=True)
    sn_fqc_fail = fields.Integer(string='Fail Meters', compute='_compute_sn_fqc_stats', store=True)
    sn_fqc_unmatched = fields.Integer(
        string='Unmatched SN', compute='_compute_sn_fqc_stats', store=True,
        help='Meters whose SN did not match any tracked unit.',
    )

    @api.depends('sn_fqc_data')
    def _compute_sn_fqc_stats(self):
        for insp in self:
            meters = (insp.sn_fqc_data or {}).get('meters') or []
            insp.sn_fqc_total = len(meters)
            insp.sn_fqc_pass = sum(1 for m in meters if m.get('conclusion') == 'pass')
            insp.sn_fqc_fail = sum(1 for m in meters if m.get('conclusion') == 'fail')
            insp.sn_fqc_unmatched = sum(1 for m in meters if not m.get('unit_matched'))

    def _compute_sn_fqc_helpers(self):
        for insp in self:
            meters = (insp.sn_fqc_data or {}).get('meters') or []
            fail_sns = [m['sn'] for m in meters if m.get('conclusion') == 'fail']
            if len(fail_sns) > FAIL_SN_SUMMARY_LIMIT:
                fail_sns = fail_sns[:FAIL_SN_SUMMARY_LIMIT] + ['...']
            insp.sn_fqc_has_data = bool(meters)
            insp.sn_fqc_fail_sns = '\n'.join(fail_sns)
            insp.sn_fqc_result_html = _render_result_html(self.env, insp.sn_fqc_data)

    def write(self, vals):
        """Completed inspections keep their unit list (SN evidence) immutable."""
        if 'unit_ids' in vals:
            for insp in self.filtered(lambda i: i.state in ('done', 'cancelled')):
                current = set(insp.unit_ids.ids)
                remaining = set(current)
                for cmd in vals['unit_ids']:
                    op = cmd[0]
                    if op == Command.SET:
                        remaining = set(cmd[2])
                    elif op == Command.CLEAR:
                        remaining = set()
                    elif op == Command.UNLINK:
                        remaining.discard(cmd[1])
                    elif op == Command.DELETE:
                        remaining.discard(cmd[1])
                    elif op == Command.LINK:
                        remaining.add(cmd[1])
                if remaining != current:
                    raise UserError(_(
                        'Inspection %s is closed: its units (SNs) cannot be removed.',
                        insp.code,
                    ))
        return super().write(vals)

    # Rough printable width budget of one landscape A4 page, in characters of
    # the 8px report font (the SN + conclusion columns are always present).
    _SN_FQC_REPORT_PAGE_CHARS = 130

    def sn_fqc_report_html(self):
        """Printable Excel-style sheet of every parsed meter, for the PDF report.

        Wide templates cannot scroll on paper, so the sheet is printed the way
        Excel does it: every page repeats the SN + conclusion columns and a
        chunk of check-item columns with their full stacked header.
        """
        self.ensure_one()
        data = self.sn_fqc_data or {}
        columns = data.get('columns')
        meters = data.get('meters') or []
        if not columns or not meters:
            return Markup('')
        # printable width per column ~ its widest header cell / value
        widths = [
            max(len(name.split('/')[-1]), 6)
            for name in columns
        ]
        chunks = []
        current, budget = [], self._SN_FQC_REPORT_PAGE_CHARS
        for idx, name in enumerate(columns):
            if current and budget - widths[idx] < 0:
                chunks.append(current)
                current, budget = [], self._SN_FQC_REPORT_PAGE_CHARS
            current.append(idx)
            budget -= widths[idx]
        if current:
            chunks.append(current)
        pages = []
        for chunk in chunks:
            chunk_columns = [columns[i] for i in chunk]
            chunk_meters = [
                dict(meter, items=[meter['items'][i] for i in chunk])
                for meter in meters
            ]
            pages.append(_render_excel_report(
                self.env, chunk_columns, chunk_meters, printable=True))
        separator = ('<div style="page-break-after: always;"></div>')
        return Markup(separator.join(pages))

    def action_upload_and_parse(self):
        """Parse the uploaded verification record workbook into the Json field."""
        self.ensure_one()
        if self.stage != 'fqc':
            raise UserError(_('Verification record upload is only available on FQC inspections.'))
        if self.state in ('done', 'cancelled'):
            raise UserError(_('Inspection %s is already closed.', self.code))
        if not self.sn_fqc_file:
            raise UserError(_('Please select the verification record .xlsx file first.'))
        try:
            data = parse_fqc_record_xlsx(base64.b64decode(self.sn_fqc_file))
        except FqcRecordParseError as exc:
            raise UserError(str(exc)) from exc
        self._sn_fqc_match_units(data['meters'])
        matched_unit_ids = [m['unit_id'] for m in data['meters'] if m.get('unit_id')]
        self.write({
            'sn_fqc_data': data,
            'total_qty': len(data['meters']),
            'unit_ids': [(6, 0, matched_unit_ids)],
        })
        return True

    def _sn_fqc_match_units(self, meters):
        """Link each meter asset number to its tracked unit.

        The verification bench exports the *nameplate* code (铭牌码 =
        ``mes.unit.external_sn``), which is bound 1:1 to the internal SN
        (``mes.unit.sn``).  Matching goes by nameplate first, internal SN as a
        fallback; a match also carries the bound internal SN for display.
        Unmatched meters are only flagged, never blocked.
        """
        all_sns = {m['sn'] for m in meters if m.get('sn')}
        units = self.env['mes.unit'].sudo().search(
            ['|', ('sn', 'in', list(all_sns)), ('external_sn', 'in', list(all_sns))],
        ) if all_sns else self.env['mes.unit']
        by_sn = {u.sn: u for u in units}
        by_external = {u.external_sn: u for u in units if u.external_sn}
        for meter in meters:
            # Nameplate code is the primary key of the verification record.
            unit = by_external.get(meter['sn']) or by_sn.get(meter['sn'])
            meter['unit_matched'] = bool(unit)
            meter['unit_id'] = unit.id if unit else False
            meter['unit_sn'] = unit.sn if unit else ''
        return meters

    def action_submit_result(self):
        """FQC inspections carrying a parsed verification record are judged from
        its conclusion column alone (any ✗ meter -> fail); others behave as before."""
        fqc_records = self.filtered(
            lambda i: i.stage == 'fqc' and (i.sn_fqc_data or {}).get('meters')
        )
        super(QmsInspection, self - fqc_records).action_submit_result()
        now = fields.Datetime.now()
        for insp in fqc_records:
            if insp.state in ('done', 'cancelled'):
                raise UserError(_('Inspection %s is already closed.', insp.code))
            meters = insp.sn_fqc_data['meters']
            verdict = 'fail' if any(m.get('conclusion') == 'fail' for m in meters) else 'pass'
            insp.write({
                'result': verdict,
                'state': 'done',
                'inspected_at': now,
                'inspector_id': self.env.user.id,
            })
            insp._on_inspection_completed()
