{
    'name': 'SN WSD Purchase Contract Report',
    'version': '19.0.4.16.0',
    'summary': 'Purchase contract fields, purchase detail tracking, vendor price sync, '
               'supplier-only vendor field and vendor billing from receipts',
    'depends': ['purchase', 'sale', 'purchase_request', 'account', 'stock', 'sn_wsd_mrp', 'sn_wsd_material', 'sn_wsd_code_rule', 'sn_wsd_list', 'sn_wsd_prn'],
    'data': [
        'security/ir.model.access.csv',
        'data/purchase_contract_data.xml',
        'data/purchase_request_code_rule.xml',
        'views/purchase_order_views.xml',
        'views/purchase_request_views.xml',
        'views/purchase_detail_views.xml',
        'views/material_code_views.xml',
        'views/stock_picking_prn_views.xml',
        'views/stock_picking_bill_views.xml',
        'views/stock_move_bill_views.xml',
        'views/account_move_bill_views.xml',
        'wizard/sn_purchase_order_rename_views.xml',
        'wizard/sn_vendor_bill_wizard_views.xml',
        'report/purchase_contract_templates.xml',
        'report/purchase_contract_default_templates.xml',
        'report/purchase_contract_reports.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_purchase/static/src/js/office_report_handler.js',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
