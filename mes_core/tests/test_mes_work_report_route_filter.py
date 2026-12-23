# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesWorkReportRouteFilter(TransactionCase):
    """One product, one route: the work report follows the route of its
    manufacturing order — the node must belong to that route, and the
    node's work center list only defaults the selection (any station stays
    reportable)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WR' + uuid4().hex[:6].upper()
        cls.product_a = cls.env['product.product'].create({
            'name': 'Route Filter Product A',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product_b = cls.env['product.product'].create({
            'name': 'Route Filter Product B',
            'type': 'consu',
            'is_storable': True,
        })
        # product without any route binding: its MO stays routeless
        cls.product_c = cls.env['product.product'].create({
            'name': 'Route Filter Product C (Routeless)',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_a = cls.env['mrp.workcenter'].create({
            'name': 'Route Filter Station A',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-A',
        })
        cls.wc_b = cls.env['mrp.workcenter'].create({
            'name': 'Route Filter Station B',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-B',
        })
        cls.wc_free = cls.env['mrp.workcenter'].create({
            'name': 'Route Filter Station Free',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-FREE',
        })
        # route A: batch node bound to station A (+ unbound spare node)
        cls.route_a = cls.env['mes.route'].create({
            'name': 'Route Filter Route A',
            'code': f'RT-WRA-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product_a.id])],
        })
        cls.node_a = cls.env['mes.route.node'].create({
            'route_id': cls.route_a.id,
            'sequence': 10,
            'code': 'OP-A',
            'name': 'Route A Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_a.id, cls.wc_free.id])],
        })
        cls.node_a_free = cls.env['mes.route.node'].create({
            'route_id': cls.route_a.id,
            'sequence': 20,
            'code': 'OP-A-FREE',
            'name': 'Route A Unbound Operation',
            'node_type': 'normal',
            'track_mode': 'batch_report',
        })
        # route B: belongs to product B only
        cls.route_b = cls.env['mes.route'].create({
            'name': 'Route Filter Route B',
            'code': f'RT-WRB-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product_b.id])],
        })
        cls.node_b = cls.env['mes.route.node'].create({
            'route_id': cls.route_b.id,
            'sequence': 10,
            'code': 'OP-B',
            'name': 'Route B Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
        })
        cls.route_a.action_activate()
        cls.route_b.action_activate()

    def _create_mo(self, product, route, qty=10.0):
        mo = self.env['mrp.production'].create({
            'product_id': product.id,
            'product_qty': qty,
            'mes_route_id': route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def test_01_route_brought_out_from_mo(self):
        """Selecting the order carries its route on the report."""
        mo = self._create_mo(self.product_a, self.route_a)
        rep = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_a.id,
            'workcenter_id': self.wc_a.id,
            'report_type': 'normal',
            'qty_good': 1.0,
        })
        self.assertEqual(rep.route_id, self.route_a)

    def test_02_node_from_other_route_rejected(self):
        """A node that belongs to another product's route cannot be reported
        (guards API calls / imports that bypass the filtered dropdown)."""
        mo = self._create_mo(self.product_a, self.route_a)
        with self.assertRaisesRegex(ValidationError, 'does not belong to route'):
            self.env['mes.work.report'].create({
                'mo_id': mo.id,
                'node_id': self.node_b.id,
                'workcenter_id': self.wc_a.id,
                'report_type': 'normal',
                'qty_good': 1.0,
            })

    def test_03_mo_without_route_rejected(self):
        """Reporting on an order without an MES route is a clear error, not a
        free node choice. The product carries no route binding and two active
        routes exist, so no default route can be auto-assigned."""
        mo = self.env['mrp.production'].create({
            'product_id': self.product_c.id,
            'product_qty': 5.0,
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        self.assertFalse(mo.mes_route_id)
        with self.assertRaisesRegex(ValidationError, 'has no MES Route'):
            self.env['mes.work.report'].create({
                'mo_id': mo.id,
                'node_id': self.node_a.id,
                'workcenter_id': self.wc_a.id,
                'report_type': 'normal',
                'qty_good': 1.0,
            })

    def test_04_node_workcenters_default_selection(self):
        """The node's work center list only defaults the selection: switching
        to a node with defaults brings out its first station, an unbound node
        keeps the current choice, and any station stays reportable."""
        mo = self._create_mo(self.product_a, self.route_a)
        rep = self.env['mes.work.report'].new({
            'mo_id': mo.id,
            'node_id': self.node_a_free.id,
            'workcenter_id': self.wc_b.id,
            'report_type': 'normal',
            'qty_good': 1.0,
        })
        # node_a defaults to [wc_a, wc_free]: switching nodes brings out wc_a
        rep.node_id = self.node_a
        rep._onchange_node_id()
        self.assertEqual(rep.workcenter_id, self.wc_a)
        # an unbound node leaves the current work center untouched
        rep.node_id = self.node_a_free
        rep._onchange_node_id()
        self.assertEqual(rep.workcenter_id, self.wc_a)
        # a station outside the node's list stays reportable (no restriction)
        rep2 = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_a.id,
            'workcenter_id': self.wc_b.id,
            'report_type': 'normal',
            'qty_good': 1.0,
        })
        self.assertEqual(rep2.workcenter_id, self.wc_b)

    def test_05_onchange_mo_drops_foreign_node(self):
        """Switching the order drops a node that belongs to the previous
        order's route."""
        mo_a = self._create_mo(self.product_a, self.route_a)
        mo_b = self._create_mo(self.product_b, self.route_b)
        rep = self.env['mes.work.report'].new({
            'mo_id': mo_a.id,
            'node_id': self.node_a.id,
            'workcenter_id': self.wc_a.id,
        })
        rep.mo_id = mo_b
        rep._onchange_mo_id()
        self.assertFalse(rep.node_id)

    def test_06_onchange_mo_keeps_matching_node(self):
        """A node that still belongs to the new order's route survives the
        order switch (e.g. same route, different order)."""
        mo_1 = self._create_mo(self.product_a, self.route_a)
        mo_2 = self._create_mo(self.product_a, self.route_a)
        rep = self.env['mes.work.report'].new({
            'mo_id': mo_1.id,
            'node_id': self.node_a.id,
            'workcenter_id': self.wc_a.id,
        })
        rep.mo_id = mo_2
        rep._onchange_mo_id()
        self.assertEqual(rep.node_id, self.node_a)
        self.assertEqual(rep.workcenter_id, self.wc_a)
