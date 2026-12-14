# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES ERP Partial Receipt & Lot Sync',
    'version': '19.0.1.0.0',
    'category': 'Manufacturing/MES',
    'summary': 'Single-MO partial ERP sync with 3-step store picking merge/split and dedicated lot sequence',
    'depends': ['mes_core'],
    'data': [
        'security/ir.model.access.csv',
        'data/mes_finished_lot_sequence.xml',
        'data/mes_production_batch_sequence.xml',
        'wizard/mes_manual_receipt_wizard_views.xml',
        'views/mrp_production_views.xml',
        'views/mes_package_views.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
