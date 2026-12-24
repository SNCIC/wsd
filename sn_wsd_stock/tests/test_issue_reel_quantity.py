from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIssueReelQuantity(TransactionCase):
    """Electronic reel materials leave the stock as whole reels.

    The material issue document of a manufacturing order (the pick components
    picking, and the material issue of the retired MES requisitions) moves the
    whole reel: the line takes the current balance of its batch at the source
    location, not the quantity the order asked for. Every other material keeps
    the exact demand quantity.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.company
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.line_side_location = cls.env['stock.location'].create({
            'name': 'Reel Line Side',
            'usage': 'internal',
            'location_id': cls.warehouse.view_location_id.id,
        })
        sequence = cls.env['ir.sequence'].create({
            'name': 'Reel Issue: %s' % cls.warehouse.name,
            'code': 'sn.wsd.mes.picking.issue',
            'prefix': 'TEST/REEL/',
            'padding': 4,
            'number_next_actual': 970001,
            'company_id': cls.company.id,
        })
        cls.issue_type = cls.env['stock.picking.type'].create({
            'name': 'Reel Material Issue',
            'code': 'internal',
            'sequence_code': 'sn.wsd.mes.picking.issue',
            'sequence_id': sequence.id,
            'warehouse_id': cls.warehouse.id,
            'company_id': cls.company.id,
            'default_location_src_id': cls.stock_location.id,
            'default_location_dest_id': cls.line_side_location.id,
        })
        cls.internal_type = cls.env['stock.picking.type'].create({
            'name': 'Reel Internal Transfer',
            'code': 'internal',
            'sequence_code': 'RINT',
            'warehouse_id': cls.warehouse.id,
            'company_id': cls.company.id,
            'default_location_src_id': cls.stock_location.id,
            'default_location_dest_id': cls.line_side_location.id,
        })
        cls.reel_category = cls.env['product.category'].create({
            'name': 'Reels',
            'x_is_reel_material': True,
        })
        cls.reel_product = cls.env['product.product'].create({
            'name': 'Reel Capacitor',
            'default_code': 'REEL-CAP',
            'tracking': 'lot',
            'is_storable': True,
            'categ_id': cls.reel_category.id,
        })
        cls.normal_product = cls.env['product.product'].create({
            'name': 'Bulk Resistor',
            'default_code': 'BULK-RES',
            'tracking': 'lot',
            'is_storable': True,
        })
        cls.reel_lot = cls.env['stock.lot'].create({
            'name': 'REEL-CAP$S01$B1$5000$000001',
            'product_id': cls.reel_product.id,
            'company_id': cls.company.id,
        })
        cls.normal_lot = cls.env['stock.lot'].create({
            'name': 'BULK-RES$S01$B1$1000$000002',
            'product_id': cls.normal_product.id,
            'company_id': cls.company.id,
        })
        cls.env['stock.quant']._update_available_quantity(
            cls.reel_product, cls.stock_location, 5000.0,
            lot_id=cls.reel_lot)
        cls.env['stock.quant']._update_available_quantity(
            cls.normal_product, cls.stock_location, 1000.0,
            lot_id=cls.normal_lot)

    def _create_picking(self, picking_type):
        return self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': self.stock_location.id,
            'location_dest_id': self.line_side_location.id,
            'company_id': self.company.id,
        })

    def _create_move(self, picking, product, quantity):
        return self.env['stock.move'].create({
            'picking_id': picking.id,
            'company_id': self.company.id,
            'product_id': product.id,
            'product_uom': product.uom_id.id,
            'product_uom_qty': quantity,
            'location_id': picking.location_id.id,
            'location_dest_id': picking.location_dest_id.id,
        })

    def test_reel_is_issued_whole(self):
        """A reel asked for 1 000 leaves as the 5 000 it still holds."""
        picking = self._create_picking(self.issue_type)
        move = self._create_move(picking, self.reel_product, 1000.0)
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(move.move_line_ids.lot_id, self.reel_lot)
        self.assertEqual(move.move_line_ids.quantity, 5000.0)
        self.assertEqual(move.quantity, 5000.0)

    def test_other_materials_keep_the_demand(self):
        """A tracked material outside the reel categories keeps the demand."""
        picking = self._create_picking(self.issue_type)
        move = self._create_move(picking, self.normal_product, 400.0)
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(move.move_line_ids.quantity, 400.0)

    def test_reel_rule_does_not_leak_to_other_transfers(self):
        """A plain internal transfer of a reel keeps the demand."""
        picking = self._create_picking(self.internal_type)
        move = self._create_move(picking, self.reel_product, 1000.0)
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(move.move_line_ids.quantity, 1000.0)

    def test_reel_line_takes_the_reel_when_the_batch_is_set(self):
        """Setting the batch on a manual line takes the whole reel."""
        picking = self._create_picking(self.issue_type)
        line = self.env['stock.move.line'].create({
            'picking_id': picking.id,
            'company_id': self.company.id,
            'product_id': self.reel_product.id,
            'product_uom_id': self.reel_product.uom_id.id,
            'quantity': 200.0,
            'location_id': self.stock_location.id,
            'location_dest_id': self.line_side_location.id,
        })
        self.assertEqual(line.quantity, 200.0)
        line.lot_id = self.reel_lot
        self.assertEqual(line.quantity, 5000.0)

    def test_product_override_excludes_category_reel(self):
        """A material of a reel category set to exclude keeps the demand."""
        child_category = self.env['product.category'].create({
            'name': 'Reels Child',
            'parent_id': self.reel_category.id,
        })
        self.reel_product.product_tmpl_id.write({
            'categ_id': child_category.id,
            'x_reel_material_override': 'exclude',
        })
        self.assertFalse(self.reel_product._is_reel_material())
        self.assertFalse(self.reel_product.product_tmpl_id.x_reel_material_effective)
        picking = self._create_picking(self.issue_type)
        move = self._create_move(picking, self.reel_product, 1000.0)
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(move.move_line_ids.lot_id, self.reel_lot)
        self.assertEqual(move.move_line_ids.quantity, 1000.0)

    def test_product_override_forces_non_reel_category(self):
        """A material outside reel categories set to force moves whole reel."""
        self.normal_product.product_tmpl_id.x_reel_material_override = 'force'
        self.assertTrue(self.normal_product._is_reel_material())
        self.assertTrue(self.normal_product.product_tmpl_id.x_reel_material_effective)
        picking = self._create_picking(self.issue_type)
        move = self._create_move(picking, self.normal_product, 400.0)
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(move.move_line_ids.lot_id, self.normal_lot)
        self.assertEqual(move.move_line_ids.quantity, 1000.0)

    def test_product_override_follow_restores_category(self):
        """Switching back to follow restores the category behavior."""
        template = self.reel_product.product_tmpl_id
        template.x_reel_material_override = 'exclude'
        self.assertFalse(self.reel_product._is_reel_material())
        template.x_reel_material_override = 'follow'
        self.assertTrue(self.reel_product._is_reel_material())
        self.assertTrue(template.x_reel_material_effective)
