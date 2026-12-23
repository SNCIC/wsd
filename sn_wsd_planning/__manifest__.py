# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'Planning',
    'version': '19.0.1.13.0',
    'category': 'Inventory/Inventory',
    'summary': 'Replenishment demand, stock build orders, plan orders and their '
               'release to purchase, production, subcontracting and inter-company',
    'depends': [
        'mes_core',
        'sn_wsd_bom',
        'sn_wsd_purchase',
        'sn_wsd_inter_company',
        'purchase_request',
        'purchase_stock',
        'sale_stock',
        'mrp',
        'mrp_subcontracting',
        'stock',
    ],
    'data': [
        'security/planning_security.xml',
        'security/planning_company_rules.xml',
        'security/ir.model.access.csv',
        'data/mrp_plan_sequences.xml',
        'views/replenishment_demand_views.xml',
        'views/stock_orderpoint_views.xml',
        'views/stock_move_demand_views.xml',
        'views/mrp_plan_views.xml',
        'views/stock_build_views.xml',
        'views/production_shortage_views.xml',
        'wizard/mrp_compute_wizard_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'post_init_hook': '_post_init_refresh',
    'application': True,
    'author': 'WSD',
    'license': 'LGPL-3',
}
