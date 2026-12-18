# -*- coding: utf-8 -*-
"""Pure-stdlib parser for meter verification record workbooks (.xlsx).

The verification bench exports one row per meter: ``序号 | 资产号 | ...measurement
columns... | 结论``.  Templates differ between single-phase / three-phase meters
and between provinces, so nothing is read from fixed column positions:

* the header block is located by loosely matching the "asset number" column
  (资产号 / 表号 / 出厂编号 / SN) and the "conclusion" column (结论 / 检定结论);
* every other column becomes a dynamic check item whose name is built by
  joining the stacked header cells above the data rows ("/"-separated);
* the informational line(s) at the top (检定依据 / 型号 / 规格 / 温度 ...) are
  extracted as key/value pairs.

Legacy binary .xls files (OLE2 ``D0CF11E0`` header) are supported through
``xlrd`` (the only format xlrd 2.x still reads).  This module contains no Odoo
import; it is a plain reusable helper (xlsx side same approach as
``sn_wsd_bom.wizard.bom_template_parser``).
"""

import re
import zipfile
from io import BytesIO
from xml.etree import ElementTree as ET

_A = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
_R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'

XLSX_MAGIC = b'PK'
OLE2_MAGIC = b'\xd0\xcf\x11\xe0'

# Loose synonyms for the two columns the parser must find.
SN_HEADER_WORDS = ('资产号', '表号', '出厂编号', '资产编号')
CONCLUSION_HEADER_WORDS = ('结论',)
# Tokens never used when joining stacked header cells into an item name.
SKIP_HEADER_TOKENS = ('序号',)
SN_HEADER_LABEL = '资产号'
CONCLUSION_HEADER_LABEL = '结论'

# Top-of-sheet key/value pairs, e.g. "检定依据： 国网标准 ... 型号：321 ...".
HEADER_INFO_KEYS = ('检定依据', '名称', '型号', '规格', '频率', '等级', '常数', '温度', '湿度')

PASS_MARKS = ('√', 'v', 'V', '合格', 'pass', 'OK', 'ok')
FAIL_MARKS = ('×', 'x', 'X', '✗', '不合格', 'fail', 'NG', 'ng')


class FqcRecordParseError(ValueError):
    """Raised with a user-facing message when the file cannot be parsed."""


def _cell_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _fmt_value(raw):
    """Human-readable cell value: keep √/× and text, tidy numeric strings."""
    text = _cell_text(raw)
    if not text:
        return ''
    try:
        number = float(text)
    except ValueError:
        return text
    return '%g' % number


def _load_workbook(data):
    archive = zipfile.ZipFile(BytesIO(data))
    wb = ET.fromstring(archive.read('xl/workbook.xml'))
    rels = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
    rid_to_target = {rel.get('Id'): rel.get('Target') for rel in rels}
    sheets = []
    for sheet in wb.find('%ssheets' % _A):
        sheets.append((sheet.get('name'), sheet.get('{%s}id' % _R)))
    shared = []
    if 'xl/sharedStrings.xml' in archive.namelist():
        sst = ET.fromstring(archive.read('xl/sharedStrings.xml'))
        for si in sst.findall('%ssi' % _A):
            shared.append(''.join(t.text or '' for t in si.iter('%st' % _A)))
    return archive, sheets, rid_to_target, shared


def _read_sheet(archive, rid_to_target, shared, rid):
    """Return {row_number: {col_index: raw_value}} for one sheet."""
    target = (rid_to_target.get(rid) or '').lstrip('/')
    if not target.startswith('xl/'):
        target = 'xl/' + target
    try:
        sheet = ET.fromstring(archive.read(target))
    except KeyError:
        return {}, []
    merges = []
    merge_root = sheet.find('%smergeCells' % _A)
    if merge_root is not None:
        for mc in merge_root:
            ref = re.match(r'([A-Z]+)(\d+):([A-Z]+)(\d+)', mc.get('ref') or '')
            if ref:
                c1 = 0
                for ch in ref.group(1):
                    c1 = c1 * 26 + (ord(ch) - 64)
                c2 = 0
                for ch in ref.group(3):
                    c2 = c2 * 26 + (ord(ch) - 64)
                merges.append((c1, int(ref.group(2)), c2, int(ref.group(4))))
    rows = {}
    for cell in sheet.iter('%sc' % _A):
        ref = cell.get('r')
        match = re.match(r'([A-Z]+)(\d+)', ref or '')
        if not match:
            continue
        col = 0
        for char in match.group(1):
            col = col * 26 + (ord(char) - 64)
        row = int(match.group(2))
        cell_type = cell.get('t')
        value_node = cell.find('%sv' % _A)
        inline = cell.find('%sis' % _A)
        value = None
        if cell_type == 's' and value_node is not None:
            index = int(value_node.text)
            value = shared[index] if index < len(shared) else None
        elif cell_type == 'inlineStr' and inline is not None:
            value = ''.join(t.text or '' for t in inline.iter('%st' % _A))
        elif value_node is not None:
            value = value_node.text
        if value not in (None, ''):
            rows.setdefault(row, {})[col] = value
    return rows, merges


