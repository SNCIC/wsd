# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Clear Pass Records',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Manager tool to wipe a unit\'s station execution traces (pass logs, test records, repair orders), unlock MO route nodes and re-test, with append-only audit log, back-office wizard and PDA app',
    'depends': ['mes_core'],
    'data': [
        'security/ir.model.access.csv',
        'wizard/mes_clear_pass_wizard_views.xml',
        'views/mes_clear_log_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_clear_log/static/src/**/*',
        ],
    },
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
