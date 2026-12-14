"""Import the retired incoming inspection configuration and history.

The incoming inspection lived in ``sn_wsd_quality`` until the lean MES
rewrite retired the module. Its tables were kept in the database, and the
generic inspection history was migrated into ``qms.inspection`` by
``tools/migrate_lean_mes.py``. This script brings back what that migration did
not carry:

* incoming inspection schemes -> ``qms.spec`` (IQC stage),
* scheme check items and item groups -> ``qms.spec.item`` /
  ``sn.wsd.iqc.item.group``,
* sampling standards, lot ranges and plan cells ->
  ``sn.wsd.iqc.sampling.standard`` and its rows,
* the incoming fields of the migrated inspections (lot quantity, basis,
  reviewer, manufacturer),
* the PDF reports attached to the retired inspections.

Run it from the Odoo shell with the service stopped or on a copy first:

    MES_IQC_MIGRATION_APPLY=1 python3 odoo-bin shell -c /etc/odoo19.conf \
        -d odoo19 --no-http < myaddons/tools/migrate_legacy_iqc.py

Without ``MES_IQC_MIGRATION_APPLY=1`` the script only counts what it would
create. Every record written is registered in ``ir.model.data`` under the
module ``sn_wsd_iqc_migration`` so a second run resumes instead of
duplicating.
"""

import os
from collections import defaultdict

from odoo import fields

Module = 'sn_wsd_iqc_migration'
APPLY = os.environ.get('MES_IQC_MIGRATION_APPLY', '') == '1'

SAMPLE_RECORD_MODE_MAP = {
    'per_sample': 'per_sample',
    'per_lot': 'per_lot',
    'none': 'per_lot',
}

ITEM_TYPE_MAP = {
    'numeric': 'numeric',
    'number': 'numeric',
    'text': 'text',
    'selection': 'selection',
    'select': 'selection',
    'pass_fail': 'pass_fail',
    'boolean': 'pass_fail',
}


def table_exists(cr, table):
    cr.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_name = %s", (table,))
    return bool(cr.fetchone())


def fetch(cr, sql, params=None):
    cr.execute(sql, params or ())
    columns = [description[0] for description in cr.description]
    return [dict(zip(columns, row)) for row in cr.fetchall()]


def get_mapping(env, model, key):
    data = env['ir.model.data'].sudo().search([
        ('module', '=', Module),
        ('name', '=', '%s__%s' % (model.replace('.', '_'), key)),
    ], limit=1)
    return env[model].browse(data.res_id) if data else env[model].browse()


def mark(env, model, key, record):
    if not APPLY:
        return
    name = '%s__%s' % (model.replace('.', '_'), key)
    data = env['ir.model.data'].sudo().search([
        ('module', '=', Module), ('name', '=', name),
    ], limit=1)
    if not data:
        env['ir.model.data'].sudo().create({
            'module': Module,
            'name': name,
            'model': model,
            'res_id': record.id,
            'noupdate': True,
        })
    else:
        data.res_id = record.id


def count(state, key, amount=1):
    state[key] = state.get(key, 0) + amount


