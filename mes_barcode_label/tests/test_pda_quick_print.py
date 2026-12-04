# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPdaQuickPrint(TransactionCase):
    """Backend contract of the redesigned PDA Bluetooth Material Barcode Print:

    - ``action_pda_print_label`` accepts qty / copies, renders ``{{ qty }}``
      into the template context, repeats the raw command per copy and logs
      both values on ``mes.label.print.log``;
    - the lightweight PDA RPC helpers (MO list, material/lot search, recent
      prints, template auto-match) feed the OWL client action;
    - the one-click 打印标签 buttons on mrp.production / mes.work.report /
      stock.picking open the PDA screen pre-filled.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['mes.label.template'].search([('active', '=', True)]).write({'active': False})
        cls.company = cls.env.company
        cls.product = cls.env['product.product'].create({
            'name': 'Reel Sensor RC-350',
            'default_code': 'SENS-RC350',
            'material_specification': 'RC-350 0402',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.lot = cls.env['stock.lot'].create({
            'name': 'LOT-PDA-20261204-001',
            'product_id': cls.product.id,
            'company_id': cls.company.id,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'PDA Quick Print Route',
            'code': 'RT-PDA-TEST-01',
            'product_ids': [fields.Command.link(cls.product.id)],
        })
        cls.pda_node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'OP-PDA',
            'name': 'PDA Print Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        cls.route.action_activate()
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 1000.0,
            'mes_route_id': cls.route.id,
        })
        cls.mo.action_confirm()

        cls.workcenter = cls.env['mrp.workcenter'].create({
            'name': 'PDA Print Station',
            'wc_type': 'station',
            'station_code': 'PDA-ST-01',
        })

        cls.traveller_tmpl = cls.env['mes.label.template'].create({
            'name': 'PDA Traveler CPCL',
            'code': 'TMPL-PDA-TRAV-CPCL',
            'scene': 'traveler',
            'engine': 'cpcl',
            'is_default': True,
            'enforce_unique_print': False,
            'zpl_body': (
                '! 0 200 200 240 1\n'
                'TEXT 4 0 30 30 {{ barcode }}\n'
                'TEXT 4 0 30 70 {{ product_code }} {{ material_specification }}\n'
                'TEXT 4 0 30 110 QTY {{ qty }}\n'
                'PRINT'
            ),
        })
        cls.lot_tmpl = cls.env['mes.label.template'].create({
            'name': 'PDA Lot TSPL',
            'code': 'TMPL-PDA-LOT-TSPL',
            'scene': 'lot',
            'engine': 'tspl',
            'is_default': True,
            'enforce_unique_print': False,
            'zpl_body': 'SIZE 50 mm,30 mm\nCLS\nTEXT 30,30,"2",{{ barcode }}\nTEXT 30,70,"2",{{ qty }}\nPRINT 1',
        })

    # ------------------------------------------------------------------
    # qty / copies rendering & logging
    # ------------------------------------------------------------------
    def test_qty_rendered_into_template_context_and_logged(self):
        res = self.env['mes.label.template'].action_pda_print_label(
            scene='traveler',
            barcode_val=self.lot.name,
            lot_id=self.lot.id,
            qty=350,
            copies=1,
        )
        self.assertEqual(res['engine'], 'cpcl')
        # 改打数量：1000 改 350 必须真正渲染到标签指令里
        self.assertIn('QTY 350', res['raw_command'])
        self.assertIn('SENS-RC350', res['raw_command'])
        self.assertIn('RC-350 0402', res['raw_command'])
        log = self.env['mes.label.print.log'].browse(res['log_id'])
        self.assertEqual(log.qty, 350.0)
        self.assertEqual(log.copies, 1)

    def test_qty_float_formatting_without_trailing_zero(self):
        res = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=self.lot.name,
            lot_id=self.lot.id,
            qty=12.5,
        )
        self.assertIn('12.5', res['raw_command'])
        log = self.env['mes.label.print.log'].browse(res['log_id'])
        self.assertEqual(log.qty, 12.5)
        res_int = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=self.lot.name + '-F',
            lot_id=self.lot.id,
            qty=100.0,
        )
        # 100.0 renders as "100" on the label, never "100.0"
        self.assertIn('"2",100', res_int['raw_command'])
        self.assertNotIn('100.0', res_int['raw_command'])

    def test_copies_repeats_raw_command(self):
        body = self.env['mes.label.template'].action_pda_print_label(
            scene='traveler',
            barcode_val=self.lot.name + '-C3',
            lot_id=self.lot.id,
            qty=10,
            copies=3,
        )
        # the whole CPCL body (one label per PRINT) is repeated 3 times
        self.assertEqual(body['raw_command'].count('PRINT'), 3)
        self.assertEqual(body['raw_command'].count('QTY 10'), 3)
        log = self.env['mes.label.print.log'].browse(body['log_id'])
        self.assertEqual(log.copies, 3)
        self.assertEqual(log.qty, 10.0)

    def test_invalid_copies_rejected(self):
        with self.assertRaises(UserError):
            self.env['mes.label.template'].action_pda_print_label(
                scene='traveler',
                barcode_val=self.lot.name + '-X',
                qty=1,
                copies=0,
            )

    def test_explicit_template_id_and_engine(self):
        res = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=self.lot.name,
            lot_id=self.lot.id,
            qty=7,
            template_id=self.lot_tmpl.id,
        )
        self.assertEqual(res['template_id'], self.lot_tmpl.id)
        self.assertEqual(res['engine'], 'tspl')
        # engine filter also drives the auto-match
        res_engine = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=self.lot.name + '-E',
            lot_id=self.lot.id,
            qty=7,
            engine='tspl',
        )
        self.assertEqual(res_engine['engine'], 'tspl')

    # ------------------------------------------------------------------
    # Template auto-match priority (product-specific > scene default > engine)
    # ------------------------------------------------------------------
    def test_pda_list_templates_priority(self):
        Template = self.env['mes.label.template']
        product_tspl = Template.create({
            'name': 'Product Specific TSPL',
            'code': 'TMPL-PDA-PROD-TSPL',
            'scene': 'traveler',
            'engine': 'tspl',
            'product_id': self.product.id,
            'zpl_body': 'TEXT 10,10,"2",{{ barcode }}\nPRINT 1',
        })
        # product-specific wins over the scene default even with a
        # lower-preference engine (tspl vs the default cpcl)
        result = Template.action_pda_list_templates('traveler', product_id=self.product.id)
        self.assertEqual(result['matched']['id'], product_tspl.id)
        self.assertTrue(result['matched']['is_product_specific'])
        # without product: the scene default
        result_no_product = Template.action_pda_list_templates('traveler')
        self.assertEqual(result_no_product['matched']['id'], self.traveller_tmpl.id)
        # explicit engine filter restricts the candidates
        result_cpcl = Template.action_pda_list_templates('traveler', engine='cpcl')
        self.assertEqual(result_cpcl['matched']['id'], self.traveller_tmpl.id)
        self.assertTrue(all(c['engine'] == 'cpcl' for c in result_cpcl['candidates']))

    def test_pda_list_templates_no_match(self):
        result = self.env['mes.label.template'].action_pda_list_templates('coc')
        self.assertFalse(result['matched'])
        self.assertEqual(result['candidates'], [])

    # ------------------------------------------------------------------
    # PDA RPC helpers
    # ------------------------------------------------------------------
    def test_action_pda_list_mos(self):
        mos = self.env['mes.label.template'].action_pda_list_mos(term='SENS-RC350')
        self.assertTrue(any(mo['id'] == self.mo.id for mo in mos))
        mo_line = next(mo for mo in mos if mo['id'] == self.mo.id)
        self.assertEqual(mo_line['product_id'], self.product.id)
        self.assertEqual(mo_line['product_code'], 'SENS-RC350')
        self.assertEqual(mo_line['material_specification'], 'RC-350 0402')
        self.assertEqual(mo_line['qty'], 1000.0)
        # exact fetch by id (document button pre-fill)
        exact = self.env['mes.label.template'].action_pda_list_mos(mo_id=self.mo.id)
        self.assertEqual(len(exact), 1)
        self.assertEqual(exact[0]['id'], self.mo.id)
        # only active MOs are listed: a draft MO stays out of the picker
        draft_mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 5.0,
            'mes_route_id': self.route.id,
        })
        all_mos = self.env['mes.label.template'].action_pda_list_mos()
        self.assertTrue(any(mo['id'] == self.mo.id for mo in all_mos))
        self.assertFalse(any(mo['id'] == draft_mo.id for mo in all_mos))
        # search by MO name narrows the list to exactly that order
        by_name = self.env['mes.label.template'].action_pda_list_mos(term=self.mo.name)
        self.assertEqual([mo['id'] for mo in by_name], [self.mo.id])

    def test_action_pda_search_material(self):
        result = self.env['mes.label.template'].action_pda_search_material('LOT-PDA-20261204-001')
        self.assertEqual(len(result['lots']), 1)
        lot_line = result['lots'][0]
        self.assertEqual(lot_line['kind'], 'lot')
        self.assertEqual(lot_line['lot_id'], self.lot.id)
        self.assertEqual(lot_line['product_id'], self.product.id)
        self.assertEqual(lot_line['product_code'], 'SENS-RC350')
        self.assertIn('lot_name', lot_line)
        self.assertIn('on_hand', lot_line)

        result_product = self.env['mes.label.template'].action_pda_search_material('SENS-RC350')
        self.assertTrue(any(line['product_id'] == self.product.id for line in result_product['products']))
        self.assertTrue(all(line['kind'] == 'product' for line in result_product['products']))

        empty = self.env['mes.label.template'].action_pda_search_material('')
        self.assertEqual(empty, {'products': [], 'lots': []})

    def test_action_pda_recent_prints(self):
        Template = self.env['mes.label.template']
        res_1 = Template.action_pda_print_label(
            scene='traveler', barcode_val='HIST-001', qty=100, copies=1,
        )
        res_2 = Template.action_pda_print_label(
            scene='traveler', barcode_val='HIST-002', qty=250, copies=2,
        )
        history = Template.action_pda_recent_prints(limit=5)
        self.assertGreaterEqual(len(history), 2)
        first = next(log for log in history if log['log_id'] == res_2['log_id'])
        second = next(log for log in history if log['log_id'] == res_1['log_id'])
        self.assertEqual(history.index(first) < history.index(second), True)
        self.assertEqual(first['qty'], 250.0)
        self.assertEqual(first['copies'], 2)
        self.assertEqual(first['template_id'], self.traveller_tmpl.id)
        limited = Template.action_pda_recent_prints(limit=1)
        self.assertEqual(len(limited), 1)

    # ------------------------------------------------------------------
    # Document 打印标签 buttons
    # ------------------------------------------------------------------
    def test_mo_button_opens_pda_screen_prefilled(self):
        action = self.mo.action_open_pda_label_print()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'mes_barcode_label.pda_print_screen')
        params = action['params']
        self.assertEqual(params['mode'], 'mo')
        self.assertEqual(params['scene'], 'traveler')
        self.assertEqual(params['mo_id'], self.mo.id)
        self.assertEqual(params['product_id'], self.product.id)
        self.assertEqual(params['product_code'], 'SENS-RC350')
        self.assertEqual(params['qty'], 1000.0)
        self.assertIn('barcode', params)

    def test_work_report_button_opens_pda_screen_prefilled(self):
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.pda_node.id,
            'workcenter_id': self.workcenter.id,
            'report_type': 'normal',
            'qty_good': 125.0,
        })
        action = report.action_open_pda_label_print()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'mes_barcode_label.pda_print_screen')
        params = action['params']
        self.assertEqual(params['mode'], 'mo')
        self.assertEqual(params['mo_id'], self.mo.id)
        self.assertEqual(params['product_id'], self.product.id)
        self.assertEqual(params['qty'], 125.0)
        self.assertEqual(params['origin'], 'work_report')

    def test_picking_button_opens_pda_screen_prefilled(self):
        picking_type = self.env['stock.picking.type'].search([
            ('code', '=', 'incoming'), ('warehouse_id', '!=', False),
        ], limit=1) or self.env['stock.picking.type'].search([('code', '=', 'incoming')], limit=1)
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': picking_type.default_location_src_id.id,
            'location_dest_id': picking_type.default_location_dest_id.id,
            'company_id': self.env.company.id,
        })
        move = self.env['stock.move'].create({
            'product_id': self.product.id,
            'product_uom_qty': 1000.0,
            'product_uom': self.product.uom_id.id,
            'picking_id': picking.id,
            'location_id': picking.location_id.id,
            'location_dest_id': picking.location_dest_id.id,
            'company_id': self.env.company.id,
        })
        picking.action_confirm()
        # partially received transfer: 500 of 1000 arrived
        move.quantity = 500.0
        picking.invalidate_recordset()
        action = picking.action_open_pda_label_print()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'mes_barcode_label.pda_print_screen')
        params = action['params']
        self.assertEqual(params['mode'], 'material')
        self.assertEqual(params['scene'], 'lot')
        self.assertEqual(params['product_id'], self.product.id)
        self.assertEqual(params['origin'], 'picking')
        # prefill qty falls back to the move quantity when no lot is carried
        self.assertEqual(params['qty'], 500.0)

        # an empty picking still opens the screen (material mode, no prefill)
        empty_picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': picking_type.default_location_src_id.id,
            'location_dest_id': picking_type.default_location_dest_id.id,
            'company_id': self.env.company.id,
        })
        empty_action = empty_picking.action_open_pda_label_print()
        self.assertEqual(empty_action['params']['mode'], 'material')
        self.assertNotIn('product_id', empty_action['params'])

    # ------------------------------------------------------------------
    # Reprint path keeps the qty / copies contract
    # ------------------------------------------------------------------
    def test_reprint_log_history_reprint_flow(self):
        """直接重打 style call: same barcode printed again (template without
        anti-reprint enforcement) gets a new log with the requested qty."""
        Template = self.env['mes.label.template']
        first = Template.action_pda_print_label(
            scene='traveler', barcode_val='REPRINT-001', qty=100, copies=1,
        )
        second = Template.action_pda_print_label(
            scene='traveler', barcode_val='REPRINT-001', qty=350, copies=2,
        )
        self.assertTrue(second['is_reprint'])
        self.assertEqual(second['print_seq'], 2)
        self.assertIn('QTY 350', second['raw_command'])
        log = self.env['mes.label.print.log'].browse(second['log_id'])
        self.assertEqual(log.qty, 350.0)
        self.assertEqual(log.copies, 2)
        self.assertFalse(first['is_reprint'])
