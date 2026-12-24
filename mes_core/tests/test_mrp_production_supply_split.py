# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Three-segment supply split on mrp.production component moves.

Three-step manufacturing (pbm_sam) with the ``WH: Pre-Production ->
Production`` rule set to ``mts_else_mto``: the component move keeps its
lineside source location and full demand, the rule reserves what the lineside
location owns and triggers a warehouse picking (Pick Components) for the gap.
The split fields expose, per component:

    mes_warehouse_supply_qty  uncancelled upstream picking demand
    mes_lineside_qty          share locked from lineside own stock
    mes_shortage_qty          uncovered demand (cancelled backorder, ...)

``mes_issued_sets_qty`` counts both the lineside share and the done picking
moves as material positioned for the shop floor.
"""

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionSupplySplit(TransactionCase):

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

    def _make_mo(self, lineside_qty, demand=10.0):
        """One-component MO (1 pc per unit) with the given lineside stock."""
        idx = len(self.env['mrp.production'].search([])) + 1
        component = self.env['product.product'].create({
            'name': f'Split Component {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        finished = self.env['product.product'].create({
            'name': f'Split Finished {idx}',
            'type': 'consu',
            'is_storable': True,
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': component.id,
                'product_qty': 1.0,
            })],
        })
        quants = [{'product_id': component.id,
                   'location_id': self.warehouse.lot_stock_id.id,
                   'quantity': 1000.0}]
        if lineside_qty > 0:
            quants.append({'product_id': component.id,
                           'location_id': self.warehouse.pbm_loc_id.id,
                           'quantity': lineside_qty})
        self.env['stock.quant'].create(quants)
        mo = self.env['mrp.production'].create({
            'product_id': finished.id,
            'bom_id': bom.id,
            'product_qty': demand,
        'date_start': fields.Datetime.now(),
        })
        return mo, component

    def _component_picking(self, mo):
        return mo.picking_ids.filtered(
            lambda p: p.picking_type_id == self.warehouse.pbm_type_id
            and p.state not in ('done', 'cancel'))

    def _assert_split(self, move, warehouse, lineside, shortage, status):
        self.assertEqual(move.mes_warehouse_supply_qty, warehouse)
        self.assertEqual(move.mes_lineside_qty, lineside)
        self.assertEqual(move.mes_shortage_qty, shortage)
        self.assertEqual(move.mes_supply_status, status)

    def _validate(self, picking, quantities):
        for move in picking.move_ids:
            move.quantity = quantities.get(move.product_id.id, 0.0)
            move.picked = True
        action = picking.button_validate()
        if isinstance(action, dict) and action.get('res_model') == 'stock.backorder.confirmation':
            self.env['stock.backorder.confirmation'].with_context(
                **action['context']
            ).create({}).process()

    def test_pure_warehouse_supply(self):
        """Lineside empty: full demand goes through the warehouse picking."""
        mo, component = self._make_mo(lineside_qty=0.0)
        mo.action_confirm()
        mo.action_pick_components()
        move = mo.move_raw_ids
        picking = self._component_picking(mo)
        self.assertTrue(picking, 'empty lineside should create a picking')
        self.assertEqual(picking.move_ids.product_uom_qty, 10.0)
        self._assert_split(move, 10.0, 0.0, 0.0, 'warehouse')
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)

        self._validate(picking, {component.id: 10.0})
        self._assert_split(move, 10.0, 0.0, 0.0, 'warehouse')
        self.assertEqual(mo.mes_issued_sets_qty, 10.0)

    def test_pure_lineside_supply(self):
        """Lineside covers everything: no picking at all, sets count directly."""
        mo, component = self._make_mo(lineside_qty=15.0)
        mo.action_confirm()
        result = mo.action_pick_components()
        self.assertEqual(result['tag'], 'display_notification')
        move = mo.move_raw_ids
        self.assertFalse(self._component_picking(mo), 'covered demand should not create a picking')
        self.assertFalse(mo.picking_ids)
        self._assert_split(move, 0.0, 10.0, 0.0, 'lineside')
        self.assertEqual(mo.mes_issued_sets_qty, 10.0)

    def test_mixed_supply(self):
        """Lineside partially covers: picking for the gap, both sources shown."""
        mo, component = self._make_mo(lineside_qty=4.0)
        mo.action_confirm()
        mo.action_pick_components()
        move = mo.move_raw_ids
        picking = self._component_picking(mo)
        self.assertEqual(picking.move_ids.product_uom_qty, 6.0)
        self._assert_split(move, 6.0, 4.0, 0.0, 'mixed')
        self.assertEqual(mo.mes_issued_sets_qty, 4.0)

        self._validate(picking, {component.id: 6.0})
        self._assert_split(move, 6.0, 4.0, 0.0, 'mixed')
        self.assertEqual(mo.mes_issued_sets_qty, 10.0)

    def test_overdelivered_picking_covers_demand(self):
        """Warehouse over-delivers (full reel vs smaller picking line).

        The shortage check must count the delivered quantity, not the picking
        demand: an over-delivered picking legitimately covers the demand, the
        raw move reserves the surplus from the lineside location it landed in,
        and the split must not report a phantom shortage (prod case
        MO/SMT/2612000020 / E.02.001.1017: demand 3500, picking line 504,
        4000 delivered).
        """
        mo, component = self._make_mo(lineside_qty=4.0)
        mo.action_confirm()
        mo.action_pick_components()
        move = mo.move_raw_ids
        picking = self._component_picking(mo)
        self.assertEqual(picking.move_ids.product_uom_qty, 6.0)

        # deliver the full reel instead of the picked 6
        self._validate(picking, {component.id: 10.0})
        self._assert_split(move, 6.0, 0.0, 0.0, 'warehouse')
        self.assertEqual(mo.mes_issued_sets_qty, 10.0)

    def test_cancelled_backorder_creates_shortage(self):
        """Partial picking with the backorder cancelled leaves a visible gap."""
        mo, component = self._make_mo(lineside_qty=0.0)
        mo.action_confirm()
        mo.action_pick_components()
        move = mo.move_raw_ids
        picking = self._component_picking(mo)
        self._validate(picking, {component.id: 6.0})
        backorder = self._component_picking(mo)
        self.assertTrue(backorder, 'a backorder should remain for the missing 4')
        backorder.action_cancel()

        self._assert_split(move, 6.0, 0.0, 4.0, 'shortage')
        self.assertEqual(mo.mes_issued_sets_qty, 6.0)

    def test_draft_mo_stays_pending(self):
        """Unconfirmed MO: no split, everything pending (no false lineside)."""
        mo, component = self._make_mo(lineside_qty=8.0)
        move = mo.move_raw_ids
        self.assertEqual(move.state, 'draft')
        self._assert_split(move, 0.0, 0.0, 0.0, 'pending')
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)

    def test_one_step_mo_has_no_split(self):
        """One-step compatibility: no supply chain, no split, sets stay 0."""
        # Going back to one step archives the Pre-Production locations, which
        # stock refuses while they hold stock. The shared database may carry
        # committed lineside stock (manual testing): skip stock's own guard
        # flag, the test transaction rolls everything back anyway.
        self.warehouse.with_context(do_not_check_quant=True).write({
            'manufacture_steps': 'mrp_one_step',
        })
        mo, component = self._make_mo(lineside_qty=8.0)
        mo.action_confirm()
        result = mo.action_pick_components()
        self.assertEqual(result['tag'], 'display_notification')
        move = mo.move_raw_ids
        self.assertFalse(move.move_orig_ids)
        self._assert_split(move, 0.0, 0.0, 0.0, 'pending')
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)
        self.warehouse.manufacture_steps = 'pbm_sam'
