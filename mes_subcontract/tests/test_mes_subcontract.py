# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import date

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesSubcontract(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1,
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = cls.env.ref('stock.stock_location_suppliers')

        cls.subcontractor = cls.env['res.partner'].create({
            'name': 'Shenzhen SMT Subcontractor Co.',
            'is_company': True,
            'mes_subcon_enabled': True,
            'mes_subcon_iqc_required': True,
            'mes_subcon_loss_rate': 0.5,
            'mes_subcon_auto_backflush': True,
        })
        cls.subcon_loc = cls.subcontractor.action_create_subcon_location()

        # Subcontracted PCBA product
        cls.pcba_product = cls.env['product.product'].create({
            'name': 'PCBA-SUBCON-001',
            'type': 'consu',
            'is_storable': True,
            'standard_price': 50.0,
        })
        # Components: Resistor (lot-tracked reel) and IC (lot-tracked reel)
        cls.resistor = cls.env['product.product'].create({
            'name': 'RES-0402-10K',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'standard_price': 0.10,
        })
        cls.ic_chip = cls.env['product.product'].create({
            'name': 'IC-MCU-STM32',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'standard_price': 10.0,
        })

        # Subcontract BOM: 1 PCBA = 100 Resistors (override loss 1.0%) + 2 ICs (inherits BOM loss 0.3%)
        cls.subcon_bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'subcontract',
            'subcontractor_ids': [Command.set([cls.subcontractor.id])],
            'mes_subcon_loss_rate': 0.3,
            'mes_subcon_iqc_required': True,
            'bom_line_ids': [
                Command.create({
                    'product_id': cls.resistor.id,
                    'product_qty': 100.0,
                    'mes_subcon_loss_rate': 1.0,
                }),
                Command.create({
                    'product_id': cls.ic_chip.id,
                    'product_qty': 2.0,
                    'mes_subcon_loss_rate': 0.0,
                }),
            ],
        })

        # Lots / Reels
        cls.lot_res_1 = cls.env['stock.lot'].create({
            'name': 'REEL-RES-001',
            'product_id': cls.resistor.id,
            'company_id': cls.company.id,
        })
        cls.lot_ic_1 = cls.env['stock.lot'].create({
            'name': 'REEL-IC-001',
            'product_id': cls.ic_chip.id,
            'company_id': cls.company.id,
        })

    def test_01_subcon_location_and_reel_ledger(self):
        """Test dedicated virtual location, resupply auto-recording of reels, balance, and return."""
        self.assertEqual(self.subcontractor.property_stock_subcontractor, self.subcon_loc)
        self.assertTrue(self.subcon_loc.is_subcontract())

        # Put stock on hand for full-reel over-issue (5000 pcs resistor reel)
        self.env['stock.quant']._update_available_quantity(
            self.resistor, self.stock_loc, 5000.0, lot_id=self.lot_res_1,
        )

        # Create resupply internal picking to subcontractor virtual location
        resupply_type = self.warehouse.subcontracting_resupply_type_id
        picking = self.env['stock.picking'].create({
            'picking_type_id': resupply_type.id,
            'partner_id': self.subcontractor.id,
            'location_id': self.stock_loc.id,
            'location_dest_id': self.subcon_loc.id,
            'move_ids': [
                Command.create({
                    'product_id': self.resistor.id,
                    'product_uom_qty': 5000.0,
                    'product_uom': self.resistor.uom_id.id,
                    'location_id': self.stock_loc.id,
                    'location_dest_id': self.subcon_loc.id,
                }),
            ],
        })
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.write({'lot_id': self.lot_res_1.id, 'quantity': 5000.0})
        picking.button_validate()

        # Verify reel ledger auto-created on resupply completion
        reels = self.env['mes.subcon.reel'].search([('picking_id', '=', picking.id)])
        self.assertEqual(len(reels), 1)
        reel = reels[0]
        self.assertEqual(reel.partner_id, self.subcontractor)
        self.assertEqual(reel.location_id, self.subcon_loc)
        self.assertEqual(reel.reel_code, 'REEL-RES-001')
        self.assertAlmostEqual(reel.qty_issued, 5000.0)
        self.assertAlmostEqual(reel.qty_balance, 5000.0)
        self.assertEqual(reel.state, 'issued')

        # Record partial return
        reel.action_record_return(1000.0)
        self.assertAlmostEqual(reel.qty_returned, 1000.0)
        self.assertAlmostEqual(reel.qty_balance, 4000.0)
        self.assertEqual(reel.state, 'partial')

        # Exceeding balance raises UserError
        with self.assertRaises(UserError):
            reel.action_record_return(4500.0)

    def test_02_subcon_receipt_iqc_trigger_gate_and_opt_in(self):
        """Test subcontract receipt auto-IQC trigger, putaway blocking, release on PASS, and opt-in safety."""
        in_type = self.warehouse.in_type_id

        # 1. Opt-in safety: ordinary vendor without mes_subcon_iqc_required is NOT blocked
        plain_vendor = self.env['res.partner'].create({
            'name': 'Plain Vendor',
            'is_company': True,
        })
        plain_picking = self.env['stock.picking'].create({
            'picking_type_id': in_type.id,
            'partner_id': plain_vendor.id,
            'location_id': self.supplier_loc.id,
            'location_dest_id': self.stock_loc.id,
            'move_ids': [
                Command.create({
                    'product_id': self.pcba_product.id,
                    'product_uom_qty': 10.0,
                    'product_uom': self.pcba_product.uom_id.id,
                    'location_id': self.supplier_loc.id,
                    'location_dest_id': self.stock_loc.id,
                }),
            ],
        })
        plain_picking.action_confirm()
        self.assertFalse(plain_picking.mes_subcon_iqc_triggered)
        self.assertEqual(plain_picking.qms_iqc_state, 'not_required')
        plain_picking.move_ids.quantity = 10.0
        plain_picking.button_validate()
        self.assertEqual(plain_picking.state, 'done')

        # 2. Subcontract receipt with opt-in IQC enabled
        subcon_picking = self.env['stock.picking'].create({
            'picking_type_id': in_type.id,
            'partner_id': self.subcontractor.id,
            'location_id': self.supplier_loc.id,
            'location_dest_id': self.stock_loc.id,
            'mes_is_subcon_receipt': True,
            'move_ids': [
                Command.create({
                    'product_id': self.pcba_product.id,
                    'product_uom_qty': 20.0,
                    'product_uom': self.pcba_product.uom_id.id,
                    'location_id': self.supplier_loc.id,
                    'location_dest_id': self.stock_loc.id,
                }),
            ],
        })
        subcon_picking.action_confirm()
        self.assertTrue(subcon_picking.mes_subcon_iqc_triggered)
        self.assertTrue(subcon_picking.qms_iqc_required)
        self.assertEqual(subcon_picking.qms_iqc_state, 'pending')
        self.assertEqual(len(subcon_picking.qms_inspection_ids), 1)

        # Putaway must be blocked while IQC is pending
        subcon_picking.move_ids.quantity = 20.0
        with self.assertRaises(UserError):
            subcon_picking.button_validate()

        # Pass IQC inspection -> unblocks putaway and auto-prepares backflush
        iqc = subcon_picking.qms_inspection_ids[0]
        iqc.action_start()
        iqc.action_submit_result()
        self.assertEqual(iqc.result, 'pass')
        self.assertEqual(subcon_picking.qms_iqc_state, 'passed')
        self.assertEqual(len(subcon_picking.mes_subcon_backflush_ids), 1)
        self.assertEqual(subcon_picking.mes_subcon_backflush_ids[0].state, 'computed')

        # Now putaway succeeds
        subcon_picking.button_validate()
        self.assertEqual(subcon_picking.state, 'done')

    def test_03_bom_loss_backflush_and_excess_detection(self):
        """Test BOM theoretical usage, allowed loss rate precedence, excess loss warning, and FIFO reel deduction."""
        # Issue reels to subcontractor
        reel_res = self.env['mes.subcon.reel'].create({
            'partner_id': self.subcontractor.id,
            'product_id': self.resistor.id,
            'lot_id': self.lot_res_1.id,
            'qty_issued': 5000.0,
            'unit_price': 0.10,
        })
        reel_ic = self.env['mes.subcon.reel'].create({
            'partner_id': self.subcontractor.id,
            'product_id': self.ic_chip.id,
            'lot_id': self.lot_ic_1.id,
            'qty_issued': 100.0,
            'unit_price': 10.0,
        })

        # Create backflush for 30 received PCBAs
        bf = self.env['mes.subcon.backflush'].create({
            'partner_id': self.subcontractor.id,
            'product_id': self.pcba_product.id,
            'bom_id': self.subcon_bom.id,
            'received_qty': 30.0,
            'good_qty': 29.0,
            'ng_qty': 1.0,
        })
        bf.action_compute_lines()
        self.assertEqual(bf.state, 'computed')
        self.assertEqual(len(bf.line_ids), 2)

        res_line = bf.line_ids.filtered(lambda l: l.product_id == self.resistor)
        ic_line = bf.line_ids.filtered(lambda l: l.product_id == self.ic_chip)

        # Resistor: 30 * 100 = 3000 theoretical, 1.0% (BOM line override) -> 30 allowed loss
        self.assertAlmostEqual(res_line.theoretical_qty, 3000.0)
        self.assertAlmostEqual(res_line.allowed_loss_rate, 1.0)
        self.assertAlmostEqual(res_line.allowed_loss_qty, 30.0)
        self.assertAlmostEqual(res_line.standard_consume_qty, 3030.0)
        self.assertFalse(res_line.is_excess_loss)

        # IC: 30 * 2 = 60 theoretical, 0.3% (BOM header) -> 0.18 allowed loss
        self.assertAlmostEqual(ic_line.theoretical_qty, 60.0)
        self.assertAlmostEqual(ic_line.allowed_loss_rate, 0.3)
        self.assertAlmostEqual(ic_line.allowed_loss_qty, 0.18, places=4)

        # Simulate excess loss on IC: subcontractor actually consumed 65.18 (actual loss 5.18 -> excess 5.0)
        ic_line.actual_consumed_qty = 65.18
        self.assertTrue(ic_line.is_excess_loss)
        self.assertAlmostEqual(ic_line.excess_loss_qty, 5.0, places=4)
        self.assertAlmostEqual(ic_line.excess_deduction_amount, 50.0, places=2)
        self.assertTrue(bf.has_excess_loss)
        self.assertAlmostEqual(bf.total_excess_cost, 50.0, places=2)

        # Execute one-click backflush -> deducts from reels
        bf.action_execute_backflush()
        self.assertEqual(bf.state, 'done')

        self.assertAlmostEqual(reel_res.qty_theoretical_used, 3000.0)
        self.assertAlmostEqual(reel_res.qty_allowed_loss, 30.0)
        self.assertAlmostEqual(reel_res.qty_actual_loss, 30.0)
        self.assertAlmostEqual(reel_res.qty_excess_loss, 0.0)
        self.assertAlmostEqual(reel_res.qty_balance, 1970.0)
        self.assertEqual(reel_res.state, 'partial')

        self.assertAlmostEqual(reel_ic.qty_theoretical_used, 60.0)
        self.assertAlmostEqual(reel_ic.qty_allowed_loss, 0.18, places=4)
        self.assertAlmostEqual(reel_ic.qty_actual_loss, 5.18, places=4)
        self.assertAlmostEqual(reel_ic.qty_excess_loss, 5.0, places=4)
        self.assertAlmostEqual(reel_ic.qty_balance, 34.82, places=2)

    def test_04_subcon_statement_aggregation_and_settlement(self):
        """Test monthly subcontract statement aggregating reels, backflushes, PO processing fee, and excess deduction."""
        today = date.today()
        period_start = today.replace(day=1)

        # Create subcontract PO for processing fee: 50 pcs @ 20.0 each
        po = self.env['purchase.order'].create({
            'partner_id': self.subcontractor.id,
            'order_line': [
                Command.create({
                    'product_id': self.pcba_product.id,
                    'product_qty': 50.0,
                    'price_unit': 20.0,
                }),
            ],
        })
        po.button_confirm()

        # Issue reels
        self.env['mes.subcon.reel'].create({
            'partner_id': self.subcontractor.id,
            'purchase_id': po.id,
            'product_id': self.resistor.id,
            'lot_id': self.lot_res_1.id,
            'issue_date': today,
            'qty_issued': 6000.0,
            'unit_price': 0.10,
        })
        self.env['mes.subcon.reel'].create({
            'partner_id': self.subcontractor.id,
            'purchase_id': po.id,
            'product_id': self.ic_chip.id,
            'lot_id': self.lot_ic_1.id,
            'issue_date': today,
            'qty_issued': 120.0,
            'unit_price': 10.0,
        })

        # Backflush for 50 received (48 good, 2 NG) with 4 pcs excess IC loss (deduction = 40.0)
        bf = self.env['mes.subcon.backflush'].create({
            'partner_id': self.subcontractor.id,
            'purchase_id': po.id,
            'product_id': self.pcba_product.id,
            'bom_id': self.subcon_bom.id,
            'backflush_date': today,
            'received_qty': 50.0,
            'good_qty': 48.0,
            'ng_qty': 2.0,
        })
        bf.action_compute_lines()
        ic_line = bf.line_ids.filtered(lambda l: l.product_id == self.ic_chip)
        # Theoretical = 100, allowed loss = 0.3 -> set actual consumed to 104.3 (excess = 4.0 -> 40.0 deduction)
        ic_line.actual_consumed_qty = 104.3
        bf.action_execute_backflush()

        # Generate statement
        stmt = self.env['mes.subcon.statement'].create({
            'partner_id': self.subcontractor.id,
            'date_from': period_start,
            'date_to': today,
        })
        stmt.action_generate_lines()

        # Processing fee = 48 good * 20.0 = 960.0; Excess deduction = 40.0; Net payable = 920.0
        self.assertAlmostEqual(stmt.total_issued_qty, 6120.0)
        self.assertAlmostEqual(stmt.total_received_good_qty, 48.0)
        self.assertAlmostEqual(stmt.total_received_ng_qty, 2.0)
        self.assertAlmostEqual(stmt.total_excess_loss_qty, 4.0, places=4)
        self.assertAlmostEqual(stmt.processing_fee_amount, 960.0, places=2)
        self.assertAlmostEqual(stmt.excess_deduction_amount, 40.0, places=2)
        self.assertAlmostEqual(stmt.net_payable_amount, 920.0, places=2)

        # Confirm and settle
        stmt.action_confirm()
        self.assertEqual(stmt.state, 'confirmed')
        self.assertTrue(stmt.confirmed_by)
        self.assertTrue(stmt.confirmed_at)

        stmt.action_settle()
        self.assertEqual(stmt.state, 'settled')

        # Settled statement cannot be cancelled or reset
        with self.assertRaises(UserError):
            stmt.action_cancel()
