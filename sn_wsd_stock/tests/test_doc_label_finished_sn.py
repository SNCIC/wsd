from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDocLabelFinishedSn(TransactionCase):
    """PDA Document Labels integration with finished-goods completion receipts
    (native mrp.production flows):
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

        cls.product = cls.env['product.product'].create({
            'name': 'DocLabel Finished Backlight',
            'default_code': 'FG-DOCLBL-T001',
            'is_storable': True,
            'tracking': 'lot',
        })

    def _create_production(self, qty=10.0):
        return self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'picking_type_id': self.warehouse.manu_type_id.id,
            'location_src_id': self.warehouse.lot_stock_id.id,
            'location_dest_id': self.warehouse.lot_stock_id.id,
            'company_id': self.env.company.id,
        })

    def _create_receipt(self, production, qty=10.0, dest_location=None):
        """One pending completion receipt of the dedicated operation type,
        carrying the finished goods move of the production order."""
        self.warehouse._ensure_fg_receipt_type()
        picking_type = self.warehouse.picking_type_receipt_id
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': production.name,
            'location_id': picking_type.default_location_src_id.id,
            'location_dest_id': (
                dest_location or self.warehouse.lot_stock_id).id,
            'company_id': self.env.company.id,
        })
        self.env['stock.move'].create({
            'product_id': production.product_id.id,
            'product_uom_qty': qty,
            'product_uom': production.product_id.uom_id.id,
            'picking_id': picking.id,
            'location_id': picking.location_id.id,
            'location_dest_id': picking.location_dest_id.id,
            'company_id': self.env.company.id,
        })
        picking.action_confirm()
        return picking

    def test_unassigned_finished_receipt_auto_generates_sn_on_open(self):
        production = self._create_production(qty=12.0)
        receipt = self._create_receipt(production, qty=12.0)
        self.assertIn(receipt.state, ('confirmed', 'assigned'))
        # 移出虚拟生产库位的移动确认即带无码带量行（原生 bypass-reservation）
        self.assertFalse(receipt.move_line_ids.filtered(
            lambda line: line.lot_id))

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
            'group_ids': [fields.Command.set([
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
        self.assertEqual(receipt.move_line_ids.quantity, 12.0)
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
