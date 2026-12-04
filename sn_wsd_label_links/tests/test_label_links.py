import io

from PIL import Image

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLabelLinks(TransactionCase):
    """Connector batch: seed templates and print entry points shipped by
    sn_wsd_label_links for the lean MES models (label-center design
    decision 8)."""

    SEED_TEMPLATES = {
        'label_template_tooling_sn': 'mes.tooling',
        'label_template_carton': 'mes.package',
        'label_template_pallet': 'mes.package',
        'label_template_equipment_nameplate': 'maintenance.equipment',
    }

    ENTRY_VIEWS = {
        'view_mes_tooling_form_print_label': ('mes.tooling', 'form'),
        'view_mes_tooling_list_print_label': ('mes.tooling', 'list'),
        'view_mes_package_form_print_label': ('mes.package', 'form'),
        'view_mes_package_list_print_label': ('mes.package', 'list'),
        'view_maintenance_equipment_form_print_label': (
            'maintenance.equipment', 'form'),
        'view_maintenance_equipment_list_print_label': (
            'maintenance.equipment', 'list'),
        'view_stock_lot_list_print_label': ('stock.lot', 'list'),
    }

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reader = cls.env['sn.label.reader']
        cls.renderer = cls.env['sn.label.renderer']

    def test_seed_templates_installed(self):
        for xmlid, model_name in self.SEED_TEMPLATES.items():
            template = self.env.ref(
                f'sn_wsd_label_links.{xmlid}', raise_if_not_found=True)
            self.assertTrue(template.active, xmlid)
            self.assertFalse(template.company_id, xmlid)
            self.assertEqual(template.model_name, model_name, xmlid)
            self.assertGreater(len(template.element_ids), 1, xmlid)
            # every field element resolves against the live model
            for element in template.element_ids:
                if element.content == 'field':
                    self.assertTrue(
                        self.reader.validate_field_path(
                            model_name, element.field_path),
                        f'{xmlid}: {element.field_path}')
                # geometry stays inside the label page
                self.assertGreaterEqual(element.x, 0, xmlid)
                self.assertGreaterEqual(element.y, 0, xmlid)
                self.assertGreaterEqual(element.width, 0, xmlid)
                self.assertGreaterEqual(element.height, 0, xmlid)
                self.assertLessEqual(
                    element.x + element.width, template.width_dots, xmlid)
                self.assertLessEqual(
                    element.y + element.height, template.height_dots, xmlid)

    def test_print_entry_views_installed(self):
        for xmlid, (model_name, view_type) in self.ENTRY_VIEWS.items():
            view = self.env.ref(
                f'sn_wsd_label_links.{xmlid}', raise_if_not_found=True)
            self.assertEqual(view.model, model_name, xmlid)
            self.assertEqual(view.type, view_type, xmlid)
            arch = view.arch_db
            self.assertIn('Print Label', arch, xmlid)
            self.assertIn('sn_wsd_label.action_sn_label_print_wizard', arch, xmlid)
            self.assertIn(f"'{model_name}'", arch, xmlid)

    def test_tooling_label_renders_all_dialects(self):
        """A real mes.tooling record renders through the seed tooling
        template in ZPL, CPCL-JSON and PNG without errors."""
        product = self.env['product.product'].create({
            'name': 'Links Test Stencil Product',
            'default_code': 'TOOL-LINKS-001',
        })
        tooling = self.env['mes.tooling'].create({
            'code': 'LINKS-STC-0001',
            'name': 'Links Test Stencil',
            'tooling_type': 'stencil',
        })
        tooling.product_ids = [(4, product.id)]
        template = self.env.ref('sn_wsd_label_links.label_template_tooling_sn')
        layout = template._to_layout_dict()

        zpl = self.renderer.render_zpl(layout, tooling)
        self.assertTrue(zpl.startswith('^XA'))
        self.assertTrue(zpl.rstrip().endswith('^XZ'))
        self.assertIn('^PW560', zpl)
        self.assertIn('^LL320', zpl)
        self.assertIn('^BQN,2,', zpl)

        cpcl = self.renderer.render_cpcl_json(layout, tooling)
        tags = [command['tag'] for command in cpcl]
        self.assertIn('INIT', tags)
        self.assertIn('PAGE-WIDTH', tags)
        self.assertIn('QRCODE', tags)

        png = self.renderer.render_png(layout, tooling)
        self.assertTrue(png.startswith(b'\x89PNG'))
        image = Image.open(io.BytesIO(png))
        self.assertEqual(image.size, (560, 320))

    def test_package_label_renders_carton(self):
        """A sealed mes.package box renders through the seed carton template."""
        product = self.env['product.product'].create({
            'name': 'Links Test Carton Product',
            'default_code': 'PKG-LINKS-001',
        })
        package = self.env['mes.package'].create({
            'code': 'LINKS-BOX-0001',
            'package_type': 'box',
            'product_id': product.id,
            'capacity': 10,
        })
        template = self.env.ref('sn_wsd_label_links.label_template_carton')
        layout = template._to_layout_dict()

        zpl = self.renderer.render_zpl(layout, package)
        self.assertTrue(zpl.startswith('^XA'))
        self.assertTrue(zpl.rstrip().endswith('^XZ'))
        self.assertIn('LINKS-BOX-0001', zpl)
