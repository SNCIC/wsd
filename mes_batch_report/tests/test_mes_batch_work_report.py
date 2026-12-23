# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesBatchWorkReport(TransactionCase):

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
            'name': 'Batch Report Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Batch Report Product',
            'type': 'consu',
            'is_storable': True,
            'default_code': 'BR-P1',
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })
        cls.product_lot = cls.env['product.product'].create({
            'name': 'Batch Report Lot Product',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'default_code': 'BR-L1',
        })
        cls.bom_lot = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product_lot.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })

        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Batch Report WC',
            'wc_type': 'station',
            'station_code': 'BR-ST',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Batch Report Route',
            'code': 'RT-BR',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'ASM',
            'name': 'Final Assembly',
            'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc.id])],
            'track_mode': 'batch_report',
            'piece_unit_price': 10.0,
        })
        cls.route.action_activate()

        cls.route_two = cls.env['mes.route'].create({
            'name': 'Batch Report Two-Step Route',
            'code': 'RT-BR2',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route_two.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT',
            'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc.id])],
            'track_mode': 'batch_report',
        })
        cls.node_asm = cls.env['mes.route.node'].create({
            'route_id': cls.route_two.id,
            'sequence': 20,
            'code': 'ASM2',
            'name': 'Assembly',
            'node_type': 'normal',
            'workcenter_ids': [Command.set([cls.wc.id])],
            'track_mode': 'batch_report',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_two.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_asm.id,
            'condition_type': 'pass',
        })
        cls.route_two.action_activate()

    def _stock_component(self, qty):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty
        )

    def _create_mo(self, product, bom, route, qty):
        self._stock_component(qty)
        mo = self.env['mrp.production'].create({
            'product_id': product.id,
            'product_qty': qty,
            'bom_id': bom.id,
            'mes_route_id': route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _wizard(self, mos, node, qty_by_mo=None):
        lines = []
        for mo in mos:
            qty = (qty_by_mo or {}).get(mo.id, mo.product_qty)
            for current in node:
                lines.append(Command.create({
                    'mo_id': mo.id,
                    'node_id': current.id,
                    'workcenter_id': (current.workcenter_ids[:1] or self.wc).id,
                    'qty_good': qty,
                }))
        return self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mos.ids)],
            'route_id': mos[0].mes_route_id.id,
            'line_ids': lines,
        })

    def _store_pickings(self):
        return self.env['stock.picking'].search([
            ('picking_type_id', '=', self.warehouse.sam_type_id.id),
        ])

    def test_01_batch_report_merges_reports_and_receipts(self):
        mo1 = self._create_mo(self.product, self.bom, self.route, 10.0)
        mo2 = self._create_mo(self.product, self.bom, self.route, 5.0)

        action = self._wizard(mo1 | mo2, self.node).action_submit()

        reports = self.env['mes.work.report'].search([
            ('mo_id', 'in', (mo1 | mo2).ids),
        ])
        self.assertEqual(len(reports), 2)
        self.assertEqual(set(reports.mapped('state')), {'confirmed'})
        self.assertEqual(action['res_model'], 'stock.picking')
        picking = self.env['stock.picking'].browse(action['res_id'])
        self.assertIn(mo1.name, picking.origin)
        self.assertIn(mo2.name, picking.origin)
        self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 15.0)
        self.assertAlmostEqual(mo1.qty_produced, 10.0)
        self.assertAlmostEqual(mo2.qty_produced, 5.0)

    def test_02_default_qty_is_remaining_reportable(self):
        mo = self._create_mo(self.product, self.bom, self.route, 10.0)
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 4.0,
        }).action_confirm()

        wizard = self._wizard(mo, self.node, {mo.id: 6.0})
        self.assertAlmostEqual(wizard._mes_line_vals(mo, self.node)['qty_good'], 6.0)

        wizard.action_submit()
        confirmed = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id),
            ('state', '=', 'confirmed'),
        ])
        self.assertAlmostEqual(sum(confirmed.mapped('qty_good')), 10.0)

    def test_03_route_mismatch_is_rejected(self):
        mo1 = self._create_mo(self.product, self.bom, self.route, 5.0)
        mo2 = self._create_mo(self.product, self.bom, self.route_two, 5.0)
        wizard = self._wizard(mo1 | mo2, self.node)
        with self.assertRaises(UserError):
            wizard.action_submit()

    def test_04_non_terminal_node_does_not_receive(self):
        mo = self._create_mo(self.product, self.bom, self.route_two, 5.0)
        before = self._store_pickings()
        report = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_smt.id,
            'workcenter_id': self.wc.id,
            'qty_good': 5.0,
        })
        action = report.with_context(mes_auto_receipt=True).action_confirm()
        self.assertIsNone(action)
        self.assertAlmostEqual(mo.qty_produced, 0.0)
        self.assertAlmostEqual(mo._mes_get_unreceipted_qty(), 0.0)
        self.assertEqual(self._store_pickings(), before)

    def test_05_same_route_different_products(self):
        mo1 = self._create_mo(self.product, self.bom, self.route, 4.0)
        mo2 = self._create_mo(self.product_lot, self.bom_lot, self.route, 3.0)

        action = self._wizard(mo1 | mo2, self.node).action_submit()
        picking = self.env['stock.picking'].browse(action['res_id'])
        self.assertEqual(
            set(picking.move_ids.mapped('product_id')),
            {self.product, self.product_lot},
        )
        if 'x_mes_order_id' in self.env['stock.picking']._fields:
            self.assertTrue(picking.x_mes_order_id)
            self.assertTrue(picking._is_finished_goods_receipt())

    def test_06_team_and_wage_lines_per_order(self):
        employees = self.env['hr.employee'].create([
            {'name': 'BR Employee A1'},
            {'name': 'BR Employee A2'},
            {'name': 'BR Employee B1'},
            {'name': 'BR Employee B2'},
            {'name': 'BR Employee B3'},
        ])
        team_a = self.env['mes.team'].create({
            'code': 'BR-TEAM-A',
            'name': 'Batch Team A',
            'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id, 'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[1].id, 'weight': 50.0, 'weight_fixed': True}),
            ],
        })
        team_b = self.env['mes.team'].create({
            'code': 'BR-TEAM-B',
            'name': 'Batch Team B',
            'shift': 'night',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[2].id, 'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[3].id, 'weight': 30.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[4].id, 'weight': 20.0, 'weight_fixed': True}),
            ],
        })
        mo1 = self._create_mo(self.product, self.bom, self.route, 10.0)
        mo2 = self._create_mo(self.product, self.bom, self.route, 5.0)

        wizard = self._wizard(mo1 | mo2, self.node)
        wizard.line_ids.filtered(lambda line: line.mo_id == mo1).write({
            'team_id': team_a.id,
            'allocation_mode': 'weight',
            'shift': 'day',
        })
        wizard.line_ids.filtered(lambda line: line.mo_id == mo2).write({
            'team_id': team_b.id,
            'allocation_mode': 'weight',
            'shift': 'night',
        })
        wizard.action_submit()

        reports = self.env['mes.work.report'].search([
            ('mo_id', 'in', (mo1 | mo2).ids),
        ])
        report_a = reports.filtered(lambda report: report.mo_id == mo1)
        report_b = reports.filtered(lambda report: report.mo_id == mo2)
        self.assertEqual(report_a.team_id, team_a)
        self.assertEqual(report_b.team_id, team_b)
        self.assertEqual(len(report_a.line_ids), 2)
        self.assertEqual(len(report_b.line_ids), 3)
        self.assertAlmostEqual(sum(report_a.line_ids.mapped('weight')), 100.0)
        self.assertAlmostEqual(sum(report_b.line_ids.mapped('weight')), 100.0)
        # no operator row was allocated in the wizard: the report loads the
        # team members on confirm, and their quantities are typed afterwards
        self.assertEqual(set(report_a.line_ids.mapped('piece_qty')), {0.0})
        for line in report_a.line_ids:
            self.assertAlmostEqual(line.piece_amount, 0.0, places=2)
        # the amount follows the operator quantity once it is entered
        line = report_a.line_ids[0]
        line.piece_qty = 10.0
        self.assertAlmostEqual(
            line.piece_amount,
            round(10.0 * line.piece_unit_price * line.piece_rate_factor, 2),
            places=2,
        )

    def test_07_single_report_auto_receipt_is_idempotent(self):
        mo = self._create_mo(self.product, self.bom, self.route, 6.0)
        before = self._store_pickings()
        report = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 6.0,
        })
        action = report.with_context(mes_auto_receipt=True).action_confirm()
        self.assertEqual(action['res_model'], 'stock.picking')
        self.assertAlmostEqual(mo.qty_produced, 6.0)
        new_pickings = self._store_pickings() - before
        self.assertEqual(len(new_pickings), 1)

        action2 = report.with_context(mes_auto_receipt=True).action_confirm()
        self.assertIsNone(action2)
        self.assertEqual(self._store_pickings() - before, new_pickings)

    def test_08_rework_skips_receipt_while_aggregated_is_eligible(self):
        mo = self._create_mo(self.product, self.bom, self.route, 10.0)
        before = self._store_pickings()
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 8.0,
            'qty_ng': 2.0,
        }).action_confirm()

        rework = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'report_type': 'rework',
            'qty_good': 2.0,
        })
        self.assertIsNone(rework.with_context(mes_auto_receipt=True).action_confirm())
        self.assertEqual(self._store_pickings(), before)

        mo2 = self._create_mo(self.product, self.bom, self.route, 5.0)
        # the aggregation flag is reserved to the aggregation paths: only the
        # mes_from_pass_log_aggregation context may set it
        aggregated = self.env['mes.work.report'].with_context(
            mes_from_pass_log_aggregation=True,
        ).create({
            'mo_id': mo2.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 2.0,
            'is_aggregated_from_pass': True,
        })
        action = aggregated.with_context(mes_auto_receipt=True).action_confirm()
        self.assertEqual(action['res_model'], 'stock.picking')
        self.assertAlmostEqual(mo2.qty_produced, 2.0)

    def _route_two_nodes(self):
        return self.route_two.node_ids.filtered(
            lambda node: node.track_mode == 'batch_report'
        ).sorted(lambda node: (node.sequence, node.id))

    def _employee_team(self):
        employees = self.env['hr.employee'].create([
            {'name': 'BR Team Member 1'},
            {'name': 'BR Team Member 2'},
        ])
        return self.env['mes.team'].create({
            'code': 'BR-TEAM-EMP',
            'name': 'Batch Employee Team',
            'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id, 'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[1].id, 'weight': 50.0, 'weight_fixed': True}),
            ],
        })

    def test_09_multi_node_rows_and_single_receipt(self):
        mo1 = self._create_mo(self.product, self.bom, self.route_two, 5.0)
        mo2 = self._create_mo(self.product, self.bom, self.route_two, 3.0)
        before = self._store_pickings()

        wizard = self._wizard(mo1 | mo2, self._route_two_nodes())
        self.assertEqual(len(wizard.line_ids), 4)
        self.assertEqual(set(wizard.line_ids.mapped('qty_good')), {5.0, 3.0})

        action = wizard.action_submit()

        reports = self.env['mes.work.report'].search([('mo_id', 'in', (mo1 | mo2).ids)])
        self.assertEqual(len(reports), 4)
        self.assertEqual(set(reports.mapped('state')), {'confirmed'})
        self.assertEqual(action['res_model'], 'stock.picking')
        new_pickings = self._store_pickings() - before
        self.assertEqual(len(new_pickings), 1)
        self.assertAlmostEqual(sum(new_pickings.move_ids.mapped('product_uom_qty')), 8.0)
        self.assertAlmostEqual(mo1.qty_produced, 5.0)
        self.assertAlmostEqual(mo2.qty_produced, 3.0)

    def test_10_zero_qty_row_skipped(self):
        """Zeroing an upstream row blocks the downstream report (no skipping).

        SMT zeroed with no confirmed history: DIP/ASM lines carry their
        pre-filled quantity but upstream produced nothing, so the submit
        is rejected and no report is created.
        """
        mo1 = self._create_mo(self.product, self.bom, self.route_two, 5.0)
        mo2 = self._create_mo(self.product, self.bom, self.route_two, 3.0)

        wizard = self._wizard(mo1 | mo2, self._route_two_nodes())
        wizard.line_ids.filtered(
            lambda line: line.node_id == self.node_smt
        ).write({'qty_good': 0.0})

        with self.assertRaises(UserError):
            wizard.action_submit()
        self.assertFalse(self.env['mes.work.report'].search([
            ('mo_id', 'in', (mo1 | mo2).ids)]))

    def _create_sn_units(self, mo, count, prefix='SN-BR', start_node=None):
        allowed = start_node or mo.mes_route_id._get_start_nodes()
        return self.env['mes.unit'].create([{
            'sn': f'{prefix}-{mo.id}-{idx}',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': mo.mes_route_id.id,
            'unit_type': 'pcba',
            'allowed_next_node_ids': [Command.set(allowed.ids)],
        } for idx in range(1, count + 1)])

    def test_11_pass_nodes_are_listed_with_unreported_qty(self):
        route = self.env['mes.route'].create({
            'name': 'Batch Report Mixed Route',
            'code': 'RT-BR3',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        batch_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'SMT3',
            'name': 'SMT 3',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'gate_policy': 'no_block',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        pass_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 20,
            'code': 'SNP',
            'name': 'SN Pass',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        repair_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 30,
            'code': 'REP',
            'name': 'Repair',
            'node_type': 'repair',
            'track_mode': 'sn_pass',
        })
        self.env['mes.route.edge'].create({
            'route_id': route.id,
            'from_node_id': batch_node.id,
            'to_node_id': pass_node.id,
            'condition_type': 'pass',
        })
        self.env['mes.route.edge'].create({
            'route_id': route.id,
            'from_node_id': pass_node.id,
            'to_node_id': repair_node.id,
            'condition_type': 'fail',
        })
        route.action_activate()
        mo = self._create_mo(self.product, self.bom, route, 4.0)
        units = self._create_sn_units(mo, 2, prefix='SN-T11', start_node=pass_node)
        for unit in units:
            unit.action_pass(pass_node, self.wc)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()

        self.assertEqual(wizard.line_ids.node_id, batch_node | pass_node)
        self.assertNotIn(repair_node, wizard.line_ids.node_id)
        batch_line = wizard.line_ids.filtered(lambda l: l.node_id == batch_node)
        pass_line = wizard.line_ids.filtered(lambda l: l.node_id == pass_node)
        self.assertEqual(batch_line.track_mode, 'batch_report')
        self.assertEqual(pass_line.track_mode, 'sn_pass')
        self.assertAlmostEqual(batch_line.qty_good, 4.0)
        self.assertAlmostEqual(pass_line.qty_good, 2.0)
        self.assertTrue(pass_line.is_terminal)

    def test_12_employee_rows_follow_team(self):
        team = self._employee_team()
        mo1 = self._create_mo(self.product, self.bom, self.route_two, 5.0)
        mo2 = self._create_mo(self.product, self.bom, self.route_two, 3.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set((mo1 | mo2).ids)],
            'team_id': team.id,
        })
        wizard._onchange_mo_ids()

        self.assertEqual(len(wizard.line_ids), 4)
        self.assertEqual(len(wizard.employee_line_ids), 8)
        self.assertEqual(set(wizard.employee_line_ids.mapped('weight')), {50.0})
        # the wizard rows carry their own quantity (defaulted to the line plan
        # qty), and it is written on the report lines as-is
        self.assertEqual(set(wizard.employee_line_ids.mapped('qty')), {5.0, 3.0})

        wizard.action_submit()

        reports = self.env['mes.work.report'].search([('mo_id', 'in', (mo1 | mo2).ids)])
        self.assertEqual(len(reports), 4)
        for report in reports:
            self.assertEqual(len(report.line_ids), 2)
            self.assertAlmostEqual(sum(report.line_ids.mapped('weight')), 100.0)
            self.assertEqual(set(report.line_ids.mapped('piece_qty')), {report.qty_good})
        # amount = operator qty x unit price x rate factor (the weight no
        # longer enters the amount)
        report_line = reports[0].line_ids[0]
        self.assertGreater(report_line.piece_qty, 0.0)
        self.assertAlmostEqual(
            report_line.piece_amount,
            round(report_line.piece_qty * report_line.piece_unit_price * report_line.piece_rate_factor, 2),
            places=2,
        )

    def test_13_employee_weight_must_total_100(self):
        team = self._employee_team()
        mo = self._create_mo(self.product, self.bom, self.route, 4.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
        })
        wizard._onchange_mo_ids()
        self.assertEqual(len(wizard.employee_line_ids), 2)
        wizard.employee_line_ids[0].weight = 60.0

        with self.assertRaises(UserError):
            wizard.action_submit()
        self.assertFalse(self.env['mes.work.report'].search([('mo_id', '=', mo.id)]))

    def test_14_employee_rows_skipped_without_team(self):
        mo = self._create_mo(self.product, self.bom, self.route, 4.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        self.assertFalse(wizard.employee_line_ids)

        wizard.action_submit()

        report = self.env['mes.work.report'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertTrue(report)
        self.assertFalse(report.line_ids)

    def test_15_node_without_workcenter_does_not_block_the_wizard(self):
        """A route node does not have to carry a work center: the wizard must
        build the line anyway (the work center is then the user's choice) and
        say which line still needs one instead of failing on a required field."""
        route = self.env['mes.route'].create({
            'name': 'Batch Report Route Without Work Center',
            'code': 'RT-BR-NOWC',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'ASM-NOWC',
            'name': 'Final Assembly Without Work Center',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        route.action_activate()
        mo = self._create_mo(self.product, self.bom, route, 3.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'route_id': route.id,
            'line_ids': [Command.create({
                'mo_id': mo.id,
                'node_id': node.id,
                'qty_good': 3.0,
            })],
        })
        self.assertFalse(wizard.line_ids.workcenter_id)

        with self.assertRaises(UserError):
            wizard.action_submit()

        wizard.line_ids.write({'workcenter_id': self.wc.id})
        wizard.action_submit()
        report = self.env['mes.work.report'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertTrue(report)
        self.assertEqual(report.workcenter_id.id, self.wc.id)
        self.assertEqual(report.state, 'confirmed')

    def test_16_employee_can_be_added_by_hand_without_team(self):
        """A line without team starts with no allocation row, but one can be
        added by hand on the employee page: it takes the plan quantity, the
        remaining 100% weight and the piece rate of its line."""
        employee = self.env['hr.employee'].create({'name': 'BR Manual Operator'})
        mo = self._create_mo(self.product, self.bom, self.route, 4.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        self.assertFalse(wizard.employee_line_ids)
        line = wizard.line_ids[0]

        row = self.env['mes.batch.work.report.employee'].with_context(
            default_line_id=line.id,
        ).create({
            'wizard_id': wizard.id,
            'line_id': line.id,
            'employee_id': employee.id,
        })
        self.assertEqual(wizard.employee_line_ids, row)
        self.assertAlmostEqual(row.qty, line.plan_qty)
        self.assertAlmostEqual(row.weight, 100.0)
        self.assertFalse(row.weight_fixed)
        self.assertAlmostEqual(row.piece_unit_price, line.node_id.piece_unit_price)
        self.assertAlmostEqual(row.piece_rate_factor, 1.0)

        wizard.action_submit()
        report = self.env['mes.work.report'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertTrue(report)
        self.assertEqual(len(report.line_ids), 1)
        self.assertEqual(report.line_ids.employee_id, employee)
        self.assertAlmostEqual(report.line_ids.weight, 100.0)

    def test_17_pass_node_overreport_blocked_and_partial_report(self):
        """Pass node forbids over-reporting above unreported pass logs and
        supports partial reporting with FIFO pass-log consumption."""
        route = self.env['mes.route'].create({
            'name': 'Pass Partial Route',
            'code': 'RT-PASS-PARTIAL',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        pass_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'SNP17',
            'name': 'SN Pass 17',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        route.action_activate()
        mo = self._create_mo(self.product, self.bom, route, 5.0)
        units = self._create_sn_units(mo, 5, prefix='SN-T17')
        for unit in units:
            unit.action_pass(pass_node, self.wc)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        line = wizard.line_ids[0]
        self.assertAlmostEqual(line.qty_good, 5.0)

        # Over-reporting (6 > 5) is blocked on submit.
        line.write({'qty_good': 6.0})
        with self.assertRaises(UserError):
            wizard.action_submit()

        # Partial report (3 of 5) succeeds and marks 3 pass logs reported.
        line.write({'qty_good': 3.0})
        wizard.action_submit()

        reports = self.env['mes.work.report'].search([('mo_id', '=', mo.id)])
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports.is_aggregated_from_pass)
        self.assertAlmostEqual(reports.qty_good, 3.0)
        logs = self.env['mes.pass.log'].search(
            [('mo_id', '=', mo.id), ('node_id', '=', pass_node.id)],
            order='pass_time asc, id asc',
        )
        self.assertEqual(len(logs.filtered('reported')), 3)
        self.assertEqual(logs[:3].mapped('work_report_id'), reports)
        self.assertFalse(any(logs[3:].mapped('reported')))

        # Re-opening wizard auto-fills remaining 2 and submits cleanly.
        wizard2 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard2._onchange_mo_ids()
        self.assertAlmostEqual(wizard2.line_ids[0].qty_good, 2.0)
        wizard2.action_submit()
        self.assertEqual(len(logs.filtered('reported')), 5)

    def test_18_cancel_pass_report_releases_pass_logs(self):
        """Cancelling a pass-node work report releases its pass logs so they
        appear again in batch work report."""
        route = self.env['mes.route'].create({
            'name': 'Pass Cancel Release Route',
            'code': 'RT-PASS-CANCEL',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        pass_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'SNP18',
            'name': 'SN Pass 18',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        batch_end = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 20,
            'code': 'END18',
            'name': 'End 18',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        self.env['mes.route.edge'].create({
            'route_id': route.id,
            'from_node_id': pass_node.id,
            'to_node_id': batch_end.id,
            'condition_type': 'pass',
        })
        route.action_activate()
        mo = self._create_mo(self.product, self.bom, route, 4.0)
        units = self._create_sn_units(mo, 3, prefix='SN-T18')
        for unit in units:
            unit.action_pass(pass_node, self.wc)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        wizard.line_ids.filtered(lambda l: l.node_id == batch_end).write({'qty_good': 0.0})
        wizard.action_submit()

        report = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', pass_node.id),
        ])
        self.assertEqual(len(report), 1)
        logs = self.env['mes.pass.log'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', pass_node.id),
        ])
        self.assertTrue(all(l.reported and l.work_report_id == report for l in logs))

        # Cancel releases the pass logs.
        report.action_cancel()
        self.assertTrue(all(not l.reported and not l.work_report_id for l in logs))

        # Re-open batch wizard: all 3 unreported pass logs are pre-filled again.
        wizard2 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard2._onchange_mo_ids()
        pass_line = wizard2.line_ids.filtered(lambda l: l.node_id == pass_node)
        self.assertAlmostEqual(pass_line.qty_good, 3.0)
        wizard2.line_ids.filtered(lambda l: l.node_id == batch_end).write({'qty_good': 0.0})
        wizard2.action_submit()
        self.assertTrue(all(l.reported for l in logs))

    def test_19_terminal_pass_node_partial_receipt_no_premature_close(self):
        """Partial batch report on a terminal pass node receives ONLY the
        reported qty (never all done units) and does not prematurely close MO."""
        route = self.env['mes.route'].create({
            'name': 'Terminal Pass Receipt Route',
            'code': 'RT-TERM-PASS',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        pass_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'TERM-SNP',
            'name': 'Terminal SN Pass',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        route.action_activate()

        # 1) Non-serial product: 5 units done, report 3 -> receipt 3, MO stays open.
        mo = self._create_mo(self.product, self.bom, route, 5.0)
        for unit in self._create_sn_units(mo, 5, prefix='SN-T19-N'):
            unit.action_pass(pass_node, self.wc)
        self.assertEqual(len(mo.mes_unit_ids.filtered(lambda u: u.state == 'done')), 5)

        wiz1 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wiz1._onchange_mo_ids()
        wiz1.line_ids.write({'qty_good': 3.0})
        action1 = wiz1.action_submit()
        self.assertEqual(action1['res_model'], 'stock.picking')
        picking1 = self.env['stock.picking'].browse(action1['res_id'])
        self.assertAlmostEqual(sum(picking1.move_ids.mapped('product_uom_qty')), 3.0)
        self.assertAlmostEqual(mo.qty_produced, 3.0)
        self.assertNotEqual(mo.state, 'done')

        # Round 2: report remaining 2 -> receipt 2, MO closes.
        wiz2 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wiz2._onchange_mo_ids()
        self.assertAlmostEqual(wiz2.line_ids.qty_good, 2.0)
        action2 = wiz2.action_submit()
        picking2 = self.env['stock.picking'].browse(action2['res_id'])
        self.assertAlmostEqual(sum(picking2.move_ids.mapped('product_uom_qty')), 2.0)
        self.assertAlmostEqual(mo.qty_produced, 5.0)
        self.assertEqual(mo.state, 'done')

        # 2) Serial-tracked product: 5 units done, report 3 -> receives exactly 3 SNs.
        product_sn = self.env['product.product'].create({
            'name': 'Batch Report Serial Product',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'serial',
            'default_code': 'BR-SN1',
        })
        bom_sn = self.env['mrp.bom'].create({
            'product_tmpl_id': product_sn.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': self.component.id,
                'product_qty': 1.0,
            })],
        })
        mo_sn = self._create_mo(product_sn, bom_sn, route, 5.0)
        sn_units = self._create_sn_units(mo_sn, 5, prefix='SN-T19-S')
        for unit in sn_units:
            unit.action_pass(pass_node, self.wc)

        wiz_sn1 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo_sn.ids)],
        })
        wiz_sn1._onchange_mo_ids()
        wiz_sn1.line_ids.write({'qty_good': 3.0})
        action_sn1 = wiz_sn1.action_submit()
        picking_sn1 = self.env['stock.picking'].browse(action_sn1['res_id'])
        self.assertAlmostEqual(sum(picking_sn1.move_ids.mapped('product_uom_qty')), 3.0)
        self.assertAlmostEqual(mo_sn.qty_produced, 3.0)
        self.assertNotEqual(mo_sn.state, 'done')
        self.assertEqual(len(sn_units.filtered('synced_to_erp')), 3)

        wiz_sn2 = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo_sn.ids)],
        })
        wiz_sn2._onchange_mo_ids()
        self.assertAlmostEqual(wiz_sn2.line_ids.qty_good, 2.0)
        action_sn2 = wiz_sn2.action_submit()
        picking_sn2 = self.env['stock.picking'].browse(action_sn2['res_id'])
        self.assertAlmostEqual(sum(picking_sn2.move_ids.mapped('product_uom_qty')), 2.0)
        self.assertAlmostEqual(mo_sn.qty_produced, 5.0)
        self.assertEqual(mo_sn.state, 'done')
        self.assertEqual(len(sn_units.filtered('synced_to_erp')), 5)

    def test_20_upstream_pass_node_caps_downstream_batch_node(self):
        """When upstream sn_pass only passed 3 of 5 planned units, downstream
        terminal batch_report is capped at 3 both on load and on submit."""
        route = self.env['mes.route'].create({
            'name': 'Pass To Batch Chain Route',
            'code': 'RT-PASS-BATCH',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        pass_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'SNP20',
            'name': 'SN Pass 20',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        batch_node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 20,
            'code': 'PACK20',
            'name': 'Pack 20',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([self.wc.id])],
        })
        self.env['mes.route.edge'].create({
            'route_id': route.id,
            'from_node_id': pass_node.id,
            'to_node_id': batch_node.id,
            'condition_type': 'pass',
        })
        route.action_activate()
        mo = self._create_mo(self.product, self.bom, route, 5.0)
        for unit in self._create_sn_units(mo, 3, prefix='SN-T20'):
            unit.action_pass(pass_node, self.wc)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
        })
        wizard._onchange_mo_ids()
        pass_line = wizard.line_ids.filtered(lambda l: l.node_id == pass_node)
        batch_line = wizard.line_ids.filtered(lambda l: l.node_id == batch_node)
        self.assertAlmostEqual(pass_line.qty_good, 3.0)
        self.assertAlmostEqual(batch_line.qty_good, 3.0)

        # Even if downstream is forced to 5, submit clamps it to 3.
        batch_line.write({'qty_good': 5.0})
        action = wizard.action_submit()
        self.assertEqual(action['res_model'], 'stock.picking')
        picking = self.env['stock.picking'].browse(action['res_id'])
        self.assertAlmostEqual(sum(picking.move_ids.mapped('product_uom_qty')), 3.0)
        self.assertAlmostEqual(mo.qty_produced, 3.0)
        batch_report = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('node_id', '=', batch_node.id),
        ])
        self.assertAlmostEqual(batch_report.qty_good, 3.0)

    def test_21_rework_wizard_pays_node_price_full_factor(self):
        """A rework report submitted through the batch wizard pays the normal
        node price with a factor of 1.0: the employee rows carry the node rate
        price and the report line amount is operator qty x price x 1.0."""
        team = self._employee_team()
        mo = self._create_mo(self.product, self.bom, self.route, 10.0)
        # NG pool the hand-typed rework quantities are bound by
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 8.0,
            'qty_ng': 2.0,
        }).action_confirm()

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
            'report_type': 'rework',
        })
        wizard._onchange_mo_ids()
        line = wizard.line_ids[0]
        self.assertAlmostEqual(line.qty_good, 2.0)
        self.assertEqual(len(wizard.employee_line_ids), 2)
        for row in wizard.employee_line_ids:
            self.assertAlmostEqual(row.piece_unit_price, self.node.piece_unit_price)
            self.assertAlmostEqual(row.piece_rate_factor, 1.0)

        wizard.action_submit()

        rework = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id), ('report_type', '=', 'rework'),
        ])
        self.assertEqual(len(rework), 1)
        self.assertEqual(rework.state, 'confirmed')
        self.assertEqual(len(rework.line_ids), 2)
        for rep_line in rework.line_ids:
            self.assertAlmostEqual(rep_line.piece_unit_price, self.node.piece_unit_price)
            self.assertAlmostEqual(rep_line.piece_rate_factor, 1.0, places=4)
            self.assertAlmostEqual(rep_line.piece_qty, 2.0)
            # amount = operator qty x normal node price x 1.0
            self.assertAlmostEqual(
                rep_line.piece_amount,
                round(2.0 * self.node.piece_unit_price * 1.0, 2),
                places=2,
            )

    def _three_member_team(self):
        employees = self.env['hr.employee'].create([
            {'name': 'BR Weight Member 1'},
            {'name': 'BR Weight Member 2'},
            {'name': 'BR Weight Member 3'},
        ])
        return self.env['mes.team'].create({
            'code': 'BR-TEAM-W3',
            'name': 'Batch Weight Team',
            'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [
                Command.create({'employee_id': employees[0].id, 'weight': 50.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[1].id, 'weight': 30.0, 'weight_fixed': True}),
                Command.create({'employee_id': employees[2].id, 'weight': 20.0, 'weight_fixed': True}),
            ],
        })

    def test_22_split_by_weight_multiplies_amount_by_weight(self):
        """Split-by-weight mode: the row quantity stays the full good qty and
        the piece amount multiplies the operator weight (qty x price x
        weight%, e.g. 1000 x 0.8 x 50%), on the wizard rows and on the report
        lines the submit creates."""
        team = self._three_member_team()
        mo = self._create_mo(self.product, self.bom, self.route, 1000.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
            'qty_calc_mode': 'weight',
        })
        wizard._onchange_mo_ids()

        self.assertEqual(set(wizard.line_ids.mapped('qty_calc_mode')), {'weight'})
        rows = wizard.employee_line_ids
        self.assertEqual(len(rows), 3)
        # the quantity is NOT split: every row still carries the full good qty
        self.assertEqual(set(rows.mapped('qty')), {1000.0})
        by_weight = {row.weight: row for row in rows}
        self.assertAlmostEqual(by_weight[50.0].piece_amount, round(1000.0 * 10.0 * 0.5, 2))
        self.assertAlmostEqual(by_weight[30.0].piece_amount, round(1000.0 * 10.0 * 0.3, 2))
        self.assertAlmostEqual(by_weight[20.0].piece_amount, round(1000.0 * 10.0 * 0.2, 2))

        wizard.action_submit()

        report = self.env['mes.work.report'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(len(report.line_ids), 3)
        self.assertEqual(set(report.line_ids.mapped('qty_calc_mode')), {'weight'})
        rep_by_weight = {line.weight: line for line in report.line_ids}
        for weight, share in ((50.0, 0.5), (30.0, 0.3), (20.0, 0.2)):
            self.assertAlmostEqual(rep_by_weight[weight].piece_qty, 1000.0)
            self.assertAlmostEqual(
                rep_by_weight[weight].piece_amount,
                round(1000.0 * 10.0 * share, 2),
            )
        # the crew total is the full qty x price, shared by weight
        self.assertAlmostEqual(
            sum(report.line_ids.mapped('piece_amount')), round(1000.0 * 10.0, 2))

    def test_23_by_quantity_default_ignores_weight(self):
        """Default mode: the weight stays a crew reference and does not enter
        the amount (qty x price), for wizard rows and report lines alike."""
        team = self._employee_team()
        mo = self._create_mo(self.product, self.bom, self.route, 1000.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
        })
        wizard._onchange_mo_ids()

        self.assertEqual(wizard.qty_calc_mode, 'qty')
        self.assertEqual(set(wizard.line_ids.mapped('qty_calc_mode')), {'qty'})
        self.assertEqual(set(wizard.employee_line_ids.mapped('qty')), {1000.0})
        for row in wizard.employee_line_ids:
            self.assertAlmostEqual(row.piece_amount, round(1000.0 * 10.0 * 1.0, 2))

        wizard.action_submit()

        report = self.env['mes.work.report'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertEqual(set(report.line_ids.mapped('qty_calc_mode')), {'qty'})
        for line in report.line_ids:
            self.assertAlmostEqual(line.piece_amount, round(1000.0 * 10.0 * 1.0, 2))

    def test_24_mode_onchange_pushes_lines_and_recomputes_amounts(self):
        """Switching the wizard calc mode pushes it to every order line: the
        amounts follow through the related field (no row sync needed) and
        switching back restores the by-quantity amounts."""
        team = self._employee_team()
        mo = self._create_mo(self.product, self.bom, self.route, 1000.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
        })
        wizard._onchange_mo_ids()
        self.assertEqual(set(wizard.employee_line_ids.mapped('piece_amount')), {10000.0})

        wizard.qty_calc_mode = 'weight'
        wizard._onchange_qty_calc_mode()
        self.assertEqual(set(wizard.line_ids.mapped('qty_calc_mode')), {'weight'})
        self.assertEqual(set(wizard.employee_line_ids.mapped('piece_amount')), {5000.0})
        # the quantity never moved
        self.assertEqual(set(wizard.employee_line_ids.mapped('qty')), {1000.0})

        wizard.qty_calc_mode = 'qty'
        wizard._onchange_qty_calc_mode()
        self.assertEqual(set(wizard.employee_line_ids.mapped('piece_amount')), {10000.0})

    def test_25_weight_edit_updates_amount_in_weight_mode(self):
        """In split-by-weight mode editing a weight reprices the amount on the
        spot (the compute follows the weight); the row quantity is untouched."""
        team = self._employee_team()
        mo = self._create_mo(self.product, self.bom, self.route, 1000.0)

        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(mo.ids)],
            'team_id': team.id,
            'qty_calc_mode': 'weight',
        })
        wizard._onchange_mo_ids()

        rows = wizard.employee_line_ids
        rows[0].write({'weight': 60.0, 'weight_fixed': True})
        rows[1].write({'weight': 40.0, 'weight_fixed': True})

        self.assertAlmostEqual(rows[0].piece_amount, round(1000.0 * 10.0 * 0.6, 2))
        self.assertAlmostEqual(rows[1].piece_amount, round(1000.0 * 10.0 * 0.4, 2))
        self.assertEqual(set(rows.mapped('qty')), {1000.0})
