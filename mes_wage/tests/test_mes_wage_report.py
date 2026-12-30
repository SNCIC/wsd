# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime
from uuid import uuid4

from odoo import fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesWageReport(TransactionCase):
    """Piece-wage report scope: confirmed reports only (draft / cancelled
    excluded), joined dimensions, and wage corrections reflected live."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WRPT' + uuid4().hex[:6].upper()
        cls.emp = cls.env['hr.employee'].create({'name': 'Wage Report Op'})
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Wage Report Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST',
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Wage Report Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Wage Report Route',
            'code': f'RT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product.id])],
        })
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'OP-WRPT-{cls.uniq}',
            'name': 'Wage Report Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc.id])],
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl.id,
            'code': 'OP-WRPT',
            'name': 'Wage Report Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'piece_unit_price': 0.40,
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 100.0,
            'date_start': datetime(2026, 12, 1, 8, 0, 0),
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()

    def _flush(self):
        """SQL-view searches read the database directly: flush the pending
        ORM writes of the source tables first (real requests flush anyway)."""
        self.env['mes.work.report'].flush_model()
        self.env['mes.work.report.line'].flush_model()

    def _report(self, qty_good=10.0, state='confirmed', start=None):
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': qty_good,
            'start_time': start or datetime(2026, 12, 4, 9, 0, 0),
            'end_time': start or datetime(2026, 12, 4, 17, 0, 0),
        })
        rep.line_ids = [fields.Command.create({
            'employee_id': self.emp.id,
            'weight': 100.0,
            'piece_qty': qty_good,
            'piece_unit_price': 0.40,
            'work_hours': 8.0,
        })]
        if state == 'confirmed':
            rep.action_confirm()
        elif state == 'cancelled':
            rep.action_confirm()
            rep.action_cancel()
        return rep

    def test_01_confirmed_only_scope(self):
        """Confirmed reports are in, draft and cancelled ones are out."""
        self._report(qty_good=10.0, state='confirmed')
        self._report(qty_good=5.0, state='draft')
        self._report(qty_good=7.0, state='cancelled')
        self._flush()
        rows = self.env['mes.wage.report'].search([
            ('employee_id', '=', self.emp.id),
        ])
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0].piece_qty, 10.0, places=4)
        self.assertAlmostEqual(rows[0].piece_amount, 10.0 * 0.40, places=4)
        self.assertAlmostEqual(rows[0].work_hours, 8.0, places=4)

    def test_02_joined_dimensions_and_period(self):
        """The row carries the report's node / work center / MO / product and
        the start-time year / month."""
        rep = self._report()
        self._flush()
        row = self.env['mes.wage.report'].search([
            ('report_id', '=', rep.id)])
        self.assertEqual(len(row), 1)
        self.assertEqual(row.node_id, self.node)
        self.assertEqual(row.workcenter_id, self.wc)
        self.assertEqual(row.mo_id, self.mo)
        self.assertEqual(row.product_id, self.product)
        self.assertEqual(row.year, 2026)
        self.assertEqual(row.month, 12)

    def test_03_wage_correction_reflected(self):
        """Correcting a wage through the fix wizard shows up in the report
        without any extra step."""
        rep = self._report(qty_good=10.0)
        self._flush()
        row = self.env['mes.wage.report'].search([('report_id', '=', rep.id)])
        self.assertAlmostEqual(row.piece_amount, 4.0, places=4)

        wizard = self.env['mes.work.report.wage.fix.wizard'].create({
            'report_id': rep.id,
        })
        wizard.line_ids[0].piece_unit_price = 0.80
        wizard.action_apply()
        self._flush()

        row.invalidate_recordset()
        self.assertAlmostEqual(row.piece_unit_price, 0.80, places=4)
        self.assertAlmostEqual(row.piece_amount, 10.0 * 0.80, places=4)

    def test_04_synced_reports_stay_in_scope(self):
        """ERP-synced reports remain confirmed and keep counting."""
        rep = self._report(qty_good=3.0)
        rep.write({'synced_to_erp': True})
        self._flush()
        rows = self.env['mes.wage.report'].search([
            ('report_id', '=', rep.id)])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows.synced_to_erp)

    def test_05_period_wage_type_company_workshop(self):
        """Kingdee wage-summary dimensions: YYYYMM period, wage category,
        company and workshop (the MO operation type) for multi-company
        separation."""
        rep = self._report()
        self._flush()
        row = self.env['mes.wage.report'].search([('report_id', '=', rep.id)])
        self.assertEqual(row.period, '202612')
        self.assertEqual(row.wage_type, 'piece')
        self.assertEqual(row.company_id, rep.company_id)
        self.assertEqual(row.workshop_id, self.mo.picking_type_id)
        self.assertEqual(row.workshop_name, self.mo.picking_type_id.name)
