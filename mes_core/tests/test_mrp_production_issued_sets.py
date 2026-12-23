# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Issued Material Sets column (mrp.production.mes_issued_sets_qty).

Short-board sets over the components actually issued to the shop floor via the
two-step (Pick Components) supply picking:
    sets = min over components of floor(done supply qty / demand * mo.product_qty)

MO 500 pcs, component A per-unit 4 (demand 2000), component B per-unit 1
(demand 500):
- nothing issued                 -> 0
- A issued 2000, B not issued    -> 0 (B is the short board)
- A issued 5000 (whole reel), B issued 500 -> 500 (B still the short board)
- partial issue (half of B)      -> 250
"""

from odoo import fields
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionIssuedSets(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # manufacture_steps (pbm) is guarded by the advanced locations group
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        # 'pbm' archives the Post-Production location, which stock refuses
        # while it holds stock committed in the shared database (manual
        # testing): skip stock's own guard flag, tests roll back anyway.
        cls.warehouse.with_context(do_not_check_quant=True).write({
            'manufacture_steps': 'pbm',
        })
        # This class covers the standard chained two-step flow (picking moves
        # linked through move_orig_ids). The database-wide "Pre-Production ->
        # Production" rule may be configured as mts_else_mto (lineside split,
        # covered by TestMrpProductionSupplySplit), which breaks that linkage:
        # restore the warehouse default procure method for isolation.
        cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1).procure_method = 'make_to_order'

        cls.component_a = cls.env['product.product'].create({
            'name': 'Sets Component A (reel)',
            'type': 'consu',
            'is_storable': True,
        })
        cls.component_b = cls.env['product.product'].create({
            'name': 'Sets Component B (tray)',
            'type': 'consu',
            'is_storable': True,
        })
        cls.finished = cls.env['product.product'].create({
            'name': 'Sets Finished Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.component_a.id,
                    'product_qty': 4.0,
                }),
                fields.Command.create({
                    'product_id': cls.component_b.id,
                    'product_qty': 1.0,
                }),
            ],
        })
        # Stock both components so the supply picking can be validated.
        stock_location = cls.warehouse.lot_stock_id
        cls.env['stock.quant'].create([
            {'product_id': cls.component_a.id, 'location_id': stock_location.id, 'quantity': 100000.0},
            {'product_id': cls.component_b.id, 'location_id': stock_location.id, 'quantity': 100000.0},
        ])

    def _create_mo(self, qty=500.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': qty,
        'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        mo.action_pick_components()
        return mo

    def _picking_of(self, mo):
        """Supply (Pick Components) picking of the MO, reserved when stock exists."""
        picking = mo.move_raw_ids.move_orig_ids.picking_id
        self.assertTrue(picking, 'two-step manufacturing should create a component picking')
        self.assertIn(picking.state, ('confirm', 'assigned'))
        return picking

    def _validate(self, picking, quantities):
        """Set done quantities per component then validate, creating a backorder
        for the remainder when quantities fall short of the demand."""
        for move in picking.move_ids:
            move.quantity = quantities.get(move.product_id.id, 0.0)
            move.picked = True
        action = picking.button_validate()
        if isinstance(action, dict) and action.get('res_model') == 'stock.backorder.confirmation':
            self.env['stock.backorder.confirmation'].with_context(
                **action['context']
            ).create({}).process()

    def test_nothing_issued_reads_zero(self):
        mo = self._create_mo()
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)

    def test_one_component_missing_keeps_zero(self):
        mo = self._create_mo()
        picking = self._picking_of(mo)
        # issue the full demand of A (2000), leave B untouched
        self._validate(picking, {self.component_a.id: 2000.0})
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)

    def test_short_board_wins(self):
        mo = self._create_mo()
        picking = self._picking_of(mo)
        # A issued a whole reel (5000 -> would support 1250 sets),
        # B issued exactly its demand (500 -> 500 sets): B wins.
        self._validate(picking, {
            self.component_a.id: 5000.0,
            self.component_b.id: 500.0,
        })
        self.assertEqual(mo.mes_issued_sets_qty, 500.0)

    def test_partial_issue_floors(self):
        mo = self._create_mo()
        picking = self._picking_of(mo)
        # both at half their demand -> 250 sets each, floor keeps integers
        self._validate(picking, {
            self.component_a.id: 1000.0,
            self.component_b.id: 250.0,
        })
        self.assertEqual(mo.mes_issued_sets_qty, 250.0)

    def test_partial_ratio_floors_down(self):
        mo = self._create_mo()
        picking = self._picking_of(mo)
        # A: 1333/2000 of the demand -> 333.25 sets -> 333; B: full 500
        self._validate(picking, {
            self.component_a.id: 1333.0,
            self.component_b.id: 500.0,
        })
        self.assertEqual(mo.mes_issued_sets_qty, 333.0)

    def test_mo_without_supply_picking_reads_zero(self):
        """One-step MOs (no component picking) read 0 until consumption is posted."""
        # Same as the supply split suite: archiving the Pre-Production and
        # Post-Production locations is refused while they hold stock
        # committed in the shared database, skip stock's guard flag for the
        # step switches (both leave the two-step setup).
        self.warehouse.with_context(do_not_check_quant=True).write({
            'manufacture_steps': 'mrp_one_step',
        })
        mo = self._create_mo()
        self.assertFalse(mo.move_raw_ids.move_orig_ids)
        self.assertEqual(mo.mes_issued_sets_qty, 0.0)
        self.warehouse.with_context(do_not_check_quant=True).write({
            'manufacture_steps': 'pbm',
        })
