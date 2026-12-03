"""Clear and reload the workshop line-side stock of the MES.

A workshop line-side store is the ``component_location_id`` of
``sn.mrp.workshop``: a plain internal location that sits next to WH/Stock and
that the MES consumes its components from.  The stock board
(``sn.wsd.line.side.stock``) reads it straight from ``stock.quant``, and the
MES orders claim their material by reserving quants of that location.

When the line-side quantities are not trustworthy any more the store has to be
reset as a whole: release every open claim, book the on-hand quantity down to
zero through a physical inventory, then book the accurate list back in the
same way.  Deleting quants is never an option: it leaves no stock move, so the
receive/issue reports, the cost of the goods and the audit trail lose the
correction.

Run it with the Odoo shell; every mode prints a JSON report on stdout and the
writing modes commit their own batches:

    sudo systemctl stop odoo-erp
    cd /opt/odoo/odoo19
    sudo -u xfusion LINE_SIDE_MODE=report \
        /opt/odoo/venv/bin/python3 odoo-bin shell \
        -c /etc/odoo/odoo-erp.conf -d odoo_erp --no-http \
        < myaddons/sn_wsd_stock/scripts/line_side_stock_reset.py

Environment:
    LINE_SIDE_MODE       report (default) | clear | import
    LINE_SIDE_APPLY      "1" writes, anything else is a dry run (clear, import)
    LINE_SIDE_WORKSHOPS  comma separated workshop codes, empty for all of them
    LINE_SIDE_DATE       business date of the adjustment, default today 08:00
    LINE_SIDE_INBOUND    clear only: abort (default) | cancel | ignore
    LINE_SIDE_FILE       import only: path of the workbook
    LINE_SIDE_CHUNK      quants per commit, default 200
    LINE_SIDE_RESET_NAME label written on the inventory moves (optional)

The import workbook carries one row per workshop x material x batch, with a
header line:

    workshop_code | product_code | lot_name | quantity | uom (optional)

``lot_name`` is mandatory for a tracked material, ``uom`` only feeds the
warnings.  The batch is created when the material already has no such batch,
with the same fields the opening stock import fills.
"""

import json
import os
import traceback
from collections import defaultdict
from datetime import datetime

import openpyxl
from odoo import fields

REQUIRED_COLUMNS = ('workshop_code', 'product_code', 'lot_name', 'quantity')


def env_value(name, default=None):
    value = os.environ.get(name)
    return value if value not in (None, '') else default


def chunks(records, size):
    for index in range(0, len(records), size):
        yield records[index:index + size]


def cell_text(value):
    """Text of a spreadsheet cell, without the trailing .0 of a numeric code."""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def business_date():
    raw = env_value('LINE_SIDE_DATE')
    if raw:
        return fields.Datetime.to_datetime(raw)
    today = fields.Date.context_today(env.user)
    return datetime(today.year, today.month, today.day, 8, 0, 0)


def scope():
    """Workshops in scope and their line-side locations."""
    domain = [('component_location_id', '!=', False)]
    codes = [code.strip() for code in env_value('LINE_SIDE_WORKSHOPS', '').split(',')
             if code.strip()]
    if codes:
        domain.append(('code', 'in', codes))
    workshops = env['sn.mrp.workshop'].search(domain)
    return workshops, workshops.component_location_id


def location_stats(location_ids):
    """Per location on-hand figures, read once in SQL for the report."""
    if not location_ids:
        return []
    env.cr.execute("""
        SELECT q.location_id,
               COUNT(*) AS quant_rows,
               COUNT(DISTINCT q.product_id) AS products,
               COALESCE(SUM(COALESCE(q.quantity, 0)), 0) AS quantity,
               COALESCE(SUM(q.reserved_quantity), 0) AS reserved,
               COUNT(*) FILTER (WHERE q.reserved_quantity <> 0) AS reserved_rows,
               COUNT(*) FILTER (WHERE COALESCE(q.quantity, 0) = 0
                                  AND q.reserved_quantity <> 0) AS reserved_without_stock
          FROM stock_quant q
         WHERE q.location_id IN %s
      GROUP BY q.location_id
    """, (tuple(location_ids),))
    return env.cr.dictfetchall()


