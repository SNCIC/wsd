# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMrpProductionCancelCleanup(TransactionCase):
    """Requirement: cancelling (or deleting) a manufacturing order releases the
    SN resources it pre-allocated. Units that never passed a station are
    deleted so their SNs can be re-generated on a future order; units with an
    execution trace stay for traceability."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'CCL' + uuid4().hex[:6].upper()
        cls.product = cls.env['product.product'].create({
            'name': 'Cleanup Smart Meter FG',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Cleanup SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-SMT',
        })
        cls.wc_test = cls.env['mrp.workcenter'].create({
            'name': 'Cleanup FCT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-FCT',
        })
        cls.tpl_start = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-SMT', 'name': 'SMT Placement', 'node_type': 'start',
        })
        cls.tpl_test = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-FCT', 'name': 'FCT Functional Test', 'node_type': 'inspect',
        })
        # one station runs one operation: SMT and FCT get their own stations
        cls.wc.write({'operation_template_ids': [fields.Command.link(cls.tpl_start.id)]})
        cls.wc_test.write({'operation_template_ids': [fields.Command.link(cls.tpl_test.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Cleanup Serial Route',
            'code': f'RT-CCL-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_start = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_start.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.node_test = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_test.id,
            'code': 'FCT',
            'name': 'FCT Functional Test',
            'node_type': 'inspect',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_start.id,
            'to_node_id': cls.node_test.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

    def _create_mo(self, qty=5.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def test_01_cancel_removes_unused_units_and_resets_sn_mode(self):
        """Generate -> cancel: pristine units are gone, SN mode returns to
        dynamic, and the exact same SN range can be generated again."""
        mo = self._create_mo(qty=3.0)
        mo.action_generate_mes_units(
            unit_type='pcba', prefix='CCL', sn_start=101, sn_end=103, sn_padding=3)
        self.assertEqual(mo.mes_sn_mode, 'pre_assigned')
        self.assertEqual(len(mo.mes_unit_ids), 3)

        mo.action_cancel()

        self.assertEqual(mo.state, 'cancel')
        self.assertEqual(self.env['mes.unit'].search_count([('mo_id', '=', mo.id)]), 0)
        self.assertEqual(mo.mes_sn_mode, 'dynamic')

        # the freed range is immediately reusable on a fresh order
        mo2 = self._create_mo(qty=3.0)
        units2 = mo2.action_generate_mes_units(
            unit_type='pcba', prefix='CCL', sn_start=101, sn_end=103, sn_padding=3)
        self.assertEqual(len(units2), 3)

    def test_02_cancel_keeps_executed_units(self):
        """A unit that passed a station survives cancellation (with its pass
        log); its untouched siblings are removed."""
        mo = self._create_mo(qty=3.0)
        units = mo.action_generate_mes_units(
            unit_type='pcba', prefix='XCU', sn_start=1, sn_end=3, sn_padding=3)
        units[0].action_pass(self.node_start, self.wc, result='pass')
        executed = units[0]
        self.assertEqual(executed.state, 'in_progress')

        mo.action_cancel()

        remaining = self.env['mes.unit'].search([('mo_id', '=', mo.id)])
        self.assertEqual(remaining, executed)
        self.assertEqual(executed.state, 'in_progress')
        self.assertTrue(executed.pass_log_ids)
        # SN mode stays pre_assigned: the order still owns a live unit
        self.assertEqual(mo.mes_sn_mode, 'pre_assigned')

    def test_03_cancel_keeps_bound_units(self):
        """A unit whose external nameplate SN was bound cannot be deleted
        (SN pool line is ON DELETE RESTRICT): it stays, siblings go."""
        mo = self._create_mo(qty=2.0)
        units = mo.action_generate_mes_units(
            unit_type='pcba', prefix='BCU', sn_start=1, sn_end=2, sn_padding=3)
        bound = units[0]
        bound.action_bind_external_sn(f'{self.uniq}-NP-0001')

        mo.action_cancel()

        remaining = self.env['mes.unit'].search([('mo_id', '=', mo.id)])
        self.assertEqual(remaining, bound)
        self.assertEqual(bound.external_sn, f'{self.uniq}-NP-0001')

    def test_04_cancel_deletes_panel_groups_together(self):
        """A pristine panel plus its pristine boards is deleted as a whole."""
        mo = self._create_mo(qty=1.0)
        panel = self.env['mes.unit'].create({
            'sn': f'{self.uniq}-PNL-1',
            'unit_type': 'panel',
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        })
        for idx in (1, 2):
            self.env['mes.unit'].create({
                'sn': f'{self.uniq}-PNL-1-{idx}',
                'unit_type': 'pcba',
                'parent_id': panel.id,
                'mo_id': mo.id,
                'product_id': self.product.id,
                'route_id': self.route.id,
                'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
            })

        mo.action_cancel()

        self.assertEqual(
            self.env['mes.unit'].search_count([('mo_id', '=', mo.id)]), 0)

    def test_05_cancel_keeps_panel_group_when_one_board_is_frozen(self):
        """A frozen board keeps its whole panel group alive on cancellation."""
        mo = self._create_mo(qty=1.0)
        panel = self.env['mes.unit'].create({
            'sn': f'{self.uniq}-PNL-2',
            'unit_type': 'panel',
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        })
        self.env['mes.unit'].create({
            'sn': f'{self.uniq}-PNL-2-1',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        })
        frozen_child = self.env['mes.unit'].create({
            'sn': f'{self.uniq}-PNL-2-2',
            'unit_type': 'pcba',
            'parent_id': panel.id,
            'is_frozen': True,
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        })

        mo.action_cancel()

        remaining = self.env['mes.unit'].search([('mo_id', '=', mo.id)])
        self.assertEqual(remaining, panel | frozen_child | panel.child_ids)

    def test_06_cancel_releases_assigned_sn_pool_lines(self):
        """SN pool codes assigned to the order but never bound are released
        back to available when the order is cancelled."""
        if 'mes.sn.pool.line' not in self.env:
            self.skipTest('mes_barcode_label is not installed')
        pool = self.env['mes.sn.pool'].create({
            'name': f'Pool {self.uniq}',
            'code': f'POOL-{self.uniq}',
        })
        lines = pool.action_import_lines([f'{self.uniq}-POOL-1', f'{self.uniq}-POOL-2'])
        mo = self._create_mo(qty=1.0)
        pool.action_allocate(count=2, mo=mo)
        self.assertEqual(lines.mapped('state'), ['assigned', 'assigned'])

        mo.action_cancel()

        self.assertEqual(lines.mapped('state'), ['available', 'available'])
        self.assertFalse(any(lines.mapped('mo_id')))

    def test_07_unlink_draft_mo_cascades_unused_units(self):
        """Deleting a draft order that only generated units succeeds and takes
        the units with it (instead of dying on the raw FK restrict)."""
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 2.0,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_generate_mes_units(
            unit_type='pcba', prefix='DLT', sn_start=1, sn_end=2, sn_padding=3)
        self.assertEqual(mo.state, 'draft')

        mo.unlink()

        self.assertFalse(mo.exists())
        self.assertEqual(
            self.env['mes.unit'].search_count([('mo_id', '=', mo.id)]), 0)

    def test_08_unlink_mo_with_executed_units_blocked(self):
        """Deleting an order whose units executed raises a readable error
        pointing at cancellation; the data is untouched."""
        mo = self._create_mo(qty=1.0)
        unit = mo.action_generate_mes_units(
            unit_type='pcba', prefix='UBL', sn_start=1, sn_end=1, sn_padding=3)
        unit.action_pass(self.node_start, self.wc, result='pass')
        mo.action_cancel()

        with self.assertRaises(UserError):
            mo.unlink()

        self.assertTrue(mo.exists())
        self.assertTrue(unit.exists())

    def test_09_cleanup_action_on_pre_existing_cancelled_order(self):
        """The manual entry point cleans orders that were cancelled before the
        automatic hook existed."""
        mo = self._create_mo(qty=2.0)
        mo.action_generate_mes_units(
            unit_type='pcba', prefix='OLD', sn_start=1, sn_end=2, sn_padding=3)
        mo.action_cancel()
        # simulate the legacy behaviour: bring the units back
        mo.write({'mes_sn_mode': 'pre_assigned'})
        self.env['mes.unit'].create([{
            'sn': f'{self.uniq}-OLD-1',
            'unit_type': 'pcba',
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        }, {
            'sn': f'{self.uniq}-OLD-2',
            'unit_type': 'pcba',
            'mo_id': mo.id,
            'product_id': self.product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_start.id])],
        }])

        mo.action_cleanup_mes_units()

        self.assertEqual(
            self.env['mes.unit'].search_count([('mo_id', '=', mo.id)]), 0)
        self.assertEqual(mo.mes_sn_mode, 'dynamic')
