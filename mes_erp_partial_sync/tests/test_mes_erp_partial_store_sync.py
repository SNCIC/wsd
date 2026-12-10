# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Partial ERP sync on a single 3-step MO with store picking merge/split.

Covers the ``mes_erp_partial_sync`` flow on ``pbm_sam`` (3-step)
manufacturing with a lot-tracked finished product:

* partial batches post proportionally on the same MO (no backorder MO,
  MO stays ``progress``) and generate one store picking per lot;
* while the store picking stays unvalidated, consecutive batches
  accumulate on it under the same lot;
* validating the store picking closes the lot: the next batch opens a
  new picking with a new lot from the ``mes.finished.lot`` sequence;
* the final batch (``complete_mo``) closes the MO without double
  consumption and accumulates on the last picking;
* a manual ``lot_name`` forces a new store picking even while the
  previous one is unvalidated.
"""

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesErpPartialStoreSync(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # 3-step manufacturing (pbm_sam) is guarded by the advanced locations
        # group; keep the "Pre-Production -> Production" rule mts_else_mto
        # like the production database.
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

        cls.product = cls.env['product.product'].create({
            'name': 'Partial Sync Finished Board',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.component = cls.env['product.product'].create({
            'name': 'Partial Sync Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })

        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'Partial Sync SMT Station',
            'wc_type': 'station',
            'station_code': 'PSS-ST-SMT',
        })
        cls.wc_fct = cls.env['mrp.workcenter'].create({
            'name': 'Partial Sync FCT Station',
            'wc_type': 'station',
            'station_code': 'PSS-ST-FCT',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Partial Sync Route',
            'code': 'RT-PSSYNC',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc_smt.id])],
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'FCT',
            'name': 'FCT Test',
            'node_type': 'inspect',
            'workcenter_ids': [Command.set([cls.wc_fct.id])],
        })
        cls.env['mes.route.edge'].create([{
            'route_id': cls.route.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_fct.id,
            'condition_type': 'pass',
        }])
        cls.route.action_activate()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_mo(self, qty=100.0):
        """Confirmed 3-step MO whose components were picked to the lineside location."""
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()
        mo.action_pick_components()
        # feed the Pick Components picking and validate it so the raw moves
        # can actually consume from WH/Pre-Production
        self.env['stock.quant'].create({
            'product_id': self.component.id,
            'location_id': self.warehouse.lot_stock_id.id,
            'quantity': qty,
        })
        pbm = mo.picking_ids.filtered(lambda p: p.picking_type_id == self.warehouse.pbm_type_id)
        pbm.move_ids._action_assign()
        pbm.move_ids.picked = True
        pbm.button_validate()
        mo.invalidate_recordset()
        return mo

    def _pass_units(self, mo, count):
        """Generate ``count`` units and pass them through both route nodes."""
        units = mo.action_generate_mes_units(unit_type='pcba', qty=count)
        for unit in units:
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')
            unit.action_pass(self.node_fct, self.wc_fct, result='pass')
        self.assertTrue(all(u.state == 'done' for u in units))
        return units

    def _run_cron(self):
        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()

    def _store_pickings(self, mo):
        return mo._get_mes_pending_store_pickings().sorted(key=lambda p: p.id)

    def _raw_done_qty(self, mo):
        return sum(mo.move_raw_ids.filtered(lambda m: m.state == 'done').mapped('quantity'))

    def _finished_done_qty(self, mo):
        return sum(
            mo.move_finished_ids.filtered(
                lambda m: m.product_id == mo.product_id and m.state == 'done'
            ).mapped('quantity'))

    def _last_batch(self, mo):
        return self.env['mes.erp.sync.batch'].search(
            [('mo_id', '=', mo.id)], order='id desc', limit=1)

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    def test_01_partial_batch_posts_on_single_mo_and_creates_store_picking(self):
        """30/100 done: one MO kept open, 30% raw consumed, one store picking
        with LOT-1 and the 30 units linked to that lot."""
        mo = self._make_mo(100.0)
        units = self._pass_units(mo, 30)

        self._run_cron()
        mo.invalidate_recordset()

        batch = self._last_batch(mo)
        self.assertTrue(batch)
        self.assertEqual(batch.sync_mode, 'partial')
        self.assertEqual(batch.state, 'synced')
        self.assertTrue(all(units.mapped('synced_to_erp')))

        # single MO, no backorder, still producing
        self.assertEqual(mo.production_group_id.production_ids, mo)
        self.assertEqual(mo.state, 'progress')
        self.assertAlmostEqual(mo.qty_produced, 30.0)

        # raw material really consumed at 30%
        self.assertAlmostEqual(self._raw_done_qty(mo), 30.0)

        # one store picking of 30 with the generated LOT-1
        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 1)
        picking = pickings[0]
        self.assertEqual(picking.picking_type_id, self.warehouse.sam_type_id)
        move = picking.move_ids
        self.assertAlmostEqual(move.product_uom_qty, 30.0)
        self.assertAlmostEqual(move.quantity, 30.0)
        self.assertEqual(move.state, 'assigned')
        lot = batch.lot_id
        self.assertTrue(lot)
        self.assertTrue(lot.name.startswith('LOT-'))
        self.assertEqual(batch.lot_name, lot.name)
        self.assertEqual(move.move_line_ids.mapped('lot_id'), lot)

        # the 30 units point to that ERP lot
        self.assertEqual(units.mapped('erp_lot_id'), lot)
        self.assertTrue(all(u.sync_batch_id == batch for u in units))

    def test_02_unvalidated_store_picking_accumulates_same_lot(self):
        """Second 30/100 batch while the picking is unvalidated: still one
        store picking, quantity accumulated to 60, same lot, 60% raw."""
        mo = self._make_mo(100.0)
        self._pass_units(mo, 30)
        self._run_cron()
        lot1 = self._last_batch(mo).lot_id

        units2 = self._pass_units(mo, 30)
        self._run_cron()
        mo.invalidate_recordset()

        batch2 = self._last_batch(mo)
        self.assertEqual(batch2.sync_mode, 'partial')
        self.assertEqual(batch2.state, 'synced')
        self.assertEqual(batch2.lot_id, lot1, 'unvalidated picking: lot is reused')

        # still a single pending store picking, accumulated to 60
        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 1)
        move = pickings.move_ids
        self.assertAlmostEqual(move.product_uom_qty, 60.0)
        self.assertAlmostEqual(move.quantity, 60.0)
        self.assertEqual(move.move_line_ids.mapped('lot_id'), lot1)

        # MO still open with 60% consumed, no backorder
        self.assertEqual(mo.state, 'progress')
        self.assertEqual(mo.production_group_id.production_ids, mo)
        self.assertAlmostEqual(self._raw_done_qty(mo), 60.0)
        self.assertAlmostEqual(mo.qty_produced, 60.0)
        self.assertEqual(units2.mapped('erp_lot_id'), lot1)

    def test_03_validated_store_picking_switches_to_new_lot(self):
        """Validating store picking #1 closes the lot: the next batch opens a
        second picking with a new lot."""
        mo = self._make_mo(100.0)
        self._pass_units(mo, 30)
        self._run_cron()
        self._pass_units(mo, 30)
        self._run_cron()
        lot1 = self._last_batch(mo).lot_id
        picking1 = self._store_pickings(mo)[0]
        self.assertAlmostEqual(picking1.move_ids.quantity, 60.0)

        # warehouse validates the picking: 60 boards of LOT-1 in stock
        picking1.move_ids.picked = True
        picking1.button_validate()
        self.assertEqual(picking1.state, 'done')
        quants = self.env['stock.quant'].search([
            ('product_id', '=', self.product.id),
            ('location_id', '=', self.warehouse.lot_stock_id.id),
            ('lot_id', '=', lot1.id),
        ])
        self.assertAlmostEqual(sum(quants.mapped('quantity')), 60.0)

        # no pending picking anymore -> next batch opens a new one
        self.assertFalse(self._store_pickings(mo))

        units3 = self._pass_units(mo, 20)
        self._run_cron()
        mo.invalidate_recordset()

        batch3 = self._last_batch(mo)
        lot2 = batch3.lot_id
        self.assertNotEqual(lot2, lot1)
        self.assertEqual(units3.mapped('erp_lot_id'), lot2)

        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 1)
        picking2 = pickings[0]
        self.assertNotEqual(picking2, picking1)
        self.assertAlmostEqual(picking2.move_ids.product_uom_qty, 20.0)
        self.assertAlmostEqual(picking2.move_ids.quantity, 20.0)
        self.assertEqual(picking2.move_ids.move_line_ids.mapped('lot_id'), lot2)

        self.assertEqual(mo.state, 'progress')
        self.assertAlmostEqual(self._raw_done_qty(mo), 80.0)

    def test_04_complete_mo_accumulates_and_closes_without_backorder(self):
        """Final 20/100 triggers complete_mo: picking #2 accumulates to 40 with
        the same lot, MO done, 100 produced, 100% raw consumed, no backorder."""
        mo = self._make_mo(100.0)
        self._pass_units(mo, 30)
        self._run_cron()
        self._pass_units(mo, 30)
        self._run_cron()
        picking1 = self._store_pickings(mo)[0]
        picking1.move_ids.picked = True
        picking1.button_validate()
        self._pass_units(mo, 20)
        self._run_cron()
        lot2 = self._last_batch(mo).lot_id
        picking2 = self._store_pickings(mo)[0]
        self.assertAlmostEqual(picking2.move_ids.quantity, 20.0)

        units4 = self._pass_units(mo, 20)
        self._run_cron()
        mo.invalidate_recordset()

        batch4 = self._last_batch(mo)
        self.assertEqual(batch4.sync_mode, 'complete_mo')
        self.assertEqual(batch4.state, 'synced')
        self.assertEqual(batch4.lot_id, lot2, 'final batch reuses the last picking lot')
        self.assertEqual(units4.mapped('erp_lot_id'), lot2)

        # picking #2 accumulated to 40 under LOT-2 and stays pending for the warehouse
        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 1)
        self.assertEqual(pickings[0], picking2)
        self.assertAlmostEqual(picking2.move_ids.product_uom_qty, 40.0)
        self.assertAlmostEqual(picking2.move_ids.quantity, 40.0)
        self.assertEqual(picking2.move_ids.move_line_ids.mapped('lot_id'), lot2)

        # MO closed exactly once, no backorder MO, no double posting
        self.assertEqual(mo.state, 'done')
        self.assertEqual(mo.production_group_id.production_ids, mo)
        self.assertEqual(
            self.env['mrp.production'].search_count([('product_id', '=', self.product.id)]), 1)
        self.assertAlmostEqual(mo.qty_produced, 100.0)
        self.assertAlmostEqual(self._finished_done_qty(mo), 100.0)
        self.assertAlmostEqual(self._raw_done_qty(mo), 100.0)
        self.assertTrue(all(m.state == 'done' for m in mo.move_raw_ids))
        self.assertTrue(all(
            m.state == 'done'
            for m in mo.move_finished_ids.filtered(lambda m: m.product_id == mo.product_id)))

        # total stock: 60 boards already stored by picking #1 + 40 boards
        # reserved in Post-Production waiting for picking #2 validation = 100
        internal_quants = self.env['stock.quant'].search([
            ('product_id', '=', self.product.id),
            ('location_id.usage', '=', 'internal'),
        ])
        self.assertAlmostEqual(sum(internal_quants.mapped('quantity')), 100.0)

        # subsequent cron runs are no-ops on the closed MO
        self._run_cron()
        self.assertEqual(len(self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo.id)])), 4)

    def test_05_manual_lot_name_forces_new_store_picking(self):
        """A manually set lot_name opens a new store picking even while the
        previous one is still unvalidated."""
        mo = self._make_mo(50.0)
        self._pass_units(mo, 20)
        self._run_cron()
        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 1)
        first_picking = pickings[0]
        first_lot = first_picking.move_ids.move_line_ids.lot_id

        # 10 more units, synced manually with an explicit lot name
        units = self._pass_units(mo, 10)
        batch = self.env['mes.erp.sync.batch'].create({
            'mo_id': mo.id,
            'sync_mode': 'partial',
            'lot_name': 'PSS-MANUAL-LOT',
        })
        batch.action_collect_units()
        batch.action_sync_to_erp()

        self.assertEqual(batch.state, 'synced')
        self.assertEqual(batch.lot_id.name, 'PSS-MANUAL-LOT')
        self.assertEqual(units.mapped('erp_lot_id'), batch.lot_id)

        # two pending store pickings: the untouched first one + the new lot's one
        pickings = self._store_pickings(mo)
        self.assertEqual(len(pickings), 2)
        self.assertEqual(pickings[0], first_picking)
        self.assertAlmostEqual(first_picking.move_ids.product_uom_qty, 20.0)
        self.assertEqual(first_picking.move_ids.move_line_ids.mapped('lot_id'), first_lot)
        new_picking = pickings[1]
        self.assertAlmostEqual(new_picking.move_ids.product_uom_qty, 10.0)
        self.assertAlmostEqual(new_picking.move_ids.quantity, 10.0)
        self.assertEqual(new_picking.move_ids.move_line_ids.mapped('lot_id'), batch.lot_id)

        # MO still open, raw consumption follows the posted quantity
        mo.invalidate_recordset()
        self.assertEqual(mo.state, 'progress')
        self.assertEqual(mo.production_group_id.production_ids, mo)
        self.assertAlmostEqual(self._raw_done_qty(mo), 30.0)
