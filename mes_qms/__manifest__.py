# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Quality Management (QMS)',
    'version': '19.0.1.4.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Electronics QMS: GB/T 2828.1 AQL Sampling, Dynamic SIP, IQC/FAI/IPQC/FQC/OQC, Andon Lock & MRB NCR',
    'depends': ['mes_core', 'mes_eam', 'stock', 'mrp', 'purchase', 'sale_management'],
    'data': [
        'security/qms_security.xml',
        'security/ir.model.access.csv',
        'security/mes_qms_rules.xml',
        'data/qms_sequence_data.xml',
        'data/qms_aql_data.xml',
        'data/qms_check_item_data.xml',
        'views/qms_aql_views.xml',
        'views/qms_spec_views.xml',
        'views/qms_inspection_views.xml',
        'views/qms_ncr_views.xml',
        'views/qms_andon_views.xml',
        'views/qms_config_inherit_views.xml',
        'views/qms_menus.xml',
        'report/qms_inspection_reports.xml',
    ],
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
