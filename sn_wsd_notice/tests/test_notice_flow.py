from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestNoticeFlow(TransactionCase):
    """Delivery and transfer notices, from the order details to the sheet."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.company
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.keeper = cls.env['res.users'].create({
            'name': 'Notice Keeper',
            'login': 'notice_keeper',
            'group_ids': [Command.set([
                cls.env.ref('base.group_user').id,
                cls.env.ref('stock.group_stock_user').id,
            ])],
        })
        cls.company.sn_notice_keeper_id = cls.keeper
        cls.partner = cls.env['res.partner'].create({
            'name': 'Notice Customer',
            'sn_delivery_code': 'KS-01',
            'sn_delivery_address': 'Foshan, Guangdong, Building 3',
        })
        cls.product_a = cls.env['product.product'].create({
            'name': 'Notice Material A',
            'default_code': 'NOT-A',
            'is_storable': True,
        })
        cls.product_b = cls.env['product.product'].create({
            'name': 'Notice Material B',
            'default_code': 'NOT-B',
            'is_storable': True,
        })
        cls.env['stock.quant']._update_available_quantity(
            cls.product_a, cls.stock_location, 100.0)
        cls.env['stock.quant']._update_available_quantity(
            cls.product_b, cls.stock_location, 100.0)

    def _create_order(self, lines):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({
                'product_id': product.id,
                'product_uom_qty': quantity,
                'price_unit': 10.0,
            }) for product, quantity in lines],
        })
        order.action_confirm()
        self.assertEqual(order.state, 'sale')
        return order

    def test_delivery_notice_merges_deliveries(self):
        """One notice ships the lines of two delivery orders at once."""
        order_a = self._create_order([(self.product_a, 10.0)])
        order_b = self._create_order([(self.product_b, 5.0)])
        sale_lines = order_a.order_line | order_b.order_line
        self.assertEqual(len(sale_lines), 2)
        # Nothing reached the warehouse yet: the two lines wait on the filter.
        self.assertEqual(order_a.order_line.sn_notice_qty, 0.0)
        self.assertEqual(order_b.order_line.sn_notice_qty, 0.0)
        self.assertTrue(order_a.order_line.sn_notice_pending)
        self.assertTrue(order_b.order_line.sn_notice_pending)

        action = sale_lines.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        defaults = wizard_model.default_get(['line_ids'])
        wizard = wizard_model.create(defaults)
        self.assertEqual(wizard.keeper_user_id, self.keeper)
        self.assertEqual(len(wizard.line_ids), 2)
        notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        self.assertEqual(notice.state, 'draft')
        self.assertEqual(notice.partner_id, self.partner)
        self.assertEqual(notice.sn_delivery_code, 'KS-01')
        self.assertEqual(notice.sn_delivery_address,
                         'Foshan, Guangdong, Building 3')
        self.assertEqual(len(notice.picking_ids), 2)

        notice.action_confirm()
        self.assertEqual(notice.state, 'confirmed')
        self.assertEqual(len(notice.activity_ids), 1)
        # The notice is sent: the quantities are read on the order lines and
        # the lines leave the pending filter.
        self.assertEqual(order_a.order_line.sn_notice_qty, 10.0)
        self.assertEqual(order_b.order_line.sn_notice_qty, 5.0)
        self.assertFalse(order_a.order_line.sn_notice_pending)
        self.assertFalse(order_b.order_line.sn_notice_pending)

        # The keeper ships four of the ten materials of the first delivery.
        first_line = notice.line_ids.filtered(
            lambda line: line.product_id == self.product_a)
        first_line.quantity = 4.0
        notice.action_validate()
        self.assertEqual(notice.state, 'validated')

        pickings = notice.picking_ids
        self.assertTrue(all(picking.state == 'done' for picking in pickings))
        self.assertEqual(first_line.done_quantity, 4.0)

        # The demand the notice did not carry stays on a backorder.
        backorders = self.env['stock.picking'].search([
            ('backorder_id', 'in', pickings.ids),
        ])
        self.assertEqual(len(backorders), 1)
        backorder_move = backorders.move_ids.filtered(
            lambda move: move.product_id == self.product_a)
        self.assertEqual(backorder_move.product_uom_qty, 6.0)
        self.assertEqual(order_a.order_line.qty_delivered, 4.0)

        # Four of the ten were sent: the line is back on the pending filter
        # with the six left on the backorder, the second line is fully sent.
        self.assertEqual(order_a.order_line.sn_notice_qty, 4.0)
        self.assertTrue(order_a.order_line.sn_notice_pending)
        self.assertEqual(order_b.order_line.sn_notice_qty, 5.0)
        self.assertFalse(order_b.order_line.sn_notice_pending)

        rows = notice._sn_get_prn_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row['delivery'] for row in rows}), 2)

        from odoo.addons.sn_wsd_notice.report.delivery_notice_prn import (
            render_delivery_notices)
        data = render_delivery_notices(notice)
        self.assertTrue(data.startswith(b'\x1b@'))
        self.assertGreater(len(data), 1000)

    def test_transfer_notice_creates_and_validates_transfer(self):
        """The transfer notice creates its internal transfer and validates it."""
        order = self._create_order([(self.product_a, 3.0)])
        workshop = self.env['stock.location'].create({
            'name': 'Notice Workshop',
            'usage': 'internal',
            'location_id': self.warehouse.view_location_id.id,
        })
        action = order.order_line.action_sn_create_transfer_notice()
        wizard_model = self.env['sn.transfer.notice.wizard'].with_context(
            **action['context'])
        defaults = wizard_model.default_get([
            'line_ids', 'source_location_id'])
        self.assertEqual(defaults.get('source_location_id'),
                         self.stock_location.id)
        wizard = wizard_model.create({
            'destination_location_id': workshop.id,
            **defaults,
        })
        self.assertEqual(wizard.keeper_user_id, self.keeper)
        self.assertEqual(len(wizard.line_ids), 1)
        notice = self.env['sn.transfer.notice'].browse(
            wizard.action_create()['res_id'])
        self.assertEqual(notice.source_location_id, self.stock_location)
        self.assertEqual(notice.destination_location_id, workshop)
        self.assertFalse(notice.picking_ids)

        notice.action_confirm()
        self.assertEqual(notice.state, 'confirmed')
        self.assertEqual(len(notice.picking_ids), 1)
        picking = notice.picking_ids
        self.assertEqual(picking.state, 'assigned')
        self.assertEqual(picking.location_id, self.stock_location)
        self.assertEqual(picking.location_dest_id, workshop)

        notice.line_ids.quantity = 2.0
        notice.action_validate()
        self.assertEqual(notice.state, 'validated')
        self.assertEqual(picking.state, 'done')
        self.assertEqual(notice.line_ids.done_quantity, 2.0)
        self.assertEqual(
            self.env['stock.quant']._get_available_quantity(
                self.product_a, workshop), 2.0)

        from odoo.addons.sn_wsd_notice.report.transfer_notice_prn import (
            render_transfer_notices)
        data = render_transfer_notices(notice)
        self.assertTrue(data.startswith(b'\x1b@'))
        self.assertGreater(len(data), 1000)

    def test_transfer_notice_cancel_cancels_transfer(self):
        """Cancelling a sent transfer notice cancels the transfer it created."""
        order = self._create_order([(self.product_b, 2.0)])
        workshop = self.env['stock.location'].create({
            'name': 'Notice Workshop 2',
            'usage': 'internal',
            'location_id': self.warehouse.view_location_id.id,
        })
        notice = self.env['sn.transfer.notice'].create({
            'company_id': self.company.id,
            'warehouse_id': self.warehouse.id,
            'keeper_user_id': self.env.user.id,
            'source_location_id': self.stock_location.id,
            'destination_location_id': workshop.id,
            'line_ids': [Command.create({
                'sale_line_id': order.order_line.id,
                'product_id': self.product_b.id,
                'product_uom_id': self.product_b.uom_id.id,
                'quantity': 2.0,
            })],
        })
        notice.action_confirm()
        picking = notice.picking_ids
        notice.action_cancel()
        self.assertEqual(notice.state, 'cancel')
        self.assertEqual(picking.state, 'cancel')

    def test_a_delivery_is_carried_by_one_notice(self):
        """The same delivery cannot be on two open notices."""
        order = self._create_order([(self.product_a, 2.0)])
        sale_line = order.order_line
        action = sale_line.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        defaults = wizard_model.default_get(['line_ids'])
        wizard = wizard_model.create({
            'keeper_user_id': self.env.user.id,
            **defaults,
        })
        wizard.action_create()
        # The delivery move is claimed: the second wizard has no line left.
        wizard2 = wizard_model.create({
            'keeper_user_id': self.env.user.id,
            **wizard_model.default_get(['line_ids']),
        })
        self.assertFalse(wizard2.line_ids)
        self.assertTrue(wizard2.warning)

    def test_partial_notice_splits_the_remaining_delivery(self):
        """A partial notice leaves the rest of the delivery to a second one."""
        order = self._create_order([(self.product_a, 30.0)])
        sale_line = order.order_line
        action = sale_line.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        self.assertEqual(len(wizard.line_ids), 1)
        wizard.line_ids.quantity = 10.0
        notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        first_move = notice.line_ids.move_id
        self.assertEqual(first_move.product_uom_qty, 30.0)
        notice.action_confirm()
        self.assertEqual(notice.state, 'confirmed')

        # The notice keeps the 10 it carries; the remaining 20 waits on a
        # backorder delivery so it can be notified on its own.
        self.assertEqual(first_move.product_uom_qty, 10.0)
        backorder = self.env['stock.picking'].search([
            ('backorder_id', '=', first_move.picking_id.id),
        ])
        self.assertEqual(len(backorder), 1)
        remainder_move = backorder.move_ids.filtered(
            lambda move: move.product_id == self.product_a)
        self.assertEqual(len(remainder_move), 1)
        self.assertEqual(remainder_move.product_uom_qty, 20.0)
        self.assertEqual(sale_line.sn_notice_qty, 10.0)
        self.assertTrue(sale_line.sn_notice_pending)

        action2 = sale_line.action_sn_create_delivery_notice()
        wizard_model2 = self.env['sn.delivery.notice.wizard'].with_context(
            **action2['context'])
        wizard2 = wizard_model2.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model2.default_get(['line_ids']),
        })
        self.assertEqual(len(wizard2.line_ids), 1)
        self.assertEqual(wizard2.line_ids.move_id, remainder_move)
        self.assertEqual(wizard2.line_ids.quantity, 20.0)
        notice2 = self.env['sn.delivery.notice'].browse(
            wizard2.action_create()['res_id'])
        notice2.action_confirm()
        self.assertEqual(notice2.state, 'confirmed')
        self.assertEqual(sale_line.sn_notice_qty, 30.0)
        self.assertFalse(sale_line.sn_notice_pending)

        notice.action_validate()
        notice2.action_validate()
        self.assertEqual(notice.state, 'validated')
        self.assertEqual(notice2.state, 'validated')
        self.assertEqual(sale_line.qty_delivered, 30.0)

    def test_order_button_preselects_pending_lines(self):
        """The order button opens the wizard on the lines left to notify."""
        order = self._create_order([
            (self.product_a, 10.0),
            (self.product_b, 5.0),
        ])
        action = order.action_sn_create_delivery_notice()
        self.assertEqual(action['res_model'], 'sn.delivery.notice.wizard')
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        self.assertEqual(len(wizard.line_ids), 2)
        self.assertEqual(
            set(wizard.line_ids.mapped('move_id.product_id').ids),
            {self.product_a.id, self.product_b.id})

        # Notifying all of product A leaves only product B to the next click.
        line_a = order.order_line.filtered(
            lambda line: line.product_id == self.product_a)
        action_a = line_a.action_sn_create_delivery_notice()
        wizard_a_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action_a['context'])
        wizard_a = wizard_a_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_a_model.default_get(['line_ids']),
        })
        self.env['sn.delivery.notice'].browse(
            wizard_a.action_create()['res_id']).action_confirm()
        self.assertFalse(line_a.sn_notice_pending)
        line_b = order.order_line - line_a
        self.assertTrue(line_b.sn_notice_pending)

        action_b = order.action_sn_create_delivery_notice()
        self.assertEqual(action_b['context']['default_sale_line_ids'],
                         line_b.ids)
        wizard_b_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action_b['context'])
        defaults_b = wizard_b_model.default_get(['line_ids'])
        self.assertEqual(len(defaults_b['line_ids']), 1)
        wizard_b = wizard_b_model.create({
            'keeper_user_id': self.keeper.id,
            **defaults_b,
        })
        self.assertEqual(wizard_b.line_ids.move_id.product_id,
                         self.product_b)
        self.assertEqual(wizard_b.line_ids.quantity, 5.0)
        self.env['sn.delivery.notice'].browse(
            wizard_b.action_create()['res_id']).action_confirm()

        with self.assertRaises(UserError):
            order.action_sn_create_delivery_notice()

    def test_cancelled_delivery_is_rebuilt_for_a_new_notice(self):
        """A cancelled backorder delivery still leaves a demand to notice."""
        order = self._create_order([(self.product_a, 10.0)])
        sale_line = order.order_line
        picking = order.picking_ids

        action = sale_line.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        wizard.line_ids.quantity = 4.0
        notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        notice.action_confirm()
        notice.action_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(sale_line.qty_delivered, 4.0)

        backorder = self.env['stock.picking'].search([
            ('backorder_id', '=', picking.id),
        ])
        self.assertEqual(len(backorder), 1)
        backorder.action_cancel()
        self.assertEqual(backorder.state, 'cancel')
        cancelled_move = backorder.move_ids
        self.assertEqual(cancelled_move.state, 'cancel')
        self.assertEqual(sale_line.qty_delivered, 4.0)
        self.assertEqual(sale_line.qty_to_deliver, 6.0)
        # The remaining demand stays on the notice filter even without an
        # open delivery move, so the order button can offer it again.
        self.assertTrue(sale_line.sn_notice_pending)

        action = order.action_sn_create_delivery_notice()
        self.assertEqual(
            action['context']['default_sale_line_ids'], sale_line.ids)
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        self.assertEqual(len(wizard.line_ids), 1)
        self.assertEqual(wizard.line_ids.quantity, 6.0)
        rebuilt_move = wizard.line_ids.move_id
        self.assertNotEqual(rebuilt_move, cancelled_move)
        self.assertNotIn(rebuilt_move.state, ('done', 'cancel'))
        self.assertTrue(sale_line.sn_notice_pending)

        notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        notice.action_confirm()
        notice.action_validate()
        self.assertEqual(notice.state, 'validated')
        self.assertEqual(sale_line.qty_delivered, 10.0)
        self.assertFalse(sale_line.sn_notice_pending)

    def test_sale_delivery_is_validated_only_from_its_notice(self):
        """A sale delivery cannot be validated directly from Inventory."""
        order = self._create_order([(self.product_a, 3.0)])
        sale_line = order.order_line
        picking = order.picking_ids
        move = picking.move_ids
        move.quantity = 3.0
        move.picked = True

        with self.assertRaises(UserError):
            picking.with_context(skip_backorder=True).button_validate()
        self.assertNotEqual(picking.state, 'done')

        action = sale_line.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        notice.action_confirm()
        # Even with the notice sent, the delivery is validated through it only.
        with self.assertRaises(UserError):
            picking.with_context(skip_backorder=True).button_validate()
        self.assertNotEqual(picking.state, 'done')

        notice.action_validate()
        self.assertEqual(notice.state, 'validated')
        self.assertEqual(picking.state, 'done')
        self.assertEqual(sale_line.qty_delivered, 3.0)

    def test_notice_groups_an_already_delivered_line(self):
        """A completed delivery may be recorded on the same notice."""
        order = self._create_order([
            (self.product_a, 3.0),
            (self.product_b, 2.0),
        ])
        line_a = order.order_line.filtered(
            lambda line: line.product_id == self.product_a)
        line_b = order.order_line - line_a
        action = line_a.action_sn_create_delivery_notice()
        wizard_model = self.env['sn.delivery.notice.wizard'].with_context(
            **action['context'])
        wizard = wizard_model.create({
            'keeper_user_id': self.keeper.id,
            **wizard_model.default_get(['line_ids']),
        })
        first_notice = self.env['sn.delivery.notice'].browse(
            wizard.action_create()['res_id'])
        first_notice.action_confirm()
        first_notice.action_validate()
        move_a = first_notice.line_ids.move_id
        self.assertEqual(move_a.state, 'done')
        move_b = line_b._sn_get_delivery_moves()
        self.assertEqual(len(move_b), 1)

        # One notice records the completed delivery and the one left to ship.
        notice = self.env['sn.delivery.notice'].create({
            'partner_id': self.partner.id,
            'company_id': self.company.id,
            'warehouse_id': self.warehouse.id,
            'keeper_user_id': self.keeper.id,
            'line_ids': [
                Command.create({
                    'sale_line_id': line_a.id,
                    'move_id': move_a.id,
                    'quantity': 3.0,
                }),
                Command.create({
                    'sale_line_id': line_b.id,
                    'move_id': move_b.id,
                    'quantity': 2.0,
                }),
            ],
        })
        notice.action_confirm()
        self.assertEqual(notice.state, 'confirmed')
        notice.action_validate()
        self.assertEqual(notice.state, 'validated')
        self.assertEqual(line_a.qty_delivered, 3.0)
        self.assertEqual(line_b.qty_delivered, 2.0)
