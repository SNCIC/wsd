from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDocLabelFinishedSn(TransactionCase):
    """PDA Document Labels integration with finished-goods completion receipts:
    - Excludes line-side destination receipts even if pending;
    - Shows pending finished-goods receipts even before material SN exists;
    - Auto-generates 5-segment batch material SNs (with picking_id set) when
      opening an unassigned receipt on PDA, idempotently;
    - Hides the receipt once printed (via PDA or PC) and restores it when
      include_printed=True for reprinting.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'lang': 'en_US'})
        cls.doc_service = cls.env['sn.label.doc.print']
        cls.pda_service = cls.env['sn.label.pda.service']
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.env.company.partner_id.ref = 'Z01'

        cls.line_side_loc = cls.env['stock.location'].create({
            'name': 'DocLabel Test LineSide',
            'usage': 'internal',
            'location_id': cls.warehouse.view_location_id.id,
            'company_id': cls.env.company.id,
        })
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'DocLabel Test Workshop',
            'code': 'WS-DL-01',
            'component_location_id': cls.line_side_loc.id,
            'company_id': cls.env.company.id,
        })
        cls.prod_line = cls.env['sn.mrp.production.line'].create({
            'name': 'DocLabel Line A',
            'code': 'DL-LA',
            'workshop_id': cls.workshop.id,
        })

        # 准备一条已确认的通用工艺路线并绑定图号，满足建制令单约束
        op_in = cls.env['sn.wsd.operation'].create({
            'name': 'DOCLBL-OP-IN', 'code': 'DOCLBL_IN_T',
        })
        op_out = cls.env['sn.wsd.operation'].create({
            'name': 'DOCLBL-OP-OUT', 'code': 'DOCLBL_OUT_T',
        })
        cls.route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'DOCLBL-RT',
            'code': 'DOCLBL_RT_T',
            'x_workshop_id': cls.workshop.id,
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': op_in.id, 'sequence': 10}),
                (0, 0, {'operation_id': op_out.id, 'sequence': 20}),
            ],
            'x_daily_input_operation_id': op_in.id,
            'x_daily_output_operation_id': op_out.id,
            'x_workorder_input_operation_id': op_in.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.route.id,
            'x_drawing_no': 'FG-DOCLBL-T001',
        })

        cls.product = cls.env['product.product'].create({
            'name': 'DocLabel Finished Backlight',
            'default_code': 'FG-DOCLBL-T001',
            'x_board_side': 'single',
            'is_storable': True,
            'tracking': 'lot',
        })

    def _create_mes_order(self, qty=10.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'location_src_id': self.warehouse.lot_stock_id.id,
            'location_dest_id': self.warehouse.lot_stock_id.id,
            'company_id': self.env.company.id,
        })
        return self.env['sn.wsd.mes.order'].create({
            'production_id': mo.id,
            'production_line_id': self.prod_line.id,
            'date_plan': fields.Date.today(),
            'planned_qty': qty,
        })

    def test_unassigned_finished_receipt_auto_generates_sn_on_open(self):
        order = self._create_mes_order(qty=12.0)
        receipt = order._mes_create_receipt(12.0, destination='finished')
        self.assertIn(receipt.state, ('confirmed', 'assigned'))
        self.assertFalse(receipt.move_line_ids)

        # 未建码待验证成品入库单出现在待办列表，lot_count=0
        rows = self.doc_service.document_label_list()
        row = next((r for r in rows if r['doc_name'] == receipt.name), None)
        self.assertIsNotNone(row)
        self.assertEqual(row['lot_count'], 0)
        self.assertFalse(row['printed_complete'])

        # 普通 PDA 用户点开单据时自动生成 5 段物料 SN 并挂到收货行（含 picking_id）
        pda_user = self.env['res.users'].create({
            'name': 'DocLabel PDA Fin Operator',
            'login': 'doc_label_fin_pda_test',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('mrp.group_mrp_user').id,
                self.env.ref('stock.group_stock_user').id,
            ])],
        })
        result = self.doc_service.with_user(pda_user).document_label_lines(
            receipt.name)
        self.assertEqual(len(result['lines']), 1)
        line = result['lines'][0]
        self.assertIn('FG-DOCLBL-T001$', line['lot_name'])
        self.assertEqual(line['qty'], 12.0)
        self.assertFalse(line['printed'])

        # 收货行必须显式挂 picking_id，且二次点开幂等不重复生码
        self.assertEqual(len(receipt.move_line_ids), 1)
        self.assertEqual(receipt.move_line_ids.picking_id, receipt)
        result_again = self.doc_service.with_user(pda_user).document_label_lines(
            receipt.name)
        self.assertEqual(len(result_again['lines']), 1)
        self.assertEqual(result_again['lines'][0]['lot_id'], line['lot_id'])

        # PDA 打印后，默认列表隐藏该单；打开 include_printed=True 可重找重打
        self.assertTrue(result['template_id'])
        self.pda_service.with_user(pda_user).print_commands(
            result['template_id'], [line['lot_id']], copies=1)

        default_names = {
            r['doc_name']
            for r in self.doc_service.with_user(pda_user).document_label_list()
        }
        self.assertNotIn(receipt.name, default_names)

        with_printed = {
            r['doc_name']: r
            for r in self.doc_service.with_user(pda_user).document_label_list(
                include_printed=True)
        }
        self.assertIn(receipt.name, with_printed)
        self.assertTrue(with_printed[receipt.name]['printed_complete'])

    def test_lineside_destination_receipt_is_excluded(self):
        order = self._create_mes_order(qty=5.0)
        receipt_type = order._mes_receipt_picking_type(self.warehouse)
        lineside_pending = self.env['stock.picking'].create({
            'picking_type_id': receipt_type.id,
            'location_id': order._mes_production_location().id,
            'location_dest_id': self.line_side_loc.id,
            'company_id': self.env.company.id,
            'x_mes_order_id': order.id,
        })
        self.env['stock.move'].create({
            'product_id': self.product.id,
            'product_uom_qty': 5.0,
            'product_uom': self.product.uom_id.id,
            'picking_id': lineside_pending.id,
            'location_id': order._mes_production_location().id,
            'location_dest_id': self.line_side_loc.id,
            'company_id': self.env.company.id,
        })
        lineside_pending.action_confirm()
        self.assertIn(lineside_pending.state, ('confirmed', 'assigned'))

        names = {
            r['doc_name']
            for r in self.doc_service.document_label_list(include_printed=True)
        }
        self.assertNotIn(lineside_pending.name, names)
