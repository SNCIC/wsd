# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Deleting a component of a draft order must stick.

``mrp`` stores ``move_raw_ids`` as a computed field: while the order is in
draft, any dependency change (quantity, bill of materials, source location)
re-explodes the bill and recreates every missing BOM line. A component the
planner deleted therefore came back on the next write - typically the save
triggered by clicking Confirm.

mes_core remembers the deleted BOM lines (``mes_removed_bom_line_ids``) and
keeps them out of the recompute until the bill of materials changes.
"""

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMrpProductionRemovedComponents(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.finished = cls.env['product.product'].create({
            'name': 'Removed Components Finished',
            'type': 'consu',
            'is_storable': False,
        })
        cls.component_a, cls.component_b = cls.env['product.product'].create([{
            'name': 'Removed Components A',
            'type': 'consu',
            'is_storable': False,
        }, {
            'name': 'Removed Components B',
            'type': 'consu',
            'is_storable': False,
        }])
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': component.id,
                'product_qty': 1.0,
            }) for component in (cls.component_a, cls.component_b)],
        })

    def _make_mo(self):
        mo = self.env['mrp.production'].create({
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': 1.0,
        'date_start': fields.Datetime.now(),
        })
        self.assertEqual(len(mo.move_raw_ids), 2)
        return mo

    def _delete_component(self, mo, product):
        move = mo.move_raw_ids.filtered(lambda m: m.product_id == product)
        self.assertTrue(move, 'component to delete should exist on the order')
        mo.write({'move_raw_ids': [fields.Command.delete(move.id)]})
        self.assertFalse(mo.move_raw_ids.filtered(lambda m: m.product_id == product))

    def test_deleted_component_stays_deleted_on_quantity_change(self):
        """A quantity change re-explodes the bill: the deleted line stays out."""
        mo = self._make_mo()
        self._delete_component(mo, self.component_b)

        mo.write({'product_qty': 3.0})

        self.assertEqual(mo.move_raw_ids.product_id, self.component_a)
        self.assertEqual(mo.move_raw_ids.product_uom_qty, 3.0)

    def test_deleted_component_stays_deleted_on_confirm(self):
        """The save behind the Confirm click must not bring the line back."""
        mo = self._make_mo()
        self._delete_component(mo, self.component_b)

        mo.write({'product_qty': mo.product_qty})
        mo.action_confirm()

        self.assertEqual(mo.state, 'confirmed')
        self.assertEqual(mo.move_raw_ids.product_id, self.component_a)

    def test_deleting_every_component_sticks(self):
        """Clearing the whole component list is a valid plan too."""
        mo = self._make_mo()
        mo.write({'move_raw_ids': [fields.Command.clear()]})
        self.assertFalse(mo.move_raw_ids)

        mo.write({'product_qty': 2.0})
        self.assertFalse(mo.move_raw_ids)

    def test_bom_change_brings_the_components_back(self):
        """Switching the bill clears the memory and explodes the new one."""
        mo = self._make_mo()
        self._delete_component(mo, self.component_b)

        mo.write({'bom_id': self.bom.id})
        self.assertEqual(len(mo.move_raw_ids), 2)

    def test_manual_component_kept_alongside_deletion(self):
        """A manually added component is untouched by the deletion memory."""
        mo = self._make_mo()
        extra = self.env['product.product'].create({
            'name': 'Removed Components Extra',
            'type': 'consu',
            'is_storable': False,
        })
        mo.write({'move_raw_ids': [fields.Command.create({
            'product_id': extra.id,
            'product_uom_qty': 1.0,
            'product_uom': extra.uom_id.id,
        })]})
        self._delete_component(mo, self.component_b)

        mo.write({'product_qty': 2.0})

        self.assertEqual(
            mo.move_raw_ids.product_id,
            self.component_a | extra,
            'manual component must survive the recompute',
        )
