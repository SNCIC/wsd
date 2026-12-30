# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.exceptions import UserError
from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesQualityHold(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'Hold Test PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({'name': 'WC-HOLD-SMT', 'code': 'WC-HOLD-SMT'})
        cls.wc_fct = cls.env['mrp.workcenter'].create({'name': 'WC-HOLD-FCT', 'code': 'WC-HOLD-FCT'})
        cls.route = cls.env['mes.route'].create({
            'name': 'Hold Test Route',
            'code': 'RT-HOLD-01',
        })
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': 'HOLD-SMT', 'name': 'SMT', 'node_type': 'start',
        })
        cls.tpl_fct = cls.env['mes.operation.template'].create({
            'code': 'HOLD-FCT', 'name': 'FCT', 'node_type': 'normal',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'template_id': cls.tpl_smt.id,
            'name': 'SMT',
            'code': 'SMT',
            'sequence': 10,
            'track_mode': 'sn_pass',
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'template_id': cls.tpl_fct.id,
            'name': 'FCT',
            'code': 'FCT',
            'sequence': 20,
            'track_mode': 'sn_pass',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_fct.id,
        })
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 5.0,
            'mes_route_id': cls.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })

    def test_01_batch_hold_blocks_pass_and_packing_and_release_restores(self):
        units = self.mo.action_generate_mes_units(unit_type='pcba', prefix='HOLD-SN', qty=2)
        u1, u2 = units[0], units[1]

        # Move u1 to in_progress at SMT, leave u2 in new
        u1.action_pass(self.node_smt, workcenter=self.wc_smt, result='pass')
        self.assertEqual(u1.state, 'in_progress')
        self.assertEqual(u2.state, 'new')

        # Batch hold via wizard
        wiz_hold = self.env['mes.unit.hold.wizard'].with_context(
            active_model='mes.unit',
            active_ids=units.ids,
        ).create({
            'action_type': 'hold',
            'reason': 'Suspect solder paste batch containment',
        })
        self.assertEqual(wiz_hold.unit_count, 2)
        wiz_hold.action_confirm()

        self.assertEqual(u1.state, 'hold')
        self.assertEqual(u1.hold_previous_state, 'in_progress')
        self.assertEqual(u2.state, 'hold')
        self.assertEqual(u2.hold_previous_state, 'new')
        self.assertEqual(u1.hold_reason, 'Suspect solder paste batch containment')
        self.assertTrue(u1.hold_at)

        # Held unit cannot pass downstream station
        with self.assertRaises(UserError):
            u1.action_pass(self.node_fct, workcenter=self.wc_fct, result='pass')

        # Held unit cannot be packed
        pkg = self.env['mes.package'].create({
            'code': 'BOX-HOLD-001',
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'capacity': 10,
        })
        with self.assertRaises(UserError):
            pkg.action_bind_unit(u1)

        # Batch release via wizard (defaults to release when all selected are hold)
        wiz_release = self.env['mes.unit.hold.wizard'].with_context(
            active_model='mes.unit',
            active_ids=units.ids,
        ).create({
            'reason': '100% X-Ray screening passed',
        })
        self.assertEqual(wiz_release.action_type, 'release')
        wiz_release.action_confirm()

        # Restores exact pre-hold state
        self.assertEqual(u1.state, 'in_progress')
        self.assertEqual(u2.state, 'new')
        self.assertEqual(u1.release_note, '100% X-Ray screening passed')
        self.assertTrue(u1.released_at)

        # Can pass and pack again after release
        u1.action_pass(self.node_fct, workcenter=self.wc_fct, result='pass')
        self.assertEqual(u1.state, 'done')
        pkg.action_bind_unit(u1)
        self.assertEqual(u1.package_id, pkg)

    def test_02_panel_cascade_hold_and_release(self):
        panel = self.env['mes.unit'].create({
            'sn': 'HOLD-PNL-001',
            'unit_type': 'panel',
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [(6, 0, [self.node_smt.id])],
        })
        child_ok = self.env['mes.unit'].create({
            'sn': 'HOLD-PNL-001-1',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [(6, 0, [self.node_smt.id])],
        })
        child_xout = self.env['mes.unit'].create({
            'sn': 'HOLD-PNL-001-2',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'is_xout': True,
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
        })

        panel.action_quality_hold('Panel AOI false-call investigation')
        self.assertEqual(panel.state, 'hold')
        self.assertEqual(child_ok.state, 'hold')
        self.assertEqual(child_xout.state, 'new')

        panel.action_quality_release('Verified OK by IPQC')
        self.assertEqual(panel.state, 'new')
        self.assertEqual(child_ok.state, 'new')
