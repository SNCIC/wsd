from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPickValidateReclaim(TransactionCase):
    """pick-validate-reclaim: 验证领料单时按线边当前空闲量重算划归。

    领料单是建单瞬间的快照：建单时上游料还没完工入线边，单据按「仓库领入」
    建行；等到验证时料已在线边、仓库却没有，验证只会报缺料。这里验证前
    重算一次，只把**仓库确实拿不到**的缺口转成划归，料不动。
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-PVR', 'code': 'WSPVR'})
        cls.line = cls.env['sn.mrp.production.line'].create({
            'name': 'PVR', 'code': 'PVR', 'workshop_id': cls.workshop.id})
        # 线边与 WH/Stock 平级（现场口径），不是库存的子库位
        cls.line_side = cls.env['stock.location'].create({
            'name': 'PVR-LINE-SIDE', 'usage': 'internal',
            'location_id': cls.wh.view_location_id.id,
        })
        cls.workshop.component_location_id = cls.line_side.id
        cls.bom_workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-PVR-BOM', 'code': 'WSPVRB'})
        if cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.bom_workshop.component_location_id = \
                cls.env['stock.location'].create({
                    'name': 'PVR-BOM-COMP', 'usage': 'internal',
                    'location_id': cls.wh.pbm_loc_id.id,
                }).id
        cls.route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-PVR', 'code': 'RTPVR',
            'x_workshop_id': cls.workshop.id,
        })
        cls.op_in = cls.env['sn.wsd.operation'].create(
            {'name': 'PVR-IN', 'code': 'PVRIN'})
        cls.op_out = cls.env['sn.wsd.operation'].create(
            {'name': 'PVR-OUT', 'code': 'PVROUT'})
        cls.route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_in.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_out.id, 'sequence': 20}),
            ],
            'x_daily_input_operation_id': cls.op_in.id,
            'x_daily_output_operation_id': cls.op_out.id,
            'x_workorder_input_operation_id': cls.op_in.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.route.id, 'x_drawing_no': 'DWG-PVR',
        })
        cls.component = cls.env['product.product'].create({
            'name': 'COMP-PVR', 'uom_id': cls.uom_unit.id,
            'is_storable': True,
        })

    # --- helpers -----------------------------------------------------
    def _make_order(self, qty=4):
        product = self.env['product.product'].create({
            'name': 'P-PVR', 'uom_id': self.uom_unit.id,
            'default_code': 'DWG-PVR', 'x_board_side': 'single',
        })
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_uom_id': self.uom_unit.id,
            'product_qty': 1.0,
            'type': 'normal',
            'x_workshop_id': self.bom_workshop.id,
            'bom_line_ids': [(0, 0, {
                'product_id': self.component.id,
                'product_qty': 2.0,
                'product_uom_id': self.uom_unit.id,
            })],
        })
        mo = self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': qty,
            'bom_id': bom.id, 'company_id': self.company.id,
        })
        return self.env['sn.wsd.mes.order'].create({
            'production_id': mo.id,
            'production_line_id': self.line.id,
            'date_plan': fields.Date.today(),
            'planned_qty': qty,
            'x_manage_mode': 'station',
        })

    def _stock(self, location, qty):
        return self.env['stock.quant'].create({
            'product_id': self.component.id,
            'location_id': location.id,
            'quantity': qty,
        })

    def _reserved(self, order):
        return sum(order._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == self.component).mapped(
                'quantity_product_uom'))

    def _snapshot_picking(self, order, qty):
        """Simulate a requisition built while the line side was still empty."""
        picking = order.action_generate_picking(
            qty_this=qty, use_line_side=False)
        self.assertTrue(picking)
        self.assertFalse(picking.x_claim_line_ids)
        return picking

    # --- 整单缺口都被线边覆盖：转纯划归，单据取消、台数并入划归 ---
    def test_01_full_shortage_becomes_pure_claim(self):
        order = self._make_order(4)
        picking = self._snapshot_picking(order, 4)
        self.assertAlmostEqual(
            sum(picking.move_ids.mapped('product_uom_qty')), 8.0)
        # 上游订单此刻完工入线边 8 颗
        self._stock(self.line_side, 8)
        picking.button_validate()
        self.assertEqual(picking.state, 'cancel')
        self.assertAlmostEqual(
            sum(picking.x_claim_line_ids.mapped('quantity')), 8.0)
        self.assertAlmostEqual(order.x_line_side_claim_qty, 4.0)
        self.assertAlmostEqual(order._mes_covered_qty(), 4.0)
        self.assertAlmostEqual(self._reserved(order), 8.0)
        quant = self.env['stock.quant'].search([
            ('product_id', '=', self.component.id),
            ('location_id', '=', self.line_side.id)])
        self.assertAlmostEqual(quant.quantity, 8.0)
        self.assertAlmostEqual(quant.reserved_quantity, 8.0)

    # --- 部分缺口：划归 + 仓库领入同单，验证一次过账 ---
    def test_02_partial_shortage_keeps_goods_move(self):
        order = self._make_order(4)
        picking = self._snapshot_picking(order, 4)
        self._stock(self.wh.lot_stock_id, 3)
        self._stock(self.line_side, 5)
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertAlmostEqual(
            sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
        self.assertAlmostEqual(
            sum(picking.move_ids.mapped('product_uom_qty')), 3.0)
        # 5 划归 + 3 实领 = 8，全部记在本单名下
        self.assertAlmostEqual(self._reserved(order), 8.0)

    # --- 仓库够时不抢线边量 ---
    def test_03_no_claim_when_warehouse_covers(self):
        order = self._make_order(4)
        picking = self._snapshot_picking(order, 4)
        self._stock(self.wh.lot_stock_id, 100)
        self._stock(self.line_side, 20)
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertFalse(picking.x_claim_line_ids)
        self.assertAlmostEqual(order.x_line_side_claim_qty, 0.0)

    # --- 重复点验证不会重复划归同一份线边空闲量 ---
    def test_04_retry_does_not_claim_twice(self):
        order = self._make_order(4)
        picking = self._snapshot_picking(order, 4)
        self._stock(self.line_side, 5)
        # 第一次：划归 5，剩 3 颗仓库仍无料，验证会失败/挂起
        try:
            picking.button_validate()
        except Exception:
            pass
        claimed_first = sum(picking.x_claim_line_ids.mapped('quantity'))
        self.assertAlmostEqual(claimed_first, 5.0)
        # 第二次：线边空闲量已被本单占位，不得再划归一份
        try:
            picking.button_validate()
        except Exception:
            pass
        self.assertAlmostEqual(
            sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
