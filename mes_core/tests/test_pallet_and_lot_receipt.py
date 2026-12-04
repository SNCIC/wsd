# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPalletAndLotReceipt(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.route = cls.env['mes.route'].create({
            'name': 'Pallet Receipt Test Route',
            'code': 'RT-PALLET-TEST',
            'state': 'draft',
        })
        cls.node_end = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'name': 'Final Pack',
            'code': 'PACK',
            'sequence': 10,
        })
        cls.route.action_activate()
        cls.serial_product = cls.env['product.product'].create({
            'name': 'Smart Meter Serial',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'serial',
        })
        cls.lot_product = cls.env['product.product'].create({
            'name': 'Sensor Module Batch',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })

    def test_pallet_receive_nameplate_serial_and_rework_secondary_receipt(self):
        mo = self.env['mrp.production'].create({
            'product_id': self.serial_product.id,
            'product_qty': 2.0,
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()

        u1 = self.env['mes.unit'].create({
            'sn': 'INT-SN-001',
            'mo_id': mo.id,
            'product_id': self.serial_product.id,
            'route_id': self.route.id,
            'state': 'done',
        })
        u2 = self.env['mes.unit'].create({
            'sn': 'INT-SN-002',
            'mo_id': mo.id,
            'product_id': self.serial_product.id,
            'route_id': self.route.id,
            'state': 'done',
        })
        # Bind nameplate SN only on u1 first to verify missing nameplate block
        u1.action_bind_external_sn('NP-GRID-1001')

        pallet = self.env['mes.package'].create({
            'code': 'PLT-TEST-001',
            'package_type': 'pallet',
            'mo_id': mo.id,
            'product_id': self.serial_product.id,
            'capacity': 10,
        })
        box = self.env['mes.package'].create({
            'code': 'BOX-TEST-001',
            'package_type': 'box',
            'parent_id': pallet.id,
            'mo_id': mo.id,
            'product_id': self.serial_product.id,
            'capacity': 2,
        })
        box.action_bind_unit(u1)
        box.action_bind_unit(u2)

        with self.assertRaises(UserError):
            self.env['mes.package'].action_scan_pallet_receive('PLT-TEST-001')

        # Bind missing nameplate SN on u2 and retry pallet receipt
        u2.action_bind_external_sn('NP-GRID-1002')
        res = self.env['mes.package'].action_scan_pallet_receive('PLT-TEST-001')
        self.assertEqual(res['unit_count'], 2)
        self.assertCountEqual(res['lot_names'], ['NP-GRID-1001', 'NP-GRID-1002'])
        self.assertEqual(mo.state, 'done')
        self.assertTrue(pallet.synced_to_erp)
        self.assertTrue(box.stock_package_id)

        # Verify stock.lot created by nameplate SN (external_sn), not internal SN
        lot1 = self.env['stock.lot'].search([
            ('name', '=', 'NP-GRID-1001'),
            ('product_id', '=', self.serial_product.id),
        ])
        lot2 = self.env['stock.lot'].search([
            ('name', '=', 'NP-GRID-1002'),
            ('product_id', '=', self.serial_product.id),
        ])
        self.assertTrue(lot1)
        self.assertTrue(lot2)

        # Duplicate receipt of same pallet must be blocked
        with self.assertRaises(UserError):
            self.env['mes.package'].action_scan_pallet_receive('PLT-TEST-001')

        # Rework secondary receipt: reuse u1 on a rework MO; while NP-GRID-1001 is still on-hand, receipt must be blocked
        mo_rework = self.env['mrp.production'].create({
            'product_id': self.serial_product.id,
            'product_qty': 1.0,
            'mes_route_id': self.route.id,
        })
        mo_rework.action_confirm()
        u1.write({
            'mo_id': mo_rework.id,
            'package_id': False,
            'synced_to_erp': False,
            'sync_batch_id': False,
        })
        pallet_rw = self.env['mes.package'].create({
            'code': 'PLT-RW-001',
            'package_type': 'pallet',
            'mo_id': mo_rework.id,
            'product_id': self.serial_product.id,
            'capacity': 10,
        })
        box_rw = self.env['mes.package'].create({
            'code': 'BOX-RW-001',
            'package_type': 'box',
            'parent_id': pallet_rw.id,
            'mo_id': mo_rework.id,
            'product_id': self.serial_product.id,
            'capacity': 1,
        })
        box_rw.action_bind_unit(u1)

        with self.assertRaises(UserError):
            pallet_rw.action_pallet_receive_to_erp()

        # Simulate rework issue (consume on-hand stock) + bureau nameplate rebind -> secondary receipt succeeds
        quants = self.env['stock.quant'].search([
            ('lot_id', '=', lot1.id),
            ('location_id.usage', '=', 'internal'),
        ])
        quants.write({'quantity': 0.0})

        u1.action_rebind_external_sn('NP-GRID-2001', old_disposition='void', reason='Bureau rework relabel')
        res_rw = pallet_rw.action_pallet_receive_to_erp()
        self.assertEqual(res_rw['lot_names'], ['NP-GRID-2001'])
        self.assertEqual(mo_rework.state, 'done')

    def test_lot_batch_receipt_and_mo_work_report_action(self):
        mo = self.env['mrp.production'].create({
            'product_id': self.lot_product.id,
            'product_qty': 10.0,
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()

        action = mo.action_open_work_report()
        self.assertEqual(action['res_model'], 'mes.work.report')
        self.assertEqual(action['context'].get('default_mo_id'), mo.id)

        batch = self.env['mes.erp.sync.batch'].create({
            'mo_id': mo.id,
            'sync_mode': 'complete_mo',
            'lot_name': 'LOT-20261204-01',
            'qty_done': 10.0,
        })
        batch.action_sync_to_erp()
        self.assertEqual(mo.state, 'done')
        self.assertEqual(batch.lot_id.name, 'LOT-20261204-01')
        self.assertIn(batch.lot_id, mo.move_finished_ids.mapped('move_line_ids.lot_id'))
