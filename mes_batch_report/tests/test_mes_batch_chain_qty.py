# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Chain quantity propagation of the batch work report wizard.

Agreed cases (plan 500, chain SMT -> DIP -> ASM, 'pass' edges):

* A  upstream short   - SMT 400 good / 100 NG caps DIP and ASM at 400,
                        receipt 400;
* A2 API bypass       - rows written outside the wizard are clamped at
                        submit as well;
* B  full flow        - 500 everywhere, receipt 500, order completes;
* C  middle NG        - DIP 450 good / 50 NG caps ASM at 450;
* D  second round     - caps are cumulative (historical + current lines);
* E  no skipping      - downstream quantities without any upstream good
                        output are rejected on submit;
* E2 NG only upstream - good output of 0 is still a skip;
* F  scrap            - never flows downstream;
* G  rework top-up    - a rework report on the bottleneck lifts the cap.
"""

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesBatchChainQty(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        cls.mtso_rule = cls.env['stock.rule'].search([
            ('picking_type_id', '=', cls.warehouse.manu_type_id.id),
            ('location_src_id', '=', cls.warehouse.pbm_loc_id.id),
        ], limit=1)
        cls.mtso_rule.procure_method = 'mts_else_mto'

        cls.component = cls.env['product.product'].create({
            'name': 'Chain Qty Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Chain Qty Product',
            'type': 'consu',
            'is_storable': True,
            'default_code': 'CQ-P1',
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })
        cls.wc = cls.env['mrp.workcenter'].create({'name': 'Chain Qty WC'})
        cls.route = cls.env['mes.route'].create({
            'name': 'Chain Qty Route',
            'code': 'RT-CQ',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        nodes = cls.env['mes.route.node']
        for sequence, code in ((10, 'SMT'), (20, 'DIP'), (30, 'ASM')):
            nodes |= cls.env['mes.route.node'].create({
                'route_id': cls.route.id,
                'sequence': sequence,
                'code': code,
                'name': code,
                'node_type': 'start' if sequence == 10 else 'normal',
                'workcenter_ids': [Command.set([cls.wc.id])],
                'track_mode': 'batch_report',
            })
        cls.node_smt, cls.node_dip, cls.node_asm = nodes
        for parent, child in (
            (cls.node_smt, cls.node_dip),
            (cls.node_dip, cls.node_asm),
        ):
            cls.env['mes.route.edge'].create({
                'route_id': cls.route.id,
                'from_node_id': parent.id,
                'to_node_id': child.id,
                'condition_type': 'pass',
            })
        cls.route.action_activate()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _create_mo(self, qty=500.0):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty)
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _open_wizard(self, mo):
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        return wizard

    def _line(self, wizard, node):
        line = wizard.line_ids.filtered(lambda l: l.node_id == node)
        self.assertEqual(len(line), 1)
        return line

    def _set_qty(self, wizard, values_by_code):
        """Simulate the web client saving edited rows (one wizard write)."""
        commands = [
            (1, line.id, values_by_code[line.node_id.code])
            for line in wizard.line_ids
            if line.node_id.code in values_by_code
        ]
        wizard.write({'line_ids': commands})

    def _receipt_qty(self, action):
        self.assertEqual(action['res_model'], 'stock.picking')
        picking = self.env['stock.picking'].browse(action['res_id'])
        return sum(picking.move_ids.mapped('product_uom_qty'))

    def _reports(self, mo):
        return self.env['mes.work.report'].search(
            [('mo_id', '=', mo.id)], order='node_id')

    # ------------------------------------------------------------------
    # Case A: upstream reports less than the plan
    # ------------------------------------------------------------------
    def test_case_a_upstream_short_caps_downstream_and_receipt(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        # SMT 400 good + 100 NG; the DIP/ASM rows keep their 500 default.
        self._set_qty(wizard, {'SMT': {'qty_good': 400.0, 'qty_ng': 100.0}})
        self.assertAlmostEqual(self._line(wizard, self.node_dip).qty_good, 400.0)
        self.assertAlmostEqual(self._line(wizard, self.node_asm).qty_good, 400.0)

        action = wizard.action_submit()
        self.assertEqual(
            [(r.node_id.code, r.qty_good, r.qty_ng) for r in self._reports(mo)],
            [('SMT', 400.0, 100.0), ('DIP', 400.0, 0.0), ('ASM', 400.0, 0.0)],
        )
        self.assertAlmostEqual(self._receipt_qty(action), 400.0)
        self.assertAlmostEqual(mo.qty_produced, 400.0)

    # ------------------------------------------------------------------
    # Case A2: rows written outside the wizard are clamped at submit
    # ------------------------------------------------------------------
    def test_case_a2_submit_clamps_rows_written_outside_the_wizard(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {'SMT': {'qty_good': 400.0, 'qty_ng': 100.0}})
        # Direct line write (API path, no wizard-level normalization).
        self._line(wizard, self.node_dip).write({'qty_good': 500.0})

        action = wizard.action_submit()
        dip = self._reports(mo).filtered(lambda r: r.node_id == self.node_dip)
        self.assertAlmostEqual(dip.qty_good, 400.0)
        self.assertAlmostEqual(self._receipt_qty(action), 400.0)

    # ------------------------------------------------------------------
    # Case B: full flow, nothing clamped
    # ------------------------------------------------------------------
    def test_case_b_full_report_flows(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {'SMT': {'qty_good': 500.0}})

        action = wizard.action_submit()
        self.assertEqual([r.qty_good for r in self._reports(mo)],
                         [500.0, 500.0, 500.0])
        self.assertAlmostEqual(self._receipt_qty(action), 500.0)
        self.assertEqual(mo.state, 'done')
        self.assertAlmostEqual(mo.qty_produced, 500.0)

    # ------------------------------------------------------------------
    # Case C: middle-node NG caps the terminal node
    # ------------------------------------------------------------------
    def test_case_c_middle_ng_caps_terminal(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {'DIP': {'qty_good': 450.0, 'qty_ng': 50.0}})
        self.assertAlmostEqual(self._line(wizard, self.node_asm).qty_good, 450.0)

        action = wizard.action_submit()
        self.assertAlmostEqual(self._receipt_qty(action), 450.0)

    # ------------------------------------------------------------------
    # Case D: second round uses cumulative caps
    # ------------------------------------------------------------------
    def test_case_d_second_round_uses_cumulative_caps(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {
            'SMT': {'qty_good': 300.0},
            'DIP': {'qty_good': 300.0},
            'ASM': {'qty_good': 300.0},
        })
        action = wizard.action_submit()
        self.assertAlmostEqual(self._receipt_qty(action), 300.0)
        self.assertAlmostEqual(mo.qty_produced, 300.0)

        # Round 2: every node has 200 remaining, the cumulative upstream
        # output (300 confirmed + 200 this round = 500) still allows them.
        wizard2 = self._open_wizard(mo)
        self.assertAlmostEqual(self._line(wizard2, self.node_smt).qty_good, 200.0)
        self.assertAlmostEqual(self._line(wizard2, self.node_dip).qty_good, 200.0)
        action = wizard2.action_submit()
        self.assertAlmostEqual(self._receipt_qty(action), 200.0)
        self.assertAlmostEqual(mo.qty_produced, 500.0)
        self.assertEqual(mo.state, 'done')

    # ------------------------------------------------------------------
    # Case E: skipping an operation is rejected
    # ------------------------------------------------------------------
    def test_case_e_skip_operation_is_rejected(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        # SMT zeroed, DIP/ASM left at 500: nothing may flow past SMT.
        self._set_qty(wizard, {
            'SMT': {'qty_good': 0.0, 'qty_ng': 0.0, 'qty_scrap': 0.0},
        })
        with self.assertRaises(UserError):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))

    # ------------------------------------------------------------------
    # Case E2: upstream reported NG only (good output 0) is still a skip
    # ------------------------------------------------------------------
    def test_case_e2_upstream_good_only_ng_is_still_a_skip(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        # SMT reports 500 NG and no good output; DIP was zeroed upstream
        # (auto-clamped to 0) but the operator forces 500 back in through
        # a direct row write (API path bypassing the wizard write hook).
        self._set_qty(wizard, {'SMT': {'qty_good': 0.0, 'qty_ng': 500.0}})
        self._line(wizard, self.node_dip).write({'qty_good': 500.0})
        with self.assertRaises(UserError):
            wizard.action_submit()
        self.assertFalse(self._reports(mo))

    # ------------------------------------------------------------------
    # Case F: scrap never flows downstream
    # ------------------------------------------------------------------
    def test_case_f_scrap_never_flows_downstream(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {
            'SMT': {'qty_good': 400.0, 'qty_ng': 60.0, 'qty_scrap': 40.0},
        })
        self.assertAlmostEqual(self._line(wizard, self.node_dip).qty_good, 400.0)
        self.assertAlmostEqual(self._line(wizard, self.node_asm).qty_good, 400.0)

        action = wizard.action_submit()
        smt = self._reports(mo).filtered(lambda r: r.node_id == self.node_smt)
        self.assertAlmostEqual(smt.qty_scrap, 40.0)
        self.assertAlmostEqual(self._receipt_qty(action), 400.0)

    # ------------------------------------------------------------------
    # Case G: a rework top-up on the bottleneck lifts the cap
    # ------------------------------------------------------------------
    def test_case_g_rework_topup_lifts_the_cap(self):
        mo = self._create_mo()
        wizard = self._open_wizard(mo)
        self._set_qty(wizard, {
            'SMT': {'qty_good': 400.0, 'qty_ng': 100.0},
            'DIP': {'qty_good': 400.0},
            'ASM': {'qty_good': 400.0},
        })
        action = wizard.action_submit()
        self.assertAlmostEqual(self._receipt_qty(action), 400.0)

        # Rework recovers the 100 NG units at SMT: cumulative good 500.
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_smt.id,
            'workcenter_id': self.wc.id,
            'report_type': 'rework',
            'qty_good': 100.0,
        }).action_confirm()

        # Round 2: SMT has nothing left; DIP/ASM may still report 100 each
        # (cumulative upstream output 500).
        wizard2 = self._open_wizard(mo)
        self.assertAlmostEqual(self._line(wizard2, self.node_smt).qty_good, 0.0)
        self.assertAlmostEqual(self._line(wizard2, self.node_dip).qty_good, 100.0)
        action = wizard2.action_submit()
        self.assertAlmostEqual(self._receipt_qty(action), 100.0)
        self.assertAlmostEqual(mo.qty_produced, 500.0)
        self.assertEqual(mo.state, 'done')
