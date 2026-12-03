from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from .common import MesOrderCommon
from .pick_gate import give_pick


@tagged('post_install', '-at_install')
class TestMesOrderLifecycle(MesOrderCommon):
    """制令单生命周期：排产/向导、上下线与占用替换、取消/强关/删除、MO 补货建议。"""

    def test_schedule_states_immutability_and_guards(self):
        with self.subTest('unplanned -> partial -> planned -> over blocked'):
            mo = self._make_mo(10000)
            self.assertEqual(mo.x_mes_schedule_state, 'unplanned')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0)
            o1 = self._make_order(mo, 3000)
            self.assertEqual(o1.name, '%s-1' % mo.name)
            self.assertEqual(mo.x_mes_schedule_state, 'partial')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 3000)
            self.assertAlmostEqual(mo.x_mes_unscheduled_qty, 7000)
            o2 = self._make_order(mo, 7000)
            self.assertEqual(o2.name, '%s-2' % mo.name)
            self.assertEqual(mo.x_mes_schedule_state, 'planned')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 10000)
            with self.assertRaises(ValidationError):
                self._make_order(mo, 500)
            o1.action_cancel()
            self.assertEqual(o1.state, 'cancelled')
            self.assertEqual(mo.x_mes_schedule_state, 'partial')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 7000)
            with self.assertRaises(ValidationError):
                o2.write({'planned_qty': 500})

        with self.subTest('fractional qty and inactive line blocked'):
            mo = self._make_mo(1000)
            with self.assertRaises(ValidationError):
                self._make_order(mo, 100.5)
            inactive = self.env['sn.mrp.production.line'].create({
                'name': 'LB', 'code': 'LB',
                'workshop_id': self.workshop.id, 'active': False,
            })
            with self.assertRaises(ValidationError):
                self._make_order(mo, 100, line=inactive)

    def test_schedule_wizard_and_over_blocked(self):
        Wizard = self.env['sn.wsd.mes.schedule.wizard']
        mo = self._make_mo(10000)
        w1 = Wizard.create({
            'production_id': mo.id, 'production_line_id': self.line.id,
            'date_plan': fields.Date.today(), 'qty': 3000,
        })
        self.assertAlmostEqual(w1.x_side_remaining_qty, 10000)
        w1.action_schedule()
        order = mo.x_mes_order_ids
        self.assertEqual(len(order), 1)
        self.assertEqual(order.planned_qty, 3000)
        self.assertEqual(order.name, '%s-1' % mo.name)
        self.assertAlmostEqual(mo.x_mes_scheduled_qty, 3000)

        w2 = Wizard.create({
            'production_id': mo.id, 'production_line_id': self.line.id,
            'date_plan': fields.Date.today(), 'qty': 7001,
        })
        with self.assertRaises(ValidationError):
            w2.action_schedule()
        self.assertEqual(len(mo.x_mes_order_ids), 1)

    def test_online_replaces_occupying_order(self):
        """一产线一在线单：占用时返回确认向导，确认后旧单下线、新单上线。"""
        order_a = self._gate_online(self._make_order(self._make_mo(), 4))
        self.assertTrue(order_a.x_online_date)
        order_b = self._make_order(self._make_mo(), 4)
        give_pick(self.env, order_b)
        action = order_b.action_online()
        self.assertEqual(action.get('res_model'), 'sn.wsd.mes.online.confirm')
        self.assertFalse(order_b.x_online_date)
        wizard = self.env['sn.wsd.mes.online.confirm'].create({
            'mes_order_id': order_b.id,
            'occupying_ids': [(6, 0, order_a.ids)],
        })
        self.assertIn(order_a.name, wizard.message)
        wizard.action_confirm_replace()
        self.assertFalse(order_a.x_online_date)
        self.assertTrue(order_b.x_online_date)
        self.assertEqual(order_a.state, 'in_progress')
        self.assertIn('offline', self.env['sn.wsd.mes.order.log'].search([
            ('mes_order_id', '=', order_a.id)]).mapped('action'))

    def test_online_on_mo_and_offline_log(self):
        with self.subTest('online lives on MES orders via MO helper'):
            mo = self._make_mo(1000)
            order = self._make_order(mo, 100)
            self.assertFalse(mo._has_online_mes_order())
            gate_picking = give_pick(self.env, order)
            onlined = mo._action_online_mes_orders()
            gate_picking.action_cancel()
            self.assertEqual(order, onlined)
            self.assertTrue(order.x_online_date)
            self.assertEqual(order.state, 'in_progress')
            self.assertIn(mo, mo._has_online_mes_order())
            order.action_offline()

        with self.subTest('online/offline log and in-flight boards keep flowing'):
            self._set_line_side()
            order = self._gate_online(self._make_order(self._make_bom_mo(10), 4))
            log = order.x_online_log_ids
            self.assertEqual(len(log), 1)
            self.assertEqual(log.action, 'online')
            self.assertEqual(log.user_id, self.env.user)
            wc_in, wc_out = self._done_workcenters()
            serial = order.scan_enter('126100000011', wc_in)
            order.action_offline()
            self.assertFalse(order.x_online_date)
            with self.assertRaises(ValidationError):
                order.scan_enter('126100000012', wc_in)
            order.leave_station(serial, 'ok')
            order.scan_enter('126100000011', wc_out)
            order.leave_station(serial, 'ok')
            self.assertEqual(
                order.x_online_log_ids.mapped('action'), ['offline', 'online'])

    def test_force_close_and_mo_cancel_cascade(self):
        with self.subTest('force close revokes MES orders and closes MO'):
            mo = self._make_bom_mo(qty=10)
            mo.action_confirm()
            order = self._make_order(mo, 4)
            mo.action_force_close()
            self.assertIn(mo.state, ('done', 'cancel'))
            self.assertEqual(order.state, 'cancelled')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0.0)
            self.assertEqual(mo.x_mes_schedule_state, 'unplanned')
            leftovers = (mo.move_raw_ids | mo.move_finished_ids).filtered(
                lambda m: m.state not in ('done', 'cancel'))
            self.assertFalse(leftovers)

        with self.subTest('MO cancel cascades to released MES orders'):
            mo = self._make_bom_mo(qty=10)
            mo.action_confirm()
            order = self._make_order(mo, 4)
            mo.action_cancel()
            self.assertEqual(mo.state, 'cancel')
            self.assertEqual(order.state, 'cancelled')
            self.assertAlmostEqual(mo.x_mes_scheduled_qty, 0.0)

    def test_unlink_untouched_and_guards(self):
        """仅无痕迹的 released 制令单允许删除，并级联清理工艺路线快照。"""
        with self.subTest('released untouched deleted and route cascades'):
            mo = self._make_mo(1000)
            order = self._make_order(mo, 1000)
            route = order.x_mes_route_id
            self.assertEqual(order.state, 'released')
            self.assertTrue(route)
            order.unlink()
            self.assertFalse(order.exists())
            self.assertFalse(route.exists())

        with self.subTest('blocked when not released, mixed batch atomic'):
            mo = self._make_mo(1000)
            clean = self._make_order(mo, 400)
            dirty = self._make_order(mo, 600)
            dirty.state = 'picked'
            with self.assertRaises(UserError):
                dirty.unlink()
            with self.assertRaises(UserError):
                (clean | dirty).unlink()
            self.assertTrue(clean.exists())
            self.assertTrue(dirty.exists())

        with self.subTest('blocked when online'):
            order = self._gate_online(self._make_order(self._make_mo(1000), 1000))
            with self.assertRaises(UserError):
                order.unlink()
            self.assertTrue(order.exists())
            order.action_offline()

        with self.subTest('blocked with picking'):
            self._set_line_side()
            order = self._make_order(self._make_bom_mo(1000), 1000)
            order.action_generate_picking()
            self.assertTrue(order.picking_ids)
            with self.assertRaises(UserError):
                order.unlink()
            self.assertTrue(order.exists())

    def test_replenishment_requires_bom_and_creates_rfq(self):
        with self.assertRaises(UserError):
            self._make_mo(10).action_generate_replenishment()

        mo = self._make_bom_mo(qty=10)
        component = mo.bom_id.bom_line_ids.product_id
        component.route_ids = [(6, 0, [self.env.ref('purchase_stock.route_warehouse0_buy').id])]
        vendor = self.env['res.partner'].create({'name': 'V-MES'})
        component.seller_ids = [(0, 0, {
            'partner_id': vendor.id, 'price': 1.0,
            'product_uom_id': self.uom_unit.id,
        })]
        mo.action_generate_replenishment()
        self.assertTrue(mo.x_last_replenishment_date)
        po = self.env['purchase.order'].search([('origin', '=', mo.name)])
        self.assertTrue(po)
        self.assertEqual(po.order_line.product_id, component)
        self.assertAlmostEqual(po.order_line.product_qty, 20.0)
        self.assertIn(po, mo.x_replenishment_po_ids)

    def test_replenishment_skips_stocked_transit_and_own_demand(self):
        with self.subTest('stocked component skipped'):
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            self._stock(mo.picking_type_id.warehouse_id.lot_stock_id, comp, 50.0)
            comp.invalidate_recordset(['free_qty'])
            mo.action_generate_replenishment()
            self.assertFalse(self.env['purchase.order'].search([('origin', '=', mo.name)]))

        with self.subTest('confirmed purchase in transit covers shortfall'):
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            comp.route_ids = [(6, 0, [self.env.ref('purchase_stock.route_warehouse0_buy').id])]
            vendor = self.env['res.partner'].create({'name': 'V-TRANSIT'})
            comp.seller_ids = [(0, 0, {
                'partner_id': vendor.id, 'price': 1.0,
                'product_uom_id': self.uom_unit.id,
            })]
            po = self.env['purchase.order'].create({
                'partner_id': vendor.id,
                'order_line': [(0, 0, {
                    'name': comp.display_name, 'product_id': comp.id,
                    'product_qty': 20.0, 'product_uom_id': self.uom_unit.id,
                    'price_unit': 1.0, 'date_planned': fields.Datetime.now(),
                })],
            })
            po.button_confirm()
            comp.invalidate_recordset(['virtual_available'])
            mo.action_generate_replenishment()
            self.assertFalse(self.env['purchase.order'].search([('origin', '=', mo.name)]))

        with self.subTest('confirmed MO does not double-count own demand'):
            mo = self._make_bom_mo(qty=10)
            comp = mo.bom_id.bom_line_ids.product_id
            self._stock(mo.picking_type_id.warehouse_id.lot_stock_id, comp, 30.0)
            mo.action_confirm()
            comp.invalidate_recordset(['virtual_available'])
            mo.action_generate_replenishment()
            self.assertFalse(self.env['purchase.order'].search([('origin', '=', mo.name)]))


