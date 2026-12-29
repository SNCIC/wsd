{
    'name': 'SN WSD Label Center',
    'version': '20.0.1.3.0',
    'summary': 'Designable label templates with ZPL / CPCL-JSON rendering',
    'category': 'Manufacturing/Manufacturing',
    'depends': ['mail', 'mrp', 'sn_wsd_field'],
    'data': [
        'security/label_security.xml',
        'views/label_template_views.xml',
        'views/label_print_wizard_views.xml',
        'views/label_print_log_views.xml',
        'views/label_pda_views.xml',
        'data/label_template_reprint.xml',
        'report/label_print_reports.xml',
        'security/ir.access.csv',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
    'assets': {
        'web.assets_backend': [
            'sn_wsd_label/static/src/**/*.js',
            'sn_wsd_label/static/src/**/*.scss',
            'sn_wsd_label/static/src/**/*.xml',
        ],
    },
}
