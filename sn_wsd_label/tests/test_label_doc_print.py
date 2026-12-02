from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLabelDocPrint(TransactionCase):
    """Document-based PDA lot label print service, template resolution,
    print status tracking and menu/action wiring."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'lang': 'en_US'})
        cls.doc_service = cls.env['sn.label.doc.print']
        cls.pda_service = cls.env['sn.label.pda.service']
        cls.template_model = cls.env['sn.label.template']
        cls.lot_model_id = cls.env['ir.model']._get_id('stock.lot')

        # 隔离既有 stock.lot 模板，确保模板自动选择断言稳定可复现
        cls.template_model.search([
            ('model_name', '=', 'stock.lot'),
            ('active', '=', True),
        ]).write({'active': False})

        cls.fallback_template = cls._create_lot_template('Material Lot Label')
        cls.pda_template = cls._create_lot_template('Material Label (PDA)')

        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.picking_type = cls.warehouse.in_type_id
        cls.src_location = cls.env.ref('stock.stock_location_suppliers')
        cls.dest_location = cls.warehouse.lot_stock_id

        cls.product_a = cls.env['product.product'].create({
            'name': 'Doc Label Resistor',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.product_b = cls.env['product.product'].create({
            'name': 'Doc Label Capacitor',
            'is_storable': True,
            'tracking': 'lot',
        })

        cls.lot_a1 = cls.env['stock.lot'].create({
            'name': 'LOT-DOC-A1',
            'product_id': cls.product_a.id,
            'company_id': cls.env.company.id,
        })
        cls.lot_b1 = cls.env['stock.lot'].create({
            'name': 'LOT-DOC-B1',
            'product_id': cls.product_b.id,
            'company_id': cls.env.company.id,
        })
        cls.lot_zero = cls.env['stock.lot'].create({
            'name': 'LOT-DOC-ZERO',
            'product_id': cls.product_a.id,
            'company_id': cls.env.company.id,
        })

        cls.picking = cls.env['stock.picking'].create({
            'picking_type_id': cls.picking_type.id,
            'location_id': cls.src_location.id,
            'location_dest_id': cls.dest_location.id,
            'company_id': cls.env.company.id,
        })
        move_a = cls.env['stock.move'].create({
            'product_id': cls.product_a.id,
            'product_uom_qty': 10.0,
            'product_uom': cls.product_a.uom_id.id,
            'picking_id': cls.picking.id,
            'location_id': cls.src_location.id,
            'location_dest_id': cls.dest_location.id,
            'company_id': cls.env.company.id,
        })
        move_b = cls.env['stock.move'].create({
            'product_id': cls.product_b.id,
            'product_uom_qty': 5.0,
            'product_uom': cls.product_b.uom_id.id,
            'picking_id': cls.picking.id,
            'location_id': cls.src_location.id,
            'location_dest_id': cls.dest_location.id,
            'company_id': cls.env.company.id,
        })

        # 同一 (product_a, lot_a1) 拆两条明细，验证按 (product, lot) 聚合
        cls.env['stock.move.line'].create([
            {
                'move_id': move_a.id,
                'picking_id': cls.picking.id,
                'product_id': cls.product_a.id,
                'product_uom_id': cls.product_a.uom_id.id,
                'location_id': cls.src_location.id,
                'location_dest_id': cls.dest_location.id,
                'lot_id': cls.lot_a1.id,
                'quantity': 4.0,
                'company_id': cls.env.company.id,
            },
            {
                'move_id': move_a.id,
                'picking_id': cls.picking.id,
                'product_id': cls.product_a.id,
                'product_uom_id': cls.product_a.uom_id.id,
                'location_id': cls.src_location.id,
                'location_dest_id': cls.dest_location.id,
                'lot_id': cls.lot_a1.id,
                'quantity': 6.0,
                'company_id': cls.env.company.id,
            },
            # 数量为 0 的批次行应被忽略
            {
                'move_id': move_a.id,
                'picking_id': cls.picking.id,
                'product_id': cls.product_a.id,
                'product_uom_id': cls.product_a.uom_id.id,
                'location_id': cls.src_location.id,
                'location_dest_id': cls.dest_location.id,
                'lot_id': cls.lot_zero.id,
                'quantity': 0.0,
                'company_id': cls.env.company.id,
            },
            # 无批次的行应被忽略
            {
                'move_id': move_a.id,
                'picking_id': cls.picking.id,
                'product_id': cls.product_a.id,
                'product_uom_id': cls.product_a.uom_id.id,
                'location_id': cls.src_location.id,
                'location_dest_id': cls.dest_location.id,
                'lot_id': False,
                'quantity': 3.0,
                'company_id': cls.env.company.id,
            },
            {
                'move_id': move_b.id,
                'picking_id': cls.picking.id,
                'product_id': cls.product_b.id,
                'product_uom_id': cls.product_b.uom_id.id,
                'location_id': cls.src_location.id,
                'location_dest_id': cls.dest_location.id,
                'lot_id': cls.lot_b1.id,
                'quantity': 5.0,
                'company_id': cls.env.company.id,
            },
        ])

    @classmethod
    def _create_lot_template(cls, name):
        return cls.template_model.create({
            'name': name,
            'model_id': cls.lot_model_id,
            'sn_field': 'name',
            'element_ids': [
                Command.create({
                    'element_type': 'text',
                    'content': 'field',
                    'field_path': 'name',
                    'x': 20,
                    'y': 20,
                    'width': 300,
                    'height': 30,
                    'font_size': 26,
                }),
                Command.create({
                    'element_type': 'qrcode',
                    'content': 'field',
                    'field_path': 'name',
                    'x': 360,
                    'y': 60,
                    'width': 120,
                    'height': 120,
                }),
            ],
        })

    # ------------------------------------------------------------------
    # Aggregation & template auto-selection
    # ------------------------------------------------------------------
    def test_picking_lines_aggregation_and_template(self):
        result = self.doc_service.document_label_lines(self.picking.name)
        self.assertEqual(result['doc'], {
            'id': self.picking.id,
            'model': 'stock.picking',
            'name': self.picking.name,
        })
        self.assertEqual(result['template_id'], self.pda_template.id)
        self.assertEqual(len(result['lines']), 2)

        by_lot = {line['lot_id']: line for line in result['lines']}
        self.assertIn(self.lot_a1.id, by_lot)
        self.assertIn(self.lot_b1.id, by_lot)
        self.assertNotIn(self.lot_zero.id, by_lot)

        line_a = by_lot[self.lot_a1.id]
        self.assertEqual(line_a['lot_name'], 'LOT-DOC-A1')
        self.assertEqual(line_a['product_name'], self.product_a.display_name)
        self.assertEqual(line_a['qty'], 10.0)
        self.assertFalse(line_a['printed'])

        line_b = by_lot[self.lot_b1.id]
        self.assertEqual(line_b['lot_name'], 'LOT-DOC-B1')
        self.assertEqual(line_b['product_name'], self.product_b.display_name)
        self.assertEqual(line_b['qty'], 5.0)
        self.assertFalse(line_b['printed'])

    def test_template_fallback_and_k300_preference(self):
        self.pda_template.active = False
        result = self.doc_service.document_label_lines(self.picking.name)
        self.assertEqual(result['template_id'], self.fallback_template.id)

        k300_template = self._create_lot_template('K300 Material Sticker')
        result = self.doc_service.document_label_lines(self.picking.name)
        self.assertEqual(result['template_id'], k300_template.id)

    # ------------------------------------------------------------------
    # Printed flag flips after printing via sn.label.pda.service
    # ------------------------------------------------------------------
    def test_printed_flag_becomes_true_after_print(self):
        before = self.doc_service.document_label_lines(self.picking.name)
        self.assertTrue(all(not line['printed'] for line in before['lines']))

        self.pda_service.print_commands(
            before['template_id'], [self.lot_a1.id], copies=1)

        after = self.doc_service.document_label_lines(self.picking.name)
        by_lot = {line['lot_id']: line for line in after['lines']}
        self.assertTrue(by_lot[self.lot_a1.id]['printed'])
        self.assertFalse(by_lot[self.lot_b1.id]['printed'])

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------
    def test_unknown_document_raises_user_error(self):
        with self.assertRaisesRegex(UserError, 'was not found'):
            self.doc_service.document_label_lines('NO-SUCH-DOC-999999')

    def test_blank_document_raises_user_error(self):
        with self.assertRaisesRegex(UserError, 'enter or scan a document'):
            self.doc_service.document_label_lines('   ')

    # ------------------------------------------------------------------
    # Access check (regular PDA user vs. user without stock read access)
    # ------------------------------------------------------------------
    def test_access_control_on_picking(self):
        no_stock_user = self.env['res.users'].create({
            'name': 'Label No Stock User',
            'login': 'label_doc_no_stock_test',
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(AccessError):
            self.doc_service.with_user(no_stock_user).document_label_lines(
                self.picking.name)

    def test_regular_pda_user_can_query_printed_flag(self):
        pda_user = self.env['res.users'].create({
            'name': 'Label PDA Operator',
            'login': 'label_doc_pda_operator_test',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('mrp.group_mrp_user').id,
                self.env.ref('stock.group_stock_user').id,
            ])],
        })
        self.pda_service.with_user(pda_user).print_commands(
            self.pda_template.id, [self.lot_a1.id], copies=1)
        result = self.doc_service.with_user(pda_user).document_label_lines(
            self.picking.name)
        by_lot = {line['lot_id']: line for line in result['lines']}
        self.assertTrue(by_lot[self.lot_a1.id]['printed'])
        self.assertFalse(by_lot[self.lot_b1.id]['printed'])

    # ------------------------------------------------------------------
    # Action & menu registration
    # ------------------------------------------------------------------
    def test_action_and_menu_xmlids(self):
        action = self.env.ref('sn_wsd_label.action_label_doc_screen')
        self.assertEqual(action.tag, 'sn_wsd_label.label_doc_screen')
        menu = self.env.ref('sn_wsd_label.menu_label_doc_screen')
        self.assertEqual(
            menu.parent_id, self.env.ref('sn_wsd_label.menu_label_center'))
        self.assertIn(self.env.ref('mrp.group_mrp_user'), menu.group_ids)

    # --- 近 7 天完工入库单列表（2026-12-01 现场反馈：先看见单据再选着打） ---
    def test_document_label_list_receipts_only(self):
        receipt_type = None
        if 'sn.wsd.mes.order' in self.env:
            receipt_type = self.env['sn.wsd.mes.order'].new({}) \
                ._mes_receipt_picking_type(self.warehouse)
        if receipt_type is None:
            self.skipTest('sn_wsd_mrp not installed')
        receipt = self.env['stock.picking'].create({
            'picking_type_id': receipt_type.id,
            'location_id': self.src_location.id,
            'location_dest_id': self.dest_location.id,
            'company_id': self.env.company.id,
            'x_mes_order_id': self.picking.x_mes_order_id.id or False,
        })
        move = self.env['stock.move'].create({
            'product_id': self.product_a.id,
            'product_uom_qty': 3.0,
            'product_uom': self.product_a.uom_id.id,
            'picking_id': receipt.id,
            'location_id': self.src_location.id,
            'location_dest_id': self.dest_location.id,
            'company_id': self.env.company.id,
        })
        self.env['stock.move.line'].create({
            'move_id': move.id,
            'picking_id': receipt.id,
            'product_id': self.product_a.id,
            'product_uom_id': self.product_a.uom_id.id,
            'location_id': self.src_location.id,
            'location_dest_id': self.dest_location.id,
            'lot_id': self.lot_a1.id,
            'quantity': 3.0,
            'company_id': self.env.company.id,
        })
        rows = self.doc_service.document_label_list()
        names = [row['doc_name'] for row in rows]
        self.assertIn(receipt.name, names)
        # 非完工入库类型（普通入库单）不得出现在列表里
        self.assertNotIn(self.picking.name, names)
        row = next(r for r in rows if r['doc_name'] == receipt.name)
        self.assertEqual(row['lot_count'], 1)
        self.assertEqual(row['printed_count'], 0)
