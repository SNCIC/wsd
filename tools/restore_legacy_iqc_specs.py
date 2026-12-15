"""Restore the retired incoming inspection schemes and check items.

The incoming inspection of ``sn_wsd_quality`` was retired with the lean MES
rewrite. Its scheme, scheme line and item tables are still in the database.
This script brings them back onto the QMS:

* the 17 old check items go to ``qms.check.item.library``,
* the old IQC schemes are merged into the matching current spec when the
  family is the same (the old limits and expected values win over the
  placeholder values of the new generic spec),
* the schemes without a current spec are restored as **draft** specs, so they
  stay visible and editable without triggering incoming inspections until a
  product/category scope is set.

The old schemes had no product scope left in the database; for the merged
specs the current product/category scope is kept. The old sampling standard
(GB, 105 lot ranges and 768 plans) is mapped on the current GB/T 2828.1
matrix.

Run it from the Odoo shell with the service stopped or against a copy first:

    IQC_SPEC_RESTORE_APPLY=1 python3 odoo-bin shell \
        -c /etc/odoo/odoo-erp.conf -d odoo_erp --no-http \
        < myaddons/tools/restore_legacy_iqc_specs.py

Without ``IQC_SPEC_RESTORE_APPLY=1`` it only counts what it would change.
"""

import os

from odoo import fields

APPLY = os.environ.get('IQC_SPEC_RESTORE_APPLY', '') == '1'

# Old scheme code -> current spec code, when both describe the same family.
# The old check items then replace the placeholder items of the current spec.
SCHEME_MERGE = {
    'YMDZ-S20K510': 'IQC-YAMIN-DIANZU',
    'GO-EL816': 'IQC-GUANGOU',
    'JZ': 'IQC-JINGZHEN',
    'YJ': 'IQC-YEJING-PING',
    'DLHGQ-SX': 'IQC-DIANLIU-HUGANQI',
}

ITEM_TYPE_MAP = {
    'numeric': 'numeric',
    'pass_fail': 'pass_fail',
    'selection': 'selection',
    'text': 'text',
}
SAMPLE_MODE_MAP = {'per_sample': 'per_sample', 'per_lot': 'per_lot', 'none': 'per_lot'}


def table_exists(cr, table):
    cr.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = %s",
        (table,),
    )
    return bool(cr.fetchone())


def fetch(cr, sql, params=None):
    cr.execute(sql, params or ())
    columns = [description[0] for description in cr.description]
    return [dict(zip(columns, row)) for row in cr.fetchall()]


def library_values(item):
    return {
        'code': item['code'],
        'name': item['name'],
        'category': 'dimension' if item['item_type'] == 'numeric' else 'appearance',
        'input_type': ITEM_TYPE_MAP.get(item['item_type'], 'pass_fail'),
        'defect_level': 'ma',
        'lower_limit': item['lower_limit'] or 0.0,
        'upper_limit': item['upper_limit'] or 0.0,
        'sn_iqc_nominal_value': item['nominal_value'] or 0.0,
        'sn_iqc_tolerance': item['tolerance'] or 0.0,
        'sn_iqc_decimal_places': item['decimal_places'] or 2,
        'sn_iqc_expected_value': item['expected_value'] or False,
        'sn_iqc_sample_record_mode': SAMPLE_MODE_MAP.get(
            item['sample_record_mode'], 'per_lot'),
        'selection_options': item['selection_values'] or False,
        'uom': item['unit'] or False,
        'is_required': bool(item['required']),
        'description': item['instruction'] or False,
        'active': bool(item['active']),
    }


def spec_item_values(line):
    return {
        'sequence': line['sequence'],
        'code': line['item_code'] or line['name'] or 'ITEM',
        'name': line['name'] or line['item_code'] or 'Item',
        'input_type': ITEM_TYPE_MAP.get(line['item_type'], 'pass_fail'),
        'defect_level': 'ma',
        'is_required': bool(line['required']),
        'lower_limit': line['lower_limit'] or 0.0,
        'upper_limit': line['upper_limit'] or 0.0,
        'uom': line['unit'] or False,
        'selection_options': line['selection_values'] or False,
        'sn_iqc_nominal_value': line['nominal_value'] or 0.0,
        'sn_iqc_tolerance': line['tolerance'] or 0.0,
        'sn_iqc_decimal_places': line['decimal_places'] or 2,
        'sn_iqc_expected_value': line['expected_value'] or False,
        'sn_iqc_instruction': line['instruction'] or False,
        'sn_iqc_sample_record_mode': SAMPLE_MODE_MAP.get(
            line['sample_record_mode'], 'per_lot'),
    }


def get_sampling_plan(env, company):
    Plan = env['qms.aql.plan']
    standard = env.ref(
        'sn_wsd_iqc.sampling_standard_gb2828', raise_if_not_found=False)
    plan = Plan.search([('code', '=', 'GB2828-S3-065')], limit=1)
    if plan:
        return plan
    if not APPLY:
        return Plan
    return Plan.create({
        'name': 'GB/T 2828.1 S-3 AQL 0.65',
        'code': 'GB2828-S3-065',
        'inspection_level': 'S-3',
        'default_strictness': 'normal',
        'aql_cr': 0.0,
        'aql_ma': 0.65,
        'aql_mi': 1.5,
        'company_id': company.id if company else env.company.id,
        'sn_iqc_sampling_standard_id': standard.id if standard else False,
    })


