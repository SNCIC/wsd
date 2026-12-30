# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.exceptions import UserError
from odoo import fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install', 'mes_core')
class TestThreeCodeLifecycle(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': '3-Code Test Device',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_asm = cls.env['mrp.workcenter'].create({
            'name': 'Assembly Station 01',
            'wc_type': 'station',
            'station_code': 'WC-3C-ASM',
        })
        cls.wc_pack = cls.env['mrp.workcenter'].create({
            'name': 'Packing Station 01',
            'wc_type': 'station',
            'station_code': 'WC-3C-PACK',
        })
        cls.tpl_asm = cls.env['mes.operation.template'].create({
            'code': '3C-ASM', 'name': 'Housing Assembly', 'node_type': 'start',
        })
        cls.tpl_pack = cls.env['mes.operation.template'].create({
            'code': '3C-PACK', 'name': 'Final Packing', 'node_type': 'pack',
        })
        cls.wc_asm.write({'operation_template_ids': [fields.Command.link(cls.tpl_asm.id)]})
        cls.wc_pack.write({'operation_template_ids': [fields.Command.link(cls.tpl_pack.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': '3-Code Route',
            'code': 'RT-3C-TEST',
            'version': '1.0',
        })
        cls.node_asm = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'template_id': cls.tpl_asm.id,
            'code': 'ASM',
            'name': 'Housing Assembly',
            'node_type': 'start',
            'track_mode': 'sn_pass',
        })
        cls.node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'template_id': cls.tpl_pack.id,
            'code': 'PACK',
            'name': 'Final Packing',
            'node_type': 'pack',
            'track_mode': 'sn_pass',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_asm.id,
            'to_node_id': cls.node_pack.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 5.0,
            'mes_route_id': cls.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        cls.unit1 = cls.env['mes.unit'].create({
            'sn': 'INT-3C-001',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'route_id': cls.route.id,
            'allowed_next_node_ids': [(6, 0, [cls.node_asm.id])],
        })
        cls.unit2 = cls.env['mes.unit'].create({
            'sn': 'INT-3C-002',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'route_id': cls.route.id,
            'allowed_next_node_ids': [(6, 0, [cls.node_asm.id])],
        })

        # Operator user (non-manager)
        group_user = cls.env.ref('mes_core.mes_core_group_user')
        cls.operator_user = cls.env['res.users'].create({
            'name': 'MES 3C Operator',
            'login': 'mes_3c_operator_test',
            'email': 'mes_3c_op@example.com',
            'group_ids': [(6, 0, [cls.env.ref('base.group_user').id, group_user.id])],
        })

    def test_01_upstream_bind_dual_code_scan_and_packing_verify(self):
        # 1. Bind external nameplate SN upstream at non-packing station
        self.unit1.action_bind_external_sn('EXT-NP-001', node=self.node_asm, workcenter=self.wc_asm)
        self.assertEqual(self.unit1.external_sn, 'EXT-NP-001')

        # 2. Pass ASM station by scanning external nameplate SN (dual-code lookup)
        res = self.env['mes.unit'].action_scan_pass(
            sn='EXT-NP-001',
            node_id=self.node_asm.id,
            workcenter_id=self.wc_asm.id,
            result='pass',
        )
        self.assertEqual(res['unit_id'], self.unit1.id)
        self.assertEqual(self.unit1.current_node_id, self.node_asm)

        # 3. Packing verification: mismatched nameplate SN MUST be rejected (no silent overwrite)
        box = self.env['mes.package'].create({
            'code': 'BOX-3C-001',
            'package_type': 'box',
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'capacity': 2,
        })
        with self.assertRaises(UserError):
            box.action_bind_unit(self.unit1, external_sn='EXT-WRONG-999')
        self.assertEqual(self.unit1.external_sn, 'EXT-NP-001')

        # 4. Packing verification with matching nameplate SN succeeds
        box.action_bind_unit(self.unit1, external_sn='EXT-NP-001')
        self.assertEqual(self.unit1.package_id, box)
        self.assertEqual(box.packed_qty, 1)

        # 5. Packing unit2 after upstream bind without passing external_sn keeps existing external_sn
        self.unit2.action_bind_external_sn('EXT-NP-002')
        box.action_bind_unit(self.unit2)
        self.assertEqual(self.unit2.external_sn, 'EXT-NP-002')
        self.assertEqual(self.unit2.package_id, box)
        self.assertEqual(box.state, 'sealed')  # auto-sealed at capacity 2

    def test_02_controlled_unbind_release_void_and_pool_sync(self):
        self.unit1.action_bind_external_sn('EXT-REL-001')

        # Operator cannot unbind
        with self.assertRaises(UserError):
            self.unit1.with_user(self.operator_user).action_unbind_external_sn(
                disposition='release', reason='Wrong scan'
            )

        # Reason is mandatory
        with self.assertRaises(UserError):
            self.unit1.action_unbind_external_sn(disposition='release', reason='   ')

        # Manager releases EXT-REL-001 -> can be reused on unit2
        self.unit1.action_unbind_external_sn(disposition='release', reason='Scanned wrong board')
        self.assertFalse(self.unit1.external_sn)
        self.unit2.action_bind_external_sn('EXT-REL-001')
        self.assertEqual(self.unit2.external_sn, 'EXT-REL-001')

        # Manager voids EXT-REL-001 -> permanently blocked from binding again
        self.unit2.action_unbind_external_sn(disposition='void', reason='Label physically torn')
        self.assertFalse(self.unit2.external_sn)
        with self.assertRaises(UserError):
            self.unit1.action_bind_external_sn('EXT-REL-001')

        # Audit logs are immutable
        logs = self.unit1.binding_log_ids
        self.assertTrue(logs)
        with self.assertRaises(UserError):
            logs[0].write({'reason': 'tampered'})
        with self.assertRaises(UserError):
            logs[0].unlink()

    def test_03_unpack_container_hierarchy_and_state_redlines(self):
        pallet = self.env['mes.package'].create({
            'code': 'PAL-3C-001',
            'package_type': 'pallet',
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'capacity': 10,
        })
        box = self.env['mes.package'].create({
            'code': 'BOX-3C-002',
            'package_type': 'box',
            'parent_id': pallet.id,
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'capacity': 1,
        })
        self.unit1.action_bind_external_sn('EXT-PK-001')
        box.action_bind_unit(self.unit1)
        self.assertEqual(box.state, 'sealed')
        pallet.action_seal()

        # Sealed box cannot unpack directly
        with self.assertRaises(UserError):
            box.action_unbind_unit(self.unit1, reason='OQC kickout')

        # Box inside sealed pallet cannot reopen until pallet is reopened
        with self.assertRaises(UserError):
            box.action_reopen(reason='Need OQC rework')

        # Reopen pallet -> reopen box -> unpack unit1 (external_sn MUST remain intact!)
        pallet.action_reopen(reason='OQC sample check')
        box.action_reopen(reason='OQC sample check')
        box.action_unbind_unit(self.unit1, reason='OQC sample kickout')
        self.assertFalse(self.unit1.package_id)
        self.assertEqual(self.unit1.external_sn, 'EXT-PK-001')
        self.assertEqual(box.packed_qty, 0)

        # Scrapped unit cannot release nameplate SN for reuse (only void allowed)
        self.unit1.write({'state': 'scrapped'})
        with self.assertRaises(UserError):
            self.unit1.action_unbind_external_sn(disposition='release', reason='Try reuse scrapped')

        # Synced-to-ERP unit cannot unbind nameplate or unpack
        self.unit2.action_bind_external_sn('EXT-ERP-001')
        box.action_bind_unit(self.unit2)
        box.action_reopen(reason='Test ERP block')
        self.unit2.write({'synced_to_erp': True})
        with self.assertRaises(UserError):
            self.unit2.action_unbind_external_sn(disposition='void', reason='Already in ERP')
        with self.assertRaises(UserError):
            box.action_unbind_unit(self.unit2, reason='Already in ERP')