def import_sampling_standards(env, state):
    if not table_exists(env.cr, 'sn_wsd_quality_sampling_standard'):
        return {}
    Standard = env['sn.wsd.iqc.sampling.standard']
    Range = env['sn.wsd.iqc.sampling.lot.range']
    Plan = env['sn.wsd.iqc.sampling.plan']
    standards = fetch(env.cr, """
        SELECT id, name, code, company_id, active, note
        FROM sn_wsd_quality_sampling_standard
        ORDER BY id
    """)
    mapping = {}
    for row in standards:
        key = 'legacy_standard_%s' % row['id']
        standard = get_mapping(env, 'sn.wsd.iqc.sampling.standard', key)
        if not standard:
            code = (row['code'] or 'LEGACY-%s' % row['id']).strip()
            if Standard.search_count([('code', '=', code),
                                      ('company_id', '=', row['company_id'])]):
                code = '%s-%s' % (code, row['id'])
            if not APPLY:
                count(state, 'sampling_standards_would_create')
                mapping[row['id']] = False
                continue
            standard = Standard.create({
                'name': row['name'] or code,
                'code': code,
                'company_id': row['company_id'] or False,
                'active': bool(row['active']),
                'note': row['note'] or False,
            })
            mark(env, 'sn.wsd.iqc.sampling.standard', key, standard)
            count(state, 'sampling_standards_created')
        mapping[row['id']] = standard.id
        if not standard or not APPLY:
            continue
        if table_exists(env.cr, 'sn_wsd_quality_sampling_lot_range'):
            ranges = fetch(env.cr, """
                SELECT inspection_level, lot_qty_min, lot_qty_max,
                       sample_size_code
                FROM sn_wsd_quality_sampling_lot_range
                WHERE standard_id = %s
            """, (row['id'],))
            existing = {
                (record.inspection_level, record.lot_qty_min, record.lot_qty_max)
                for record in standard.lot_range_ids
            }
            for range_row in ranges:
                key_range = (range_row['inspection_level'],
                             range_row['lot_qty_min'], range_row['lot_qty_max'])
                if key_range in existing:
                    continue
                Range.create({
                    'standard_id': standard.id,
                    'inspection_level': range_row['inspection_level'],
                    'lot_qty_min': range_row['lot_qty_min'],
                    'lot_qty_max': range_row['lot_qty_max'],
                    'sample_size_code': range_row['sample_size_code'],
                })
                count(state, 'sampling_ranges_created')
        if table_exists(env.cr, 'sn_wsd_quality_sampling_plan'):
            plans = fetch(env.cr, """
                SELECT switching_mode, sample_size_code, sample_size,
                       aql_value, accept_qty, reject_qty
                FROM sn_wsd_quality_sampling_plan
                WHERE standard_id = %s
            """, (row['id'],))
            existing = {
                (record.switching_mode, record.sample_size_code,
                 round(record.aql_value, 3))
                for record in standard.plan_ids
            }
            for plan_row in plans:
                key_plan = (plan_row['switching_mode'],
                            plan_row['sample_size_code'],
                            round(plan_row['aql_value'], 3))
                if key_plan in existing:
                    continue
                Plan.create({
                    'standard_id': standard.id,
                    'switching_mode': plan_row['switching_mode'],
                    'sample_size_code': plan_row['sample_size_code'],
                    'sample_size': plan_row['sample_size'],
                    'aql_value': plan_row['aql_value'],
                    'accept_qty': plan_row['accept_qty'],
                    'reject_qty': plan_row['reject_qty'],
                })
                count(state, 'sampling_plans_created')
    return mapping


def _relation_ids(env, table, column, scheme_id):
    if not table_exists(env.cr, table):
        return []
    rows = fetch(env.cr, "SELECT %s FROM %s WHERE scheme_id = %%s" % (
        column, table), (scheme_id,))
    return [row[column] for row in rows if row[column]]


def _library_item(env, code, name, values, state):
    if not code:
        return env['qms.check.item.library']
    library = env['qms.check.item.library'].search([('code', '=', code)], limit=1)
    if library:
        return library
    if not APPLY:
        count(state, 'library_items_would_create')
        return env['qms.check.item.library']
    library = env['qms.check.item.library'].create({
        'code': code,
        'name': name or code,
        'input_type': values.get('input_type', 'pass_fail'),
        'defect_level': values.get('defect_level', 'ma'),
        'lower_limit': values.get('lower_limit', 0.0),
        'upper_limit': values.get('upper_limit', 0.0),
        'uom': values.get('uom') or False,
        'selection_options': values.get('selection_values') or False,
        'sn_iqc_tolerance': values.get('tolerance') or 0.0,
        'is_required': bool(values.get('required', True)),
    })
    count(state, 'library_items_created')
    return library


