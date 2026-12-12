# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES 批量报工',
    'version': '19.0.1.0.1',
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
    'installable': True,
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
