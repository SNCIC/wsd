# -*- coding: utf-8 -*-
"""Move the expense payable push to its own purchase document.

Version 19.0.10.42 attached the expense payable fields to vendor bills
(``account.move``). The purchase team now keeps it as a document of its own,
``sn.purchase.expense.payable`` (Purchase > Orders > Expense Payables), so the
document mapping row and the old account.move menu / views / action are moved
away here. The old account.move implementation is removed from the code in the
same release.
"""

from odoo import SUPERUSER_ID, api

LEGACY_XMLIDS = (
    "sn_wsd_kingdee.menu_sn_expense_payable",
    "sn_wsd_kingdee.action_sn_expense_payable",
    "sn_wsd_kingdee.view_sn_expense_payable_search",
    "sn_wsd_kingdee.view_sn_expense_payable_list",
    "sn_wsd_kingdee.view_move_form_kingdee_expense",
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    cr.execute("""
        UPDATE sn_wsd_kingdee_bill_map
           SET model_name = 'sn.purchase.expense.payable'
         WHERE kind = 'expense_payable'
           AND model_name = 'account.move'
    """)
    for xmlid in LEGACY_XMLIDS:
        record = env.ref(xmlid, raise_if_not_found=False)
        if record:
            record.unlink()
