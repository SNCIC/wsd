"""Load the minimum packaging of a warehouse sheet into the material master.

The warehouse sends a 收发汇总表 whose 最小包装数 column (E) is the packaging
of the material, with the unit in column D. The material code (A) is the
internal reference of the Odoo product, so the match is exact.

The packaging units of the database are shared: the quantity is expressed in
the unit the existing packagings use (只 on the production catalogue), so a
material counted in a unit of another size (米, factor 1000) is not imported;
it is reported instead of silently converting the wrong way.

Run it with the Odoo shell:

    MIN_PACK_SHEET=/path/to/sheet.xlsx MIN_PACK_APPLY=1 \
        odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/sn_wsd_material/scripts/import_min_packaging_warehouse.py

Environment:
    MIN_PACK_SHEET          workbook path (required)
    MIN_PACK_APPLY          "1" writes, anything else is a dry run
    MIN_PACK_KEEP_EXISTING  "1" keeps a packaging already set on the material
    MIN_PACK_COMPANY_IDS    comma separated company ids the sheet belongs to
    MIN_PACK_CHUNK          rows per commit, default 50
"""

import json
import os

import openpyxl

FILE = os.environ.get('MIN_PACK_SHEET')
APPLY = os.environ.get('MIN_PACK_APPLY') == '1'
KEEP_EXISTING = os.environ.get('MIN_PACK_KEEP_EXISTING') == '1'
CHUNK = int(os.environ.get('MIN_PACK_CHUNK') or 50)

if not FILE:
    raise SystemExit('MIN_PACK_SHEET is not set: give the path of the workbook.')

# Columns of the warehouse sheet (1 based): code, unit, minimum packaging.
COL_CODE = 1
COL_QTY = 5
FIRST_DATA_ROW = 4


def packaging_suffix():
    return env['ir.config_parameter'].sudo().get_param(
        'sn_wsd_material.packaging_suffix', '/Pack')


def packaging_name(quantity, suffix):
    if quantity >= 1000 and quantity % 500 == 0:
        return '%gK' % (quantity / 1000.0)
    return '%g%s' % (quantity, suffix)


def read_rows(path):
    sheet = openpyxl.load_workbook(path, data_only=True).active
    rows = []
    for row in range(FIRST_DATA_ROW, sheet.max_row + 1):
        code = sheet.cell(row, COL_CODE).value
        quantity = sheet.cell(row, COL_QTY).value
        if not isinstance(code, str) or not code.strip():
            continue
        if not isinstance(quantity, (int, float)) or quantity <= 0:
            continue
        rows.append({'code': code.strip(), 'quantity': float(quantity)})
    return rows


def packaging_reference():
    """Unit the packagings of this database are expressed in.

    The packagings are shared by every material, so a single reference keeps
    them consistent (只 on the production catalogue, Units on a bare test
    database). The most used reference of the existing packagings wins.
    """
    packagings = env['uom.uom'].search([('sn_is_packaging_uom', '=', True)])
    counts = {}
    for uom in packagings.filtered('relative_uom_id'):
        counts[uom.relative_uom_id.id] = counts.get(uom.relative_uom_id.id, 0) + 1
    if counts:
        return env['uom.uom'].browse(max(counts, key=counts.get))
    return env.ref('uom.product_uom_unit')


def ensure_packaging(quantity, reference, created):
    uom = env['uom.uom'].search([
        ('sn_is_packaging_uom', '=', True),
        ('relative_factor', '=', quantity),
    ], limit=1)
    if uom:
        return uom
    uom = env['uom.uom'].create({
        'name': packaging_name(quantity, packaging_suffix()),
        'sn_is_packaging_uom': True,
        'relative_uom_id': reference.id,
        'relative_factor': quantity,
    })
    created.append({'id': uom.id, 'name': uom.name, 'quantity': quantity})
    return uom


rows = read_rows(FILE)
company_ids = [int(value) for value in (os.environ.get('MIN_PACK_COMPANY_IDS') or '').split(',') if value.strip()]
domain = [('default_code', '!=', False)]
if company_ids:
    domain.append(('company_id', 'in', company_ids))
templates = env['product.template'].search(domain)
by_code = {}
for template in templates:
    by_code.setdefault(template.default_code.strip(), []).append(template)

reference = packaging_reference()
report = {
    'file': FILE,
    'apply': APPLY,
    'companies': company_ids,
    'reference_unit': reference.name,
    'rows': len(rows),
    'matched': 0,
    'written': 0,
    'overwritten': 0,
    'unchanged': 0,
    'skipped_existing': 0,
    'skipped_unit_count': 0,
    'skipped_unit': [],
    'unmatched_count': 0,
    'unmatched': [],
    'created_packagings': [],
    'errors': [],
}
SAMPLE = 50
created = []

for row in rows:
    candidates = by_code.get(row['code'])
    if not candidates:
        report['unmatched_count'] += 1
        if len(report['unmatched']) < SAMPLE:
            report['unmatched'].append(row)
        continue
    report['matched'] += 1
    if not APPLY:
        continue
    try:
        for template in candidates:
            if template.uom_id.factor != reference.factor:
                report['skipped_unit_count'] += 1
                if len(report['skipped_unit']) < SAMPLE:
                    report['skipped_unit'].append(dict(row, uom=template.uom_id.name))
                continue
            uom = ensure_packaging(row['quantity'], reference, created)
            current = template.sn_min_packaging_uom_id
            if current == uom:
                report['unchanged'] += 1
                continue
            if KEEP_EXISTING and current:
                report['skipped_existing'] += 1
                continue
            template.write({'sn_min_packaging_uom_id': uom.id})
            report['written'] += 1
            if current:
                report['overwritten'] += 1
            if report['written'] % CHUNK == 0:
                env.cr.commit()
    except Exception as error:  # noqa: BLE001 - reported, the batch goes on
        report['errors'].append(dict(row, error=str(error)))

if APPLY and report['written']:
    env.cr.commit()

report['created_packagings'] = created
print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
