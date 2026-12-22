# -*- coding: utf-8 -*-
"""Excel export of the bills of materials.

Two workbooks are built here:

* the flat BOM details list (one row per component line, parent columns merged
  per BOM the way the list hides the repeated values);
* the BOM overview tree (the product, its components and sub-assemblies, then
  the operations and by-products), matching the columns of the overview
  screen.

The builders only read the data they are given, so the HTTP controller and the
tests share the exact same rendering.
"""

import io

import xlsxwriter
from odoo import fields

BOM_DETAIL_EXPORT_URL = '/sn_wsd_bom/export/bom_detail_xlsx'
BOM_OVERVIEW_EXPORT_URL = '/sn_wsd_bom/export/bom_overview_xlsx'

NUMBER_FORMAT = '#,##0.######'
INTEGER_FORMAT = '#,##0'
DATE_FORMAT = 'yyyy-mm-dd'


def _m2o_display(value):
    if isinstance(value, (list, tuple)):
        return value[1] if len(value) > 1 else ''
    return value or ''


def _record_id(value):
    if isinstance(value, (list, tuple)):
        return value[0] if value else False
    return value


def _number_text(value):
    value = float(value or 0.0)
    if value.is_integer():
        return str(int(value))
    return ('%.6f' % value).rstrip('0').rstrip('.')


def _create_formats(workbook):
    return {
        'title': workbook.add_format({
            'bold': True, 'font_size': 14, 'align': 'center',
            'valign': 'vcenter',
        }),
        'meta': workbook.add_format({'align': 'left', 'valign': 'vcenter'}),
        'header': workbook.add_format({
            'bold': True, 'bg_color': '#E9ECEF', 'border': 1,
            'text_wrap': True, 'align': 'center', 'valign': 'vcenter',
        }),
        'cell': workbook.add_format({'border': 1, 'valign': 'vcenter'}),
        'center': workbook.add_format({
            'border': 1, 'align': 'center', 'valign': 'vcenter',
        }),
        'number': workbook.add_format({
            'border': 1, 'num_format': NUMBER_FORMAT, 'valign': 'vcenter',
        }),
        'integer': workbook.add_format({
            'border': 1, 'num_format': INTEGER_FORMAT, 'valign': 'vcenter',
        }),
        'date': workbook.add_format({
            'border': 1, 'num_format': DATE_FORMAT, 'align': 'center',
            'valign': 'vcenter',
        }),
    }


def _display_value(env, column, value):
    """Text written for a text-like cell, also used by merged cells."""
    kind = column['type']
    if kind == 'boolean':
        return env._('Yes') if value else env._('No')
    if kind == 'selection':
        return (column.get('selection') or {}).get(value, value or '')
    if kind == 'many2one':
        return _m2o_display(value)
    return '' if value in (None, False) else str(value)


def _write_cell(sheet, row, col, column, value, formats, env):
    kind = column['type']
    if kind in ('text', 'boolean', 'selection', 'many2one'):
        style = 'center' if kind == 'boolean' else 'cell'
        sheet.write_string(
            row, col, _display_value(env, column, value), formats[style])
    elif kind == 'integer':
        if value is None or value is False:
            sheet.write_blank(row, col, None, formats['integer'])
        else:
            sheet.write_number(row, col, int(value), formats['integer'])
    elif kind == 'number':
        if value is None or value is False:
            sheet.write_blank(row, col, None, formats['number'])
        else:
            number = float(value)
            if number.is_integer():
                # An optional-decimal format like #,##0.###### prints a
                # trailing dot on whole numbers in Excel/WPS.
                sheet.write_number(
                    row, col, int(number), formats['integer'])
            else:
                sheet.write_number(
                    row, col, number, formats['number'])
    elif kind == 'date':
        date_value = fields.Date.to_date(value) if value else False
        if date_value:
            sheet.write_datetime(row, col, date_value, formats['date'])
        else:
            sheet.write_blank(row, col, None, formats['date'])
    else:
        sheet.write_string(
            row, col, '' if value in (None, False) else str(value),
            formats['cell'])


