# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesWorkReportCreateAndConfirm(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'UI Fix PCBA', 'type': 'consu', 'is_storable': True,
        })
        component = cls.env['product.product'].create({
            'name': 'UI Fix Component', 'type': 'consu', 'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({'product_id': component.id, 'product_qty': 1.0})],
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'UI Fix Station', 'wc_type': 'station', 'station_code': 'ST-UIFIX-01',
        })
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': 'UIF-UIFIX', 'name': 'UI Fix Node', 'node_type': 'start',
        })
        cls.wc.write({'operation_template_ids': [fields.Command.link(cls.tpl.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'UI Fix Route', 'code': 'RT-UIFIX', 'version': '1.0', 'default_track_mode': 'sn_pass',
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id, 'sequence': 10, 'template_id': cls.tpl.id,
            'code': 'UIFIX', 'name': 'UI Fix Node', 'node_type': 'start',
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 10.0,
            'bom_id': cls.bom.id, 'mes_route_id': cls.route.id,
 # MO confirmation requires a planned start (mes_core)
 'date_start': fields.Datetime.now(),
        })
        cls.mo.action_confirm()
        cls.operator = cls.env['res.users'].create({
            'name': 'UI Fix Operator', 'login': 'ui_fix_operator', 'email': 'ui_fix_op@example.com',
            'group_ids': [fields.Command.set([cls.env.ref('mes_core.mes_core_group_user').id])],
        })

    def _vals(self, **kw):
        vals = {
            'mo_id': self.mo.id, 'node_id': self.node.id, 'workcenter_id': self.wc.id,
            'report_type': 'normal', 'shift': 'day', 'qty_good': 5.0, 'qty_ng': 1.0,
        }
        vals.update(kw)
        return vals

    def _count(self):
        return self.env['mes.work.report'].with_context(active_test=False).search_count([])

    def test_01_success(self):
        before = self._count()
        res = self.env['mes.work.report'].action_create_and_confirm(self._vals())
        self.assertEqual(self._count(), before + 1)
        self.assertEqual(res['state'], 'confirmed')
        self.assertEqual(self.env['mes.work.report'].browse(res['id']).state, 'confirmed')

    def test_02_overreport_rolls_back(self):
        before = self._count()
        with self.assertRaises(UserError):
            self.env['mes.work.report'].action_create_and_confirm(
                self._vals(report_type='rework', qty_good=3.0, qty_scrap=0.0, qty_ng=0.0))
        self.assertEqual(self._count(), before)

    def test_03_empty_qty_rolls_back(self):
        before = self._count()
        with self.assertRaises(UserError):
            self.env['mes.work.report'].action_create_and_confirm(
                self._vals(qty_good=0.0, qty_ng=0.0))
        self.assertEqual(self._count(), before)

    def test_04_fai_block_rolls_back(self):
        if 'fai_status' not in self.env['mrp.workcenter']._fields:
            self.skipTest('mes_qms not installed')
        self.wc.fai_status = 'pending'
        before = self._count()
        with self.assertRaises(UserError):
            self.env['mes.work.report'].action_create_and_confirm(self._vals())
        self.assertEqual(self._count(), before)

    def test_05_andon_lock_rolls_back(self):
        if 'locked_by_quality' not in self.env['mrp.workcenter']._fields:
            self.skipTest('mes_qms not installed')
        self.wc.write({'locked_by_quality': True, 'quality_lock_reason': 'UI fix test'})
        before = self._count()
        with self.assertRaises(UserError):
            self.env['mes.work.report'].action_create_and_confirm(self._vals())
        self.assertEqual(self._count(), before)

    def test_06_operator_can_call(self):
        Report = self.env['mes.work.report'].with_user(self.operator)
        res = Report.action_create_and_confirm(self._vals())
        self.assertEqual(res['state'], 'confirmed')
        before = self._count()
        with self.assertRaises(UserError):
            Report.action_create_and_confirm(self._vals(qty_good=0.0, qty_ng=0.0))
        self.assertEqual(self._count(), before)
