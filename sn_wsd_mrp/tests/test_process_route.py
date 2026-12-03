from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from .common import MesOrderCommon

SEED_CODES = {
    'smt', 'dip', 'board_test', 'assembly',
    'testing', 'inspection', 'packaging',
}


@tagged('post_install', '-at_install')
class TestMesSide(TransactionCase):
    """SMT 面别与工艺路线：产品面别约束、MO 路线检查、绑定与解析、分面排产向导。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.ws1 = cls.env['sn.mrp.workshop'].create({'name': 'WS-SIDE-1', 'code': 'WSS1'})
        cls.ws2 = cls.env['sn.mrp.workshop'].create({'name': 'WS-SIDE-2', 'code': 'WSS2'})
        cls.line1 = cls.env['sn.mrp.production.line'].create({
            'name': 'LS1', 'code': 'LS1', 'workshop_id': cls.ws1.id,
        })
        cls.line2 = cls.env['sn.mrp.production.line'].create({
            'name': 'LS2', 'code': 'LS2', 'workshop_id': cls.ws2.id,
        })
        Operation = cls.env['sn.wsd.operation']
        cls.op_in = Operation.create({'name': 'OP-S-IN', 'code': 'SIN1'})
        cls.op_out = Operation.create({'name': 'OP-S-OUT', 'code': 'SOUT1'})

    def _make_route(self, drawing, side=False, workshop=None, code='RT-SIDE'):
        workshop = workshop or self.ws1
        route = self.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-%s' % code, 'code': code,
            'x_workshop_id': workshop.id,
            'x_production_side': side,
            'x_drawing_ids': [(0, 0, {'x_drawing_no': drawing})],
        })
        route.write({
            'state': 'confirmed',
            'route_operation_ids': [
                (0, 0, {'operation_id': self.op_in.id, 'sequence': 10}),
                (0, 0, {'operation_id': self.op_out.id, 'sequence': 20}),
            ],
            'x_daily_input_operation_id': self.op_in.id,
            'x_daily_output_operation_id': self.op_out.id,
            'x_workorder_input_operation_id': self.op_in.id,
        })
        return route

    def _make_product(self, drawing, board_side=False, name='P-SIDE'):
        return self.env['product.product'].create({
            'name': name, 'uom_id': self.uom_unit.id,
            'default_code': drawing, 'x_board_side': board_side,
        })

    def _make_legacy_product(self, drawing, name='P-LEGACY'):
        product = self.env['product.product'].create({
            'name': name, 'uom_id': self.uom_unit.id,
        })
        tmpl_id = product.product_tmpl_id.id
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE product_template SET default_code = %s, x_board_side = NULL"
            " WHERE id = %s", (drawing, tmpl_id))
        self.env.cr.execute(
            "UPDATE product_product SET default_code = %s, x_board_side = NULL"
            " WHERE product_tmpl_id = %s", (drawing, tmpl_id))
        product.invalidate_recordset(['default_code', 'x_board_side'])
        return product

    def _make_mo(self, product, qty=1000, workshop=None):
        return self.env['mrp.production'].create({
            'product_id': product.id, 'product_qty': qty,
            'company_id': self.company.id,
            'x_workshop_id': (workshop or self.ws1).id,
        })

    def _make_wizard(self, mo, side='single', qty=100, line=None):
        return self.env['sn.wsd.mes.schedule.wizard'].create({
            'production_id': mo.id,
            'production_line_id': (line or self.line1).id,
            'date_plan': fields.Date.today(),
            'qty': qty,
            'x_side': side,
        })

    def test_product_board_side_rules(self):
        with self.subTest('drawing product requires board side'):
            with self.assertRaises(ValidationError):
                self._make_product('DWG-BAD', False, name='P-BAD')

        with self.subTest('component without drawing out of scope'):
            raw = self.env['product.product'].create({
                'name': 'P-RAW', 'uom_id': self.uom_unit.id,
            })
            mo = self._make_mo(raw)
            self.assertFalse(mo.x_mes_route_missing)
            self.assertFalse(mo.x_mes_route_missing_sides)

        with self.subTest('undeclared board side blocked'):
            self._make_route('DWG-L0', 'single', code='RT-L0')
            legacy = self._make_legacy_product('DWG-L0')
            mo = self._make_mo(legacy)
            self.assertTrue(mo.x_mes_route_missing)
            self.assertEqual(mo.x_mes_route_missing_sides, 'Board Side Type')
            wizard = self._make_wizard(mo, side='single', qty=100)
            self.assertFalse(wizard.x_route_ok)
            with self.assertRaises(ValidationError) as err:
                wizard.action_schedule()
            self.assertIn('board side type declared', str(err.exception))
            with self.assertRaises(ValidationError):
                self.env['sn.wsd.mes.order'].create({
                    'production_id': mo.id,
                    'production_line_id': self.line1.id,
                    'date_plan': fields.Date.today(),
                    'planned_qty': 10,
                    'x_side': 'single',
                })

    def test_mo_route_check_sides_workshop_and_action(self):
        with self.subTest('missing bottom cleared when added'):
            self._make_route('DWG-C10', 'top', code='RT-C10T')
            mo = self._make_mo(self._make_product('DWG-C10', 'double'))
            self.assertTrue(mo.x_mes_route_top_ok)
            self.assertFalse(mo.x_mes_route_bottom_ok)
            self.assertTrue(mo.x_mes_route_missing)
            self.assertIn('Bottom (B)', mo.x_mes_route_missing_sides)
            self.assertEqual(
                self.env['mrp.production'].search([
                    ('id', '=', mo.id), ('x_mes_route_missing', '=', True)]),
                mo)
            self._make_route('DWG-C10', 'bottom', code='RT-C10B')
            mo.invalidate_recordset()
            self.assertFalse(mo.x_mes_route_missing)
            self.assertFalse(mo.x_mes_route_missing_sides)

        with self.subTest('sideless route ignored for single and double'):
            self._make_route('DWG-C11', False, code='RT-C11')
            mo_s = self._make_mo(self._make_product('DWG-C11', 'single'))
            self.assertFalse(mo_s.x_mes_route_single_ok)
            self.assertTrue(mo_s.x_mes_route_missing)
            self.assertIn('Single', mo_s.x_mes_route_missing_sides)
            self._make_route('DWG-C11', 'single', code='RT-C11S')
            mo_s.invalidate_recordset()
            self.assertTrue(mo_s.x_mes_route_single_ok)
            self.assertFalse(mo_s.x_mes_route_missing)

            self._make_route('DWG-C12', False, code='RT-C12')
            mo_d = self._make_mo(self._make_product('DWG-C12', 'double'))
            self.assertTrue(mo_d.x_mes_route_missing)
            self.assertIn('Top (T)', mo_d.x_mes_route_missing_sides)
            self.assertIn('Bottom (B)', mo_d.x_mes_route_missing_sides)

        with self.subTest('workshop must match and button prefills'):
            self._make_route('DWG-C13', 'top', workshop=self.ws2, code='RT-C13T')
            mo = self._make_mo(
                self._make_product('DWG-C13', 'double'), workshop=self.ws1)
            self.assertTrue(mo.x_mes_route_missing)
            self.assertIn('Top (T)', mo.x_mes_route_missing_sides)
            self._make_route('DWG-C13', 'top', workshop=self.ws1, code='RT-C13T1')
            self._make_route('DWG-C13', 'bottom', workshop=self.ws1, code='RT-C13B1')
            mo.invalidate_recordset()
            self.assertFalse(mo.x_mes_route_missing)

            self._make_route('DWG-C14', 'top', code='RT-C14T')
            mo2 = self._make_mo(
                self._make_product('DWG-C14', 'double'), workshop=self.ws2)
            action = mo2.action_mes_add_bottom_route()
            self.assertEqual(action['res_model'], 'sn.wsd.process.route')
            self.assertEqual(action['context']['default_x_production_side'], 'bottom')
            self.assertEqual(action['context']['default_x_workshop_id'], self.ws2.id)
            self.assertEqual(
                action['context']['default_x_drawing_ids'],
                [(0, 0, {'x_drawing_no': 'DWG-C14'})])

    def test_binding_uniqueness_and_resolver(self):
        with self.subTest('binding unique per workshop + side'):
            self._make_route('DWG-U1', 'top', workshop=self.ws1, code='RT-U1T')
            self._make_route('DWG-U1', 'bottom', workshop=self.ws1, code='RT-U1B')
            self._make_route('DWG-U1', 'top', workshop=self.ws2, code='RT-U1T2')
            route = self.env['sn.wsd.process.route'].with_context(
                sn_wsd_skip_flow_versioning=True,
            ).create({
                'name': 'RT-U1T3', 'code': 'RT-U1T3',
                'x_workshop_id': self.ws1.id,
                'x_production_side': 'top',
            })
            with self.assertRaises(IntegrityError):
                with self.cr.savepoint():
                    self.env['sn.wsd.process.route.drawing'].create({
                        'route_id': route.id, 'x_drawing_no': 'DWG-U1',
                    })
                    self.env.flush_all()

        with self.subTest('resolver filters side and workshop'):
            route_top = self._make_route('DWG-R1', 'top', workshop=self.ws1, code='RT-R1T')
            route_bottom = self._make_route('DWG-R1', 'bottom', workshop=self.ws1, code='RT-R1B')
            self._make_route('DWG-R1', 'top', workshop=self.ws2, code='RT-R1T2')
            Route = self.env['sn.wsd.process.route']
            self.assertEqual(
                Route._find_current_route_by_drawing_no(
                    'DWG-R1', self.company.id, side='top', workshop_id=self.ws1.id),
                route_top)
            self.assertEqual(
                Route._find_current_route_by_drawing_no(
                    'DWG-R1', self.company.id, side='bottom', workshop_id=self.ws1.id),
                route_bottom)
            self.assertFalse(
                Route._find_current_route_by_drawing_no(
                    'DWG-R1', self.company.id, side='bottom', workshop_id=self.ws2.id))
            self._make_route('DWG-R2', False, code='RT-R2')
            self.assertFalse(
                Route._find_current_route_by_drawing_no(
                    'DWG-R2', self.company.id, side='single', workshop_id=self.ws1.id))
            self.assertFalse(
                Route._find_current_route_by_drawing_no(
                    'DWG-R2', self.company.id, side='top', workshop_id=self.ws1.id))

    def test_sides_schedule_independently_defaults_and_snapshot(self):
        route_top = self._make_route('DWG-M1', 'top', code='RT-M1T')
        route_bottom = self._make_route('DWG-M1', 'bottom', code='RT-M1B')
        mo = self._make_mo(self._make_product('DWG-M1', 'double'), qty=1000)

        with self.subTest('side default from board type'):
            Wizard = self.env['sn.wsd.mes.schedule.wizard']
            w_dbl = Wizard.new({'production_id': mo.id})
            w_dbl._onchange_production_id_side()
            self.assertEqual(w_dbl.x_side, 'top')
            self._make_route('DWG-M6', 'single', code='RT-M6')
            mo_s = self._make_mo(
                self._make_product('DWG-M6', 'single', name='P-SINGLE'), qty=100)
            w_sgl = Wizard.new({'production_id': mo_s.id})
            w_sgl._onchange_production_id_side()
            self.assertEqual(w_sgl.x_side, 'single')

        with self.subTest('independent per-side full schedule and route snapshot'):
            self._make_wizard(mo, side='top', qty=1000).action_schedule()
            with self.assertRaises(ValidationError):
                self._make_wizard(mo, side='top', qty=1).action_schedule()
            self._make_wizard(mo, side='bottom', qty=1000).action_schedule()
            with self.assertRaises(ValidationError):
                self._make_wizard(mo, side='bottom', qty=1).action_schedule()
            orders = mo.x_mes_order_ids
            self.assertEqual(sorted(orders.mapped('x_side')), ['bottom', 'top'])
            self.assertEqual(
                orders.filtered(lambda o: o.x_side == 'top').x_mes_route_id.route_id,
                route_top)
            self.assertEqual(
                orders.filtered(lambda o: o.x_side == 'bottom').x_mes_route_id.route_id,
                route_bottom)

    def test_schedule_wizard_route_side_and_workshop_guards(self):
        with self.subTest('missing side route blocked and maintain action prefills'):
            self._make_route('DWG-M2', 'top', code='RT-M2T')
            mo = self._make_mo(self._make_product('DWG-M2', 'double'), qty=100)
            wizard = self._make_wizard(mo, side='bottom', qty=10)
            self.assertFalse(wizard.x_route_ok)
            action = wizard.action_maintain_route()
            self.assertEqual(action['res_model'], 'sn.wsd.process.route')
            self.assertEqual(action['context']['default_x_production_side'], 'bottom')
            self.assertEqual(action['context']['default_x_workshop_id'], self.ws1.id)
            self.assertEqual(
                action['context']['default_x_drawing_ids'],
                [(0, 0, {'x_drawing_no': 'DWG-M2'})])
            with self.assertRaises(ValidationError) as err:
                wizard.action_schedule()
            self.assertIn('not maintained', str(err.exception))
            self._make_wizard(mo, side='top', qty=100).action_schedule()
            self.assertEqual(mo.x_mes_order_ids.x_side, 'top')

        with self.subTest('line workshop gate and cross-workshop rejection'):
            self._make_route('DWG-M3', 'top', workshop=self.ws1, code='RT-M3T')
            self._make_route('DWG-M3', 'top', workshop=self.ws2, code='RT-M3T2')
            self._make_route('DWG-M3', 'bottom', workshop=self.ws2, code='RT-M3B')
            mo = self._make_mo(
                self._make_product('DWG-M3', 'double'), qty=100, workshop=self.ws2)
            self._make_wizard(mo, side='top', qty=10, line=self.line2).action_schedule()
            w_no_bot = self._make_wizard(mo, side='bottom', qty=10, line=self.line1)
            self.assertFalse(w_no_bot.x_route_ok)
            with self.assertRaises(ValidationError):
                w_no_bot.action_schedule()
            # ws1 has top route, still rejected because line1 belongs to ws1 != mo.ws2
            w_cross = self._make_wizard(mo, side='top', qty=10, line=self.line1)
            self.assertTrue(w_cross.x_route_ok)
            with self.assertRaises(ValidationError) as err:
                w_cross.action_schedule()
            self.assertIn('belongs to workshop', str(err.exception))

        with self.subTest('order side must match product board type'):
            self._make_route('DWG-C1', 'top', code='RT-C1T')
            self._make_route('DWG-C1', 'bottom', code='RT-C1B')
            self._make_route('DWG-C1', 'single', code='RT-C1S')
            mo_d = self._make_mo(self._make_product('DWG-C1', 'double'), qty=100)
            with self.assertRaises(ValidationError):
                self.env['sn.wsd.mes.order'].create({
                    'production_id': mo_d.id, 'production_line_id': self.line1.id,
                    'date_plan': fields.Date.today(), 'planned_qty': 10, 'x_side': 'single',
                })
            self._make_route('DWG-C2', 'single', code='RT-C2S')
            self._make_route('DWG-C2', 'top', code='RT-C2T')
            mo_s = self._make_mo(
                self._make_product('DWG-C2', 'single', name='P-C2'), qty=100)
            with self.assertRaises(ValidationError):
                self.env['sn.wsd.mes.order'].create({
                    'production_id': mo_s.id, 'production_line_id': self.line1.id,
                    'date_plan': fields.Date.today(), 'planned_qty': 10, 'x_side': 'top',
                })


@tagged('post_install', '-at_install')
class TestRouteGraphEdit(MesOrderCommon):
    """制令单画布本地编辑（action_save_route_graph / _apply_graph）回归。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Operation = cls.env['sn.wsd.operation']
        cls.op_a = Operation.create({'name': 'OP-PROG', 'code': 'PROG'})
        cls.op_b = Operation.create({'name': 'OP-AOI', 'code': 'AOI2'})
        cls.op_c = Operation.create({'name': 'OP-FCT', 'code': 'FCT'})
        cls.edit_route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({'name': 'RT-EDIT', 'code': 'RTE', 'x_workshop_id': cls.workshop.id})
        cls.edit_route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_a.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_c.id, 'sequence': 20,
                        'time_cycle_manual': 55.0}),
            ],
            'x_daily_input_operation_id': cls.op_a.id,
            'x_daily_output_operation_id': cls.op_c.id,
            'x_workorder_input_operation_id': cls.op_a.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.edit_route.id, 'x_drawing_no': 'DWG-RT-EDIT',
        })
        route_ops = cls.edit_route.route_operation_ids.sorted('sequence')
        route_ops[0].x_allow_entry = True
        route_ops[1].x_allow_exit = True
        route_ops[1].blocked_by_route_operation_ids = [(6, 0, route_ops[0].ids)]
        cls.edit_product = cls.env['product.product'].create({
            'name': 'P-RT-EDIT', 'default_code': 'DWG-RT-EDIT',
            'x_board_side': 'single', 'uom_id': cls.uom_unit.id,
        })

    def _make_edit_order(self):
        mo = self._make_mo(qty=10, product=self.edit_product)
        return self._make_order(mo, 10)

    def _freeze(self, order, row):
        sn = self.env['sn.wsd.serial.identity'].sudo().get_or_create(
            'RT-EDIT-%s' % row.id, self.company, origin_type='manual')
        self.env['sn.wsd.serial.operation.history'].create({
            'serial_identity_id': sn.id, 'mes_order_id': order.id,
            'route_operation_id': row.id, 'result': 'in_progress',
            'in_date': fields.Datetime.now(),
        })

    def _node(self, row, seq, y):
        return {
            'uid': str(row.id), 'id': row.id,
            'operation_id': row.operation_id.id, 'name': row.name,
            'step_code': row.x_step_code, 'sequence': seq,
            'x_allow_entry': row.x_allow_entry, 'x_allow_exit': row.x_allow_exit,
            'x': 30, 'y': y,
        }

    def _new_node(self, operation, seq, y):
        return {
            'uid': 'new_%s' % operation.code, 'id': None,
            'operation_id': operation.id, 'name': operation.name,
            'step_code': operation.code, 'sequence': seq,
            'time_cycle_manual': 42.0,
            'x_allow_entry': False, 'x_allow_exit': False,
            'x': 30, 'y': y,
        }

    def _edges(self, order):
        code = {r.id: r.operation_id.code for r in order.x_mes_route_id.operation_ids}
        return [(code[e['source']], code[e['target']])
                for e in order.x_mes_route_id.get_route_graph()['edges']]

    def test_frozen_source_and_target_edges(self):
        with self.subTest('removed edge from frozen source stays removed'):
            order = self._make_edit_order()
            row_a, row_c = self._rop(order, self.op_a), self._rop(order, self.op_c)
            self._freeze(order, row_a)
            self.assertIn(('PROG', 'FCT'), self._edges(order))
            order.action_save_route_graph({
                'nodes': [
                    self._node(row_a, 10, 30),
                    self._new_node(self.op_b, 15, 120),
                    self._node(row_c, 20, 210),
                ],
                'edges': [
                    {'source': str(row_a.id), 'target': 'new_AOI2'},
                    {'source': 'new_AOI2', 'target': str(row_c.id)},
                ],
            })
            edges = self._edges(order)
            self.assertNotIn(('PROG', 'FCT'), edges)
            self.assertIn(('PROG', 'AOI2'), edges)
            self.assertIn(('AOI2', 'FCT'), edges)

        with self.subTest('frozen target keeps stored predecessors'):
            order2 = self._make_edit_order()
            row_a, row_c = self._rop(order2, self.op_a), self._rop(order2, self.op_c)
            self._freeze(order2, row_c)
            order2.action_save_route_graph({
                'nodes': [
                    self._node(row_a, 10, 30),
                    self._new_node(self.op_b, 15, 120),
                    self._node(row_c, 20, 210),
                ],
                'edges': [
                    {'source': str(row_a.id), 'target': 'new_AOI2'},
                    {'source': 'new_AOI2', 'target': str(row_c.id)},
                ],
            })
            edges = self._edges(order2)
            self.assertIn(('PROG', 'FCT'), edges)
            self.assertNotIn(('AOI2', 'FCT'), edges)

    def test_canvas_save_missing_fields_and_frozen_layout(self):
        with self.subTest('missing fields preserved on save'):
            order = self._make_edit_order()
            row_a, row_c = self._rop(order, self.op_a), self._rop(order, self.op_c)
            self.assertEqual(row_c.time_cycle_manual, 55.0)
            order.action_save_route_graph({
                'nodes': [
                    self._node(row_a, 10, 30),
                    self._new_node(self.op_b, 15, 120),
                    self._node(row_c, 20, 210),
                ],
                'edges': [
                    {'source': str(row_a.id), 'target': 'new_AOI2'},
                    {'source': 'new_AOI2', 'target': str(row_c.id)},
                ],
            })
            self.assertEqual(self._rop(order, self.op_c).time_cycle_manual, 55.0)
            self.assertEqual(self._rop(order, self.op_b).time_cycle_manual, 42.0)

        with self.subTest('frozen row saves layout but keeps business fields'):
            order2 = self._make_edit_order()
            row_a, row_c = self._rop(order2, self.op_a), self._rop(order2, self.op_c)
            self._freeze(order2, row_a)
            order2.action_save_route_graph({
                'nodes': [
                    dict(self._node(row_a, 99, 30), x=210, y=140, name='HACK'),
                    self._node(row_c, 20, 210),
                ],
                'edges': [{'source': str(row_a.id), 'target': str(row_c.id)}],
            })
            row_a = self._rop(order2, self.op_a)
            self.assertEqual((row_a.x_canvas_x, row_a.x_canvas_y), (210, 140))
            self.assertNotEqual(row_a.name, 'HACK')
            self.assertEqual(row_a.sequence, 10)
            # payload without coordinates keeps stored layout per axis
            order2.action_save_route_graph({
                'nodes': [
                    {k: v for k, v in self._node(row_a, 10, 30).items()
                     if k not in ('x', 'y')},
                    {k: v for k, v in self._node(row_c, 20, 210).items()
                     if k not in ('x', 'y')},
                ],
                'edges': [{'source': str(row_a.id), 'target': str(row_c.id)}],
            })
            row_a, row_c = self._rop(order2, self.op_a), self._rop(order2, self.op_c)
            self.assertEqual((row_a.x_canvas_x, row_a.x_canvas_y), (210, 140))
            self.assertEqual((row_c.x_canvas_x, row_c.x_canvas_y), (30, 210))


