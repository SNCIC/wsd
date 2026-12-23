# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.tests import TransactionCase, tagged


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

        cls.route_v1 = cls.env['mes.route'].create({
            'name': 'Main PCBA Route',
            'code': 'RT-PCBA-TEST',
            'version': '1.0',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.route_v1.id,
            'code': 'OP10',
            'name': 'SMT',
            'node_type': 'start',
        })
        cls.route_v1.action_activate()

        cls.route_alt = cls.env['mes.route'].create({
            'name': 'Alt PCBA Route',
            'code': 'RT-PCBA-ALT',
            'version': '1.0',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.route_alt.id,
            'code': 'OP10',
            'name': 'Alt Start',
            'node_type': 'start',
        })
        cls.route_alt.action_activate()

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
        route_v2.action_activate()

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

    def test_07_new_version_carries_records(self):
        self.product_a.write({'mes_default_route_id': self.route_v1.id})
        action = self.route_v1.action_create_new_version()
        route_v2 = self.env['mes.route'].browse(action['res_id'])
        self.assertIn(self.product_a, route_v2.product_ids)
        self.assertEqual(len(route_v2.product_record_ids), 1)
        self.assertEqual(route_v2.product_record_ids.product_id, self.product_a)
        self.assertFalse(route_v2.product_record_ids.unbound_on)
