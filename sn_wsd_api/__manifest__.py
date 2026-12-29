{
    'name': 'SN WSD API',
    'version': '20.0.6.0.0',
    'summary': 'Device REST API bridged on the lean MES kernel '
               '(mes_core / mes_smt / mes_qms / mes_eam / mes_barcode_label)',
    'depends': ['mrp', 'stock', 'mes_core', 'mes_smt', 'mes_qms',
                'mes_eam', 'mes_barcode_label'],
    'data': [
        'views/api_request_log_views.xml',
        'views/api_event_views.xml',
        'views/res_company_views.xml',
        'security/ir.access.csv',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
