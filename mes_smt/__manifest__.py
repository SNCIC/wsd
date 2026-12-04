# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES SMT & Material Control',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'SMT Double-Side BOM, Feeder Table Poka-Yoke, Station Feed Traceability, Solder Paste, MSD & Tooling Control',
    'depends': ['mes_core', 'stock', 'mrp', 'mail'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_smt_rules.xml',
        'data/mes_msl_rule_data.xml',
        'views/mes_wizard_views.xml',
        'views/mrp_bom_views.xml',
        'views/mrp_workcenter_views.xml',
        'views/product_template_views.xml',
        'views/stock_lot_views.xml',
        'views/mes_feeder_views.xml',
        'views/mes_smt_program_views.xml',
        'views/mes_station_feed_views.xml',
        'views/mes_msl_views.xml',
        'views/mes_tooling_views.xml',
        'views/mes_smt_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_smt/static/src/**/*',
        ],
    },
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
