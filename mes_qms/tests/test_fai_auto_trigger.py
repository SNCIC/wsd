# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestFaiAutoTrigger(TransactionCase):
    """FAI inspections created automatically from the FAI SIP (qms.spec
    auto_trigger) when the first unit of a changed-over product passes a
    station, plus the manual redo path (Trigger FAI)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['qms.spec'].search([]).write({'active': False})
        cls.company = cls.env.company

        cls.categ = cls.env['product.category'].create({
            'name': 'FAI Auto Trigger Electronics',
        })
        cls.fg_product_a = cls.env['product.product'].create({
            'name': 'FAI Auto Meter A',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.categ.id,
        })
        cls.fg_product_b = cls.env['product.product'].create({
            'name': 'FAI Auto Meter B',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.categ.id,
        })

        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'FAI Auto SMT Line',
            'wc_type': 'station',
            'station_code': 'FAI-SMT-01',
        })
        cls.wc_batch = cls.env['mrp.workcenter'].create({
            'name': 'FAI Auto Batch Station',
            'wc_type': 'station',
            'station_code': 'FAI-BATCH-01',
        })

        cls.uniq = 'FAI' + uuid4().hex[:6].upper()
        cls.route = cls.env['mes.route'].create({
            'name': 'FAI Auto Route',
            'code': 'RT-FAI-AUTO-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': f'SMT-{cls.uniq}',
            'name': 'SMT Placement',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_smt.id])],
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_smt.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.tpl_batch = cls.env['mes.operation.template'].create({
            'code': f'DIP_BATCH-{cls.uniq}',
            'name': 'DIP Batch Station',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_batch.id])],
        })
        cls.node_batch = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl_batch.id,
            'code': 'DIP_BATCH',
            'name': 'DIP Batch Station',
            'node_type': 'normal',
            'track_mode': 'batch_report',
        })
        activate_routes(cls.route)

    def _make_mo(self, product):
        mo = self.env['mrp.production'].create({
            'product_id': product.id,
            'product_qty': 100.0,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _make_fai_spec(self, product, auto=True):
        return self.env['qms.spec'].create({
            'name': 'FAI SIP %s' % product.name,
            'code': 'SIP-FAI-%s' % ('ON-' if auto else 'OFF-') + product.name.replace(' ', ''),
            'stage': 'fai',
            'product_id': product.id,
            'auto_trigger': auto,
            'fai_allowed_qty': 2,
            'item_ids': [fields.Command.create({
                'code': 'FAI-DIM-01',
                'name': 'First Article Key Dimension',
            })],
        })

    def _judge_pass(self, inspection):
        inspection.line_ids.write({'pass_fail_val': 'pass'})
        inspection.action_submit_result()

    def _wc_fais(self, wc):
        return self.env['qms.inspection'].search([
            ('stage', '=', 'fai'),
            ('workcenter_id', '=', wc.id),
        ])

    # ------------------------------------------------------------------
    # Auto window: first unit of a changed-over product
    # ------------------------------------------------------------------
    def test_10_auto_trigger_opens_window_on_first_pass(self):
        spec = self._make_fai_spec(self.fg_product_a, auto=True)
        mo = self._make_mo(self.fg_product_a)
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='FAI-A', qty=4)

        self.assertEqual(self.wc_smt.fai_status, 'not_required')
        units[0].action_pass(self.node_smt, self.wc_smt, result='pass')

        self.assertEqual(self.wc_smt.fai_status, 'pending')
        fai = self.wc_smt.fai_inspection_id
        self.assertEqual(fai.stage, 'fai')
        self.assertEqual(fai.product_id, self.fg_product_a)
        self.assertEqual(fai.mo_id, mo)
        self.assertEqual(fai.node_id, self.node_smt)
        self.assertEqual(fai.workcenter_id, self.wc_smt)
        self.assertEqual(fai.spec_id, spec)
        self.assertEqual(fai.total_qty, 2)  # window = SIP first-article qty
        self.assertEqual(len(fai.line_ids), 1)  # SIP check items loaded
        self.assertEqual(self.wc_smt.fai_pass_count, 1)
        self.assertIn(units[0], fai.unit_ids)  # first-article SN tracked

        # Double trigger while the window is open is a no-op
        self.assertEqual(self.wc_smt.action_trigger_fai(mo=mo, node=self.node_smt), fai)
        self.assertEqual(self.wc_smt.fai_pass_count, 1)

        # Second unit fills the window (SIP first-article qty = 2)
        units[1].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_pass_count, 2)
        self.assertIn(units[1], fai.unit_ids)

        # Window exhausted -> hard block until the verdict
        with self.assertRaises(UserError):
            units[2].action_pass(self.node_smt, self.wc_smt, result='pass')

        # Judged PASS -> station unlocks, mass production flows
        self._judge_pass(fai)
        self.assertEqual(fai.result, 'pass')
        self.assertEqual(self.wc_smt.fai_status, 'passed')
        self.assertEqual(self.wc_smt.fai_pass_count, 0)
        res = units[2].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

    def test_11_same_product_next_mo_not_retriggered(self):
        self._make_fai_spec(self.fg_product_a, auto=True)
        mo = self._make_mo(self.fg_product_a)
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='FAI-SP', qty=2)
        units[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        fai = self.wc_smt.fai_inspection_id
        self._judge_pass(fai)
        self.assertEqual(self.wc_smt.fai_status, 'passed')

        # Next MO of the SAME product: no changeover, no new first article
        mo_next = self._make_mo(self.fg_product_a)
        units_next = mo_next.action_generate_mes_units(unit_type='pcba', prefix='FAI-SP2', qty=1)
        units_next[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_status, 'passed')
        self.assertEqual(self.wc_smt.fai_inspection_id, fai)
        self.assertEqual(len(self._wc_fais(self.wc_smt)), 1)

    def test_12_changeover_reopens_window_for_new_product(self):
        spec_a = self._make_fai_spec(self.fg_product_a, auto=True)
        spec_b = self._make_fai_spec(self.fg_product_b, auto=True)
        mo_a = self._make_mo(self.fg_product_a)
        units_a = mo_a.action_generate_mes_units(unit_type='pcba', prefix='FAI-CA', qty=1)
        units_a[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        fai_a = self.wc_smt.fai_inspection_id
        self.assertEqual(fai_a.spec_id, spec_a)
        self._judge_pass(fai_a)

        # Changeover: a new product's first unit reopens the window
        mo_b = self._make_mo(self.fg_product_b)
        units_b = mo_b.action_generate_mes_units(unit_type='pcba', prefix='FAI-CB', qty=1)
        units_b[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        fai_b = self.wc_smt.fai_inspection_id
        self.assertNotEqual(fai_b, fai_a)
        self.assertEqual(self.wc_smt.fai_status, 'pending')
        self.assertEqual(self.wc_smt.fai_pass_count, 1)
        self.assertEqual(fai_b.product_id, self.fg_product_b)
        self.assertEqual(fai_b.spec_id, spec_b)
        self.assertEqual(len(self._wc_fais(self.wc_smt)), 2)

    def test_13_open_window_absorbs_cross_mo_units(self):
        """One window at a time: while pending, another MO's unit does not
        re-trigger -- it simply counts toward the open window."""
        self._make_fai_spec(self.fg_product_a, auto=True)
        self._make_fai_spec(self.fg_product_b, auto=True)
        mo_a = self._make_mo(self.fg_product_a)
        units_a = mo_a.action_generate_mes_units(unit_type='pcba', prefix='FAI-WA', qty=1)
        units_a[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        fai_a = self.wc_smt.fai_inspection_id

        mo_b = self._make_mo(self.fg_product_b)
        units_b = mo_b.action_generate_mes_units(unit_type='pcba', prefix='FAI-WB', qty=1)
        units_b[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_inspection_id, fai_a)
        self.assertEqual(self.wc_smt.fai_pass_count, 2)
        self.assertEqual(len(self._wc_fais(self.wc_smt)), 1)

    # ------------------------------------------------------------------
    # No auto gate -> the manual flow stays untouched
    # ------------------------------------------------------------------
    def test_14_no_auto_spec_keeps_flow_manual(self):
        mo = self._make_mo(self.fg_product_a)
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='FAI-MAN', qty=2)

        # No SIP at all
        units[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_status, 'not_required')
        self.assertFalse(self.wc_smt.fai_inspection_id)

        # SIP without the auto flag
        self._make_fai_spec(self.fg_product_a, auto=False)
        units[1].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_status, 'not_required')
        self.assertFalse(self._wc_fais(self.wc_smt))

    # ------------------------------------------------------------------
    # FAIL verdict and the manual redo (Trigger FAI)
    # ------------------------------------------------------------------
    def test_15_fail_locks_station_then_manual_redo(self):
        self._make_fai_spec(self.fg_product_a, auto=True)
        mo = self._make_mo(self.fg_product_a)
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='FAI-FAIL', qty=3)
        units[0].action_pass(self.node_smt, self.wc_smt, result='pass')
        fai = self.wc_smt.fai_inspection_id

        fai.line_ids.write({'pass_fail_val': 'fail'})
        fai.action_submit_result()
        self.assertEqual(fai.result, 'fail')
        self.assertEqual(self.wc_smt.fai_status, 'failed')
        self.assertTrue(fai.ncr_id)
        with self.assertRaises(UserError):
            units[1].action_pass(self.node_smt, self.wc_smt, result='pass')

        # QA redo is a deliberate action, never automatic
        redo = self.wc_smt.action_trigger_fai(mo=mo, node=self.node_smt)
        self.assertNotEqual(redo, fai)
        self.assertEqual(self.wc_smt.fai_status, 'pending')
        self.assertEqual(self.wc_smt.fai_pass_count, 0)
        res = units[1].action_pass(self.node_smt, self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(self.wc_smt.fai_pass_count, 1)

    # ------------------------------------------------------------------
    # Batch-report stations: the first report IS the first-article batch
    # ------------------------------------------------------------------
    def test_16_batch_report_first_report_opens_fai_gate(self):
        """A batch station's first report confirms and opens the FAI window;
        every later report is blocked until the verdict is judged."""
        self._make_fai_spec(self.fg_product_a, auto=True)
        mo = self._make_mo(self.fg_product_a)

        def _report_vals():
            return {
                'mo_id': mo.id,
                'node_id': self.node_batch.id,
                'workcenter_id': self.wc_batch.id,
                'report_type': 'normal',
                'qty_good': 50.0,
                'qty_ng': 0.0,
            }

        first = self.env['mes.work.report'].create(_report_vals())
        first.action_confirm()
        self.assertEqual(first.state, 'confirmed')
        self.assertEqual(self.wc_batch.fai_status, 'pending')
        fai = self.wc_batch.fai_inspection_id
        self.assertEqual(fai.stage, 'fai')
        self.assertEqual(fai.state, 'draft')

        second = self.env['mes.work.report'].create(_report_vals())
        with self.assertRaises(UserError):
            second.action_confirm()
        self.assertEqual(second.state, 'draft')

        self._judge_pass(fai)
        second.action_confirm()
        self.assertEqual(second.state, 'confirmed')

    # ------------------------------------------------------------------
    # An empty first article must never unlock the station
    # ------------------------------------------------------------------
    def test_17_empty_fai_cannot_be_judged(self):
        mo = self._make_mo(self.fg_product_a)
        fai = self.wc_smt.action_trigger_fai(mo=mo, node=self.node_smt)
        self.assertFalse(fai.line_ids)
        with self.assertRaises(UserError):
            fai.action_submit_result()
        self.assertEqual(fai.state, 'draft')
        self.assertEqual(self.wc_smt.fai_status, 'pending')
