# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Feeder-slot table import for mes.smt.program.

Upstream workflow: the offline programming software (or an engineer) produces a
feeder slot table as .xlsx or .csv with Chinese (or English) headers. The
wizard ``mes.smt.slot.import.wizard`` lets the process engineer attach that
file to an existing SMT program, preview the parsed rows against product
master data, then write the slots in one shot (replace or merge by slot no.).
"""

import base64
import csv
import io
import re

from odoo import Command, _, fields, models
from odoo.exceptions import UserError
from odoo.tools import html_escape

HEADER_SCAN_LIMIT = 15

# Canonical Chinese headers used for the downloadable template (all of them
# are recognized by the parser's synonym table).
TEMPLATE_HEADERS = ('站位', '飞达类型', '料号', '替代料', '位号', '用量')

_TEMPLATE_GUIDE_ROWS = (
    ('站位', '必填', '站位/槽位号，同一程序内不可重复；带前导零（如 01）时请将该列设为文本格式'),
    ('飞达类型', '选填', '如 8mm / 12mm / Tray；工位严格模式下会与飞达台账类型比对'),
    ('料号', '必填', '物料编码（或条码），必须已存在于物料主数据'),
    ('替代料', '选填', '多个替代料号用逗号或斜杠分隔，均须已存在于物料主数据'),
    ('位号', '选填', '电路板位号，如 C1-C4'),
    ('用量', '选填', '单板用量，留空默认 1'),
)


def build_slot_template_bytes():
    """Build the .xlsx slot-table template (header + example + guide sheet)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '站位表'
    sheet.append(list(TEMPLATE_HEADERS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.append(['01', '8mm', 'R-100NF', 'R-100NF-B', 'C1-C4', 4])
    sheet.append(['02', '12mm', 'R-10K', '', 'R5', 1])
    for index, width in enumerate((8, 10, 16, 22, 14, 8), start=1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = width

    guide = workbook.create_sheet('填表说明')
    guide.append(['列名', '必填', '说明'])
    for cell in guide[1]:
        cell.font = Font(bold=True)
    for row in _TEMPLATE_GUIDE_ROWS:
        guide.append(list(row))
    guide.column_dimensions['A'].width = 10
    guide.column_dimensions['B'].width = 8
    guide.column_dimensions['C'].width = 70

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

# Strict column synonyms, per target field, in priority order (first field that
# claims a column wins, each column is used at most once).
_COLUMN_SYNONYMS = {
    'slot_no': (
        '站位号', '站位编号', '站位', '槽位号', '槽位', '飞达站位号', '飞达站位',
        'slotno', 'slot', 'feederno', 'feeder',
    ),
    'product': (
        '物料编码', '物料代码', '物料编号', '物料号', '料号编码', '料号', '主料号',
        '主料', '部品', 'partno', 'partnumber', 'part', 'component', 'materialcode',
        'material', 'itemno', 'item', 'code',
    ),
    'feeder_type': (
        '飞达类型', '飞达规格', '飞达型号', '站位类型', 'feeder类型', 'feeder规格',
        'feedertype',
    ),
    'designators': ('位号列表', '位号', 'designators', 'designator', 'refdes', 'ref'),
    'qty_per_board': (
        '单板用量', '每板用量', '用量/板', '单只用量', '用量', '数量', 'quantity',
        'qty', 'pcs',
    ),
    'substitutes': (
        '替代料号', '替代料编码', '替代物料', '替代料', '替代', 'substitutes',
        'substitute', 'alternate',
    ),
}

# Generic fallbacks, applied only to still-unmapped columns/fields.
_GENERIC_SYNONYMS = {
    'feeder_type': ('类型', '规格', 'type', 'spec'),
}

_SUBSTITUTE_SPLIT = re.compile(r'[,，;；、/]+')

_REQUIRED_FIELDS = ('slot_no', 'product')


def _norm_header(value):
    """Normalize a header cell so that '站位号', 'Slot No' and '站位：' all match."""
    text = str(value or '').strip().lower()
    return re.sub(r'[\s　:：/\\|\-_*#（）()【】\[\]<>]+', '', text)


def _cell_str(value):
    """Stringify a cell value keeping integral slot numbers clean ('12', not '12.0')."""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode_csv(data):
    """Decode CSV bytes: Excel exports Chinese CSV as UTF-8 (BOM) or GB18030."""
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UserError(_(
        'Unsupported file encoding. Please re-save the CSV as UTF-8 or GB18030.'
    ))


def _parse_table(data, filename):
    """Parse an uploaded slot table into rows + column mapping + row errors.

    Returns a dict with: source, header_row (1-based file row), mapping
    (column header -> field), rows (list of dicts with 'row' = 1-based file
    row) and errors (list of dicts with row + message).
    """
    ext = (filename or '').lower().rsplit('.', 1)[-1] if filename else ''
    if ext == 'xlsx':
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheet = workbook.active
        raw_rows = [
            [_cell_str(cell) for cell in row]
            for row in sheet.iter_rows(values_only=True)
        ]
        source = sheet.title or 'Sheet'
        workbook.close()
    elif ext in ('csv', 'txt'):
        text = _decode_csv(data)
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        raw_rows = [
            [_cell_str(cell) for cell in row]
            for row in csv.reader(io.StringIO(text), dialect)
        ]
        source = _('CSV')
    else:
        raise UserError(_(
            'Unsupported file type "%(ext)s". Please upload an .xlsx or .csv slot table.',
            ext=ext or '?',
        ))

    # -- locate the header row -------------------------------------------------
    header_idx = None
    best_score = 0
    for idx, row in enumerate(raw_rows[:HEADER_SCAN_LIMIT]):
        fields_hit = set()
        for cell in row:
            norm = _norm_header(cell)
            for field_name, synonyms in _COLUMN_SYNONYMS.items():
                if norm and norm in synonyms:
                    fields_hit.add(field_name)
        if not ({'slot_no', 'product'} & fields_hit):
            continue
        if len(fields_hit) > best_score:
            best_score = len(fields_hit)
            header_idx = idx
    if header_idx is None or best_score < 2:
        raise UserError(_(
            'No header row found. The first %(limit)s rows must contain a header '
            'with at least a slot column and a product column (e.g. Slot No. / Part Number).',
            limit=HEADER_SCAN_LIMIT,
        ))

    # -- map columns to fields (strict pass, then generic leftovers) ----------
    header = raw_rows[header_idx]
    mapping = {}
    field_by_col = {}
    used_cols = set()
    for field_name, synonyms in _COLUMN_SYNONYMS.items():
        for col, cell in enumerate(header):
            if col in used_cols:
                continue
            if _norm_header(cell) in synonyms:
                mapping[cell.strip()] = field_name
                field_by_col[col] = field_name
                used_cols.add(col)
                break
    for field_name, synonyms in _GENERIC_SYNONYMS.items():
        if field_name in field_by_col.values():
            continue
        for col, cell in enumerate(header):
            if col in used_cols:
                continue
            if _norm_header(cell) in synonyms:
                mapping[cell.strip()] = field_name
                field_by_col[col] = field_name
                used_cols.add(col)
                break

    # -- read data rows (keep the true 1-based file row for error reports) ----
    errors = []
    rows = []
    seen_slots = {}
    for offset, row in enumerate(raw_rows[header_idx + 1:]):
        values = {target: _cell_str(row[col]) if col < len(row) else ''
                  for col, target in field_by_col.items()}
        if not any(values.values()):
            continue
        file_row = header_idx + 2 + offset
        values['row'] = file_row
        if not values.get('slot_no'):
            errors.append({'row': file_row, 'message': _('missing slot no.')})
            continue
        if not values.get('product'):
            errors.append({'row': file_row, 'slot': values['slot_no'],
                           'message': _('missing product code')})
            continue
        if values['slot_no'] in seen_slots:
            errors.append({
                'row': file_row,
                'slot': values['slot_no'],
                'message': _('duplicate slot no. (first seen on row %s)', seen_slots[values['slot_no']]),
            })
            continue
        seen_slots[values['slot_no']] = file_row

        qty = values.get('qty_per_board') or ''
        if qty:
            try:
                values['qty_per_board'] = float(qty)
            except ValueError:
                errors.append({
                    'row': file_row,
                    'slot': values['slot_no'],
                    'message': _('invalid quantity "%s"', qty),
                })
                continue
        else:
            values['qty_per_board'] = 1.0
        values['substitutes'] = [
            token for token in _SUBSTITUTE_SPLIT.split(values.get('substitutes') or '') if token
        ]
        rows.append(values)

    return {
        'source': source,
        'header_row': header_idx + 1,
        'mapping': mapping,
        'rows': rows,
        'errors': errors,
    }


class MesSmtSlotImportWizard(models.TransientModel):
    """Wizard: import a feeder slot table (.xlsx/.csv) into one SMT program."""

    _name = 'mes.smt.slot.import.wizard'
    _description = 'MES SMT Feeder Slot Import Wizard'

    program_id = fields.Many2one(
        'mes.smt.program',
        string='SMT Program',
        required=True,
        ondelete='cascade',
    )
    import_mode = fields.Selection(
        [
            ('replace', 'Replace all existing slots'),
            ('merge', 'Merge by slot no.'),
        ],
        string='Import Mode',
        default='replace',
        required=True,
        help='Replace clears the program slots first. Merge updates slots whose '
             'number already exists and creates the others.',
    )
    file = fields.Binary(string='Slot Table File', attachment=False)
    file_name = fields.Char(string='File Name')
    report_html = fields.Html(string='Validation Preview', readonly=True)
    result_html = fields.Html(string='Import Result', readonly=True)

    # ------------------------------------------------------------------ helpers

    def _decode_upload(self):
        self.ensure_one()
        if not self.file:
            raise UserError(_('Please select an .xlsx or .csv slot table file first.'))
        return base64.b64decode(self.file)

    def _parse_upload(self):
        self.ensure_one()
        return _parse_table(self._decode_upload(), self.file_name)

    def _lookup_products(self, codes):
        """Match codes against default_code (exact, then case-insensitive) and barcode."""
        Product = self.env['product.product'].with_context(active_test=False)
        product_map = {}
        if not codes:
            return product_map
        for product in Product.search([('default_code', 'in', sorted(codes))]):
            product_map.setdefault(product.default_code, product)
        for code in sorted(set(codes) - set(product_map)):
            product = Product.search([('default_code', '=ilike', code)], limit=1)
            if product:
                product_map.setdefault(code, product)
        for code in sorted(set(codes) - set(product_map)):
            product = Product.search([('barcode', '=', code)], limit=1)
            if product:
                product_map.setdefault(code, product)
        return product_map

    def _check_rows(self, parsed):
        """Resolve product codes on parsed rows. Returns rows + unified error list."""
        errors = list(parsed['errors'])
        codes = set()
        for row in parsed['rows']:
            codes.add(row['product'])
            codes.update(row['substitutes'])
        product_map = self._lookup_products(codes)
        checked_rows = []
        for row in parsed['rows']:
            row = dict(row)
            row['product_rec'] = product_map.get(row['product'])
            row['substitute_recs'] = []
            if not row['product_rec']:
                errors.append({
                    'row': row['row'],
                    'slot': row['slot_no'],
                    'message': _('product not found: %s', row['product']),
                })
                continue
            missing_sub = [code for code in row['substitutes'] if code not in product_map]
            if missing_sub:
                errors.append({
                    'row': row['row'],
                    'slot': row['slot_no'],
                    'message': _('substitute product not found: %s', ', '.join(missing_sub)),
                })
                continue
            row['substitute_recs'] = [product_map[code] for code in row['substitutes']]
            checked_rows.append(row)
        return {'rows': checked_rows, 'errors': errors, 'mapping': parsed['mapping'],
                'source': parsed['source'], 'header_row': parsed['header_row']}

    def _build_report_html(self, check):
        self.ensure_one()
        mode_label = dict(self._fields['import_mode']._description_selection(self.env))
        html = []
        html.append('<h4>%s</h4>' % _('File summary'))
        html.append('<p>%s <b>%s</b> - %s - %s</p>' % (
            _('Sheet'),
            html_escape(check['source']),
            _('header on row %s', check['header_row']),
            _('%s valid row(s), %s problem(s)', len(check['rows']), len(check['errors'])),
        ))
        if check['mapping']:
            field_labels = {
                'slot_no': _('Slot No.'),
                'product': _('Primary Component'),
                'feeder_type': _('Feeder Type'),
                'designators': _('Designators'),
                'qty_per_board': _('Qty per Board'),
                'substitutes': _('Approved Substitutes'),
            }
            html.append('<p>%s: %s</p>' % (
                _('Column mapping'),
                ', '.join('%s &rarr; %s' % (
                    html_escape(label), html_escape(field_labels[target])
                ) for label, target in check['mapping'].items()),
            ))
        if check['errors']:
            html.append('<h4 style="color:#c00">%s</h4>' % _('Problems'))
            html.append('<table border="1" cellspacing="0" cellpadding="4" '
                        'style="border-collapse:collapse"><tr><th>%s</th><th>%s</th>'
                        '<th>%s</th></tr>' % (_('Row'), _('Slot'), _('Problem')))
            for error in check['errors']:
                html.append('<tr><td>%s</td><td>%s</td><td style="color:#c00">%s</td></tr>' % (
                    error.get('row', '-'),
                    html_escape(error.get('slot') or '-'),
                    html_escape(error['message']),
                ))
            html.append('</table>')
            html.append('<p style="color:#c00"><b>%s</b> %s</p>' % (
                _('Import blocked.'),
                _('Fix the file or the product master data, then parse again.'),
            ))
        else:
            html.append('<p style="color:#0a6"><b>%s</b> %s - %s.</p>' % (
                _('Ready:'),
                _('%s slot(s) will be imported', len(check['rows'])),
                mode_label[self.import_mode],
            ))
        return ''.join(html)

    def _reopen(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Import Feeder Slots'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    # ------------------------------------------------------------------ actions

    def action_download_template(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': '/mes_smt/slot_import/template.xlsx',
            'target': 'self',
        }

    def action_parse(self):
        self.ensure_one()
        parsed = self._parse_upload()
        check = self._check_rows(parsed)
        self.report_html = self._build_report_html(check)
        self.result_html = False
        return self._reopen()

    def _slot_values(self, index, row):
        return {
            'sequence': (index + 1) * 10,
            'slot_no': row['slot_no'],
            'feeder_type': row.get('feeder_type') or False,
            'product_id': row['product_rec'].id,
            'substitute_product_ids': [Command.set(
                [product.id for product in row['substitute_recs']]
            )],
            'designators': row.get('designators') or False,
            'qty_per_board': row['qty_per_board'],
        }

    def action_import(self):
        self.ensure_one()
        program = self.program_id
        if program.state != 'draft':
            raise UserError(_(
                'Feeder slots can only be imported while the SMT program is in '
                'Draft state (program %s is currently "%s"). Reset it to Draft first.',
                program.code, program.state,
            ))
        parsed = self._parse_upload()
        check = self._check_rows(parsed)
        if check['errors']:
            details_list = []
            for error in check['errors'][:10]:
                details_list.append(_('row %s: %s', error.get('row', '-'), error['message']))
            details = '; '.join(details_list)
            raise UserError(_(
                'Import blocked: %s problem(s) found in the file (%s). '
                'Run Parse & Preview for the full report.',
                len(check['errors']), details,
            ))

        created = updated = 0
        if self.import_mode == 'replace':
            program.write({
                'slot_ids': [Command.clear()] + [
                    Command.create(self._slot_values(index, row))
                    for index, row in enumerate(check['rows'])
                ],
            })
            created = len(check['rows'])
        else:
            existing = {slot.slot_no: slot for slot in program.slot_ids}
            for index, row in enumerate(check['rows']):
                values = self._slot_values(index, row)
                slot = existing.get(row['slot_no'])
                if slot:
                    slot.write(values)
                    updated += 1
                else:
                    self.env['mes.smt.slot'].create(
                        dict(values, program_id=program.id)
                    )
                    created += 1

        summary = _(
            'Feeder slots imported from %(file)s (%(mode)s): %(created)s created, '
            '%(updated)s updated.',
            file=self.file_name or '-',
            mode=dict(self._fields['import_mode']._description_selection(self.env))[self.import_mode],
            created=created,
            updated=updated,
        )
        program.message_post(body=summary)
        self.result_html = (
            '<p style="color:#0a6"><b>%s</b></p><p>%s</p>' % (
                _('Import finished.'), html_escape(summary)
            )
        )
        return self._reopen()
