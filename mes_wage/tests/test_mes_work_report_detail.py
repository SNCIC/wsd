# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime
from uuid import uuid4

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesWorkReportDetail(TransactionCase):
    """Kingdee-style flat work report detail: one row per operator line, all
    report states included, workshop / process / order columns joined in."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WRDT' + uuid4().hex[:6].upper()
        cls.emp1 = cls.env['hr.employee'].create({'name': 'Detail Op One'})
        cls.emp2 = cls.env['hr.employee'].create({'name': 'Detail Op Two'})
        # the workshop of a report is the operation type of its MO
        cls.workshop = cls.env['stock.picking.type'].create({
            'name': 'Detail Workshop',
            'code': 'internal',
            'sequence_code': cls.uniq,
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Detail Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST',
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Detail Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Detail Route',
            'code': f'RT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product.id])],
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'OP-WRDT',
            'name': 'Detail Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc.id])],
        })
        cls.route.action_activate()
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 100.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'picking_type_id': cls.workshop.id,
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()

    def _flush(self):
        """SQL-view searches read the database directly: flush the pending
        ORM writes of the source tables first (real requests flush anyway)."""
        self.env['mes.work.report'].flush_model()
        self.env['mes.work.report.line'].flush_model()

    def _report(self, qty_good=10.0, state='confirmed', lines=1):
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': qty_good,
            'start_time': datetime(2026, 12, 4, 9, 0, 0),
            'end_time': datetime(2026, 12, 4, 17, 0, 0),
        })
        employees = [self.emp1, self.emp2][:lines]
        rep.line_ids = [fields.Command.create({
            'employee_id': emp.id,
            'weight': 100.0 / len(employees),
            'piece_qty': qty_good / len(employees),
            'piece_unit_price': 0.40,
        }) for emp in employees]
        if state in ('confirmed', 'cancelled'):
            rep.action_confirm()
        if state == 'cancelled':
            rep.action_cancel()
        return rep

    def test_01_all_states_included(self):
        """Draft and cancelled reports stay in the flat detail (unlike the
        wage report): the view browses documents, not payroll."""
        self._report(qty_good=10.0, state='confirmed')
        self._report(qty_good=5.0, state='draft')
        self._report(qty_good=7.0, state='cancelled')
        self._flush()
        states = set(self.env['mes.work.report.detail'].search([
            ('report_id.mo_id', '=', self.mo.id),
        ]).mapped('state'))
        self.assertEqual(states, {'draft', 'confirmed', 'cancelled'})

    def test_02_one_row_per_operator(self):
        """A two-operator report flattens to two rows, one per employee."""
        rep = self._report(qty_good=10.0, lines=2)
        self._flush()
        rows = self.env['mes.work.report.detail'].search([
            ('report_id', '=', rep.id)])
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            set(rows.mapped('employee_id').ids),
            {self.emp1.id, self.emp2.id},
        )
        # report-level qty repeats on every operator row, line qty adds up
        self.assertTrue(all(r.qty_good == 10.0 for r in rows))
        self.assertAlmostEqual(sum(rows.mapped('piece_qty')), 10.0, places=4)

    def test_03_kingdee_columns_joined(self):
        """Workshop (MO operation type), process number, order and unit columns."""
        rep = self._report()
        self.assertEqual(rep.workshop_id, self.workshop)
        self._flush()
        row = self.env['mes.work.report.detail'].search([
            ('report_id', '=', rep.id)])
        self.assertEqual(len(row), 1)
        self.assertEqual(row.name, rep.name)
        self.assertEqual(row.workshop_id, self.workshop)
        self.assertEqual(row.workshop_name, self.workshop.name)
        self.assertEqual(row.workcenter_id, self.wc)
        self.assertEqual(row.node_sequence, 10)
        self.assertEqual(row.mo_id, self.mo)
        self.assertEqual(row.company_id, rep.company_id)
        self.assertEqual(row.product_uom_id, self.product.uom_id)
        self.assertEqual(row.piece_unit_price, 0.40)
