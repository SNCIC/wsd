# -*- coding: utf-8 -*-
{
    'name': 'WSD FQC Verification Record Import',
    'version': '19.0.1.0.0',
    'category': 'Manufacturing/Quality',
    'summary': "Upload the meter verification record Excel onto an FQC inspection",
    'depends': ['mes_qms'],
    'data': [
        'views/qms_inspection_views.xml',
        'report/fqc_verification_report.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_fqc/static/src/css/sn_wsd_fqc.css',
        ],
    },
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
}
