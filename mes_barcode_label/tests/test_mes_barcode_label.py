# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import date

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesBarcodeLabel(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.customer = cls.env['res.partner'].create({
            'name': 'State Grid Metering Corp',
            'ref': 'SGMC',
            'is_company': True,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Three-Phase Smart Meter',
            'default_code': 'SM300',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Meter Assembly Route',
            'code': 'RT-LBL-TEST-01',
            'product_ids': [fields.Command.link(cls.product.id)],
        })
        cls.mo = cls.env['mrp.production'].create({
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
            'product_id': cls.product.id,
            'product_qty': 10.0,
        })
        cls.unit_1 = cls.env['mes.unit'].create({
            'sn': 'INT-UNIT-0001',
            'unit_type': 'fg',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'route_id': cls.route.id,
        })
        cls.unit_2 = cls.env['mes.unit'].create({
            'sn': 'INT-UNIT-0002',
            'unit_type': 'fg',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'route_id': cls.route.id,
        })
        cls.package = cls.env['mes.package'].create({
            'code': 'BOX-TEST-0001',
            'package_type': 'box',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'capacity': 5,
        })

        cls.operator_user = cls.env['res.users'].create({
            'name': 'MES Label Operator',
            'login': 'mes_label_operator',
            'email': 'label_op@example.com',
            'group_ids': [fields.Command.set([
                cls.env.ref('base.group_user').id,
                cls.env.ref('mes_core.mes_core_group_user').id,
            ])],
        })
        cls.manager_user = cls.env['res.users'].create({
            'name': 'MES Label Supervisor',
            'login': 'mes_label_supervisor',
            'email': 'label_mgr@example.com',
            'group_ids': [fields.Command.set([
                cls.env.ref('base.group_user').id,
                cls.env.ref('mes_core.mes_core_group_manager').id,
            ])],
        })

    def test_01_dynamic_barcode_rule_engine(self):
        """Test segment composition, base-10/base-36 sequences, period reset, check digits, and batch generation."""
        rule = self.env['mes.barcode.rule'].create({
            'name': 'PCBA SN Rule',
            'code': 'RULE-PCBA-SN',
            'scene': 'sn',
            'product_id': self.product.id,
            'partner_id': self.customer.id,
            'separator': '-',
            'reset_period': 'daily',
            'segment_ids': [
                fields.Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'SN'}),
                fields.Command.create({'sequence': 20, 'segment_type': 'partner_code'}),
                fields.Command.create({'sequence': 30, 'segment_type': 'product_code'}),
                fields.Command.create({'sequence': 40, 'segment_type': 'date', 'date_format': 'YYMMDD'}),
                fields.Command.create({'sequence': 50, 'segment_type': 'sequence', 'padding': 4, 'radix': '10'}),
                fields.Command.create({'sequence': 60, 'segment_type': 'check_digit', 'check_method': 'luhn'}),
            ],
        })
        self.assertTrue(rule.preview_code.startswith('SN-SGMC-SM300-'))

        day_1 = date(2026, 11, 27)
        batch_1 = rule.action_generate_codes(count=3, target_date=day_1)
        self.assertEqual(len(batch_1), 3)
        self.assertTrue(batch_1[0].startswith('SN-SGMC-SM300-261127-0001-'))
        self.assertTrue(batch_1[1].startswith('SN-SGMC-SM300-261127-0002-'))
        self.assertTrue(batch_1[2].startswith('SN-SGMC-SM300-261127-0003-'))
        self.assertEqual(rule.next_number, 4)
        self.assertEqual(rule.last_reset_key, '20261127')

        # Daily reset on next day restarts counter at 1
        day_2 = date(2026, 11, 28)
        batch_2 = rule.action_generate_codes(count=1, target_date=day_2)
        self.assertTrue(batch_2[0].startswith('SN-SGMC-SM300-261128-0001-'))
        self.assertEqual(rule.next_number, 2)
        self.assertEqual(rule.last_reset_key, '20261128')

        # Base-36 + ISO Year-Week + CRC8 check digit
        rule_b36 = self.env['mes.barcode.rule'].create({
            'name': 'Reel Base36 Rule',
            'code': 'RULE-REEL-B36',
            'scene': 'reel',
            'reset_period': 'none',
            'next_number': 35,
            'segment_ids': [
                fields.Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'RL'}),
                fields.Command.create({'sequence': 20, 'segment_type': 'date', 'date_format': 'YYWW'}),
                fields.Command.create({'sequence': 30, 'segment_type': 'sequence', 'padding': 3, 'radix': '36'}),
                fields.Command.create({'sequence': 40, 'segment_type': 'check_digit', 'check_method': 'crc8'}),
            ],
        })
        b36_codes = rule_b36.action_generate_codes(count=2, target_date=day_1)
        # 35 -> 00Z, 36 -> 010
        self.assertIn('00Z', b36_codes[0])
        self.assertIn('010', b36_codes[1])
        # Prefix (2) + YYWW (4) + seq (3) + crc8 (2) = 11 chars
        self.assertEqual(len(b36_codes[0]), 11)

        # Mod10 and CRC16 check digits
        rule_crc16 = self.env['mes.barcode.rule'].create({
            'name': 'Box CRC16 Rule',
            'code': 'RULE-BOX-CRC16',
            'scene': 'box',
            'reset_period': 'none',
            'segment_ids': [
                fields.Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'BX'}),
                fields.Command.create({'sequence': 20, 'segment_type': 'sequence', 'padding': 4, 'radix': '10'}),
                fields.Command.create({'sequence': 30, 'segment_type': 'check_digit', 'check_method': 'crc16'}),
            ],
        })
        crc_code = rule_crc16.action_generate_codes(count=1)[0]
        self.assertTrue(crc_code.startswith('BX0001'))
        self.assertEqual(len(crc_code), 10)  # BX + 0001 + 4 hex chars

    def test_02_external_sn_pool_lifecycle_and_low_watermark(self):
        """Test external SN pool import, global uniqueness, allocation, binding, voiding, and low-watermark alert."""
        pool = self.env['mes.sn.pool'].create({
            'name': 'SGMC Nameplate Pool 2026',
            'code': 'POOL-SGMC-01',
            'pool_type': 'nameplate',
            'partner_id': self.customer.id,
            'product_id': self.product.id,
            'low_watermark': 2,
            'import_text': 'NP-2026-0001\nNP-2026-0002, NP-2026-0003\nNP-2026-0004',
        })
        imported = pool.action_import_lines()
        self.assertEqual(len(imported), 4)
        self.assertEqual(pool.total_count, 4)
        self.assertEqual(pool.available_count, 4)
        self.assertFalse(pool.is_low_watermark)

        # Duplicate import in same or another pool must be blocked
        with self.assertRaises(ValidationError):
            pool.action_import_lines(['NP-2026-0001'])

        other_pool = self.env['mes.sn.pool'].create({
            'name': 'Other Pool',
            'code': 'POOL-OTHER-01',
            'pool_type': 'nameplate',
        })
        with self.assertRaises(ValidationError):
            other_pool.action_import_lines(['NP-2026-0002'])

        # Allocate and directly bind to unit_1 -> syncs unit_1.external_sn
        alloc_1 = pool.action_allocate(count=1, unit=self.unit_1)
        self.assertEqual(alloc_1.sn, 'NP-2026-0001')
        self.assertEqual(alloc_1.state, 'bound')
        self.assertEqual(alloc_1.unit_id, self.unit_1)
        self.assertEqual(self.unit_1.external_sn, 'NP-2026-0001')
        self.assertEqual(pool.available_count, 3)
        self.assertEqual(pool.bound_count, 1)

        # Re-binding an already bound pool line must fail
        with self.assertRaises(UserError):
            alloc_1.action_bind_unit(self.unit_2)

        # Allocate 1 without binding, then bind to package -> triggers low_watermark (available=2 <= 2)
        msg_count_before = len(pool.message_ids)
        alloc_2 = pool.action_allocate(count=1, mo=self.mo)
        self.assertEqual(alloc_2.sn, 'NP-2026-0002')
        self.assertEqual(alloc_2.state, 'assigned')
        self.assertEqual(pool.available_count, 2)
        self.assertTrue(pool.is_low_watermark)
        self.assertGreater(len(pool.message_ids), msg_count_before)

        # Release and re-allocate works cleanly
        alloc_2.action_release()
        self.assertEqual(alloc_2.state, 'available')
        self.assertEqual(pool.available_count, 3)

        alloc_pkg = pool.action_allocate(count=1, package=self.package)
        self.assertEqual(alloc_pkg.state, 'bound')
        self.assertEqual(alloc_pkg.package_id, self.package)

        # Voiding a bound SN is forbidden; voiding an available SN succeeds
        with self.assertRaises(UserError):
            alloc_pkg.action_void(reason='Should fail')

        remaining = pool.line_ids.filtered(lambda l: l.state == 'available')[:1]
        remaining.action_void(reason='Damaged pre-printed nameplate')
        self.assertEqual(remaining.state, 'void')
        self.assertEqual(pool.void_count, 1)

        # Range generation into another pool
        generated = other_pool.action_generate_range('EXT', 1, 3, padding=4)
        self.assertEqual(generated.mapped('sn'), ['EXT0001', 'EXT0002', 'EXT0003'])

    def test_03_dual_engine_template_matching_and_rendering(self):
        """Test priority template matching (partner+product > partner > product > default), ZPL and QWeb rendering."""
        Template = self.env['mes.label.template']
        tmpl_default = Template.create({
            'name': 'Global Default SN ZPL',
            'code': 'TMPL-SN-DEF',
            'scene': 'sn',
            'engine': 'zpl',
            'is_default': True,
            'zpl_body': '^XA^FDDEF:{{ barcode }}:{{ product_code }}^XZ',
        })
        tmpl_product = Template.create({
            'name': 'Product SN ZPL',
            'code': 'TMPL-SN-PROD',
            'scene': 'sn',
            'engine': 'zpl',
            'product_id': self.product.id,
            'zpl_body': '^XA^FDPROD:{{ sn }}:{{ mo_name }}^XZ',
        })
        tmpl_partner = Template.create({
            'name': 'Customer SN ZPL',
            'code': 'TMPL-SN-CUST',
            'scene': 'sn',
            'engine': 'zpl',
            'partner_id': self.customer.id,
            'zpl_body': '^XA^FDCUST:{{ partner_ref }}:{{ barcode }}^XZ',
        })
        tmpl_both = Template.create({
            'name': 'Customer+Product SN ZPL',
            'code': 'TMPL-SN-BOTH',
            'scene': 'sn',
            'engine': 'zpl',
            'partner_id': self.customer.id,
            'product_id': self.product.id,
            'zpl_body': '^XA^FDBOTH:{{ partner_ref }}-{{ product_code }}-{{ sn }}^XZ',
        })

        self.assertEqual(
            Template.find_matching_template('sn', partner=self.customer, product=self.product),
            tmpl_both,
        )
        self.assertEqual(
            Template.find_matching_template('sn', partner=self.customer),
            tmpl_partner,
        )
        self.assertEqual(
            Template.find_matching_template('sn', product=self.product),
            tmpl_product,
        )
        self.assertEqual(
            Template.find_matching_template('sn'),
            tmpl_default,
        )

        zpl = tmpl_both.render_zpl(unit=self.unit_1)
        self.assertEqual(zpl, '^XA^FDBOTH:SGMC-SM300-INT-UNIT-0001^XZ')

        # QWeb dual-engine template & report rendering
        tmpl_qweb = Template.create({
            'name': 'Box QWeb Traveler Label',
            'code': 'TMPL-BOX-QWEB',
            'scene': 'box',
            'engine': 'qweb',
            'is_default': True,
            'qweb_header_title': 'Smart Meter Carton Label',
        })
        res = self.package.action_print_package_label(template=tmpl_qweb)
        self.assertEqual(res['engine'], 'qweb')
        self.assertEqual(res['print_seq'], 1)
        self.assertTrue(res['report_action'])

        log = self.env['mes.label.print.log'].browse(res['log_id'])
        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'mes_barcode_label.report_mes_label', [log.id]
        )
        html_str = html.decode('utf-8')
        self.assertIn('Smart Meter Carton Label', html_str)
        self.assertIn('BOX-TEST-0001', html_str)

    def test_04_anti_reprint_and_controlled_approval_loop(self):
        """Test first print auto-logging, duplicate hard block, reprint approval rights, and audit trail."""
        tmpl = self.env['mes.label.template'].create({
            'name': 'Nameplate ZPL',
            'code': 'TMPL-NP-ZPL',
            'scene': 'nameplate',
            'engine': 'zpl',
            'is_default': True,
            'enforce_unique_print': True,
            'zpl_body': '^XA^FO20,20^FD{{ barcode }}^FS^FO20,60^FD{{ product_code }}^FS^XZ',
        })
        self.unit_1.write({'external_sn': 'NP-LOCK-9001'})

        # 1. Operator performs initial print -> succeeds with print_seq=1
        self.env.invalidate_all()
        first_res = self.unit_1.with_user(self.operator_user).action_print_unit_label(
            template=tmpl,
            scene='nameplate',
        )
        self.assertEqual(first_res['print_seq'], 1)
        self.assertFalse(first_res['is_reprint'])
        self.assertIn('NP-LOCK-9001', first_res['zpl_output'])
        self.assertIn('SM300', first_res['zpl_output'])
        self.assertEqual(self.unit_1.label_print_count, 1)

        # 2. Second print attempt without approval -> HARD BLOCKED
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            self.unit_1.with_user(self.operator_user).action_print_unit_label(
                template=tmpl,
                scene='nameplate',
            )

        # 3. Reprint request without reason -> blocked
        PrintLog = self.env['mes.label.print.log']
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            PrintLog.with_user(self.operator_user).action_request_reprint(
                template=tmpl,
                barcode_val='NP-LOCK-9001',
                reprint_reason=False,
                unit=self.unit_1,
            )

        # 4. Operator submits valid reprint request -> pending_approval
        reprint_req = PrintLog.with_user(self.operator_user).action_request_reprint(
            template=tmpl,
            barcode_val='NP-LOCK-9001',
            reprint_reason='damaged',
            reprint_note='Label scratched during housing assembly',
            unit=self.unit_1,
        )
        self.assertEqual(reprint_req.state, 'pending_approval')
        self.assertTrue(reprint_req.is_reprint)

        # Executing reprint before approval -> blocked
        with self.assertRaises(UserError):
            reprint_req.with_user(self.operator_user).action_execute_reprint()

        # Operator (non-manager) cannot self-approve -> AccessError
        with self.assertRaises(AccessError):
            reprint_req.with_user(self.operator_user).action_approve()

        # 5. Supervisor approves -> state becomes approved
        self.env.invalidate_all()
        reprint_req.with_user(self.manager_user).action_approve()
        self.assertEqual(reprint_req.state, 'approved')
        self.assertEqual(reprint_req.approved_by, self.manager_user)
        self.assertTrue(reprint_req.approved_at)

        # 6. Operator executes controlled reprint using approved request -> succeeds with print_seq=2
        self.env.invalidate_all()
        reprint_res = tmpl.with_user(self.operator_user).action_print_label(
            barcode_val='NP-LOCK-9001',
            unit=self.unit_1,
            approval_log=reprint_req,
        )
        self.assertEqual(reprint_res['print_seq'], 2)
        self.assertTrue(reprint_res['is_reprint'])
        self.assertEqual(reprint_res['approved_by'], self.manager_user.id)
        self.assertEqual(reprint_res['reprint_reason'], 'damaged')
        self.assertEqual(reprint_req.state, 'printed')
        self.assertEqual(reprint_req.printed_by, self.operator_user)
        self.assertEqual(self.unit_1.label_print_count, 2)

        # 7. Re-executing the same already-printed approval log -> blocked
        with self.assertRaises(UserError):
            reprint_req.with_user(self.operator_user).action_execute_reprint()

        # 8. Rejection flow
        rej_req = PrintLog.with_user(self.operator_user).action_request_reprint(
            template=tmpl,
            barcode_val='NP-LOCK-9001',
            reprint_reason='other',
            unit=self.unit_1,
        )
        self.env.invalidate_all()
        rej_req.with_user(self.manager_user).action_reject(note='Unjustified duplicate print')
        self.assertEqual(rej_req.state, 'rejected')
        with self.assertRaises(UserError):
            rej_req.with_user(self.operator_user).action_execute_reprint()

    def test_05_lot_unit_traveler_label_default_and_fallback(self):
        """Lot units default to 'traveler' scene on action_print_unit_label and fall back to 'sn' if absent."""
        self.env['mes.label.template'].search([('scene', 'in', ('sn', 'traveler'))]).write({'active': False})
        lot_unit = self.env['mes.unit'].create({
            'sn': 'LOT-LBL-0001',
            'unit_type': 'lot',
            'qty': 50.0,
            'mo_id': self.mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
        })
        sn_tmpl = self.env['mes.label.template'].create({
            'name': 'Fallback SN ZPL',
            'code': 'TMPL-SN-FALLBACK',
            'scene': 'sn',
            'engine': 'zpl',
            'is_default': True,
            'zpl_body': '^XA^FD{{ barcode }}^FS^XZ',
        })
        # No traveler template yet -> falls back to sn_tmpl
        res_fallback = lot_unit.action_print_unit_label()
        self.assertEqual(self.env['mes.label.print.log'].browse(res_fallback['log_id']).template_id, sn_tmpl)

        # With traveler template -> prioritizes traveler scene and renders qty
        trav_tmpl = self.env['mes.label.template'].create({
            'name': 'Traveler Card ZPL',
            'code': 'TMPL-TRAV-01',
            'scene': 'traveler',
            'engine': 'zpl',
            'is_default': True,
            'zpl_body': '^XA^FD{{ barcode }} QTY:{{ qty }}^FS^XZ',
        })
        res_trav = lot_unit.action_print_unit_label()
        self.assertEqual(self.env['mes.label.print.log'].browse(res_trav['log_id']).template_id, trav_tmpl)
        self.assertIn('QTY:50', res_trav['zpl_output'])

    def test_06_sn_label_bridge_optional_fallback(self):
        """The sn_wsd_label bridge is optional: without it (or without a bridging
        code) the built-in ZPL engine keeps rendering."""
        if 'sn.label.template' in self.env:
            self.skipTest('sn_wsd_label installed: bridge fallback path not reachable')
        tmpl = self.env['mes.label.template'].create({
            'name': 'Bridged SN ZPL',
            'code': 'TMPL-SN-BRIDGE',
            'scene': 'sn',
            'engine': 'zpl',
            'is_default': True,
            'sn_label_template_code': 'SOME-WSD-TEMPLATE',
            'zpl_body': '^XA^FDBRIDGE-FALLBACK:{{ sn }}^XZ',
        })
        # Bridging code set but sn_wsd_label absent -> original engine, no error
        zpl = tmpl.render_zpl(unit=self.unit_1)
        self.assertEqual(zpl, '^XA^FDBRIDGE-FALLBACK:INT-UNIT-0001^XZ')
        # No bridging code at all -> original engine as well
        tmpl.sn_label_template_code = False
        self.assertEqual(tmpl.render_zpl(unit=self.unit_1), zpl)
        # And the printing flow logs the original ZPL output
        res = self.unit_1.action_print_unit_label()
        self.assertEqual(res['engine'], 'zpl')
        self.assertIn('BRIDGE-FALLBACK', res['zpl_output'])
