"""Opening stock import of the 2026-11-28 closing workbook.

One-off migration tool of the go-live: the warehouse closing sheet of the
account is loaded as Odoo stock, rack by rack, and every material gets its
default putaway location.

The stock is booked through a physical inventory (``stock.quant`` in inventory
mode), never through an other receipt: the other receipts of the MES are
pushed to the account as STK_MISCELLANEOUS, so booking the opening stock that
way would double the quantity of the account. An inventory adjustment carries
``is_inventory``, which the push map does not know.

Run it with the Odoo shell; the transaction is committed once, at the end:

    OPENING_FILE=/tmp/opening_stock.xlsx OPENING_MODE=dry-run \
        /opt/odoo/venv/bin/python3 odoo-bin shell -c /etc/odoo/odoo-erp.conf \
        -d odoo_erp --no-http < opening_stock_import.py

Environment:
    OPENING_FILE  path of the workbook (default /tmp/opening_stock.xlsx)
    OPENING_MODE  dry-run (default) or apply
    OPENING_DATE  stock date of the opening, default 2026-11-28 08:00:00
"""

import json
import os
import re
import traceback
from collections import defaultdict
from datetime import datetime

import openpyxl
from odoo import fields

WH_ROOT_NAME = 'WH/库存'
DEFAULT_LOT = '20261130'
EXCEPTION_AREAS = ('呆滞料仓', '成品不良品仓')
AREA_ALIASES = {
    '板表成品一仓': '板表成品仓一仓',
}
SHEET_FIRST_ROW = 4


def env_value(name, default=None):
    value = os.environ.get(name)
    return value if value not in (None, '') else default


def normalize_location_name(name):
    """Name of a rack location, in the naming of the existing tree.

    The closing sheet writes the racks the way the warehouse staff does
    (``Y1-1``, ``H``, ``I3-2``); the tree of the database zero-pads the rack
    number (``Y01-1``) and suffixes the areas (``H区``).
    """
    value = (name or '').replace('\n', ' ').strip()
    match = re.fullmatch(r'([A-Za-z])(\d+)(?:-(\d+))?', value)
    if match:
        suffix = '-%s' % match.group(3) if match.group(3) else ''
        return '%s%02d%s' % (match.group(1).upper(), int(match.group(2)), suffix)
    if re.fullmatch(r'[A-Za-z]', value):
        return value.upper() + '区'
    return value


