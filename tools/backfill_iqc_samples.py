"""Restore the incoming inspection samples and measurements of a database.

The lean MES migration moved the retired ``sn_wsd_quality`` inspection headers
and lines into ``qms.inspection`` but did not carry the sample ledger or the
measurements. The old tables are still in the database. This script copies
them back:

* one ``sn.wsd.iqc.sample`` per old sample (or per measurement sequence when
  the old inspection kept no sample rows),
* one ``sn.wsd.iqc.sample.value`` per old measurement, linked to the sample of
  the same sequence,
* the item type, limits, nominal value, tolerance, decimal places, expected
  value and sample recording mode of the old check items.

Run it from the Odoo shell, with the service stopped or against a copy first:

    IQC_BACKFILL_APPLY=1 python3 odoo-bin shell -c /etc/odoo/odoo-erp.conf \
        -d odoo_erp --no-http < myaddons/tools/backfill_iqc_samples.py

Without ``IQC_BACKFILL_APPLY=1`` it only counts what it would create. The
script is idempotent: existing samples are matched by sequence and existing
measurements by (line, sample, sequence).
"""

import os
from collections import defaultdict

APPLY = os.environ.get('IQC_BACKFILL_APPLY', '') == '1'
MAPPING_MODULE = 'sn_wsd_mes_migration'
ITEM_TYPE_MAP = {
    'numeric': 'numeric',
    'pass_fail': 'pass_fail',
    'selection': 'selection',
    'text': 'text',
}
SAMPLE_MODE_MAP = {'per_sample': 'per_sample', 'per_lot': 'per_lot'}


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


def mapped_inspection(env, legacy_id):
    data = env['ir.model.data'].sudo().search([
        ('module', '=', MAPPING_MODULE),
        ('name', '=', 'qms_inspection__sn_wsd_quality_inspection_%s'
         % legacy_id),
    ], limit=1)
    return env['qms.inspection'].browse(data.res_id) if data else \
        env['qms.inspection']


