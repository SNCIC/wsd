# Part of Odoo. See LICENSE file for full copyright and licensing details.

from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesErpSyncCron(TransactionCase):
    """Requirement: ir.cron auto write-back every 30 minutes scanning open MOs
    with MES routes, aggregating unsynced done/scrapped units, choosing
    partial/complete_mo sync mode, and isolating per-MO failures."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'CRN' + uuid4().hex[:6].upper()
        cls.product = cls.env['product.product'].create({
            'name': 'Cron Sync Smart Meter',
            'type': 'consu',
            'is_storable': True,
        })
        cls.component = cls.env['product.product'].create({
            'name': 'Cron Sync Capacitor',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.component.id,
                    'product_qty': 2.0,
                }),
            ],
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'Cron SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-SMT',
        })
        cls.wc_fct = cls.env['mrp.workcenter'].create({
            'name': 'Cron FCT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-FCT',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Cron Sync Route',
            'code': f'RT-CRN-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'workcenter_ids': [fields.Command.set([cls.wc_smt.id])],
        })
        cls.node_fct = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'FCT',
            'name': 'FCT Test',
            'node_type': 'inspect',
            'workcenter_ids': [fields.Command.set([cls.wc_fct.id])],
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_smt.id, 'to_node_id': cls.node_fct.id, 'condition_type': 'pass'},
        ])
        cls.route.action_activate()

    def _create_mo(self, qty=2.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
        })
        mo.action_confirm()
        return mo

    def _complete_units(self, mo, count):
        units = mo.action_generate_mes_units(unit_type='pcba', qty=count)
        for unit in units:
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')
            unit.action_pass(self.node_fct, self.wc_fct, result='pass')
            self.assertEqual(unit.state, 'done')
        return units

    def test_01_cron_record_loaded_but_disabled(self):
        """The cron data record is loaded and keeps its schedule, but the auto
        sync stays off: the ERP posting is a manual finished-goods receipt now."""
        cron = self.env.ref('mes_core.ir_cron_mes_erp_auto_sync')
        self.assertTrue(cron.name)
        self.assertFalse(cron.active)
        self.assertEqual(cron.interval_number, 30)
        self.assertEqual(cron.interval_type, 'minutes')
        self.assertEqual(cron.state, 'code')
        self.assertIn('_cron_auto_sync_to_erp', cron.code)
        self.assertFalse('numbercall' in cron._fields)  # Odoo 19: deprecated field must not be set

    def test_02_cron_completes_mo_when_order_qty_reached(self):
        """All units finished -> sync_mode complete_mo and the ERP MO is closed."""
        mo = self._create_mo(qty=2.0)
        units = self._complete_units(mo, 2)

        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()

        batch = self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertTrue(batch)
        self.assertEqual(batch.sync_mode, 'complete_mo')
        self.assertEqual(batch.state, 'synced')
        self.assertEqual(mo.state, 'done')
        self.assertTrue(all(units.mapped('synced_to_erp')))
        self.assertTrue(all(u.sync_batch_id == batch for u in units))

        # Second cron run is a no-op for the closed MO (state done is excluded)
        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        self.assertEqual(
            len(self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo.id)])),
            1,
        )

    def test_03_cron_partial_sync_below_order_qty(self):
        """Only part of the order finished -> sync_mode partial, MO stays open,
        and a later run syncs the remainder."""
        mo = self._create_mo(qty=3.0)
        done = self._complete_units(mo, 1)

        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        batch1 = self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertEqual(batch1.sync_mode, 'partial')
        self.assertEqual(batch1.state, 'synced')
        self.assertTrue(all(done.mapped('synced_to_erp')))
        self.assertIn(mo.state, ('confirmed', 'progress'))  # MO stays open for the rest
        self.assertEqual(mo.qty_producing, 1.0)

        # Finish the remaining units; next cron run completes the MO
        self._complete_units(mo, 2)
        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        self.assertEqual(mo.state, 'done')
        self.assertEqual(mo.mes_done_unit_count, 3)

    def test_04_cron_isolates_failing_mo_without_blocking_others(self):
        """A crashing MO is logged and rolled back while other MOs still sync."""
        mo_ok = self._create_mo(qty=1.0)
        self._complete_units(mo_ok, 1)
        mo_bad = self._create_mo(qty=1.0)
        self._complete_units(mo_bad, 1)

        batch_model = self.env['mes.erp.sync.batch']
        original = type(batch_model).action_sync_to_erp

        def _explode(self):
            if self.mo_id == mo_bad:
                raise UserError('Injected sync failure')
            return original(self)

        with patch.object(type(batch_model), 'action_sync_to_erp', _explode):
            batch_model._cron_auto_sync_to_erp()

        # The healthy MO is fully synced
        batch_ok = self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo_ok.id)], limit=1)
        self.assertTrue(batch_ok)
        self.assertEqual(batch_ok.state, 'synced')
        self.assertEqual(mo_ok.state, 'done')

        # The failing MO is rolled back entirely (savepoint isolation) and stays open
        self.assertFalse(self.env['mes.erp.sync.batch'].search_count([('mo_id', '=', mo_bad.id)]))
        self.assertEqual(mo_bad.state, 'confirmed')
        self.assertFalse(any(mo_bad.mes_unit_ids.mapped('synced_to_erp')))
        # Units are untouched and can be retried by the next cron run
        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        self.assertEqual(mo_bad.state, 'done')

    def test_05_cron_skips_mos_without_unsynced_work(self):
        """MOs with an MES route but no unsynced finished units are skipped
        without creating empty batches."""
        mo = self._create_mo(qty=2.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        for unit in units:
            unit.action_pass(self.node_smt, self.wc_smt, result='pass')

        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        self.assertFalse(self.env['mes.erp.sync.batch'].search_count([('mo_id', '=', mo.id)]))

    def test_06_cron_syncs_terminal_batch_reports_when_no_sn_units(self):
        """MOs without SN units fall back to terminal batch_report work reports."""
        batch_route = self.env['mes.route'].create({
            'name': 'Cron Batch Route',
            'code': f'RT-CRNBATCH-{self.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        node_b1 = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 10,
            'code': 'CB1',
            'name': 'Batch Molding',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([self.wc_smt.id])],
        })
        node_b2 = self.env['mes.route.node'].create({
            'route_id': batch_route.id,
            'sequence': 20,
            'code': 'CB2',
            'name': 'Batch Pack',
            'node_type': 'pack',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([self.wc_fct.id])],
        })
        self.env['mes.route.edge'].create([
            {'route_id': batch_route.id, 'from_node_id': node_b1.id, 'to_node_id': node_b2.id, 'condition_type': 'pass'},
        ])
        batch_route.action_activate()

        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 10.0,
            'bom_id': self.bom.id,
            'mes_route_id': batch_route.id,
        })
        mo.action_confirm()
        rep = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': node_b2.id,
            'workcenter_id': self.wc_fct.id,
            'report_type': 'normal',
            'qty_good': 10.0,
        })
        rep.action_confirm()

        self.env['mes.erp.sync.batch']._cron_auto_sync_to_erp()
        batch = self.env['mes.erp.sync.batch'].search([('mo_id', '=', mo.id)], limit=1)
        self.assertTrue(batch)
        self.assertEqual(batch.sync_mode, 'complete_mo')
        self.assertEqual(batch.state, 'synced')
        self.assertEqual(mo.state, 'done')
        self.assertTrue(rep.synced_to_erp)
