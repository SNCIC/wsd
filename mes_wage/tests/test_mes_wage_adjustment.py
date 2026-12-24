# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import date, timedelta

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesWageAdjustment(TransactionCase):
    """Person-level wage adjustment: signed lines summing to zero, current
    month only, and confirmed adjustments feeding the wage report."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.emp_a = cls.env['hr.employee'].create({'name': 'Adjust Overpaid'})
        cls.emp_b = cls.env['hr.employee'].create({'name': 'Adjust Receiver B'})
        cls.emp_c = cls.env['hr.employee'].create({'name': 'Adjust Receiver C'})
        cls.emp_d = cls.env['hr.employee'].create({'name': 'Adjust Receiver D'})

    def _adjustment(self, lines, date_value=None, adjustment_type=None):
        values = {
            'date': date_value or date.today(),
            'line_ids': [Command.create(vals) for vals in lines],
        }
        if adjustment_type:
            values['adjustment_type'] = adjustment_type
        return self.env['mes.wage.adjustment'].create(values)

    def _flush(self):
        self.env['mes.wage.adjustment'].flush_model()
        self.env['mes.wage.adjustment.line'].flush_model()

    def test_01_sum_must_be_zero(self):
        adj = self._adjustment([
            {'employee_id': self.emp_a.id, 'amount': -20.0},
            {'employee_id': self.emp_b.id, 'amount': 10.0},
            {'employee_id': self.emp_c.id, 'amount': 5.0},
        ])  # total = -5
        self.assertAlmostEqual(adj.total_amount, -5.0, places=4)
        with self.assertRaisesRegex(ValidationError, 'must add up to zero'):
            adj.action_confirm()
        # fix the last line -> confirm works
        adj.line_ids[2].amount = 10.0
        adj.action_confirm()
        self.assertEqual(adj.state, 'confirmed')

    def test_02_cross_month_date_rejected(self):
        today = date.today()
        first_of_last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        with self.assertRaisesRegex(ValidationError, 'current month'):
            self.env['mes.wage.adjustment'].create({
                'date': first_of_last_month,
            })
        # same month, any day is fine
        adj = self.env['mes.wage.adjustment'].create({'date': today})
        self.assertTrue(adj.name.startswith('ADJ-'))

    def test_03_quick_fill_redistribution(self):
        """Quick fill claws back the excess and splits it equally, with the
        last line absorbing the rounding cent (total exactly zero)."""
        adj = self.env['mes.wage.adjustment'].create({})
        adj.write({
            'quick_employee_id': self.emp_a.id,
            'quick_amount': 20.0,
            'quick_target_ids': [Command.set([self.emp_b.id, self.emp_c.id, self.emp_d.id])],
        })
        adj.action_quick_fill()
        lines = adj.line_ids
        self.assertEqual(len(lines), 4)
        self.assertAlmostEqual(lines[0].amount, -20.0, places=4)
        self.assertEqual(lines[0].employee_id, self.emp_a)
        # equal shares, the last line carries the rounding cent (6.67/6.67/6.66)
        self.assertAlmostEqual(lines[1].amount, 6.67, places=2)
        self.assertAlmostEqual(lines[2].amount, 6.67, places=2)
        self.assertAlmostEqual(lines[3].amount, 6.66, places=2)
        self.assertAlmostEqual(adj.total_amount, 0.0, places=4)
        adj.action_confirm()
        self.assertEqual(adj.state, 'confirmed')

    def test_04_quick_fill_requires_targets(self):
        adj = self.env['mes.wage.adjustment'].create({})
        adj.write({
            'quick_employee_id': self.emp_a.id,
            'quick_amount': 10.0,
        })
        with self.assertRaisesRegex(UserError, 'at least one employee'):
            adj.action_quick_fill()

    def test_05_confirmed_adjustment_feeds_wage_report(self):
        """Confirmed adjustment lines appear in the wage report with the
        'adjustment' type; draft and cancelled ones do not."""
        adj = self._adjustment([
            {'employee_id': self.emp_a.id, 'amount': -20.0},
            {'employee_id': self.emp_b.id, 'amount': 20.0},
        ])
        self._flush()
        rows = self.env['mes.wage.report'].search([
            ('report_name', '=', adj.name)])
        self.assertEqual(len(rows), 0)  # draft: not in the report yet

        adj.action_confirm()
        self._flush()
        rows = self.env['mes.wage.report'].search([
            ('report_name', '=', adj.name)])
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows.mapped('report_type')), {'adjustment'})
        self.assertEqual(set(rows.mapped('piece_amount')), {-20.0, 20.0})
        self.assertFalse(any(rows.mapped('report_id')))
        by_emp = {r.employee_id: r for r in rows}
        self.assertAlmostEqual(by_emp[self.emp_a].piece_amount, -20.0, places=4)
        self.assertAlmostEqual(by_emp[self.emp_b].piece_amount, 20.0, places=4)

        # cancelled adjustments drop out of the report
        adj.action_reset_draft()
        adj.action_cancel()
        self._flush()
        self.assertEqual(self.env['mes.wage.report'].search_count([
            ('report_name', '=', adj.name)]), 0)

    def test_06_quick_fill_increase(self):
        """Increase quick fill adds one positive line per selected person."""
        adj = self.env['mes.wage.adjustment'].create({})
        adj.write({
            'adjustment_type': 'increase',
            'quick_add_amount': 200.0,
            'quick_add_target_ids': [Command.set([self.emp_a.id, self.emp_b.id, self.emp_c.id])],
        })
        adj.action_quick_fill()
        lines = adj.line_ids
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            set(lines.mapped('employee_id')), {self.emp_a, self.emp_b, self.emp_c})
        for line in lines:
            self.assertAlmostEqual(line.amount, 200.0, places=4)
            self.assertEqual(line.note, 'Extra pay')
        self.assertAlmostEqual(adj.total_amount, 600.0, places=4)
        adj.action_confirm()
        self.assertEqual(adj.state, 'confirmed')

    def test_07_increase_adjustment_feeds_wage_report(self):
        """Confirmed increase lines appear in the wage report as positive
        piece amounts."""
        adj = self.env['mes.wage.adjustment'].create({
            'adjustment_type': 'increase',
            'line_ids': [Command.create({
                'employee_id': self.emp_b.id, 'amount': 200.0})],
        })
        adj.action_confirm()
        self._flush()
        rows = self.env['mes.wage.report'].search([
            ('report_name', '=', adj.name)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.report_type, 'adjustment')
        self.assertEqual(rows.employee_id, self.emp_b)
        self.assertAlmostEqual(rows.piece_amount, 200.0, places=4)

    def test_08_increase_rejects_negative_lines_and_nonpositive_total(self):
        adj = self._adjustment(
            [
                {'employee_id': self.emp_a.id, 'amount': 100.0},
                {'employee_id': self.emp_b.id, 'amount': -30.0},
            ],
            adjustment_type='increase')
        with self.assertRaisesRegex(ValidationError, 'cannot contain negative amounts'):
            adj.action_confirm()
        self.assertEqual(adj.state, 'draft')
        # all lines non-negative but the total is not positive -> still refused
        adj2 = self._adjustment(
            [{'employee_id': self.emp_a.id, 'amount': 0.0}],
            adjustment_type='increase')
        with self.assertRaisesRegex(ValidationError, 'positive total'):
            adj2.action_confirm()
        self.assertEqual(adj2.state, 'draft')
