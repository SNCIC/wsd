# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Lineside issue export of a manufacturing order (Excel).

The workbook lists every component the lineside (Pre-Production) location
contributes to, together with the other two supply segments, so a mixed
supply (part warehouse picking, part lineside own stock) reads as one row
with one column per source — see ``stock_move._compute_mes_supply_split``.
"""

import io

import xlsxwriter

XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

# (move field, read width) pairs of the detail columns; the quantities of
# the three-segment supply split follow as plain numeric columns.
LINE_FIELDS = (
    ('product_id.default_code', 18),
    ('product_id.display_name', 34),
    ('product_id.material_specification', 26),
    ('product_uom.name', 10),
    ('location_id.complete_name', 26),
)
QTY_FIELDS = (
    'product_uom_qty',
    'mes_lineside_qty',
    'mes_warehouse_supply_qty',
    'mes_shortage_qty',
)
QTY_WIDTH = 14


def _read_flat(move, dotted):
    """Flatten a dotted path read on ``move`` into a display string."""
    value = move
    for name in dotted.split('.'):
        value = getattr(value, name, None)
        if value is None:
            return ''
    if isinstance(value, float):
        return value
    return value or ''


def build_lineside_issue_xlsx(production, env):
    """Render the lineside issue lines of ``production`` as xlsx bytes.

    Column headers reuse the (translated) field labels of the models so the
    file matches what the components tab shows.
    """
    moves = sorted(
        production._mes_lineside_issue_moves(),
        key=lambda m: (m.product_id.default_code or '', m.id))
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    sheet = workbook.add_worksheet(env._('Lineside Issue')[:31])

    title_format = workbook.add_format({
        'bold': True, 'font_size': 14, 'align': 'center', 'valign': 'vcenter',
    })
    meta_format = workbook.add_format({'align': 'left'})
    header_format = workbook.add_format({
        'bold': True, 'bg_color': '#E9ECEF', 'border': 1,
        'text_wrap': True, 'align': 'center', 'valign': 'vcenter',
    })
    cell_format = workbook.add_format({'border': 1, 'valign': 'vcenter'})
    digits = env['decimal.precision'].precision_get('Product Unit')
    number_format = '#,##0' + ('.' + '0' * digits if digits else '')
    qty_format = workbook.add_format({'border': 1, 'num_format': number_format})
    total_format = workbook.add_format({
        'bold': True, 'border': 1, 'bg_color': '#F8F9FA',
    })
    total_qty_format = workbook.add_format({
        'bold': True, 'border': 1, 'bg_color': '#F8F9FA',
        'num_format': number_format,
    })

    labels = env['stock.move'].fields_get(
        list(QTY_FIELDS) + ['product_uom_qty'])
    headers = [
        env._('Material Code'),
        env._('Material Name'),
        env._('Material Specification'),
        env._('Unit'),
        env._('Lineside Location'),
    ] + [labels[name]['string'] for name in QTY_FIELDS]
    last_col = len(headers) - 1

    sheet.set_row(0, 24)
    sheet.merge_range(0, 0, 0, last_col, env._('Lineside Issue'), title_format)
    sheet.merge_range(
        1, 0, 1, last_col,
        '%s: %s | %s: %s' % (
            env._('Manufacturing Order'), production.name,
            env._('Product'), production.product_id.display_name),
        meta_format,
    )
    header_row = 2
    for col, header in enumerate(headers):
        sheet.write(header_row, col, header, header_format)

    totals = dict.fromkeys(QTY_FIELDS, 0.0)
    row_index = header_row + 1
    for move in moves:
        for col, (dotted, _width) in enumerate(LINE_FIELDS):
            sheet.write(row_index, col, _read_flat(move, dotted), cell_format)
        for offset, name in enumerate(QTY_FIELDS):
            quantity = getattr(move, name) or 0.0
            totals[name] += quantity
            sheet.write(
                row_index, len(LINE_FIELDS) + offset, quantity, qty_format)
        row_index += 1

    sheet.write(row_index, 0, env._('Total'), total_format)
    for col in range(1, len(LINE_FIELDS)):
        sheet.write(row_index, col, '', total_format)
    for offset, name in enumerate(QTY_FIELDS):
        sheet.write(
            row_index, len(LINE_FIELDS) + offset, totals[name],
            total_qty_format)

    for col, (_name, width) in enumerate(LINE_FIELDS):
        sheet.set_column(col, col, width)
    for offset in range(len(QTY_FIELDS)):
        sheet.set_column(len(LINE_FIELDS) + offset, len(LINE_FIELDS) + offset,
                         QTY_WIDTH)
    sheet.freeze_panes(header_row + 1, 0)

    workbook.close()
    return output.getvalue()


def lineside_issue_filename(production):
    """Download filename of the lineside issue workbook of ``production``."""
    return 'lineside_issue_%s.xlsx' % (production.name or production.id)
