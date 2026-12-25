from odoo import fields, models

# Item rows of the expense sheet: a band of the 135 mm form carries six expense
# lines, a longer bill continues on the next band.
SN_EXPENSE_PAYABLE_ROWS = 6


class SnPurchaseExpensePayable(models.Model):
    """Data of the dot-matrix expense sheet of the expense payable bill.

    The purchase staff hand the paper sheet to finance with the invoice: it is
    the form of the vendor bill expense invoice, read from the expense lines of
    the bill (expense item, tax included price, amount and the department the
    cost is charged to).
    """

    _name = 'sn.purchase.expense.payable'
    _inherit = ['sn.purchase.expense.payable', 'sn.prn.mixin']

    def _sn_get_expense_payable_prn_lines(self):
        """Rows of the item table: the expense lines of the bill."""
        self.ensure_one()
        rows = []
        for line in self.line_ids:
            rows.append({
                'code': line.cost_item_code or '',
                'name': line.cost_item_name or line.product_id.name or '',
                'uom': line.product_uom_id.name or '',
                'quantity': self._sn_prn_number(line.quantity),
                'unit_price': self._sn_prn_number(line.tax_price, 2),
                'tax_rate': (self._sn_prn_number(line.tax_rate)
                             if line.tax_rate else ''),
                'amount': self._sn_prn_number(line.amount_total, 2),
                'note': ' '.join((line.comment or '').split()),
                'department': line.cost_department_id.name or '',
            })
        return rows

    def _sn_get_expense_payable_prn_pages(self):
        """Split the expense lines into the bands of the continuous form."""
        self.ensure_one()
        rows = self._sn_get_expense_payable_prn_lines()
        start = range(0, max(len(rows), 1), SN_EXPENSE_PAYABLE_ROWS)
        return [rows[index:index + SN_EXPENSE_PAYABLE_ROWS] for index in start]

    def _sn_get_expense_payable_prn_totals(self):
        """Quantity and amount of the total row."""
        self.ensure_one()
        return {
            'quantity': self._sn_prn_number(sum(self.line_ids.mapped('quantity'))),
            'amount': self._sn_prn_number(self.amount_total, 2),
        }

    def action_print_expense_payable_prn(self):
        """Download the ESC/P stream of the expense sheet."""
        return self._sn_prn_action('/sn_wsd_kingdee/expense_payable/prn')
