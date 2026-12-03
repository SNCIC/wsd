from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from .common import MesOrderCommon


@tagged('post_install', '-at_install')
class TestProductClassification(TransactionCase):
    """The classification rule guards template creation while keeping
    programmatic product.product creation valid."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.category = cls.env.ref('product.product_category_goods')

    def test_template_classification_and_variant_defaults(self):
        Template = self.env['product.template']
        Product = self.env['product.product']
        with self.subTest('template requires category'):
            with self.assertRaises(ValidationError):
                Template.create({
                    'name': 'Unclassified Product',
                    'default_code': 'ZZ-NO-CATEGORY',
                })
        with self.subTest('template requires material code'):
            with self.assertRaises(ValidationError):
                Template.create({
                    'name': 'Uncoded Product',
                    'categ_id': self.category.id,
                })
        with self.subTest('template with category and code accepted'):
            template = Template.create({
                'name': 'Classified Product',
                'default_code': 'ZZ-CLASSIFIED',
                'categ_id': self.category.id,
            })
            self.assertEqual(
                template.product_variant_id.default_code, 'ZZ-CLASSIFIED')
        with self.subTest('variant carries material code'):
            product = Product.create({
                'name': 'Variant With Code',
                'default_code': 'ZZ-VARIANT-001',
                'categ_id': self.category.id,
                'is_storable': True,
            })
            self.assertEqual(product.default_code, 'ZZ-VARIANT-001')
            self.assertEqual(
                product.product_tmpl_id.default_code, 'ZZ-VARIANT-001')
            self.assertEqual(product.categ_id, self.category)
        with self.subTest('variant without code keeps native defaults'):
            product = Product.create({
                'name': 'Variant Without Code',
                'is_storable': True,
            })
            self.assertFalse(product.default_code)


@tagged('post_install', '-at_install')
class TestSubstituteRule(MesOrderCommon):
    """替代料规则主数据：全局默认/限定制令单、约束与权限。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Product = cls.env['product.product']
        cls.product_a = Product.create({
            'name': 'A-SUB', 'default_code': 'A-SUB',
            'uom_id': cls.uom_unit.id, 'is_storable': True,
        })
        cls.product_a1 = Product.create({
            'name': 'A1-SUB', 'default_code': 'A1-SUB',
            'uom_id': cls.uom_unit.id, 'is_storable': True,
        })
        cls.product_b = Product.create({
            'name': 'B-SUB', 'default_code': 'B-SUB',
            'uom_id': cls.uom_unit.id, 'is_storable': True,
        })
        cls.rule_vals = {
            'original_product_id': cls.product_a.id,
            'substitute_product_id': cls.product_a1.id,
        }
        cls.mrp_user = cls.env['res.users'].create({
            'name': 'Substitute Rule User',
            'login': 'substitute_rule_user',
            'email': 'substitute_rule_user@example.com',
            'group_ids': [(6, 0, [cls.env.ref('mrp.group_mrp_user').id])],
        })

    def test_substitute_rule_scopes_and_constraints(self):
        Rule = self.env['sn.wsd.substitute.rule']
        mo = self._make_bom_mo(qty=10, component=self.product_a)
        order = self._make_order(mo, 10)

        with self.subTest('self substitution rejected'):
            with self.assertRaises(ValidationError):
                Rule.create({
                    'original_product_id': self.product_a.id,
                    'substitute_product_id': self.product_a.id,
                })
        with self.subTest('order scope requires orders'):
            with self.assertRaises(ValidationError):
                Rule.create(dict(self.rule_vals, scope='orders'))
        with self.subTest('order-scoped and global coexist'):
            scoped = Rule.create(dict(
                self.rule_vals, scope='orders',
                mes_order_ids=[(6, 0, [order.id])]))
            self.assertEqual(scoped.mes_order_count, 1)
            global_rule = Rule.create(dict(self.rule_vals))
            self.assertEqual(global_rule.scope, 'all')
            self.assertEqual(
                global_rule.name, '%s → %s' % (
                    self.product_a.display_name,
                    self.product_a1.display_name))
        with self.subTest('duplicate global rejected'):
            with self.assertRaises(IntegrityError):
                with self.cr.savepoint():
                    Rule.create(dict(self.rule_vals, note='duplicate'))

    def test_mrp_user_readonly(self):
        Rule = self.env['sn.wsd.substitute.rule']
        rules = Rule.create(dict(self.rule_vals))
        rules.flush_model()
        self.assertTrue(rules.with_user(self.mrp_user).read(['id']))
        with self.assertRaises(AccessError):
            Rule.with_user(self.mrp_user).create(
                dict(self.rule_vals, substitute_product_id=self.product_b.id))