def spec_sampling_values(scheme, plan, standard):
    return {
        'sn_iqc_sampling_method': scheme['sampling_method'] or 'aql',
        'sn_iqc_lot_qty_source': scheme['lot_qty_source'] or 'move_line',
        'sn_iqc_sample_selection_method': scheme['sample_selection_method'] or 'systematic',
        'sn_iqc_sample_size': scheme['sample_size'] or 1,
        'sn_iqc_accept_qty': scheme['accept_qty'] or 0,
        'sn_iqc_reject_qty': scheme['reject_qty'] or 1,
        'sn_iqc_sampling_standard_id': standard.id if standard else False,
        'aql_plan_id': plan.id if plan else False,
        'sn_iqc_inspection_basis': scheme['x_inspection_basis'] or False,
    }


def main(env):
    cr = env.cr
    if not table_exists(cr, 'sn_wsd_quality_inspection_scheme'):
        print('no legacy scheme table: nothing to restore')
        return
    Library = env['qms.check.item.library']
    Spec = env['qms.spec']
    standard = env.ref(
        'sn_wsd_iqc.sampling_standard_gb2828', raise_if_not_found=False)
    stats = {}

    items = fetch(cr, """
        SELECT id, code, name, item_type, required, lower_limit, upper_limit,
               nominal_value, expected_value, tolerance, decimal_places,
               unit, selection_values, instruction, active, sample_record_mode
        FROM sn_wsd_quality_inspection_item
        ORDER BY id
    """)
    for item in items:
        existing = Library.search([('code', '=', item['code'])], limit=1)
        if existing:
            stats['library_updated'] = stats.get('library_updated', 0) + 1
            if APPLY:
                existing.write(library_values(item))
        else:
            stats['library_created'] = stats.get('library_created', 0) + 1
            if APPLY:
                Library.create(library_values(item))

    schemes = fetch(cr, """
        SELECT id, code, name, company_id, state, note, x_inspection_basis,
               sampling_method, lot_qty_source, inspection_level,
               switching_mode, aql_value, sample_size, accept_qty, reject_qty,
               sample_selection_method
        FROM sn_wsd_quality_inspection_scheme
        WHERE inspection_type = 'iqc'
        ORDER BY id
    """)
    for scheme in schemes:
        lines = fetch(cr, """
            SELECT sequence, name, item_code, item_type, required,
                   lower_limit, upper_limit, nominal_value, expected_value,
                   tolerance, decimal_places, unit, selection_values,
                   instruction, sample_record_mode
            FROM sn_wsd_quality_inspection_scheme_line
            WHERE scheme_id = %s
            ORDER BY sequence, id
        """, (scheme['id'],))
        target_code = SCHEME_MERGE.get(scheme['code'])
        target = Spec.search([
            ('stage', '=', 'iqc'),
            ('code', '=', target_code),
        ], limit=1) if target_code else Spec.browse()
        merged = bool(target)
        if not target:
            target = Spec.search([
                ('stage', '=', 'iqc'),
                ('code', '=', scheme['code']),
            ], limit=1)
        if target:
            stats['specs_updated' if merged else 'specs_existing'] = \
                stats.get('specs_updated' if merged else 'specs_existing', 0) + 1
            if not APPLY:
                continue
            plan = get_sampling_plan(env, target.company_id)
            values = spec_sampling_values(scheme, plan, standard)
            values['item_ids'] = [fields.Command.clear()] + [
                fields.Command.create(spec_item_values(line))
                for line in lines
            ]
            values['note'] = '\n'.join(filter(None, [
                target.note or '',
                'Restored from legacy IQC scheme %s.' % scheme['code'],
            ]))
            target.write(values)
            if merged:
                target.sn_iqc_state = 'effective'
            continue
        stats['specs_created'] = stats.get('specs_created', 0) + 1
        if not APPLY:
            continue
        plan = get_sampling_plan(env, env['res.company'].browse(
            scheme['company_id']) if scheme['company_id'] else env.company)
        values = spec_sampling_values(scheme, plan, standard)
        values.update({
            'name': scheme['name'] or scheme['code'],
            'code': scheme['code'],
            'stage': 'iqc',
            'company_id': scheme['company_id'] or env.company.id,
            'sn_iqc_state': 'draft',
            'active': True,
            'note': 'Restored from legacy IQC scheme; set the product/category '
                    'scope before activating.',
            'item_ids': [
                fields.Command.create(spec_item_values(line))
                for line in lines
            ],
        })
        Spec.create(values)

    for key in sorted(stats):
        print('%-24s %s' % (key, stats[key]))
    if APPLY:
        env.cr.commit()
        print('legacy IQC specifications committed')
    else:
        print('dry run: set IQC_SPEC_RESTORE_APPLY=1 to write')


main(env)  # noqa: F821 - provided by the Odoo shell
