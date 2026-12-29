# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64

from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'mes_esop')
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


TINY_PNG_B64 = (
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)


@tagged('post_install', '-at_install', 'mes_esop')
class TestMesEsopStructuredSteps(TransactionCase):
    """Structured industrial step-card ESOP: creation, deep-copy versioning,
    tamper protection, workbench payloads and station board data."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.product_tmpl = env['product.template'].create({
            'name': 'ESOP Steps Smart Meter',
            'type': 'consu',
            'is_storable': True,
            'material_specification': 'Single-phase 5(60)A DDS1352',
        })
        cls.product = cls.product_tmpl.product_variant_id
        cls.op_smt = env['mes.operation.template'].create({
            'code': 'OP-SMT-STEPS',
            'name': 'SMT Placement',
            'category': 'smt',
            'node_type': 'normal',
            'note': 'Wear ESD wrist strap before operating SMT line.',
        })
        cls.op_aoi = env['mes.operation.template'].create({
            'code': 'OP-AOI-STEPS',
            'name': 'AOI Inspection',
            'category': 'quality',
            'node_type': 'inspect',
            'note': 'Check solder joint quality against IPC-A-610 class 2.',
        })
        cls.workcenter = env['mrp.workcenter'].create({
            'name': 'ESOP Test Station SMT-01',
            'wc_type': 'station',
            'station_code': 'ESOP-SMT-01',
            'operation_template_ids': [Command.set([cls.op_smt.id])],
        })
        cls.workcenter_no_mo = env['mrp.workcenter'].create({
            'name': 'ESOP Test Station AOI-01',
            'wc_type': 'station',
            'station_code': 'ESOP-AOI-01',
            'operation_template_ids': [Command.set([cls.op_aoi.id])],
        })
        cls.route = env['mes.route'].create({
            'name': 'ESOP Steps Test Route',
            'code': 'ESOP-ROUTE-STEPS',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node = env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'N-SMT',
            'name': 'SMT Placement',
            'node_type': 'normal',
            'template_id': cls.op_smt.id,
            'workcenter_ids': [Command.set([cls.workcenter.id])],
        })
        cls.mo = env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 5.0,
            'mes_route_id': cls.route.id,
        })
        cls.workcenter.current_mo_id = cls.mo.id

    def _create_steps_esop(self):
        esop = self.env['mes.esop'].create({
            'name': 'Meter SMT Structured SOP',
            'code': 'SOP-STEPS-01',
            'product_tmpl_id': self.product_tmpl.id,
            'operation_template_id': self.op_smt.id,
            'doc_type': 'steps',
        })
        esop.step_ids = [
            Command.create({
                'sequence': 10,
                'title': 'Load PCB panel onto conveyor',
                'key_params': '炉温:245±5℃ | 链速:85cm/min',
                'caution_note': 'Polarity reversed panels will burn the meter IC!',
                'std_seconds': 30,
                'is_critical': True,
            }),
            Command.create({
                'sequence': 20,
                'title': 'Verify fiducial marks',
                'instruction': 'Camera must lock all 3 fiducials before release.',
                'std_seconds': 20,
            }),
            Command.create({
                'sequence': 30,
                'title': 'Start reflow cycle',
                'instruction': 'Check zone profile against golden curve.',
                'image_1920': TINY_PNG_B64,
                'std_seconds': 240,
            }),
        ]
        return esop

    def test_01_steps_creation_activation_and_tamper_lock(self):
        esop = self._create_steps_esop()
        self.assertEqual(len(esop.step_ids), 3)
        self.assertEqual(esop.step_count, 3)
        self.assertEqual(esop.doc_type, 'steps')
        # steps-only content is enough to activate
        esop.action_activate()
        self.assertEqual(esop.state, 'active')
        self.assertTrue(esop.effective_date)

        # Tamper protection on effective ESOP
        with self.assertRaises(UserError):
            esop.step_ids[0].write({'title': 'Hacked step'})
        with self.assertRaises(UserError):
            esop.step_ids[0].unlink()
        with self.assertRaises(UserError):
            self.env['mes.esop.step'].create({
                'esop_id': esop.id,
                'title': 'Injected step',
            })
        with self.assertRaises(UserError):
            esop.write({'step_ids': [Command.clear()]})
        # bypass context is reserved for internal flows
        esop.with_context(mes_skip_esop_lock=True).step_ids[0].write({'title': 'Internal edit'})
        self.assertEqual(esop.step_ids[0].title, 'Internal edit')

    def test_02_new_version_deep_copies_steps(self):
        esop = self._create_steps_esop()
        esop.action_activate()
        action = esop.action_new_version()
        esop_v2 = self.env['mes.esop'].browse(action['res_id'])
        self.assertEqual(esop_v2.state, 'draft')
        self.assertEqual(esop_v2.version, '2.0')
        self.assertEqual(esop_v2.source_esop_id, esop)
        # deep copy of steps, ordered, with images
        self.assertEqual(esop_v2.step_count, 3)
        self.assertEqual(esop_v2.step_ids[0].title, 'Load PCB panel onto conveyor')
        self.assertEqual(esop_v2.step_ids[0].key_params, '炉温:245±5℃ | 链速:85cm/min')
        self.assertEqual(esop_v2.step_ids[2].image_1920.content, esop.step_ids[2].image_1920.content)
        self.assertTrue(esop_v2.step_ids[2].image_1920)
        self.assertNotEqual(esop_v2.step_ids[0].id, esop.step_ids[0].id)
        # steps on the draft revision remain editable
        esop_v2.step_ids[1].write({'title': 'Verify fiducials (v2)'})
        self.assertEqual(esop_v2.step_ids[1].title, 'Verify fiducials (v2)')

    def test_03_workbench_esop_payload_with_steps(self):
        esop = self._create_steps_esop()
        esop.action_activate()
        payload = self.env['mes.esop'].get_workbench_esop(mo_id=self.mo.id, node_id=self.node.id)
        self.assertEqual(payload['source'], 'product_template_esop')
        self.assertEqual(payload['esop_id'], esop.id)
        self.assertEqual(payload['doc_type'], 'steps')
        self.assertTrue(payload['has_steps'])
        self.assertEqual(payload['step_count'], 3)
        self.assertEqual(payload['product_name'], self.product.display_name)
        self.assertEqual(payload['material_specification'], 'Single-phase 5(60)A DDS1352')
        self.assertEqual(payload['version'], esop.version)
        self.assertTrue(payload['effective_date'])
        self.assertEqual(payload['operation_name'], 'SMT Placement')

        step1 = payload['steps'][0]
        self.assertEqual(step1['title'], 'Load PCB panel onto conveyor')
        self.assertEqual(step1['std_seconds'], 30)
        self.assertTrue(step1['is_critical'])
        self.assertIn('Polarity', step1['caution_note'])
        self.assertEqual(
            step1['key_params_list'],
            [{'label': '炉温', 'value': '245±5℃'}, {'label': '链速', 'value': '85cm/min'}],
        )
        step3 = payload['steps'][2]
        self.assertEqual(step3['image_url'], f'/web/image/mes.esop.step/{step3["id"]}/image_1920')

    def test_04_workbench_esop_pdf_payload(self):
        esop = self.env['mes.esop'].create({
            'name': 'Meter SMT PDF SOP',
            'product_tmpl_id': self.product_tmpl.id,
            'operation_template_id': self.op_smt.id,
            'doc_type': 'file',
            'file_name': 'smt_sop.pdf',
            'file_data': base64.b64encode(b'%PDF-1.4 test').decode(),
        })
        esop.action_activate()
        payload = self.env['mes.esop'].get_workbench_esop(mo_id=self.mo.id, node_id=self.node.id)
        self.assertEqual(payload['doc_type'], 'file')
        self.assertTrue(payload['is_pdf'])
        self.assertEqual(payload['pdf_url'], payload['file_url'])
        self.assertIn('/web/content/mes.esop/', payload['pdf_url'])
        self.assertEqual(payload['steps'], [])
        self.assertFalse(payload['has_steps'])

    def test_05_station_esop_board_data(self):
        esop = self._create_steps_esop()
        esop.action_activate()
        data = self.env['mes.esop'].get_station_esop_board_data(self.workcenter.id)
        self.assertTrue(data['generated_at'])
        station_ids = [s['id'] for s in data['stations']]
        self.assertIn(self.workcenter.id, station_ids)
        self.assertIn(self.workcenter_no_mo.id, station_ids)
        self.assertEqual(data['station']['id'], self.workcenter.id)
        self.assertEqual(data['station']['station_code'], 'ESOP-SMT-01')
        self.assertEqual(data['mo']['id'], self.mo.id)
        self.assertEqual(data['mo']['name'], self.mo.name)
        self.assertEqual(data['mo']['product_name'], self.product.display_name)
        self.assertEqual(data['mo']['material_specification'], 'Single-phase 5(60)A DDS1352')
        self.assertEqual(data['mo']['product_qty'], 5.0)
        self.assertEqual(data['node']['code'], 'N-SMT')
        esop_payload = data['esop']
        self.assertEqual(esop_payload['esop_id'], esop.id)
        self.assertEqual(esop_payload['step_count'], 3)
        self.assertEqual(esop_payload['steps'][0]['title'], 'Load PCB panel onto conveyor')

        # without explicit station, the board defaults to the first station of the company
        data_default = self.env['mes.esop'].get_station_esop_board_data()
        self.assertTrue(data_default['stations'])
        self.assertEqual(data_default['station']['id'], data_default['stations'][0]['id'])

        # station without MO falls back to the operation general note
        data3 = self.env['mes.esop'].get_station_esop_board_data(self.workcenter_no_mo.id)
        self.assertFalse(data3['mo'])
        self.assertEqual(data3['esop']['source'], 'operation_general')
        self.assertIn('IPC-A-610', data3['esop']['general_note'])

    def test_06_esop_preview_data(self):
        esop = self._create_steps_esop()
        payload = self.env['mes.esop'].get_esop_preview_data(esop.id)
        self.assertEqual(payload['source'], 'preview')
        self.assertEqual(payload['step_count'], 3)
        self.assertEqual(payload['operation_name'], 'SMT Placement')
        action = esop.action_preview_board()
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'mes_esop_board')
        self.assertEqual(action['params']['esop_id'], esop.id)
