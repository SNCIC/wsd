{
    'name': 'SN WSD Code Rule',
    'version': '19.0.1.2.0',
    'summary': 'Configurable document coding rules for the manufacturing domain',
    'category': 'Manufacturing/Manufacturing',
    'depends': ['stock', 'mrp', 'sn_wsd_field'],
    'data': [
        'views/code_rule_views.xml',
        'security/ir.access.csv',
    ],
    'installable': True,
    'application': False,
    'author': 'SNCIC',
    'license': 'LGPL-3',
}
