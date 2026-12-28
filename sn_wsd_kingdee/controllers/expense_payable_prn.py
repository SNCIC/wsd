from odoo import http

from odoo.addons.sn_wsd_prn.controllers.base import SnPrnController

from ..report.expense_payable_prn import render_expense_payables


class ExpensePayablePrn(SnPrnController):

    @http.route('/sn_wsd_kingdee/expense_payable/prn',
                type='http', auth='user', methods=['GET'], csrf=False)
    def expense_payable_prn(self, payable_id=None, payable_ids=None, ids=None,
                            paper=None, **kwargs):
        """ESC/P attachment of the expense sheet, for the SNERP bridge."""
        payables = self._sn_prn_records(
            'sn.purchase.expense.payable', payable_ids or payable_id or ids)
        data = render_expense_payables(payables, paper)
        return self._sn_prn_response(
            data, self._sn_prn_filename('Expense-Payable', payables))
