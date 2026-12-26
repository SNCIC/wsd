# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES 批量报工',
    'version': '19.0.2.0.0',
    'category': 'Manufacturing/MES',
    'summary': 'Batch work report across manufacturing orders with automatic finished goods receipt',
    'depends': ['mes_core', 'mes_team', 'mes_erp_partial_sync'],
    'data': [
        'security/ir.model.access.csv',
        'wizard/mes_batch_work_report_wizard_views.xml',
        'views/mrp_production_views.xml',
        'views/mes_work_report_views.xml',
        'views/mes_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_batch_report/static/src/views/fields/process_grouped/process_grouped.xml',
            'mes_batch_report/static/src/views/fields/process_grouped/process_grouped.js',
            'mes_batch_report/static/src/views/fields/process_grouped/process_grouped.scss',
            'mes_batch_report/static/src/views/fields/weight_fixed_autosplit/weight_fixed_autosplit.js',
            'mes_batch_report/static/src/views/fields/weight_fixed_autosplit/weight_fixed_autosplit.scss',
            'mes_batch_report/static/src/batch_workbench/workbench.xml',
            'mes_batch_report/static/src/batch_workbench/workbench.js',
            'mes_batch_report/static/src/batch_workbench/workbench.scss',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
