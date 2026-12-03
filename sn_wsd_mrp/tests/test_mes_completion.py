from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import MesOrderCommon


@tagged('post_install', '-at_install')
class TestMesCompletion(MesOrderCommon):
    """完工入库、倒冲、批级物料 SN / 标签补码与部分排产关结边界。"""

    def _order_with_lot_output(self, contract_no=False, sn='126100000006'):
        self.company.partner_id.ref = 'SNCIC'
        order = self._order_with_output(sn=sn)
        finished = order.production_id.product_id
        finished.write({'tracking': 'lot', 'is_storable': True})
        if contract_no:
            order.production_id.x_contract_no = contract_no
        return order

    def _lineside_workshop(self, order):
        wh = order.production_id.picking_type_id.warehouse_id
        workshop = self.env['sn.mrp.workshop'].create({
            'name': 'WS-FGSN-%s' % order.id, 'code': 'WSFGSN%s' % order.id,
        })
        workshop.component_location_id = self.env['stock.location'].create({
            'name': 'FGSN-LINE-SIDE-%s' % order.id, 'usage': 'internal',
            'location_id': wh.lot_stock_id.location_id.id,
        }).id
        return workshop

    def test_complete_to_stock_and_lineside(self):
        with self.subTest('complete to stock waits for validation & backflushes'):
            order = self._order_with_output(mo_qty=4, planned_qty=4, sn='126100000001')
            component, line_side = self._stock_line_side(order)
            order.action_complete(1.0, 'stock')
            receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            self.assertEqual(len(receipt), 1)
            self.assertNotEqual(receipt.state, 'done')
            self.assertEqual(receipt.x_mes_order_qty, 1.0)
            self.assertEqual(order.x_done_qty, 1.0)
            self.assertEqual(order.state, 'done')
            self.assertEqual(order.production_id.state, 'done')
            quant = self.env['stock.quant'].search([
                ('product_id', '=', component.id), ('location_id', '=', line_side.id)])
            self.assertEqual(quant.quantity, 98.0)

        with self.subTest('complete to lineside auto-validates'):
            order = self._order_with_output(sn='126100000002')
            self._stock_line_side(order)
            workshop2 = self._lineside_workshop(order)
            order.action_complete(1.0, 'lineside', workshop=workshop2)
            receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            self.assertEqual(receipt.state, 'done')
            self.assertEqual(receipt.location_dest_id, workshop2.component_location_id)
            finished = order.production_id.product_id
            if finished.is_storable:
                quant = self.env['stock.quant'].search([
                    ('product_id', '=', finished.id),
                    ('location_id', '=', workshop2.component_location_id.id)])
                self.assertEqual(quant.quantity, 1.0)
            self.assertEqual(order.state, 'done')

    def test_complete_shortage_and_no_bom_blocked(self):
        with self.subTest('backflush shortage rolls back completion'):
            order = self._order_with_output(sn='126100000003')
            comp = order.production_id.bom_id.bom_line_ids.product_id
            comp.is_storable = True
            with self.assertRaises(ValidationError):
                order.with_context(test_stock_no_negative=True).action_complete(1.0, 'stock')
            self.env.flush_all()
            order.invalidate_recordset()
            self.assertEqual(order.x_done_qty, 0.0)
            self.assertEqual(order.state, 'in_progress')
            self.assertFalse(order.picking_ids.filtered(lambda p: p.state != 'cancel'))
            order.action_offline()

        with self.subTest('no BOM blocks completion'):
            order = self._make_online_order()
            with self.assertRaises(ValidationError):
                order.action_complete(1.0, 'stock')
            order.invalidate_recordset()
            self.assertEqual(order.x_done_qty, 0.0)
            self.assertEqual(order.state, 'in_progress')
            self.assertFalse(order.picking_ids.filtered(lambda p: p.state != 'cancel'))

    def test_lineside_completion_batch_sn_fallback_sequence_and_reprint(self):
        order1 = self._order_with_lot_output(contract_no='HT2026-088', sn='126100000011')
        self._stock_line_side(order1)
        ws1 = self._lineside_workshop(order1)
        order1.action_complete(1.0, 'lineside', workshop=ws1)
        r1 = order1.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertEqual(r1.state, 'done')
        line = r1.move_ids.move_line_ids
        self.assertEqual(line.lot_id.product_id, order1.production_id.product_id)
        parts = line.lot_id.name.split('$')
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[:4], ['DWG-MES-TEST', 'SNCIC', 'HT2026-088', '1'])
        self.assertEqual(line.lot_id.arrival_batch_no, 'HT2026-088')
        self.assertEqual(line.lot_id.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.lot_id.material_sn_base, line.lot_id.name)
        self.assertEqual(line.lot_id.source_picking_id, r1)
        self.assertEqual(line.picking_id, r1)
        self.assertIn(line, r1.move_line_ids)
        quant = self.env['stock.quant'].search([
            ('product_id', '=', order1.production_id.product_id.id),
            ('location_id', '=', ws1.component_location_id.id),
            ('lot_id', '=', line.lot_id.id)])
        self.assertAlmostEqual(quant.quantity, 1.0)
        self.assertTrue(r1.can_print_material_labels)
        act = r1.action_open_material_label_wizard()
        self.assertIn('report', str(act.get('type', '')))
        self.assertEqual(r1.move_ids.move_line_ids.lot_id, line.lot_id)

        order2 = self._order_with_lot_output(contract_no=False, sn='126100000012')
        self._stock_line_side(order2)
        ws2 = self._lineside_workshop(order2)
        order2.action_complete(1.0, 'lineside', workshop=ws2)
        r2 = order2.picking_ids.filtered(lambda p: p.state != 'cancel')
        lot2 = r2.move_ids.move_line_ids.lot_id
        today = fields.Date.context_today(order2).strftime('%Y%m%d')
        self.assertEqual(lot2.name.split('$')[2], today)
        self.assertEqual(lot2.arrival_batch_no, today)
        self.assertEqual(lot2.supplier_batch_no, today)
        self.assertEqual(r2.move_ids.move_line_ids.supplier_batch_no, today)
        self.assertNotEqual(line.lot_id.name, lot2.name)
        self.assertEqual(int(lot2.name.split('$')[4]), int(parts[4]) + 1)

    def test_stock_completion_no_auto_lot_then_label_print_validate(self):
        """成品库路径：完工不建码 → 无码验证被拦 → 打印标签一键补码后过账。"""
        order = self._order_with_lot_output(contract_no='HT2026-088', sn='126100000013')
        self._stock_line_side(order)
        order.action_complete(1.0, 'stock')
        receipt = order.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertNotEqual(receipt.state, 'done')
        self.assertFalse(receipt.move_ids.move_line_ids)
        self.assertFalse(receipt.move_ids.picked)
        self.assertFalse(self.env['stock.lot'].search([
            ('source_picking_id', '=', receipt.id)]))
        with self.assertRaises(UserError):
            receipt.button_validate()

        self.assertTrue(receipt.can_print_material_labels)
        action = receipt.action_open_material_label_wizard()
        self.assertIn('report', str(action.get('type', '')))
        move = receipt.move_ids
        line = move.move_line_ids.filtered(lambda l: l.quantity)
        self.assertTrue(line.picked)
        self.assertEqual(len(line.lot_id), 1)
        self.assertEqual(line.lot_id.name.split('$')[2], 'HT2026-088')
        self.assertEqual(line.supplier_batch_no, 'HT2026-088')
        self.assertEqual(line.lot_id.supplier_batch_no, 'HT2026-088')
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', move.product_id.id),
            ('location_id', '=', receipt.location_dest_id.id),
            ('lot_id', '=', line.lot_id.id)])
        self.assertAlmostEqual(quant.quantity, 1.0)

    def test_partial_schedule_done_keeps_mo_open(self):
        """部分排产完工不提前关结 MO；后续领料/倒冲不受历史 done 消耗行污染。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order1 = self._make_order(mo, 4, manage_mode='report')
        component, line_side = self._stock_line_side(order1, qty=100)
        self._stock_component(mo, qty=100)
        order1.action_generate_picking(qty_this=4, use_line_side=False)
        self._validate_picking(order1.picking_ids.filtered(lambda p: p.state != 'cancel'))
        order1.report_operation_qty(self._rop(order1, self.op_in), 4)
        order1.report_operation_qty(self._rop(order1, self.op_out), 4)
        order1.action_complete(4.0, 'stock')
        self.assertEqual(order1.state, 'done')
        self.assertNotEqual(mo.state, 'done')
        self.assertAlmostEqual(mo.x_mes_unscheduled_qty, 6.0)
        open_raw = mo.move_raw_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
        self.assertEqual(len(open_raw), 1)
        self.assertAlmostEqual(open_raw.product_uom_qty, 20.0)

        order2 = self._make_order(mo, 6, manage_mode='report')
        preview = order2._mes_line_side_preview(6.0)
        self.assertEqual(len(preview), 1)
        self.assertAlmostEqual(preview[0][1], 12.0)
        order2.action_generate_picking(qty_this=6, use_line_side=False)
        p2 = order2.picking_ids.filtered(lambda p: p.state != 'cancel')
        self.assertEqual(len(p2.move_ids), 1)
        self.assertAlmostEqual(p2.move_ids.product_uom_qty, 12.0)
        self._validate_picking(p2)
        qty_before = sum(self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id),
        ]).mapped('quantity'))
        order2.report_operation_qty(self._rop(order2, self.op_in), 6)
        order2.report_operation_qty(self._rop(order2, self.op_out), 6)
        order2.action_complete(6.0, 'stock')
        qty_after = sum(self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id),
        ]).mapped('quantity'))
        self.assertAlmostEqual(qty_before - qty_after, 12.0)
        self.assertEqual(order2.state, 'done')
        self.assertEqual(mo.state, 'done')


@tagged('post_install', '-at_install')
class TestBackflushFallback(MesOrderCommon):
    """backflush-tracked-bom-fallback：批次组件无流水按 BOM 兜底倒扣。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.line_side = cls.env['stock.location'].create({
            'name': 'BFFB-LINE', 'usage': 'internal',
        })
        cls.workshop.component_location_id = cls.line_side.id

    def _lot(self, product, name, removal_date=False):
        vals = {'name': name, 'product_id': product.id, 'company_id': self.company.id}
        if removal_date:
            vals['removal_date'] = removal_date
        return self.env['stock.lot'].create(vals)

    def _fallback_order(self, bom_lines, bom_qty=10.0):
        mo = self._make_bom_mo(
            qty=bom_qty, bom_qty=bom_qty, bom_workshop=self.workshop,
            bom_lines=[(c, q, {'x_board_side': side}) for c, q, side in bom_lines])
        order = self._make_order(mo, bom_qty)
        comp_ids = [c.id for c, _, _ in bom_lines]
        for quant in self.env['stock.quant'].search([
            ('location_id', '=', self.line_side.id),
            ('product_id', 'in', comp_ids),
            ('quantity', '>', 0),
        ]):
            free = quant.quantity - quant.reserved_quantity
            if free > 0.0001:
                order._mes_reserve_line_side(
                    quant.product_id, quant.lot_id, free, self.line_side)
        return order

    def test_tracked_component_falls_back_with_marker(self):
        # spec: mes-backflush/spec/批次组件无流水按 BOM 兜底倒扣/批次组件无流水兜底
        # spec: mes-backflush/spec/批次组件无流水按 BOM 兜底倒扣/兜底扣减打标
        tracked = self._make_component('BFFB-CHIP', tracking='lot')
        untracked = self._make_component('BFFB-SCREW', tracking='none')
        lot = self._lot(tracked, 'LOT-1')
        self._stock(self.line_side, tracked, 20.0, lot=lot)
        self._stock(self.line_side, untracked, 20.0)
        order = self._fallback_order([(tracked, 2.0, 'single'), (untracked, 3.0, 'single')])
        moves = order._mes_backflush(5.0)
        chip_move = moves.filtered(lambda m: m.product_id == tracked)
        screw_move = moves.filtered(lambda m: m.product_id == untracked)
        self.assertEqual(len(chip_move), 1)
        self.assertAlmostEqual(chip_move.product_uom_qty, 1.0)
        self.assertEqual(chip_move.move_line_ids.lot_id, lot)
        self.assertAlmostEqual(chip_move.move_line_ids.quantity, 1.0)
        self.assertAlmostEqual(screw_move.product_uom_qty, 1.5)
        for move in chip_move | screw_move:
            self.assertIn('BOM fallback (no consumption flow)', move.description_picking_manual)

    def test_fefo_split_across_lots(self):
        # spec: mes-backflush/spec/批次组件无流水按 BOM 兜底倒扣/兜底批次按拣料策略选取并跨批次拆行
        tracked = self._make_component('BFFB-CAP', tracking='lot')
        lot_due = self._lot(tracked, 'LOT-DUE', removal_date='2026-01-01')
        lot_later = self._lot(tracked, 'LOT-LATER', removal_date='2027-01-01')
        self._stock(self.line_side, tracked, 0.6, lot=lot_due)
        self._stock(self.line_side, tracked, 5.0, lot=lot_later)
        order = self._fallback_order([(tracked, 2.0, 'single')])
        moves = order._mes_backflush(5.0)
        lines = moves.filtered(lambda m: m.product_id == tracked).move_line_ids.sorted('id')
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].lot_id, lot_due)
        self.assertAlmostEqual(lines[0].quantity, 0.6)
        self.assertEqual(lines[1].lot_id, lot_later)
        self.assertAlmostEqual(lines[1].quantity, 0.4)

    def test_shortage_and_side_filter(self):
        # spec: mes-backflush/spec/批次组件无流水按 BOM 兜底倒扣/线边不足仍整单回滚
        # spec: mes-backflush/spec/批次组件无流水按 BOM 兜底倒扣/面别过滤不变
        with self.subTest('shortage rolls back'):
            empty = self._make_component('BFFB-EMPTY', tracking='lot')
            order = self._fallback_order([(empty, 2.0, 'single')])
            with self.assertRaises(ValidationError) as ctx:
                order._mes_backflush(5.0)
            self.assertIn('Line-side stock', str(ctx.exception))

        with self.subTest('side filter unchanged'):
            single_c = self._make_component('BFFB-SINGLE', tracking='lot')
            top_c = self._make_component('BFFB-TOP', tracking='lot')
            self._stock(self.line_side, single_c, 20.0, lot=self._lot(single_c, 'LOT-S'))
            self._stock(self.line_side, top_c, 20.0, lot=self._lot(top_c, 'LOT-T'))
            order = self._fallback_order([(single_c, 2.0, 'single'), (top_c, 4.0, 'top')])
            moves = order._mes_backflush(10.0)
            self.assertTrue(moves.filtered(lambda m: m.product_id == single_c))
            self.assertFalse(moves.filtered(lambda m: m.product_id == top_c))


