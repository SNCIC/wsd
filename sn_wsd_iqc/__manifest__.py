# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'SN WSD Incoming Quality Control (IQC)',
    'version': '19.0.1.0.5',
    'category': 'Quality/Quality',
    'summary': 'Incoming inspection on receipts: auto creation, sampling, '
               'sample ledger, incoming inspection record and request',
    'depends': [
        'mes_qms',
        'sn_wsd_stock',
        'sn_wsd_code_rule',
        'sn_wsd_prn',
        'stock',
        'mail',
    ],
    'post_init_hook': 'post_init_hook',
    'data': [
        'security/ir.model.access.csv',
        'data/iqc_sampling_data.xml',
        'report/iqc_record_reports.xml',
        'views/stock_picking_views.xml',
        'views/qms_inspection_views.xml',
        'views/qms_spec_views.xml',
        'views/iqc_sampling_views.xml',
        'views/res_config_settings_views.xml',
        'views/menu_views.xml',
        'wizard/iqc_measure_wizard_views.xml',
        'report/iqc_record_templates.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_iqc/static/src/sampling_matrix/sampling_matrix.js',
            'sn_wsd_iqc/static/src/sampling_matrix/sampling_matrix.xml',
            'sn_wsd_iqc/static/src/sampling_matrix/sampling_matrix.scss',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
