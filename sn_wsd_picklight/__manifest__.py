{
    'name': 'WSD Pick to Light',
    'summary': 'Pick-to-light integration for smart shelves and warehouse devices',
    'description': """
This module integrates Odoo warehouse picking with smart shelf and pick-to-light
services. It records outbound commands, device callbacks, and sensor readings.
    """,
    'category': 'Inventory/Warehouse',
    'version': '19.0.1.4.0',
    'depends': ['stock', 'sn_wsd_barcode', 'mes_eam', 'sn_wsd_stock'],
    'data': [
        'data/sequence.xml',
        'security/security.xml',
        'security/company_rules.xml',
        'security/ir.model.access.csv',
        'views/picklight_views.xml',
        'views/stock_picking_type_views.xml',
        'views/stock_picking_views.xml',
        'views/stock_move_views.xml',
        'views/stock_quant_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': True,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