def reservation_sources(location_ids):
    """Open move lines sitting on the line-side, grouped by document."""
    if not location_ids:
        return []
    env.cr.execute("""
        SELECT COALESCE(sp.name, mp.name, sm.reference, '-') AS document,
               ml.state AS move_line_state,
               COUNT(*) AS move_lines,
               COALESCE(SUM(ml.quantity), 0) AS quantity
          FROM stock_move_line ml
          JOIN stock_move sm ON sm.id = ml.move_id
          LEFT JOIN stock_picking sp ON sp.id = sm.picking_id
          LEFT JOIN mrp_production mp ON mp.id = sm.raw_material_production_id
         WHERE ml.location_id IN %s
           AND ml.state <> 'done'
      GROUP BY 1, 2
      ORDER BY 3 DESC
    """, (tuple(location_ids),))
    return env.cr.dictfetchall()


def inbound_pickings(location_ids):
    """Open transfers that would deliver stock to the line-side."""
    if not location_ids:
        return env['stock.picking']
    moves = env['stock.move'].search([
        ('location_dest_id', 'in', location_ids),
        ('state', 'not in', ('done', 'cancel')),
        ('picking_id', '!=', False),
    ])
    return moves.picking_id.sorted('name')


def inbound_without_picking(location_ids):
    if not location_ids:
        return env['stock.move']
    return env['stock.move'].search([
        ('location_dest_id', 'in', location_ids),
        ('state', 'not in', ('done', 'cancel')),
        ('picking_id', '=', False),
        ('raw_material_production_id', '=', False),
        ('production_id', '=', False),
    ])


def tracking_distribution(location_ids):
    if not location_ids:
        return []
    env.cr.execute("""
        SELECT pt.tracking AS tracking,
               COUNT(DISTINCT q.product_id) AS products,
               COUNT(*) AS quant_rows
          FROM stock_quant q
          JOIN product_product pp ON pp.id = q.product_id
          JOIN product_template pt ON pt.id = pp.product_tmpl_id
         WHERE q.location_id IN %s AND COALESCE(q.quantity, 0) <> 0
      GROUP BY pt.tracking
    """, (tuple(location_ids),))
    return env.cr.dictfetchall()


def build_report(workshops, locations):
    stats = {row['location_id']: row for row in location_stats(locations.ids)}
    rows = []
    for workshop in workshops:
        location = workshop.component_location_id
        stat = stats.get(location.id, {})
        rows.append({
            'workshop_code': workshop.code,
            'workshop': workshop.name,
            'location': location.complete_name,
            'quant_rows': stat.get('quant_rows', 0),
            'products': stat.get('products', 0),
            'quantity': round(float(stat.get('quantity') or 0.0), 3),
            'reserved': round(float(stat.get('reserved') or 0.0), 3),
            'reserved_rows': stat.get('reserved_rows', 0),
            'reserved_without_stock': stat.get('reserved_without_stock', 0),
        })
    return {
        'mode': env_value('LINE_SIDE_MODE', 'report'),
        'apply': env_value('LINE_SIDE_APPLY') == '1',
        'date': str(business_date()),
        'workshops': rows,
        'tracking': tracking_distribution(locations.ids),
        'open_reservations': reservation_sources(locations.ids),
        'inbound_pickings': [
            {'name': picking.name, 'state': picking.state,
             'origin': picking.origin, 'partner': picking.partner_id.display_name}
            for picking in inbound_pickings(locations.ids)
        ],
        'inbound_moves_without_picking': inbound_without_picking(locations.ids).mapped('reference'),
    }


def report_mode(workshops, locations):
    return build_report(workshops, locations)


