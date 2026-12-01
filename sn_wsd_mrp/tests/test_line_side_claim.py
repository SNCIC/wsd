from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLineSideClaim(TransactionCase):
    """line-side-material-claim 批 1：领料先吃线边空闲量。

    - 线边够：不生成领料单，划归台数记在制令单上，料被本单占住；
    - 线边不够：一张领料单含「线边划归 + 仓库领入」两类明细；
    - 关闭优先利库：全部从仓库领，无划归明细；
    - 划归量计入 BOM 行累计封顶，不能重复领。
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-LSC', 'code': 'WSLSC'})
        cls.line = cls.env['sn.mrp.production.line'].create({
            'name': 'LSC', 'code': 'LSC', 'workshop_id': cls.workshop.id})
        cls.bom_workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-LSC-BOM', 'code': 'WSLSCB'})
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        if cls.wh and cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.bom_workshop.component_location_id = \
                cls.env['stock.location'].create({
                    'name': 'LSC-BOM-COMP', 'usage': 'internal',
                    'location_id': cls.wh.pbm_loc_id.id,
                }).id
        if cls.wh and cls.wh.manufacture_steps == 'pbm_sam' and cls.wh.sam_loc_id:
            cls.bom_workshop.finished_product_location_id = \
                cls.env['stock.location'].create({
                    'name': 'LSC-BOM-FP', 'usage': 'internal',
                    'location_id': cls.wh.sam_loc_id.id,
                }).id
        cls.line_side = cls.env['stock.location'].create({
            'name': 'LSC-LINE-SIDE', 'usage': 'internal',
            'location_id': cls.wh.lot_stock_id.id,
        })
        cls.workshop.component_location_id = cls.line_side.id
        cls.route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-LSC', 'code': 'RTLSC',
            'x_workshop_id': cls.workshop.id,
        })
        cls.op_in = cls.env['sn.wsd.operation'].create(
            {'name': 'LSC-IN', 'code': 'LSCIN'})
        cls.op_out = cls.env['sn.wsd.operation'].create(
            {'name': 'LSC-OUT', 'code': 'LSCOUT'})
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
            'route_id': cls.route.id, 'x_drawing_no': 'DWG-LSC',
        })
        cls.component = cls.env['product.product'].create({
            'name': 'COMP-LSC', 'uom_id': cls.uom_unit.id,
            'is_storable': True,
        })

    def _make_mo(self, qty=10):
        product = self.env['product.product'].create({
            'name': 'P-LSC', 'uom_id': self.uom_unit.id,
            'default_code': 'DWG-LSC', 'x_board_side': 'single',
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
        return self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': qty,
            'bom_id': bom.id, 'company_id': self.company.id,
        })

    def _make_order(self, mo, qty):
        return self.env['sn.wsd.mes.order'].create({
            'production_id': mo.id,
            'production_line_id': self.line.id,
            'date_plan': fields.Date.today(),
            'planned_qty': qty,
            'x_manage_mode': 'station',
        })

    def _stock(self, location, product, qty):
        return self.env['stock.quant'].create({
            'product_id': product.id,
            'location_id': location.id,
            'quantity': qty,
        })

    def _order_reserved(self, order, product):
        return sum(order._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == product).mapped(
                'quantity_product_uom'))

    # --- 线边够：不建单，直接划归并记台数 ---
    def test_01_full_claim_no_picking(self):
        mo = self._make_mo()
        order = self._make_order(mo, 4)
        # 4 台 × 2/台 = 8 颗需求；线边空闲 20 颗
        self._stock(self.line_side, self.component, 20)
        picking = order.action_generate_picking(qty_this=4)
        self.assertFalse(
            picking, 'Full line-side coverage must not create a requisition')
        self.assertFalse(order.picking_ids)
        self.assertAlmostEqual(order.x_line_side_claim_qty, 4.0)
        self.assertAlmostEqual(order.picked_qty, 4.0)
        self.assertAlmostEqual(self._order_reserved(order, self.component), 8.0)
        quant = self.env['stock.quant'].search([
            ('product_id', '=', self.component.id),
            ('location_id', '=', self.line_side.id)])
        self.assertAlmostEqual(quant.quantity, 20.0)
        self.assertAlmostEqual(quant.reserved_quantity, 8.0)

    # --- 线边不够：一张单，两类明细 ---
    def test_02_partial_claim_creates_both_lines(self):
        mo = self._make_mo()
        order = self._make_order(mo, 4)
        self._stock(self.wh.lot_stock_id, self.component, 100)
        self._stock(self.line_side, self.component, 5)
        picking = order.action_generate_picking(qty_this=4)
        self.assertTrue(picking)
        self.assertAlmostEqual(
            sum(picking.x_claim_line_ids.mapped('quantity')), 5.0)
        self.assertAlmostEqual(
            sum(picking.move_ids.mapped('product_uom_qty')), 3.0)
        self.assertAlmostEqual(picking.x_mes_order_qty, 4.0)
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        # 划归 5 + 领入 3 = 8，全部记在本单名下
        self.assertAlmostEqual(self._order_reserved(order, self.component), 8.0)

    # --- 关闭优先利库：全部从仓库领 ---
    def test_03_unchecked_claims_nothing(self):
        mo = self._make_mo()
        order = self._make_order(mo, 4)
        self._stock(self.wh.lot_stock_id, self.component, 100)
        self._stock(self.line_side, self.component, 20)
        picking = order.action_generate_picking(
            qty_this=4, use_line_side=False)
        self.assertTrue(picking)
        self.assertFalse(picking.x_claim_line_ids)
        self.assertAlmostEqual(
            sum(picking.move_ids.mapped('product_uom_qty')), 8.0)
        self.assertAlmostEqual(order.x_line_side_claim_qty, 0.0)

    # --- 整卷超发：多出的量同样归本单，他单拿不到 ---
    def test_05_over_issued_reel_stays_with_the_order(self):
        mo = self._make_mo()
        order = self._make_order(mo, 4)
        self._stock(self.wh.lot_stock_id, self.component, 1500)
        picking = order.action_generate_picking(qty_this=4)
        # 模拟扫 SN 带量：整卷 1500 全部发出（需求只有 8）
        line = picking.move_ids.move_line_ids[:1]
        if not line:
            picking.move_ids.picked = True
        else:
            line.quantity = 1500
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        # 占用按实发 1500，不是按需求 8
        self.assertAlmostEqual(
            self._order_reserved(order, self.component), 1500.0)
        # 另一张单领料时，这 1500 一颗都划归不到（都被占住了）
        other_mo = self._make_mo()
        other = self._make_order(other_mo, 4)
        claimable = other._mes_line_side_free_by_lot(
            self.component, self.line_side)
        self.assertFalse(
            [row for row in claimable if row[1] > 0.0001],
            'the over-issued reel must stay reserved for its own order')

    # --- 划归量计入 BOM 行累计：不能重复领 ---
    def test_04_claim_counts_against_cap(self):
        mo = self._make_mo()
        order = self._make_order(mo, 4)
        self._stock(self.line_side, self.component, 20)
        order.action_generate_picking(qty_this=4)
        issued = order._mes_issued_qty(
            self.component,
            order.picking_ids.filtered(lambda p: p.state != 'cancel'))
        self.assertAlmostEqual(issued, 0.0)
        # 纯划归不生成单据，额度按已覆盖台数判断：再领 4 台会被排产封顶拦住
        with self.assertRaises(Exception):
            order.action_generate_picking(qty_this=1)

    # --- 草稿领料单也占台数额度（2026-12-01 口径变更） ---
    def test_06_draft_picking_counts_toward_cap(self):
        mo = self._make_mo()
        order = self._make_order(mo, 6)
        self._stock(self.wh.lot_stock_id, self.component, 100)
        # 第一笔：4 台，停在未验证（draft/assigned）状态
        picking = order.action_generate_picking(qty_this=4)
        self.assertIn(picking.state, ('draft', 'confirmed', 'assigned'))
        self.assertAlmostEqual(order.picked_qty, 0.0)
        self.assertAlmostEqual(order._mes_covered_qty(), 4.0)
        # 4（草稿已占）+ 3 > 6：被台数封顶拦住
        with self.assertRaises(Exception):
            order.action_generate_picking(qty_this=3)
        # 4 + 2 = 6：正好领满，放行
        second = order.action_generate_picking(qty_this=2)
        self.assertAlmostEqual(second.x_mes_order_qty, 2.0)
        # 领满后再领任何数量都被拦
        with self.assertRaises(Exception):
            order.action_generate_picking(qty_this=1)
        # 取消第一张草稿单：额度释放，又能领 4 台
        picking.action_cancel()
        self.assertAlmostEqual(order._mes_covered_qty(), 2.0)
        third = order.action_generate_picking(qty_this=4)
        self.assertAlmostEqual(third.x_mes_order_qty, 4.0)
