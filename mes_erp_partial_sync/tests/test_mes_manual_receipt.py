# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Tests for direct single-MO manual finished goods receipt."""

from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesManualReceipt(TransactionCase):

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
            'name': 'Manual Receipt Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product_lot = cls.env['product.product'].create({
            'name': 'Manual Receipt Lot Product',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.bom_lot = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product_lot.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })

        cls.product_serial = cls.env['product.product'].create({
            'name': 'Manual Receipt Serial Product',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'serial',
        })
        cls.bom_serial = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product_serial.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })

        cls.wc_batch = cls.env['mrp.workcenter'].create({
            'name': 'Manual Receipt Batch WC',
            'wc_type': 'station',
            'station_code': 'MR-ST-BATCH',
        })
        cls.wc_test = cls.env['mrp.workcenter'].create({
            'name': 'Manual Receipt Final Test WC',
            'wc_type': 'station',
            'station_code': 'MR-ST-TEST',
        })
        cls.uniq = 'MR' + uuid4().hex[:6].upper()
        cls.route_batch = cls.env['mes.route'].create({
            'name': 'Manual Receipt Batch Route',
            'code': 'RT-MR-BATCH',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.tpl_batch = cls.env['mes.operation.template'].create({
            'code': f'ASM-{cls.uniq}',
            'name': 'Final Assembly',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [Command.set([cls.wc_batch.id])],
        })
        cls.node_batch = cls.env['mes.route.node'].create({
            'route_id': cls.route_batch.id,
            'sequence': 10,
            'template_id': cls.tpl_batch.id,
            'code': 'ASM',
            'name': 'Final Assembly',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        activate_routes(cls.route_batch)

        cls.route_sn = cls.env['mes.route'].create({
            'name': 'Manual Receipt SN Route',
            'code': 'RT-MR-SN',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_sn = cls.env['mes.operation.template'].create({
            'code': f'TST-{cls.uniq}',
            'name': 'Final Test',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([cls.wc_test.id])],
        })
        cls.node_sn = cls.env['mes.route.node'].create({
            'route_id': cls.route_sn.id,
            'sequence': 10,
            'template_id': cls.tpl_sn.id,
            'code': 'TST',
            'name': 'Final Test',
            'node_type': 'start',
            'track_mode': 'sn_pass',
        })
        activate_routes(cls.route_sn)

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

    def test_01_lot_partial_manual_receipt_independent_pickings_and_auto_close(self):
        """Lot product: split qty < MES reported, independent store pickings, auto-close MO."""
        mo = self._create_mo(self.product_lot, self.bom_lot, self.route_batch, 100.0)

        # MES reports 60 good
        report1 = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'qty_good': 60.0,
        })
        report1.action_confirm()

        # First manual receipt: reduce qty to 50
        wiz1 = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        self.assertEqual(wiz1.available_receipt_qty, 60.0)
        wiz1.qty_to_receipt = 50.0
        action1 = wiz1.action_confirm_receipt()
        self.assertEqual(action1['res_model'], 'stock.picking')
        picking1 = self.env['stock.picking'].browse(action1['res_id'])
        self.assertEqual(sum(picking1.move_ids.mapped('product_uom_qty')), 50.0)
        self.assertNotEqual(mo.state, 'done')
        self.assertEqual(mo.qty_produced, 50.0)

        # Exceeding available qty (10 left) must fail
        wiz_over = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        self.assertEqual(wiz_over.available_receipt_qty, 10.0)
        wiz_over.qty_to_receipt = 20.0
        with self.assertRaises(UserError):
            wiz_over.action_confirm_receipt()

        # MES reports remaining 40 (total 100, unreceipted 50)
        report2 = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'qty_good': 40.0,
        })
        report2.action_confirm()

        # Second manual receipt while picking1 is still unvalidated -> MUST create independent picking2
        wiz2 = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        self.assertEqual(wiz2.available_receipt_qty, 50.0)
        wiz2.lot_name = 'CUSTOM-LOT-02'
        action2 = wiz2.action_confirm_receipt()
        picking2 = self.env['stock.picking'].browse(action2['res_id'])
        self.assertNotEqual(picking1.id, picking2.id)
        self.assertEqual(sum(picking1.move_ids.mapped('product_uom_qty')), 50.0)
        self.assertEqual(sum(picking2.move_ids.mapped('product_uom_qty')), 50.0)
        self.assertEqual(picking2.move_line_ids.mapped('lot_id.name'), ['CUSTOM-LOT-02'])

        # MO auto-completed, no backorder
        self.assertEqual(mo.state, 'done')

    def test_02_serial_without_nameplate_or_pallet(self):
        """Serial product without external_sn and without pallet falls back to unit.sn."""
        mo = self._create_mo(self.product_serial, self.bom_serial, self.route_sn, 4.0)
        units = self.env['mes.unit']
        for i in range(1, 5):
            units |= self.env['mes.unit'].create({
                'sn': f'MR-INT-{i:03d}',
                'mo_id': mo.id,
                'route_id': self.route_sn.id,
                'product_id': self.product_serial.id,
                'state': 'done',
            })

        # Receive first 2 units via wizard (no nameplate, no pallet)
        wiz = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        wiz.unit_ids = [Command.set(units[:2].ids)]
        action = wiz.action_confirm_receipt()
        picking1 = self.env['stock.picking'].browse(action['res_id'])
        self.assertEqual(
            set(picking1.move_line_ids.mapped('lot_id.name')),
            {'MR-INT-001', 'MR-INT-002'},
        )
        self.assertTrue(all(units[:2].mapped('synced_to_erp')))
        self.assertFalse(any(units[2:].mapped('synced_to_erp')))
        # Serial units get their ERP lot recorded for cross-order lot-checked claiming
        self.assertEqual(units[:2].mapped('erp_lot_id.name'), ['MR-INT-001', 'MR-INT-002'])
        self.assertFalse(any(units[2:].mapped('erp_lot_id')))
        self.assertNotEqual(mo.state, 'done')

    def test_03_box_and_pallet_binding_quick_receipt(self):
        """Box-to-pallet binding acts purely as quick input and posts directly on the MO."""
        mo = self._create_mo(self.product_serial, self.bom_serial, self.route_sn, 2.0)
        u1 = self.env['mes.unit'].create({
            'sn': 'MR-PKG-U1',
            'external_sn': 'NP-PKG-001',
            'mo_id': mo.id,
            'route_id': self.route_sn.id,
            'product_id': self.product_serial.id,
            'state': 'done',
        })
        u2 = self.env['mes.unit'].create({
            'sn': 'MR-PKG-U2',
            'mo_id': mo.id,
            'route_id': self.route_sn.id,
            'product_id': self.product_serial.id,
            'state': 'done',
        })
        pallet = self.env['mes.package'].create({
            'code': 'PLT-MR-001',
            'package_type': 'pallet',
            'mo_id': mo.id,
            'product_id': self.product_serial.id,
        })
        box = self.env['mes.package'].create({
            'code': 'BOX-MR-001',
            'package_type': 'box',
            'parent_id': pallet.id,
            'mo_id': mo.id,
            'product_id': self.product_serial.id,
        })
        (u1 | u2).write({'package_id': box.id})

        res = pallet.action_pallet_receive_to_erp()
        self.assertEqual(set(res['lot_names']), {'NP-PKG-001', 'MR-PKG-U2'})
        self.assertEqual(mo.state, 'done')
        # Received units got their ERP lot recorded (nameplate SN first, internal SN fallback)
        self.assertEqual(u1.erp_lot_id.name, 'NP-PKG-001')
        self.assertEqual(u2.erp_lot_id.name, 'MR-PKG-U2')

    def test_04_repeated_receipts_keep_one_row_per_component(self):
        """Manual receipts must not split the component moves (no duplicated rows)."""
        self.product_lot.standard_price = 12.0
        mo = self._create_mo(self.product_lot, self.bom_lot, self.route_batch, 100.0)
        component_move = mo.move_raw_ids
        self.assertEqual(len(component_move), 1)
        self.assertEqual(component_move.product_uom_qty, 100.0)

        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'qty_good': 60.0,
        }).action_confirm()
        wiz1 = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        wiz1.qty_to_receipt = 50.0
        wiz1.action_confirm_receipt()

        # The receipt only posts finished goods: the component row is untouched
        # (still open, same move, whole demand) instead of being split.
        self.assertEqual(mo.move_raw_ids, component_move)
        self.assertNotEqual(mo.move_raw_ids.state, 'done')
        self.assertEqual(mo.move_raw_ids.product_uom_qty, 100.0)
        finished_move = mo.move_finished_ids.filtered(
            lambda m: m.product_id == mo.product_id and m.state == 'done'
        )
        self.assertEqual(finished_move.price_unit, 12.0)

        # Second receipt completes the order and consumes the component once.
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'qty_good': 40.0,
        }).action_confirm()
        wiz2 = self.env['mes.manual.receipt.wizard'].with_context(default_mo_id=mo.id).create({})
        wiz2.qty_to_receipt = 50.0
        wiz2.action_confirm_receipt()

        self.assertEqual(mo.state, 'done')
        self.assertEqual(mo.move_raw_ids, component_move)
        self.assertEqual(mo.move_raw_ids.state, 'done')

    def test_05_completed_qty_is_chained_minimum(self):
        """Chained batch nodes: finished qty is the chain's smallest good qty.

        SMT reports 2 good + 1 NG, DIP and ASM report 3 good each: only 2
        units can have passed every reported operation, so the receiptable
        qty (and the wizard default) is 2, not the terminal node's 3.
        """
        route = self.env['mes.route'].create({
            'name': 'Manual Receipt Chain Route',
            'code': 'RT-MR-CHAIN',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        nodes = self.env['mes.route.node']
        # one station per chain operation (one station runs one operation);
        # each report line carries its own node's station
        wcs = {}
        uniq = uuid4().hex[:6].upper()
        for seq, code in ((10, 'SMT'), (20, 'DIP'), (30, 'ASM')):
            wc = self.env['mrp.workcenter'].create({
                'name': f'Manual Receipt Chain {code} Station',
                'wc_type': 'station',
                'station_code': f'MR-ST-CH-{code}',
            })
            tpl = self.env['mes.operation.template'].create({
                'code': f'{code}-CH-{uniq}',
                'name': code,
                'node_type': 'start' if seq == 10 else 'normal',
                'track_mode': 'batch_report',
                'workcenter_ids': [Command.set([wc.id])],
            })
            node = self.env['mes.route.node'].create({
                'route_id': route.id,
                'sequence': seq,
                'template_id': tpl.id,
                'code': code,
                'name': code,
                'node_type': 'start' if seq == 10 else 'normal',
                'track_mode': 'batch_report',
            })
            nodes |= node
            wcs[node.id] = wc
        for index in range(2):
            self.env['mes.route.edge'].create({
                'route_id': route.id,
                'from_node_id': nodes[index].id,
                'to_node_id': nodes[index + 1].id,
                'condition_type': 'pass',
            })
        activate_routes(route)

        mo = self._create_mo(self.product_lot, self.bom_lot, route, 3.0)
        smt, dip, asm = nodes
        self.env['mes.work.report'].create([{
            'mo_id': mo.id,
            'node_id': node.id,
            'workcenter_id': wcs[node.id].id,
            'qty_good': qty,
            'qty_ng': ng,
        } for node, qty, ng in ((smt, 2.0, 1.0), (dip, 3.0, 0.0), (asm, 3.0, 0.0))
        ]).action_confirm()

        self.assertAlmostEqual(mo._mes_get_completed_good_qty(), 2.0)
        self.assertAlmostEqual(mo._mes_get_unreceipted_qty(), 2.0)
        wiz = self.env['mes.manual.receipt.wizard'].with_context(
            default_mo_id=mo.id).create({})
        self.assertAlmostEqual(wiz.available_receipt_qty, 2.0)
        self.assertAlmostEqual(wiz.mes_completed_qty, 2.0)

        # Receive the 2 units capped by the chain, then top up the
        # bottleneck (SMT) by 1: the whole chain now lets 3 units pass,
        # so exactly the remaining 1 unit stays receiptable.
        wiz.qty_to_receipt = 2.0
        wiz.action_confirm_receipt()
        self.assertAlmostEqual(mo.qty_produced, 2.0)
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': smt.id,
            'workcenter_id': wcs[smt.id].id,
            'qty_good': 1.0,
        }).action_confirm()
        self.assertAlmostEqual(mo._mes_get_completed_good_qty(), 3.0)
        self.assertAlmostEqual(mo._mes_get_unreceipted_qty(), 1.0)

    def test_06_production_batch_code_is_shared_per_day(self):
        """Receipts of the same product on the same day share one production
        batch code, formatted YYYYMMDD-n, stamped on their lots."""
        mo = self._create_mo(self.product_lot, self.bom_lot, self.route_batch, 20.0)
        self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'qty_good': 20.0,
        }).action_confirm()

        lots = self.env['stock.lot']
        for qty in (8.0, 12.0):
            wiz = self.env['mes.manual.receipt.wizard'].with_context(
                default_mo_id=mo.id).create({})
            wiz.qty_to_receipt = qty
            action = wiz.action_confirm_receipt()
            picking = self.env['stock.picking'].browse(action['res_id'])
            lots |= picking.move_line_ids.lot_id

        self.assertEqual(len(lots), 2)
        batches = set(lots.mapped('mes_production_batch'))
        self.assertEqual(len(batches), 1)
        self.assertRegex(batches.pop(), r'^\d{8}-\d+$')

    def test_07_production_batch_format_follows_sequence(self):
        """The batch code is rendered by the sequence record: its prefix,
        suffix and padding are the format, and all of them are editable on the
        Sequences screen."""
        sequence = self.env['ir.sequence'].search([
            ('code', '=', 'mes.production.batch'),
        ], limit=1)
        self.assertTrue(sequence, "The production batch sequence is missing")
        self.assertEqual(
            sequence.prefix, '%(year)s%(month)s%(day)s-',
            "The shipped prefix must render the day, e.g. 20261214-1",
        )

        sequence.write({
            'prefix': 'PB%(y)s%(month)s%(day)s-',
            'suffix': '-CN',
            'padding': 4,
        })
        code = self.env['ir.sequence'].date_range_next_by_code(
            'mes.production.batch')
        self.assertRegex(code, r'^PB\d{6}-\d{4}-CN$')