def import_schemes(env, state, standard_map):
    if not table_exists(env.cr, 'sn_wsd_quality_inspection_scheme'):
        return
    Spec = env['qms.spec']
    SpecItem = env['qms.spec.item']
    Group = env['sn.wsd.iqc.item.group']
    schemes = fetch(env.cr, """
        SELECT id, name, code, company_id, inspection_type, state, note,
               x_inspection_basis, sampling_method, lot_qty_source,
               inspection_level, switching_mode, aql_value, sample_size,
               accept_qty, reject_qty, sample_selection_method,
               sampling_standard_id
        FROM sn_wsd_quality_inspection_scheme
        WHERE inspection_type = 'iqc'
        ORDER BY id
    """)
    for row in schemes:
        key = 'legacy_scheme_%s' % row['id']
        spec = get_mapping(env, 'qms.spec', key)
        if not spec:
            code = (row['code'] or 'LEGACY-IQC-%s' % row['id']).strip()
            if Spec.search_count([('code', '=', code),
                                  ('company_id', '=', row['company_id'])]):
                code = '%s-%s' % (code, row['id'])
            if not APPLY:
                count(state, 'specs_would_create')
                continue
            spec = Spec.create({
                'name': row['name'] or code,
                'code': code,
                'stage': 'iqc',
                'company_id': row['company_id'] or env.company.id,
                'sn_iqc_state': row['state'] or 'effective',
                'sn_iqc_sampling_method': row['sampling_method'] or 'fixed',
                'sn_iqc_lot_qty_source': row['lot_qty_source'] or 'picking_product',
                'sn_iqc_sample_selection_method': row['sample_selection_method'] or 'systematic',
                'sn_iqc_sample_size': row['sample_size'] or 1,
                'sn_iqc_accept_qty': row['accept_qty'] or 0,
                'sn_iqc_reject_qty': row['reject_qty'] or 1,
                'sn_iqc_inspection_basis': row['x_inspection_basis'] or False,
                'sn_iqc_sampling_standard_id': standard_map.get(
                    row['sampling_standard_id']) or False,
                'note': row['note'] or False,
            })
            mark(env, 'qms.spec', key, spec)
            count(state, 'specs_created')
        if not spec or not APPLY:
            continue
        template_ids = _relation_ids(
            env, 'sn_wsd_quality_inspection_scheme_product_tmpl_rel',
            'product_tmpl_id', row['id'])
        categ_ids = _relation_ids(
            env, 'sn_wsd_quality_inspection_scheme_product_categ_rel',
            'categ_id', row['id'])
        if template_ids:
            spec.sn_iqc_product_tmpl_ids = [fields.Command.set(template_ids)]
        if categ_ids:
            spec.sn_iqc_product_categ_ids = [fields.Command.set(categ_ids)]
        if table_exists(env.cr, 'sn_wsd_quality_inspection_item_group') \
                and table_exists(env.cr, 'sn_wsd_quality_inspection_scheme_item_group_rel'):
            group_ids = _relation_ids(
                env, 'sn_wsd_quality_inspection_scheme_item_group_rel',
                'group_id', row['id'])
            for group_id in group_ids:
                group_key = 'legacy_item_group_%s' % group_id
                new_group = get_mapping(env, 'sn.wsd.iqc.item.group', group_key)
                if not new_group:
                    group_rows = fetch(env.cr, """
                        SELECT id, name, code, company_id, note
                        FROM sn_wsd_quality_inspection_item_group
                        WHERE id = %s
                    """, (group_id,))
                    if not group_rows:
                        continue
                    group_row = group_rows[0]
                    new_group = Group.create({
                        'name': group_row['name'] or 'Legacy group %s' % group_id,
                        'code': (group_row['code'] or 'LEGACY-G%s' % group_id),
                        'company_id': group_row['company_id'] or env.company.id,
                        'note': group_row['note'] or False,
                    })
                    mark(env, 'sn.wsd.iqc.item.group', group_key, new_group)
                    count(state, 'item_groups_created')
                    if table_exists(env.cr, 'sn_wsd_quality_inspection_item_group_line'):
                        group_lines = fetch(env.cr, """
                            SELECT item_code, name, item_type, required,
                                   lower_limit, upper_limit, nominal_value,
                                   tolerance, unit, selection_values, instruction
                            FROM sn_wsd_quality_inspection_item_group_line
                            WHERE group_id = %s
                            ORDER BY sequence, id
                        """, (group_id,))
                        for group_line in group_lines:
                            library = _library_item(
                                env, group_line['item_code'], group_line['name'], {
                                    'input_type': ITEM_TYPE_MAP.get(
                                        group_line['item_type'], 'pass_fail'),
                                    'lower_limit': group_line['lower_limit'] or 0.0,
                                    'upper_limit': group_line['upper_limit'] or 0.0,
                                    'uom': group_line['unit'],
                                    'selection_values': group_line['selection_values'],
                                    'tolerance': group_line['tolerance'],
                                    'required': group_line['required'],
                                }, state)
                            if library:
                                new_group.item_ids = [fields.Command.link(library.id)]
                if new_group:
                    spec.sn_iqc_item_group_ids = [
                        fields.Command.link(new_group.id)]
        if table_exists(env.cr, 'sn_wsd_quality_inspection_scheme_line'):
            lines = fetch(env.cr, """
                SELECT sequence, name, item_code, item_type, required,
                       lower_limit, upper_limit, nominal_value, decimal_places,
                       expected_value, selection_values, tolerance, unit,
                       sample_record_mode, instruction
                FROM sn_wsd_quality_inspection_scheme_line
                WHERE scheme_id = %s
                ORDER BY sequence, id
            """, (row['id'],))
            existing = {item.code for item in spec.item_ids}
            for line in lines:
                if line['item_code'] and line['item_code'] in existing:
                    continue
                SpecItem.create({
                    'spec_id': spec.id,
                    'sequence': line['sequence'] or 10,
                    'code': line['item_code'] or line['name'] or 'ITEM',
                    'name': line['name'] or line['item_code'] or 'Item',
                    'input_type': ITEM_TYPE_MAP.get(
                        line['item_type'], 'pass_fail'),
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
                    'sn_iqc_sample_record_mode': SAMPLE_RECORD_MODE_MAP.get(
                        line['sample_record_mode'], 'per_lot'),
                })
                count(state, 'spec_items_created')


