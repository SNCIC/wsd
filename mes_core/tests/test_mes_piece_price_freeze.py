# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesNodePiecePrice(TransactionCase):
    """Node piece unit price: field default, cloning retention, and designer payload."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'mail_create_nolog': True, 'tracking_disable': True})
        cls.route = cls.env['mes.route'].create({
            'name': 'Piece Rate Route',
            'code': 'RT-PIECE-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'piece_unit_price': 0.35,
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'FCT',
            'name': 'FCT Test',
            'node_type': 'inspect',
        })

    def test_01_piece_unit_price_default_and_value(self):
        self.assertAlmostEqual(self.node_smt.piece_unit_price, 0.35, places=4)
        # Nodes default to 0.0 when no price is configured
        self.assertAlmostEqual(self.node_fct.piece_unit_price, 0.0, places=4)

    def test_02_clone_route_structure_keeps_piece_unit_price(self):
        cloned_route, node_map = self.route._clone_route_structure({'state': 'draft', 'version': '2.0'})
        cloned_smt = node_map[self.node_smt.id]
        self.assertAlmostEqual(cloned_smt.piece_unit_price, 0.35, places=4)
        self.assertNotEqual(cloned_smt.id, self.node_smt.id)
        # New version cloning goes through the same code path (auto-bumps version)
        new_version = self.route.action_create_new_version()
        res = self.env['mes.route.node'].search([
            ('route_id', '=', new_version['res_id']),
            ('code', '=', 'SMT'),
        ], limit=1)
        self.assertAlmostEqual(res.piece_unit_price, 0.35, places=4)

    def test_03_dag_graph_data_contains_price(self):
        data = self.route.get_dag_graph_data()
        node = next(n for n in data['nodes'] if n['code'] == 'SMT')
        self.assertAlmostEqual(node['piece_unit_price'], 0.35, places=4)


@tagged('post_install', '-at_install')
class TestMesWorkReportPieceAmount(TransactionCase):
    """Work report line piece_unit_price bring-out and piece_amount computation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'mail_create_nolog': True, 'tracking_disable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Piece Rate Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.workcenter = cls.env['mrp.workcenter'].create({
            'name': 'Piece Station 1',
            'wc_type': 'station',
            'station_code': 'ST-PP-01',
            'andon_fpy_window': 0,
            'andon_consecutive_ng_limit': 0,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Piece Rate Route B',
            'code': 'RT-PIECE-02',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'PACK',
            'name': 'Packing',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'report_mode': 'manual_batch',
            'piece_unit_price': 0.5,
            'workcenter_ids': [fields.Command.set([cls.workcenter.id])],
        })
        cls.route.action_activate()
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 100.0,
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()
        cls.team = cls.env['mes.team'].create({
            'code': 'TEAM-PP',
            'name': 'Piece Rate Team',
            'shift': 'day',
            'member_ids': [
                fields.Command.create({'employee_id': emp.id})
                for emp in cls.env['hr.employee'].create([
                    {'name': 'Operator Piece One'},
                    {'name': 'Operator Piece Two'},
                ])
            ],
        })

    def _create_report(self, report_type='normal', qty_good=10.0):
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_pack.id,
            'workcenter_id': self.workcenter.id,
            'team_id': self.team.id,
            'report_type': report_type,
            'start_time': fields.Datetime.now(),
            'end_time': fields.Datetime.now(),
            'qty_good': qty_good,
            'qty_ng': 0.0,
            'qty_scrap': 0.0,
        })
        report.action_load_team_members()
        return report

    def test_01_auto_lines_bring_node_unit_price(self):
        report = self._create_report(qty_good=10.0)
        self.assertEqual(len(report.line_ids), 2)
        for line in report.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 0.5, places=4)

    def test_02_piece_amount_formula(self):
        report = self._create_report(qty_good=10.0)
        report.action_confirm()
        # qty_good 10 shared 50% / 50% by the two team members
        self.assertAlmostEqual(sum(report.line_ids.mapped('weight')), 100.0, places=2)
        for line in report.line_ids:
            # piece qty = good qty on every line (no per-operator split)
            self.assertAlmostEqual(line.piece_qty, 10.0, places=4)
            self.assertAlmostEqual(line.weight, 50.0, places=2)
            # normal report: factor 1.0 (legacy field, unused in the formula)
            self.assertAlmostEqual(line.piece_rate_factor, 1.0, places=4)
            # amount = good qty x (weight / 100) x unit price = 10 x 0.5 x 0.5
            self.assertAlmostEqual(line.piece_amount, 10.0 * 0.5 * 0.5, places=4)

        # Direct line formula check: qty_good x (weight / 100) x price
        line = self.env['mes.work.report.line'].create({
            'report_id': report.id,
            'employee_id': self.team.member_ids[:1].employee_id.id,
            'weight': 100.0,
            'piece_qty': 8.0,
            'piece_unit_price': 1.25,
            'piece_rate_factor': 0.5,
        })
        # piece_qty is computed from the report good qty (8.0 is discarded)
        self.assertAlmostEqual(line.piece_qty, 10.0, places=4)
        self.assertAlmostEqual(line.piece_amount, 10.0 * 1.0 * 1.25, places=4)

    def test_03_rework_factor_zero_amount(self):
        # A normal report with 2 NG builds the pending NG pool (2) first
        normal = self._create_report(report_type='normal', qty_good=4.0)
        normal.write({'qty_ng': 2.0})
        normal.action_confirm()
        # Rework report recovering the 2 NG: unit price 0.0 (and legacy factor
        # 0.0) -> piece amounts are zero
        rework = self._create_report(report_type='rework', qty_good=2.0)
        rework.action_confirm()
        self.assertTrue(rework.line_ids)
        for line in rework.line_ids:
            self.assertAlmostEqual(line.piece_rate_factor, 0.0, places=4)
            self.assertAlmostEqual(line.piece_unit_price, 0.0, places=4)
            self.assertAlmostEqual(line.piece_amount, 0.0, places=4)