def main(env):
    cr = env.cr
    if not table_exists(cr, 'sn_wsd_quality_inspection_sample_value'):
        print('no legacy sample value table: nothing to restore')
        return
    Sample = env['sn.wsd.iqc.sample']
    Value = env['sn.wsd.iqc.sample.value']

    legacy_ids = set()
    for table in (
            'sn_wsd_quality_inspection_sample',
            'sn_wsd_quality_inspection_sample_value'):
        if not table_exists(cr, table):
            continue
        rows = fetch(cr, 'SELECT DISTINCT inspection_id FROM "%s"' % table)
        legacy_ids |= {row['inspection_id'] for row in rows if row['inspection_id']}

    stats = defaultdict(int)
    for legacy_id in sorted(legacy_ids):
        inspection = mapped_inspection(env, legacy_id)
        if not inspection or inspection.stage != 'iqc':
            stats['inspections_skipped'] += 1
            continue
        stats['inspections'] += 1

        old_lines = fetch(cr, """
            SELECT id, sequence, item_code, name, item_type, required,
                   lower_limit, upper_limit, nominal_value, tolerance,
                   decimal_places, expected_value, selection_values, unit,
                   instruction, sample_record_mode
            FROM sn_wsd_quality_inspection_line
            WHERE inspection_id = %s
            ORDER BY sequence, id
        """, (legacy_id,))
        new_lines = inspection.line_ids
        line_map = {}
        for old_line in old_lines:
            line = new_lines.filtered(
                lambda record, code=old_line['item_code']: record.code == code
            )[:1]
            if not line:
                line = new_lines.filtered(
                    lambda record, sequence=old_line['sequence']:
                    record.sequence == sequence
                )[:1]
            if not line:
                continue
            line_map[old_line['id']] = line
            if not APPLY:
                stats['lines_would_update'] += 1
                continue
            line.write({
                'input_type': ITEM_TYPE_MAP.get(
                    old_line['item_type'], 'pass_fail'),
                'lower_limit': old_line['lower_limit'] or 0.0,
                'upper_limit': old_line['upper_limit'] or 0.0,
                'uom': old_line['unit'] or False,
                'selection_options': old_line['selection_values'] or False,
                'sn_iqc_nominal_value': old_line['nominal_value'] or 0.0,
                'sn_iqc_tolerance': old_line['tolerance'] or 0.0,
                'sn_iqc_decimal_places': old_line['decimal_places'] or 2,
                'sn_iqc_expected_value': old_line['expected_value'] or False,
                'sn_iqc_instruction': old_line['instruction'] or False,
                'sn_iqc_sample_record_mode': SAMPLE_MODE_MAP.get(
                    old_line['sample_record_mode'], 'per_sample'),
                'is_required': bool(old_line['required']),
            })
            stats['lines_updated'] += 1

        old_samples = fetch(cr, """
            SELECT id, sequence, name, qty, result, note, lot_id
            FROM sn_wsd_quality_inspection_sample
            WHERE inspection_id = %s
            ORDER BY sequence, id
        """, (legacy_id,)) if table_exists(
            cr, 'sn_wsd_quality_inspection_sample') else []
        old_values = fetch(cr, """
            SELECT id, line_id, sample_id, sequence, measured_value,
                   text_value, result, note, measured_at
            FROM sn_wsd_quality_inspection_sample_value
            WHERE inspection_id = %s
            ORDER BY line_id, sequence, id
        """, (legacy_id,))

        sequences = [sample['sequence'] for sample in old_samples]
        sequences += [value['sequence'] for value in old_values]
        sequences += [inspection.sample_qty or 1]
        sample_count = max(sequences or [1])
        existing_samples = {sample.sequence: sample
                            for sample in inspection.sn_iqc_sample_ids}
        old_sample_map = {}
        sample_by_sequence = dict(existing_samples)
        default_result = inspection.result if inspection.result in (
            'pass', 'fail') else 'pending'
        for old_sample in old_samples:
            sequence = old_sample['sequence']
            sample = sample_by_sequence.get(sequence)
            if not sample:
                if not APPLY:
                    stats['samples_would_create'] += 1
                    continue
                sample = Sample.create({
                    'inspection_id': inspection.id,
                    'sequence': sequence,
                    'name': old_sample['name'] or 'Sample %s' % sequence,
                    'qty': old_sample['qty'] or 1,
                    'result': old_sample['result'] or default_result,
                    'note': old_sample['note'] or False,
                    'lot_id': inspection.lot_id.id or False,
                })
                stats['samples_created'] += 1
                sample_by_sequence[sequence] = sample
            old_sample_map[old_sample['id']] = sample
        for sequence in range(1, sample_count + 1):
            if sequence in sample_by_sequence:
                continue
            if not APPLY:
                stats['samples_would_create'] += 1
                continue
            sample = Sample.create({
                'inspection_id': inspection.id,
                'sequence': sequence,
                'name': 'Sample %s' % sequence,
                'qty': 1,
                'result': default_result,
                'lot_id': inspection.lot_id.id or False,
            })
            stats['samples_created'] += 1
            sample_by_sequence[sequence] = sample

        existing_values = {
            (value.line_id.id, value.sample_id.id or False, value.sequence)
            for value in inspection.sn_iqc_sample_value_ids
        }
        for old_value in old_values:
            line = line_map.get(old_value['line_id'])
            if not line:
                stats['values_skipped_line'] += 1
                continue
            sample = False
            if old_value['sample_id']:
                sample = old_sample_map.get(old_value['sample_id'])
            if not sample:
                sample = sample_by_sequence.get(old_value['sequence'])
            key = (line.id, sample.id if sample else False,
                   old_value['sequence'])
            if key in existing_values:
                stats['values_existing'] += 1
                continue
            if not APPLY:
                stats['values_would_create'] += 1
                continue
            vals = {
                'inspection_id': inspection.id,
                'line_id': line.id,
                'sample_id': sample.id if sample else False,
                'sequence': old_value['sequence'],
                'measured_value': old_value['measured_value'] or 0.0,
                'text_value': old_value['text_value'] or False,
                'result': old_value['result'] or 'pending',
                'note': old_value['note'] or False,
                'measured_at': old_value['measured_at'] or False,
            }
            if line.input_type == 'pass_fail':
                vals['pass_fail_val'] = (
                    'pass' if old_value['result'] == 'pass'
                    else 'fail' if old_value['result'] == 'fail' else False)
            elif line.input_type == 'selection':
                vals['selection_value'] = old_value['text_value'] or False
            Value.create(vals)
            stats['values_created'] += 1

        if APPLY:
            inspection._sn_iqc_sync_sample_results()
            stats['inspections_updated'] += 1
        else:
            print('would restore', inspection.code,
                  'samples', len(old_samples) or sample_count,
                  'values', len(old_values))

    for key in sorted(stats):
        print('%-28s %s' % (key, stats[key]))
    if APPLY:
        env.cr.commit()
        print('incoming inspection samples committed')


main(env)  # noqa: F821 - provided by the Odoo shell
