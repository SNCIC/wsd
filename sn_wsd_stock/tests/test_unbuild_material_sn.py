from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestUnbuildMaterialSn(TransactionCase):
    """unbuild-order-adaptation: disassemble a (possibly purchased) finished
    product without a manufacturing order — lot candidates open up to in-stock
    lots, tracked components get freshly minted 5-segment material SNs
    (batch segment = unbuild reference), untracked components stay bare."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.seq = cls.env['ir.sequence'].search(
            [('code', '=', 'sn.wsd.material.serial')], limit=1)
        cls.comp1 = cls.env['product.product'].create({
            'name': 'Main Board', 'default_code': 'PCB-FT2',
            'tracking': 'lot', 'is_storable': True,
        })
        cls.comp2 = cls.env['product.product'].create({
            'name': 'Case', 'default_code': 'CASE-FT2',
            'tracking': 'lot', 'is_storable': True,
        })
        cls.screw = cls.env['product.product'].create({
            'name': 'Screw M2x4', 'default_code': 'SCRW-M2X4',
            'tracking': False, 'is_storable': True,
        })
        cls.finished = cls.env['product.product'].create({
            'name': 'FT2 Meter', 'default_code': 'FT2-METER',
            'tracking': 'lot', 'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.finished.product_tmpl_id.id,
            'product_qty': 1, 'type': 'normal',
            'bom_line_ids': [
                Command.create({'product_id': cls.comp1.id, 'product_qty': 1}),
                Command.create({'product_id': cls.comp2.id, 'product_qty': 1}),
                Command.create({'product_id': cls.screw.id, 'product_qty': 4}),
            ],
        })
        cls.company_code = (cls.env.company.partner_id.ref or '').strip()
        cls.purchased_lot = cls.env['stock.lot'].create({
            'name': 'FT2-METER$WSD$20261202$100$000300',
            'product_id': cls.finished.id,
            'company_id': cls.env.company.id,
        })
        cls.env['stock.quant']._update_available_quantity(
            cls.finished, cls.wh.lot_stock_id, 100, lot_id=cls.purchased_lot)

    def _set_serial_next(self, value):
        self.seq.write({'number_next_actual': value})
        return self.seq.get_next_char(value)

    def _create_unbuild(self, lot=False, qty=5):
        vals = {
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': qty,
            'location_id': self.wh.lot_stock_id.id,
            'location_dest_id': self.wh.lot_stock_id.id,
        }
        if lot:
            vals['lot_ids'] = [Command.set(lot.ids)]
        return self.env['mrp.unbuild'].create(vals)

    def test_lot_candidates_open_to_in_stock_lots(self):
        """无 MO：批次候选放开为在库物料SN（含外购批级码），空库存 lot 不进。"""
        empty_lot = self.env['stock.lot'].create({
            'name': 'FT2-METER$WSD$20261201$50$000299',
            'product_id': self.finished.id,
            'company_id': self.env.company.id,
        })
        order = self._create_unbuild()
        self.assertIn(self.purchased_lot, order.lot_producing_ids)
        self.assertNotIn(empty_lot, order.lot_producing_ids)

    def test_unbuild_without_mo_requires_lot_for_tracked_product(self):
        """tracking 成品不填批次，标准拦截保留。"""
        order = self._create_unbuild(lot=False)
        with self.assertRaises(UserError):
            order.action_unbuild()

    def test_unbuild_without_mo_mints_component_sns(self):
        """无 MO 拆解：tracking 组件逐行新发 5 段码（批次段=拆解单号），
        不跟踪组件裸数量，成品 lot 扣减。"""
        order = self._create_unbuild(lot=self.purchased_lot, qty=5)
        next_char = self._set_serial_next(301)
        pcb_name = f'PCB-FT2${self.company_code}${order.name}$5${next_char}'
        case_next = self.seq.get_next_char(302)
        case_name = f'CASE-FT2${self.company_code}${order.name}$5${case_next}'

        order.action_unbuild()
        self.assertEqual(order.state, 'done')

        produce_lines = order.produce_line_ids
        pcb_line = produce_lines.filtered(lambda m: m.product_id == self.comp1)
        case_line = produce_lines.filtered(lambda m: m.product_id == self.comp2)
        screw_line = produce_lines.filtered(lambda m: m.product_id == self.screw)
        self.assertEqual(pcb_line.move_line_ids.lot_id.name, pcb_name)
        self.assertEqual(case_line.move_line_ids.lot_id.name, case_name)
        self.assertEqual(pcb_line.quantity, 5)
        self.assertEqual(case_line.quantity, 5)
        self.assertFalse(screw_line.move_line_ids.mapped('lot_id'))
        self.assertEqual(screw_line.quantity, 20)

        minted = (pcb_line | case_line).move_line_ids.lot_id
        self.assertEqual(set(minted.mapped('arrival_batch_no')), {order.name})
        self.assertEqual(minted.mapped('material_sn_base'), [pcb_name, case_name])
        self.assertEqual(minted.mapped('initial_quantity'), [5.0, 5.0])

        quant = self.env['stock.quant']._gather(
            self.finished, self.wh.lot_stock_id, lot_id=self.purchased_lot)
        self.assertEqual(sum(quant.mapped('quantity')), 95)
        for lot in minted:
            got = self.env['stock.quant']._gather(
                lot.product_id, self.wh.lot_stock_id, lot_id=lot)
            self.assertEqual(sum(got.mapped('quantity')), 5)

    def test_unbuild_mint_duplicate_sn_blocked(self):
        """同产品重码即拦：预占下一个序号对应的码名。"""
        order = self._create_unbuild(lot=self.purchased_lot, qty=1)
        next_char = self._set_serial_next(400)
        self.env['stock.lot'].create({
            'name': f'PCB-FT2${self.company_code}${order.name}$1${next_char}',
            'product_id': self.comp1.id,
            'company_id': self.env.company.id,
        })
        with self.assertRaises(ValidationError):
            order.action_unbuild()

    def test_print_material_labels(self):
        order = self._create_unbuild(lot=self.purchased_lot, qty=2)
        order.action_unbuild()
        action = order.action_print_material_labels()
        self.assertEqual(action['report_name'],
                         'sn_wsd_stock.report_incoming_material_label_zpl')

    def test_unbuild_with_mo_restores_original_lots(self):
        """有 MO 拆解维持标准：组件还原 MO 消耗的原 lot，不新发码。"""
        self._set_serial_next(500)
        comp_lot = self.env['stock.lot'].create({
            'name': 'PCB-FT2$WSD$20261201$9$000298',
            'product_id': self.comp1.id,
            'company_id': self.env.company.id,
        })
        self.env['stock.quant']._update_available_quantity(
            self.comp1, self.wh.lot_stock_id, 9, lot_id=comp_lot)
        self.env['stock.quant']._update_available_quantity(
            self.screw, self.wh.lot_stock_id, 40)
        mo = self.env['mrp.production'].create({
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': 1,
            'uom_id': self.finished.uom_id.id,
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        mo.action_assign()
        mo.qty_producing = 1
        finished_lot = self.env['stock.lot'].create({
            'name': '126110003668',
            'product_id': self.finished.id,
            'company_id': self.env.company.id,
        })
        mo.lot_producing_ids = finished_lot
        pcb_move = mo.move_raw_ids.filtered(
            lambda m: m.product_id == self.comp1)
        pcb_move.move_line_ids.lot_id = comp_lot
        mo.move_raw_ids.picked = True
        # 20.0 dropped mrp.bom.consumption: 'flexible' is now skip_consumption
        mo.with_context(skip_consumption=True).button_mark_done()
        self.assertEqual(mo.state, 'done')

        order = self.env['mrp.unbuild'].create({
            'product_id': self.finished.id,
            'mo_id': mo.id,
            'product_qty': 1,
            'lot_ids': [Command.set(finished_lot.ids)],
            'location_id': self.wh.lot_stock_id.id,
            'location_dest_id': self.wh.lot_stock_id.id,
        })
        lot_count_before = self.env['stock.lot'].search_count([])
        order.action_unbuild()
        self.assertEqual(order.state, 'done')
        restored = order.produce_line_ids.filtered(
            lambda m: m.product_id == self.comp1).move_line_ids.lot_id
        self.assertEqual(restored, comp_lot)
        # 未新发任何组件码：lot 总数不变
        self.assertEqual(self.env['stock.lot'].search_count([]), lot_count_before)

    def test_meter_sn_register_splits_lines_per_unit(self):
        """登记成品表SN：逐台拆行一台一 lot、同名 lot 复用、超量拦。"""
        supplier = self.env['res.partner'].create({'name': 'ACME Supply'})
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.wh.in_type_id.id,
            'partner_id': supplier.id,
            'location_id': self.wh.in_type_id.default_location_src_id.id,
            'location_dest_id': self.wh.in_type_id.default_location_dest_id.id,
            'move_ids': [Command.create({
                'product_id': self.finished.id,
                'product_uom_qty': 3,
            })],
        })
        picking.action_confirm()
        move = picking.move_ids
        move.quantity = 3

        wizard = self.env['sn.wsd.meter.sn.register'].create({
            'picking_id': picking.id,
            'move_id': move.id,
            'sn_text': '126110003668\n126110003669',
        })
        wizard.action_register()
        lines = move.move_line_ids
        self.assertEqual(len(lines), 3)  # 2 条带码行 + 1 条余量行
        self.assertEqual(set(lines.mapped('quantity')), {1.0})
        lot = lines.filtered(
            lambda l: l.lot_id.name == '126110003668').lot_id
        self.assertEqual(lot.source_picking_id, picking)
        self.assertEqual(lot.supplier_name, 'ACME Supply')
        self.assertEqual(lot.initial_quantity, 1.0)

        # 同名 lot 复用不重建：第三台仍登记 126110003668
        existing = lines.mapped('lot_id')
        wizard2 = self.env['sn.wsd.meter.sn.register'].create({
            'picking_id': picking.id,
            'move_id': move.id,
            'sn_text': '126110003668',
        })
        wizard2.action_register()
        self.assertEqual(len(move.move_line_ids), 3)
        reused_lines = move.move_line_ids.filtered(
            lambda l: l.lot_id.name == '126110003668')
        self.assertEqual(len(reused_lines), 2)
        self.assertIn(reused_lines.lot_id, existing)
        self.assertEqual(
            self.env['stock.lot'].search_count(
                [('name', '=', '126110003668'),
                 ('product_id', '=', self.finished.id)]), 1)

        # 剩余量不足即拦
        with self.assertRaises(ValidationError):
            self.env['sn.wsd.meter.sn.register'].create({
                'picking_id': picking.id,
                'move_id': move.id,
                'sn_text': '126110003671\n126110003672',
            }).action_register()
