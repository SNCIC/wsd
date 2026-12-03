from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import MesOrderCommon
from .pick_gate import give_pick


@tagged('post_install', '-at_install')
class TestReportMode(MesOrderCommon):
    """报工模式（report-offline + 配额/报废）：
    ①报工不要求在线/上线，首笔报工转入生产中（领料不可跳过）
    ②顺序锁=级联制：本工序累计(OK+报废)+本批 ≤ 前置工序累计(OK+报废)
    ③配额锁（OK+报废占额，NG 为统计量不占额，整批不超余量），报废落原生报废单。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.workshop.component_location_id = cls.env['stock.location'].create({
            'name': 'RPO-LINE-SIDE', 'usage': 'internal',
        }).id
        Operation = cls.env['sn.wsd.operation']
        cls.op_a = Operation.create({'name': 'RPO-A', 'code': 'RPOA'})
        cls.op_b = Operation.create({'name': 'RPO-B', 'code': 'RPOB'})
        cls.op_c = Operation.create({'name': 'RPO-C', 'code': 'RPOC'})
        cls.op_d = Operation.create({'name': 'RPO-D', 'code': 'RPOD'})
        cls.rpo_route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-RPO', 'code': 'RTRPO',
            'x_workshop_id': cls.workshop.id,
        })
        cls.rpo_route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_a.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_b.id, 'sequence': 20}),
                (0, 0, {'operation_id': cls.op_c.id, 'sequence': 30}),
                (0, 0, {'operation_id': cls.op_d.id, 'sequence': 40}),
            ],
            'x_daily_input_operation_id': cls.op_a.id,
            'x_daily_output_operation_id': cls.op_d.id,
            'x_workorder_input_operation_id': cls.op_a.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.rpo_route.id, 'x_drawing_no': 'DWG-RPO',
        })
        route_ops = cls.rpo_route.route_operation_ids.sorted('sequence')
        route_ops[0].x_allow_entry = True
        route_ops[3].x_allow_exit = True
        for pred, succ in zip(route_ops, route_ops[1:]):
            succ.blocked_by_route_operation_ids = [(6, 0, pred.ids)]

    def _make_report_order(self, qty=20):
        mo = self._make_bom_mo(qty=qty, drawing='DWG-RPO')
        return self._make_order(mo, qty, manage_mode='report')

    def _op(self, order, operation):
        return order.x_route_operation_ids.filtered(
            lambda r: r.operation_id == operation)[:1]

    def _reported(self, order, operation):
        op = self._op(order, operation)
        return sum(op.report_ids.mapped(lambda r: r.qty_ok + r.qty_scrap))

    def test_first_report_needs_picking_and_offline_allowed(self):
        """released 未领料报工被拦；领料后首笔报工转入生产中；下线后照常报工。"""
        with self.subTest('picking gate then first report starts order'):
            order = self._make_report_order()
            self.assertEqual(order.state, 'released')
            with self.assertRaises(ValidationError) as ctx:
                order.report_operation_qty(self._op(order, self.op_a), 5)
            self.assertIn('no material requisition yet', str(ctx.exception))
            give_pick(self.env, order)
            order.report_operation_qty(self._op(order, self.op_a), 20)
            self.assertEqual(order.state, 'in_progress')
            self.assertEqual(self._reported(order, self.op_a), 20.0)
            with self.assertRaises(ValidationError) as ctx:
                order.report_operation_qty(self._op(order, self.op_a), 1)
            self.assertIn('plan remainder', str(ctx.exception))

        with self.subTest('report continues after offline'):
            order2 = self._make_report_order()
            give_pick(self.env, order2)
            order2.action_online()
            order2.report_operation_qty(self._op(order2, self.op_a), 20)
            order2.action_offline()
            self.assertFalse(order2.x_online_date)
            order2.report_operation_qty(self._op(order2, self.op_b), 15)
            self.assertEqual(self._reported(order2, self.op_b), 15.0)

    def test_cascade_unlock_boundaries_and_scrap_ng(self):
        """级联解锁边界（A20→B15→C10→D5）与级联口径（OK+报废占额、NG 不占）。"""
        with self.subTest('cascade unlock and upper boundaries'):
            order = self._make_report_order()
            give_pick(self.env, order)
            order.report_operation_qty(self._op(order, self.op_a), 20)
            order.report_operation_qty(self._op(order, self.op_b), 15)
            order.report_operation_qty(self._op(order, self.op_c), 10)
            order.report_operation_qty(self._op(order, self.op_d), 5)
            self.assertEqual(order.state, 'in_progress')
            self.assertEqual(order.x_input_qty, 20.0)
            self.assertEqual(self._op(order, self.op_a).x_reported_qty, 20.0)
            self.assertEqual(self._reported(order, self.op_b), 15.0)
            self.assertEqual(self._reported(order, self.op_c), 10.0)
            self.assertEqual(self._reported(order, self.op_d), 5.0)
            self.assertEqual(order.x_output_qty, 5.0)
            with self.assertRaises(ValidationError) as ctx:
                order.report_operation_qty(self._op(order, self.op_c), 6)
            self.assertIn('predecessors', str(ctx.exception))
            with self.assertRaises(ValidationError) as ctx:
                order.report_operation_qty(self._op(order, self.op_d), 6)
            self.assertIn('predecessors', str(ctx.exception))

        with self.subTest('cascade counts scrap not NG'):
            order2 = self._make_report_order()
            give_pick(self.env, order2)
            component = order2.production_id.bom_id.bom_line_ids.product_id
            self._stock(self.workshop.component_location_id, component, 100)
            order2.report_operation_qty(self._op(order2, self.op_a), 20)
            order2.report_operation_qty(
                self._op(order2, self.op_b), 12, qty_ng=2, qty_scrap=2,
                scrap_reason=self.scrap_reason)
            self.assertEqual(self._reported(order2, self.op_b), 14.0)
            order2.report_operation_qty(self._op(order2, self.op_c), 14)
            with self.assertRaises(ValidationError):
                order2.report_operation_qty(self._op(order2, self.op_c), 1)

    def test_report_quota_scrap_and_completion(self):
        """配额口径（OK+报废占额、NG 不占额但受余量限制）、报废落原生报废单与完工公式。"""
        self._set_line_side()
        mo = self._make_bom_mo(qty=10)
        order = self._make_order(mo, 4, manage_mode='report')
        self._gate_online(order)
        op_in_row = order.x_mes_route_id.x_daily_input_operation_id
        op_out_row = order.x_mes_route_id.x_daily_output_operation_id
        component, line_side = self._stock_line_side(order)
        # batch OK 3 + NG 1 -> effective 3, remainder 1
        order.report_operation_qty(op_in_row, 3, 1)
        self.assertEqual(op_in_row.x_reported_ng_qty, 1.0)
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_in_row, 2)
        with self.assertRaises(ValidationError):
            order.report_operation_qty(op_in_row, 0, 2)
        # scrap 1 -> native scrap order per component, validated, quota closed
        order.report_operation_qty(
            op_in_row, 0, 0, 1, scrap_reason=self.scrap_reason)
        scrap = self.env['stock.scrap'].search([('origin', '=', order.name)])
        self.assertEqual(len(scrap), 1)
        self.assertEqual(scrap.scrap_qty, 2.0)
        self.assertEqual(scrap.state, 'done')
        self.assertEqual(scrap.x_scrap_reason_id, self.scrap_reason)
        self.assertEqual(scrap.location_id, line_side)
        quant = self.env['stock.quant'].search([
            ('product_id', '=', component.id),
            ('location_id', '=', line_side.id)])
        self.assertEqual(quant.quantity, 98.0)
        # input op complete (3 OK + 1 scrap >= 4) -> output reportable
        order.report_operation_qty(op_out_row, 4)
        self.assertEqual(order.x_output_qty, 4.0)
        # invested amount counts NG: 3 + 1 + 1 = 5
        self.assertEqual(order.x_input_qty, 5.0)
