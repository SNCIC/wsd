# -*- coding: utf-8 -*-
{
    'name': 'MRP Production Partial Split',
    'version': '19.0.1.0.0',
    'summary': 'Allow splitting a manufacturing order partially and keep the remaining '
               'quantity as a backorder MO',
    'description': 'Extends the standard "Split" wizard on manufacturing orders so the '
                   'total of the split details no longer has to equal the quantity to '
                   'produce. When the total is smaller, the remaining quantity is '
                   'automatically kept on a new backorder MO (e.g. split 20000 out of '
                   '100000, then split 15000 out of the 80000 backorder the next day).',
    'depends': ['mrp'],
    'data': [
        'wizard/mrp_production_split_views.xml',
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
    'license': 'LGPL-3',
}
