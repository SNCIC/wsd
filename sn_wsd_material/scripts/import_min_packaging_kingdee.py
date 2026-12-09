"""Load the minimum packaging of the materials from the Kingdee catalogue.

Kingdee keeps the packaging as a quantity on the material
(``SubHeadEntity4.FIncreaseQty``, called 最小包装量 in the UI). Odoo 19 keeps
it as a packaging unit, so the quantity is mapped to the packaging unit of
that size; the units missing from the module data are created on the fly and
flagged as packaging units, which keeps the material master selectable.

The material code of Kingdee is the internal reference of the Odoo product,
so the match is exact and does not need the brand or the specification.

Export the catalogue with the Kingdee MCP first (query_bill_to_file, ndjson):
    FNumber, FName, FSpecification, FIncreaseQty, FBaseUnitId.FNumber

Run it with the Odoo shell, which prints a JSON report and commits its own
batches when it writes:

    MIN_PACK_KD_FILE=/path/to/bd_material.ndjson MIN_PACK_APPLY=1 \
        odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http \
        < myaddons/sn_wsd_material/scripts/import_min_packaging_kingdee.py

Environment:
    MIN_PACK_KD_FILE        Kingdee catalogue export (required)
    MIN_PACK_APPLY          "1" writes, anything else is a dry run
    MIN_PACK_KEEP_EXISTING  "1" keeps a packaging already set on the material
    MIN_PACK_COMPANY_IDS    comma separated company ids the catalogue belongs
                            to; recommended on a multi-company database
    MIN_PACK_CHUNK          rows per commit, default 50
"""

import json
import os

FILE = os.environ.get('MIN_PACK_KD_FILE')
APPLY = os.environ.get('MIN_PACK_APPLY') == '1'
KEEP_EXISTING = os.environ.get('MIN_PACK_KEEP_EXISTING') == '1'
CHUNK = int(os.environ.get('MIN_PACK_CHUNK') or 50)

if not FILE:
    raise SystemExit('MIN_PACK_KD_FILE is not set: give the path of the export.')


def packaging_suffix():
    """Name suffix of the pack sizes that are not a whole K.

    Kept in a system parameter rather than in this file so the label stays a
    data value (the operators count reels in 只, a pack is written 500/包).
    """
    return env['ir.config_parameter'].sudo().get_param(
        'sn_wsd_material.packaging_suffix', '/Pack')


def packaging_name(quantity, suffix):
    """Name a packaging by the largest round quantity it holds."""
    if quantity >= 1000 and quantity % 500 == 0:
        return '%gK' % (quantity / 1000.0)
    return '%g%s' % (quantity, suffix)


def read_catalogue(path):
    rows = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            code = (record.get('FNumber') or '').strip()
            quantity = record.get('FIncreaseQty') or 0.0
            if code:
                rows.append({'code': code, 'quantity': float(quantity)})
    return rows


def ensure_packaging(quantity, reference, created):
    """The packaging unit of that size, created the first time it is used.

    The unit is shared by every material of that size, so it is looked up by
    its quantity alone and points at the unit of the material it serves (只,
    not the generic Units of the database). A packaging created by the module
    data therefore follows the first material that uses it instead of
    duplicating a second packaging of the same size.
    """
    uom = env['uom.uom'].search([
        ('sn_is_packaging_uom', '=', True),
        ('relative_factor', '=', quantity),
    ], limit=1)
    if uom:
        if reference and uom.relative_uom_id != reference:
            uom.write({'relative_uom_id': reference.id})
        return uom
    uom = env['uom.uom'].create({
        'name': packaging_name(quantity, packaging_suffix()),
        'sn_is_packaging_uom': True,
        'relative_uom_id': reference.id,
        'relative_factor': quantity,
    })
    created.append({'id': uom.id, 'name': uom.name, 'quantity': quantity})
    return uom


rows = read_catalogue(FILE)
company_ids = [int(value) for value in (os.environ.get('MIN_PACK_COMPANY_IDS') or '').split(',') if value.strip()]
domain = [('default_code', '!=', False)]
if company_ids:
    # A catalogue of one Kingdee account belongs to the products of its
    # companies only: another company may carry the same code for a different
    # material, which must not inherit this packaging.
    domain.append(('company_id', 'in', company_ids))
templates = env['product.template'].search(domain)
by_code = {}
for template in templates:
    by_code.setdefault(template.default_code.strip(), []).append(template)

report = {
    'file': FILE,
    'apply': APPLY,
    'companies': company_ids,
    'rows': len(rows),
    'without_packaging': 0,
    'matched': 0,
    'written': 0,
    'cleared': 0,
    'skipped_existing': 0,
    'unmatched_count': 0,
    'unmatched': [],
    'created_packagings': [],
    'errors': [],
}
SAMPLE = 50
created = []

for row in rows:
    if row['quantity'] <= 0:
        report['without_packaging'] += 1
        continue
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
        uom = ensure_packaging(row['quantity'], candidates[0].uom_id, created)
        for template in candidates:
            if KEEP_EXISTING and template.sn_min_packaging_uom_id:
                report['skipped_existing'] += 1
                continue
            template.write({'sn_min_packaging_uom_id': uom.id})
            report['written'] += 1
            if report['written'] % CHUNK == 0:
                env.cr.commit()
    except Exception as error:  # noqa: BLE001 - reported, the batch goes on
        report['errors'].append(dict(row, error=str(error)))

if APPLY and report['written']:
    env.cr.commit()

report['created_packagings'] = created
print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