def clear_mode(workshops, locations):
    """Release the open claims then book the on-hand quantity down to zero."""
    apply_mode = env_value('LINE_SIDE_APPLY') == '1'
    policy = env_value('LINE_SIDE_INBOUND', 'abort')
    report = build_report(workshops, locations)
    report['cancelled_pickings'] = []
    report['released_lines'] = 0
    report['zeroed_quants'] = 0
    report['dropped_zero_quants'] = 0
    report['residual_reserved_released'] = 0

    pickings = inbound_pickings(locations.ids)
    if pickings and policy == 'abort':
        report['aborted'] = (
            'Inbound transfers are still open; cancel them '
            '(LINE_SIDE_INBOUND=cancel) or ignore them explicitly '
            '(LINE_SIDE_INBOUND=ignore).'
        )
        report['aborted_pickings'] = pickings.mapped('name')
        return report
    if pickings and policy == 'cancel' and apply_mode:
        report['cancelled_pickings'] = pickings.mapped('name')
        for picking in pickings:
            picking.action_cancel()
        env.cr.commit()

    move_lines = env['stock.move.line'].search([
        ('location_id', 'in', locations.ids),
        ('state', '!=', 'done'),
    ])
    report['released_lines'] = len(move_lines)
    if apply_mode and move_lines:
        moves = move_lines.move_id
        move_lines.unlink()
        moves._recompute_state()
        env.cr.commit()

    if apply_mode:
        residual = env['stock.quant'].search([
            ('location_id', 'in', locations.ids),
            ('reserved_quantity', '!=', 0),
        ])
        for quant in residual:
            env['stock.quant']._update_reserved_quantity(
                quant.product_id, quant.location_id, -quant.reserved_quantity,
                lot_id=quant.lot_id, package_id=quant.package_id,
                owner_id=quant.owner_id, strict=True)
            report['residual_reserved_released'] += 1
        env.cr.commit()

    quant_context = {
        'inventory_mode': True,
        'inventory_name': env_value(
            'LINE_SIDE_RESET_NAME',
            'Line-side stock reset %s' % business_date().date()),
    }
    quants = env['stock.quant'].with_context(quant_context).search([
        ('location_id', 'in', locations.ids),
        ('quantity', '!=', 0),
    ])
    if not apply_mode:
        report['quants_to_zero'] = len(quants)
        return report

    quants.write({'inventory_quantity': 0.0})
    for batch in chunks(quants, int(env_value('LINE_SIDE_CHUNK', 200))):
        result = batch.action_apply_inventory(date=business_date())
        if isinstance(result, dict):
            raise RuntimeError('Inventory conflict: %s' % result.get('name'))
        report['zeroed_quants'] += len(batch)
        env.cr.commit()
        print('ZEROED %s / %s' % (report['zeroed_quants'], len(quants)))

    # The cleared store keeps no empty quant: they would only be noise for the
    # reload, and a quant with a NULL quantity refuses a later inventory write.
    before = env['stock.quant'].search_count([('location_id', 'in', locations.ids)])
    env['stock.quant']._unlink_zero_quants()
    after = env['stock.quant'].search_count([('location_id', 'in', locations.ids)])
    report['dropped_zero_quants'] = before - after
    env.cr.commit()

    report['remaining_quants'] = after
    report['remaining_quantity'] = round(sum(
        float(row.get('quantity') or 0.0) for row in location_stats(locations.ids)), 3)
    return report


