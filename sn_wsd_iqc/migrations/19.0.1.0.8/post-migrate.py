# -*- coding: utf-8 -*-
"""Server-side defaults for NOT NULL columns this module adds on mes_qms
tables.

Every field below is required with a literal ORM default, but the database
column carries NOT NULL without a server default. Any INSERT that does not
know the column then fails — most notably test processes with a partial
registry (``--test-tags /module`` loads modules in dependency order, so
modules loading before ``sn_wsd_iqc`` cannot see these fields). Mirror the
ORM defaults at the database level; business semantics are unchanged.
"""

_DEFAULTS = {
    'qms_inspection': {
        'sn_iqc_sampling_method': 'fixed',
    },
    'qms_inspection_line': {
        'sn_iqc_sample_record_mode': 'per_lot',
    },
    'qms_check_item_library': {
        'sn_iqc_sample_record_mode': 'per_lot',
    },
    'qms_spec': {
        'sn_iqc_sampling_method': 'fixed',
        'sn_iqc_lot_qty_source': 'picking_product',
        'sn_iqc_sample_selection_method': 'systematic',
        'sn_iqc_state': 'effective',
    },
}


def migrate(cr, version):
    for table, columns in _DEFAULTS.items():
        for column, value in columns.items():
            cr.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = %s",
                (table, column))
            if not cr.fetchone():
                continue
            cr.execute(
                "ALTER TABLE %(table)s ALTER COLUMN %(column)s "
                "SET DEFAULT '%(value)s'" % {
                    'table': table, 'column': column, 'value': value})