def _read_xls(data):
    """Read a legacy binary .xls via xlrd.

    Returns the same shape as ``_read_sheet`` for xlsx: (rows, merges) with
    rows = {row_number: {col_index: value}} (1-based) and merges as closed
    (col1, row1, col2, row2) tuples.
    """
    try:
        import xlrd
    except ImportError as exc:
        raise FqcRecordParseError(
            "服务器缺少 .xls 解析库 xlrd，无法读取旧版 Excel。请联系管理员安装 xlrd。"
        ) from exc
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception as exc:
        raise FqcRecordParseError("Excel 文件无法读取：%s" % exc) from exc
    all_sheets = []
    for ws in book.sheets():
        rows = {}
        for row in range(ws.nrows):
            for col in range(ws.ncols):
                value = ws.cell_value(row, col)
                cell_type = ws.cell_type(row, col)
                if cell_type == xlrd.XL_CELL_DATE:
                    value = xlrd.xldate_as_datetime(value, book.datemode)
                elif cell_type == xlrd.XL_CELL_BOOLEAN:
                    value = 'TRUE' if value else 'FALSE'
                if value not in (None, ''):
                    rows.setdefault(row + 1, {})[col + 1] = value
        # xlrd merged_cells are half-open (rlo, rhi, clo, chi); close them.
        merges = [
            (clo, rlo + 1, chi - 1, rhi - 1)
            for rlo, rhi, clo, chi in getattr(ws, 'merged_cells', [])
        ]
        all_sheets.append((rows, merges))
    return all_sheets


def _looks_like_sn(text):
    text = _cell_text(text)
    return bool(re.fullmatch(r'[0-9A-Za-z\-]{6,}', text))


def _match_conclusion(raw):
    text = _cell_text(raw)
    if not text:
        return '', ''
    if text in PASS_MARKS or any(text.startswith(m) for m in PASS_MARKS if len(m) > 1):
        return 'pass', text
    if text in FAIL_MARKS or any(text.startswith(m) for m in FAIL_MARKS if len(m) > 1):
        return 'fail', text
    return '', text


def _extract_header_info(rows, before_row):
    """Pull key：value pairs out of the informational lines above the table."""
    joined = ' '.join(
        _cell_text(v)
        for row in sorted(r for r in rows if r < before_row)
        for v in rows[row].values()
    )
    info = {}
    pattern = '(%s)\\s*[:：]\\s*([^%s]*?)(?=(%s)\\s*[:：]|$)' % (
        '|'.join(HEADER_INFO_KEYS),
        '|'.join(HEADER_INFO_KEYS),
        '|'.join(HEADER_INFO_KEYS),
    )
    for match in re.finditer(pattern, joined):
        key, value = match.group(1), match.group(2)
        value = value.strip(' ：:，,\u3000')
        if value:
            info[key] = value
    return info