def read_rows(path):
    """Rows of the closing sheet, one dict per line."""
    workbook = openpyxl.load_workbook(path, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    rows = []
    for values in sheet.iter_rows(min_row=SHEET_FIRST_ROW, values_only=True):
        if not values or not values[0]:
            continue
        warehouse_code = (values[0] or '').strip()
        warehouse_name = (values[1] or '').strip()
        if warehouse_code == '仓库要新建':
            path_name = warehouse_name or ''
        else:
            path_name = warehouse_code
        rows.append({
            'area': path_name.split('/')[-1].strip(),
            'location': (values[2] or '').strip(),
            'code': (values[3] or '').strip(),
            'name': (values[4] or '').strip(),
            'lot': '' if values[6] is None else str(values[6]).strip(),
            'uom': (values[7] or '').strip(),
            'quantity': values[8],
        })
    return rows


def chunked(records, size):
    for index in range(0, len(records), size):
        yield records[index:index + size]


def run():
    mode = env_value('OPENING_MODE', 'dry-run')
    apply_mode = mode == 'apply'
    file_path = env_value('OPENING_FILE', '/tmp/opening_stock.xlsx')
    stock_date = fields.Datetime.to_datetime(
        env_value('OPENING_DATE', '2026-11-28 08:00:00'))

    report = {
        'mode': mode,
        'file': file_path,
        'rows': 0,
        'skipped_rows': [],
        'missing_products': [],
        'wrong_company_products': [],
        'non_storable_products': [],
        'duplicate_products': [],
        'areas_to_create': [],
        'locations_to_create': [],
        'lots_to_create': 0,
        'lines': 0,
        'quant_applied': 0,
        'rules_created': 0,
        'rules_existing': [],
        'exception_only_products': 0,
        'ambiguous_products': [],
        'uom_mismatch': [],
        'sheet_totals': {},
        'area_totals': {},
    }

    warehouse = env['stock.warehouse'].search([('code', '=', 'WH')], limit=1)
    if not warehouse:
        raise RuntimeError('The WH warehouse is missing.')
    company = warehouse.company_id
    root = warehouse.lot_stock_id
    if root.complete_name != WH_ROOT_NAME:
        raise RuntimeError('Unexpected stock location: %s' % root.complete_name)

    rows = read_rows(file_path)
    report['rows'] = len(rows)

    sheet_totals = defaultdict(float)
    for row in rows:
        if isinstance(row['quantity'], (int, float)) and row['quantity'] > 0:
            sheet_totals[AREA_ALIASES.get(row['area'], row['area'])] += float(row['quantity'])
    report['sheet_totals'] = {name: round(qty, 4) for name, qty in sorted(sheet_totals.items())}

    # --- areas and racks -------------------------------------------------
    Location = env['stock.location'].with_context(active_test=False)
    area_by_name = {}
    for child in Location.search([('location_id', '=', root.id)]):
        area_by_name.setdefault(child.name, child)

    def area_of(name, create=False):
        target = AREA_ALIASES.get(name, name)
        area = area_by_name.get(target)
        if area or not create:
            return area, target
        area = env['stock.location'].create({
            'name': target,
            'location_id': root.id,
            'usage': 'internal',
            'company_id': company.id,
        })
        area_by_name[target] = area
        if target not in report['areas_to_create']:
            report['areas_to_create'].append(target)
        return area, target

    rack_by_area_name = {}

    def index_area_racks(area):
        """Racks of an area, on the name of the last segment of their path.

        The tree of a warehouse nests the racks (``A1`` > ``A1-1`` >
        ``A1-1-1``) where the sheet names them flat: the rack of a line is
        searched on the whole subtree of the area, never on its direct
        children only, or a nested rack would be created a second time next to
        the one the tree already carries.
        """
        if area.id in rack_by_area_name:
            return rack_by_area_name[area.id]
        index = {}
        for location in Location.search([('id', 'child_of', area.id)]):
            if location.id == area.id:
                continue
            index.setdefault(location.name, location)
        rack_by_area_name[area.id] = index
        return index

    def rack_of(area, name, create=False):
        """Rack of the sheet, matched on the tree then created.

        The sheet of a warehouse already mapped writes the racks the way the
        tree does once normalized (``Y1-1`` for ``Y01-1``, ``H`` for ``H区``),
        so both forms are searched. A rack the tree does not have keeps the
        name of the sheet -- the labels of a warehouse not mapped yet are its
        own naming -- and joins the branch of its prefix when the tree already
        carries one (``A2-1-2`` under ``A2/A2-1``).
        """
        raw = (name or '').replace('\n', ' ').strip()
        normalized = normalize_location_name(raw)
        index = index_area_racks(area)
        rack = index.get(raw) or index.get(normalized)
        if rack or not create:
            return rack, raw
        parent = area
        parts = raw.split('-')
        if len(parts) >= 3:
            for prefix in ('-'.join(parts[:2]), parts[0]):
                branch = index.get(prefix)
                if branch:
                    parent = branch
                    break
        rack = env['stock.location'].create({
            'name': raw,
            'location_id': parent.id,
            'usage': 'internal',
            'company_id': company.id,
        })
        index[raw] = rack
        label = rack.complete_name
        if label not in report['locations_to_create']:
            report['locations_to_create'].append(label)
        return rack, raw

    # --- rows ready to be booked -----------------------------------------
    pending = []
    for row in rows:
        quantity = row['quantity']
        if not isinstance(quantity, (int, float)):
            report['skipped_rows'].append(
                '%s %s/%s: no quantity' % (row['code'], row['area'], row['location']))
            continue
        if quantity <= 0:
            report['skipped_rows'].append(
                '%s %s/%s: quantity %s' % (row['code'], row['area'], row['location'], quantity))
            continue
        area, area_name = area_of(row['area'], create=apply_mode)
        if not area:
            if area_name not in report['areas_to_create']:
                report['areas_to_create'].append(area_name)
            continue
        rack, rack_name = rack_of(area, row['location'], create=apply_mode)
        if not rack:
            label = '%s/%s' % (area.name, rack_name)
            if label not in report['locations_to_create']:
                report['locations_to_create'].append(label)
            continue
        row['area_name'] = area.name
        row['rack_id'] = rack.id
        row['rack_name'] = rack.name
        row['lot_name'] = row['lot'] or DEFAULT_LOT
        pending.append(row)

    # --- material of every line ------------------------------------------
    products = {}
    for code in {row['code'] for row in pending}:
        candidates = env['product.product'].with_context(active_test=False).search(
            [('default_code', '=', code)])
        # The same reference may be filed twice, once under each company: the
        # stock of this warehouse belongs to the company of the warehouse, and
        # a lot or a quant of another company cannot carry it.
        in_company = candidates.filtered(
            lambda p: not p.company_id or p.company_id == company)
        usable = in_company.filtered(lambda p: p.active and p.is_storable)
        chosen = (usable or in_company or candidates).sorted('id')[:1]
        if not chosen:
            report['missing_products'].append(code)
            continue
        if len(candidates) > 1:
            report['duplicate_products'].append(code)
        if chosen.company_id and chosen.company_id != company:
            report['wrong_company_products'].append(code)
            continue
        if not chosen.is_storable:
            report['non_storable_products'].append('%s (%s)' % (code, chosen.name))
            continue
        products[code] = chosen

    lines = {}
    lot_quantities = defaultdict(float)
    for row in pending:
        product = products.get(row['code'])
        if not product:
            continue
        if product.uom_id.name != row['uom']:
            report['uom_mismatch'].append(
                '%s: sheet %s, material %s' % (row['code'], row['uom'], product.uom_id.name))
        key = (product.id, row['rack_id'], row['lot_name'])
        lines[key] = lines.get(key, 0.0) + float(row['quantity'])
        lot_quantities[(product.id, row['lot_name'])] += float(row['quantity'])
        area_total = report['area_totals'].setdefault(row['area_name'], 0.0)
        report['area_totals'][row['area_name']] = area_total + float(row['quantity'])
    report['lines'] = len(lines)

    # --- batches ----------------------------------------------------------
    lot_by_key = {}
    for (product_id, lot_name) in lot_quantities:
        product = env['product.product'].browse(product_id)
        lot = env['stock.lot'].search([
            ('name', '=', lot_name),
            ('product_id', '=', product_id),
            '|', ('company_id', '=', False), ('company_id', '=', company.id),
        ], limit=1)
        if not lot and apply_mode:
            lot = env['stock.lot'].create({
                'name': lot_name,
                'product_id': product_id,
                'company_id': company.id,
                'kingdee_number': '%s|%s' % (product.default_code or '', lot_name),
                'supplier_batch_no': lot_name,
                'arrival_batch_no': stock_date.strftime('%Y%m%d'),
                'initial_quantity': lot_quantities[(product_id, lot_name)],
            })
            report['lots_to_create'] += 1
        lot_by_key[(product_id, lot_name)] = lot

    if not apply_mode:
        print('REPORT: %s' % json.dumps(report, ensure_ascii=False))
        return report

    # --- stock (physical inventory) --------------------------------------
    Quant = env['stock.quant'].with_context(inventory_mode=True)
    quants = env['stock.quant']
    for (product_id, location_id, lot_name), quantity in lines.items():
        lot = lot_by_key[(product_id, lot_name)]
        domain = [
            ('product_id', '=', product_id),
            ('location_id', '=', location_id),
            ('lot_id', '=', lot.id if lot else False),
        ]
        quant = Quant.search(domain, limit=1)
        if quant:
            quant.write({'inventory_quantity': quantity})
        else:
            quant = Quant.create({
                'product_id': product_id,
                'location_id': location_id,
                'lot_id': lot.id if lot else False,
                'inventory_quantity': quantity,
            })
        quants |= quant

    for batch in chunked(quants, 200):
        last_move = env['stock.move'].search([], order='id desc', limit=1).id
        result = batch.action_apply_inventory(date=stock_date)
        if isinstance(result, dict):
            raise RuntimeError('Inventory conflict on the batch: %s' % result.get('name'))
        moves = env['stock.move'].search([('is_inventory', '=', True), ('id', '>', last_move)])
        moves.write({'date': stock_date})
        move_lines = moves.move_line_ids
        if move_lines:
            move_lines.write({'date': stock_date})
        batch.write({'in_date': stock_date})
        report['quant_applied'] += len(batch)
        print('APPLIED %s / %s' % (report['quant_applied'], len(quants)))
        env.cr.commit()

    # --- default putaway location ----------------------------------------
    by_product = defaultdict(lambda: defaultdict(float))
    for (product_id, location_id, lot_name), quantity in lines.items():
        by_product[product_id][location_id] += quantity

    existing_rules = env['stock.putaway.rule'].search([
        ('product_id', 'in', list(by_product)),
        ('location_in_id', '=', root.id),
    ])
    existing_product_ids = set(existing_rules.product_id.ids)
    report['rules_existing'] = sorted(
        existing_rules.product_id.mapped('default_code'))

    location_model = env['stock.location']

    def stock_area(location):
        """Area of a rack: the child of the stock location it belongs to."""
        node = location
        while node.location_id and node.location_id != root and node.location_id.id != root.id:
            node = node.location_id
        return node

    rule_values = []
    for product_id, quantity_by_location in by_product.items():
        if product_id in existing_product_ids:
            continue
        entries = [
            (location_model.browse(location_id), quantity)
            for location_id, quantity in quantity_by_location.items()
        ]
        normal = [entry for entry in entries if stock_area(entry[0]).name not in EXCEPTION_AREAS]
        if not normal:
            report['exception_only_products'] += 1
            continue
        best = max(normal, key=lambda entry: (
            entry[1],
            1 if stock_area(entry[0]).name == '智能仪表一仓' else 0,
            -entry[0].id,
        ))
        if len({entry[0].id for entry in normal}) > 1:
            report['ambiguous_products'].append('%s -> %s' % (
                env['product.product'].browse(product_id).default_code, best[0].complete_name))
        rule_values.append({
            'product_id': product_id,
            'location_in_id': root.id,
            'location_out_id': best[0].id,
            'company_id': company.id,
        })
    if rule_values:
        env['stock.putaway.rule'].create(rule_values)
        report['rules_created'] = len(rule_values)

    env.cr.commit()
    print('REPORT: %s' % json.dumps(report, ensure_ascii=False))
    return report


try:
    run()
except Exception:
    traceback.print_exc()
    env.cr.rollback()
    print('IMPORT FAILED')
