# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Deferred Pick Components on mrp.production.

Confirming a manufacturing order no longer creates the component supply
(Pick Components) transfer: the order is flagged
``mes_pick_components_deferred`` and ``stock.rule.run`` drops its component
procurements. The ``action_pick_components`` button re-runs the native
procurement on demand:

* confirmation alone                  -> no transfer, flag set;
* button on lineside gap              -> transfer for the uncovered qty;
* button when fully lineside covered  -> notification, nothing created;
* quantity edits before the button    -> no transfer (still deferred);
* quantity edits after the button     -> native propagation resumes;
* button with a pending transfer      -> opens it, no duplicate demand;
* transfer cancelled                   -> button re-creates it;
* confirm after a partial split       -> deferred too (draft unflagged
  siblings of the production group must not break the deferral).
"""

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionPickDefer(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # manufacture_steps (pbm_sam) is guarded by the advanced locations group
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        # "WH: Pre-Production -> Production": take from lineside stock first,
        # trigger the warehouse picking (Pick Components) for the gap.
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

    def _make_mo(self, lineside_qty=0.0, demand=10.0, confirm=True):
        """One-component MO (1 pc per unit) with the given lineside stock."""
        idx = len(self.env['mrp.production'].search([])) + 1
        self.component = self.env['product.product'].create({
            'name': f'Pick Defer Component {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        finished = self.env['product.product'].create({
            'name': f'Pick Defer Finished {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': self.component.id,
                'product_qty': 1.0,
            })],
        })
        quants = [{'product_id': self.component.id,
                   'location_id': self.warehouse.lot_stock_id.id,
                   'quantity': 1000.0}]
        if lineside_qty > 0:
            quants.append({'product_id': self.component.id,
                           'location_id': self.warehouse.pbm_loc_id.id,
                           'quantity': lineside_qty})
        self.env['stock.quant'].create(quants)
        mo = self.env['mrp.production'].create({
            'product_id': finished.id,
            'bom_id': bom.id,
            'product_qty': demand,
        'date_start': fields.Datetime.now(),
        })
        if confirm:
            mo.action_confirm()
        return mo

    def _component_picking(self, mo):
        return mo.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
            and p.state not in ('done', 'cancel'))

    def test_confirmation_creates_no_supply_picking(self):
        """Confirming alone leaves the transfer uncreated and the flag set."""
        mo = self._make_mo()
        self.assertTrue(mo.mes_pick_components_deferred,
                        'confirmation must defer the supply transfer')
        self.assertFalse(mo.picking_ids, 'no transfer at confirmation')
        self.assertEqual(mo.state, 'confirmed')

    def test_button_creates_transfer_for_the_gap(self):
        """Button creates the transfer for the uncovered demand only."""
        mo = self._make_mo(lineside_qty=4.0)
        result = mo.action_pick_components()
        self.assertEqual(mo.mes_pick_components_deferred, False)
        picking = self._component_picking(mo)
        self.assertTrue(picking, 'the button must create the transfer')
        self.assertEqual(picking.picking_type_id, self.warehouse.pbm_type_id)
        self.assertEqual(picking.move_ids.product_uom_qty, 6.0,
                         'only the gap beyond lineside stock is picked')
        move = mo.move_raw_ids
        self.assertEqual(move.mes_warehouse_supply_qty, 6.0)
        self.assertEqual(move.mes_lineside_qty, 4.0)
        self.assertEqual(move.mes_shortage_qty, 0.0)
        self.assertEqual(result['res_model'], 'stock.picking')
        self.assertEqual(result['res_id'], picking.id)

    def test_button_notifies_when_lineside_covers_everything(self):
        """Fully covered demand: informative notification, no transfer."""
        mo = self._make_mo(lineside_qty=15.0)
        result = mo.action_pick_components()
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(result['params']['type'], 'info')
        self.assertFalse(mo.picking_ids)
        self.assertEqual(mo.mes_pick_components_deferred, False)

    def test_quantity_edit_before_button_stays_deferred(self):
        """Editing components while deferred creates no transfer."""
        mo = self._make_mo()
        mo.move_raw_ids.product_uom_qty = 12.0
        self.assertFalse(mo.picking_ids,
                         'quantity edits must not create the deferred transfer')
        self.assertTrue(mo.mes_pick_components_deferred)
        # the button then covers the full new demand
        mo.action_pick_components()
        picking = self._component_picking(mo)
        self.assertEqual(picking.move_ids.product_uom_qty, 12.0)

    def test_quantity_edit_after_button_propagates_natively(self):
        """After the button, native propagation to the transfer resumes."""
        mo = self._make_mo()
        mo.action_pick_components()
        picking = self._component_picking(mo)
        mo.move_raw_ids.product_uom_qty = 12.0
        self.assertEqual(picking.move_ids.product_uom_qty, 12.0,
                         'native propagation grows the transfer line')

    def test_button_with_pending_transfer_opens_it(self):
        """Clicking again while a transfer is pending opens it, no duplicate."""
        mo = self._make_mo()
        mo.action_pick_components()
        picking = self._component_picking(mo)
        result = mo.action_pick_components()
        self.assertEqual(result['res_model'], 'stock.picking')
        self.assertEqual(result['res_id'], picking.id)
        self.assertEqual(picking.move_ids.product_uom_qty, 10.0,
                         'no extra demand must be triggered')
        self.assertEqual(len(mo.picking_ids), 1)

    def test_button_recreates_cancelled_transfer(self):
        """A cancelled transfer can be requested again with the button."""
        mo = self._make_mo()
        mo.action_pick_components()
        first = self._component_picking(mo)
        first.action_cancel()
        self.assertFalse(self._component_picking(mo))
        mo.action_pick_components()
        second = self._component_picking(mo)
        self.assertTrue(second, 'the button must re-create the transfer')
        self.assertNotEqual(second.id, first.id)
        self.assertEqual(second.move_ids.product_uom_qty, 10.0)

    def test_draft_mo_refuses_button(self):
        """Guard: the button refuses orders outside confirmed/progress."""
        mo = self._make_mo(confirm=False)
        with self.assertRaises(UserError):
            mo.action_pick_components()

    def test_confirmation_after_partial_split_stays_deferred(self):
        """Confirming one split child defers despite draft siblings.

        A partial split keeps the original order and the other children in
        draft state inside the same production group. Those unflagged draft
        siblings must not break the group-level deferral: confirming one
        child must not auto-create the supply transfer.
        """
        mo = self._make_mo(confirm=False)
        productions = mo._split_productions({mo: [4.0, 6.0]})
        # split children do not inherit the planned start (date_start is
        # copy=False in core): fill it in before confirming them
        (productions - mo).write({'date_start': fields.Datetime.now()})
        backorder = (productions - mo)[0]
        self.assertEqual(mo.state, 'draft')
        self.assertEqual(backorder.state, 'draft')
        self.assertEqual(len(mo.production_group_id.production_ids), 2)
        # Confirm one child of the group: no transfer may appear.
        backorder.action_confirm()
        self.assertTrue(backorder.mes_pick_components_deferred)
        self.assertFalse(backorder.picking_ids,
                         'confirming a split child must not create the supply transfer')
        self.assertFalse(self._component_picking(backorder))

    def test_split_children_get_separate_pickings(self):
        """After a split, each order gets its own Pick Components transfer.

        MO0001 (qty 4) and its split child (qty 6) share the production
        group, but the Pick Components button must create one transfer per
        order, whatever the state of the sibling's transfer.
        """
        mo = self._make_mo(confirm=False)
        productions = mo._split_productions({mo: [4.0, 6.0]})
        # split children do not inherit the planned start (date_start is
        # copy=False in core): fill it in before confirming them
        (productions - mo).write({'date_start': fields.Datetime.now()})
        backorder = (productions - mo)[0]
        mo.action_confirm()
        backorder.action_confirm()

        mo.action_pick_components()
        picking_mo = mo._mes_pending_supply_pickings()
        self.assertEqual(len(picking_mo), 1, 'one transfer for the order')
        self.assertEqual(picking_mo.move_ids.product_uom_qty, 4.0)
        self.assertEqual(picking_mo.move_ids.mes_supply_production_id, mo)
        # The split child has no pending transfer of its own yet.
        self.assertFalse(backorder._mes_pending_supply_pickings())

        # Sibling transfer is pending: the child still gets its own.
        result = backorder.action_pick_components()
        picking_child = backorder._mes_pending_supply_pickings()
        self.assertEqual(len(picking_child), 1)
        self.assertNotIn(picking_child.id, picking_mo.ids,
                         'the split child must not reuse the sibling picking')
        self.assertEqual(picking_child.move_ids.product_uom_qty, 6.0)
        self.assertEqual(picking_child.move_ids.mes_supply_production_id,
                         backorder)
        self.assertEqual(result['res_id'], picking_child.id)

        # Both transfers coexist, one per order, and each order only sees
        # its own behind the smart button (per-order attribution).
        mo.invalidate_recordset()
        backorder.invalidate_recordset()
        self.assertEqual(mo.picking_ids, picking_mo,
                         'the original order sees only its own transfer')
        self.assertEqual(backorder.picking_ids, picking_child,
                         'the split child sees only its own transfer')
        self.assertEqual(mo._mes_pending_supply_pickings(), picking_mo,
                         'the original order still sees only its own')
