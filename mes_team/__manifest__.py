# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Production Teams',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Production crews: on-duty tagging, member weights and work report allocation',
    'depends': ['mes_core'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_team_rules.xml',
        'views/mes_team_views.xml',
        'views/mrp_workcenter_views.xml',
        'views/mes_work_report_views.xml',
        'views/mes_menus.xml',
    ],
    'post_init_hook': 'post_init',
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
