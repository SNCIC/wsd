from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import MesOrderCommon


@tagged('post_install', '-at_install')
class TestMesPicking(MesOrderCommon):
    """领料、退料、补料、整卷互斥与按类整盘口径。"""

    def test_generate_validate_and_cancel_guards(self):
        with self.subTest('generate picking and validate transitions to picked'):
            line_side = self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            order.action_generate_picking()
            picking = order.picking_ids
            self.assertTrue(picking)
            self.assertEqual(picking.location_dest_id, line_side)
            self.assertEqual(
                picking.location_id, mo.picking_type_id.warehouse_id.lot_stock_id)
            self.assertEqual(picking.x_mes_order_id, order)
            self.assertAlmostEqual(picking.x_mes_order_qty, 4.0)
            self.assertEqual(picking.picking_type_id.name, 'Material Issue')
            self.assertEqual(len(picking.move_ids), 1)
            self.assertEqual(picking.move_ids.product_uom_qty, 8.0)
            self.assertEqual(picking.move_ids.product_uom, self.uom_unit)
            self._validate_picking(picking)
            self.assertEqual(order.state, 'picked')
            self.assertAlmostEqual(order.picked_qty, 4.0)
            with self.assertRaises(ValidationError):
                order.action_cancel()

        with self.subTest('partial issued blocks cancel; open pickings cancelled'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            o_issued = self._make_order(mo, 4)
            o_issued.action_generate_picking(qty_this=2)
            self._validate_picking(o_issued.picking_ids)
            self.assertEqual(o_issued.state, 'released')
            self.assertAlmostEqual(o_issued.picked_qty, 2.0)
            with self.assertRaises(ValidationError):
                o_issued.action_cancel()

            o_open = self._make_order(mo, 4)
            o_open.action_generate_picking()
            self.assertIn(o_open.picking_ids.state, ('confirmed', 'waiting', 'assigned'))
            o_open.action_cancel()
            self.assertEqual(o_open.state, 'cancelled')
            self.assertEqual(o_open.picking_ids.state, 'cancel')

    def test_partial_batches_cap_advance_issue_and_smart_button(self):
        with self.subTest('partial batches accumulate and over-pick blocked'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            with self.assertRaises(UserError):
                order.action_generate_picking(qty_this=5)
            order.action_generate_picking(qty_this=2)
            p1 = order.picking_ids
            self.assertAlmostEqual(p1.x_mes_order_qty, 2.0)
            self.assertAlmostEqual(p1.move_ids.product_uom_qty, 4.0)
            self._validate_picking(p1)
            self.assertEqual(order.state, 'released')
            order.action_generate_picking(qty_this=2)
            p2 = order.picking_ids - p1
            self.assertAlmostEqual(p2.move_ids.product_uom_qty, 4.0)
            self._validate_picking(p2)
            self.assertEqual(order.state, 'picked')
            self.assertAlmostEqual(order.picked_qty, 4.0)
            self.assertEqual(mo.x_mes_picking_count, 2)
            act = mo.action_open_mes_pickings()
            self.assertEqual(act['res_model'], 'stock.picking')
            self.assertEqual(
                act['domain'],
                [('x_mes_order_id', 'in', mo.x_mes_order_ids.ids)])

        with self.subTest('advance-issue component excluded from picking'):
            self._set_line_side()
            comp_a = self._make_component('COMP-A', is_storable=False)
            comp_b = self._make_component('COMP-B', is_storable=False)
            mo = self._make_bom_mo(qty=10, bom_lines=[
                (comp_a, 2.0, {'x_advance_issue': True}),
                (comp_b, 3.0, {}),
            ])
            order = self._make_order(mo, 4)
            order.action_generate_picking()
            moves = order.picking_ids.move_ids
            self.assertEqual(moves.mapped('product_id'), comp_b)
            self.assertAlmostEqual(moves.product_uom_qty, 12.0)

    def test_pick_after_online_offline_and_gates(self):
        Wizard = self.env['sn.wsd.mes.pick.wizard']

        with self.subTest('online gate requires picking; pick after online keeps state'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            with self.assertRaises(ValidationError):
                order.action_online()
            self.assertFalse(order.x_online_date)
            order.action_generate_picking(qty_this=2)
            p1 = order.picking_ids
            self._validate_picking(p1)
            order.action_online()
            self.assertEqual(order.state, 'in_progress')
            with self.assertRaises(ValidationError):
                Wizard.create({'mes_order_id': order.id, 'qty_this': 3}).action_pick()
            action = Wizard.create({'mes_order_id': order.id, 'qty_this': 2}).action_pick()
            self.assertEqual(action['tag'], 'display_notification')
            self.assertEqual(action['params']['type'], 'success')
            self.assertIn(order.name, action['params']['message'])
            p2 = order.picking_ids - p1
            self.assertAlmostEqual(p2.x_mes_order_qty, 2.0)
            self._validate_picking(p2)
            self.assertAlmostEqual(order.picked_qty, 4.0)
            self.assertEqual(order.state, 'in_progress')
            order.action_offline()

        with self.subTest('pick while offline in-flight; terminal states blocked'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=12)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            order.action_generate_picking(qty_this=2)
            p1 = order.picking_ids
            self._validate_picking(p1)
            order.action_online()
            order.action_offline()
            self.assertFalse(order.x_online_date)
            Wizard.create({'mes_order_id': order.id, 'qty_this': 2}).action_pick()
            self._validate_picking(order.picking_ids - p1)
            self.assertAlmostEqual(order.picked_qty, 4.0)

            o_cancel = self._make_order(mo, 4)
            o_cancel.action_generate_picking(qty_this=2)
            o_cancel.action_cancel()
            with self.assertRaises(UserError):
                Wizard.create({'mes_order_id': o_cancel.id, 'qty_this': 1}).action_pick()
            o_done = self._make_order(mo, 4)
            o_done.state = 'done'
            with self.assertRaises(UserError):
                Wizard.create({'mes_order_id': o_done.id, 'qty_this': 1}).action_pick()

    def test_return_net_ledger_reopen_and_caps(self):
        with self.subTest('return net ledger, direction-aware already, reopen & overreturn'):
            line_side = self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            order.action_generate_picking(qty_this=4)
            p1 = self._validate_picking(order.picking_ids)
            self.assertEqual(order.state, 'picked')
            with self.assertRaises(ValidationError):
                self.env['sn.wsd.mes.return.wizard'].create(
                    {'mes_order_id': order.id, 'qty_return': 5}).action_return()
            with self.assertRaises(UserError):
                order.action_generate_return(qty=5)

            order.action_generate_return(qty=1)
            ret = order.picking_ids - p1
            self.assertAlmostEqual(ret.x_mes_order_qty, -1.0)
            self.assertEqual(ret.picking_type_id.sequence_code, 'sn.wsd.mes.picking.return')
            self.assertTrue(ret.name.startswith('MR-') or '/MR/' in ret.name)
            self.assertEqual(ret.location_id, line_side)
            self.assertEqual(
                ret.location_dest_id, mo.picking_type_id.warehouse_id.lot_stock_id)
            self._validate_picking(ret)
            self.assertAlmostEqual(order.picked_qty, 3.0)
            self.assertEqual(order.state, 'picked')
            self.env['sn.wsd.mes.pick.wizard'].create(
                {'mes_order_id': order.id, 'qty_this': 1}).action_pick()
            p3 = order.picking_ids - p1 - ret
            self.assertAlmostEqual(p3.move_ids.product_uom_qty, 2.0)
            self._validate_picking(p3)
            self.assertAlmostEqual(order.picked_qty, 4.0)

        with self.subTest('return capped by actual line-side stock'):
            line_side = self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            order = self._make_order(mo, 4)
            order.action_generate_picking(qty_this=2)
            p1 = self._validate_picking(order.picking_ids)
            component = mo.bom_id.bom_line_ids.product_id
            quant = self.env['stock.quant'].search([
                ('product_id', '=', component.id),
                ('location_id', '=', line_side.id)])
            quant.quantity = 1.0
            order.action_generate_return(qty=2)
            ret = order.picking_ids - p1
            self.assertAlmostEqual(ret.move_ids.product_uom_qty, 1.0)

    def test_over_pick_flow_and_gates(self):
        Wizard = self.env['sn.wsd.mes.pick.wizard']
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        self._stock_component(mo)
        order = self._make_order(mo, 4)
        order.action_generate_picking(qty_this=4)
        p1 = self._validate_picking(order.picking_ids)
        component = mo.bom_id.bom_line_ids.product_id
        stranger = self.env['product.product'].create({
            'name': 'NOT-IN-BOM', 'uom_id': self.uom_unit.id})

        with self.subTest('gates: reason, non-empty, positive qty, in BOM'):
            with self.assertRaises(ValidationError):
                Wizard.create({
                    'mes_order_id': order.id, 'mode': 'supplement',
                    'supplement_line_ids': [(0, 0, {'product_id': component.id, 'qty': 1})],
                }).action_pick()
            with self.assertRaises(ValidationError):
                Wizard.create({
                    'mes_order_id': order.id, 'mode': 'supplement',
                    'over_reason': 'make-up',
                }).action_pick()
            with self.assertRaises(ValidationError):
                Wizard.create({
                    'mes_order_id': order.id, 'mode': 'supplement',
                    'over_reason': 'make-up',
                    'supplement_line_ids': [(0, 0, {'product_id': component.id, 'qty': 0})],
                })
            with self.assertRaises(UserError):
                Wizard.create({
                    'mes_order_id': order.id, 'mode': 'supplement',
                    'over_reason': 'make-up',
                    'supplement_line_ids': [(0, 0, {'product_id': stranger.id, 'qty': 1})],
                }).action_pick()

        with self.subTest('valid supplement picking'):
            self.assertEqual(order.x_over_pick_count, 0)
            Wizard.create({
                'mes_order_id': order.id, 'mode': 'supplement',
                'over_reason': 'scrap make-up',
                'supplement_line_ids': [(0, 0, {'product_id': component.id, 'qty': 2})],
            }).action_pick()
            p2 = order.picking_ids - p1
            self.assertTrue(p2.x_is_over_pick)
            self.assertEqual(p2.picking_type_id.sequence_code, 'sn.wsd.mes.picking.over')
            self.assertTrue(p2.name.startswith('OP-') or '/OP/' in p2.name)
            self.assertEqual(p2.x_over_reason, 'scrap make-up')
            self.assertEqual(len(p2.move_ids), 1)
            self.assertAlmostEqual(p2.move_ids.product_uom_qty, 2.0)
            self.assertAlmostEqual(p2.x_mes_order_qty, 0.0)
            self._validate_picking(p2)
            self.assertEqual(order.x_over_pick_count, 1)
            self.assertAlmostEqual(order.picked_qty, 4.0)

    def test_over_pick_already_quota_and_backflush(self):
        with self.subTest('supplement counts into BOM already'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            comp = mo.bom_id.bom_line_ids.product_id
            order = self._make_order(mo, 4)
            order.action_generate_picking(qty_this=3)
            p1 = self._validate_picking(order.picking_ids)
            order.action_generate_over_picking([{'product_id': comp.id, 'qty': 2}], 'make-up')
            self._validate_picking(order.picking_ids - p1)
            with self.assertRaises(UserError):
                self.env['sn.wsd.mes.pick.wizard'].create(
                    {'mes_order_id': order.id, 'qty_this': 1}).action_pick()

        with self.subTest('supplement does not extend report output quota'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            self._stock_component(mo)
            comp = mo.bom_id.bom_line_ids.product_id
            order = self._make_order(mo, 4, manage_mode='report')
            order.action_generate_picking(qty_this=4)
            order.action_online()
            p1 = self._validate_picking(order.picking_ids)
            order.action_generate_over_picking([{'product_id': comp.id, 'qty': 2}], 'make-up')
            self._validate_picking(order.picking_ids - p1)
            op_in_row = order.x_mes_route_id.x_daily_input_operation_id
            order.report_operation_qty(op_in_row, 4)
            with self.assertRaises(ValidationError):
                order.report_operation_qty(op_in_row, 1)
            order.action_offline()

        with self.subTest('completion after over-pick backflushes from line side'):
            order = self._order_with_output()
            comp, line_side = self._stock_line_side(order)
            self._stock_component(order.production_id)
            order.action_generate_over_picking([{'product_id': comp.id, 'qty': 2}], 'make-up')
            self._validate_picking(order.picking_ids.filtered(lambda p: p.x_is_over_pick))
            self.assertEqual(order.x_over_pick_count, 1)
            order.action_complete(1.0, 'stock')
            self.assertEqual(order.state, 'done')
            quant = self.env['stock.quant'].search([
                ('product_id', '=', comp.id), ('location_id', '=', line_side.id)])
            self.assertEqual(quant.quantity, 100.0)

    def test_lot_reel_exact_demand_non_reel_and_over_pick(self):
        Lot = self.env['stock.lot']

        with self.subTest('reel lot issues whole balance, covers quota, and over-picks next reel'):
            line_side = self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            comp.write({'tracking': 'lot', 'categ_id': self.reel_category.id})
            src = mo.picking_type_id.warehouse_id.lot_stock_id
            lot1 = Lot.create({'product_id': comp.id, 'name': 'LOT-EX-1', 'company_id': self.company.id})
            lot2 = Lot.create({'product_id': comp.id, 'name': 'LOT-EX-2', 'company_id': self.company.id})
            self._stock(src, comp, 7.0, lot=lot1)
            self._stock(src, comp, 5.0, lot=lot2)
            order = self._make_order(mo, 1)
            order.action_generate_picking(qty_this=1)
            p1 = order.picking_ids
            self.assertAlmostEqual(p1.move_ids.product_uom_qty, 2.0)
            self.assertEqual(p1.move_ids.move_line_ids.lot_id, lot1)
            self.assertAlmostEqual(p1.move_ids.move_line_ids.quantity, 7.0)
            self._validate_picking(p1)
            quant = self.env['stock.quant'].search([
                ('product_id', '=', comp.id), ('location_id', '=', line_side.id)])
            self.assertAlmostEqual(quant.quantity, 7.0)
            self.assertEqual(quant.lot_id, lot1)
            self.assertAlmostEqual(order.picked_qty, 1.0)
            with self.assertRaises(UserError):
                order.action_generate_picking(qty_this=1)
            order.action_generate_over_picking([{'product_id': comp.id, 'qty': 2}], 'make-up')
            p2 = order.picking_ids - p1
            self.assertTrue(p2.x_is_over_pick)
            self.assertAlmostEqual(p2.move_ids.product_uom_qty, 2.0)
            self.assertEqual(p2.move_ids.move_line_ids.lot_id, lot2)
            self.assertAlmostEqual(p2.move_ids.move_line_ids.quantity, 5.0)

        with self.subTest('non-reel lot material issues exact demand'):
            line_side = self._set_line_side()
            mo = self._make_bom_mo(qty=1)
            comp = mo.bom_id.bom_line_ids.product_id
            comp.tracking = 'lot'
            self.assertFalse(comp._is_reel_material())
            src = mo.picking_type_id.warehouse_id.lot_stock_id
            lot = Lot.create({'product_id': comp.id, 'name': 'LOT-NR-1', 'company_id': self.company.id})
            self._stock(src, comp, 7.0, lot=lot)
            order = self._make_order(mo, 1)
            order.action_generate_picking(qty_this=1)
            p1 = order.picking_ids
            self.assertAlmostEqual(p1.move_ids.product_uom_qty, 2.0)
            self.assertEqual(p1.move_ids.move_line_ids.lot_id, lot)
            self.assertAlmostEqual(p1.move_ids.move_line_ids.quantity, 2.0)
            self._validate_picking(p1)
            quant = self.env['stock.quant'].search([
                ('product_id', '=', comp.id), ('location_id', '=', line_side.id)])
            self.assertAlmostEqual(quant.quantity, 2.0)

    def test_reel_mutex_picking_and_return(self):
        Lot = self.env['stock.lot']

        with self.subTest('two in-flight pickings skip occupied reel'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            comp.write({'tracking': 'lot', 'categ_id': self.reel_category.id})
            src = mo.picking_type_id.warehouse_id.lot_stock_id
            lot1 = Lot.create({'product_id': comp.id, 'name': 'LOT-MU-1', 'company_id': self.company.id})
            lot2 = Lot.create({'product_id': comp.id, 'name': 'LOT-MU-2', 'company_id': self.company.id})
            self._stock(src, comp, 7.0, lot=lot1)
            self._stock(src, comp, 5.0, lot=lot2)
            order = self._make_order(mo, 8)
            order.action_generate_picking(qty_this=1)
            p1 = order.picking_ids
            self.assertEqual(p1.move_ids.move_line_ids.lot_id, lot1)
            self.assertAlmostEqual(p1.move_ids.move_line_ids.quantity, 7.0)
            order.action_generate_picking(qty_this=1)
            p2 = order.picking_ids - p1
            self.assertEqual(p2.move_ids.move_line_ids.lot_id, lot2)
            self.assertAlmostEqual(p2.move_ids.move_line_ids.quantity, 5.0)
            self._validate_picking(p1)
            self._validate_picking(p2)

        with self.subTest('in-flight return mutex blocks second return when exhausted'):
            self._set_line_side()
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            comp.write({'tracking': 'lot', 'categ_id': self.reel_category.id})
            src = mo.picking_type_id.warehouse_id.lot_stock_id
            lot = Lot.create({'product_id': comp.id, 'name': 'LOT-MU-3', 'company_id': self.company.id})
            self._stock(src, comp, 7.0, lot=lot)
            order = self._make_order(mo, 8)
            order.action_generate_picking(qty_this=1)
            p1 = self._validate_picking(order.picking_ids)
            order.action_generate_return(qty=1)
            r1 = order.picking_ids - p1
            self.assertEqual(r1.move_ids.move_line_ids.lot_id, lot)
            self.assertAlmostEqual(r1.move_ids.move_line_ids.quantity, 7.0)
            with self.assertRaises(UserError):
                order.action_generate_return(qty=1)


@tagged('post_install', '-at_install')
class TestLineSideReservationAndClaim(MesOrderCommon):
    """线边 MO 级预留（在制有主、完工无主）与线边优先利库划归。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.line_side = cls.env['stock.location'].create({
            'name': 'LMSR-LINE-SIDE', 'usage': 'internal',
            'location_id': cls.wh.lot_stock_id.id,
        })
        cls.workshop.component_location_id = cls.line_side.id

    def _deliver(self, order, qty_this=None):
        order.action_generate_picking(qty_this=qty_this)
        picking = order.picking_ids.filtered(lambda p: p.state != 'cancel')[-1]
        return self._validate_picking(picking)

    def _quant(self, location, product, lot=False):
        domain = [('product_id', '=', product.id), ('location_id', '=', location.id)]
        if lot:
            domain.append(('lot_id', '=', lot.id))
        return self.env['stock.quant'].search(domain)

    def _mo_reserved(self, order, product, lot=False):
        if lot:
            return order._mes_own_line_side_reserved(product, lot)
        return sum(order._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == product).mapped('quantity_product_uom'))

    def test_issue_and_supplement_reserve_to_mo(self):
        comp = self._make_component('COMP-LSR-1')
        mo = self._make_bom_mo(qty=10, component=comp)
        order = self._make_order(mo, 4)
        self._stock(self.wh.lot_stock_id, comp, 100)
        self._deliver(order)
        raw = mo.move_raw_ids.filtered(lambda m: m.product_id == comp)
        self.assertAlmostEqual(self._mo_reserved(order, comp), 8.0)
        self.assertIn(raw.state, ('assigned', 'partially_available'))
        self.assertTrue(all(
            ml.location_id == self.line_side
            for ml in raw.move_line_ids.filtered(lambda l: not l.picked)))
        q = self._quant(self.line_side, comp)
        self.assertAlmostEqual(q.quantity, 8.0)
        self.assertAlmostEqual(q.reserved_quantity, 8.0)
        self.assertAlmostEqual(self._quant(self.wh.lot_stock_id, comp).reserved_quantity, 0.0)
        order.action_generate_over_picking([{'product_id': comp.id, 'qty': 3.0}], reason='test')
        self._validate_picking(order.picking_ids.filtered(
            lambda p: p.picking_type_id == self.wh.picking_type_over_pick_id))
        self.assertAlmostEqual(self._mo_reserved(order, comp), 11.0)

    def test_cross_mo_isolation_and_sibling_share(self):
        with self.subTest('cross-MO picking skips reserved and blocks foreign backflush'):
            comp = self._make_component('COMP-LSR-2')
            order_a = self._make_order(self._make_bom_mo(10, component=comp), 4)
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._deliver(order_a)
            order_b = self._make_order(self._make_bom_mo(10, component=comp), 4)
            picking_b = self._deliver(order_b)
            self.assertFalse(any(
                ml.location_id == self.line_side
                for ml in picking_b.move_ids.move_line_ids))
            self.assertAlmostEqual(self._mo_reserved(order_a, comp), 8.0)
            self.assertAlmostEqual(self._quant(self.line_side, comp).reserved_quantity, 16.0)
            with self.assertRaises(ValidationError) as ctx:
                order_b._mes_backflush(8)
            self.assertIn('insufficient', str(ctx.exception))

        with self.subTest('sibling orders on same MO share reservation'):
            comp = self._make_component('COMP-LSR-3')
            mo = self._make_bom_mo(10, component=comp)
            order_1 = self._make_order(mo, 4)
            order_2 = self._make_order(mo, 4)
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._deliver(order_1)
            moves = order_2._mes_backflush(4)
            self.assertAlmostEqual(
                sum(m.quantity for m in moves if m.product_id == comp), 8.0)
            q = self._quant(self.line_side, comp)
            self.assertAlmostEqual(q.quantity, 0.0)
            self.assertAlmostEqual(q.reserved_quantity, 0.0)

    def test_backflush_mo_done_and_scrap_release_reservation(self):
        with self.subTest('backflush reduces reservation; MO done frees leftover for claim'):
            comp = self._make_component('COMP-LSR-4')
            mo = self._make_bom_mo(qty=4, component=comp)
            order = self._make_order(mo, 4)
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._deliver(order)
            order._mes_backflush(2)
            q = self._quant(self.line_side, comp)
            self.assertAlmostEqual(q.quantity, 4.0)
            self.assertAlmostEqual(q.reserved_quantity, 4.0)
            order.state = 'done'
            order._on_done()
            self.assertEqual(mo.state, 'done')
            q = self._quant(self.line_side, comp)
            self.assertAlmostEqual(q.quantity, 4.0)
            self.assertAlmostEqual(q.reserved_quantity, 0.0)
            order_b = self._make_order(self._make_bom_mo(10, component=comp), 4)
            picking_b = self._deliver(order_b)
            self.assertAlmostEqual(self._mo_reserved(order_b, comp), 8.0)
            self.assertAlmostEqual(sum(picking_b.x_claim_line_ids.mapped('quantity')), 4.0)

        with self.subTest('scrap releases reservation'):
            comp = self._make_component('COMP-LSR-5')
            order = self._make_order(
                self._make_bom_mo(10, component=comp), 4, manage_mode='report')
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._deliver(order)
            order.report_operation_qty(
                self._rop(order, self.op_in), 2, qty_scrap=1,
                scrap_reason=self.scrap_reason)
            q = self._quant(self.line_side, comp)
            self.assertAlmostEqual(q.quantity, 6.0)
            self.assertAlmostEqual(q.reserved_quantity, 6.0)

    def test_return_releases_lot_reservation(self):
        lot_comp = self._make_component(
            'COMP-LOT-LSR', tracking='lot', categ_id=self.reel_category.id)
        mo = self._make_bom_mo(10, component=lot_comp)
        order = self._make_order(mo, 4)
        Lot = self.env['stock.lot']
        lot_a = Lot.create({'product_id': lot_comp.id, 'name': 'LSR-LOT-A', 'company_id': self.company.id})
        lot_b = Lot.create({'product_id': lot_comp.id, 'name': 'LSR-LOT-B', 'company_id': self.company.id})
        self._stock(self.wh.lot_stock_id, lot_comp, 4, lot=lot_a)
        self._stock(self.wh.lot_stock_id, lot_comp, 4, lot=lot_b)
        self._deliver(order)
        self.assertAlmostEqual(self._mo_reserved(order, lot_comp), 8.0)
        order.action_generate_return(qty=2)
        ret = order.picking_ids.filtered(
            lambda p: p.picking_type_id == self.wh.picking_type_return_id)
        self.assertTrue(ret)
        self.assertAlmostEqual(
            sum(l.quantity for l in ret.move_line_ids if l.location_id == self.line_side), 4.0)
        self.assertAlmostEqual(self._mo_reserved(order, lot_comp), 4.0)
        qs = self._quant(self.line_side, lot_comp)
        self.assertAlmostEqual(sum(qs.mapped('quantity')), 8.0)
        self.assertAlmostEqual(sum(qs.mapped('reserved_quantity')), 8.0)
        self._validate_picking(ret)
        qs = self._quant(self.line_side, lot_comp)
        self.assertAlmostEqual(sum(qs.mapped('quantity')), 4.0)
        self.assertAlmostEqual(sum(qs.mapped('reserved_quantity')), 4.0)

    def test_claim_full_partial_unchecked_and_cap(self):
        with self.subTest('full claim creates no picking and counts against cap'):
            comp = self._make_component('COMP-LSC-1')
            order = self._make_order(self._make_bom_mo(10, component=comp), 4)
            self._stock(self.line_side, comp, 20)
            picking = order.action_generate_picking(qty_this=4)
            self.assertFalse(picking)
            self.assertFalse(order.picking_ids)
            self.assertAlmostEqual(order.x_line_side_claim_qty, 4.0)
            self.assertAlmostEqual(order.picked_qty, 4.0)
            self.assertAlmostEqual(self._mo_reserved(order, comp), 8.0)
            q = self._quant(self.line_side, comp)
            self.assertAlmostEqual(q.quantity, 20.0)
            self.assertAlmostEqual(q.reserved_quantity, 8.0)
            self.assertAlmostEqual(
                order._mes_issued_qty(
                    comp, order.picking_ids.filtered(lambda p: p.state != 'cancel')), 0.0)
            with self.assertRaises(Exception):
                order.action_generate_picking(qty_this=1)

        with self.subTest('partial claim creates both lines'):
            comp = self._make_component('COMP-LSC-2')
            order = self._make_order(self._make_bom_mo(10, component=comp), 4)
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._stock(self.line_side, comp, 5)
            picking = order.action_generate_picking(qty_this=4)
            self.assertTrue(picking)
            self.assertAlmostEqual(sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
            self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 3.0)
            self.assertAlmostEqual(picking.x_mes_order_qty, 4.0)
            self._validate_picking(picking)
            self.assertAlmostEqual(self._mo_reserved(order, comp), 8.0)

        with self.subTest('use_line_side=False claims nothing'):
            comp = self._make_component('COMP-LSC-3')
            order = self._make_order(self._make_bom_mo(10, component=comp), 4)
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._stock(self.line_side, comp, 20)
            picking = order.action_generate_picking(qty_this=4, use_line_side=False)
            self.assertTrue(picking)
            self.assertFalse(picking.x_claim_line_ids)
            self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 8.0)
            self.assertAlmostEqual(order.x_line_side_claim_qty, 0.0)

    def test_claim_over_issued_reel_and_draft_picking_cap(self):
        with self.subTest('over-issued reel stays reserved with own order'):
            comp = self._make_component('COMP-LSC-4')
            order = self._make_order(self._make_bom_mo(10, component=comp), 4)
            self._stock(self.wh.lot_stock_id, comp, 1500)
            picking = order.action_generate_picking(qty_this=4)
            line = picking.move_ids.move_line_ids[:1]
            if not line:
                picking.move_ids.picked = True
            else:
                line.quantity = 1500
            picking.button_validate()
            self.assertEqual(picking.state, 'done')
            self.assertAlmostEqual(self._mo_reserved(order, comp), 1500.0)
            other = self._make_order(self._make_bom_mo(10, component=comp), 4)
            claimable = other._mes_line_side_free_by_lot(comp, self.line_side)
            self.assertFalse([row for row in claimable if row[1] > 0.0001])

        with self.subTest('draft picking counts toward cap and cancel releases it'):
            comp = self._make_component('COMP-LSC-5')
            order = self._make_order(self._make_bom_mo(10, component=comp), 6)
            self._stock(self.wh.lot_stock_id, comp, 100)
            p1 = order.action_generate_picking(qty_this=4)
            self.assertIn(p1.state, ('draft', 'confirmed', 'assigned'))
            self.assertAlmostEqual(order.picked_qty, 0.0)
            self.assertAlmostEqual(order._mes_covered_qty(), 4.0)
            with self.assertRaises(Exception):
                order.action_generate_picking(qty_this=3)
            p2 = order.action_generate_picking(qty_this=2)
            self.assertAlmostEqual(p2.x_mes_order_qty, 2.0)
            with self.assertRaises(Exception):
                order.action_generate_picking(qty_this=1)
            p1.action_cancel()
            self.assertAlmostEqual(order._mes_covered_qty(), 2.0)
            p3 = order.action_generate_picking(qty_this=4)
            self.assertAlmostEqual(p3.x_mes_order_qty, 4.0)


@tagged('post_install', '-at_install')
class TestPickValidateReclaim(MesOrderCommon):
    """pick-validate-reclaim：验证领料单时按线边当前空闲量重算划归。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.line_side = cls.env['stock.location'].create({
            'name': 'PVR-LINE-SIDE', 'usage': 'internal',
            'location_id': cls.wh.view_location_id.id,
        })
        cls.workshop.component_location_id = cls.line_side.id

    def _snapshot(self, comp_name, qty=4):
        comp = self._make_component(comp_name)
        order = self._make_order(self._make_bom_mo(qty, component=comp), qty)
        picking = order.action_generate_picking(qty_this=qty, use_line_side=False)
        self.assertTrue(picking)
        self.assertFalse(picking.x_claim_line_ids)
        return comp, order, picking

    def _reserved(self, order, comp):
        return sum(order._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == comp).mapped('quantity_product_uom'))

    def test_validate_reclaim_full_partial_and_warehouse_cover(self):
        with self.subTest('full shortage becomes pure claim'):
            comp, order, picking = self._snapshot('COMP-PVR-1')
            self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 8.0)
            self._stock(self.line_side, comp, 8)
            picking.button_validate()
            self.assertEqual(picking.state, 'cancel')
            self.assertAlmostEqual(sum(picking.x_claim_line_ids.mapped('quantity')), 8.0)
            self.assertAlmostEqual(order.x_line_side_claim_qty, 4.0)
            self.assertAlmostEqual(order._mes_covered_qty(), 4.0)
            self.assertAlmostEqual(self._reserved(order, comp), 8.0)
            q = self.env['stock.quant'].search([
                ('product_id', '=', comp.id), ('location_id', '=', self.line_side.id)])
            self.assertAlmostEqual(q.quantity, 8.0)
            self.assertAlmostEqual(q.reserved_quantity, 8.0)

        with self.subTest('partial shortage keeps goods move'):
            comp, order, picking = self._snapshot('COMP-PVR-2')
            self._stock(self.wh.lot_stock_id, comp, 3)
            self._stock(self.line_side, comp, 5)
            picking.button_validate()
            self.assertEqual(picking.state, 'done')
            self.assertAlmostEqual(sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
            self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 3.0)
            self.assertAlmostEqual(self._reserved(order, comp), 8.0)

        with self.subTest('warehouse covers -> no claim'):
            comp, order, picking = self._snapshot('COMP-PVR-3')
            self._stock(self.wh.lot_stock_id, comp, 100)
            self._stock(self.line_side, comp, 20)
            picking.button_validate()
            self.assertEqual(picking.state, 'done')
            self.assertFalse(picking.x_claim_line_ids)
            self.assertAlmostEqual(order.x_line_side_claim_qty, 0.0)

    def test_validate_reclaim_retry_idempotent(self):
        comp, _order, picking = self._snapshot('COMP-PVR-4')
        self._stock(self.line_side, comp, 5)
        for _ in range(2):
            try:
                picking.button_validate()
            except Exception:
                pass
        self.assertAlmostEqual(sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