def _locate_columns(rows, merges):
    """Find (header_top_row, data_top_row, sn_col, conclusion_col, header_rows).

    ``header_rows`` maps column index -> list of stacked header cell texts from
    ``header_top_row`` to the row just above ``data_top_row``.
    """
    row_numbers = sorted(rows)
    if not row_numbers:
        raise FqcRecordParseError("文件中没有可识别的数据。")
    scan_limit = row_numbers[0] + 15
    sn_col = conclusion_col = header_anchor_row = None
    for row in row_numbers:
        if row > scan_limit:
            break
        for col, value in rows[row].items():
            text = _cell_text(value)
            if sn_col is None and any(w in text for w in SN_HEADER_WORDS) and len(text) <= 8:
                sn_col, header_anchor_row = col, row
            elif conclusion_col is None and any(w in text for w in CONCLUSION_HEADER_WORDS) and len(text) <= 8:
                conclusion_col, header_anchor_row = col, row
    if sn_col is None or conclusion_col is None:
        head = ' / '.join(
            _cell_text(rows[row][col])
            for row in row_numbers[:10]
            for col in sorted(rows[row])
        )
        raise FqcRecordParseError(
            "未能识别表头：找不到“资产号”或“结论”列。前几行内容：%s" % head[:500]
        )
    # First data row = first row below the header block whose SN cell holds a
    # serial-number-like value.
    data_top = None
    for row in row_numbers:
        if row > header_anchor_row and _looks_like_sn(rows[row].get(sn_col)):
            data_top = row
            break
    if data_top is None:
        raise FqcRecordParseError("识别到表头，但未找到任何资产号数据行。")
    header_top = None
    for row in row_numbers:
        if row >= data_top:
            break
        if rows[row].get(sn_col) is not None:
            header_top = row
    if header_top is None:
        header_top = header_anchor_row
    # Merged header cells only store their value in the top-left cell; spread
    # it across the merge range so stacked item names keep their group prefix.
    for c1, r1, c2, r2 in merges:
        if r1 < header_top or r2 >= data_top:
            continue
        value = rows.get(r1, {}).get(c1)
        if value is None:
            continue
        for row in range(r1, r2 + 1):
            for col in range(c1, c2 + 1):
                rows.setdefault(row, {})[col] = value
    header_rows = {}
    for col in {c for row in range(header_top, data_top) for c in rows.get(row, {})}:
        header_rows[col] = [
            _cell_text(rows.get(row, {}).get(col))
            for row in range(header_top, data_top)
        ]
    # Some exports leave mid-level group headers unmerged and empty on sibling
    # columns: inherit them from the left neighbour so stacked item names keep
    # their group prefix ("基本误差/有功正向/合元/1/0.5Imax").  A level is only
    # filled when the column itself has a deeper header token, so unrelated
    # one-line columns (起动 / 潜动 ...) are never polluted.
    carry = {}
    max_level = max(
        (len(cells) for cells in header_rows.values()), default=0,
    )
    for col in sorted(c for c in header_rows if sn_col < c < conclusion_col):
        cells = header_rows[col]
        own_levels = [i for i, t in enumerate(cells) if t]
        if not own_levels:
            continue
        first_own, deepest = own_levels[0], own_levels[-1]
        for level in range(max_level):
            if cells[level]:
                carry[level] = cells[level]
            elif level <= deepest and level in carry:
                cells[level] = carry[level]
    return header_top, data_top, sn_col, conclusion_col, header_rows


def _item_name(stacked_cells):
    parts = []
    for text in stacked_cells:
        text = _cell_text(text)
        if not text or text in SKIP_HEADER_TOKENS:
            continue
        if not parts or text != parts[-1]:
            parts.append(text)
    return '/'.join(parts)


def parse_fqc_record_xlsx(data):
    """Parse a verification record workbook.

    Returns::

        {
          'headers': {key: value, ...},
          'columns': [item_name, ...],   # ordered check-item columns
          'meters': [
            {'row': int, 'sn': str, 'conclusion': 'pass'|'fail'|'',
             'conclusion_raw': str,
             'items': [{'name': str, 'value': str}, ...]},  # aligned with columns
          ],
        }
    """
    if data[:4] == OLE2_MAGIC:
        # Legacy binary .xls read through xlrd (row/merge shape normalized to
        # the xlsx reader's output).
        sheet_candidates = _read_xls(data)
    elif data[:2] == XLSX_MAGIC:
        archive, sheets, rid_to_target, shared = _load_workbook(data)
        try:
            sheet_candidates = [
                _read_sheet(archive, rid_to_target, shared, rid)
                for _name, rid in sheets
            ]
        finally:
            archive.close()
    else:
        raise FqcRecordParseError("无法识别的文件格式，请上传检定装置导出的 Excel 文件。")
    for rows, merges in sheet_candidates:
        try:
            header_top, data_top, sn_col, conclusion_col, header_rows = _locate_columns(rows, merges)
        except FqcRecordParseError:
            continue
        headers = _extract_header_info(rows, header_top)
        item_cols = {
            col: _item_name(cells)
            for col, cells in header_rows.items()
            if col not in (sn_col, conclusion_col) and _item_name(cells)
        }
        meters = []
        for row in sorted(r for r in rows if r >= data_top):
            sn = _cell_text(rows[row].get(sn_col))
            if not _looks_like_sn(sn):
                continue
            conclusion, conclusion_raw = _match_conclusion(rows[row].get(conclusion_col))
            # Keep one item per column (empty values included) so items stay
            # positionally aligned with 'columns' for the Excel-style report.
            items = [
                {'name': name, 'value': _fmt_value(rows[row].get(col))}
                for col, name in sorted(item_cols.items())
            ]
            meters.append({
                'row': row,
                'sn': sn,
                'conclusion': conclusion,
                'conclusion_raw': conclusion_raw,
                'items': items,
            })
        if meters:
            return {
                'headers': headers,
                'columns': [name for _col, name in sorted(item_cols.items())],
                'meters': meters,
            }
    raise FqcRecordParseError(
        "未能识别表头：所有工作表中都找不到“资产号”+“结论”列。"
    )
