# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'mes_core')
class TestMesEsop(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.attr = cls.env['product.attribute'].create({'name': 'ESOP Color'})
        cls.val_red = cls.env['product.attribute.value'].create({
            'name': 'Red',
            'attribute_id': cls.attr.id,
        })
        cls.val_blue = cls.env['product.attribute.value'].create({
            'name': 'Blue',
            'attribute_id': cls.attr.id,
        })
        cls.product_tmpl = cls.env['product.template'].create({
            'name': 'ESOP Test Board',
            'type': 'consu',
            'is_storable': True,
            'attribute_line_ids': [(0, 0, {
                'attribute_id': cls.attr.id,
                'value_ids': [(6, 0, [cls.val_red.id, cls.val_blue.id])],
            })],
        })
        cls.variant_red = cls.product_tmpl.product_variant_ids[0]
        cls.variant_blue = cls.product_tmpl.product_variant_ids[1]

        cls.op_smt = cls.env['mes.operation.template'].create({
            'code': 'ESOP-SMT-01',
            'name': 'SMT Placement',
            'category': 'smt',
            'node_type': 'normal',
            'note': 'Wear ESD wrist strap before operating SMT line.',
        })
        cls.op_empty = cls.env['mes.operation.template'].create({
            'code': 'ESOP-EMPTY-01',
            'name': 'Empty Op',
            'category': 'general',
            'node_type': 'normal',
            'note': False,
        })

    def test_01_esop_resolution_priority(self):
        esop_model = self.env['mes.esop']

        # 4. No ESOP and no general note -> source='none'
        res_none = esop_model.resolve_esop(self.variant_red, operation_template=self.op_empty)
        self.assertEqual(res_none['source'], 'none')

        # 3. No ESOP, has general note -> source='operation_general'
        res_gen = esop_model.resolve_esop(self.variant_red, operation_template=self.op_smt)
        self.assertEqual(res_gen['source'], 'operation_general')
        self.assertIn('ESD wrist strap', res_gen['general_note'])

        # 2. Template-level active ESOP -> source='product_template_esop'
        tmpl_esop = esop_model.create({
            'name': 'Board SMT Template SOP',
            'code': 'SOP-T-01',
            'product_tmpl_id': self.product_tmpl.id,
            'operation_template_id': self.op_smt.id,
            'doc_type': 'html',
            'instruction_html': '<p>Template-level SMT instructions</p>',
        })
        tmpl_esop.action_activate()
        res_tmpl = esop_model.resolve_esop(self.variant_red, operation_template=self.op_smt)
        self.assertEqual(res_tmpl['source'], 'product_template_esop')
        self.assertEqual(res_tmpl['esop_id'], tmpl_esop.id)

        # 1. Variant-specific active ESOP overrides template ESOP for variant_red only
        var_esop = esop_model.create({
            'name': 'Red Variant SMT SOP',
            'code': 'SOP-V-01',
            'product_tmpl_id': self.product_tmpl.id,
            'product_id': self.variant_red.id,
            'operation_template_id': self.op_smt.id,
            'doc_type': 'file',
            'file_name': 'red_smt.pdf',
            'file_data': base64.b64encode(b'%PDF-1.4 red').decode(),
        })
        var_esop.action_activate()
        res_var = esop_model.resolve_esop(self.variant_red, operation_template=self.op_smt)
        self.assertEqual(res_var['source'], 'product_variant_esop')
        self.assertEqual(res_var['esop_id'], var_esop.id)
        self.assertTrue(res_var['file_url'])

        # variant_blue still resolves template-level ESOP
        res_blue = esop_model.resolve_esop(self.variant_blue, operation_template=self.op_smt)
        self.assertEqual(res_blue['source'], 'product_template_esop')
        self.assertEqual(res_blue['esop_id'], tmpl_esop.id)

    def test_02_esop_lifecycle_lock_and_versioning(self):
        esop_model = self.env['mes.esop']

        # Empty content cannot be activated
        empty_esop = esop_model.create({
            'name': 'Empty ESOP',
            'product_tmpl_id': self.product_tmpl.id,
            'operation_template_id': self.op_empty.id,
            'doc_type': 'file',
        })
        with self.assertRaises(UserError):
            empty_esop.action_activate()

        # Invalid URL scheme rejected
        with self.assertRaises(ValidationError):
            empty_esop.write({'doc_type': 'url', 'external_url': 'javascript:alert(1)'})

        # Valid URL & activate v1.0
        empty_esop.write({'doc_type': 'url', 'external_url': 'https://dms.example.com/esop/v1'})
        empty_esop.action_activate()
        self.assertEqual(empty_esop.state, 'active')
        self.assertTrue(empty_esop.effective_date)

        # Active ESOP core content is locked
        with self.assertRaises(UserError):
            empty_esop.write({'external_url': 'https://dms.example.com/esop/hacked'})

        # New version creates draft v2.0 with source_esop_id
        action = empty_esop.action_new_version()
        esop_v2 = esop_model.browse(action['res_id'])
        self.assertEqual(esop_v2.state, 'draft')
        self.assertEqual(esop_v2.version, '2.0')
        self.assertEqual(esop_v2.source_esop_id, empty_esop)

        # Activating v2.0 automatically obsoletes v1.0
        esop_v2.write({'external_url': 'https://dms.example.com/esop/v2'})
        esop_v2.action_activate()
        self.assertEqual(esop_v2.state, 'active')
        self.assertEqual(empty_esop.state, 'obsolete')
