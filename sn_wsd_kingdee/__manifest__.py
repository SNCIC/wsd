{
    "name": "SN WSD Kingdee Cloud Galaxy Integration",
    "version": "19.0.10.133",
    "category": "Tools",
    "summary": "Synchronize Odoo with Kingdee Cloud Galaxy (K/3 Cloud) through the WebAPI Python SDK",
    "author": "SNCIC",
    "website": "https://www.ylhctec.com",
    "license": "LGPL-3",
    # ``uom`` comes with ``product``; ``hr`` is needed by the department, employee and
    # job master data; ``stock`` by the warehouses and the batch master file.
    # ``purchase``, ``sale`` and ``mrp`` own the documents pushed to the account; they
    # are installed by the modules that extend them, so depending on them here adds
    # no module to the database.
    # ``account`` is depended on explicitly because the customer import resolves the
    # receivable condition through ``account.payment.term`` (see
    # models/account_payment_term.py); it is already installed by ``sale``/``purchase``.
    # ``mes_core`` owns the manufacturing master data this integration mirrors: the
    # routes of the account land on ``mes.route`` (nodes as ``mes.route.node`` with
    # their piece unit price on ``piece_unit_price``), the operations on
    # ``mes.operation.template`` and the manufacturing orders are the native
    # ``mrp.production`` the MES core already runs on.
    # ``purchase_request`` owns the purchase requests pushed to ``PUR_Requisition``;
    # ``sn_wsd_purchase`` extends its lines with the approved quantity. A Kingdee
    # purchase order is always converted from a synchronized requisition.
    "depends": ["base", "web", "product", "hr", "stock", "purchase", "purchase_request",
                "sn_wsd_purchase", "sale", "mrp", "account", "mes_core",
                "sn_wsd_base", "sn_wsd_partner", "sn_wsd_notice", "sn_wsd_stock",
                "sn_wsd_iqc", "sn_wsd_bom", "sn_wsd_contract", "sn_wsd_toll",
                "sn_wsd_prn"],
    # The Kingdee WebAPI SDK is delivered as a local wheel (it is not published
    # on PyPI). It is imported lazily by models/kingdee_client.py so this module
    # remains installable and configurable before the wheel is deployed.
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "security/kingdee_security.xml",
        "data/server_actions.xml",
        "data/ir_cron.xml",
        "data/kingdee_sync_targets.xml",
        "data/kingdee_bill_maps.xml",
        "data/kingdee_number_rules.xml",
        "data/purchase_price_sequence.xml",
        "data/expense_payable_sequence.xml",
        "views/res_config_settings_views.xml",
        "views/res_users_views.xml",
        "views/kingdee_sync_log_views.xml",
        "views/product_views.xml",
        "views/kingdee_picker_views.xml",
        "views/mrp_bom_views.xml",
        "views/stock_picking_type_views.xml",
        "views/sn_mrp_workshop_views.xml",
        "views/account_payment_term_views.xml",
        "views/expense_payable_views.xml",
        "views/res_partner_views.xml",
        "views/kingdee_basedata_views.xml",
        "views/kingdee_process_views.xml",
        "views/kingdee_sync_target_views.xml",
        "views/kingdee_option_views.xml",
        "views/kingdee_account_views.xml",
        "views/kingdee_user_map_views.xml",
        "views/kingdee_bill_map_views.xml",
        "views/kingdee_number_rule_views.xml",
        "views/kingdee_bill_document_views.xml",
        "views/qms_inspection_views.xml",
        "views/sn_delivery_notice_views.xml",
        "views/kingdee_push_daily_views.xml",
        "views/kingdee_inventory_compare_views.xml",
        "views/purchase_price_views.xml",
        "views/purchase_order_change_views.xml",
        "views/menu.xml",
    ],
    "installable": True,
    "application": True,
}
