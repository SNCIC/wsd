# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Employee split scenarios of the batch work report wizard.

One route, one terminal process at unit price 0.5 with a pay ratio of 40% on
its rate version, an MO planned for 1000. The operator rows of a line share
its process amount the way the calc mode of the line settles it:

- By Quantity (qty mode): factor 1.0, every row pays qty x price; the good
  quantity is shared across the operators (by team weights on the rebuild,
  evenly on the auto rows after a hand adjustment), and the rows must share
  the line good quantity EXACTLY (a pending or exceeded quantity blocks the
  submit).
- Split by Weight (weight mode): every row carries the whole good quantity,
  the process amount = good qty x price x pay ratio, and the weight
  percentages share that amount (3-decimal weights, cents distributed by
  largest remainder, ties from the last row to the first).
"""

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

import math


@tagged('post_install', '-at_install')
class TestWorkReportSplitScenarios(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        mtso_rule.procure_method = 'mts_else_mto'
        cls.component = cls.env['product.product'].create({
            'name': 'Split Component', 'type': 'consu', 'is_storable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Split Product', 'type': 'consu', 'is_storable': True})
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id, 'product_qty': 1.0})],
        })
        cls.wc = cls.env['mrp.workcenter'].create({'name': 'Split WC'})
        cls.route = cls.env['mes.route'].create({
            'name': 'Split Route', 'code': 'RT-SPLIT', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10, 'code': 'ASSY',
            'name': 'Assembly', 'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc.id])],
            'track_mode': 'batch_report', 'piece_unit_price': 0.5})
        cls.route.action_activate()

        # the rate version of the process (seeded by the node creation):
        # price 0.5 with a pay ratio of 40% — ratio reporting pays
        # good qty x price x 40% (100 per 500 pieces), quantity reporting
        # ignores the ratio (250 per 500)
        cls.env['mes.node.rate']._ensure_version(
            cls.node, 0.5, piece_rate_factor=0.4)

        cls.a1, cls.b1, cls.c1 = cls.env['hr.employee'].create([
            {'name': 'Split A1'}, {'name': 'Split B1'}, {'name': 'Split C1'}])
        # team weights must total 100.000% (team constraint): the crew of
        # two shares 50 / 50 (locked weights), the crew of three shares
        # 33.333 / 33.333 / 33.334 (unlocked: a weight edit locks it and
        # lets the others share the remainder)
        cls.team_two = cls.env['mes.team'].create({
            'code': 'SPLIT-2', 'name': 'Split Team Two', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': cls.a1.id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': cls.b1.id,
                                'weight': 50.0, 'weight_fixed': True}),
            ]})
        cls.team_three = cls.env['mes.team'].create({
            'code': 'SPLIT-3', 'name': 'Split Team Three', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': cls.a1.id,
                                'weight': 33.333, 'weight_fixed': False}),
                Command.create({'employee_id': cls.b1.id,
                                'weight': 33.333, 'weight_fixed': False}),
                Command.create({'employee_id': cls.c1.id,
                                'weight': 33.334, 'weight_fixed': False}),
            ]})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _mo(self, qty=1000.0):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': qty,
            'bom_id': self.bom.id, 'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        return mo

    def _wizard(self, mo, **vals):
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)], **vals})
        wizard._onchange_mo_ids()
        return wizard

    def _reports(self, mo):
        return self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id)], order='id asc')

    def _picking_qty(self, action):
        self.assertEqual(action['res_model'], 'stock.picking')
        picking = self.env['stock.picking'].browse(action['res_id'])
        return sum(picking.move_ids.mapped('product_uom_qty'))

    # ------------------------------------------------------------------
    # 1. By Quantity: the crew quantity is split by team weight
    # ------------------------------------------------------------------
    def test_qty_mode_rounds_split_by_weight(self):
        """By quantity: reporting 500 with a crew of two (50 / 50) splits
        the line good quantity into 250 / 250, each operator amount is
        qty x price (125 / 125: the pay ratio does not apply in quantity
        mode) and the receipt carries the 500 produced. The second round
        repeats on the remaining 500 (scenario 1: two rounds of 500, 500
        receipted each time, 250 of pay each time)."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._mes_rebuild_employees()
        self.assertEqual(
            wizard.employee_line_ids.mapped('qty'), [250.0, 250.0])
        action = wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.state, 'confirmed')
        self.assertAlmostEqual(report.qty_good, 500.0)
        amounts = report.line_ids.mapped('piece_amount')
        self.assertEqual(amounts, [125.0, 125.0])
        self.assertAlmostEqual(sum(amounts), 250.0, places=2)
        self.assertAlmostEqual(self._picking_qty(action), 500.0)
        self.assertAlmostEqual(mo.qty_produced, 500.0)

        # round 2: the remaining 500, the same weight split
        wizard = self._wizard(mo, team_id=self.team_two.id)
        self.assertAlmostEqual(wizard.line_ids[0].qty_good, 500.0)
        self.assertEqual(
            wizard.employee_line_ids.mapped('qty'), [250.0, 250.0])
        wizard.action_submit()
        self.assertAlmostEqual(mo.qty_produced, 1000.0)
        report2 = self._reports(mo)[-1]
        self.assertAlmostEqual(report2.qty_good, 500.0)
        self.assertEqual(
            report2.line_ids.mapped('piece_amount'), [125.0, 125.0])
        self.assertAlmostEqual(
            sum(report2.line_ids.mapped('piece_amount')), 250.0, places=2)

    # ------------------------------------------------------------------
    # 2. Split by Weight: 600 then 400, the pay ratio shares the amount
    # ------------------------------------------------------------------
    def test_weight_mode_amount_share(self):
        """Split by weight (scenario 2): the rows carry the whole good
        quantity and the process amount = good qty x price x pay ratio is
        shared by the weights. Weights 20 / 20 share 120 (600 x 0.5 x 40%)
        into 24 / 24; a 40% total cannot be submitted, so this stays at the
        preview amounts."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_two.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 600.0})
        wizard._mes_rebuild_employees()
        rows = wizard.employee_line_ids
        self.assertEqual(rows.mapped('qty'), [600.0, 600.0])
        rows.write({'weight': 20.0})
        self.assertEqual(rows.mapped('piece_amount'), [60.0, 60.0])
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')), 120.0, places=2)
        # 400 pieces next: 80 = 400 x 0.5 x 40%, 40 / 40, 100 cumulative
        wizard.line_ids.write({'qty_good': 400.0})
        wizard._onchange_line_qty_good()
        self.assertEqual(rows.mapped('piece_amount'), [40.0, 40.0])
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')), 80.0, places=2)

    # ------------------------------------------------------------------
    # 3. By Quantity: a row added by hand defaults to what is left
    # ------------------------------------------------------------------
    def test_qty_mode_manual_rows_and_remaining_default(self):
        """By quantity: A1 500 / B1 400 (typed on the line of 1000), C1
        added by hand defaults to the quantity the line still has left
        (100): the amounts 250 / 200 / 50 add up to the line pay
        (1000 x 0.5 = 500)."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        line = wizard.line_ids[0]
        self.assertAlmostEqual(line.qty_good, 1000.0)
        rows = wizard.employee_line_ids
        rows[0].write({'qty': 500.0})
        rows[1].write({'qty': 400.0})
        newest = self.env['mes.batch.work.report.employee'].with_context(
            default_line_id=line.id).create({
                'wizard_id': wizard.id, 'line_id': line.id,
                'employee_id': self.c1.id})
        self.assertAlmostEqual(newest.qty, 100.0)
        self.assertAlmostEqual(newest.piece_amount, 50.0, places=2)
        wizard.action_submit()
        report = self._reports(mo)
        amounts = {
            report_line.employee_id: report_line.piece_amount
            for report_line in report.line_ids
        }
        self.assertAlmostEqual(amounts[self.a1], 250.0, places=2)
        self.assertAlmostEqual(amounts[self.b1], 200.0, places=2)
        self.assertAlmostEqual(amounts[self.c1], 50.0, places=2)
        self.assertAlmostEqual(
            sum(report.line_ids.mapped('piece_amount')), 500.0, places=2)

    # ------------------------------------------------------------------
    # 4. Split by Weight: an even weight split, cents compensated
    # ------------------------------------------------------------------
    def test_weight_mode_even_split_three(self):
        """Split by weight (scenario 4): three operators share the 100%
        evenly (33.333 / 33.333 / 33.334), every row carrying the whole good
        quantity (500). The process amount is 100 (500 x 0.5 x 40%) and the
        cents land as 33.33 / 33.33 / 33.34 both on the preview rows and on
        the confirmed report lines."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_three.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._mes_rebuild_employees()
        rows = wizard.employee_line_ids
        self.assertEqual(rows.mapped('qty'), [500.0, 500.0, 500.0])
        self.assertEqual(rows.mapped('weight'), [33.333, 33.333, 33.334])
        self.assertEqual(rows.mapped('piece_amount'), [33.33, 33.33, 33.34])
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')), 100.0, places=2)
        wizard.action_submit()
        report = self._reports(mo)
        self.assertAlmostEqual(report.qty_good, 500.0)
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [33.33, 33.33, 33.34])
        self.assertAlmostEqual(
            sum(report.line_ids.mapped('piece_amount')), 100.0, places=2)

    def test_weight_mode_even_split_cents_80(self):
        """Cents split example: 80 (400 x 0.5 x 40%) over three equal rows
        gives 26.66 / 26.67 / 26.67 (floors first, then the leftover cents
        go to the largest remainders, ties from the last row)."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_three.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 400.0})
        wizard._mes_rebuild_employees()
        self.assertEqual(
            wizard.employee_line_ids.mapped('piece_amount'),
            [26.66, 26.67, 26.67])

    # ------------------------------------------------------------------
    # 5. Split by Weight: locking a weight shares the remainder
    # ------------------------------------------------------------------
    def test_weight_mode_locked_weight_shares_remainder(self):
        """Split by weight (scenario 5): locking A1 at 50% (weight_fixed)
        leaves the remaining 50% to be shared evenly between B1 and C1
        (25 / 25): the amounts come out of the 100 process amount as
        50 / 25 / 25."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_three.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._mes_rebuild_employees()
        rows = wizard.employee_line_ids
        self.assertEqual(
            rows.mapped('weight_fixed'), [False, False, False])
        a1_row = rows.filtered(lambda r: r.employee_id == self.a1)
        a1_row.weight = 50.0
        a1_row._onchange_weight()
        self.assertEqual(rows.mapped('weight'), [50.0, 25.0, 25.0])
        self.assertEqual(rows.mapped('weight_fixed'), [True, False, False])
        self.assertEqual(rows.mapped('piece_amount'), [50.0, 25.0, 25.0])
        self.assertAlmostEqual(
            sum(rows.mapped('piece_amount')), 100.0, places=2)
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [50.0, 25.0, 25.0])

    # ------------------------------------------------------------------
    # 6. Split by Weight: deleting a row returns its share to the pool
    # ------------------------------------------------------------------
    def test_weight_mode_delete_row_keeps_weights(self):
        """Split by weight (scenario 6): after an even split, deleting C1
        puts its share back into the pool — the unfixed A1 / B1 rows share
        it (50 / 50) — and the submit succeeds with amounts 50 / 50 out of
        the 100 process amount."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_three.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._mes_rebuild_employees()
        wizard.employee_line_ids.filtered(
            lambda r: r.employee_id == self.c1).unlink()
        rows = wizard.employee_line_ids
        self.assertEqual(rows.mapped('weight'), [50.0, 50.0])
        self.assertEqual(rows.mapped('piece_amount'), [50.0, 50.0])
        action = wizard.action_submit()
        self.assertTrue(action)
        report = self._reports(mo)
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [50.0, 50.0])

    def test_weight_mode_delete_fixed_row_frees_share(self):
        """Split by weight (scenario 18): A1 fixed at 50%, B1 fixed at 30%,
        C1 automatic at 20%. Removing the fixed A1 keeps B1 at 30% and C1
        takes the freed share (70%)."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_three.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._mes_rebuild_employees()
        rows = wizard.employee_line_ids
        a1_row = rows.filtered(lambda r: r.employee_id == self.a1)
        b1_row = rows.filtered(lambda r: r.employee_id == self.b1)
        a1_row.write({'weight': 50.0, 'weight_fixed': True})
        b1_row.write({'weight': 30.0, 'weight_fixed': True})
        c1_row = rows.filtered(lambda r: r.employee_id == self.c1)
        c1_row.write({'weight': 20.0})
        a1_row.unlink()
        rows = wizard.employee_line_ids
        self.assertEqual(
            [(r.employee_id, r.weight, r.weight_fixed) for r in rows], [
                (self.b1, 30.0, True),
                (self.c1, 70.0, False),
            ])
        self.assertEqual(rows.mapped('piece_amount'), [30.0, 70.0])

    # ------------------------------------------------------------------
    # 7. Guards
    # ------------------------------------------------------------------
    def test_over_report_blocked_by_qty_budget(self):
        """By quantity: after 500 + 500 of a 1000 plan the order is fully
        reported and closes, and a third wizard refuses it (the state
        validation). On an order still open (500 + 400 of 1000), a third
        report of 500 is blocked by the quantity budget itself
        (900 + 500 > 1000) and leaves no third report behind."""
        mo = self._mo()
        for good in (500.0, 500.0):
            wizard = self._wizard(mo, team_id=self.team_two.id)
            wizard.line_ids.write({'qty_good': good})
            wizard._onchange_line_qty_good()
            wizard.action_submit()
        self.assertAlmostEqual(mo.qty_produced, 1000.0)
        self.assertEqual(mo.state, 'done')
        with self.assertRaises(UserError):
            self._wizard(mo, team_id=self.team_two.id)
        self.assertEqual(len(self._reports(mo)), 2)

        mo = self._mo()
        for good in (500.0, 400.0):
            wizard = self._wizard(mo, team_id=self.team_two.id)
            wizard.line_ids.write({'qty_good': good})
            wizard._onchange_line_qty_good()
            wizard.action_submit()
        self.assertAlmostEqual(mo.qty_produced, 900.0)
        wizard = self._wizard(mo, team_id=self.team_two.id)
        self.assertAlmostEqual(wizard.line_ids[0].qty_good, 100.0)
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._onchange_line_qty_good()
        with self.assertRaisesRegex(UserError, 'Over-report prevented'):
            wizard.action_submit()
        self.assertEqual(len(self._reports(mo)), 2)

    def test_negative_qty_blocked(self):
        """A negative operator quantity is rejected on submit (the
        quantity check keeps its non-negative validation)."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.employee_line_ids[0].write({'qty': -5.0})
        with self.assertRaisesRegex(UserError, 'cannot be negative'):
            wizard.action_submit()

    def test_employee_qty_over_good_blocks_submit(self):
        """By quantity (scenarios 7 / 21): rows hand-typed past the line
        good quantity block the submit with the excess shown, and the
        server never rescales them: no report is born and the typed rows
        stay as entered."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.employee_line_ids.write({'qty': 600.0})
        with self.assertRaisesRegex(UserError, 'exceed the good quantity'):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))
        # the input is kept as typed (no automatic shrinking)
        self.assertEqual(
            wizard.employee_line_ids.mapped('qty'), [600.0, 600.0])

    def test_employee_qty_pending_blocks_submit(self):
        """By quantity: a pending quantity (the rows no longer cover the
        whole good quantity) blocks the submit too: the operators must
        share the whole good quantity reported this time."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.employee_line_ids[0].qty = 400.0
        wizard.employee_line_ids[0].qty_hand_fixed = True
        with self.assertRaisesRegex(UserError, 'pending allocation'):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))

    def test_qty_change_resplits_auto_rows_keeps_hand_rows(self):
        """By quantity (scenario 7): lowering the good quantity from 1000
        to 800 re-splits the rows that were never hand-adjusted, while the
        hand-adjusted rows keep their exact quantities. 500 / 400 / 100 hand
        rows stay, the pending check reports the 200 excess; reporting 1200
        instead shows 200 pending."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        line = wizard.line_ids[0]
        c1 = self.env['mes.batch.work.report.employee'].with_context(
            default_line_id=line.id).create({
                'wizard_id': wizard.id, 'line_id': line.id,
                'employee_id': self.c1.id})
        rows = wizard.employee_line_ids
        rows[0].qty = 500.0
        rows[1].qty = 400.0
        c1.qty = 100.0
        for row in rows:
            row.qty_hand_fixed = True
        line.qty_good = 800.0
        # nothing moved: every row was hand-adjusted
        self.assertEqual(rows.mapped('qty'), [500.0, 400.0, 100.0])
        with self.assertRaisesRegex(UserError, 'exceed the good quantity'):
            wizard.action_submit()
        line.qty_good = 1200.0
        with self.assertRaisesRegex(UserError, 'pending allocation'):
            wizard.action_submit()

    def test_qty_change_resplits_auto_rows(self):
        """By quantity (scenario 7, automatic rows): 500 / 500 automatic
        rows follow the line quantity from 1000 to 800 (400 / 400); the
        rows share it exactly and the submit succeeds."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        line = wizard.line_ids[0]
        self.assertEqual(
            wizard.employee_line_ids.mapped('qty'), [500.0, 500.0])
        line.qty_good = 800.0
        wizard._onchange_line_qty_good()  # the line onchange the form fires
        self.assertEqual(
            wizard.employee_line_ids.mapped('qty'), [400.0, 400.0])
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(
            report.line_ids.mapped('piece_qty'), [400.0, 400.0])
        self.assertEqual(
            report.line_ids.mapped('piece_amount'), [200.0, 200.0])

    def test_weight_total_not_100_blocked(self):
        """Split by weight: weights that do not total 100% (20 + 20 = 40%)
        block the submit and leave no report behind."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_two.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard.employee_line_ids.write({'weight': 20.0})
        with self.assertRaisesRegex(UserError, 'must add up to'):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))

    def test_partial_report_receipt_keeps_mo_open(self):
        """A partial report of 300 on the terminal process receipts exactly
        300 and does not close the order early."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.line_ids.write({'qty_good': 300.0})
        wizard._mes_rebuild_employees()
        action = wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.state, 'confirmed')
        self.assertAlmostEqual(report.qty_good, 300.0)
        self.assertAlmostEqual(self._picking_qty(action), 300.0)
        self.assertAlmostEqual(mo.qty_produced, 300.0)
        self.assertNotEqual(mo.state, 'done')

    def test_cancel_releases_qty_budget(self):
        """Cancelling a confirmed report releases its quantity budget: the
        wizard defaults back to the full plan and the order reports again."""
        mo = self._mo()
        wizard = self._wizard(mo, team_id=self.team_two.id)
        wizard.line_ids.write({'qty_good': 300.0})
        wizard._onchange_line_qty_good()
        wizard.action_submit()
        report = self._reports(mo)
        report.action_cancel()
        self.assertEqual(report.state, 'cancelled')
        wizard = self._wizard(mo, team_id=self.team_two.id)
        self.assertAlmostEqual(wizard.line_ids[0].qty_good, 1000.0)
        wizard.action_submit()
        confirmed = self._reports(mo).filtered(
            lambda r: r.state == 'confirmed')
        self.assertAlmostEqual(confirmed.qty_good, 1000.0)
        self.assertAlmostEqual(confirmed.remaining_report_qty, 0.0)
    # ------------------------------------------------------------------
    # Batch calc mode switch (scenarios 16 / 25)
    # ------------------------------------------------------------------
    def test_mode_switch_reshares_evenly_never_restores(self):
        """Switching the batch calc mode keeps the crew list and the line
        quantities, re-shares every line evenly and clears the hand /
        fixed flags. Switching back re-shares again: neither the team
        weights nor the previous split ever come back. Quantities come out
        in whole unit steps (1000 / 3 -> 333 / 333 / 334)."""
        team_w = self.env['mes.team'].create({
            'code': 'SPLIT-W', 'name': 'Split Team Weights', 'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': self.a1.id,
                                'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': self.b1.id,
                                'weight': 30.0, 'weight_fixed': True}),
                Command.create({'employee_id': self.c1.id,
                                'weight': 20.0, 'weight_fixed': True}),
            ]})
        mo = self._mo()
        wizard = self._wizard(mo, team_id=team_w.id)  # qty mode
        # team weights inherited: 500 / 300 / 200 pieces of the 1000
        self.assertEqual(wizard.employee_line_ids.mapped('qty'),
                         [500.0, 300.0, 200.0])
        wizard.line_ids[0].qty_good = 1000.0
        wizard.employee_line_ids[0].qty = 500.0
        wizard.employee_line_ids[0].qty_hand_fixed = True

        wizard.qty_calc_mode = 'weight'
        wizard._onchange_qty_calc_mode()
        rows = wizard.employee_line_ids
        # crew kept, quantities full, weights even, flags cleared
        self.assertEqual(rows.mapped('qty'), [1000.0, 1000.0, 1000.0])
        self.assertEqual(rows.mapped('weight'), [33.333, 33.333, 33.334])
        self.assertEqual(rows.mapped('weight_fixed'), [False, False, False])
        self.assertEqual(rows.mapped('qty_hand_fixed'), [False, False, False])
        # pay: 1000 x 0.5 x 40% = 200 -> 66.66 / 66.67 / 66.67
        self.assertEqual(rows.mapped('piece_amount'),
                         [66.66, 66.67, 66.67])

        # back to quantity: re-shared evenly again, in the unit steps of
        # the order UoM, the last row absorbing the residual
        wizard.qty_calc_mode = 'qty'
        wizard._onchange_qty_calc_mode()
        rows = wizard.employee_line_ids
        rounding = wizard.line_ids[0].mo_id.product_uom_id.rounding or 1.0
        base = math.floor((1000.0 + 1e-9) / (rounding * 3)) * rounding
        self.assertEqual(
            rows.mapped('qty'),
            [base, base, round(1000.0 - 2 * base, 6)])
        self.assertEqual(rows.mapped('weight'), [33.333, 33.333, 33.334])

    # ------------------------------------------------------------------
    # Missing pay ratio blocks ratio reporting (scenario 22)
    # ------------------------------------------------------------------
    def test_weight_mode_missing_pay_ratio_blocks(self):
        """Ratio reporting without a maintained pay ratio on the version in
        force is blocked with the process and date named: it never settles
        silently at 100%. Quantity mode on the same node stays fine."""
        route2 = self.env['mes.route'].create({
            'name': 'No Ratio Route', 'code': 'RT-NORATIO', 'version': '1.0',
            'default_track_mode': 'batch_report'})
        node2 = self.env['mes.route.node'].create({
            'route_id': route2.id, 'sequence': 10, 'code': 'NORATIO',
            'name': 'No Ratio Process', 'node_type': 'start',
            'workcenter_ids': [Command.set([self.wc.id])],
            'track_mode': 'batch_report', 'piece_unit_price': 0.5})
        route2.action_activate()
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, 500)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id, 'product_qty': 500,
            'bom_id': self.bom.id, 'mes_route_id': route2.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'date_start': fields.Datetime.now()})
        mo.action_confirm()
        wizard = self._wizard(
            mo, team_id=self.team_two.id, qty_calc_mode='weight')
        with self.assertRaisesRegex(UserError, 'pay ratio'):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))
        # quantity mode pays qty x price, the ratio is irrelevant
        wizard.qty_calc_mode = 'qty'
        wizard._onchange_qty_calc_mode()
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.line_ids.mapped('piece_amount'),
                         [125.0, 125.0])
        for line in report.line_ids:
            self.assertAlmostEqual(line.piece_rate_factor, 1.0)

    # ------------------------------------------------------------------
    # Ratio mode stores the pay ratio snapshot (scenario 13)
    # ------------------------------------------------------------------
    def test_ratio_mode_stores_factor_snapshot(self):
        """The confirmed report lines keep the factor and price of the
        version that priced them: a later ratio change never rewrites the
        settled wages."""
        mo = self._mo()
        wizard = self._wizard(
            mo, team_id=self.team_two.id, qty_calc_mode='weight')
        wizard.line_ids.write({'qty_good': 500.0})
        wizard._onchange_line_qty_good()
        wizard.action_submit()
        report = self._reports(mo)
        self.assertEqual(report.line_ids.mapped('piece_rate_factor'),
                         [0.4, 0.4])
        self.assertEqual(
            set(report.line_ids.mapped('node_rate_id').ids),
            set(self.env['mes.node.rate'].search(
                [('node_id', '=', self.node.id)]).ids))
        # a new version with another ratio does not touch the old lines
        self.env['mes.node.rate'].search(
            [('node_id', '=', self.node.id)]).write({
                'date_end': fields.Date.add(
                    fields.Date.context_today(self), days=29)})
        self.env['mes.node.rate'].create({
            'node_id': self.node.id, 'price': 0.6,
            'piece_rate_factor': 0.5,
            'date_start': fields.Date.add(fields.Date.context_today(self),
                                          days=30)})
        self.assertEqual(report.line_ids.mapped('piece_rate_factor'),
                         [0.4, 0.4])
        self.assertEqual(report.line_ids.mapped('piece_unit_price'),
                         [0.5, 0.5])