def import_inspection_history(env, state):
    if not table_exists(env.cr, 'sn_wsd_quality_inspection'):
        return
    data = env['ir.model.data'].sudo().search([
        ('module', '=', 'sn_wsd_mes_migration'),
        ('name', 'like', 'qms_inspection__sn_wsd_quality_inspection_%'),
    ])
    for mapping in data:
        inspection = env['qms.inspection'].browse(mapping.res_id).exists()
        if not inspection or inspection.stage != 'iqc':
            continue
        legacy_id = int(mapping.name.rsplit('_', 1)[-1])
        rows = fetch(env.cr, """
            SELECT lot_qty, sample_size, sampling_method, x_inspection_basis,
                   x_reviewer_id, manufacturer, lot_id
            FROM sn_wsd_quality_inspection
            WHERE id = %s
        """, (legacy_id,))
        if not rows:
            continue
        row = rows[0]
        if not APPLY:
            count(state, 'inspections_would_update')
            continue
        inspection.write({
            'sn_iqc_lot_qty': row['lot_qty'] or 0,
            'sn_iqc_sampling_method': row['sampling_method'] or 'fixed',
            'sn_iqc_inspection_basis': row['x_inspection_basis'] or False,
            'sn_iqc_reviewer_id': row['x_reviewer_id'] or False,
            'sn_iqc_manufacturer': row['manufacturer'] or False,
        })
        if row['lot_id'] and not inspection.lot_id:
            inspection.lot_id = row['lot_id']
        count(state, 'inspections_updated')


def import_attachments(env, state):
    if not table_exists(env.cr, 'ir_attachment'):
        return
    attachments = env['ir.attachment'].sudo().search([
        ('res_model', '=', 'sn.wsd.quality.inspection')])
    for attachment in attachments:
        mapping = env['ir.model.data'].sudo().search([
            ('module', '=', 'sn_wsd_mes_migration'),
            ('model', '=', 'qms.inspection'),
            ('res_id', '=', attachment.res_id),
        ], limit=1)
        if not mapping:
            continue
        inspection = env['qms.inspection'].browse(mapping.res_id).exists()
        if not inspection:
            continue
        if not APPLY:
            count(state, 'attachments_would_move')
            continue
        attachment.sudo().write({
            'res_model': 'qms.inspection',
            'res_id': inspection.id,
        })
        count(state, 'attachments_moved')


def main(env):
    state = {}
    print('sn_wsd_iqc migration: %s' % ('APPLY' if APPLY else 'DRY RUN'))
    standard_map = import_sampling_standards(env, state)
    import_schemes(env, state, standard_map)
    import_inspection_history(env, state)
    import_attachments(env, state)
    for key in sorted(state):
        print('  %-36s %s' % (key, state[key]))
    if APPLY:
        env.cr.commit()
        print('sn_wsd_iqc migration: committed')


main(env)  # noqa: F821 - provided by the Odoo shell
