# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, freeze_time, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesReworkRelease(TransactionCase):
    """Rework release launchpad: circle the on-line units (in_progress, never
    done / ng / in_repair / scrapped -- finished units come back through a
    separate planner-opened rework order) of an order that passed the defect
    trigger station, send the whole batch back to an upstream return node with
    a batch repair order as voucher, and pay the re-run stations at the normal
    node price."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'RWR' + uuid4().hex[:6].upper()
        cls.product = cls.env['product.product'].create({
            'name': 'Rework Release Meter',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_a = cls.env['mrp.workcenter'].create({
            'name': 'Rework Release Station A',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-A',
        })
        cls.wc_b = cls.env['mrp.workcenter'].create({
            'name': 'Rework Release Station B',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-B',
        })
        cls.wc_c = cls.env['mrp.workcenter'].create({
            'name': 'Rework Release Station C',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-C',
        })
        cls.wc_d = cls.env['mrp.workcenter'].create({
            'name': 'Rework Release Station D',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-D',
        })
        cls.wc_e = cls.env['mrp.workcenter'].create({
            'name': 'Rework Release Station E',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-E',
        })
        cls.defect = cls.env['mes.defect.code'].create({
            'code': f'{cls.uniq}-01',
            'name': 'Rework Release Test Defect',
            'category': 'smt',
        })
        # Serial route A -> B -> C -> D -> E (C is the defect trigger station,
        # B the rework return station, E the terminal station)
        cls.tpl = {}
        for suffix, name, node_type, wc in [
            ('A', 'Operation A', 'start', cls.wc_a),
            ('B', 'Operation B', 'normal', cls.wc_b),
            ('C', 'Operation C', 'inspect', cls.wc_c),
            ('D', 'Operation D', 'normal', cls.wc_d),
            ('E', 'Operation E', 'normal', cls.wc_e),
        ]:
            cls.tpl[suffix] = cls.env['mes.operation.template'].create({
                'code': f'{cls.uniq}-RW-{suffix}',
                'name': name,
                'node_type': node_type,
            })
            wc.write({'operation_template_ids': [fields.Command.link(cls.tpl[suffix].id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Rework Release Route',
            'code': f'RT-RWR-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_a = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl['A'].id,
            'code': 'RW-A',
            'name': 'Operation A',
            'node_type': 'start',
        })
        cls.node_b = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl['B'].id,
            'code': 'RW-B',
            'name': 'Operation B',
            'node_type': 'normal',
        })
        cls.node_c = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl['C'].id,
            'code': 'RW-C',
            'name': 'Operation C',
            'node_type': 'inspect',
        })
        cls.node_d = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 40,
            'template_id': cls.tpl['D'].id,
            'code': 'RW-D',
            'name': 'Operation D',
            'node_type': 'normal',
        })
        cls.node_e = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 50,
            'template_id': cls.tpl['E'].id,
            'code': 'RW-E',
            'name': 'Operation E',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_a.id, 'to_node_id': cls.node_b.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_b.id, 'to_node_id': cls.node_c.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_c.id, 'to_node_id': cls.node_d.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_d.id, 'to_node_id': cls.node_e.id, 'condition_type': 'pass'},
        ])
        activate_routes(cls.route)
        cls.chain = (
            (cls.node_a, cls.wc_a),
            (cls.node_b, cls.wc_b),
            (cls.node_c, cls.wc_c),
            (cls.node_d, cls.wc_d),
            (cls.node_e, cls.wc_e),
        )

    def _create_mo(self, qty=4.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _units(self, mo, count):
        # default SN prefix is derived from the MO name: no collision between
        # the orders created inside one test
        return mo.action_generate_mes_units(unit_type='pcba', qty=count).sorted('id')

    def _pass_upto(self, unit, node):
        """Push a unit through the route from the start up to and including ``node``."""
        for step_node, wc in self.chain:
            unit.action_pass(step_node, wc, result='pass')
            if step_node == node:
                break

    def _wizard(self, mo, trigger=None, return_node=None, **kw):
        return self.env['mes.rework.release.wizard'].create({
            'mo_id': mo.id,
            'trigger_node_id': (trigger or self.node_c).id,
            'return_node_id': (return_node or self.node_b).id,
            **kw,
        })

    def _release(self, mo, **kw):
        wizard = self._wizard(mo, **kw)
        wizard.action_preview()
        return wizard.action_release()

    def test_01_preview_circles_on_line_units_passed_trigger(self):
        """Circling criteria: on-line (in_progress) units with a PASS log at
        the trigger station; finished (done) units are left to the separate
        warehouse rework order, ng / in_repair / scrapped units stay in their
        own closed loops, and the optional time window filters on the trigger
        pass time."""
        mo = self._create_mo(qty=8.0)
        u1, u2, u3, u4, u5, u6, u7, u8 = self._units(mo, 8)
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            self._pass_upto(u1, self.node_c)
            self._pass_upto(u2, self.node_c)
        with freeze_time(t0 + timedelta(hours=2)):
            self._pass_upto(u3, self.node_c)
            self._pass_upto(u4, self.node_e)  # finished unit
        with freeze_time(t0):
            # blocked at D right after passing C -> ng
            self._pass_upto(u5, self.node_c)
            u5.action_pass(self.node_d, self.wc_d, result='fail', defect_code=self.defect)
            # same, but the repair order is started -> in_repair
            self._pass_upto(u6, self.node_c)
            res6 = u6.action_pass(self.node_d, self.wc_d, result='fail', defect_code=self.defect)
            self.env['mes.repair.order'].browse(res6['repair_order_id']).action_start_repair()
            # scrapped units are out of the circle as well
            self._pass_upto(u7, self.node_c)
            u7.write({'state': 'scrapped'})
            # never reached the trigger station
            self._pass_upto(u8, self.node_b)
        self.assertEqual(u4.state, 'done')
        self.assertEqual(u5.state, 'ng')
        self.assertEqual(u6.state, 'in_repair')
        self.assertEqual(u7.state, 'scrapped')

        wizard = self._wizard(mo)
        wizard.action_preview()
        self.assertEqual(wizard.state, 'confirm')
        circled = wizard.line_ids.mapped('unit_id')
        # done u4 lives in the warehouse and is reworked under a separate
        # order: only the on-line units are circled
        self.assertEqual(set(circled.ids), {u1.id, u2.id, u3.id})
        self.assertEqual(wizard.line_count, 3)
        # the preview line exposes the unit's last trigger-station pass
        line_u1 = wizard.line_ids.filtered(lambda l: l.unit_id == u1)
        self.assertEqual(line_u1.trigger_pass_time, t0)

        # time window on the trigger pass: only the units passed at t0
        windowed = self._wizard(mo, pass_to=t0 + timedelta(hours=1))
        windowed.action_preview()
        self.assertEqual(set(windowed.line_ids.mapped('unit_id').ids), {u1.id, u2.id})

    def test_02_release_resets_units_and_creates_batch_voucher(self):
        """Release sends the circled on-line units back to the return node in
        one write and closes a batch repair order as the voucher of the batch;
        finished units are left untouched and a closed order refuses the
        release."""
        mo = self._create_mo(qty=4.0)
        u1, u2, u3, u4 = self._units(mo, 4)
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            for unit in (u1, u2, u3):
                self._pass_upto(unit, self.node_c)
            self._pass_upto(u4, self.node_e)
        self.assertEqual(u4.state, 'done')

        res = self._release(mo)
        self.assertEqual(res['type'], 'ir.actions.client')
        self.assertEqual(res['tag'], 'display_notification')
        self.assertIn('3 unit(s)', res['params']['message'])
        self.assertEqual(res['params']['next'], {'type': 'ir.actions.act_window_close'})
        # every circled unit is back on the line at the return node
        for unit in (u1, u2, u3):
            self.assertEqual(unit.state, 'in_progress')
            self.assertEqual(unit.return_node_id, self.node_b)
            self.assertEqual(unit.allowed_next_node_ids, self.node_b)
        # the finished unit stays in the warehouse: untouched, no rework flags
        self.assertEqual(u4.state, 'done')
        self.assertFalse(u4.return_node_id)
        self.assertFalse(u4.allowed_next_node_ids)

        repair = self.env['mes.repair.order'].search([('mo_id', '=', mo.id)])
        self.assertEqual(len(repair), 1)
        self.assertEqual(repair.repair_mode, 'batch')
        self.assertEqual(repair.state, 'done')
        self.assertAlmostEqual(repair.qty_ng, 3.0)
        self.assertAlmostEqual(repair.qty_repaired, 3.0)
        self.assertEqual(set(repair.released_unit_ids.ids), {u1.id, u2.id, u3.id})
        self.assertEqual(repair.trigger_node_id, self.node_c)
        self.assertEqual(repair.return_node_id, self.node_b)
        self.assertTrue(repair.completed_at)
        self.assertTrue(repair.technician_id)

        # a closed order cannot take a rework release
        mo_closed = self._create_mo(qty=2.0)
        v1, v2 = self._units(mo_closed, 2)
        with freeze_time(t0):
            for unit in (v1, v2):
                self._pass_upto(unit, self.node_c)
        wizard = self._wizard(mo_closed)
        wizard.action_preview()
        mo_closed.write({'state': 'done'})
        with self.assertRaises(UserError):
            wizard.action_release()

    def test_03_released_units_re_run_route_from_return_node(self):
        """After the release the units re-run from the return node: every
        re-passed station logs is_rework=True, a station visited for the first
        time stays normal, and the units finish again."""
        mo = self._create_mo(qty=2.0)
        u1, u2 = self._units(mo, 2)
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            self._pass_upto(u1, self.node_d)
            self._pass_upto(u2, self.node_c)
        self.assertEqual(u1.state, 'in_progress')
        self.assertEqual(u2.state, 'in_progress')
        self._release(mo)

        with freeze_time(t0 + timedelta(minutes=10)):
            res_b = u1.action_pass(self.node_b, self.wc_b, result='pass')
        self.assertTrue(res_b['is_rework'])
        log_b = self.env['mes.pass.log'].browse(res_b['pass_log_id'])
        self.assertTrue(log_b.is_rework)
        self.assertFalse(u1.return_node_id)
        self.assertEqual(u1.allowed_next_node_ids, self.node_c)

        with freeze_time(t0 + timedelta(minutes=11)):
            res_c = u1.action_pass(self.node_c, self.wc_c, result='pass')
            res_d = u1.action_pass(self.node_d, self.wc_d, result='pass')
            res_e = u1.action_pass(self.node_e, self.wc_e, result='pass')
        self.assertTrue(res_c['is_rework'])
        self.assertTrue(res_d['is_rework'])
        self.assertFalse(res_e['is_rework'])  # E was never visited before
        self.assertEqual(u1.state, 'done')

        # the second unit (still on the line at C) walks the same path
        with freeze_time(t0 + timedelta(minutes=12)):
            res2_b = u2.action_pass(self.node_b, self.wc_b, result='pass')
            res2_c = u2.action_pass(self.node_c, self.wc_c, result='pass')
            res2_d = u2.action_pass(self.node_d, self.wc_d, result='pass')
            res2_e = u2.action_pass(self.node_e, self.wc_e, result='pass')
        self.assertTrue(res2_b['is_rework'])
        self.assertTrue(res2_c['is_rework'])
        # D and E were never visited before this re-run: first passes, so
        # they land in the normal bucket of their stations
        self.assertFalse(res2_d['is_rework'])
        self.assertFalse(res2_e['is_rework'])
        self.assertEqual(u2.state, 'done')

    def test_04_aggregated_rework_report_confirms_without_ng_pool(self):
        """Pass-log aggregation buckets the re-passes of the return node into a
        rework report; the station never reported NG (pool = 0) yet the
        aggregated rework report confirms on the strength of the real scans,
        while a hand-entered rework report stays bound by the pool."""
        mo = self._create_mo(qty=3.0)
        u1, u2, u3 = self._units(mo, 3)
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            for unit in (u1, u2, u3):
                self._pass_upto(unit, self.node_c)
        self._release(mo)
        with freeze_time(t0 + timedelta(minutes=5)):
            u1.action_pass(self.node_b, self.wc_b, result='pass')
            u2.action_pass(self.node_b, self.wc_b, result='pass')

        Report = self.env['mes.work.report']
        reports = Report.action_generate_from_pass_logs(
            mo.id, self.node_b.id, self.wc_b.id,
            t0 - timedelta(minutes=1), t0 + timedelta(minutes=10),
        )
        normal_rep = reports.filtered(lambda r: r.report_type == 'normal')
        rework_rep = reports.filtered(lambda r: r.report_type == 'rework')
        self.assertEqual(len(normal_rep), 1)
        self.assertEqual(len(rework_rep), 1)
        self.assertAlmostEqual(normal_rep.qty_good, 3.0)  # first passes of u1/u2/u3
        self.assertAlmostEqual(rework_rep.qty_good, 2.0)  # re-passes of u1/u2
        self.assertTrue(rework_rep.is_aggregated_from_pass)

        # the station never reported NG: the pending pool is empty, and a
        # hand-entered rework report is still blocked by it
        self.assertAlmostEqual(Report._get_pending_ng_qty(mo, self.node_b), 0.0)
        manual = Report.create({
            'mo_id': mo.id,
            'node_id': self.node_b.id,
            'workcenter_id': self.wc_b.id,
            'report_type': 'rework',
            'qty_good': 1.0,
        })
        with self.assertRaisesRegex(UserError, 'pending NG pool'):
            manual.action_confirm()

        # the aggregated rework report is backed by the real scans: it confirms
        rework_rep.action_confirm()
        self.assertEqual(rework_rep.state, 'confirmed')
        normal_rep.action_confirm()
        self.assertEqual(normal_rep.state, 'confirmed')

    def test_05_rework_piece_rate_pays_node_price(self):
        """Piece rate of the re-run: the rework report lines carry the node
        rate version of the report date, so the amount is
        operator qty x normal unit price."""
        if 'mes.team' not in self.env:
            self.skipTest('mes_team not installed')
        price = 0.4
        # open-ended version started yesterday: it covers the report business
        # date whatever the timezone of "today" is
        rate = self.env['mes.node.rate'].create({
            'node_id': self.node_b.id,
            'price': price,
            'date_start': fields.Date.today() - timedelta(days=1),
        })
        mo = self._create_mo(qty=2.0)
        u1, u2 = self._units(mo, 2)
        employee = self.env['hr.employee'].create({'name': 'Rework Release Operator'})
        team = self.env['mes.team'].create({
            'code': f'{self.uniq}-TEAM',
            'name': 'Rework Release Crew',
            'shift': 'day',
            'default_allocation_mode': 'weight',
            'member_ids': [fields.Command.create({
                'employee_id': employee.id,
                'weight': 100.0,
            })],
        })
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            for unit in (u1, u2):
                self._pass_upto(unit, self.node_c)
        self._release(mo)
        with freeze_time(t0 + timedelta(minutes=5)):
            for unit in (u1, u2):
                unit.action_pass(self.node_b, self.wc_b, result='pass')

        reports = self.env['mes.work.report'].action_generate_from_pass_logs(
            mo.id, self.node_b.id, self.wc_b.id,
            t0 - timedelta(minutes=1), t0 + timedelta(minutes=10),
            team_id=team.id,
        )
        rework_rep = reports.filtered(lambda r: r.report_type == 'rework')
        self.assertEqual(rework_rep.team_id, team)
        rework_rep.action_confirm()
        self.assertEqual(rework_rep.state, 'confirmed')
        self.assertTrue(rework_rep.line_ids)
        for line in rework_rep.line_ids:
            self.assertEqual(line.node_rate_id, rate)
            self.assertAlmostEqual(line.piece_unit_price, price, places=4)
            line.piece_qty = 2.0
            # amount = operator qty x unit price = 2 x price
            self.assertAlmostEqual(line.piece_amount, round(2.0 * price, 2), places=2)

    def test_06_release_rechecks_the_circle_at_release_time(self):
        """The preview lines are only a snapshot: units that entered a closed
        loop (ng / hold) between the preview and the release are refused, the
        batch is not written and no voucher is created."""
        mo = self._create_mo(qty=3.0)
        u1, u2, u3 = self._units(mo, 3)
        with freeze_time(fields.Datetime.now()):
            for unit in (u1, u2, u3):
                self._pass_upto(unit, self.node_c)
        wizard = self._wizard(mo)
        wizard.action_preview()
        self.assertEqual(wizard.line_count, 3)

        # between the two clicks: u2 fails at D, u3 is placed on Quality Hold
        u2.action_pass(self.node_d, self.wc_d, result='fail', defect_code=self.defect)
        u3.action_quality_hold('rework release race test')

        with self.assertRaisesRegex(UserError, 'preview is stale'):
            wizard.action_release()
        # nothing was written: the ng / hold states and their audit data
        # survive, u1 keeps its line position, and no batch voucher exists
        self.assertEqual(u2.state, 'ng')
        self.assertEqual(u3.state, 'hold')
        self.assertTrue(u3.hold_reason)
        self.assertEqual(u1.state, 'in_progress')
        self.assertFalse(u1.return_node_id)
        self.assertFalse(self.env['mes.repair.order'].search([
            ('mo_id', '=', mo.id), ('repair_mode', '=', 'batch')]))

        # a fresh preview reflects the new situation: only u1 remains
        wizard.action_preview()
        self.assertEqual(set(wizard.line_ids.mapped('unit_id').ids), {u1.id})

    def test_07_return_node_must_sit_upstream_of_the_trigger(self):
        """A return node downstream of the trigger is rejected: the re-run
        must walk the defect station again, while re-testing at the trigger
        station itself is a valid release."""
        mo = self._create_mo(qty=2.0)
        # D sits downstream of the trigger C
        with self.assertRaisesRegex(ValidationError, 'not upstream'):
            self._wizard(mo, trigger=self.node_c, return_node=self.node_d)
        # the terminal node is downstream as well
        with self.assertRaisesRegex(ValidationError, 'not upstream'):
            self._wizard(mo, trigger=self.node_b, return_node=self.node_e)
        # returning to the trigger itself re-tests at the defect station
        u1, u2 = self._units(mo, 2)
        for unit in (u1, u2):
            self._pass_upto(unit, self.node_c)
        wizard = self._wizard(mo, trigger=self.node_c, return_node=self.node_c)
        wizard.action_preview()
        self.assertEqual(wizard.line_count, 2)

    def test_08_release_counts_repair_cycles_and_enforces_the_limit(self):
        """Each release counts as one repair cycle per unit (keeping the
        rework-limit routing and the is_rework detection alive): a unit that
        re-entered the line can be circled again, and a unit at the maximum
        rework count is refused instead of resurrected."""
        self.node_c.with_context(mes_skip_route_lock=True).write({'max_rework_count': 3})
        mo = self._create_mo(qty=2.0)
        u1, u2 = self._units(mo, 2)
        for unit in (u1, u2):
            self._pass_upto(unit, self.node_c)
        self._release(mo)
        self.assertEqual(u1.repair_count, 1)
        self.assertEqual(u2.repair_count, 1)

        # the released units wait on their return node: not circled again
        pending = self._wizard(mo)
        pending.action_preview()
        self.assertFalse(pending.line_ids)

        # u1 re-enters the line (return node cleared): a second circle takes
        # it alone and the second release counts a second repair cycle
        with freeze_time(fields.Datetime.now() + timedelta(minutes=5)):
            u1.action_pass(self.node_b, self.wc_b, result='pass')
        second = self._wizard(mo)
        second.action_preview()
        self.assertEqual(set(second.line_ids.mapped('unit_id').ids), {u1.id})
        second.action_release()
        self.assertEqual(u1.repair_count, 2)
        self.assertEqual(u2.repair_count, 1)

        # the ceiling: repair_count 2 + 1 >= max 3 -> refused, count unchanged
        with freeze_time(fields.Datetime.now() + timedelta(minutes=6)):
            u1.action_pass(self.node_b, self.wc_b, result='pass')
        third = self._wizard(mo)
        third.action_preview()
        self.assertEqual(set(third.line_ids.mapped('unit_id').ids), {u1.id})
        with self.assertRaisesRegex(UserError, 'maximum rework limit'):
            third.action_release()
        self.assertEqual(u1.repair_count, 2)

    def test_09_circle_excludes_units_that_left_the_line(self):
        """The circle only takes units that still belong to the line: panel
        sub-boards, ERP-synced and nameplate-bound units are never circled,
        and a release whose lines carry a unit of another order (RPC-built
        wizard) is refused."""
        mo = self._create_mo(qty=4.0)
        u1, u2, u3, u4 = self._units(mo, 4)
        for unit in (u1, u2, u3, u4):
            self._pass_upto(unit, self.node_c)
        panel = self.env['mes.unit'].create({
            'sn': f'{self.uniq}-PANEL',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': self.route.id,
            'unit_type': 'panel',
            'state': 'in_progress',
        })
        u2.write({'parent_id': panel.id})  # became a panel sub-board
        u3.write({'synced_to_erp': True})  # received in ERP
        u4.write({'external_sn': f'{self.uniq}-NP'})  # nameplate bound

        wizard = self._wizard(mo)
        wizard.action_preview()
        self.assertEqual(set(wizard.line_ids.mapped('unit_id').ids), {u1.id})

        # a foreign unit injected into the preview lines is rejected at release
        other = self._create_mo(qty=1.0)
        v1 = self._units(other, 1)[0]
        self._pass_upto(v1, self.node_c)
        rogue = self.env['mes.rework.release.wizard'].create({
            'mo_id': mo.id,
            'trigger_node_id': self.node_c.id,
            'return_node_id': self.node_b.id,
            'line_ids': [fields.Command.create({'unit_id': v1.id})],
        })
        with self.assertRaisesRegex(UserError, 'no longer match the circle'):
            rogue.action_release()
        self.assertEqual(v1.state, 'in_progress')
        self.assertFalse(v1.return_node_id)

    def test_10_voucher_quantities_follow_unit_quantities(self):
        """The batch voucher counts quantities, not carriers: a lot flow card
        with qty > 1 contributes its quantity, and the voucher carries the
        start time of the release."""
        mo = self._create_mo(qty=12.0)
        lot = self.env['mes.unit'].create({
            'sn': f'{self.uniq}-LOT',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': self.route.id,
            'unit_type': 'lot',
            'qty': 10.0,
            'allowed_next_node_ids': [
                fields.Command.set(self.route._get_start_nodes().ids)],
        })
        u1, u2 = self._units(mo, 2)
        for unit in (lot, u1, u2):
            self._pass_upto(unit, self.node_c)
        self._release(mo)
        repair = self.env['mes.repair.order'].search([
            ('mo_id', '=', mo.id), ('repair_mode', '=', 'batch')])
        self.assertEqual(len(repair), 1)
        self.assertAlmostEqual(repair.qty_ng, 12.0)  # 10 of the lot + 2 PCBAs
        self.assertAlmostEqual(repair.qty_repaired, 12.0)
        self.assertTrue(repair.started_at)
        self.assertTrue(repair.completed_at)

    def test_11_circling_skips_units_already_in_a_rework_round(self):
        """A released unit is never circled twice: while it waits to re-enter
        the line its return node keeps it out of the circle, and once it
        re-ran the trigger station the rework pass itself is stale evidence
        for any later circle on that station."""
        mo = self._create_mo(qty=2.0)
        u1, u2 = self._units(mo, 2)
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            self._pass_upto(u1, self.node_c)
            self._pass_upto(u2, self.node_c)
        self._release(mo)

        # both units are pending at the return node: a second circle on the
        # same (or any) trigger station finds nothing to release again
        wizard = self._wizard(mo)
        wizard.action_preview()
        self.assertFalse(wizard.line_ids)

        # u1 re-enters the line and re-runs through the trigger station
        with freeze_time(t0 + timedelta(minutes=10)):
            u1.action_pass(self.node_b, self.wc_b, result='pass')
            u1.action_pass(self.node_c, self.wc_c, result='pass')
        wizard2 = self._wizard(mo)
        wizard2.action_preview()
        # u2 still waits on its return node, u1's latest C pass is a rework
        # pass: neither is circled again
        self.assertFalse(wizard2.line_ids)
