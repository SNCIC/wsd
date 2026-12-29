# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPdaWorkshopLabel(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.prod_loc = cls.env['stock.location'].search([
            ('usage', '=', 'production'),
            ('company_id', 'in', [cls.company.id, False]),
        ], limit=1)

        cls.loc_ws_a = cls.env['stock.location'].create({
            'name': 'Workshop A Line',
            'usage': 'internal',
            'location_id': cls.warehouse.view_location_id.id,
        })
        cls.loc_ws_b = cls.env['stock.location'].create({
            'name': 'Workshop B Line',
            'usage': 'internal',
            'location_id': cls.warehouse.view_location_id.id,
        })

        seq_a = cls.env['ir.sequence'].create({
            'name': 'WS-A MO Seq',
            'code': 'mrp.production.wsa',
            'prefix': 'WSA/MO/',
            'padding': 5,
            'company_id': cls.company.id,
        })
        seq_b = cls.env['ir.sequence'].create({
            'name': 'WS-B MO Seq',
            'code': 'mrp.production.wsb',
            'prefix': 'WSB/MO/',
            'padding': 5,
            'company_id': cls.company.id,
        })
        cls.pt_ws_a = cls.env['stock.picking.type'].create({
            'name': 'Workshop A Manufacturing',
            'code': 'mrp_operation',
            'sequence_code': 'WSA',
            'sequence_id': seq_a.id,
            'warehouse_id': cls.warehouse.id,
            'default_location_src_id': cls.loc_ws_a.id,
            'default_location_dest_id': cls.stock_loc.id,
            'company_id': cls.company.id,
        })
        cls.pt_ws_b = cls.env['stock.picking.type'].create({
            'name': 'Workshop B Manufacturing',
            'code': 'mrp_operation',
            'sequence_code': 'WSB',
            'sequence_id': seq_b.id,
            'warehouse_id': cls.warehouse.id,
            'default_location_src_id': cls.loc_ws_b.id,
            'default_location_dest_id': cls.stock_loc.id,
            'company_id': cls.company.id,
        })
        cls.pt_internal = cls.warehouse.int_type_id

        cls.fg_product_a = cls.env['product.product'].create({
            'name': 'Controller Board A',
            'default_code': 'FG-CTRL-A',
            'barcode': '6900000001001',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.fg_product_b = cls.env['product.product'].create({
            'name': 'Power Module B',
            'default_code': 'FG-PWR-B',
            'barcode': '6900000002002',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.raw_product = cls.env['product.product'].create({
            'name': 'SMD Resistor 10K',
            'default_code': 'RAW-RES-10K',
            'barcode': '6900000009001',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })

        cls.bom_a = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.fg_product_a.product_tmpl_id.id,
            'product_qty': 1.0,
            'picking_type_id': cls.pt_ws_a.id,
        })
        cls.bom_b = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.fg_product_b.product_tmpl_id.id,
            'product_qty': 1.0,
            'picking_type_id': cls.pt_ws_b.id,
        })

        base_groups = [
            cls.env.ref('base.group_user').id,
            cls.env.ref('mes_core.mes_core_group_user').id,
            cls.env.ref('stock.group_stock_user').id,
        ]
        cls.user_ws_a = cls.env['res.users'].create({
            'name': 'Operator WS-A',
            'login': 'pda_op_wsa',
            'email': 'pda_op_wsa@example.com',
            'group_ids': [fields.Command.set(base_groups)],
            'mes_workshop_picking_type_ids': [fields.Command.set([cls.pt_ws_a.id])],
        })
        cls.user_multi = cls.env['res.users'].create({
            'name': 'Operator Multi-WS',
            'login': 'pda_op_multi',
            'email': 'pda_op_multi@example.com',
            'group_ids': [fields.Command.set(base_groups)],
            'mes_workshop_picking_type_ids': [fields.Command.set([cls.pt_ws_a.id, cls.pt_ws_b.id])],
        })
        cls.user_all = cls.env['res.users'].create({
            'name': 'Operator All-WS',
            'login': 'pda_op_all',
            'email': 'pda_op_all@example.com',
            'group_ids': [fields.Command.set(base_groups)],
        })

        cls.tmpl_fg = cls.env['mes.label.template'].create({
            'name': 'Test FG CPCL',
            'code': 'TEST-FG-CPCL-01',
            'scene': 'lot',
            'engine': 'cpcl',
            'product_id': cls.fg_product_a.id,
            'enforce_unique_print': False,
            'zpl_body': '! 0 200 200 240 {{ copies }}\nTEXT 4 0 20 20 {{ product_code }} QTY:{{ qty }}\nBARCODE 128 1 1 50 20 80 {{ barcode }}\nPRINT',
        })
        cls.tmpl_raw = cls.env['mes.label.template'].create({
            'name': 'Test Raw CPCL',
            'code': 'TEST-RAW-CPCL-01',
            'scene': 'reel',
            'engine': 'cpcl',
            'product_id': cls.raw_product.id,
            'enforce_unique_print': False,
            'zpl_body': '! 0 200 200 240 {{ copies }}\nTEXT 4 0 20 20 {{ product_code }} PQTY:{{ print_qty }}\nBARCODE 128 1 1 50 20 80 {{ barcode }}\nPRINT',
        })

    def _create_done_mo_receipt(self, product, bom, picking_type, lot_name, qty):
        lot = self.env['stock.lot'].create({
            'name': lot_name,
            'product_id': product.id,
            'company_id': self.company.id,
        })
        mo = self.env['mrp.production'].create({
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
            'product_id': product.id,
            'product_qty': qty,
            'bom_id': bom.id,
            'picking_type_id': picking_type.id,
            'location_src_id': picking_type.default_location_src_id.id,
            'location_dest_id': self.stock_loc.id,
        })
        mo.action_confirm()
        mo.lot_producing_ids = lot
        mo.qty_producing = qty
        mo.button_mark_done()
        move_line = mo.move_finished_ids.move_line_ids.filtered(
            lambda ml: ml.product_id == product and ml.state == 'done'
        )[:1]
        return mo, lot, move_line

    def _create_done_internal_issue(self, product, lot, qty, dest_loc, backdate_hours=0):
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.pt_internal.id,
            'location_id': self.stock_loc.id,
            'location_dest_id': dest_loc.id,
        })
        move = self.env['stock.move'].create({
            'product_id': product.id,
            'uom_id': product.uom_id.id,
            'product_uom_qty': qty,
            'picking_id': picking.id,
            'location_id': self.stock_loc.id,
            'location_dest_id': dest_loc.id,
        })
        picking.action_confirm()
        move.move_line_ids.unlink()
        self.env['stock.move.line'].create({
            'move_id': move.id,
            'picking_id': picking.id,
            'product_id': product.id,
            'uom_id': product.uom_id.id,
            'lot_id': lot.id,
            'quantity': qty,
            'location_id': self.stock_loc.id,
            'location_dest_id': dest_loc.id,
        })
        picking.button_validate()
        ml = picking.move_line_ids[:1]
        if backdate_hours:
            ml.sudo().write({'date': fields.Datetime.now() - timedelta(hours=backdate_hours)})
        return picking, ml

    def test_01_workshop_isolation_single_multi_and_all(self):
        """Verify user workshop isolation across single, multi, and unbound configurations."""
        _mo_a, _lot_a, ml_a = self._create_done_mo_receipt(
            self.fg_product_a, self.bom_a, self.pt_ws_a, 'LOT-FG-A-001', 12.0,
        )
        _mo_b, _lot_b, ml_b = self._create_done_mo_receipt(
            self.fg_product_b, self.bom_b, self.pt_ws_b, 'LOT-FG-B-001', 8.0,
        )

        Tmpl = self.env['mes.label.template']

        # 1. Single-workshop user sees only Workshop A even if requesting Workshop B
        self.env.invalidate_all()
        res_a = Tmpl.with_user(self.user_ws_a).action_pda_get_fg_receipt_lines(picking_type_id=self.pt_ws_b.id)
        self.assertEqual(res_a['workshop']['scope_mode'], 'single')
        self.assertEqual(res_a['workshop']['selected_picking_type_id'], self.pt_ws_a.id)
        ids_a = {r['move_line_id'] for r in res_a['lines']}
        self.assertIn(ml_a.id, ids_a)
        self.assertNotIn(ml_b.id, ids_a)

        # Single-workshop user cannot print Workshop B's move line
        with self.assertRaises(AccessError):
            Tmpl.with_user(self.user_ws_a).action_pda_print_fg_receipt_label(ml_b.id, copies=1)

        # 2. Multi-workshop user defaults to first workshop and can switch to second
        self.env.invalidate_all()
        res_m1 = Tmpl.with_user(self.user_multi).action_pda_get_fg_receipt_lines()
        self.assertEqual(res_m1['workshop']['scope_mode'], 'multi')
        self.assertEqual(res_m1['workshop']['selected_picking_type_id'], self.pt_ws_a.id)
        self.assertIn(ml_a.id, {r['move_line_id'] for r in res_m1['lines']})
        self.assertNotIn(ml_b.id, {r['move_line_id'] for r in res_m1['lines']})

        res_m2 = Tmpl.with_user(self.user_multi).action_pda_get_fg_receipt_lines(picking_type_id=self.pt_ws_b.id)
        self.assertEqual(res_m2['workshop']['selected_picking_type_id'], self.pt_ws_b.id)
        self.assertIn(ml_b.id, {r['move_line_id'] for r in res_m2['lines']})
        self.assertNotIn(ml_a.id, {r['move_line_id'] for r in res_m2['lines']})

        # 3. Unbound user sees all workshops by default
        self.env.invalidate_all()
        res_all = Tmpl.with_user(self.user_all).action_pda_get_fg_receipt_lines()
        self.assertEqual(res_all['workshop']['scope_mode'], 'all')
        self.assertEqual(res_all['workshop']['selected_picking_type_id'], 0)
        ids_all = {r['move_line_id'] for r in res_all['lines']}
        self.assertIn(ml_a.id, ids_all)
        self.assertIn(ml_b.id, ids_all)

    def test_02_fg_print_auto_hide_reopen_search_and_no_stock_change(self):
        """Printing increments print count, auto-hides, reopens via toggle/search, and never modifies stock."""
        mo_a, lot_a, ml_a = self._create_done_mo_receipt(
            self.fg_product_a, self.bom_a, self.pt_ws_a, 'LOT-FG-HIDE-001', 25.0,
        )
        Tmpl = self.env['mes.label.template'].with_user(self.user_ws_a)

        qty_before = ml_a.quantity
        state_before = ml_a.state
        mo_state_before = mo_a.state
        quant_before = self.env['stock.quant']._get_available_quantity(self.fg_product_a, self.stock_loc, lot_id=lot_a)

        # Initially visible in default (unprinted) list
        self.env.invalidate_all()
        res_before = Tmpl.action_pda_get_fg_receipt_lines()
        self.assertIn(ml_a.id, {r['move_line_id'] for r in res_before['lines']})

        # Print 2 copies
        print_res = Tmpl.action_pda_print_fg_receipt_label(ml_a.id, copies=2)
        self.assertEqual(print_res['print_count'], 1)
        self.assertEqual(print_res['copies'], 2)
        self.assertIn('200 240 2', print_res['raw_command'])
        self.assertIn('QTY:25', print_res['raw_command'])
        self.assertIn('LOT-FG-HIDE-001', print_res['raw_command'])

        log = self.env['mes.label.print.log'].browse(print_res['log_id'])
        self.assertEqual(log.move_line_id, ml_a)
        self.assertEqual(log.product_id, self.fg_product_a)
        self.assertEqual(log.print_qty, 25.0)
        self.assertEqual(log.copies, 2)
        self.assertEqual(ml_a.mes_label_print_count, 1)

        # Auto-hidden in default list
        res_after = Tmpl.action_pda_get_fg_receipt_lines(include_printed=False)
        self.assertNotIn(ml_a.id, {r['move_line_id'] for r in res_after['lines']})

        # Visible when include_printed=True
        res_reopen = Tmpl.action_pda_get_fg_receipt_lines(include_printed=True)
        matched = [r for r in res_reopen['lines'] if r['move_line_id'] == ml_a.id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]['print_count'], 1)

        # Search penetrates printed records even with include_printed=False
        res_search = Tmpl.action_pda_get_fg_receipt_lines(search='LOT-FG-HIDE-001', include_printed=False)
        self.assertIn(ml_a.id, {r['move_line_id'] for r in res_search['lines']})

        # Reprint increments count to 2
        reprint_res = Tmpl.action_pda_print_fg_receipt_label(ml_a.id, copies=1)
        self.assertEqual(reprint_res['print_count'], 2)
        self.assertTrue(reprint_res['is_reprint'])

        # Inventory completely untouched
        self.assertEqual(ml_a.quantity, qty_before)
        self.assertEqual(ml_a.state, state_before)
        self.assertEqual(mo_a.state, mo_state_before)
        quant_after = self.env['stock.quant']._get_available_quantity(self.fg_product_a, self.stock_loc, lot_id=lot_a)
        self.assertEqual(quant_after, quant_before)

    def test_03_raw_material_reprint_ranking_custom_qty_and_no_stock_change(self):
        """Raw material reprint ranks workshop stock > recent issue > history and renders custom qty without modifying stock."""
        lot_stock = self.env['stock.lot'].create({
            'name': 'RAW-LOT-TIER1-STOCK',
            'product_id': self.raw_product.id,
            'company_id': self.company.id,
        })
        lot_issued = self.env['stock.lot'].create({
            'name': 'RAW-LOT-TIER2-ISSUED',
            'product_id': self.raw_product.id,
            'company_id': self.company.id,
        })
        lot_history = self.env['stock.lot'].create({
            'name': 'RAW-LOT-TIER3-HIST',
            'product_id': self.raw_product.id,
            'company_id': self.company.id,
        })
        lot_ws_b = self.env['stock.lot'].create({
            'name': 'RAW-LOT-WSB-ONLY',
            'product_id': self.raw_product.id,
            'company_id': self.company.id,
        })

        # Seed main warehouse stock so transfers succeed cleanly
        StockQuant = self.env['stock.quant']
        StockQuant._update_available_quantity(self.raw_product, self.stock_loc, 100.0, lot_id=lot_stock)
        StockQuant._update_available_quantity(self.raw_product, self.stock_loc, 80.0, lot_id=lot_issued)
        StockQuant._update_available_quantity(self.raw_product, self.stock_loc, 50.0, lot_id=lot_ws_b)

        # Issue lot_stock (60) and lot_issued (80) to Workshop A; issue lot_ws_b (50) to Workshop B
        picking_a1, ml_a1 = self._create_done_internal_issue(self.raw_product, lot_stock, 60.0, self.loc_ws_a, backdate_hours=2)
        _picking_a2, ml_a2 = self._create_done_internal_issue(self.raw_product, lot_issued, 80.0, self.loc_ws_a, backdate_hours=1)
        _picking_b, ml_b = self._create_done_internal_issue(self.raw_product, lot_ws_b, 50.0, self.loc_ws_b)

        # Consume all 80 of lot_issued in Workshop A so it has 0 workshop stock (Tier 2), while lot_stock keeps 60 (Tier 1)
        StockQuant._update_available_quantity(self.raw_product, self.loc_ws_a, -80.0, lot_id=lot_issued)

        Tmpl = self.env['mes.label.template'].with_user(self.user_ws_a)
        self.env.invalidate_all()

        # 1. Recent issues scoped to Workshop A
        issues_res = Tmpl.action_pda_get_raw_material_issues()
        issue_ml_ids = {r['move_line_id'] for r in issues_res['lines']}
        self.assertIn(ml_a1.id, issue_ml_ids)
        self.assertIn(ml_a2.id, issue_ml_ids)
        self.assertNotIn(ml_b.id, issue_ml_ids)

        # 2. By Material & Lot 3-tier ranking: Tier 1 (lot_stock) > Tier 2 (lot_issued) > Tier 3 (lot_history)
        lots_res = Tmpl.action_pda_search_raw_material_lots(product_id=self.raw_product.id)
        ranked_names = [r['lot_name'] for r in lots_res['lots']]
        self.assertLess(ranked_names.index('RAW-LOT-TIER1-STOCK'), ranked_names.index('RAW-LOT-TIER2-ISSUED'))
        self.assertLess(ranked_names.index('RAW-LOT-TIER2-ISSUED'), ranked_names.index('RAW-LOT-TIER3-HIST'))
        tier_by_name = {r['lot_name']: r['tier_label'] for r in lots_res['lots']}
        self.assertEqual(tier_by_name['RAW-LOT-TIER1-STOCK'], 'workshop_stock')
        self.assertEqual(tier_by_name['RAW-LOT-TIER2-ISSUED'], 'recent_issue')
        self.assertEqual(tier_by_name['RAW-LOT-TIER3-HIST'], 'history')

        # 3. Reprint with custom label qty (37.5) and 3 copies -> renders 37.5, logs accurately, stock unchanged
        ws_qty_before = StockQuant._get_available_quantity(self.raw_product, self.loc_ws_a, lot_id=lot_stock)
        ml_qty_before = ml_a1.quantity
        picking_state_before = picking_a1.state

        reprint_res = Tmpl.action_pda_reprint_raw_material_label(
            product_id=self.raw_product.id,
            lot_id=lot_stock.id,
            print_qty=37.5,
            copies=3,
            move_line_id=ml_a1.id,
        )
        self.assertEqual(reprint_res['copies'], 3)
        self.assertEqual(reprint_res['print_qty'], 37.5)
        self.assertIn('PQTY:37.5', reprint_res['raw_command'])
        self.assertIn('200 240 3', reprint_res['raw_command'])
        self.assertIn('RAW-LOT-TIER1-STOCK', reprint_res['raw_command'])

        log = self.env['mes.label.print.log'].browse(reprint_res['log_id'])
        self.assertEqual(log.product_id, self.raw_product)
        self.assertEqual(log.lot_id, lot_stock)
        self.assertEqual(log.move_line_id, ml_a1)
        self.assertEqual(log.print_qty, 37.5)
        self.assertEqual(log.copies, 3)

        # Original issue order and workshop inventory are completely untouched
        self.assertEqual(ml_a1.quantity, ml_qty_before)
        self.assertEqual(picking_a1.state, picking_state_before)
        ws_qty_after = StockQuant._get_available_quantity(self.raw_product, self.loc_ws_a, lot_id=lot_stock)
        self.assertEqual(ws_qty_after, ws_qty_before)