def read_workbook(path):
    workbook = openpyxl.load_workbook(path, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        raise RuntimeError('The workbook is empty.')
    headers = [cell_text(value).lower() for value in rows[0]]
    missing = [column for column in REQUIRED_COLUMNS if column not in headers]
    if missing:
        raise RuntimeError(
            'Missing column(s) %s; the header line must be %s, found %s.'
            % (', '.join(missing), ' | '.join(REQUIRED_COLUMNS), ' | '.join(headers)))
    index = {column: headers.index(column) for column in headers if column}
    records = []
    for values in rows[1:]:
        if not values or not any(value not in (None, '') for value in values):
            continue
        records.append({column: values[position] for column, position in index.items()})
    return records


def import_mode(workshops, locations):
    """Book the accurate list back in, one physical inventory per line."""
    apply_mode = env_value('LINE_SIDE_APPLY') == '1'
    file_path = env_value('LINE_SIDE_FILE', '/tmp/line_side_stock.xlsx')
    workshop_by_code = {workshop.code: workshop for workshop in workshops}
    report = {
        'mode': 'import',
        'apply': apply_mode,
        'file': file_path,
        'date': str(business_date()),
        'rows': 0,
        'lines': 0,
        'errors': [],
        'missing_products': [],
        'unknown_workshops': [],
        'non_storable_products': [],
        'uom_mismatch': [],
        'serial_quantity': [],
        'duplicate_lines': [],
        'workshop_totals': {},
        'lots_to_create': 0,
        'quants_applied': 0,
    }

    product_by_code = {}
    lines = defaultdict(float)
    for record in read_workbook(file_path):
        report['rows'] += 1
        code = cell_text(record.get('workshop_code')).upper()
        product_code = cell_text(record.get('product_code'))
        lot_name = cell_text(record.get('lot_name'))
        raw_quantity = record.get('quantity')
        try:
            quantity = float(raw_quantity)
        except (TypeError, ValueError):
            report['errors'].append(
                '%s/%s: quantity %r is not a number'
                % (code, product_code, raw_quantity))
            continue
        if quantity <= 0:
            report['errors'].append(
                '%s/%s: quantity %s is not positive' % (code, product_code, quantity))
            continue
        workshop = workshop_by_code.get(code)
        if not workshop:
            report['unknown_workshops'].append(code or '(empty)')
            continue
        if product_code not in product_by_code:
            candidates = env['product.product'].with_context(
                active_test=False).search([('default_code', '=', product_code)])
            in_company = candidates.filtered(
                lambda product: not product.company_id
                or product.company_id == workshop.company_id)
            usable = in_company.filtered(
                lambda product: product.active and product.is_storable)
            product_by_code[product_code] = (
                usable or in_company or candidates).sorted('id')[:1]
        product = product_by_code[product_code]
        if not product:
            report['missing_products'].append(product_code)
            continue
        if not product.is_storable:
            report['non_storable_products'].append(product_code)
            continue
        if product.tracking in ('lot', 'serial') and not lot_name:
            report['errors'].append(
                '%s/%s: the material is tracked, lot_name is mandatory'
                % (code, product_code))
            continue
        if product.tracking == 'serial' and abs(quantity - 1) > 0.0001:
            report['serial_quantity'].append(product_code)
            continue
        uom = cell_text(record.get('uom'))
        if uom and uom != product.uom_id.name:
            report['uom_mismatch'].append(
                '%s: sheet %s, material %s' % (product_code, uom, product.uom_id.name))
        key = (workshop.component_location_id.id, product.id, lot_name)
        if key in lines:
            report['duplicate_lines'].append(
                '%s/%s/%s' % (code, product_code, lot_name))
        lines[key] += quantity
        total = report['workshop_totals'].setdefault(code, 0.0)
        report['workshop_totals'][code] = round(total + quantity, 3)

    report['lines'] = len(lines)
    if not apply_mode:
        return report

    lot_by_key = {}
    for (location_id, product_id, lot_name) in lines:
        product = env['product.product'].browse(product_id)
        lot = env['stock.lot']
        if lot_name:
            lot = env['stock.lot'].search([
                ('name', '=', lot_name),
                ('product_id', '=', product_id),
                '|', ('company_id', '=', False),
                ('company_id', '=', product.company_id.id or env.company.id),
            ], limit=1)
            if not lot:
                company = product.company_id or env.company
                lot = env['stock.lot'].create({
                    'name': lot_name,
                    'product_id': product_id,
                    'company_id': company.id,
                    'kingdee_number': '%s|%s' % (product.default_code or '', lot_name),
                    'supplier_batch_no': lot_name,
                    'arrival_batch_no': business_date().strftime('%Y%m%d'),
                    'initial_quantity': lines[(location_id, product_id, lot_name)],
                })
                report['lots_to_create'] += 1
        lot_by_key[(location_id, product_id, lot_name)] = lot

    quant_context = {
        'inventory_mode': True,
        'inventory_name': env_value(
            'LINE_SIDE_RESET_NAME',
            'Line-side stock import %s' % business_date().date()),
    }
    Quant = env['stock.quant'].with_context(quant_context)
    quants = env['stock.quant']
    for (location_id, product_id, lot_name), quantity in lines.items():
        lot = lot_by_key[(location_id, product_id, lot_name)]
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

    for batch in chunks(quants, int(env_value('LINE_SIDE_CHUNK', 200))):
        result = batch.action_apply_inventory(date=business_date())
        if isinstance(result, dict):
            raise RuntimeError('Inventory conflict: %s' % result.get('name'))
        report['quants_applied'] += len(batch)
        env.cr.commit()
        print('APPLIED %s / %s' % (report['quants_applied'], len(quants)))

    return report


def run():
    mode = env_value('LINE_SIDE_MODE', 'report')
    workshops, locations = scope()
    if not workshops:
        raise RuntimeError('No workshop with a line-side location matches the scope.')
    if mode == 'clear':
        report = clear_mode(workshops, locations)
    elif mode == 'import':
        report = import_mode(workshops, locations)
    else:
        report = report_mode(workshops, locations)
    print('REPORT: %s' % json.dumps(report, ensure_ascii=False, default=str))
    return report


try:
    run()
except Exception:
    traceback.print_exc()
    env.cr.rollback()
    print('FAILED')
