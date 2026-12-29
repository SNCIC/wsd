# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES ESOP',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Product x Operation ESOP work instructions: versioned controlled documents, station board and shopfloor SOP panel',
    'depends': ['mes_core'],
    'data': [
        'views/mes_esop_views.xml',
        'views/product_views.xml',
        'views/mes_menus.xml',
        'security/ir.access.csv',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_esop/static/src/esop_board/**/*',
            'mes_esop/static/src/scan_workbench/**/*',
        ],
    },
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
