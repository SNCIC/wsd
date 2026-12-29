{
    'name': 'SN WSD BOM',
    'version': '19.0.2.11.0',
    'summary': 'BOM Excel import/export, flat BOM detail list and line batch update',
    'description': 'Import tree-structured ERP BOM Excel exports into mrp.bom through a '
                   'wizard, export the BOM details list and the BOM overview as Excel '
                   'workbooks, and browse every BOM component line in a flat list where '
                   'the parent columns are printed once per BOM.',
    'depends': ['mrp', 'mrp_subcontracting', 'mes_core', 'sn_wsd_base', 'sn_wsd_material', 'sn_wsd_plm', 'sn_wsd_cost'],
    'data': [
        'security/company_rules.xml',
        'security/ir.model.access.csv',
        'views/bom_import_views.xml',
        'views/bom_change_log_views.xml',
        'views/mrp_bom_detail_views.xml',
        'views/mrp_bom_qty_views.xml',
        'views/mrp_bom_views.xml',
        'views/workshop_views.xml',
        'report/mrp_report_bom_structure.xml',
        'wizard/bom_line_batch_update_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_bom/static/src/components/**/*.js',
            'sn_wsd_bom/static/src/components/**/*.xml',
            'sn_wsd_bom/static/src/list/bom_merged_cells_list.js',
            'sn_wsd_bom/static/src/list/bom_merged_cells_list.scss',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
