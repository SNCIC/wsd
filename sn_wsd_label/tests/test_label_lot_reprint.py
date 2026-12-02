from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLabelLotReprint(TransactionCase):
    """No-code lot reprint service, reprint template resolution and the
    upgraded print log (channel / print type / record snapshot)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'lang': 'en_US'})
        cls.lot_service = cls.env['sn.label.lot.print']
        cls.doc_service = cls.env['sn.label.doc.print']
        cls.pda_service = cls.env['sn.label.pda.service']
        cls.log_model = cls.env['sn.label.print.log']
        cls.template_model = cls.env['sn.label.template']
        cls.lot_model_id = cls.env['ir.model']._get_id('stock.lot')

        # 隔离既有 stock.lot 模板，确保模板解析断言稳定可复现
        cls.template_model.search([
            ('model_name', '=', 'stock.lot'),
            ('active', '=', True),
        ]).write({'active': False})

        # id 顺序刻意让补打模板最小：验证 doc 屏解析会排除补打模板
        cls.reprint_template = cls._create_lot_template('Material Reprint Label')
        cls.fallback_template = cls._create_lot_template('Material Lot Label')
        cls.pda_template = cls._create_lot_template('Material Label (PDA)')

        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.shelf_location = cls.env['stock.location'].create({
            'name': 'Reprint Line Side Test',
            'usage': 'internal',
            'location_id': cls.stock_location.id,
            'company_id': cls.env.company.id,
        })

        cls.product_a = cls.env['product.product'].create({
            'name': 'Reprint Resistor',
            'default_code': 'RP-0603-10K',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.product_b = cls.env['product.product'].create({
            'name': 'Reprint Capacitor',
            'default_code': 'RP-0805-10U',
            'is_storable': True,
            'tracking': 'lot',
        })

        cls.lot_a1 = cls.env['stock.lot'].create({
            'name': 'RP0603$S01$261128A$5000$0001',
            'product_id': cls.product_a.id,
            'company_id': cls.env.company.id,
        })
        cls.lot_a2 = cls.env['stock.lot'].create({
            'name': 'RP0603$S01$261128A$5000$0002',
            'product_id': cls.product_a.id,
            'company_id': cls.env.company.id,
        })
        cls.lot_b1 = cls.env['stock.lot'].create({
            'name': 'RP0805$S02$261125B$2000$0001',
            'product_id': cls.product_b.id,
            'company_id': cls.env.company.id,
        })

        # lot_a1 拆两个库位在手（同盘跨库位求和），lot_a2 已耗尽，lot_b1 整盘
        cls._make_quant(cls.stock_location, cls.lot_a1, 1500.0)
        cls._make_quant(cls.shelf_location, cls.lot_a1, 350.0)
        cls._make_quant(cls.stock_location, cls.lot_b1, 2000.0)

    @classmethod
    def _make_quant(cls, location, lot, qty):
        return cls.env['stock.quant'].create({
            'product_id': lot.product_id.id,
            'location_id': location.id,
            'lot_id': lot.id,
            'quantity': qty,
        })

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
    # No-code lookup: product code / SN fragment / location
    # ------------------------------------------------------------------
    def test_lines_by_product_code_sum_across_locations(self):
        result = self.lot_service.lot_label_lines('RP-0603-10K')
        self.assertEqual(result['template_id'], self.reprint_template.id)
        lines = result['lines']
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line['lot_id'], self.lot_a1.id)
        self.assertEqual(line['lot_name'], self.lot_a1.name)
        self.assertEqual(line['qty'], 1850.0)
        self.assertIn(self.stock_location.display_name, line['locations'])
        self.assertIn(self.shelf_location.display_name, line['locations'])
        self.assertEqual(line['print_count'], 0)

    def test_empty_query_lists_positive_lots_only(self):
        result = self.lot_service.lot_label_lines('')
        lot_ids = [line['lot_id'] for line in result['lines']]
        self.assertIn(self.lot_a1.id, lot_ids)
        self.assertIn(self.lot_b1.id, lot_ids)
        self.assertNotIn(self.lot_a2.id, lot_ids)

    def test_lines_by_sn_fragment(self):
        result = self.lot_service.lot_label_lines(self.lot_a2.name)
        # 命中 lot_a2，但其无在手量 → 无结果
        self.assertEqual(result['lines'], [])
        result = self.lot_service.lot_label_lines('261128A$5000$0001')
        lot_ids = [line['lot_id'] for line in result['lines']]
        self.assertEqual(lot_ids, [self.lot_a1.id])

    def test_lines_by_location_name(self):
        result = self.lot_service.lot_label_lines(
            self.shelf_location.display_name)
        lot_ids = [line['lot_id'] for line in result['lines']]
        self.assertEqual(lot_ids, [self.lot_a1.id])

    # ------------------------------------------------------------------
    # Template resolution split: reprint screen vs document screen
    # ------------------------------------------------------------------
    def test_reprint_template_resolution_and_doc_exclusion(self):
        # 补打屏点名解析补打模板（即便其 id 最小）
        template = self.lot_service._resolve_reprint_template()
        self.assertEqual(template, self.reprint_template)

        # doc 屏解析排除补打模板：无 PDA 命名时回退到普通模板而非补打模板
        self.pda_template.active = False
        self.reprint_template.active = False
        self.assertEqual(
            self.doc_service._resolve_lot_template(), self.fallback_template)
        self.reprint_template.active = True
        self.assertEqual(
            self.doc_service._resolve_lot_template(), self.fallback_template)
        self.pda_template.active = True
        self.assertEqual(
            self.doc_service._resolve_lot_template(), self.pda_template)

    def test_reprint_template_falls_back_to_doc_default(self):
        self.reprint_template.active = False
        template = self.lot_service._resolve_reprint_template()
        self.assertEqual(template, self.pda_template)

    # ------------------------------------------------------------------
    # Print log: channel, print type, record snapshot
    # ------------------------------------------------------------------
    def test_pda_print_writes_channel_and_snapshot(self):
        self.pda_service.print_commands(
            self.reprint_template.id, [self.lot_a1.id], copies=1)
        log = self.log_model.search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', '=', self.lot_a1.id),
        ], order='id desc', limit=1)
        self.assertEqual(log.channel, 'pda')
        self.assertEqual(log.print_type, 'initial')
        self.assertEqual(log.res_display_name, self.lot_a1.name)

        # 第二次打印（换通道）判定为补打，且打印次数反馈到查盘行
        self.env['sn.label.print.wizard'].create({
            'res_model': 'stock.lot',
            'res_ids': '[%s]' % self.lot_a1.id,
            'template_id': self.reprint_template.id,
            'copies': 2,
        }).action_print()
        logs = self.log_model.search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', '=', self.lot_a1.id),
        ])
        self.assertEqual(len(logs), 2)
        self.assertEqual(
            logs.filtered(lambda l: l.channel == 'pc').print_type, 'reprint')
        line = self.lot_service.lot_label_lines('RP-0603-10K')['lines'][0]
        self.assertEqual(line['print_count'], 3)

    def test_action_reprint_renders_current_data_and_logs(self):
        self.pda_service.print_commands(
            self.reprint_template.id, [self.lot_b1.id], copies=1)
        log = self.log_model.search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', '=', self.lot_b1.id),
        ], order='id desc', limit=1)

        action = log.action_reprint()
        self.assertEqual(action.get('type'), 'ir.actions.report')
        self.assertTrue(action.get('close_on_report_download'))

        logs = self.log_model.search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', '=', self.lot_b1.id),
        ])
        self.assertEqual(len(logs), 2)
        latest = logs.filtered(lambda l: l.channel == 'pc')
        self.assertEqual(latest.print_type, 'reprint')

    def test_action_reprint_requires_single_log(self):
        self.pda_service.print_commands(
            self.reprint_template.id,
            [self.lot_a1.id, self.lot_b1.id], copies=1,
        )
        logs = self.log_model.search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', 'in', [self.lot_a1.id, self.lot_b1.id]),
        ])
        with self.assertRaisesRegex(UserError, 'exactly one'):
            logs.action_reprint()

    # ------------------------------------------------------------------
    # Current-location helper bound by the reprint label face
    # ------------------------------------------------------------------
    def test_label_current_location(self):
        self.assertEqual(
            self.lot_a1.label_current_location,
            '%s, %s' % (
                self.stock_location.display_name,
                self.shelf_location.display_name),
        )
        self.assertFalse(self.lot_a2.label_current_location)

    # ------------------------------------------------------------------
    # Access & wiring
    # ------------------------------------------------------------------
    def test_access_control_on_quant_read(self):
        no_stock_user = self.env['res.users'].create({
            'name': 'Reprint No Stock User',
            'login': 'label_reprint_no_stock_test',
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(AccessError):
            self.lot_service.with_user(no_stock_user).lot_label_lines('')

    def test_regular_pda_user_can_lookup_and_print(self):
        pda_user = self.env['res.users'].create({
            'name': 'Reprint PDA Operator',
            'login': 'label_reprint_pda_operator_test',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('mrp.group_mrp_user').id,
                self.env.ref('stock.group_stock_user').id,
            ])],
        })
        result = self.lot_service.with_user(pda_user).lot_label_lines(
            'RP-0603-10K')
        self.assertEqual(len(result['lines']), 1)
        self.pda_service.with_user(pda_user).print_commands(
            result['template_id'], [self.lot_a1.id], copies=1)

    def test_recent_print_logs_and_filters(self):
        pda_user = self.env['res.users'].create({
            'name': 'Reprint PDA Log Reader',
            'login': 'label_reprint_pda_log_reader',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('mrp.group_mrp_user').id,
                self.env.ref('stock.group_stock_user').id,
            ])],
        })
        # 首次打印 lot_a1 与空盘 lot_a2，再补打一次 lot_a1
        self.pda_service.with_user(pda_user).print_commands(
            self.reprint_template.id, [self.lot_a1.id, self.lot_a2.id], copies=1)
        self.pda_service.with_user(pda_user).print_commands(
            self.reprint_template.id, [self.lot_a1.id], copies=2)

        all_res = self.lot_service.with_user(pda_user).recent_print_logs(
            'RP-0603-10K')
        self.assertEqual(len(all_res['logs']), 3)
        latest = all_res['logs'][0]
        self.assertEqual(latest['lot_id'], self.lot_a1.id)
        self.assertEqual(latest['print_type'], 'reprint')
        self.assertEqual(latest['channel'], 'pda')
        self.assertEqual(latest['copies'], 2)
        self.assertEqual(latest['current_qty'], 1850.0)

        zero_row = next(r for r in all_res['logs'] if r['lot_id'] == self.lot_a2.id)
        self.assertEqual(zero_row['current_qty'], 0.0)

        reprints = self.lot_service.with_user(pda_user).recent_print_logs(
            'RP-0603-10K', print_type='reprint')
        self.assertEqual(len(reprints['logs']), 1)
        self.assertEqual(reprints['logs'][0]['print_type'], 'reprint')

    def test_action_and_menu_xmlids(self):
        action = self.env.ref('sn_wsd_label.action_label_reprint_screen')
        self.assertEqual(action.tag, 'sn_wsd_label.label_reprint_screen')
        menu = self.env.ref('sn_wsd_label.menu_label_reprint_screen')
        self.assertTrue(menu.active)
        self.assertEqual(
            menu.parent_id, self.env.ref('sn_wsd_label.menu_label_center'))
        self.assertIn(self.env.ref('mrp.group_mrp_user'), menu.group_ids)
        workshop_menu = self.env.ref(
            'sn_wsd_label_links.menu_workshop_fn_label_reprint')
        self.assertTrue(workshop_menu.active)
        self.assertEqual(workshop_menu.action, action)

    def test_seeded_reprint_template_binds_live_values(self):
        template = self.env.ref(
            'sn_wsd_label.label_template_material_reprint', raise_if_not_found=False)
        if not template:
            self.skipTest('seed template not installed')
        paths = template.element_ids.mapped('field_path')
        self.assertIn('product_qty', paths)
        self.assertIn('label_current_location', paths)
        # 渲染取的是当前值而非进场快照
        zpl = self.env['sn.label.renderer'].render_zpl(
            template._to_layout_dict(), self.lot_a1)
        self.assertIn('1850', zpl)
