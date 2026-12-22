# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Wage',
    'version': '19.0.1.1.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Piece-Rate Wage Domain: Wage Detail SQL Report, Person-Level Wage Adjustments & Post-Confirmation Wage Correction Wizard',
    'depends': ['mes_core', 'mes_team'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_wage_rules.xml',
        'data/mes_sequence_data.xml',
        'wizard/mes_work_report_wage_fix_wizard_views.xml',
        'views/mes_wage_report_views.xml',
        'views/mes_work_report_detail_views.xml',
        'views/mes_wage_adjustment_views.xml',
        'views/mes_work_report_views.xml',
        'views/mes_menus.xml',
    ],
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
