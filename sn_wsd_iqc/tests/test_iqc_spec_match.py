# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIqcSpecMatch(TransactionCase):
    """Matching of effective incoming inspection specs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Category = cls.env['product.category']
        cls.categ_root = Category.create({'name': 'IQC Match Root'})
        cls.categ_parent = Category.create({
            'name': 'IQC Match Parent',
            'parent_id': cls.categ_root.id,
        })
        cls.categ_child = Category.create({
            'name': 'IQC Match Child',
            'parent_id': cls.categ_parent.id,
        })
        cls.categ_grandchild = Category.create({
            'name': 'IQC Match Grandchild',
            'parent_id': cls.categ_child.id,
        })
        cls.categ_sibling = Category.create({
            'name': 'IQC Match Sibling',
            'parent_id': cls.categ_root.id,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'IQC Match Material',
            'default_code': 'IQC-MATCH-1',
            'is_storable': True,
            'categ_id': cls.categ_grandchild.id,
        })
        cls.sibling_product = cls.env['product.product'].create({
            'name': 'IQC Match Sibling Material',
            'default_code': 'IQC-MATCH-2',
            'is_storable': True,
            'categ_id': cls.categ_sibling.id,
        })
        cls.categ_spec = cls.env['qms.spec'].create({
            'code': 'SIP-IQC-MATCH-CATEG',
            'name': 'IQC Match Category Spec',
            'stage': 'iqc',
            'categ_id': cls.categ_parent.id,
            'sn_iqc_state': 'effective',
        })
        cls.sibling_spec = cls.env['qms.spec'].create({
            'code': 'SIP-IQC-MATCH-SIBLING',
            'name': 'IQC Match Sibling Spec',
            'stage': 'iqc',
            'categ_id': cls.categ_sibling.id,
            'sn_iqc_state': 'effective',
        })

    def test_parent_category_spec_covers_child_category_product(self):
        matched = self.env['qms.spec']._sn_iqc_match_spec(self.product)
        self.assertEqual(matched, self.categ_spec)

    def test_sibling_category_spec_does_not_cover(self):
        matched = self.env['qms.spec']._sn_iqc_match_spec(self.sibling_product)
        self.assertEqual(matched, self.sibling_spec)

    def test_product_spec_still_matches(self):
        product_spec = self.env['qms.spec'].create({
            'code': 'SIP-IQC-MATCH-PRODUCT',
            'name': 'IQC Match Product Spec',
            'stage': 'iqc',
            'product_id': self.product.id,
            'sn_iqc_state': 'effective',
        })
        matched = self.env['qms.spec']._sn_iqc_match_spec(self.product)
        self.assertEqual(matched, product_spec)
