# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'SN WSD Base',
    'version': '19.0.1.3.2',
    'summary': 'Hierarchical search panels and product image viewer',
    'category': 'Inventory/Inventory',
    'depends': ['product', 'stock', 'sale'],
    'data': [
        'views/hierarchical_list_views.xml',
        'views/product_action_views.xml',
        'views/product_image_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sn_wsd_base/static/src/js/quantity_field_defaults.js',
            'sn_wsd_base/static/src/js/date_year_always.js',
            'sn_wsd_base/static/src/js/res_partner_many2one_alias.js',
            'sn_wsd_base/static/src/js/image_field_remove_confirm.js',
            'sn_wsd_base/static/src/js/image_viewer/image_viewer_field.xml',
            'sn_wsd_base/static/src/js/image_viewer/image_viewer_dialog.xml',
            'sn_wsd_base/static/src/js/image_viewer/image_viewer_field.js',
            'sn_wsd_base/static/src/js/image_viewer/image_viewer_dialog.js',
            'sn_wsd_base/static/src/scss/image_viewer.scss',
        ],
    },
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