def _write_header(sheet, header_row, columns, formats):
    for col, column in enumerate(columns):
        sheet.write_string(
            header_row, col, column['label'], formats['header'])


def _set_column_widths(sheet, columns):
    for col, column in enumerate(columns):
        sheet.set_column(col, col, column.get('width', 14))


# ---------------------------------------------------------------------------
# Flat BOM details list
# ---------------------------------------------------------------------------

def get_bom_detail_columns(env):
    """Columns of the BOM details export, in the order of the list view.

    The unit column follows the UoM group, like the view does. The cost
    columns of the list view are not exported.
    """
    selection = dict(
        (env['mrp.bom.line'].fields_get(['x_board_side'])
         .get('x_board_side', {}).get('selection') or []))
    columns = [
        {'name': 'parent_product_code', 'label': env._('Parent Product Code'),
         'width': 20, 'type': 'text', 'merge': True},
        {'name': 'parent_product_name', 'label': env._('Parent Product Name'),
         'width': 26, 'type': 'text', 'merge': True},
        {'name': 'bom_active', 'label': env._('Data Status'),
         'width': 12, 'type': 'boolean', 'merge': True},
        {'name': 'parent_material_specification',
         'label': env._('Parent Specification'), 'width': 26,
         'type': 'text', 'merge': True},
        {'name': 'sequence', 'label': env._('No.'), 'width': 6,
         'type': 'integer'},
        {'name': 'product_code', 'label': env._('Component Material Code'),
         'width': 20, 'type': 'text'},
        {'name': 'product_name', 'label': env._('Component Material Name'),
         'width': 26, 'type': 'text'},
        {'name': 'material_specification',
         'label': env._('Component Specification'), 'width': 26,
         'type': 'text'},
        {'name': 'remark', 'label': env._('Remark'), 'width': 20,
         'type': 'text'},
        {'name': 'qty_numerator', 'label': env._('Numerator'), 'width': 11,
         'type': 'number'},
        {'name': 'qty_denominator', 'label': env._('Denominator'), 'width': 11,
         'type': 'integer'},
        {'name': 'product_qty', 'label': env._('Quantity'), 'width': 10,
         'type': 'number'},
        {'name': 'loss_rate', 'label': env._('Loss Rate (%)'), 'width': 11,
         'type': 'number'},
    ]
    if env.user.has_group('uom.group_uom'):
        columns.append({
            'name': 'product_uom_id', 'label': env._('Unit'), 'width': 8,
            'type': 'many2one',
        })
    columns.extend([
        {'name': 'x_board_side', 'label': env._('Board Side'), 'width': 12,
         'type': 'selection', 'selection': selection},
        {'name': 'x_advance_issue', 'label': env._('Advance Issue'),
         'width': 12, 'type': 'boolean'},
    ])
    return columns


def search_bom_detail_rows(env, domain):
    columns = get_bom_detail_columns(env)
    field_names = [column['name'] for column in columns]
    if 'bom_id' not in field_names:
        field_names.append('bom_id')
    rows = env['mrp.bom.line'].search_read(
        domain,
        field_names,
        order='parent_product_code, bom_version, sequence, id',
    )
    return rows, columns


