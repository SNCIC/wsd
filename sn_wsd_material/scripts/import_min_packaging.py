"""Load the minimum packaging of the materials from the customer workbook.

The workbook lists the electronic components with the customer material code,
the manufacturer part number, the brand and the packaging in K (thousand
pieces). A packaging is a unit of measure in Odoo 19, so the value is written
to the material master as the matching packaging unit created by
``data/uom_packaging_data.xml``.

The manufacturer part number + brand is the key: the customer code groups the
approved alternates and does not identify a packaging. The code and, as a last
resort, the part number alone are tried afterwards.

Run it with the Odoo shell, which prints a JSON report and commits its own
batches when it writes:

    MIN_PACK_FILE=/path/to/workbook.xls MIN_PACK_APPLY=1 \
        odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/sn_wsd_material/scripts/import_min_packaging.py

Environment:
    MIN_PACK_FILE           workbook path (required)
    MIN_PACK_APPLY          "1" writes, anything else is a dry run
    MIN_PACK_KEEP_EXISTING  "1" keeps a packaging already set on the material
    MIN_PACK_CHUNK          rows per commit, default 50
"""

import json
import os
import re

import xlrd

# Columns of the customer workbook, zero based.
COL_CODE = 0
COL_SPEC = 1
COL_BRAND = 2
COL_QTY_K = 4
FIRST_DATA_ROW = 4

PACKAGING_XMLIDS = {
    1.0: 'uom_pack_1k',
    1.5: 'uom_pack_1_5k',
    2.0: 'uom_pack_2k',
    2.5: 'uom_pack_2_5k',
    3.0: 'uom_pack_3k',
    4.0: 'uom_pack_4k',
    5.0: 'uom_pack_5k',
    10.0: 'uom_pack_10k',
}

FILE = os.environ.get('MIN_PACK_FILE')
APPLY = os.environ.get('MIN_PACK_APPLY') == '1'
KEEP_EXISTING = os.environ.get('MIN_PACK_KEEP_EXISTING') == '1'
CHUNK = int(os.environ.get('MIN_PACK_CHUNK') or 50)

if not FILE:
    raise SystemExit('MIN_PACK_FILE is not set: give the path of the workbook.')


def normalize(text):
    text = (text or '').replace('\u3000', ' ').strip()
    text = text.replace('（', '(').replace('）', ')')
    return re.sub(r'\s+', ' ', text).upper()


def without_note(text):
    """Drop a trailing parenthesised note such as (3K) or (CJ)."""
    return re.sub(r'\s*\([^()]*\)\s*$', '', text).strip()


def read_rows(path):
    book = xlrd.open_workbook(path)
    sheet = book.sheet_by_index(0)
    rows = []
    for row in range(FIRST_DATA_ROW, sheet.nrows):
        qty = sheet.cell_value(row, COL_QTY_K)
        if not isinstance(qty, float) or qty <= 0:
            continue
        rows.append({
            'code': str(sheet.cell_value(row, COL_CODE)).strip(),
            'spec': str(sheet.cell_value(row, COL_SPEC)).strip(),
            'brand': str(sheet.cell_value(row, COL_BRAND)).strip(),
            'qty_k': round(qty, 3),
        })
    return rows


def build_indexes():
    templates = env['product.template'].search([('purchase_ok', '=', True)])
    by_spec_brand = {}
    by_spec = {}
    by_code = {}
    for template in templates:
        spec = normalize(template.material_specification)
        brand = normalize(template.brand_id.name) if template.brand_id else ''
        if spec:
            by_spec_brand.setdefault((spec, brand), []).append(template)
            by_spec.setdefault(spec, []).append(template)
        code = normalize(template.default_code)
        if code:
            by_code.setdefault(code, []).append(template)
    return by_spec_brand, by_spec, by_code


def brand_matches(template, brand):
    """The product brand is either unknown or the one the workbook names."""
    return not template.brand_id or normalize(template.brand_id.name) == brand


def match_product(row, by_spec_brand, by_spec, by_code, code_ambiguous):
    spec = normalize(row['spec'])
    brand = normalize(row['brand'])
    for key in ((spec, brand), (without_note(spec), brand)):
        candidates = by_spec_brand.get(key)
        if candidates:
            return candidates, 'spec+brand'
    code = normalize(row['code'])
    if code and code not in code_ambiguous:
        candidates = [t for t in by_code.get(code, []) if brand_matches(t, brand)]
        if len(candidates) == 1:
            return candidates, 'code'
    candidates = [t for t in by_spec.get(without_note(spec), []) if brand_matches(t, brand)]
    if candidates:
        return candidates, 'spec'
    return [], ''


rows = read_rows(FILE)
by_spec_brand, by_spec, by_code = build_indexes()
# A customer code approved for alternates of different packagings does not
# identify the packaging of the product: the code fallback is skipped for it.
code_quantities = {}
for row in rows:
    if row['code']:
        code_quantities.setdefault(normalize(row['code']), set()).add(row['qty_k'])
code_ambiguous = {code for code, quantities in code_quantities.items() if len(quantities) > 1}

report = {
    'file': FILE,
    'apply': APPLY,
    'rows': len(rows),
    'matched': 0,
    'written': 0,
    'skipped_existing': 0,
    'unknown_packaging': [],
    'unmatched_count': 0,
    'unmatched': [],
    'ambiguous_count': 0,
    'ambiguous': [],
    'errors': [],
}
SAMPLE = 50

for row in rows:
    packaging = PACKAGING_XMLIDS.get(row['qty_k'])
    uom = env.ref('sn_wsd_material.%s' % packaging, raise_if_not_found=False) if packaging else False
    if not uom:
        report['unknown_packaging'].append(row)
        continue
    candidates, kind = match_product(row, by_spec_brand, by_spec, by_code, code_ambiguous)
    if not candidates:
        report['unmatched_count'] += 1
        if len(report['unmatched']) < SAMPLE:
            report['unmatched'].append(row)
        continue
    if len(candidates) > 1:
        report['ambiguous_count'] += 1
        if len(report['ambiguous']) < SAMPLE:
            report['ambiguous'].append(
                dict(row, candidates=[t.default_code for t in candidates], kind=kind))
        continue
    template = candidates[0]
    report['matched'] += 1
    if KEEP_EXISTING and template.sn_min_packaging_uom_id:
        report['skipped_existing'] += 1
        continue
    if not APPLY:
        continue
    try:
        template.write({'sn_min_packaging_uom_id': uom.id})
        report['written'] += 1
        if report['written'] % CHUNK == 0:
            env.cr.commit()
    except Exception as error:  # noqa: BLE001 - reported, the batch goes on
        report['errors'].append(dict(row, error=str(error)))

if APPLY and report['written']:
    env.cr.commit()

print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
