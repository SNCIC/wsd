{
    'name': 'SN WSD Stock Notices',
    'version': '19.0.1.13.3',
    'summary': 'Sales delivery notices and internal transfer notices sent to '
               'the warehouse keeper, validated across their transfers and '
               'printed on one consolidated dot-matrix sheet, with the sales '
               'billing sheet of the notice',
    'category': 'Inventory/Inventory',
    'depends': ['sn_wsd_sale', 'sn_wsd_stock', 'sn_wsd_partner', 'sn_wsd_prn',
                'sn_wsd_list'],
    'data': [
        'security/company_rules.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence.xml',
        'report/delivery_notice_reports.xml',
        'views/delivery_notice_views.xml',
        'views/transfer_notice_views.xml',
        'views/notice_detail_views.xml',
        'views/wizard_views.xml',
        'views/sale_order_views.xml',
        'views/sale_order_line_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