def build_bom_detail_xlsx(env, rows, columns):
    """Render the flat BOM details rows as an xlsx workbook."""
    title = env._('BOM Details')
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    formats = _create_formats(workbook)
    sheet = workbook.add_worksheet(title[:31])
    last_col = max(len(columns) - 1, 0)

    sheet.set_row(0, 24)
    sheet.merge_range(0, 0, 0, last_col, title, formats['title'])
    header_row = 1
    _write_header(sheet, header_row, columns, formats)

    # Rows of one BOM follow each other in the list order: merge the parent
    # columns of that block into one cell, like the merged cells renderer does
    # on screen.
    group_bounds = {}
    start = 0
    total = len(rows)
    for index in range(1, total + 1):
        if (index == total
                or _record_id(rows[index].get('bom_id'))
                != _record_id(rows[start].get('bom_id'))):
            for row_index in range(start, index):
                group_bounds[row_index] = (start, index - 1)
            start = index

    for row_index, row in enumerate(rows):
        excel_row = header_row + 1 + row_index
        first, last = group_bounds.get(row_index, (row_index, row_index))
        for col, column in enumerate(columns):
            if column.get('merge'):
                if row_index != first:
                    continue
                value = _display_value(
                    env, column, row.get(column['name']))
                if last > first:
                    style = (
                        formats['center']
                        if column['type'] == 'boolean'
                        else formats['cell'])
                    sheet.merge_range(
                        excel_row, col,
                        header_row + 1 + last, col,
                        value, style)
                else:
                    _write_cell(
                        sheet, excel_row, col, column,
                        row.get(column['name']), formats, env)
            else:
                _write_cell(
                    sheet, excel_row, col, column,
                    row.get(column['name']), formats, env)

    _set_column_widths(sheet, columns)
    sheet.freeze_panes(header_row + 1, 0)
    workbook.close()
    return output.getvalue()


def build_bom_detail_export(env, domain):
    rows, columns = search_bom_detail_rows(env, domain)
    return build_bom_detail_xlsx(env, rows, columns)


# ---------------------------------------------------------------------------
# BOM overview tree
# ---------------------------------------------------------------------------

def get_bom_overview_columns(env, report_data, mode='overview'):
    columns = [
        {'name': 'level', 'label': env._('BOM Level'), 'width': 12,
         'type': 'text'},
        {'name': 'product_code', 'label': env._('Material Code'),
         'width': 20, 'type': 'text'},
        {'name': 'product_name', 'label': env._('Product Name'),
         'width': 34, 'type': 'text'},
    ]
    if report_data.get('has_specifications'):
        columns.append({
            'name': 'material_specification', 'label': env._('Specification'),
            'width': 26, 'type': 'text',
        })
    columns.extend([
        {'name': 'qty_numerator', 'label': env._('Numerator'), 'width': 11,
         'type': 'number'},
        {'name': 'qty_denominator', 'label': env._('Denominator'), 'width': 11,
         'type': 'integer'},
        {'name': 'loss_rate', 'label': env._('Loss Rate (%)'), 'width': 11,
         'type': 'number'},
        {'name': 'quantity', 'label': env._('Quantity'), 'width': 11,
         'type': 'number'},
    ])
    if report_data.get('is_uom_applied'):
        columns.append({
            'name': 'uom_name', 'label': env._('Unit'), 'width': 8,
            'type': 'text',
        })
    if mode == 'forecast':
        columns.extend([
            {'name': 'quantity_available', 'label': env._('Free to Use'),
             'width': 12, 'type': 'number'},
            {'name': 'quantity_on_hand', 'label': env._('On Hand'),
             'width': 12, 'type': 'number'},
            {'name': 'status', 'label': env._('Status'), 'width': 22,
             'type': 'text'},
            {'name': 'availability_display', 'label': env._('Availability'),
             'width': 20, 'type': 'text'},
            {'name': 'lead_time', 'label': env._('Lead Time'), 'width': 10,
             'type': 'integer'},
            {'name': 'route', 'label': env._('Route'), 'width': 24,
             'type': 'text'},
        ])
    return columns


def _hierarchy_level(depth):
    """Hierarchy label of a tree row, the way the Kingdee BOM tree prints it.

    The root is ``0``, its components ``.1``, their components ``..2``, and so
    on: one dot per level followed by the level number.
    """
    if depth <= 0:
        return '0'
    return '%s%d' % ('.' * depth, depth)


