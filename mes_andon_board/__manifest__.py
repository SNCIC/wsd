# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': 'MES Andon, Shopfloor Board & IoT Edge API',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Manufacturing',
    'summary': 'Idempotent IoT Device REST API, Andon L1/L2/L3 Escalation & Webhooks (WeCom/DingTalk), and Real-Time OWL Shopfloor Board',
    'depends': ['mes_core', 'mes_qms', 'mrp', 'web'],
    'data': [
        'security/ir.model.access.csv',
        'security/mes_andon_board_rules.xml',
        'data/mes_andon_cron.xml',
        'views/mes_iot_device_views.xml',
        'views/mes_andon_rule_views.xml',
        'views/qms_andon_alert_views.xml',
        'views/mes_andon_board_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mes_andon_board/static/src/**/*',
        ],
    },
    'application': False,
    'author': 'Odoo MES',
    'license': 'LGPL-3',
}
