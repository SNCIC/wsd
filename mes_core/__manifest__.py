# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Core',
    'version': '19.0.1.1.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Electronics MES Core: DAG Routing, SN/Panel Tracking, Testing, 3-Code Packing, Dual-Mode Reporting & ERP Bridge',
    'depends': ['web', 'mrp', 'stock', 'hr', 'mail'],
    'data': [
        'security/mes_security.xml',
        'security/ir.model.access.csv',
        'security/mes_core_rules.xml',
        'data/mes_sequence_data.xml',
        'data/mes_operation_template_data.xml',
        'views/mrp_workcenter_views.xml',
        'views/mes_team_views.xml',
        'views/mes_operation_template_views.xml',
        'views/mes_esop_views.xml',
        'views/product_views.xml',
        'views/mrp_production_views.xml',
        'views/mes_route_views.xml',
        'views/mes_unit_views.xml',
        'views/mes_test_views.xml',
        'views/mes_package_views.xml',
        'views/mes_work_report_views.xml',
        'views/mes_repair_views.xml',
        'views/mes_erp_sync_views.xml',
        'views/mes_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_core/static/src/**/*',
        ],
    },
    'application': True,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
