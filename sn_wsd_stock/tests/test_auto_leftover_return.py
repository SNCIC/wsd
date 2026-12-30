from odoo import Command, fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestAutoLeftoverReturn(TransactionCase):
    """Automatic leftover PRT return creation and MTO Pre-Production isolation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        cls.return_type = cls.warehouse._ensure_production_return_type()

        # Configure WH/Pre-Production -> Production rule as pure MTO.
        cls.pbm_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.pbm_rule.procure_method = 'make_to_order'

        # Create line-side child locations under WH/Stock (e.g. WH/Stock/SMT-LINE).
        cls.smt_line_loc = cls.env['stock.location'].create({
            'name': 'SMT-LINE',
            'location_id': cls.warehouse.lot_stock_id.id,
            'usage': 'internal',
            'company_id': cls.warehouse.company_id.id,
            'sn_line_side': True,
        })
        cls.inj_line_loc = cls.env['stock.location'].create({
            'name': 'INJ-LINE',
            'location_id': cls.warehouse.lot_stock_id.id,
            'usage': 'internal',
            'company_id': cls.warehouse.company_id.id,
            'sn_line_side': True,
        })

        # Work center hierarchy: workshop -> line -> station.
        cls.wc_workshop = cls.env['mrp.workcenter'].create({
            'name': 'SMT Workshop Test',
            'wc_type': 'workshop',
            'return_location_id': cls.smt_line_loc.id,
        })
        cls.wc_line = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line 1 Test',
            'wc_type': 'line',
            'parent_id': cls.wc_workshop.id,
        })
        cls.wc_station = cls.env['mrp.workcenter'].create({
            'name': 'SMT Station 1 Test',
            'wc_type': 'station',
            'station_code': 'AUTO-RET-ST1',
            'parent_id': cls.wc_line.id,
        })

        cls.component = cls.env['product.product'].create({
            'name': 'Leftover Return Component A',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.finished = cls.env['product.product'].create({
            'name': 'Leftover Return Finished P',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })
        cls.lot = cls.env['stock.lot'].create({
            'name': 'LOT-AUTO-RET-001',
            'product_id': cls.component.id,
            'company_id': cls.warehouse.company_id.id,
        })
        cls.employee = cls.env.user.employee_id or cls.env['hr.employee'].search([
            ('user_id', '=', cls.env.user.id),
            ('company_id', '=', cls.warehouse.company_id.id),
        ], limit=1) or cls.env['hr.employee'].create({
            'name': 'Auto Return Operator',
            'user_id': cls.env.user.id,
            'company_id': cls.warehouse.company_id.id,
        })

    def _create_confirmed_mo(self, qty=500.0, mes_route=False):
        vals = {
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': qty,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now(),
        }
        if mes_route:
            vals['mes_route_id'] = mes_route.id
        mo = self.env['mrp.production'].create(vals)
        mo.action_confirm()
        return mo

    def test_01_workcenter_return_location_inheritance(self):
        self.assertEqual(self.wc_station._sn_get_return_location(), self.smt_line_loc)
        self.wc_line.return_location_id = self.inj_line_loc
        self.assertEqual(self.wc_station._sn_get_return_location(), self.inj_line_loc)
        self.wc_line.return_location_id = False

    def test_02_default_return_dest_priority(self):
        mo = self._create_confirmed_mo(100.0)
        # Priority 1: work center hierarchy
        self.assertEqual(
            mo._sn_default_return_dest_location(
                workcenter=self.wc_station,
                issue_src_location=self.inj_line_loc,
            ),
            self.smt_line_loc,
        )
        # Priority 2: original issue sub-location under WH/Stock
        empty_wc = self.env['mrp.workcenter'].create({
            'name': 'Unconfigured WC',
            'wc_type': 'station',
            'station_code': 'AUTO-RET-EMPTY',
        })
        self.assertEqual(
            mo._sn_default_return_dest_location(
                workcenter=empty_wc,
                issue_src_location=self.inj_line_loc,
            ),
            self.inj_line_loc,
        )
        # Priority 3: WH/Stock fallback
        self.assertEqual(
            mo._sn_default_return_dest_location(workcenter=empty_wc),
            self.warehouse.lot_stock_id,
        )

    def test_03_mto_ignores_pre_production_leftover_stock(self):
        # Put 500 pcs leftover directly inside WH/Pre-Production.
        self.env['stock.quant']._update_available_quantity(
            self.component,
            self.warehouse.pbm_loc_id,
            500.0,
            lot_id=self.lot,
        )
        self.env['stock.quant']._update_available_quantity(
            self.component,
            self.smt_line_loc,
            500.0,
            lot_id=self.lot,
        )
        mo2 = self._create_confirmed_mo(500.0)
        # Simulate a stray reservation on the raw move before clicking Pick Components.
        mo2.move_raw_ids._update_reserved_quantity(
            200.0, self.warehouse.pbm_loc_id, lot_id=self.lot, strict=False,
        )
        mo2.action_pick_components()
        pickings = mo2.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
            and p.state not in ('done', 'cancel')
        )
        self.assertEqual(len(pickings), 1)
        self.assertEqual(
            pickings.move_ids.product_uom_qty,
            500.0,
            'MTO Pick Components must request the full 500 and never deduct Pre-Production stock.',
        )

    def test_04_auto_create_leftover_prt_and_idempotency(self):
        # Stock 1000 of LOT-AUTO-RET-001 in WH/Stock/SMT-LINE.
        self.env['stock.quant']._update_available_quantity(
            self.component,
            self.smt_line_loc,
            1000.0,
            lot_id=self.lot,
        )
        mo1 = self._create_confirmed_mo(500.0)
        mo1.action_pick_components()
        issue = mo1.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
        )
        self.assertTrue(issue)
        # Over-issue full reel (1000) against 500 demand.
        issue.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'picking_id': issue.id,
            'move_id': issue.move_ids[0].id,
            'product_id': self.component.id,
            'product_uom_id': self.component.uom_id.id,
            'location_id': self.smt_line_loc.id,
            'location_dest_id': self.warehouse.pbm_loc_id.id,
            'lot_id': self.lot.id,
            'quantity': 1000.0,
            'picked': True,
            'company_id': self.warehouse.company_id.id,
        })
        issue.button_validate()

        # Consume 500 and complete MO1.
        raw_move = mo1.move_raw_ids[0]
        raw_move.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'move_id': raw_move.id,
            'product_id': self.component.id,
            'product_uom_id': self.component.uom_id.id,
            'location_id': self.warehouse.pbm_loc_id.id,
            'location_dest_id': raw_move.location_dest_id.id,
            'lot_id': self.lot.id,
            'quantity': 500.0,
            'picked': True,
            'company_id': self.warehouse.company_id.id,
        })
        mo1.qty_producing = 500.0
        mo1.with_context(skip_backorder=True, skip_consumption=True).button_mark_done()
        self.assertEqual(mo1.state, 'done')

        # Auto-create draft/ready PRT picking using work center location.
        returns = mo1._mes_create_leftover_return_pickings()
        self.assertEqual(len(returns), 1)
        ret = returns[0]
        self.assertTrue(ret.sn_production_return)
        self.assertEqual(ret.sn_return_production_id, mo1)
        self.assertEqual(ret.location_id, self.warehouse.pbm_loc_id)
        self.assertEqual(ret.location_dest_id, self.smt_line_loc)
        self.assertEqual(ret.sn_return_employee_id, self.employee)
        self.assertEqual(ret.move_ids.origin_returned_move_id, issue.move_ids[0])
        self.assertEqual(ret.move_ids.product_uom_qty, 500.0)
        self.assertEqual(ret.move_line_ids.lot_id, self.lot)
        self.assertEqual(ret.state, 'assigned')

        # Idempotent: second call creates no duplicate.
        self.assertFalse(mo1._mes_create_leftover_return_pickings())

        # Validating returns 500 back to WH/Stock/SMT-LINE under the same unique lot.
        ret.move_ids.picked = True
        ret.button_validate()
        self.assertEqual(ret.state, 'done')
        smt_qty = self.env['stock.quant']._get_available_quantity(
            self.component, self.smt_line_loc, lot_id=self.lot,
        )
        self.assertEqual(smt_qty, 500.0)

    def _make_batch_route(self, code):
        route = self.env['mes.route'].create({
            'name': f'Auto Return Route {code}',
            'code': code,
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        tpl = self.env['mes.operation.template'].create({
            'code': f'{code}-END',
            'name': 'Final',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([self.wc_station.id])],
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'template_id': tpl.id,
            'code': f'{code}-END',
            'name': 'Final',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        activate_routes(route)
        return route, node

    def test_05_workcenter_location_overrides_issue_sublocation(self):
        # Issue 1000 from INJ-LINE, report on SMT station -> defaults to SMT-LINE.
        self.env['stock.quant']._update_available_quantity(
            self.component,
            self.inj_line_loc,
            1000.0,
            lot_id=self.lot,
        )
        route, node = self._make_batch_route('RT-AUTO-RET-5')
        mo = self._create_confirmed_mo(500.0, mes_route=route)
        mo.action_pick_components()
        issue = mo.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
        )
        issue.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'picking_id': issue.id,
            'move_id': issue.move_ids[0].id,
            'product_id': self.component.id,
            'product_uom_id': self.component.uom_id.id,
            'location_id': self.inj_line_loc.id,
            'location_dest_id': self.warehouse.pbm_loc_id.id,
            'lot_id': self.lot.id,
            'quantity': 1000.0,
            'picked': True,
            'company_id': self.warehouse.company_id.id,
        })
        issue.button_validate()

        raw_move = mo.move_raw_ids[0]
        raw_move.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'move_id': raw_move.id,
            'product_id': self.component.id,
            'product_uom_id': self.component.uom_id.id,
            'location_id': self.warehouse.pbm_loc_id.id,
            'location_dest_id': raw_move.location_dest_id.id,
            'lot_id': self.lot.id,
            'quantity': 500.0,
            'picked': True,
            'company_id': self.warehouse.company_id.id,
        })
        mo.qty_producing = 500.0
        mo.with_context(skip_backorder=True, skip_consumption=True).button_mark_done()

        report = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node.id,
            'workcenter_id': self.wc_station.id,
            'qty_good': 500.0,
        })
        returns = mo._mes_create_leftover_return_pickings(reports=report)
        self.assertEqual(len(returns), 1)
        self.assertEqual(returns.location_dest_id, self.smt_line_loc)

    def test_06_batch_report_opens_receipt_and_return_together(self):
        # End-to-end: issue 1000 from INJ-LINE, report 500 on SMT station ->
        # action opens [FG Receipt, PRT Return(500, LOT, SMT-LINE)].
        self.env['stock.quant']._update_available_quantity(
            self.component,
            self.inj_line_loc,
            1000.0,
            lot_id=self.lot,
        )
        route, node = self._make_batch_route('RT-AUTO-RET-6')
        mo = self._create_confirmed_mo(500.0, mes_route=route)
        mo.action_pick_components()
        issue = mo.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
        )
        issue.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'picking_id': issue.id,
            'move_id': issue.move_ids[0].id,
            'product_id': self.component.id,
            'product_uom_id': self.component.uom_id.id,
            'location_id': self.inj_line_loc.id,
            'location_dest_id': self.warehouse.pbm_loc_id.id,
            'lot_id': self.lot.id,
            'quantity': 1000.0,
            'picked': True,
            'company_id': self.warehouse.company_id.id,
        })
        issue.button_validate()

        report = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node.id,
            'workcenter_id': self.wc_station.id,
            'qty_good': 500.0,
        })
        action = report.with_context(mes_auto_receipt=True).action_confirm()
        self.assertEqual(mo.state, 'done')
        self.assertEqual(action.get('res_model'), 'stock.picking')
        self.assertEqual(action.get('view_mode'), 'list,form')
        self.assertEqual(action.get('name'), 'Finished Goods Receipts & Returns')

        opened = self.env['stock.picking'].search(action['domain'])
        self.assertEqual(len(opened), 2)
        receipts = opened.filtered(lambda p: not p.sn_production_return)
        returns = opened.filtered('sn_production_return')
        self.assertEqual(len(receipts), 1)
        self.assertEqual(len(returns), 1)
        self.assertEqual(returns.location_id, self.warehouse.pbm_loc_id)
        self.assertEqual(returns.location_dest_id, self.smt_line_loc)
        self.assertEqual(returns.move_ids.product_uom_qty, 500.0)
        self.assertEqual(returns.move_line_ids.lot_id, self.lot)
        self.assertEqual(returns.move_ids.origin_returned_move_id, issue.move_ids[0])
        self.assertEqual(returns.state, 'assigned')