@tagged('post_install', '-at_install')
class TestProcessSection(TransactionCase):
    """工段清单化（process-section-maintainable）。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company

    def _section(self, code):
        return self.env['sn.wsd.process.section'].search([
            ('company_id', '=', self.company.id), ('code', '=', code)], limit=1)

    def _operation(self, code, section=False):
        return self.env['sn.wsd.operation'].create({
            'name': 'PS-%s' % code, 'code': code,
            'company_id': self.company.id,
            'x_process_section': section.id if section else False,
        })

    def test_sections_seeded_create_unique_and_palette(self):
        # spec: process-section/spec/工段清单维护（页面可创建）/种子数据可用
        # spec: process-section/spec/工序与工段统计挂接清单/存量迁移无损
        # spec: process-section/spec/工段清单维护（页面可创建）/页面新建工段
        # spec: process-section/spec/流程图面板按清单分组/面板动态分组
        Section = self.env['sn.wsd.process.section']
        codes = set(Section.search([
            ('company_id', '=', self.company.id)]).mapped('code'))
        self.assertTrue(SEED_CODES <= codes, 'missing: %s' % (SEED_CODES - codes))
        op_seed = self._operation('PS-SEED', self._section('smt'))
        self.assertEqual(op_seed.x_process_section.code, 'smt')

        code = 'aging-test'
        suffix = 1
        while self._section(code):
            suffix += 1
            code = 'aging-test-%s' % suffix
        aging = Section.create({
            'name': 'Aging', 'code': code, 'sequence': 65,
            'company_id': self.company.id,
        })
        op_new = self._operation('PS-AGI', aging)
        self.assertEqual(op_new.x_process_section, aging)

        with self.assertRaises(IntegrityError):
            with self.cr.savepoint():
                Section.create({
                    'name': 'Dup', 'code': code, 'company_id': self.company.id})

        inspection = self._section('inspection')
        self._operation('PS-INSP', inspection)
        self._operation('PS-NOSEC')
        ops = self.env['sn.wsd.process.route'].get_route_operations_for_company(
            self.company.id)
        mine = [o for o in ops if o['code'] in ('PS-AGI', 'PS-INSP', 'PS-NOSEC')]
        self.assertEqual([o['code'] for o in mine], ['PS-INSP', 'PS-AGI', 'PS-NOSEC'])
        by_code = {o['code']: o for o in mine}
        self.assertEqual(by_code['PS-AGI']['section_name'], 'Aging')
        self.assertEqual(by_code['PS-AGI']['section_sequence'], 65)
        self.assertEqual(by_code['PS-INSP']['section_sequence'], 60)
        self.assertFalse(by_code['PS-NOSEC']['section_id'])

    def test_route_section_stat_unique_per_route(self):
        # spec: process-section/spec/工序与工段统计挂接清单/工段统计唯一口径不变
        op_start = self._operation('STAST')
        op_end = self._operation('ETAST')
        route = self.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-PS', 'code': 'RTPS',
            'x_workshop_id': self.env['sn.mrp.workshop'].create(
                {'name': 'WS-PS', 'code': 'WSPS'}).id,
            'state': 'confirmed', 'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': op_start.id, 'sequence': 10,
                        'x_allow_entry': True}),
                (0, 0, {'operation_id': op_end.id, 'sequence': 20,
                        'x_allow_exit': True}),
            ],
            'x_daily_input_operation_id': op_start.id,
            'x_daily_output_operation_id': op_end.id,
            'x_workorder_input_operation_id': op_start.id,
        })
        StatLine = self.env['sn.wsd.route.section.stat']
        vals = {
            'route_id': route.id,
            'x_process_section': self._section('smt').id,
            'start_operation_id': op_start.id, 'end_operation_id': op_end.id,
        }
        StatLine.create(vals)
        with self.assertRaises(IntegrityError):
            with self.cr.savepoint():
                StatLine.create(vals)


@tagged('post_install', '-at_install')
class TestProcessDocument(TransactionCase):
    """工艺文件：工序编码同步、唯一约束、快速录入与跨单复制向导。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'P-PROCESS-DOC', 'is_storable': True,
        })
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 1,
        })
        cls.mo_target = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 1,
        })
        cls.doc_type = cls.env.ref('sn_wsd_mrp.doc_type_parameter_plan')
        Operation = cls.env['sn.wsd.operation']
        cls.op_smt = Operation.create({'name': 'SMT Program', 'code': 'SMTPRG'})
        cls.op_no_code = Operation.create({'name': 'Final Check'})
        cls.op_no_code.code = False

    def _create_doc(self, **values):
        return self.env['production.process.document'].create({
            'production_id': self.mo.id, 'type_id': self.doc_type.id, **values,
        })

    def _quick_entry(self, lines):
        wizard = self.env['production.process.doc.quick.entry.wizard'].create({
            'production_id': self.mo.id,
            'line_ids': [(0, 0, line) for line in lines],
        })
        return wizard, wizard.action_apply()

    def _copy_wizard(self, source, target, docs):
        wizard = self.env['production.process.doc.copy.wizard'].create({
            'source_production_id': source.id,
            'target_production_id': target.id,
            'line_ids': [(0, 0, {'source_document_id': doc.id}) for doc in docs],
        })
        return wizard.action_apply()

    def test_operation_code_sync_and_uniqueness(self):
        Doc = self.env['production.process.document']
        self.assertEqual(
            Doc.new({'production_id': self.mo.id,
                     'operation_id': self.op_smt.id}).route_operation_code,
            'SMTPRG')
        self.assertEqual(
            Doc.new({'production_id': self.mo.id,
                     'operation_id': self.op_no_code.id}).route_operation_code,
            'Final Check')
        self._create_doc(operation_id=self.op_smt.id)
        with self.assertRaises(IntegrityError):
            with self.cr.savepoint():
                self._create_doc(operation_id=self.op_smt.id)
        # different operations share the same document type on one MO
        self._create_doc(operation_id=self.op_no_code.id)

    def test_quick_entry_and_copy_wizards(self):
        Doc = self.env['production.process.document']
        software_type = self.env.ref('sn_wsd_mrp.doc_type_production_software')
        _, action = self._quick_entry([
            {'operation_id': self.op_smt.id, 'type_id': self.doc_type.id,
             'codes_text': 'PLAN-A, PLAN-B'},
            {'operation_id': self.op_smt.id, 'type_id': self.doc_type.id,
             'codes_text': 'PLAN-B\nPLAN-C'},
            {'operation_id': self.op_smt.id, 'type_id': software_type.id,
             'codes_text': 'SW-001'},
        ])
        docs = Doc.search([('production_id', '=', self.mo.id)])
        self.assertEqual(len(docs), 2)
        param_doc = docs.filtered(lambda d: d.type_id == self.doc_type)
        self.assertEqual(
            sorted(param_doc.code_ids.mapped('code')),
            ['PLAN-A', 'PLAN-B', 'PLAN-C'])
        self.assertEqual(action['tag'], 'display_notification')

        # append deduplicates existing codes
        _, action2 = self._quick_entry([{
            'operation_id': self.op_smt.id, 'type_id': self.doc_type.id,
            'codes_text': 'PLAN-C, PLAN-D',
        }])
        self.assertEqual(
            sorted(param_doc.code_ids.mapped('code')),
            ['PLAN-A', 'PLAN-B', 'PLAN-C', 'PLAN-D'])
        self.assertIn('1', action2['params']['message'])

        # copy creates on target, then re-copy with overlap appends cleanly
        copy_act = self._copy_wizard(self.mo, self.mo_target, param_doc)
        self.assertEqual(copy_act['tag'], 'display_notification')
        copied = Doc.search([('production_id', '=', self.mo_target.id)])
        self.assertEqual(len(copied), 1)
        self.assertEqual(copied.operation_id, self.op_smt)
        self.assertEqual(
            sorted(copied.code_ids.mapped('code')),
            ['PLAN-A', 'PLAN-B', 'PLAN-C', 'PLAN-D'])
        param_doc.code_ids = [(0, 0, {'code': 'PLAN-E'})]
        self._copy_wizard(self.mo, self.mo_target, param_doc)
        self.assertEqual(len(Doc.search([('production_id', '=', self.mo_target.id)])), 1)
        self.assertEqual(
            sorted(copied.code_ids.mapped('code')),
            ['PLAN-A', 'PLAN-B', 'PLAN-C', 'PLAN-D', 'PLAN-E'])