@tagged('post_install', '-at_install')
class TestMesUnitFreeze(TransactionCase):
    """Lightweight SN freeze: freeze/unfreeze actions and pass blocking."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'mail_create_nolog': True, 'tracking_disable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Freeze Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.workcenter = cls.env['mrp.workcenter'].create({
            'name': 'Freeze Station 1',
            'wc_type': 'station',
            'station_code': 'ST-FRZ-01',
            'andon_fpy_window': 0,
            'andon_consecutive_ng_limit': 0,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Freeze Route',
            'code': 'RT-FRZ-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_start = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'workcenter_ids': [fields.Command.set([cls.workcenter.id])],
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'PACK',
            'name': 'Packing',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_start.id,
            'to_node_id': cls.node_end.id,
            'condition_type': 'pass',
        })
        cls.route.action_activate()
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 2.0,
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()

    def _create_unit(self, sn):
        return self.env['mes.unit'].create({
            'sn': sn,
            'unit_type': 'pcba',
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        })

    def test_01_freeze_and_unfreeze_actions(self):
        unit = self._create_unit('SN-FRZ-001')
        self.assertFalse(unit.is_frozen)
        unit.action_freeze(reason='Quality hold: customer complaint')
        self.assertTrue(unit.is_frozen)
        self.assertEqual(unit.freeze_reason, 'Quality hold: customer complaint')
        # Freezing twice keeps the recorded reason
        unit.action_freeze(reason='')
        self.assertEqual(unit.freeze_reason, 'Quality hold: customer complaint')
        unit.action_unfreeze()
        self.assertFalse(unit.is_frozen)
        self.assertFalse(unit.freeze_reason)

    def test_02_frozen_unit_cannot_pass(self):
        unit = self._create_unit('SN-FRZ-002')
        unit.action_freeze('Traceability audit')
        with self.assertRaises(UserError):
            unit.action_pass(self.node_start, self.workcenter, result='pass')
        # scan entry point is blocked as well
        with self.assertRaises(UserError):
            self.env['mes.unit'].action_scan_pass(
                'SN-FRZ-002', self.node_start.id, self.workcenter.id, result='pass'
            )
        self.assertEqual(unit.state, 'new')

    def test_03_unfrozen_unit_can_pass(self):
        unit = self._create_unit('SN-FRZ-003')
        unit.action_freeze('Temporary hold')
        unit.action_unfreeze()
        res = unit.action_pass(self.node_start, self.workcenter, result='pass')
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(unit.state, 'in_progress')
        self.assertEqual(unit.allowed_next_node_ids, self.node_end)
