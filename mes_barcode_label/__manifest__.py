# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Barcode & Label Center',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Dynamic Barcode Rules, External SN Pool, ZPL/QWeb Dual-Engine Labels & Anti-Reprint Approval',
    'depends': ['mes_core', 'stock', 'mrp', 'mail'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_barcode_label_rules.xml',
        'report/mes_label_report.xml',
        'views/mes_barcode_rule_views.xml',
        'views/mes_sn_pool_views.xml',
        'views/mes_label_template_views.xml',
        'views/mes_label_print_log_views.xml',
        'views/mes_unit_package_views.xml',
        'views/mes_pda_print_views.xml',
        'views/mes_barcode_label_menus.xml',
    ],
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
    'assets': {
        'web.assets_backend': [
            'mes_barcode_label/static/src/pda_print/**/*.js',
            'mes_barcode_label/static/src/pda_print/**/*.scss',
            'mes_barcode_label/static/src/pda_print/**/*.xml',
        ],
    },
}
