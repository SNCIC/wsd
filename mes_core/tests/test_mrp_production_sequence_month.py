# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""MO numbering follows the planned start month, not the creation date."""

from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionSequenceMonth(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'Sequence Month Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.sequence = cls.env['ir.sequence'].create({
            'name': 'Test MO yyMM sequence',
            'code': 'test.mo.yyMM',
            'prefix': 'MO/%(y)s%(month)s',
            'padding': 4,
        })
        cls.picking_type = cls.env['stock.picking.type'].create({
            'name': 'Test Manufacturing yyMM',
            'code': 'mrp_operation',
            'sequence_code': 'mrp_operation',
            'sequence_id': cls.sequence.id,
        })

    def _create_mo(self, **extra):
        return self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_uom_qty': 1.0,
            'picking_type_id': self.picking_type.id,
            'company_id': self.env.company.id,
            **extra,
        })

    def test_01_prefix_follows_planned_start(self):
        planned = fields.Datetime.now() + timedelta(days=45)
        mo = self._create_mo(date_start=planned)
        expected = 'MO/%02d%02d' % (planned.year % 100, planned.month)
        self.assertTrue(
            mo.name.startswith(expected),
            f"{mo.name} should start with {expected} (planned {planned})",
        )

    def test_02_no_planned_start_keeps_today(self):
        mo = self._create_mo()
        now = fields.Datetime.now()
        expected = 'MO/%02d%02d' % (now.year % 100, now.month)
        self.assertTrue(
            mo.name.startswith(expected),
            f"{mo.name} should start with {expected} (today)",
        )

    def test_03_explicit_name_not_overwritten(self):
        mo = self._create_mo(
            name='MO-KEEP-ME',
            date_start=fields.Datetime.now() + timedelta(days=45),
        )
        self.assertEqual(mo.name, 'MO-KEEP-ME')
