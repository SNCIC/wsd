# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Subcontracting Management',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Electronics MES Subcontracting: Virtual Location Reel Ledger, Receipt IQC Gate, BOM Loss Backflush & Statements',
    'depends': ['mes_core', 'mes_qms', 'mrp_subcontracting', 'purchase', 'stock'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_subcontract_rules.xml',
        'data/subcon_sequence_data.xml',
        'views/subcon_reel_views.xml',
        'views/subcon_backflush_views.xml',
        'views/subcon_statement_views.xml',
        'views/subcon_extensions_views.xml',
        'views/subcon_menus.xml',
    ],
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
