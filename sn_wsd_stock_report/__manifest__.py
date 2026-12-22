{
    'name': 'SN WSD Stock Report',
    'version': '19.0.2.5.1',
    'summary': 'Stock in/out balance report (with drill-down detail) and quant valuation aggregation',
    'category': 'Inventory/Inventory',
    'depends': ['stock', 'stock_account', 'sn_wsd_material', 'sn_wsd_stock'],
    'data': [
        'security/ir.model.access.csv',
        'security/sn_wsd_stock_report_rules.xml',
        'views/stock_balance_report_views.xml',
        'views/stock_balance_detail_views.xml',
        'views/stock_balance_wizard_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
