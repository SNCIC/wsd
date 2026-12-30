# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesNodePiecePrice(TransactionCase):
    """Node piece unit price: field default, cloning retention, and designer payload."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'mail_create_nolog': True, 'tracking_disable': True})
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': 'PIECE-SMT', 'name': 'SMT Placement', 'node_type': 'start',
        })
        cls.tpl_fct = cls.env['mes.operation.template'].create({
            'code': 'PIECE-FCT', 'name': 'FCT Test', 'node_type': 'inspect',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Piece Rate Route',
            'code': 'RT-PIECE-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_smt.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'piece_unit_price': 0.35,
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_fct.id,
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
        cls.tpl_start = cls.env['mes.operation.template'].create({
            'code': 'FRZ-SMT', 'name': 'SMT Placement', 'node_type': 'start',
        })
        cls.workcenter.write({'operation_template_ids': [fields.Command.link(cls.tpl_start.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Freeze Route',
            'code': 'RT-FRZ-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_start = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_start.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.tpl_end = cls.env['mes.operation.template'].create({
            'code': 'FRZ-PACK', 'name': 'Packing', 'node_type': 'normal',
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_end.id,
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
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 2.0,
            'mes_route_id': cls.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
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