def _overview_node_row(node, depth=0):
    route = ''
    if node.get('route_name'):
        route = '%s: %s' % (
            node.get('route_name'), node.get('route_detail') or '')
    storable = node.get('is_storable')
    lead_time = node.get('lead_time')
    return {
        'level': _hierarchy_level(depth),
        'product_name': node.get('product_name') or node.get('name') or '',
        'product_code': node.get('product_code') or '',
        'material_specification': node.get('material_specification') or '',
        'qty_numerator': (
            node.get('qty_numerator')
            if node.get('qty_numerator') not in (False, None) else None),
        'qty_denominator': (
            node.get('qty_denominator')
            if node.get('qty_denominator') not in (False, None) else None),
        'loss_rate': node.get('loss_rate'),
        'quantity': node.get('quantity'),
        'uom_name': node.get('uom_name') or '',
        'quantity_available': (
            node.get('quantity_available') or 0.0 if storable else None),
        'quantity_on_hand': (
            node.get('quantity_on_hand') or 0.0 if storable else None),
        'status': node.get('status') or '',
        'availability_display': node.get('availability_display') or '',
        'lead_time': (
            lead_time if lead_time not in (False, None) else None),
        'route': route,
    }


def _append_overview_extra_rows(env, node, rows):
    operations = node.get('operations') or []
    if operations:
        rows.append({
            'level': '',
            'product_name': env._('Operations'),
            'quantity': node.get('operations_time'),
            'uom_name': env._('Minutes'),
        })
        for operation in operations:
            rows.append({
                'level': '',
                'product_name': operation.get('name') or '',
                'quantity': operation.get('quantity'),
                'uom_name': operation.get('uom_name') or '',
                'availability_display': (
                    operation.get('availability_display') or ''),
            })
    byproducts = node.get('byproducts') or []
    if byproducts:
        rows.append({
            'level': '',
            'product_name': env._('Byproducts'),
            'quantity': node.get('byproducts_total'),
        })
        for byproduct in byproducts:
            rows.append({
                'level': '',
                'product_name': byproduct.get('name') or '',
                'quantity': byproduct.get('quantity'),
                'uom_name': byproduct.get('uom_name') or '',
            })


def _collect_overview_rows(env, node, rows, depth=0):
    rows.append(_overview_node_row(node, depth))
    for component in node.get('components') or []:
        _collect_overview_rows(env, component, rows, depth + 1)
    _append_overview_extra_rows(env, node, rows)


def build_bom_overview_xlsx(env, report_data, quantity=1.0, mode='overview',
                            warehouse_name=''):
    """Render the BOM overview tree as an xlsx workbook."""
    root = report_data.get('lines') or {}
    rows = []
    if root:
        _collect_overview_rows(env, root, rows)

    columns = get_bom_overview_columns(env, report_data, mode)
    title = env._('BoM Overview')
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    formats = _create_formats(workbook)
    sheet = workbook.add_worksheet(title[:31])
    last_col = max(len(columns) - 1, 0)

    sheet.set_row(0, 24)
    sheet.merge_range(0, 0, 0, last_col, title, formats['title'])
    meta_parts = []
    product_name = root.get('product_name') or root.get('name') or ''
    if product_name:
        meta_parts.append('%s: %s' % (env._('Product'), product_name))
    if root.get('bom_code'):
        meta_parts.append('%s: %s' % (env._('Reference'), root['bom_code']))
    bom_quantity = report_data.get('bom_qty') or quantity or 1.0
    uom_name = report_data.get('bom_uom_name') or ''
    meta_parts.append('%s: %s%s' % (
        env._('Quantity'), _number_text(bom_quantity),
        (' ' + uom_name) if uom_name else ''))
    if warehouse_name:
        meta_parts.append('%s: %s' % (env._('Warehouse'), warehouse_name))
    sheet.merge_range(
        1, 0, 1, last_col, ' | '.join(meta_parts), formats['meta'])

    header_row = 2
    _write_header(sheet, header_row, columns, formats)
    for row_index, row in enumerate(rows):
        excel_row = header_row + 1 + row_index
        for col, column in enumerate(columns):
            _write_cell(
                sheet, excel_row, col, column,
                row.get(column['name']), formats, env)

    _set_column_widths(sheet, columns)
    sheet.freeze_panes(header_row + 1, 0)
    workbook.close()
    return output.getvalue()