@tagged('post_install', '-at_install')
class TestMoSnSegment(TransactionCase):
    """mo-sn-segment（制造订单 SN 号段登记）。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.product = cls.env['product.product'].create({
            'name': 'SN Segment Meter', 'default_code': 'SEGSN-01',
        })

    def _create_mo(self, **values):
        values.setdefault('product_id', self.product.id)
        values.setdefault('product_qty', 100)
        values.setdefault('company_id', self.company.id)
        return self.env['mrp.production'].create(values)

    def test_segment_optional_format_and_bounds(self):
        with self.subTest('optional empty segment'):
            mo = self._create_mo()
            self.assertFalse(mo.x_sn_segment_start)
            self.assertFalse(mo.x_sn_segment_end)
            self.assertEqual(mo.x_sn_segment_length, 0)
            mo.write({'x_sn_segment_start': False, 'x_sn_segment_end': False})

        with self.subTest('pair required'):
            with self.assertRaises(ValidationError) as ctx:
                self._create_mo(x_sn_segment_start='126110003668')
            self.assertIn('pair', str(ctx.exception))
            with self.assertRaises(ValidationError):
                self._create_mo(x_sn_segment_end='126110003668')

        with self.subTest('format and ordering validation'):
            for bad in ('12611003668', '326110003668', '12611000366X'):
                with self.assertRaises(ValidationError) as ctx:
                    self._create_mo(
                        x_sn_segment_start=bad, x_sn_segment_end='126110004668')
                self.assertIn('standard format', str(ctx.exception))
            with self.assertRaises(ValidationError) as ctx:
                self._create_mo(
                    x_sn_segment_start='126110004668',
                    x_sn_segment_end='126110003668')
            self.assertIn('starts after it ends', str(ctx.exception))

        with self.subTest('valid segment stripped and length computed'):
            mo = self._create_mo(
                x_sn_segment_start=' 126110003668 ',
                x_sn_segment_end=' 126110004668\n')
            self.assertEqual(mo.x_sn_segment_start, '126110003668')
            self.assertEqual(mo.x_sn_segment_end, '126110004668')
            self.assertEqual(mo.x_sn_segment_length, 1001)

    def test_segment_overlap_conflict_cancelled_and_copy(self):
        first = self._create_mo(
            x_sn_segment_start='126110003668',
            x_sn_segment_end='126110004668')

        with self.subTest('overlap rejected with conflict info'):
            with self.assertRaises(ValidationError) as ctx:
                self._create_mo(
                    x_sn_segment_start='126110003700',
                    x_sn_segment_end='126110003800')
            msg = str(ctx.exception)
            self.assertIn(first.display_name, msg)
            self.assertIn('126110003668', msg)
            self.assertIn('126110004668', msg)

        with self.subTest('adjacent, 2-head allowed; modify to conflict blocked'):
            second = self._create_mo(
                x_sn_segment_start='126110004669',
                x_sn_segment_end='126110005668')
            self._create_mo(
                x_sn_segment_start='226110003668',
                x_sn_segment_end='226110004168')
            with self.assertRaises(ValidationError):
                second.write({'x_sn_segment_start': '126110004000'})

        with self.subTest('copy drops segment bounds'):
            clone = first.copy()
            self.assertFalse(clone.x_sn_segment_start)
            self.assertFalse(clone.x_sn_segment_end)

        with self.subTest('cancelled MO still occupies segment'):
            first.action_cancel()
            with self.assertRaises(ValidationError):
                self._create_mo(
                    x_sn_segment_start='126110004000',
                    x_sn_segment_end='126110004100')
