# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install', 'mes_core')
class TestProductRoute(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product_a = cls.env['product.product'].create({
            'name': 'Product Route A',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product_b = cls.env['product.product'].create({
            'name': 'Product Route B',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product_unconfigured = cls.env['product.product'].create({
            'name': 'Product Unconfigured',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom_a = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product_a.product_tmpl_id.id,
            'product_qty': 1.0,
        })

        cls.tpl_op10 = cls.env['mes.operation.template'].create({
            'code': 'PRT-OP10', 'name': 'SMT', 'node_type': 'start',
        })
        cls.route_v1 = cls.env['mes.route'].create({
            'name': 'Main PCBA Route',
            'code': 'RT-PCBA-TEST',
            'version': '1.0',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.route_v1.id,
            'template_id': cls.tpl_op10.id,
            'code': 'OP10',
            'name': 'SMT',
            'node_type': 'start',
        })
        activate_routes(cls.route_v1)

        cls.route_alt = cls.env['mes.route'].create({
            'name': 'Alt PCBA Route',
            'code': 'RT-PCBA-ALT',
            'version': '1.0',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.route_alt.id,
            'template_id': cls.tpl_op10.id,
            'code': 'OP10',
            'name': 'Alt Start',
            'node_type': 'start',
        })
        activate_routes(cls.route_alt)

    def test_01_default_route_sync_and_mo_auto_fill(self):
        # Setting mes_default_route_id automatically adds product to route.product_ids
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        self.assertIn(self.product_a, self.route_v1.product_ids)

        # Creating MO for product_a auto-fills mes_route_id with default route
        mo_a = self.env['mrp.production'].create({
            'product_id': self.product_a.id,
            'product_qty': 5.0,
            'bom_id': self.bom_a.id,
        })
        self.assertEqual(mo_a.mes_route_id, self.route_v1)
        # Product-matched routes are no longer exclusive: generic routes stay
        # selectable, with product-matched ones ranked first.
        self.assertIn(self.route_v1, mo_a.mes_applicable_route_ids)
        self.assertIn(self.route_alt, mo_a.mes_applicable_route_ids)
        self.assertEqual(mo_a.mes_applicable_route_ids._ids[0], self.route_v1.id)

        # Product B has no default route but exactly 1 applicable active route -> auto-fills
        self.route_alt.with_context(mes_skip_route_lock=True).write({
            'product_ids': [(4, self.product_b.id)],
        })
        mo_b = self.env['mrp.production'].create({
            'product_id': self.product_b.id,
            'product_qty': 3.0,
        })
        self.assertEqual(mo_b.mes_route_id, self.route_alt)

        # Unconfigured product falls back to all active standard routes in mes_applicable_route_ids
        mo_u = self.env['mrp.production'].create({
            'product_id': self.product_unconfigured.id,
            'product_qty': 2.0,
        })
        self.assertFalse(mo_u.mes_route_id)
        self.assertIn(self.route_v1, mo_u.mes_applicable_route_ids)
        self.assertIn(self.route_alt, mo_u.mes_applicable_route_ids)

    def test_02_route_version_upgrade_smooth_switch(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        old_mo = self.env['mrp.production'].create({
            'product_id': self.product_a.id,
            'product_qty': 10.0,
            'bom_id': self.bom_a.id,
        })
        self.assertEqual(old_mo.mes_route_id, self.route_v1)

        # Create v2.0 draft from v1.0 and activate it
        action = self.route_v1.action_create_new_version()
        route_v2 = self.env['mes.route'].browse(action['res_id'])
        self.assertEqual(route_v2.version, '2.0')
        self.assertEqual(route_v2.state, 'draft')

        bom_write_date_before = self.bom_a.write_date
        activate_routes(route_v2)

        # v1.0 is automatically obsoleted; product_a default route switched to v2.0
        self.assertEqual(self.route_v1.state, 'obsolete')
        self.assertEqual(route_v2.state, 'active')
        self.assertEqual(self.product_a.mes_default_route_id, route_v2)
        self.assertIn(self.product_a, route_v2.product_ids)

        # Existing MO stays locked on v1.0; new MO auto-fills v2.0; BOM untouched
        self.assertEqual(old_mo.mes_route_id, self.route_v1)
        new_mo = self.env['mrp.production'].create({
            'product_id': self.product_a.id,
            'product_qty': 8.0,
            'bom_id': self.bom_a.id,
        })
        self.assertEqual(new_mo.mes_route_id, route_v2)
        self.assertEqual(self.bom_a.write_date, bom_write_date_before)

    def test_03_route_display_name_shows_code_and_name(self):
        self.assertEqual(
            self.route_v1.display_name,
            '[%s] %s' % (self.route_v1.code, self.route_v1.name),
        )

    def test_04_product_side_binding_creates_and_keeps_record(self):
        # Binding the route on the product (applicable tags) records the drawing number
        self.product_a.write({'default_code': 'DWG-TEST-A'})
        self.product_a.write({'mes_route_ids': [(4, self.route_v1.id)]})
        record = self.route_v1.product_record_ids
        self.assertEqual(len(record), 1)
        self.assertEqual(record.product_id, self.product_a)
        self.assertEqual(record.product_code, 'DWG-TEST-A')
        self.assertFalse(record.unbound_on)

        # Deleting the route from the product only stamps the record unbound
        self.product_a.write({'mes_route_ids': [(3, self.route_v1.id)]})
        self.assertNotIn(self.product_a, self.route_v1.product_ids)
        record.invalidate_recordset()
        self.assertEqual(len(self.route_v1.product_record_ids), 1)
        self.assertTrue(self.route_v1.product_record_ids.unbound_on)

        # Re-binding re-arms the same record instead of creating a second one
        self.product_a.write({'mes_route_ids': [(4, self.route_v1.id)]})
        self.assertEqual(len(self.route_v1.product_record_ids), 1)
        self.assertFalse(self.route_v1.product_record_ids.unbound_on)

    def test_05_default_route_binding_creates_record(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        self.assertEqual(len(self.route_v1.product_record_ids), 1)
        self.assertEqual(
            self.route_v1.product_record_ids.product_id, self.product_a)

        # Clearing only the default keeps the binding (and the record) live
        self.product_a.write({'mes_default_route_id': False})
        self.assertIn(self.product_a, self.route_v1.product_ids)
        self.assertFalse(self.route_v1.product_record_ids.unbound_on)

    def test_06_route_side_removal_stamps_record_and_clears_default(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        self.route_v1.write({'product_ids': [(3, self.product_a.id)]})
        self.assertFalse(self.product_a.mes_default_route_id)
        self.assertEqual(len(self.route_v1.product_record_ids), 1)
        self.assertTrue(self.route_v1.product_record_ids.unbound_on)

    def test_07_new_version_starts_without_product_bindings(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        action = self.route_v1.action_create_new_version()
        route_v2 = self.env['mes.route'].browse(action['res_id'])
        # The draft version starts empty: it must not duplicate the old bindings.
        self.assertFalse(route_v2.product_ids)
        self.assertFalse(route_v2.product_record_ids)
        # Activation moves the product over and releases the obsolete version,
        # while the drawing-number record keeps the binding history.
        activate_routes(route_v2)
        self.assertEqual(self.product_a.mes_default_route_id, route_v2)
        self.assertIn(self.product_a, route_v2.product_ids)
        self.assertNotIn(self.product_a, self.route_v1.product_ids)
        self.assertEqual(self.route_v1.state, 'obsolete')
        self.assertTrue(self.route_v1.product_record_ids)
        self.assertTrue(self.route_v1.product_record_ids.unbound_on)
        self.assertEqual(len(route_v2.product_record_ids), 1)
        self.assertEqual(route_v2.product_record_ids.product_id, self.product_a)
        self.assertFalse(route_v2.product_record_ids.unbound_on)

    def test_08_copy_does_not_copy_product_bindings(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        copied = self.route_v1.copy()
        self.assertFalse(copied.product_ids)
        self.assertFalse(copied.product_record_ids)
        self.assertEqual(copied.source_route_id, self.route_v1)

    def test_09_mo_override_is_not_bound_to_products(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        mo = self.env['mrp.production'].create({
            'product_id': self.product_a.id,
            'product_qty': 2.0,
            'bom_id': self.bom_a.id,
        })
        mo.action_customize_mes_route()
        override = mo.mes_route_id
        self.assertTrue(override.is_mo_override)
        self.assertFalse(override.product_ids)
        self.assertFalse(override.product_record_ids)
        self.assertNotIn(override, self.product_a.mes_route_ids)
        with self.assertRaises(UserError):
            override.write({'product_ids': [fields.Command.link(self.product_a.id)]})

        # A second MO pointing at another MO's override forks the standard
        # route, never the override route.
        mo2 = self.env['mrp.production'].create({
            'product_id': self.product_a.id,
            'product_qty': 1.0,
            'bom_id': self.bom_a.id,
            'mes_route_id': override.id,
        })
        mo2.action_customize_mes_route()
        second_override = mo2.mes_route_id
        self.assertEqual(second_override.source_route_id, self.route_v1)
        self.assertEqual(second_override.code.count('-MO-'), 1)
        self.assertFalse(second_override.product_ids)
        self.assertFalse(second_override.product_record_ids)

    def test_10_product_level_filter_hides_override_and_draft(self):
        override = self.env['mes.route'].create({
            'name': 'Hidden Override',
            'code': 'RT-HIDDEN-OV',
            'is_mo_override': True,
            'state': 'active',
        })
        draft = self.env['mes.route'].create({
            'name': 'Hidden Draft',
            'code': 'RT-HIDDEN-DRAFT',
            'state': 'draft',
        })
        for route in (override, draft):
            self.env.cr.execute(
                "INSERT INTO mes_route_product_rel (route_id, product_id) "
                "VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (route.id, self.product_a.id),
            )
        self.product_a.invalidate_recordset(['mes_route_ids'])
        self.assertNotIn(override, self.product_a.mes_route_ids)
        self.assertNotIn(draft, self.product_a.mes_route_ids)

        # Product-side writes never link draft or override routes either.
        self.product_a.write({'mes_route_ids': [fields.Command.link(draft.id)]})
        self.product_a.write({'mes_route_ids': [fields.Command.link(override.id)]})
        self.env.cr.execute(
            "SELECT count(*) FROM mes_route_product_rel "
            "WHERE product_id = %s AND route_id IN (%s, %s)",
            (self.product_a.id, draft.id, override.id),
        )
        self.assertEqual(self.env.cr.fetchone()[0], 2)  # only the raw seeded rows
