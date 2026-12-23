# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Sync Pick Components on mrp.production.

Deleting or shrinking components on a confirmed order leaves the upstream
Pick Components picking untouched (native write() never adjusts the
picking moves). The ``action_sync_pick_components`` button reconciles it:

* a line whose component disappeared     -> unreserve + cancel;
* a line above the remaining demand      -> unreserve + shrink;
* a whole picking whose lines all went   -> picking state flips to cancelled;
* a line already picked (barcode)        -> blocks the sync with an error;
* a line holding a mere reservation      -> unreserved, then cancelled/shrunk;
* a sibling order of the same production
  group                                 -> keeps its own picking and lines
  (pickings are split per order).
"""

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionPickSync(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # manufacture_steps (pbm_sam) is guarded by the advanced locations group
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        # "WH: Pre-Production -> Production" as mts_else_mto: picking moves
        # are created unlinked (no move_dest_ids), like the production DB.
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

    def _make_mo(self, component_count=1, demand=10.0, stock_qty=0.0, confirm=True,
                 component=None):
        """Manufacturing order with unique components (1 pc per unit).

        ``stock_qty`` puts goods in WH/Stock so the picking lines get
        reserved (quantity > 0); without it the lines stay unreserved,
        which is the path the sync may freely cancel or shrink. Pass
        ``component`` to share an existing component product between
        orders (merged production group scenario).
        """
        idx = len(self.env['mrp.production'].search([])) + 1
        if component:
            components = component
        else:
            components = self.env['product.product'].create([{
                'name': f'Pick Sync Component {idx}-{pos}',
                'type': 'consu',
                'is_storable': True,
            } for pos in range(component_count)])
        finished = self.env['product.product'].create({
            'name': f'Pick Sync Finished {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': comp.id,
                'product_qty': 1.0,
            }) for comp in components],
        })
        if stock_qty:
            self.env['stock.quant'].create([{
                'product_id': comp.id,
                'location_id': self.warehouse.lot_stock_id.id,
                'quantity': stock_qty,
            } for comp in components])
        mo = self.env['mrp.production'].create({
            'product_id': finished.id,
            'bom_id': bom.id,
            'product_qty': demand,
        'date_start': fields.Datetime.now(),
        })
        if confirm:
            mo.action_confirm()
            mo.action_pick_components()
        return mo, components

    def _component_picking(self, mo):
        return mo.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
            and p.state not in ('done', 'cancel'))

    def _pick_move(self, picking, product):
        return picking.move_ids.filtered(lambda m: m.product_id == product)

    def _has_chatter(self, record, needle):
        return any(needle in (message.body or '') for message in record.message_ids)

    def test_deleted_component_cancels_line_and_picking(self):
        """Last component deleted: its line is cancelled, picking flips to cancelled."""
        mo, components = self._make_mo()
        picking = self._component_picking(mo)
        self.assertEqual(len(picking.move_ids), 1)
        self.assertEqual(picking.move_ids.quantity, 0.0, 'no stock: line unreserved')

        mo.write({'move_raw_ids': [fields.Command.delete(mo.move_raw_ids.id)]})
        self.assertFalse(mo.move_raw_ids)

        result = mo.action_sync_pick_components()
        self.assertEqual(picking.move_ids.state, 'cancel')
        self.assertEqual(picking.state, 'cancel')
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(result['params']['type'], 'success')
        self.assertIn('1 line(s) cancelled', result['params']['message'])
        self.assertTrue(self._has_chatter(mo, 'Sync Pick Components'))
        self.assertTrue(self._has_chatter(picking, 'Sync Pick Components'))

    def test_deleted_one_of_two_components_keeps_other_line(self):
        """One of two components deleted: only its line goes, picking stays."""
        mo, (comp1, comp2) = self._make_mo(component_count=2)
        picking = self._component_picking(mo)
        self.assertEqual(len(picking.move_ids), 2)

        removed = mo.move_raw_ids.filtered(lambda m: m.product_id == comp2)
        mo.write({'move_raw_ids': [fields.Command.delete(removed.id)]})

        mo.action_sync_pick_components()
        self.assertEqual(self._pick_move(picking, comp2).state, 'cancel')
        self.assertEqual(self._pick_move(picking, comp1).state, 'confirmed')
        self.assertNotEqual(picking.state, 'cancel')

    def test_reduced_component_shrinks_unreserved_line(self):
        """Drifted line above the remaining demand: shrunk back (10 -> 6).

        Native Odoo already propagates component quantity edits to the
        picking moves; the shrink branch is the safety net for states the
        native propagation never sees. Simulate such a drift by re-raising
        the picking line demand after the native propagation shrank it.
        """
        mo, components = self._make_mo()
        picking = self._component_picking(mo)
        move = picking.move_ids
        self.assertEqual(move.quantity, 0.0, 'no stock: line unreserved')

        mo.move_raw_ids.product_uom_qty = 6.0
        self.assertEqual(move.product_uom_qty, 6.0,
                         'native propagation shrinks the picking line')
        move.product_uom_qty = 10.0  # simulate drift (e.g. manual edit)

        result = mo.action_sync_pick_components()
        self.assertEqual(move.product_uom_qty, 6.0)
        self.assertEqual(move.state, 'confirmed')
        self.assertEqual(result['params']['type'], 'success')
        self.assertIn('1 line(s) reduced', result['params']['message'])
        self.assertTrue(self._has_chatter(picking, 'reduced'))

    def test_reserved_line_is_unreserved_then_cancelled(self):
        """Reserved (quantity > 0) line does not block: unreserved and cancelled.

        A reservation is a system-side lock, not physical goods: deleting
        the component releases the lock (goods back to available) and
        cancels the line, instead of raising like a barcode-picked line.
        """
        mo, components = self._make_mo(stock_qty=1000.0)
        picking = self._component_picking(mo)
        self.assertGreater(picking.move_ids.quantity, 0.0, 'line reserved')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', components.id),
            ('location_id', '=', self.warehouse.lot_stock_id.id),
        ])
        self.assertGreater(quant.reserved_quantity, 0.0, 'quant locked')

        mo.write({'move_raw_ids': [fields.Command.delete(mo.move_raw_ids.id)]})
        result = mo.action_sync_pick_components()

        self.assertEqual(picking.move_ids.state, 'cancel')
        self.assertEqual(picking.state, 'cancel')
        self.assertEqual(quant.reserved_quantity, 0.0,
                         'reservation released back to available stock')
        self.assertIn('1 line(s) cancelled', result['params']['message'])

    def test_picked_flag_blocks_sync(self):
        """Barcode-picked flag blocks the sync even without reservation."""
        mo, components = self._make_mo()
        picking = self._component_picking(mo)
        picking.move_ids.picked = True

        mo.write({'move_raw_ids': [fields.Command.delete(mo.move_raw_ids.id)]})
        with self.assertRaises(UserError):
            mo.action_sync_pick_components()
        self.assertEqual(picking.move_ids.state, 'confirmed')

    def test_no_drift_reports_nothing_to_do(self):
        """No drift: informative notification, no move touched, no chatter."""
        mo, components = self._make_mo()
        picking = self._component_picking(mo)
        before = picking.move_ids.read(['state', 'product_uom_qty'])
        message_count = len(mo.message_ids)

        result = mo.action_sync_pick_components()
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(result['params']['type'], 'warning')
        self.assertEqual(picking.move_ids.read(['state', 'product_uom_qty']), before)
        self.assertEqual(len(mo.message_ids), message_count)

    def test_sibling_order_picking_untouched(self):
        """Sibling order of the group keeps its own picking untouched.

        Two orders of the same production group consuming the SAME
        component each get their own Pick Components picking (supply moves
        are tagged with their order). Deleting the component on one order
        cancels the line of its own picking only; the sibling's transfer
        and its lines stay untouched.
        """
        mo1, comps1 = self._make_mo()
        mo2, comps2 = self._make_mo(component=comps1)
        old_group = mo2.production_group_id
        mo2.production_group_id = mo1.production_group_id
        # mirror the native MO merge: stock moves follow the new group
        self.env['stock.move'].search([
            ('production_group_id', '=', old_group.id),
        ]).production_group_id = mo1.production_group_id.id
        # picking_ids is a non-stored compute only invalidated on state
        # changes; the manual group surgery above needs a fresh read.
        mo1.invalidate_recordset()
        mo2.invalidate_recordset()
        # Each order only sees the transfer carrying its own supply moves,
        # never the sibling's (per-order attribution, not the group's).
        self.assertEqual(mo1.picking_ids.move_ids.mes_supply_production_id, mo1)
        self.assertEqual(len(mo1.picking_ids), 1, 'one picking per order')
        self.assertEqual(mo2.picking_ids.move_ids.mes_supply_production_id, mo2)

        mo1.write({'move_raw_ids': [fields.Command.delete(mo1.move_raw_ids.id)]})
        mo1.action_sync_pick_components()
        mo1_picking = mo1.picking_ids.filtered(
            lambda p: p.move_ids.mes_supply_production_id == mo1)
        mo2_picking = mo2.picking_ids.filtered(
            lambda p: p.move_ids.mes_supply_production_id == mo2)
        self.assertTrue(mo2_picking, 'the sibling order keeps its transfer')
        for move in mo1_picking.move_ids:
            self.assertEqual(move.state, 'cancel',
                             'the order own line is cancelled')
        for move in mo2_picking.move_ids:
            self.assertNotEqual(move.state, 'cancel',
                                'the sibling order lines stay alive')

    def test_draft_mo_refuses_sync(self):
        """Guard: the button logic refuses orders outside confirmed/progress."""
        mo, components = self._make_mo(confirm=False)
        with self.assertRaises(UserError):
            mo.action_sync_pick_components()
