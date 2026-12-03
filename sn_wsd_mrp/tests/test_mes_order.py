from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesOrder(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.workshop = cls.env['sn.mrp.workshop'].create({'name': 'WS-T', 'code': 'WST'})
        cls.line = cls.env['sn.mrp.production.line'].create({
            'name': 'LA', 'code': 'LA', 'workshop_id': cls.workshop.id,
        })
        # BOM 车间独立于产线车间：多步仓库（pbm/pbm_sam）下 MO 源库位会跟随
        # BOM 车间的线边库，若与产线车间共用会让 MES 领料"源=目的地"。这里按
        # 仓库步数把 BOM 车间库位配置在预生产/后生产区域下，满足
        # _check_workshop_manufacturing_locations 的确认校验。
        cls.bom_workshop = cls.env['sn.mrp.workshop'].create({'name': 'WS-BOM', 'code': 'WSB'})
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        if cls.wh and cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.bom_workshop.component_location_id = cls.env['stock.location'].create({
                'name': 'BOM-WS-COMP', 'usage': 'internal',
                'location_id': cls.wh.pbm_loc_id.id,
            }).id
        if cls.wh and cls.wh.manufacture_steps == 'pbm_sam' and cls.wh.sam_loc_id:
            cls.bom_workshop.finished_product_location_id = cls.env['stock.location'].create({
                'name': 'BOM-WS-FP', 'usage': 'internal',
                'location_id': cls.wh.sam_loc_id.id,
            }).id
        # sn_wsd_skip_flow_versioning: the module's own escape hatch, so route
        # creation in tests does not depend on the flow-versioning feature
        cls.route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT', 'code': 'RT', 'x_workshop_id': cls.workshop.id,
        })
        # MES order creation resolves the common route through the product's
        # drawing number and materializes a private route from it: give the
        # test route two confirmed operations reachable via the legacy graph
        # (daily input and output must differ).
        Operation = cls.env['sn.wsd.operation']
        cls.op_in = Operation.create({'name': 'OP-IN', 'code': 'IN1'})
        cls.op_out = Operation.create({'name': 'OP-OUT', 'code': 'OUT1'})
        cls.route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_in.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_out.id, 'sequence': 20}),
            ],
            'x_daily_input_operation_id': cls.op_in.id,
            'x_daily_output_operation_id': cls.op_out.id,
            'x_workorder_input_operation_id': cls.op_in.id,
        })
        # 图号 <-> 路线 只通过绑定表关联（解析不再回退路线上的老字段）
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.route.id, 'x_drawing_no': 'DWG-MES-TEST',
        })
        # station-mode flags on the legacy lines so the materialized private
        # routes carry start/end semantics for the pass-station tests; the
        # edge makes the output operation unreachable until the input one is
        # completed/reported-full (OR-join reachability)
        route_ops = cls.route.route_operation_ids.sorted('sequence')
        route_ops[0].x_allow_entry = True
        route_ops[1].x_allow_exit = True
        route_ops[1].blocked_by_route_operation_ids = [(6, 0, route_ops[0].ids)]
        # Reel materials are distinguished by product category: components
        # that must move whole reels have to sit in this category.
        cls.reel_category = cls.env['product.category'].create({
            'name': 'REEL-TEST', 'x_is_reel_material': True,
        })

    def _make_mo(self, qty=10000):
        product = self.env['product.product'].create({
            'name': 'P-MES', 'uom_id': self.uom_unit.id, 'default_code': 'DWG-MES-TEST',
            'x_board_side': 'single',
        })
        return self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': qty, 'company_id': self.company.id,
        })

    def _make_order(self, mo, qty, line=None):
        return self.env['sn.wsd.mes.order'].create({
            'production_id': mo.id,
            'production_line_id': (line or self.line).id,
            'date_plan': fields.Date.today(),
            'planned_qty': qty,
        })

    def _set_line_side(self):
        line_side = self.env['stock.location'].create({'name': 'LINE-SIDE', 'usage': 'internal'})
        self.workshop.component_location_id = line_side.id
        return line_side

    def _gate_online(self, order):
        """上线硬闸脚手架（mes-picking-lifecycle R1）：占位领料单过闸，
        上线后取消，不污染后续对 picking_ids 的断言。"""
        from .pick_gate import give_pick
        picking = give_pick(self.env, order)
        order.action_online()
        picking.action_cancel()
        return order

    def test_online_replaces_occupying_order(self):
        """一产线一在线单：占用时 action_online 返回确认向导（指明占用者），
        向导确认后占用单自动下线、本单上线。"""
        from .pick_gate import give_pick
        mo_a = self._make_mo()
        order_a = self._make_order(mo_a, 4)
        self._gate_online(order_a)
        self.assertTrue(order_a.x_online_date)
        mo_b = self._make_mo()
        order_b = self._make_order(mo_b, 4)
        give_pick(self.env, order_b)
        action = order_b.action_online()
        self.assertEqual(action.get('res_model'), 'sn.wsd.mes.online.confirm')
        self.assertFalse(order_b.x_online_date, 'nothing happens before the confirm')
        wizard = self.env['sn.wsd.mes.online.confirm'].create({
            'mes_order_id': order_b.id,
            'occupying_ids': [(6, 0, order_a.ids)],
        })
        self.assertIn(order_a.name, wizard.message)
        wizard.action_confirm_replace()
        self.assertFalse(order_a.x_online_date, 'the occupying order is taken offline')
        self.assertTrue(order_b.x_online_date)
        self.assertEqual(order_a.state, 'in_progress',
                         'being replaced does not change the lifecycle state')
        self.assertIn('offline', self.env['sn.wsd.mes.order.log'].search([
            ('mes_order_id', '=', order_a.id)]).mapped('action'))

    def _stock_component(self, mo, qty=100):
        """Put component stock in the MO source location so pickings validate."""
        self.env['stock.quant'].create({
            'product_id': mo.bom_id.bom_line_ids.product_id.id,
            'location_id': mo.location_src_id.id,
            'quantity': qty,
        })

    # --- F2: under-schedule and full schedule, with sequential names ---
    def test_01_under_and_full_schedule(self):
        mo = self._make_mo(10000)
        o1 = self._make_order(mo, 3000)
        self.assertEqual(o1.name, '%s-1' % mo.name)
        self.assertEqual(mo.x_mes_schedule_state, 'partial')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 3000)
        self.assertAlmostEqual(mo.x_mes_unscheduled_qty, 7000)
        o2 = self._make_order(mo, 7000)
        self.assertEqual(o2.name, '%s-2' % mo.name)
        self.assertEqual(mo.x_mes_schedule_state, 'planned')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 10000)

    # --- F2 R1: cannot over-schedule ---
    def test_02_over_schedule_blocked(self):
        mo = self._make_mo(10000)
        self._make_order(mo, 3000)
        self._make_order(mo, 7000)
        with self.assertRaises(ValidationError):
            self._make_order(mo, 500)

    # --- F2 R3 / F1: revoking a released order drops MO scheduled qty ---
    def test_03_cancel_revokes(self):
        mo = self._make_mo(10000)
        o1 = self._make_order(mo, 3000)
        self._make_order(mo, 7000)
        self.assertEqual(mo.x_mes_schedule_state, 'planned')
        o1.action_cancel()
        self.assertEqual(o1.state, 'cancelled')
        self.assertEqual(mo.x_mes_schedule_state, 'partial')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 7000)

    # --- F3 R5: only Released orders can be cancelled ---
    def test_04_cancel_blocked_after_picked(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        order.state = 'picked'
        with self.assertRaises(ValidationError):
            order.action_cancel()

    # --- F2 R5: a released order's scheduling fields are frozen ---
    def test_05_released_immutable(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 1000)
        with self.assertRaises(ValidationError):
            order.write({'planned_qty': 500})

    # --- F1 AC1: a fresh MO is unplanned ---
    def test_06_unplanned_state(self):
        mo = self._make_mo(1000)
        self.assertEqual(mo.x_mes_schedule_state, 'unplanned')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0)

    # ===== scheduling wizard (架构设计 3.1): the single entry point =====

    def test_10_schedule_wizard(self):
        mo = self._make_mo(10000)
        wizard = self.env['sn.wsd.mes.schedule.wizard'].create({
            'production_id': mo.id,
            'production_line_id': self.line.id,
            'date_plan': fields.Date.today(),
            'qty': 3000,
        })
        self.assertAlmostEqual(wizard.x_side_remaining_qty, 10000)
        wizard.action_schedule()
        order = mo.x_mes_order_ids
        self.assertEqual(len(order), 1)
        self.assertEqual(order.planned_qty, 3000)
        self.assertEqual(order.name, '%s-1' % mo.name)
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 3000)

    def test_11_schedule_wizard_over_blocked(self):
        mo = self._make_mo(1000)
        wizard = self.env['sn.wsd.mes.schedule.wizard'].create({
            'production_id': mo.id,
            'production_line_id': self.line.id,
            'date_plan': fields.Date.today(),
            'qty': 1000,
        })
        wizard.action_schedule()
        wizard2 = self.env['sn.wsd.mes.schedule.wizard'].create({
            'production_id': mo.id,
            'production_line_id': self.line.id,
            'date_plan': fields.Date.today(),
            'qty': 1,
        })
        with self.assertRaises(ValidationError):
            wizard2.action_schedule()
        self.assertEqual(len(mo.x_mes_order_ids), 1)

    # --- PRD R6: quantities are whole units ---
    def test_12_fractional_qty_blocked(self):
        mo = self._make_mo(1000)
        with self.assertRaises(ValidationError):
            self._make_order(mo, 100.5)

    # --- disabled production lines cannot be scheduled ---
    def test_13_inactive_line_blocked(self):
        mo = self._make_mo(1000)
        line = self.env['sn.mrp.production.line'].create({
            'name': 'LB', 'code': 'LB', 'workshop_id': self.workshop.id, 'active': False,
        })
        with self.assertRaises(ValidationError):
            self._make_order(mo, 100, line=line)

    # ===== F5: material picking =====

    def _make_bom_mo(self, qty=10):
        """MO backed by a BOM with one component line (2 per finished unit)."""
        product = self.env['product.product'].create({
            'name': 'P-MES-BOM', 'uom_id': self.uom_unit.id, 'default_code': 'DWG-MES-TEST',
            'x_board_side': 'single',
        })
        component = self.env['product.product'].create({
            'name': 'COMP', 'uom_id': self.uom_unit.id, 'is_storable': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_uom_id': self.uom_unit.id,
            'product_qty': 1.0,
            'type': 'normal',
            'x_workshop_id': self.bom_workshop.id,
            'bom_line_ids': [(0, 0, {
                'product_id': component.id,
                'product_qty': 2.0,
                'product_uom_id': self.uom_unit.id,
            })],
        })
        return self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': qty, 'bom_id': bom.id,
            'company_id': self.company.id,
        })

    # --- F5 AC1: picking generated with prorated qty, BOM-line UoM, on the order ---
    def test_07_generate_material_picking(self):
        line_side = self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        order.action_generate_picking()
        picking = order.picking_ids
        self.assertTrue(picking, 'a material picking must be created')
        self.assertEqual(picking.location_dest_id, line_side, 'destination must be the line-side location')
        self.assertEqual(picking.location_id, mo.picking_type_id.warehouse_id.lot_stock_id,
                         'source must be the warehouse main stock (Route X)')
        self.assertEqual(picking.x_mes_order_id, order)
        self.assertAlmostEqual(picking.x_mes_order_qty, 4.0)
        self.assertEqual(picking.picking_type_id.name, 'Material Issue',
                         'requisitions must use the dedicated Material Issue type')
        moves = picking.move_ids
        self.assertEqual(len(moves), 1)
        # qty = bom_line.product_qty(2) * planned(4) / bom.product_qty(1) = 8
        self.assertEqual(moves.product_uom_qty, 8.0)
        self.assertEqual(moves.product_uom, self.uom_unit, 'move UoM must be the BOM-line UoM')

    # --- F5 AC2: validating all pickings moves the MES order to picked ---
    def test_09_picking_done_transitions_to_picked(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking()
        picking = order.picking_ids
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(order.state, 'picked')
        self.assertAlmostEqual(order.picked_qty, 4.0)
        with self.assertRaises(ValidationError):
            order.action_cancel()

    # --- 架构设计 3.2: material already issued forbids cancellation ---
    def test_14_cancel_blocked_when_material_issued(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        picking = order.picking_ids
        picking.move_ids.picked = True
        picking.button_validate()
        # only half the units are picked -> the order is still released
        self.assertEqual(picking.state, 'done')
        self.assertEqual(order.state, 'released')
        self.assertAlmostEqual(order.picked_qty, 2.0)
        with self.assertRaises(ValidationError):
            order.action_cancel()

    # --- 架构设计 3.2: not-yet-issued pickings are cancelled with the order ---
    def test_15_cancel_cancels_open_pickings(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        order.action_generate_picking()
        self.assertIn(order.picking_ids.state, ('confirmed', 'waiting', 'assigned'))
        order.action_cancel()
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(order.picking_ids.state, 'cancel')

    # --- 架构设计 3.3: batches accumulate in finished units ---
    def test_16_partial_pick_batches(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        # first batch: 2 units -> 2 * 2 components
        order.action_generate_picking(qty_this=2)
        p1 = order.picking_ids
        self.assertAlmostEqual(p1.x_mes_order_qty, 2.0)
        self.assertAlmostEqual(p1.move_ids.product_uom_qty, 4.0)
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertEqual(order.state, 'released')  # picked_qty(2) < planned(4)
        self.assertAlmostEqual(order.picked_qty, 2.0)
        # second batch: the remaining 2 units
        order.action_generate_picking(qty_this=2)
        p2 = (order.picking_ids - p1)
        self.assertAlmostEqual(p2.x_mes_order_qty, 2.0)
        self.assertAlmostEqual(p2.move_ids.product_uom_qty, 4.0)
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertEqual(order.state, 'picked')
        self.assertAlmostEqual(order.picked_qty, 4.0)

    # --- F5 R2: batches may not exceed the order scope ---
    def test_17_over_pick_blocked(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        with self.assertRaises(UserError):
            order.action_generate_picking(qty_this=5)

    # --- F5 R1 / D8: pre-issue materials are excluded from pickings ---
    def test_18_advance_issue_excluded(self):
        self._set_line_side()
        product = self.env['product.product'].create({'name': 'P-ADV', 'uom_id': self.uom_unit.id, 'default_code': 'DWG-MES-TEST', 'x_board_side': 'single'})
        comp_a = self.env['product.product'].create({'name': 'COMP-A', 'uom_id': self.uom_unit.id})
        comp_b = self.env['product.product'].create({'name': 'COMP-B', 'uom_id': self.uom_unit.id})
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_uom_id': self.uom_unit.id,
            'product_qty': 1.0,
            'type': 'normal',
            'x_workshop_id': self.bom_workshop.id,
            'bom_line_ids': [
                (0, 0, {
                    'product_id': comp_a.id, 'product_qty': 2.0,
                    'product_uom_id': self.uom_unit.id, 'x_advance_issue': True,
                }),
                (0, 0, {
                    'product_id': comp_b.id, 'product_qty': 3.0,
                    'product_uom_id': self.uom_unit.id,
                }),
            ],
        })
        mo = self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': 10, 'bom_id': bom.id,
            'company_id': self.company.id,
        })
        order = self._make_order(mo, 4)
        order.action_generate_picking()
        moves = order.picking_ids.move_ids
        self.assertEqual(moves.mapped('product_id'), comp_b, 'only the non-pre-issue component moves')
        self.assertAlmostEqual(moves.product_uom_qty, 12.0)  # 3 * 4 units

    # ===== F4: replenishment suggestions (架构设计 3.4) =====

    def test_19_replenishment_requires_bom(self):
        mo = self._make_mo(10)
        with self.assertRaises(UserError):
            mo.action_generate_replenishment()

    def test_20_replenishment_creates_rfq_for_shortfall(self):
        mo = self._make_bom_mo(qty=10)  # component demand = 2 * 10 = 20
        component = mo.bom_id.bom_line_ids.product_id
        component.route_ids = [(6, 0, [self.env.ref('purchase_stock.route_warehouse0_buy').id])]
        vendor = self.env['res.partner'].create({'name': 'V-MES'})
        component.seller_ids = [(0, 0, {
            'partner_id': vendor.id,
            'price': 1.0,
            'product_uom_id': self.uom_unit.id,
        })]
        mo.action_generate_replenishment()
        self.assertTrue(mo.x_last_replenishment_date, 'the run must be stamped on the MO')
        po = self.env['purchase.order'].search([('origin', '=', mo.name)])
        self.assertTrue(po, 'an RFQ must be created for the shortage')
        self.assertEqual(po.order_line.product_id, component)
        self.assertAlmostEqual(po.order_line.product_qty, 20.0)
        self.assertIn(po, mo.x_replenishment_po_ids)

    def test_21_replenishment_skips_stocked_component(self):
        mo = self._make_bom_mo(qty=10)
        component = mo.bom_id.bom_line_ids.product_id
        warehouse = mo.picking_type_id.warehouse_id
        self.env['stock.quant'].create({
            'product_id': component.id,
            'location_id': warehouse.lot_stock_id.id,
            'quantity': 50.0,
        })
        component.invalidate_recordset(['free_qty'])
        mo.action_generate_replenishment()
        po = self.env['purchase.order'].search([('origin', '=', mo.name)])
        self.assertFalse(po, 'enough on hand -> no replenishment suggestion')

    def test_22_replenishment_counts_in_transit(self):
        """Confirmed purchase in transit covers the demand -> no suggestion."""
        mo = self._make_bom_mo(qty=10)  # component demand = 2 * 10 = 20
        component = mo.bom_id.bom_line_ids.product_id
        component.route_ids = [(6, 0, [self.env.ref('purchase_stock.route_warehouse0_buy').id])]
        vendor = self.env['res.partner'].create({'name': 'V-TRANSIT'})
        component.seller_ids = [(0, 0, {
            'partner_id': vendor.id, 'price': 1.0,
            'product_uom_id': self.uom_unit.id,
        })]
        po = self.env['purchase.order'].create({
            'partner_id': vendor.id,
            'order_line': [(0, 0, {
                'name': component.display_name,
                'product_id': component.id,
                'product_qty': 20.0,
                'product_uom_id': self.uom_unit.id,
                'price_unit': 1.0,
                'date_planned': fields.Datetime.now(),
            })],
        })
        po.button_confirm()
        component.invalidate_recordset(['virtual_available'])
        mo.action_generate_replenishment()
        extra = self.env['purchase.order'].search([('origin', '=', mo.name)])
        self.assertFalse(extra, 'in-transit qty covers the demand -> no extra suggestion')

    def test_23_replenishment_does_not_double_count_own_demand(self):
        """A confirmed MO's own component demand must not shrink its forecast."""
        mo = self._make_bom_mo(qty=10)  # component demand = 20
        component = mo.bom_id.bom_line_ids.product_id
        warehouse = mo.picking_type_id.warehouse_id
        self.env['stock.quant'].create({
            'product_id': component.id,
            'location_id': warehouse.lot_stock_id.id,
            'quantity': 30.0,  # more than enough for this MO alone
        })
        mo.action_confirm()  # raw moves become outgoing demand of this very MO
        component.invalidate_recordset(['virtual_available'])
        mo.action_generate_replenishment()
        po = self.env['purchase.order'].search([('origin', '=', mo.name)])
        self.assertFalse(po, 'own demand must be added back, not counted twice')

    # --- online (上线) lives on the MES orders, not on the MO ---
    def test_23_online_lives_on_mes_orders(self):
        mo = self._make_mo(1000)
        order = self._make_order(mo, 100)
        self.assertFalse(mo._has_online_mes_order(), 'nothing online yet')
        from .pick_gate import give_pick
        gate_picking = give_pick(self.env, order)
        onlined = mo._action_online_mes_orders()
        gate_picking.action_cancel()
        self.assertEqual(order, onlined)
        self.assertTrue(order.x_online_date, 'the MES order must be online')
        self.assertEqual(order.state, 'in_progress', 'online moves released to in_progress')
        self.assertIn(mo, mo._has_online_mes_order())

    def test_24_force_close_revokes_and_closes(self):
        """强制关闭: released MES orders revoked, MO closed, no backorder."""
        mo = self._make_bom_mo(qty=10)
        mo.action_confirm()
        order = self._make_order(mo, 4)
        self.assertEqual(order.state, 'released')
        mo.action_force_close()
        # zero-output abandonment ends as 'cancel' (state is derived from the
        # moves); anything actually produced would end as 'done'
        self.assertIn(mo.state, ('done', 'cancel'))
        self.assertEqual(order.state, 'cancelled')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0.0)
        self.assertEqual(mo.x_mes_schedule_state, 'unplanned')
        leftovers = (mo.move_raw_ids | mo.move_finished_ids).filtered(
            lambda m: m.state not in ('done', 'cancel'))
        self.assertFalse(leftovers, 'no backorder moves may survive')

    def test_25_mo_cancel_cascades_to_mes_orders(self):
        """Cancelling the MO revokes its still-released MES orders."""
        mo = self._make_bom_mo(qty=10)
        mo.action_confirm()
        order = self._make_order(mo, 4)
        mo.action_cancel()
        self.assertEqual(mo.state, 'cancel')
        self.assertEqual(order.state, 'cancelled')
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0.0)

    # ------------------------------------------------------------------
    # station passing by work center (过站) + execution quantities
    # ------------------------------------------------------------------
    def _make_workcenter(self, operation, line=False, workshop=False):
        return self.env['mrp.workcenter'].create({
            'name': 'WC-%s' % (operation.code or operation.name),
            'x_workshop_id': (workshop or self.workshop).id,
            'x_operation_id': operation.id,
            'x_production_line_id': line.id if line else False,
        })

    def _make_online_order(self, qty=4, mode='station'):
        mo = self._make_mo(qty=10)
        order = self._make_order(mo, qty)
        if mode != 'station':
            order.x_manage_mode = mode
        self._gate_online(order)
        return order

    def _leave_ng(self, order, serial):
        """NG leave; sn_wsd_quality (when installed) makes a defect code
        mandatory, so pass one in that case."""
        kwargs = {}
        if 'sn.wsd.quality.defect.code' in self.env:
            DefectCode = self.env['sn.wsd.quality.defect.code']
            defect = DefectCode.search(
                [('company_id', 'in', [order.company_id.id, False])], limit=1)
            if not defect:
                defect = DefectCode.create({
                    'name': 'Test NG', 'code': 'TNG',
                    'category': 'other', 'severity': 'minor',
                })
            kwargs['ng_defect'] = defect
        order.leave_station(serial, 'ng', **kwargs)
        return kwargs.get('ng_defect', False)

    def test_30_scan_enter_counts_input_on_entry(self):
        """Feeding an SN at the start work center counts input immediately,
        carries the work center onto the WIP row and bumps op counters."""
        order = self._make_online_order()
        wc_in = self._make_workcenter(self.op_in, line=self.line)
        serial = order.scan_enter('126100000001', wc_in)
        self.assertEqual(serial.name, '126100000001')
        wip = self.env['sn.wsd.serial.wip'].search([
            ('serial_identity_id', '=', serial.id)])
        self.assertEqual(wip.route_operation_id.operation_id, self.op_in)
        self.assertEqual(wip.workcenter_id, wc_in)
        self.assertEqual(order.x_input_qty, 1.0)
        self.assertEqual(order.x_workorder_input_qty, 1.0)
        self.assertEqual(order.x_output_qty, 0.0)
        op_row = order.x_mes_route_id.x_daily_input_operation_id
        self.assertEqual((op_row.x_wip_qty, op_row.x_ok_qty, op_row.x_ng_qty), (1, 0, 0))
        self.assertFalse(order.leave_station(serial, 'ok'))
        self.assertEqual((op_row.x_wip_qty, op_row.x_ok_qty), (0, 1))

    def test_31_exit_operation_finishes_and_seals(self):
        """Leaving the end operation finishes the SN and seals the order
        against re-feeding the same SN."""
        order = self._make_online_order()
        wc_in = self._make_workcenter(self.op_in, line=self.line)
        wc_out = self._make_workcenter(self.op_out, line=self.line)
        serial = order.scan_enter('126100000002', wc_in)
        order.leave_station(serial, 'ok')
        order.scan_enter('126100000002', wc_out)
        self.assertTrue(order.leave_station(serial, 'ok'))
        self.assertEqual(order.x_output_qty, 1.0)
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000002', wc_in)

    def test_32_line_and_workshop_guards(self):
        """Start-operation work centers must share the order's line; every
        work center must share the order's workshop."""
        order = self._make_online_order()
        other_workshop = self.env['sn.mrp.workshop'].create(
            {'name': 'WS-X', 'code': 'WSX'})
        with self.assertRaises(ValidationError):
            order.scan_enter(
                '126100000003',
                self._make_workcenter(self.op_in, workshop=other_workshop))
        other_line = self.env['sn.mrp.production.line'].create({
            'name': 'LB', 'workshop_id': self.workshop.id,
        })
        with self.assertRaises(ValidationError):
            order.scan_enter(
                '126100000003', self._make_workcenter(self.op_in, line=other_line))

    def test_33_first_entry_rules(self):
        """Unknown SNs cannot join mid-route; known-but-never-fed SNs must
        start at a start operation."""
        order = self._make_online_order()
        wc_out = self._make_workcenter(self.op_out, line=self.line)
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000004', wc_out)
        serial = self.env['sn.wsd.serial.identity'].create(
            {'name': '126100000005'})
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000005', wc_out)

    def test_34_report_mode_quantities(self):
        """Report-mode quantities read the reported amounts at the counter
        operations; successors unlock by cascade (report-offline)：下游累计
        不得超过上游累计，不再要求前置报满。"""
        order = self._make_online_order(qty=4, mode='report')
        op_in_row = order.x_mes_route_id.x_daily_input_operation_id
        op_out_row = order.x_mes_route_id.x_daily_output_operation_id
        order.report_operation_qty(op_in_row, 3)
        self.assertEqual(order.x_input_qty, 3.0)
        self.assertEqual(op_in_row.x_reported_qty, 3.0)
        order.report_operation_qty(op_out_row, 3)
        self.assertEqual(order.x_output_qty, 3.0)
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_out_row, 1)
        order.report_operation_qty(op_in_row, 1)
        order.report_operation_qty(op_out_row, 1)
        self.assertEqual(order.x_output_qty, 4.0)

    def test_44_report_quota_scrap_and_completion(self):
        """Quota rule (OK+scrap consume, NG is a statistic, the whole batch
        fits the remainder), scrap generates a native scrap order, and the
        completion formula is OK + scrap >= plan."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        order.x_manage_mode = 'report'
        self._gate_online(order)
        op_in_row = order.x_mes_route_id.x_daily_input_operation_id
        op_out_row = order.x_mes_route_id.x_daily_output_operation_id
        component, line_side = self._stock_line_side(order)
        # batch OK 3 + NG 1 -> effective 3, remainder 1
        order.report_operation_qty(op_in_row, 3, 1)
        self.assertEqual(op_in_row.x_reported_ng_qty, 1.0)
        # OK 2 more exceeds the remainder of 1
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_in_row, 2)
        # NG-only batch is still capped by the physical board count
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_in_row, 0, 2)
        # scrap 1: native scrap order per component, validated, quota closed
        reason = self.env['sn.wsd.scrap.reason'].search([], limit=1)
        order.report_operation_qty(op_in_row, 0, 0, 1, scrap_reason=reason)
        scrap = self.env['stock.scrap'].search([('origin', '=', order.name)])
        self.assertEqual(len(scrap), 1)
        self.assertEqual(scrap.scrap_qty, 2.0)  # BOM: 2 components per unit
        self.assertEqual(scrap.state, 'done')
        self.assertEqual(scrap.x_scrap_reason_id, reason)
        self.assertEqual(scrap.location_id, line_side)
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id), ('location_id', '=', line_side.id)])
        self.assertEqual(quant.quantity, 98.0)
        # input op complete (3 OK + 1 scrap >= 4) -> output reportable
        order.report_operation_qty(op_out_row, 4)
        self.assertEqual(order.x_output_qty, 4.0)
        # invested amount counts NG: 3 + 1 + 1 = 5
        self.assertEqual(order.x_input_qty, 5.0)

    # ------------------------------------------------------------------
    # completion (完工入库): backflush + receipt + closure
    # ------------------------------------------------------------------
    def _done_workcenters(self):
        return (
            self._make_workcenter(self.op_in, line=self.line),
            self._make_workcenter(self.op_out, line=self.line),
        )

    def _order_with_output(self, mo_qty=10, planned_qty=4):
        """One online station-mode order with a single SN walked through
        both operations (output quantity = 1)."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=mo_qty)
        order = self._make_order(mo, planned_qty)
        self._gate_online(order)
        wc_in, wc_out = self._done_workcenters()
        serial = order.scan_enter('126100000006', wc_in)
        order.leave_station(serial, 'ok')
        order.scan_enter('126100000006', wc_out)
        order.leave_station(serial, 'ok')
        self.assertEqual(order.x_output_qty, 1.0)
        return order

    def _stock_line_side(self, order, qty=100):
        component = order.production_id.bom_id.bom_line_ids.product_id
        if not component.is_storable:
            component.is_storable = True
        line_side = order.production_line_id.workshop_id.component_location_id
        Quant = self.env['stock.quant']
        if not Quant.search([('product_id', '=', component.id),
                             ('location_id', '=', line_side.id)]):
            Quant.create({'product_id': component.id,
                          'location_id': line_side.id, 'quantity': qty})
        # line-side-material-claim: 完工只认本单名下的占用，线边空闲量
        # 不再算可用量。测试造数比照「领料过账后按实发占用」把线边现有量
        # 记到本单名下，等价于本单已经领过这批料。
        quant = Quant.search([('product_id', '=', component.id),
                              ('location_id', '=', line_side.id)], limit=1)
        free = quant.quantity - quant.reserved_quantity
        if free > 0.0001:
            order._mes_reserve_line_side(
                component, quant.lot_id, free, line_side)
        return component, line_side

    def test_40_complete_to_stock_waits_for_validation(self):
        order = self._order_with_output(mo_qty=4, planned_qty=4)
        component, line_side = self._stock_line_side(order)
        order.action_complete(1.0, 'stock')
        receipt = order.picking_ids.filtered(
            lambda p: p.state not in ('cancel',))
        self.assertEqual(len(receipt), 1)
        self.assertNotEqual(receipt.state, 'done')
        self.assertEqual(receipt.x_mes_order_qty, 1.0)
        self.assertEqual(order.x_done_qty, 1.0)
        self.assertEqual(order.state, 'done')
        self.assertEqual(order.production_id.state, 'done')
        # backflush consumed 2 components per finished unit
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id), ('location_id', '=', line_side.id)])
        self.assertEqual(quant.quantity, 98.0)

    def test_41_complete_to_lineside_autovalidates(self):
        order = self._order_with_output()
        self._stock_line_side(order)
        wh = order.production_id.picking_type_id.warehouse_id
        workshop2 = self.env['sn.mrp.workshop'].create(
            {'name': 'WS-ZJ', 'code': 'WSZJ'})
        workshop2.component_location_id = self.env['stock.location'].create({
            'name': 'ZJ-LINE-SIDE', 'usage': 'internal',
            'location_id': wh.lot_stock_id.location_id.id,
        }).id
        order.action_complete(1.0, 'lineside', workshop=workshop2)
        receipt = order.picking_ids.filtered(lambda p: p.state not in ('cancel',))
        self.assertEqual(receipt.state, 'done')
        self.assertEqual(receipt.location_dest_id, workshop2.component_location_id)
        finished = order.production_id.product_id
        if finished.is_storable:
            quant = self.env['stock.quant'].search([
                ('product_id', '=', finished.id),
                ('location_id', '=', workshop2.component_location_id.id)])
            self.assertEqual(quant.quantity, 1.0)
        self.assertEqual(order.state, 'done')

    def test_42_backflush_shortage_blocks_completion(self):
        order = self._order_with_output()
        # stockable component, no stock at all on the line side -> the
        # backflush must fail and roll the whole completion back
        # (the negative-stock guard is opt-in during tests via its context key)
        component = order.production_id.bom_id.bom_line_ids.product_id
        if not component.is_storable:
            component.is_storable = True
        with self.assertRaises(ValidationError):
            order.with_context(test_stock_no_negative=True).action_complete(1.0, 'stock')
        self.env.flush_all()
        order.invalidate_recordset()
        self.assertEqual(order.x_done_qty, 0.0)
        self.assertEqual(order.state, 'in_progress')
        self.assertFalse(order.picking_ids.filtered(
            lambda p: p.state not in ('cancel',)))

    def test_43_complete_without_bom_blocked(self):
        """No BoM on the MO -> completion must fail hard (scheduling always
        provides one; a BOM-less order must never complete silently)."""
        order = self._make_online_order()  # _make_mo fixture has no BoM
        with self.assertRaises(ValidationError):
            order.action_complete(1.0, 'stock')
        order.invalidate_recordset()
        self.assertEqual(order.x_done_qty, 0.0)
        self.assertEqual(order.state, 'in_progress')
        self.assertFalse(order.picking_ids.filtered(
            lambda p: p.state not in ('cancel',)))

    def test_46_sn_bound_until_produced(self):
        """Single-binding: an NG or mid-flow SN cannot escape to another
        order; only producing (end op OK) releases it."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order_a = self._make_order(mo, 4)
        self._gate_online(order_a)
        # 一条产线同一时刻只有一张在线单：B 单上第二条线
        other_line = self.env['sn.mrp.production.line'].create(
            {'name': 'LB-BIND', 'workshop_id': self.workshop.id})
        order_b = self._make_order(mo, 4, line=other_line)
        self._gate_online(order_b)
        wc_in, wc_out = self._done_workcenters()
        wc_in_b = self._make_workcenter(self.op_in, line=other_line)
        serial = order_a.scan_enter('126100000007', wc_in)
        self._leave_ng(order_a, serial)
        # NG on A, not produced there -> cannot enter B
        with self.assertRaises(ValidationError):
            order_b.scan_enter('126100000007', wc_in_b)
        # a healthy board produced through the end operation is released
        serial2 = order_a.scan_enter('126100000008', wc_in)
        order_a.leave_station(serial2, 'ok')
        order_a.scan_enter('126100000008', wc_out)
        order_a.leave_station(serial2, 'ok')
        serial2_b = order_b.scan_enter('126100000008', wc_in_b)
        self.assertTrue(serial2_b)

    def test_47_station_scan_routing(self):
        """Line-bound stations only bring their own line's orders; the scan
        router switches orders, expands WIP and feeds the selected order."""
        self._set_line_side()
        other_line = self.env['sn.mrp.production.line'].create({
            'name': 'LB2', 'workshop_id': self.workshop.id,
        })
        mo = self._make_bom_mo(qty=10)
        order_a = self._make_order(mo, 4)                 # line LA
        self._gate_online(order_a)
        order_b = self._make_order(mo, 4, line=other_line)  # line LB2
        self._gate_online(order_b)
        wc_in, _wc_out = self._done_workcenters()  # bound to LA
        Station = self.env['sn.wsd.mes.order']
        data = Station.sn_station_floor_data(wc_in.id)
        self.assertEqual([o['name'] for o in data['orders']], [order_a.name])
        # order barcode switches nothing here (B is another line, not listed)
        # feed a new SN through the scan router: the scan enters the station
        # and hands back the leave action for the station's own verdict
        result = Station.sn_station_scan(wc_in.id, '126100000009', order_a.id)
        self.assertEqual(result['action'], 'leave')
        self.assertEqual(order_a.x_input_qty, 1.0)
        # scanning that WIP SN returns the leave action again
        result = Station.sn_station_scan(wc_in.id, '126100000009')
        self.assertEqual(result['action'], 'leave')
        self.assertEqual(result['order_id'], order_a.id)
        # 一站一扫：未知 SN 自动解析工位的在线单并投入（无在线单才拒绝）
        result = Station.sn_station_scan(wc_in.id, '126100000010')
        self.assertEqual(result['action'], 'leave')
        self.assertEqual(result['order_id'], order_a.id)
        # scanning the order barcode switches the current order
        result = Station.sn_station_scan(wc_in.id, order_a.name)
        self.assertEqual(result['action'], 'select_order')

    def test_48_online_offline_log(self):
        """Going online/offline keeps a who/when log; offline is blocked
        while boards are still in progress."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        self._gate_online(order)
        log = order.x_online_log_ids
        self.assertEqual(len(log), 1)
        self.assertEqual(log.action, 'online')
        self.assertEqual(log.user_id, self.env.user)
        wc_in, wc_out = self._done_workcenters()
        serial = order.scan_enter('126100000011', wc_in)
        # a board in progress does NOT block going offline: feeding new SNs
        # is what online gates, the flow itself keeps running
        order.action_offline()
        self.assertFalse(order.x_online_date)
        # feeding a new SN into the start operation is refused offline
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000012', wc_in)
        # the in-progress board keeps flowing: it leaves and re-enters fine
        order.leave_station(serial, 'ok')
        order.scan_enter('126100000011', wc_out)
        order.leave_station(serial, 'ok')  # produced through the end op
        self.assertEqual(order.x_online_log_ids.mapped('action'),
                         ['offline', 'online'])

    def test_45_station_leave_scrap(self):
        """Station mode: leaving with result Scrap is terminal -- the SN is
        sealed, components are scrapped through a native scrap order."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 8)
        self._gate_online(order)
        wc_in, _wc_out = self._done_workcenters()
        self._stock_line_side(order)
        serial = order.scan_enter('126100000013', wc_in)
        reason = self.env['sn.wsd.scrap.reason'].search([], limit=1)
        with self.assertRaises(ValidationError):
            order.leave_station(serial, 'scrap')  # reason is mandatory
        order.leave_station(serial, 'scrap', scrap_reason=reason)
        op_row = order.x_mes_route_id.x_daily_input_operation_id
        self.assertEqual(op_row.x_scrap_qty, 1.0)
        self.assertEqual(op_row.x_ng_qty, 0)
        # yield counts the scrapped board
        self.assertAlmostEqual(op_row.x_yield_rate, 0.0)
        scrap = self.env['stock.scrap'].search([('origin', '=', order.name)])
        self.assertEqual(len(scrap), 1)
        self.assertEqual(scrap.scrap_qty, 2.0)  # BOM: 2 components per unit
        self.assertEqual(scrap.state, 'done')
        # the scrapped SN is sealed for this order
        with self.assertRaises(ValidationError):
            order.scan_enter('126100000013', wc_in)

    # ------------------------------------------------------------------
    # NG re-pass: re-entry rules + retry limit (x_max_test_count)
    # ------------------------------------------------------------------
    def _ng_pass(self, order, wc, sn_name):
        serial = order.scan_enter(sn_name, wc)
        self._leave_ng(order, serial)
        return serial

    def test_49_pass_cap_counts_ok_and_ng(self):
        """The pass cap counts every pass (OK and NG alike): cap 2 allows
        two passes and blocks the third; an OK pass no longer seals the
        operation (mid-route ops only)."""
        order = self._make_online_order()
        wc_in = self._make_workcenter(self.op_in, line=self.line)
        self.op_in.x_max_test_count = 3
        self._ng_pass(order, wc_in, '126100000014')
        serial = order.scan_enter('126100000014', wc_in)
        order.leave_station(serial, 'ok')
        serial = order.scan_enter('126100000014', wc_in)  # ok row does not seal
        order.leave_station(serial, 'ok')
        with self.assertRaises(ValidationError):
            self._ng_pass(order, wc_in, '126100000014')  # 4th pass blocked

    def test_49b_cap_must_be_at_least_one(self):
        """Max test count is required and must be >= 1 (0 = unlimited was
        dropped); no context marker may bypass the cap anymore."""
        order = self._make_online_order()
        wc_in = self._make_workcenter(self.op_in, line=self.line)
        self.op_in.x_max_test_count = 1
        self._ng_pass(order, wc_in, '126100000015')
        with self.assertRaises(ValidationError):
            self._ng_pass(order, wc_in, '126100000015')  # cap 1 used
        with self.assertRaises(ValidationError):
            self.op_in.x_max_test_count = 0

    def test_49c_history_rows_coexist_many_ok(self):
        """Multiple ng and ok rows may coexist per (SN, operation) — the
        one-ok-row partial index is gone."""
        order = self._make_online_order()
        wc_in = self._make_workcenter(self.op_in, line=self.line)
        self.op_in.x_max_test_count = 3
        serial = order.scan_enter('126100000016', wc_in)
        self._leave_ng(order, serial)
        serial = order.scan_enter('126100000016', wc_in)
        order.leave_station(serial, 'ok')
        serial = order.scan_enter('126100000016', wc_in)
        order.leave_station(serial, 'ok')
        rows = self.env['sn.wsd.serial.operation.history'].search([
            ('serial_identity_id', '=', serial.id),
            ('route_operation_id.operation_id', '=', self.op_in.id),
        ])
        self.assertEqual(sorted(rows.mapped('result')), ['ng', 'ok', 'ok'])

    # --- mes-picking-lifecycle R1: 在产续领（上线后账内剩余仍可领） ---
    def test_60_pick_after_online(self):
        """1000 套先发一半、上线投产后再补另一半：向导放行、净领累计、
        状态不回退（in_progress 保持）。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertEqual(order.state, 'released')  # 2 < 4, not full yet
        order.action_online()
        self.assertEqual(order.state, 'in_progress')
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 2})
        action = wizard.action_pick()
        # 成功提示（display_notification + 自动关向导）
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(action['params']['type'], 'success')
        self.assertIn(order.name, action['params']['message'])
        p2 = (order.picking_ids - p1)
        self.assertAlmostEqual(p2.x_mes_order_qty, 2.0)
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertAlmostEqual(order.picked_qty, 4.0)
        self.assertEqual(order.state, 'in_progress',
                         're-picking an online order must not roll the state back')

    def test_61_pick_while_offline_in_flight(self):
        """下线只停止投入新 SN：在制继续流到产出，账内剩余仍可领。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        order.action_online()
        order.action_offline()
        self.assertFalse(order.x_online_date)
        self.assertEqual(order.state, 'in_progress')
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 2})
        wizard.action_pick()
        p2 = (order.picking_ids - p1)
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertAlmostEqual(order.picked_qty, 4.0)

    def test_62_pick_blocked_on_terminal_states(self):
        """done / cancelled 的制令单不可领料。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        # cancelled
        order.action_generate_picking(qty_this=2)
        order.action_cancel()
        self.assertEqual(order.state, 'cancelled')
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 1})
        with self.assertRaises(UserError):
            wizard.action_pick()
        # done
        order2 = self._make_order(mo, 4)
        order2.state = 'done'
        wizard2 = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order2.id, 'qty_this': 1})
        with self.assertRaises(UserError):
            wizard2.action_pick()

    def test_63_qty_cap_kept_after_online(self):
        """上线后台数封顶维持：本次数量使净领超过排产即拦截。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        order.action_online()
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 3})
        with self.assertRaises(ValidationError):
            wizard.action_pick()

    def test_64_online_requires_picking(self):
        """不可跳过领料硬闸：零领料上线拦截；存在未验证领料单即放行。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4)
        with self.assertRaises(ValidationError):
            order.action_online()
        self.assertFalse(order.x_online_date)
        order.action_generate_picking(qty_this=2)  # open, not validated yet
        order.action_online()
        self.assertTrue(order.x_online_date)

    # --- mes-picking-lifecycle R2: 退料净额 ---
    def test_70_return_net_ledger(self):
        """领满 4 退 1：退货单方向线边→仓库、台数记负，净领 3，状态不回退。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertEqual(order.state, 'picked')
        line_side = order.production_line_id.workshop_id.component_location_id
        order.action_generate_return(qty=1)
        ret = (order.picking_ids - p1)
        self.assertAlmostEqual(ret.x_mes_order_qty, -1.0)
        self.assertEqual(ret.picking_type_id.sequence_code,
                         'sn.wsd.mes.picking.return',
                         'returns carry their own WH/MR operation type')
        self.assertTrue(ret.name.startswith('MR-') or '/MR/' in ret.name, f'unexpected return picking name: {ret.name}')
        self.assertEqual(ret.location_id, line_side, 'return ships FROM the line side')
        self.assertEqual(ret.location_dest_id,
                         mo.picking_type_id.warehouse_id.lot_stock_id)
        ret.move_ids.picked = True
        ret.button_validate()
        self.assertAlmostEqual(order.picked_qty, 3.0, 'net picked after the return')
        self.assertEqual(order.state, 'picked',
                         'a return must not roll the state back')

    def test_71_return_reopens_remaining_and_direction_aware_already(self):
        """退 1 后剩余恢复、可再领（picked 状态入口），且 already 认方向：
        退料回补 BOM 行额度而不是挤占。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        order.action_generate_return(qty=1)
        ret = (order.picking_ids - p1)
        ret.move_ids.picked = True
        ret.button_validate()
        self.assertAlmostEqual(order.picked_qty, 3.0)
        # R1 对偶：picked 状态、剩余 1 → 领料向导可用
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 1})
        wizard.action_pick()
        p3 = (order.picking_ids - p1 - ret)
        # BOM 2/台：已发 8、退回 2 → already 6，总封顶 8 → 本批 min(2, 2) = 2
        self.assertAlmostEqual(p3.move_ids.product_uom_qty, 2.0)
        p3.move_ids.picked = True
        p3.button_validate()
        self.assertAlmostEqual(order.picked_qty, 4.0)

    def test_72_overreturn_blocked(self):
        """超退拦截：向导与服务端双层。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        wizard = self.env['sn.wsd.mes.return.wizard'].create(
            {'mes_order_id': order.id, 'qty_return': 5})
        with self.assertRaises(ValidationError):
            wizard.action_return()
        with self.assertRaises(UserError):
            order.action_generate_return(qty=5)

    def test_73_return_capped_by_line_side_stock(self):
        """线边不足时散料退料按实际持有量封顶（倒冲扣过的退不回来）。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        # 领 2 台 = 4 件组件在线边；人为把线边扣到只剩 1 件（模拟已消耗）
        line_side = order.production_line_id.workshop_id.component_location_id
        component = mo.bom_id.bom_line_ids.product_id
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id)])
        quant.quantity = 1.0
        order.action_generate_return(qty=2)
        ret = (order.picking_ids - p1)
        # BOM 份额 4 件，但线边只有 1 件 → 退 1 件
        self.assertAlmostEqual(ret.move_ids.product_uom_qty, 1.0)

    # --- mes-picking-lifecycle R3: 补料（挑料，账外，单独台账，不扩产出） ---
    def test_80_over_pick_beyond_plan(self):
        """领满后补料 2 件：只发所挑的料、WH/OP 单、原因落单、补料单数
        累计、净领不动、台数不适用记 0。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertAlmostEqual(order.picked_qty, 4.0)
        self.assertEqual(order.x_over_pick_count, 0)
        component = mo.bom_id.bom_line_ids.product_id
        wizard = self.env['sn.wsd.mes.pick.wizard'].create({
            'mes_order_id': order.id, 'mode': 'supplement',
            'over_reason': 'scrap make-up',
            'supplement_line_ids': [(0, 0, {
                'product_id': component.id, 'qty': 2})],
        })
        wizard.action_pick()
        p2 = (order.picking_ids - p1)
        self.assertTrue(p2.x_is_over_pick)
        self.assertEqual(p2.picking_type_id.sequence_code,
                         'sn.wsd.mes.picking.over',
                         'supplements carry their own WH/OP operation type')
        self.assertTrue(p2.name.startswith('OP-') or '/OP/' in p2.name, f'unexpected supplement name: {p2.name}')
        self.assertEqual(p2.x_over_reason, 'scrap make-up')
        # 挑料口径：单上只有所挑的一行、数量精确 2（不再按台数整份展开）
        self.assertEqual(len(p2.move_ids), 1)
        self.assertAlmostEqual(p2.move_ids.product_uom_qty, 2.0)
        self.assertAlmostEqual(p2.x_mes_order_qty, 0.0)
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertEqual(order.x_over_pick_count, 1)
        self.assertAlmostEqual(order.picked_qty, 4.0,
                               'supplements must not enter the net ledger')

    def test_81_over_pick_gates(self):
        """补料门禁：原因必填、至少一行、数量必须为正、料必须在 BOM 内。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        component = mo.bom_id.bom_line_ids.product_id
        stranger = self.env['product.product'].create({
            'name': 'NOT-IN-BOM', 'uom_id': self.uom_unit.id})
        Wizard = self.env['sn.wsd.mes.pick.wizard']
        # 原因必填
        with self.assertRaises(ValidationError):
            Wizard.create({
                'mes_order_id': order.id, 'mode': 'supplement',
                'supplement_line_ids': [
                    (0, 0, {'product_id': component.id, 'qty': 1})],
            }).action_pick()
        # 至少一行
        with self.assertRaises(ValidationError):
            Wizard.create({
                'mes_order_id': order.id, 'mode': 'supplement',
                'over_reason': 'make-up',
            }).action_pick()
        # 数量为正（行约束在建行即拦）
        with self.assertRaises(ValidationError):
            Wizard.create({
                'mes_order_id': order.id, 'mode': 'supplement',
                'over_reason': 'make-up',
                'supplement_line_ids': [
                    (0, 0, {'product_id': component.id, 'qty': 0})],
            })
        # BOM 外的料硬拦
        with self.assertRaises(UserError):
            Wizard.create({
                'mes_order_id': order.id, 'mode': 'supplement',
                'over_reason': 'make-up',
                'supplement_line_ids': [
                    (0, 0, {'product_id': stranger.id, 'qty': 1})],
            }).action_pick()

    def test_82_over_pick_counts_into_already(self):
        """补料量计入 BOM 行累计（物理口径，挤占账内额度）。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        component = mo.bom_id.bom_line_ids.product_id
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=3)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        # 账内 3 台=6 件；补料 2 件 → already 8 = BOM×4 总封顶
        order.action_generate_over_picking(
            [{'product_id': component.id, 'qty': 2}], 'make-up')
        p2 = (order.picking_ids - p1)
        p2.move_ids.picked = True
        p2.button_validate()
        # 续领最后 1 台：该组件额度被补料挤占 → 全部组件跳过 → 拒建空单
        wizard = self.env['sn.wsd.mes.pick.wizard'].create(
            {'mes_order_id': order.id, 'qty_this': 1})
        with self.assertRaises(UserError):
            wizard.action_pick()

    def test_83_over_pick_does_not_extend_output_quota(self):
        """补料不扩产出：报工配额仍按排产台数封顶。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        component = mo.bom_id.bom_line_ids.product_id
        order = self._make_order(mo, 4)
        order.x_manage_mode = 'report'
        order.action_generate_picking(qty_this=4)
        order.action_online()  # 开放的领料单即满足上线硬闸
        op_in_row = order.x_mes_route_id.x_daily_input_operation_id
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()
        order.action_generate_over_picking(
            [{'product_id': component.id, 'qty': 2}], 'make-up')
        p2 = (order.picking_ids - p1)
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertEqual(order.x_over_pick_count, 1)
        # 报满排产 4 台后，第 5 台仍被拦（补料不扩产出配额）
        order.report_operation_qty(op_in_row, 4)
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_in_row, 1)

    def test_84_over_pick_lot_reels(self):
        """批次料需求=所挑数量（补料同口径）：预留自动挂批，扫 SN 带量
        hook 把行数量抬到该批次源库位当前余量。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        component = mo.bom_id.bom_line_ids.product_id
        component.tracking = 'lot'
        component.categ_id = self.reel_category.id
        src = mo.picking_type_id.warehouse_id.lot_stock_id
        Lot = self.env['stock.lot']
        Quant = self.env['stock.quant']
        lot1 = Lot.create({'product_id': component.id, 'name': 'LOT-OP-1',
                           'company_id': self.company.id})
        lot2 = Lot.create({'product_id': component.id, 'name': 'LOT-OP-2',
                           'company_id': self.company.id})
        Quant.create({'product_id': component.id, 'location_id': src.id,
                      'quantity': 7.0, 'lot_id': lot1.id})
        Quant.create({'product_id': component.id, 'location_id': src.id,
                      'quantity': 5.0, 'lot_id': lot2.id})
        order = self._make_order(mo, 4)
        # 账内领 1 台：需求=2 件，确认后原生预留挂 lot1（FIFO），
        # hook 把预留行数量带成 lot1 当前余量 7
        order.action_generate_picking(qty_this=1)
        p1 = order.picking_ids
        self.assertAlmostEqual(p1.move_ids.product_uom_qty, 2.0)
        self.assertEqual(p1.move_ids.move_line_ids.lot_id, lot1)
        self.assertAlmostEqual(p1.move_ids.move_line_ids.quantity, 7.0)
        p1.move_ids.picked = True
        p1.button_validate()
        # 补料 2 件：需求=所挑数量 2；lot1 已随 p1 整卷发到线边，预留挑 lot2
        order.action_generate_over_picking(
            [{'product_id': component.id, 'qty': 2}], 'make-up')
        p2 = (order.picking_ids - p1)
        self.assertTrue(p2.x_is_over_pick)
        self.assertAlmostEqual(p2.move_ids.product_uom_qty, 2.0)
        self.assertEqual(p2.move_ids.move_line_ids.lot_id, lot2)
        self.assertAlmostEqual(p2.move_ids.move_line_ids.quantity, 5.0)

    # --- 在途互斥（新口径）：hook 带量经原生预留占满整卷，后单自动跳卷 ---
    def test_85_reel_mutex_skips_occupied_lot(self):
        """两张在途领料单同卷互斥（原生预留口径）：第一单预留行被 hook
        抬到整卷 7（写入即占满 lot1 预留），第二单预留视 lot1 可用 0，
        自动跳到 lot2 并带量 5——两单先后验证互不冲突。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        component = mo.bom_id.bom_line_ids.product_id
        component.tracking = 'lot'
        component.categ_id = self.reel_category.id
        src = mo.picking_type_id.warehouse_id.lot_stock_id
        Lot = self.env['stock.lot']
        Quant = self.env['stock.quant']
        lot1 = Lot.create({'product_id': component.id, 'name': 'LOT-MU-1',
                           'company_id': self.company.id})
        lot2 = Lot.create({'product_id': component.id, 'name': 'LOT-MU-2',
                           'company_id': self.company.id})
        Quant.create({'product_id': component.id, 'location_id': src.id,
                      'quantity': 7.0, 'lot_id': lot1.id})
        Quant.create({'product_id': component.id, 'location_id': src.id,
                      'quantity': 5.0, 'lot_id': lot2.id})
        order = self._make_order(mo, 8)
        # 第一批领 1 台（需 2 件）：预留挂 lot1，hook 带量 7（占满预留）
        order.action_generate_picking(qty_this=1)
        p1 = order.picking_ids
        self.assertEqual(p1.move_ids.move_line_ids.lot_id, lot1)
        self.assertAlmostEqual(p1.move_ids.move_line_ids.quantity, 7.0)
        # 第二批领 1 台：lot1 预留已被 p1 整卷占满 → 预留自动挑 lot2
        order.action_generate_picking(qty_this=1)
        p2 = (order.picking_ids - p1)
        self.assertEqual(p2.move_ids.move_line_ids.lot_id, lot2)
        self.assertAlmostEqual(p2.move_ids.move_line_ids.quantity, 5.0)
        # 两单先后验证互不冲突（各走各的整卷）
        p1.move_ids.picked = True
        p1.button_validate()
        p2.move_ids.picked = True
        p2.button_validate()
        self.assertEqual(p1.state, 'done')
        self.assertEqual(p2.state, 'done')

    def test_86_reel_mutex_exhausted_falls_back_loose(self):
        """退料挑卷互斥（定制互斥仅剩退料域）：同单第一张退料单未验证时
        已整卷挑走线边批次，第二张挑卷视该批为 0 → 无可发批次 → 该行
        不退，整单无可退组件时拦截。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        component = mo.bom_id.bom_line_ids.product_id
        component.tracking = 'lot'
        component.categ_id = self.reel_category.id
        src = mo.picking_type_id.warehouse_id.lot_stock_id
        lot = self.env['stock.lot'].create({
            'product_id': component.id, 'name': 'LOT-MU-3',
            'company_id': self.company.id})
        self.env['stock.quant'].create({
            'product_id': component.id, 'location_id': src.id,
            'quantity': 7.0, 'lot_id': lot.id})
        order = self._make_order(mo, 8)
        order.action_generate_picking(qty_this=1)
        p1 = order.picking_ids
        p1.move_ids.picked = True
        p1.button_validate()  # 整卷 7 落线边
        # 第一张退料单（1 台需 2 件）：整卷挑 lot1（7），保持未验证
        order.action_generate_return(qty=1)
        r1 = (order.picking_ids - p1)
        self.assertEqual(r1.move_ids.move_line_ids.lot_id, lot)
        self.assertAlmostEqual(r1.move_ids.move_line_ids.quantity, 7.0)
        # 第二张退料单：lot1 在途已被 r1 整卷占用 → 无可发批次 → 拦截
        with self.assertRaises(UserError):
            order.action_generate_return(qty=1)

    # --- mes-picking-lifecycle R4: 全链回归（补料 × 完工倒冲） ---
    def test_87_completion_after_over_pick_backflush(self):
        """补料后完工：倒冲按流水/线边正常扣，补料的量就在线边可用。"""
        order = self._order_with_output()  # 在产、产出 1 台的在线单
        component, line_side = self._stock_line_side(order)
        self._stock_component(order.production_id)  # 补料从仓库源头发货
        order.action_generate_over_picking(
            [{'product_id': component.id, 'qty': 2}], 'make-up')
        p_over = order.picking_ids.filtered(lambda p: p.x_is_over_pick)
        p_over.move_ids.picked = True
        p_over.button_validate()
        self.assertEqual(order.x_over_pick_count, 1)
        order.action_complete(1.0, 'stock')
        self.assertEqual(order.state, 'done')
        # 线边 100 + 补料 2 − 倒冲 2 = 100
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id), ('location_id', '=', line_side.id)])
        self.assertEqual(quant.quantity, 100.0)

    # --- MO smart button: aggregate every MES-order stock document ---
    def test_88_mo_smart_button_aggregates_pickings(self):
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=2)
        order.action_generate_picking(qty_this=2)
        self.assertEqual(mo.x_mes_picking_count, 2)
        act = mo.action_open_mes_pickings()
        self.assertEqual(act['res_model'], 'stock.picking')
        self.assertEqual(act['domain'],
                         [('x_mes_order_id', 'in', mo.x_mes_order_ids.ids)])

    # --- picking-bom-exact-demand: 需求=BOM 份额、实发=卷余量、份额封顶 ---
    def test_89_lot_exact_demand_over_issue_and_coverage(self):
        """批次料需求按 BOM 份额；hook 带量后实发(7)>需求(2)照常过账，
        台数账本按份额累计；份额领满后再领被「已覆盖」防呆拦截。"""
        line_side = self._set_line_side()
        mo = self._make_bom_mo(qty=1)
        component = mo.bom_id.bom_line_ids.product_id
        component.tracking = 'lot'
        component.categ_id = self.reel_category.id
        src = mo.picking_type_id.warehouse_id.lot_stock_id
        lot = self.env['stock.lot'].create({
            'product_id': component.id, 'name': 'LOT-EX-1',
            'company_id': self.company.id})
        self.env['stock.quant'].create({
            'product_id': component.id, 'location_id': src.id,
            'quantity': 7.0, 'lot_id': lot.id})
        order = self._make_order(mo, 1)
        order.action_generate_picking(qty_this=1)
        p1 = order.picking_ids
        # 需求=BOM 份额 2（不整卷改写、无预填批次行）；确认即预留挂批，
        # hook 把行数量带成 lot 当前余量 7
        self.assertAlmostEqual(p1.move_ids.product_uom_qty, 2.0)
        line = p1.move_ids.move_line_ids
        self.assertEqual(line.lot_id, lot)
        self.assertAlmostEqual(line.quantity, 7.0)
        # 实发 7 > 需求 2：验证照常过账，整卷落线边
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertEqual(p1.state, 'done')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id)])
        self.assertAlmostEqual(quant.quantity, 7.0)
        self.assertEqual(quant.lot_id, lot)
        # 台数账本按份额：净领 1 台（不是 3.5）
        self.assertAlmostEqual(order.picked_qty, 1.0)
        # 份额已覆盖（already 2 ≥ 份额 2）→ 再领拦截、不建空单
        with self.assertRaises(UserError):
            order.action_generate_picking(qty_this=1)

    def test_96_non_reel_lot_issues_exact_demand(self):
        """Lot-tracked material outside a reel category issues its exact
        demand: the hook leaves the native reservation quantity untouched
        instead of raising it to the whole lot balance."""
        line_side = self._set_line_side()
        mo = self._make_bom_mo(qty=1)
        component = mo.bom_id.bom_line_ids.product_id
        component.tracking = 'lot'
        self.assertFalse(component._is_reel_material(),
                         'default category must not be a reel category')
        src = mo.picking_type_id.warehouse_id.lot_stock_id
        lot = self.env['stock.lot'].create({
            'product_id': component.id, 'name': 'LOT-NR-1',
            'company_id': self.company.id})
        self.env['stock.quant'].create({
            'product_id': component.id, 'location_id': src.id,
            'quantity': 7.0, 'lot_id': lot.id})
        order = self._make_order(mo, 1)
        order.action_generate_picking(qty_this=1)
        p1 = order.picking_ids
        self.assertAlmostEqual(p1.move_ids.product_uom_qty, 2.0)
        line = p1.move_ids.move_line_ids
        self.assertEqual(line.lot_id, lot)
        # Actual quantity = demand 2, not the whole lot balance 7
        self.assertAlmostEqual(line.quantity, 2.0)
        p1.move_ids.picked = True
        p1.button_validate()
        self.assertEqual(p1.state, 'done')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id)])
        self.assertAlmostEqual(quant.quantity, 2.0)

    # --- finished-goods-material-sn: 手动完工一批一码 ---
    def _order_with_lot_output(self, contract_no=False):
        """一台产出在制的 lot 追踪订单（成品批次口径由物料SN接管）。"""
        self.company.partner_id.ref = 'SNCIC'
        order = self._order_with_output()
        finished = order.production_id.product_id
        finished.tracking = 'lot'
        finished.is_storable = True  # 库存断言需要真实库存记账
        if contract_no:
            order.production_id.x_contract_no = contract_no
        return order

    def _lineside_workshop(self, order):
        """MO 仓库下的线边车间（完工线边直验目的地）。"""
        wh = order.production_id.picking_type_id.warehouse_id
        workshop = self.env['sn.mrp.workshop'].create(
            {'name': 'WS-FGSN-%s' % order.id, 'code': 'WSFGSN%s' % order.id})
        workshop.component_location_id = self.env['stock.location'].create({
            'name': 'FGSN-LINE-SIDE-%s' % order.id, 'usage': 'internal',
            'location_id': wh.lot_stock_id.location_id.id,
        }).id
        return workshop

    def test_90_lineside_completion_batch_sn(self):
        """线边直验自动生成批级码：5 段命名、批次段=合同号、来源回链。"""
        order = self._order_with_lot_output(contract_no='HT2026-088')
        self._stock_line_side(order)
        workshop = self._lineside_workshop(order)
        order.action_complete(1.0, 'lineside', workshop=workshop)
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertEqual(receipt.state, 'done')
        line = receipt.move_ids.move_line_ids
        self.assertEqual(line.lot_id.product_id, order.production_id.product_id)
        parts = line.lot_id.name.split('$')
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[0], 'DWG-MES-TEST')
        self.assertEqual(parts[1], 'SNCIC')
        self.assertEqual(parts[2], 'HT2026-088')
        self.assertEqual(parts[3], '1')
        # 批次属性与来源链
        self.assertEqual(line.lot_id.arrival_batch_no, 'HT2026-088')
        # 供应商批次=批次段，行与 lot 双写（2026-09-12 修：标签/行列读它）
        self.assertEqual(line.lot_id.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.lot_id.material_sn_base, line.lot_id.name)
        self.assertEqual(line.lot_id.source_picking_id, receipt)
        # 收货行必须带 picking_id：单据标签打印按 picking.move_line_ids 取行，
        # 嵌套建行只回填 move_id 会让整单 SN 在 PDA 上消失（2026-12-02）
        self.assertEqual(line.picking_id, receipt)
        self.assertIn(line, receipt.move_line_ids)
        # 库存落线边且挂码
        quant = self.env['stock.quant'].search([
            ('product_id', '=', order.production_id.product_id.id),
            ('location_id', '=', workshop.component_location_id.id),
            ('lot_id', '=', line.lot_id.id)])
        self.assertAlmostEqual(quant.quantity, 1.0)

    def test_91_lineside_sn_fallback_date_batch(self):
        """MO 无合同号（外贸）→ 批次段兜底当天日期，流程不拦截。"""
        order = self._order_with_lot_output(contract_no=False)
        self._stock_line_side(order)
        workshop = self._lineside_workshop(order)
        order.action_complete(1.0, 'lineside', workshop=workshop)
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        lot = receipt.move_ids.move_line_ids.lot_id
        today = fields.Date.context_today(order).strftime('%Y%m%d')
        self.assertEqual(lot.name.split('$')[2], today)
        self.assertEqual(lot.arrival_batch_no, today)
        self.assertEqual(lot.supplier_batch_no, today)
        self.assertEqual(receipt.move_ids.move_line_ids.supplier_batch_no, today)

    def test_92_stock_completion_no_auto_lot_native_gate(self):
        """成品库路径：行不带码等标签向导；无码验证被原生缺批次约束拦截。"""
        order = self._order_with_lot_output(contract_no='HT2026-088')
        component, line_side = self._stock_line_side(order)
        order.action_complete(1.0, 'stock')
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertNotEqual(receipt.state, 'done')
        # 纯需求量形态：不带处理数量、无带量行（确认预留只留 0 量占位）
        # ——等标签向导挂码行
        self.assertFalse(receipt.move_ids.move_line_ids)
        self.assertFalse(receipt.move_ids.picked)
        # 系统默认约束拦截：无处理数量不许验证（不建定制拦截）
        with self.assertRaises(UserError):
            receipt.button_validate()

    def test_92b_completion_has_no_print_labels_option(self):
        """2026-12-02：删掉「完成后打印物料标签」建单即建码路径。

        那条路径用 move 嵌套行建行、拿不到 picking_id，而单据标签打印按
        ``picking.move_line_ids``（One2many on picking_id）取行，会把整单
        SN 弄丢（FR-2026-0007）。建码从此只走收货单「打印物料标签」。
        """
        wizard_model = self.env['sn.wsd.mes.done.wizard']
        self.assertNotIn('print_labels', wizard_model._fields)
        order = self._order_with_lot_output(contract_no='HT2026-089')
        self._stock_line_side(order)
        with self.assertRaises(TypeError):
            order.action_complete(1.0, 'stock', print_labels=True)
        self.assertFalse(
            order.picking_ids.filtered(lambda p: p.state != 'cancel'))
        order.action_complete(1.0, 'stock')
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertFalse(receipt.move_ids.move_line_ids)
        self.assertFalse(self.env['stock.lot'].search([
            ('source_picking_id', '=', receipt.id)]),
            'completion must not pre-generate the batch code anymore')

    def test_93_sn_sequence_increments(self):
        """全局序列复用来料：两次完工序号递增、码唯一。"""
        orders = []
        for i in range(2):
            order = self._order_with_lot_output(contract_no='HT2026-088')
            self._stock_line_side(order)
            workshop = self._lineside_workshop(order)
            order.action_complete(1.0, 'lineside', workshop=workshop)
            orders.append(order)
        names = []
        for order in orders:
            receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            names.append(receipt.move_ids.move_line_ids.lot_id.name)
        self.assertNotEqual(names[0], names[1])
        self.assertEqual(int(names[1].split('$')[4]), int(names[0].split('$')[4]) + 1)

    def test_94_stock_label_print_then_validate(self):
        """成品库路径：单据按钮一键补码（生成 lot+挂 picked 行）后可过账。"""
        order = self._order_with_lot_output(contract_no='HT2026-088')
        component, line_side = self._stock_line_side(order)
        order.action_complete(1.0, 'stock')
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertTrue(receipt.can_print_material_labels)
        action = receipt.action_open_material_label_wizard()
        self.assertIn('report', str(action.get('type', '')))
        move = receipt.move_ids
        line = move.move_line_ids.filtered(lambda l: l.quantity)
        self.assertTrue(line.picked)
        self.assertEqual(len(line.lot_id), 1)
        self.assertEqual(line.lot_id.name.split('$')[2], 'HT2026-088')
        # 标签按钮建行也写供应商批次（2026-09-12 修）
        self.assertEqual(line.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.lot_id.supplier_batch_no, 'HT2026-088')
        # 补码后验证放行，库存挂码落成品库位
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', move.product_id.id),
            ('location_id', '=', receipt.location_dest_id.id),
            ('lot_id', '=', line.lot_id.id)])
        self.assertAlmostEqual(quant.quantity, 1.0)

    def test_95_lineside_receipt_reprint(self):
        """已完成线边收货单：同按钮直接重打已有码（不重复生成）。"""
        order = self._order_with_lot_output(contract_no='HT2026-088')
        self._stock_line_side(order)
        workshop = self._lineside_workshop(order)
        order.action_complete(1.0, 'lineside', workshop=workshop)
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertEqual(receipt.state, 'done')
        self.assertTrue(receipt.can_print_material_labels)
        lot_before = receipt.move_ids.move_line_ids.lot_id
        action = receipt.action_open_material_label_wizard()
        self.assertIn('report', str(action.get('type', '')))
        # 重打不新增码、不改行
        self.assertEqual(receipt.move_ids.move_line_ids.lot_id, lot_before)

    def test_97_partial_schedule_done_keeps_mo_open(self):
        """部分排产制令单完工时不得提前关结 MO；后续领料/倒冲也不应受历史 done 消耗行污染。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order1 = self._make_order(mo, 4)
        order1.x_manage_mode = 'report'
        component, line_side = self._stock_line_side(order1, qty=100)
        self._stock_component(mo, qty=100)
        order1.action_generate_picking(qty_this=4, use_line_side=False)
        p1 = order1.picking_ids.filtered(lambda p: p.state != 'cancel')
        p1.move_ids.picked = True
        p1.button_validate()
        in1 = order1.x_mes_route_id.operation_ids.filtered(
            lambda r: r.operation_id == self.op_in)
        out1 = order1.x_mes_route_id.operation_ids.filtered(
            lambda r: r.operation_id == self.op_out)
        order1.report_operation_qty(in1, 4)
        order1.report_operation_qty(out1, 4)
        order1.action_complete(4.0, 'stock')
        self.assertEqual(order1.state, 'done')
        # 尚有 6 台未排产：MO 不可提前关结，原始需求 move 不可 cancel
        self.assertNotEqual(mo.state, 'done')
        self.assertAlmostEqual(mo.x_mes_unscheduled_qty, 6.0)
        open_raw = mo.move_raw_ids.filtered(
            lambda m: m.state not in ('done', 'cancel'))
        self.assertEqual(len(open_raw), 1)
        self.assertAlmostEqual(open_raw.product_uom_qty, 20.0)

        # 排满剩余 6 台：领料与倒冲只按原始需求壳计算（2 颗/台 × 6 = 12），
        # 不把 order1 倒冲生成的 done 消耗行（8 颗）重复算进需求
        order2 = self._make_order(mo, 6)
        order2.x_manage_mode = 'report'
        preview = order2._mes_line_side_preview(6.0)
        self.assertEqual(len(preview), 1)
        self.assertAlmostEqual(preview[0][1], 12.0)
        order2.action_generate_picking(qty_this=6, use_line_side=False)
        p2 = order2.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertEqual(len(p2.move_ids), 1)
        self.assertAlmostEqual(p2.move_ids.product_uom_qty, 12.0)
        p2.move_ids.picked = True
        p2.button_validate()
        # 倒冲前记录线边量，确认 order2 完工只扣 12 颗
        qty_before = sum(self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id),
        ]).mapped('quantity'))
        in2 = order2.x_mes_route_id.operation_ids.filtered(
            lambda r: r.operation_id == self.op_in)
        out2 = order2.x_mes_route_id.operation_ids.filtered(
            lambda r: r.operation_id == self.op_out)
        order2.report_operation_qty(in2, 6)
        order2.report_operation_qty(out2, 6)
        order2.action_complete(6.0, 'stock')
        qty_after = sum(self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id),
        ]).mapped('quantity'))
        self.assertAlmostEqual(qty_before - qty_after, 12.0)
        # 全部排满且全部完工后 MO 关结
        self.assertEqual(order2.state, 'done')
        self.assertEqual(mo.state, 'done')

