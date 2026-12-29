# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import date

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLabelSecurity(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'Security Test Meter',
            'default_code': 'SEC-MTR-01',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Security Test Route',
            'code': 'RT-SEC-01',
            'product_ids': [fields.Command.link(cls.product.id)],
        })
        cls.mo = cls.env['mrp.production'].create({
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
            'product_id': cls.product.id,
            'product_qty': 5.0,
        })
        cls.unit = cls.env['mes.unit'].create({
            'sn': 'SEC-UNIT-0001',
            'unit_type': 'fg',
            'mo_id': cls.mo.id,
            'product_id': cls.product.id,
            'route_id': cls.route.id,
        })
        cls.operator_user = cls.env['res.users'].create({
            'name': 'MES Label Security Operator',
            'login': 'mes_label_sec_operator',
            'email': 'label_sec_op@example.com',
            'group_ids': [fields.Command.set([
                cls.env.ref('base.group_user').id,
                cls.env.ref('mes_core.mes_core_group_user').id,
            ])],
        })
        cls.manager_user = cls.env['res.users'].create({
            'name': 'MES Label Security Manager',
            'login': 'mes_label_sec_manager',
            'email': 'label_sec_mgr@example.com',
            'group_ids': [fields.Command.set([
                cls.env.ref('base.group_user').id,
                cls.env.ref('mes_core.mes_core_group_manager').id,
            ])],
        })
        cls.template = cls.env['mes.label.template'].create({
            'name': 'Security Test ZPL',
            'code': 'TMPL-SEC-ZPL',
            'scene': 'nameplate',
            'engine': 'zpl',
            'is_default': True,
            'enforce_unique_print': True,
            'zpl_body': '^XA^FO20,20^FD{{ barcode }}^FS^FO20,60^FD{{ product_code }}^FS^XZ',
        })
        cls.rule = cls.env['mes.barcode.rule'].create({
            'name': 'Security Test Rule',
            'code': 'RULE-SEC-01',
            'scene': 'sn',
            'separator': '-',
            'reset_period': 'none',
            'segment_ids': [
                fields.Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'SEC'}),
                fields.Command.create({'sequence': 20, 'segment_type': 'sequence', 'padding': 4, 'radix': '10'}),
            ],
        })

    def test_01_operator_cannot_forge_print_log_approval(self):
        """Operator must not bypass approval via direct create/write on mes.label.print.log."""
        PrintLog = self.env['mes.label.print.log']

        # Direct create with state='approved' -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            PrintLog.with_user(self.operator_user).create({
                'template_id': self.template.id,
                'barcode_val': 'FORGE-001',
                'state': 'approved',
                'is_reprint': True,
                'reprint_reason': 'damaged',
            })

        # Direct create with state='rejected' -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            PrintLog.with_user(self.operator_user).create({
                'template_id': self.template.id,
                'barcode_val': 'FORGE-002',
                'state': 'rejected',
            })

        # Direct create with approved_by set -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            PrintLog.with_user(self.operator_user).create({
                'template_id': self.template.id,
                'barcode_val': 'FORGE-003',
                'state': 'pending_approval',
                'approved_by': self.manager_user.id,
            })

        # Create via context default_state='approved' bypass attempt -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            PrintLog.with_user(self.operator_user).with_context(default_state='approved').create({
                'template_id': self.template.id,
                'barcode_val': 'FORGE-004',
                'is_reprint': True,
                'reprint_reason': 'damaged',
            })

        # Create via context default_approved_by bypass attempt -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            PrintLog.with_user(self.operator_user).with_context(
                default_approved_by=self.manager_user.id,
            ).create({
                'template_id': self.template.id,
                'barcode_val': 'FORGE-005',
                'state': 'pending_approval',
            })

        # Initial print + valid reprint request -> pending_approval
        self.env.invalidate_all()
        self.template.with_user(self.operator_user).action_print_label(
            barcode_val='SEC-BC-1001',
            unit=self.unit,
        )
        self.env.invalidate_all()
        pending_log = PrintLog.with_user(self.operator_user).action_request_reprint(
            template=self.template,
            barcode_val='SEC-BC-1001',
            reprint_reason='damaged',
            unit=self.unit,
        )

        # Direct write state='approved' -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            pending_log.with_user(self.operator_user).write({'state': 'approved'})

        # Direct write state='rejected' -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            pending_log.with_user(self.operator_user).write({'state': 'rejected'})

        # Direct write approved_by / approved_at -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            pending_log.with_user(self.operator_user).write({
                'approved_by': self.manager_user.id,
                'approved_at': fields.Datetime.now(),
            })

    def test_02_operator_barcode_rule_permissions_and_generate(self):
        """Operator is read-only on mes.barcode.rule, cannot reset sequence, but can generate codes."""
        # Operator cannot reset sequence -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            self.rule.with_user(self.operator_user).action_reset_sequence()

        # Operator cannot directly write mes.barcode.rule -> AccessError
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            self.rule.with_user(self.operator_user).write({'next_number': 1})

        # Operator CAN generate codes and advance the counter
        self.env.invalidate_all()
        codes = self.rule.with_user(self.operator_user).action_generate_codes(
            count=2,
            target_date=date(2026, 11, 27),
        )
        self.assertEqual(codes, ['SEC-0001', 'SEC-0002'])
        self.env.invalidate_all()
        self.assertEqual(self.rule.next_number, 3)

        # Manager CAN reset sequence
        self.env.invalidate_all()
        self.rule.with_user(self.manager_user).action_reset_sequence()
        self.assertEqual(self.rule.next_number, 1)

    def test_03_zpl_injection_sanitization(self):
        """ZPL control characters (^, ~, CR/LF) in variable values are stripped while normal barcode chars stay intact."""
        normal_zpl = self.template.render_zpl(
            barcode_val='SN-2026_001/A+B.C',
            values={'product_code': 'SM-300'},
        )
        self.assertEqual(normal_zpl, '^XA^FO20,20^FDSN-2026_001/A+B.C^FS^FO20,60^FDSM-300^FS^XZ')

        injected_zpl = self.template.render_zpl(
            barcode_val='OK123^FS^FO0,0^FDHACKED\r\n~DG000.GRF',
            values={'product_code': 'SM\n300^XZ~JA'},
        )
        self.assertNotIn('^FDHACKED', injected_zpl)
        self.assertNotIn('~DG', injected_zpl)
        self.assertNotIn('~JA', injected_zpl)
        self.assertNotIn('\n', injected_zpl)
        self.assertNotIn('\r', injected_zpl)
        self.assertEqual(
            injected_zpl,
            '^XA^FO20,20^FDOK123FSFO0,0FDHACKEDDG000.GRF^FS^FO20,60^FDSM300XZJA^FS^XZ',
        )

    def test_04_normal_reprint_approval_flow_still_works(self):
        """Standard request -> supervisor approve -> operator execute reprint flow works end to end."""
        PrintLog = self.env['mes.label.print.log']

        # 1. Operator initial print
        self.env.invalidate_all()
        first = self.template.with_user(self.operator_user).action_print_label(
            barcode_val='SEC-FLOW-001',
            unit=self.unit,
        )
        self.assertEqual(first['print_seq'], 1)

        # 2. Operator requests reprint
        self.env.invalidate_all()
        req = PrintLog.with_user(self.operator_user).action_request_reprint(
            template=self.template,
            barcode_val='SEC-FLOW-001',
            reprint_reason='blurry',
            reprint_note='Smudged print',
            unit=self.unit,
        )
        self.assertEqual(req.state, 'pending_approval')

        # 3. Manager approves
        self.env.invalidate_all()
        req.with_user(self.manager_user).action_approve()
        self.assertEqual(req.state, 'approved')
        self.assertEqual(req.approved_by, self.manager_user)

        # 4. Operator cannot clear approved_by even after approval
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            req.with_user(self.operator_user).write({'approved_by': False})

        # 5. Operator executes approved reprint
        self.env.invalidate_all()
        res = self.template.with_user(self.operator_user).action_print_label(
            barcode_val='SEC-FLOW-001',
            unit=self.unit,
            approval_log=req,
        )
        self.assertEqual(res['print_seq'], 2)
        self.assertTrue(res['is_reprint'])
        self.assertEqual(req.state, 'printed')
        self.assertEqual(req.approved_by, self.manager_user)
