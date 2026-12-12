# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Equipment & Metrology (EAM / TPM)',
    'version': '19.0.1.1.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Daily Check Interlock, Calendar & Counter PM, Breakdown OEE Downtime & Spare Parts, Calibration Expiry Lock',
    'depends': ['mes_core', 'maintenance', 'stock', 'mrp'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_eam_rules.xml',
        'data/eam_sequence_data.xml',
        'data/eam_cron_data.xml',
        'views/maintenance_equipment_views.xml',
        'views/eam_manufacturer_views.xml',
        'views/maintenance_request_views.xml',
        'views/eam_daily_check_views.xml',
        'views/eam_pm_plan_views.xml',
        'views/eam_calibration_views.xml',
        'views/eam_device_data_views.xml',
        'views/mes_downtime_log_views.xml',
        'views/eam_menus.xml',
    ],
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