@tagged('post_install', '-at_install')
class TestPalletReceipt(MesOrderCommon):
    """攒托开单（下线收尾开单、未投产拦截、成品台级 SN-lot）。"""

    def _pack_and_close(self, order, carton_no, pallet_no):
        identity = self.env['sn.wsd.serial.identity'].create({
            'name': 'SN-PACK-%s' % carton_no})
        carton = self.env['stock.package'].get_or_create_wsd_package(
            carton_no, 'carton', self.company)
        self.env['sn.wsd.meter.pack.record'].create({
            'serial_identity_id': identity.id,
            'production_id': order.production_id.id,
            'carton_package_id': carton.id,
        })
        BindLog = self.env['sn.wsd.carton.pallet.binding.log']
        BindLog.bind_carton_to_pallet(pallet_no, carton_no)
        BindLog.close_pallet(pallet_no)
        return self.env['stock.package'].search([
            ('name', '=', pallet_no),
            ('x_wsd_company_id', '=', self.company.id),
            ('x_wsd_package_role', '=', 'pallet'),
        ], limit=1)

    def test_receive_after_offline_and_released_blocked(self):
        BindLog = self.env['sn.wsd.carton.pallet.binding.log']

        with self.subTest('offline in_progress order receives pallet'):
            order = self._order_with_output(sn='126100000021')
            self._stock_line_side(order)
            order.action_offline()
            self.assertFalse(order.x_online_date)
            self.assertEqual(order.state, 'in_progress')
            pallet = self._pack_and_close(order, 'CTN-PLT-1', 'PLT-0001')
            result = BindLog.receive_pallets(['PLT-0001'])
            self.assertTrue(result['ok'])
            self.assertEqual(len(result['receipts']), 1)
            self.assertEqual(result['receipts'][0]['qty'], 1)
            self.assertEqual(pallet.x_wsd_pack_state, 'received')
            self.assertEqual(order.x_done_qty, 1.0)
            self.assertEqual(order.state, 'done')

        with self.subTest('released order blocked'):
            order = self._make_order(self._make_bom_mo(), 4)
            self.assertEqual(order.state, 'released')
            pallet = self._pack_and_close(order, 'CTN-PLT-2', 'PLT-0002')
            with self.assertRaises(ValidationError) as ctx:
                BindLog.receive_pallets(['PLT-0002'])
            self.assertIn('must be in progress to receive products', str(ctx.exception))
            self.assertNotEqual(pallet.x_wsd_pack_state, 'received')

    def test_pallet_receipt_per_meter_lots(self):
        order = self._order_with_output(sn='126100000022')
        self._stock_line_side(order)
        finished = order.production_id.product_id
        finished.write({'tracking': 'lot', 'is_storable': True})
        self._pack_and_close(order, 'CTN-SN-1', 'PLT-SN-0001')
        result = self.env['sn.wsd.carton.pallet.binding.log'].receive_pallets(['PLT-SN-0001'])
        self.assertTrue(result['ok'])
        receipt = order.picking_ids.filtered(
            lambda p: p.picking_type_id.sequence_code == 'sn.wsd.mes.picking.receipt')
        lines = receipt.move_ids.move_line_ids
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.lot_id.name, 'SN-PACK-CTN-SN-1')
        self.assertAlmostEqual(lines.quantity, 1.0)
        self.assertEqual(lines.lot_id.source_picking_id, receipt)
        self.assertTrue(lines.lot_id.arrival_batch_no)
        self.assertEqual(lines.supplier_batch_no, lines.lot_id.supplier_batch_no)
        self.assertTrue(lines.supplier_batch_no)
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        quant = self.env['stock.quant'].search([
            ('product_id', '=', finished.id),
            ('location_id', '=', receipt.location_dest_id.id),
            ('lot_id', '=', lines.lot_id.id)])
        self.assertAlmostEqual(quant.quantity, 1.0)
        records = self.env['sn.wsd.meter.pack.record'].search([
            ('carton_package_id.name', '=', 'CTN-SN-1')])
        self.assertEqual(records._mes_sn_lots(), lines.lot_id)
