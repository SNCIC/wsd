{
    'name': 'SN WSD Project Stock',
    'version': '19.0.1.1.0',
    'summary': 'Carry the issue department and employee of a project to its transfers',
    'category': 'Inventory/Inventory',
    'depends': ['project_stock', 'sn_wsd_stock', 'hr'],
    'data': [
        'views/project_project_views.xml',
        'views/stock_picking_views.xml',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
