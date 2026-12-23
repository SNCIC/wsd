{
    'name': 'SN WSD List Column Layout',
    'version': '19.0.1.0.0',
    'summary': 'Server-side list view column layout: order, optional columns and widths, '
               'shared like ir.filters (empty users = everyone)',
    'category': 'Hidden',
    'depends': ['web'],
    'data': [
        'security/ir.model.access.csv',
        'security/list_column_layout_security.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_list_layout/static/src/scss/list_layout.scss',
            'sn_wsd_list_layout/static/src/js/layout_store.js',
            'sn_wsd_list_layout/static/src/js/list_renderer_layout_patch.js',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
