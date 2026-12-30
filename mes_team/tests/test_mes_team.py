# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""MES production teams: weights, on-duty tagging and report allocation.

Smart percentage weights (100% totals) for teams and work reports. Piece
qty = good qty on every operator line; the weight is a percentage and the
piece amount is derived: good qty x (weight / 100) x unit price. The team
is only a template: editing one member/operator locks it (weight_fixed) and
the remaining percentage is shared evenly between the unlocked ones.
"""

from datetime import datetime
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes
from odoo.addons.mes_team.models.mes_team import (
    equal_split_weights,
)


def _line_index(proxy, employee_id):
    """Index of the line of ``employee`` inside a Form x2many proxy."""
    for idx, vals in enumerate(proxy._records):
        emp = vals.get('employee_id')
        emp_id = emp[0] if isinstance(emp, (list, tuple)) else emp
        if emp_id == employee_id:
            return idx
    raise AssertionError('line not found')


@tagged('post_install', '-at_install')
class TestEqualSplitWeights(TransactionCase):

    def test_01_even_share_math(self):
        # single member takes the whole total
        self.assertEqual(equal_split_weights(100.0, 1), [100.0])
        # 3 members: 3 decimals each, the last one absorbs the residual
        self.assertEqual(equal_split_weights(100.0, 3), [33.333, 33.333, 33.334])
        # 6 members still add up to exactly 100.000
        shares = equal_split_weights(100.0, 6)
        self.assertEqual(len(shares), 6)
        self.assertEqual(round(sum(shares), 3), 100.0)
        # remainder after locked members is shared the same way
        self.assertEqual(equal_split_weights(30.0, 2), [15.0, 15.0])
        self.assertEqual(equal_split_weights(0.0, 2), [0.0, 0.0])
        self.assertEqual(equal_split_weights(100.0, 0), [])


@tagged('post_install', '-at_install')
class TestMesTeamWeightSplit(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'TW' + uuid4().hex[:6].upper()
        cls.emp_a = cls.env['hr.employee'].create({'name': 'Weight Op A'})
        cls.emp_b = cls.env['hr.employee'].create({'name': 'Weight Op B'})
        cls.emp_c = cls.env['hr.employee'].create({'name': 'Weight Op C'})

    def _team(self, weights=None):
        """Team with the employees; explicit weights (percentages, None =
        unlocked member created without weight) or none at all."""
        emps = (self.emp_a, self.emp_b, self.emp_c)
        if weights is not None:
            emps = emps[:len(weights)]
        member_cmds = []
        for idx, emp in enumerate(emps):
            vals = {'employee_id': emp.id}
            if weights and weights[idx] is not None:
                vals['weight'] = weights[idx]
            member_cmds.append(fields.Command.create(vals))
        return self.env['mes.team'].create({
            'code': f'{self.uniq}-TEAM-{uuid4().hex[:4]}',
            'name': 'Weight Team',
            'member_ids': member_cmds,
        })

    def _member(self, team, employee):
        return team.member_ids.filtered(lambda m: m.employee_id == employee)

    def test_01_members_created_without_weight_share_100(self):
        """Members added without an explicit weight automatically split the
        100% evenly (unlocked, so any later change re-shares them)."""
        team = self._team()
        self.assertEqual(team.active_member_count, 3)
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)
        self.assertEqual(
            sorted(team.member_ids.mapped('weight')), [33.333, 33.333, 33.334])
        self.assertFalse(any(team.member_ids.mapped('weight_fixed')))

    def test_02_form_edit_locks_member_and_shares_rest(self):
        """Typing a weight locks that member; the other unlocked members
        share the remaining percentage evenly (no rounding drift)."""
        team = self._team()
        with Form(team) as f:
            with f.member_ids.edit(_line_index(f.member_ids, self.emp_b.id)) as line:
                line.weight = 40.0
        locked = self._member(team, self.emp_b)
        self.assertAlmostEqual(locked.weight, 40.0, places=2)
        self.assertTrue(locked.weight_fixed)
        for employee in (self.emp_a, self.emp_c):
            member = self._member(team, employee)
            self.assertAlmostEqual(member.weight, 30.0, places=2)
            self.assertFalse(member.weight_fixed)
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)

    def test_03_form_clearing_weight_unlocks_member(self):
        """Clearing a weight unlocks the member, which then takes an even
        share of the remainder again."""
        team = self._team(weights=[50.0, 30.0, 20.0])
        # all members were created with explicit weights: they are all locked
        self.assertTrue(all(team.member_ids.mapped('weight_fixed')))
        with Form(team) as f:
            with f.member_ids.edit(_line_index(f.member_ids, self.emp_b.id)) as line:
                line.weight = 0.0
        unlocked = self._member(team, self.emp_b)
        self.assertFalse(unlocked.weight_fixed)
        # A and C keep their locked weights (50% and 20%); B absorbs the
        # remaining 30% as the only unlocked member
        self.assertAlmostEqual(unlocked.weight, 30.0, places=2)
        self.assertAlmostEqual(self._member(team, self.emp_a).weight, 50.0, places=2)
        self.assertAlmostEqual(self._member(team, self.emp_c).weight, 20.0, places=2)
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)

    def test_04_form_remove_and_toggle_members(self):
        """Removing a line or toggling a member off duty re-shares the 100%
        between the remaining active members."""
        team = self._team()
        with Form(team) as f:
            f.member_ids.remove(1)  # emp_b
        self.assertEqual(team.active_member_count, 2)
        for employee in (self.emp_a, self.emp_c):
            self.assertAlmostEqual(self._member(team, employee).weight, 50.0, places=2)

        with Form(team) as f:
            with f.member_ids.edit(_line_index(f.member_ids, self.emp_c.id)) as line:
                line.active = False
        self.assertEqual(team.active_member_count, 1)
        self.assertAlmostEqual(self._member(team, self.emp_a).weight, 100.0, places=2)
        # the off-duty member is excluded from the template total
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)

    def test_05_action_equal_split(self):
        """The Equal Split button drops every lock and gives each active
        member the same share."""
        team = self._team(weights=[70.0, 20.0, 10.0])
        self.assertTrue(all(team.member_ids.mapped('weight_fixed')))
        team.action_equal_split_weights()
        self.assertEqual(
            sorted(team.member_ids.mapped('weight')), [33.333, 33.333, 33.334])
        self.assertFalse(any(team.member_ids.mapped('weight_fixed')))
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)

    def test_06_orm_write_and_unlink_reshare(self):
        """Server-side changes (RPC / imports) keep the 100% invariant:
        toggling on-duty, adding and removing members re-share the remainder."""
        team = self._team()
        # toggle off duty
        self._member(team, self.emp_c).write({'active': False})
        for employee in (self.emp_a, self.emp_b):
            self.assertAlmostEqual(self._member(team, employee).weight, 50.0, places=2)
        # new member without weight joins the crew
        emp_d = self.env['hr.employee'].create({'name': 'Weight Op D'})
        self.env['mes.team.member'].create({
            'team_id': team.id,
            'employee_id': emp_d.id,
        })
        weights = {m.employee_id.name: m.weight for m in team.member_ids.filtered('active')}
        self.assertAlmostEqual(weights['Weight Op A'], 33.333, places=3)
        self.assertAlmostEqual(weights['Weight Op D'], 33.334, places=3)
        self.assertAlmostEqual(sum(weights.values()), 100.000, places=3)
        # a member leaves the crew
        self._member(team, emp_d).unlink()
        self.assertAlmostEqual(self._member(team, self.emp_a).weight, 50.0, places=2)
        self.assertAlmostEqual(self._member(team, self.emp_b).weight, 50.0, places=2)

    def test_07_new_locked_member_resharing_unlocked(self):
        """Adding a locked member keeps the locked weights and re-shares only
        the unlocked ones."""
        team = self._team(weights=[60.0, None])
        # A is locked at 60%; B is unlocked and shares the remainder (40%)
        self.assertAlmostEqual(self._member(team, self.emp_b).weight, 40.0, places=2)
        self.assertFalse(self._member(team, self.emp_b).weight_fixed)
        # a newcomer locked at 10% leaves 30% for B
        emp_d = self.env['hr.employee'].create({'name': 'Weight Op D'})
        self.env['mes.team.member'].create({
            'team_id': team.id,
            'employee_id': emp_d.id,
            'weight': 10.0,
        })
        self.assertAlmostEqual(self._member(team, self.emp_a).weight, 60.0, places=2)
        self.assertTrue(self._member(team, self.emp_a).weight_fixed)
        self.assertAlmostEqual(self._member(team, emp_d).weight, 10.0, places=2)
        self.assertTrue(self._member(team, emp_d).weight_fixed)
        self.assertAlmostEqual(self._member(team, self.emp_b).weight, 30.0, places=2)
        self.assertAlmostEqual(team.total_weight, 100.00, places=2)

    def test_08_constraint_weights_must_total_100(self):
        """A team with active members whose weights do not add up to 100% is
        rejected."""
        with self.assertRaises(ValidationError):
            self._team(weights=[50.0, 40.0, 10.5])

    def test_09_constraint_weight_range(self):
        """Each active member weight is a percentage: 0 < weight <= 100."""
        with self.assertRaises(ValidationError):
            self._team(weights=[150.0, -10.0, -40.0])


@tagged('post_install', '-at_install')
class TestMesWorkReportWeightSplit(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'RW' + uuid4().hex[:6].upper()
        cls.emp_a = cls.env['hr.employee'].create({'name': 'Report Op A'})
        cls.emp_b = cls.env['hr.employee'].create({'name': 'Report Op B'})
        cls.team = cls.env['mes.team'].create({
            'code': f'{cls.uniq}-TEAM',
            'name': 'Report Weight Team',
            'default_allocation_mode': 'weight',
            'member_ids': [
                # A is locked at 60%; B is created without weight so it stays
                # unlocked and shares the remaining 40%
                fields.Command.create({'employee_id': cls.emp_a.id, 'weight': 60.0}),
                fields.Command.create({'employee_id': cls.emp_b.id}),
            ],
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Report Weight Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST',
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Report Weight Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Report Weight Route',
            'code': f'RT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'batch_report',
            'product_ids': [fields.Command.set([cls.product.id])],
        })
        cls.tpl = cls.env['mes.operation.template'].create({
            'code': f'OP-RW-{cls.uniq}',
            'name': 'Report Weight Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc.id])],
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl.id,
            'code': 'OP-RW',
            'name': 'Report Weight Operation',
            'node_type': 'start',
            'track_mode': 'batch_report',
            'piece_unit_price': 0.25,
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 100.0,
            'mes_route_id': cls.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        cls.mo.action_confirm()

    def _draft_report(self, qty_good=10.0, report_type='normal', team=True):
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'report_type': report_type,
            'team_id': self.team.id if team else False,
            'qty_good': qty_good,
        })
        if team:
            rep.action_load_team_members()
        return rep

    def _line(self, rep, employee):
        return rep.line_ids.filtered(lambda l: l.employee_id == employee)

    def test_01_team_template_copied_onto_lines(self):
        """Loading the team copies weight AND weight_fixed, and defaults the
        unit price from the node (rework reports pay the same node price)."""
        rep = self._draft_report(qty_good=10.0)
        self.assertEqual(len(rep.line_ids), 2)
        line_a = self._line(rep, self.emp_a)
        line_b = self._line(rep, self.emp_b)
        self.assertAlmostEqual(line_a.weight, 60.0, places=2)
        self.assertTrue(line_a.weight_fixed)  # locked on the team template
        self.assertAlmostEqual(line_b.weight, 40.0, places=2)
        self.assertFalse(line_b.weight_fixed)  # unlocked on the team template
        self.assertAlmostEqual(line_a.piece_unit_price, 0.25, places=4)
        self.assertAlmostEqual(rep.total_weight, 100.00, places=2)

    def test_02_operator_qty_drives_amount(self):
        """Each operator line carries its own quantity; the amount is derived
        from it: quantity x unit price (the weight only splits
        the crew, it no longer enters the amount)."""
        rep = self._draft_report(qty_good=10.0)
        rep.action_confirm()
        for line in rep.line_ids:
            self.assertAlmostEqual(line.piece_qty, 0.0, places=4)
        line_a = self._line(rep, self.emp_a)
        line_b = self._line(rep, self.emp_b)
        line_a.piece_qty = 6.0
        line_b.piece_qty = 4.0
        self.assertAlmostEqual(line_a.piece_amount, 6.0 * 0.25, places=2)
        self.assertAlmostEqual(line_b.piece_amount, 4.0 * 0.25, places=2)
        # the quantity is typed by the operator, not derived from the report qty
        rep.write({'qty_good': 20.0})
        self.assertAlmostEqual(line_a.piece_qty, 6.0, places=4)
        self.assertAlmostEqual(line_a.piece_amount, 6.0 * 0.25, places=2)

    def test_03_confirm_rejects_weight_sum_below_100(self):
        """Confirming a report whose split-by-weight operator weights do not
        cover 100% is blocked before any wage is computed. By-quantity lines
        carry no meaningful weights, so their sum is not checked."""
        rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 10.0,
            'line_ids': [
                fields.Command.create({
                    'employee_id': self.emp_a.id, 'weight': 60.0,
                    'qty_calc_mode': 'weight'}),
                fields.Command.create({
                    'employee_id': self.emp_b.id, 'weight': 30.0,
                    'qty_calc_mode': 'weight'}),
            ],
        })
        with self.assertRaisesRegex(UserError, 'must add up to 100'):
            rep.action_confirm()
        self.assertEqual(rep.state, 'draft')
        # by-quantity lines share the good quantity instead: their weights
        # are just the crew reference and never block the confirm
        rep2 = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': 10.0,
            'line_ids': [
                fields.Command.create({'employee_id': self.emp_a.id, 'weight': 60.0}),
                fields.Command.create({'employee_id': self.emp_b.id, 'weight': 30.0}),
            ],
        })
        rep2.action_confirm()
        self.assertEqual(rep2.state, 'confirmed')

    def test_04_form_edit_locks_line_and_shares_rest(self):
        """Same smart split as the team form: typing a weight locks the
        operator line, the remaining percentage is shared evenly."""
        rep = self._draft_report(qty_good=10.0)
        with Form(rep) as f:
            with f.line_ids.edit(_line_index(f.line_ids, self.emp_a.id)) as line:
                line.weight = 70.0
        line_a = self._line(rep, self.emp_a)
        line_b = self._line(rep, self.emp_b)
        self.assertAlmostEqual(line_a.weight, 70.0, places=2)
        self.assertTrue(line_a.weight_fixed)
        self.assertAlmostEqual(line_b.weight, 30.0, places=2)
        self.assertFalse(line_b.weight_fixed)
        self.assertAlmostEqual(rep.total_weight, 100.00, places=2)
        # weights only move the crew split; the amounts follow the operator
        # quantities, which stay untouched by the weight edit
        self.assertAlmostEqual(line_a.piece_qty, 0.0, places=4)
        line_a.piece_qty = 7.0
        line_b.piece_qty = 3.0
        self.assertAlmostEqual(line_a.piece_amount, 7.0 * 0.25, places=2)
        self.assertAlmostEqual(line_b.piece_amount, 3.0 * 0.25, places=2)

    def test_05_action_equal_split(self):
        """The Equal Split button on the report resets every lock and shares
        the 100% evenly."""
        rep = self._draft_report(qty_good=10.0)
        rep.action_equal_split_weights()
        self.assertEqual(sorted(rep.line_ids.mapped('weight')), [50.0, 50.0])
        self.assertFalse(any(rep.line_ids.mapped('weight_fixed')))
        rep.action_confirm()
        for line in rep.line_ids:
            line.piece_qty = 5.0
        for line in rep.line_ids:
            self.assertAlmostEqual(line.piece_amount, 5.0 * 0.25, places=2)

    def test_06_rework_report_defaults_node_unit_price(self):
        """Rework reports pay the normal node price
        (same piece-rate rules as a normal report)."""
        normal = self._draft_report(qty_good=8.0)
        normal.write({'qty_ng': 2.0})
        normal.action_confirm()
        rework = self._draft_report(qty_good=2.0, report_type='rework')
        rework.action_confirm()
        self.assertTrue(rework.line_ids)
        for line in rework.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 0.25, places=4)
            line.piece_qty = 1.0
            self.assertAlmostEqual(line.piece_amount, 1.0 * 0.25, places=4)


@tagged('post_install', '-at_install')
class TestMesTeamOnDutyAndAllocation(TransactionCase):
    """On-duty team tagging on work centers, pass logs and work reports
    (migrated from mes_core when the team domain moved to mes_team)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'TM' + uuid4().hex[:6].upper()
        cls.product = cls.env['product.product'].create({
            'name': 'Team Allocation Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'Team SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-SMT',
        })
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'Team DIP Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-DIP',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Team Allocation Route',
            'code': f'RT-{cls.uniq}',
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
        cls.tpl_dip = cls.env['mes.operation.template'].create({
            'code': f'DIP-{cls.uniq}',
            'name': 'DIP Split & Wave',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_dip.id])],
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_dip.id,
            'code': 'DIP',
            'name': 'DIP Split & Wave',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_dip.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

    def _create_mo(self, qty=2.0):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'mes_route_id': self.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def test_01_production_team_on_duty_pass_and_allocation(self):
        emp_leader = self.env['hr.employee'].create({'name': 'Team Leader A'})
        emp_op1 = self.env['hr.employee'].create({'name': 'Operator B'})
        emp_op2 = self.env['hr.employee'].create({'name': 'Operator C'})

        team = self.env['mes.team'].create({
            'code': f'{self.uniq}-TEAM-SMT-A',
            'name': 'SMT Line 1 Day Crew A',
            'leader_id': emp_leader.id,
            'shift': 'day',
            'default_allocation_mode': 'weight',
            'workcenter_ids': [fields.Command.set([self.wc_smt.id, self.wc_dip.id])],
            'member_ids': [
                # percentage weights: the team template must total 100%
                fields.Command.create({'employee_id': emp_leader.id, 'role': 'leader', 'weight': 40.0}),
                fields.Command.create({'employee_id': emp_op1.id, 'role': 'operator', 'weight': 35.0}),
                fields.Command.create({'employee_id': emp_op2.id, 'role': 'operator', 'weight': 25.0}),
            ],
        })
        self.assertEqual(team.active_member_count, 3)
        self.assertAlmostEqual(team.total_weight, 100.0, places=2)

        # Set team on duty -> workcenter records current_team_id
        team.action_set_on_duty()
        self.assertEqual(self.wc_smt.current_team_id, team)

        # Pass log automatically captures on-duty team
        mo = self._create_mo(qty=50.0)
        unit = mo.action_generate_mes_units(unit_type='pcba', qty=1)[0]
        res = unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        log = self.env['mes.pass.log'].browse(res['pass_log_id'])
        self.assertEqual(log.team_id, team)

        # Team work report copies the team weights (40% / 35% / 25%); every
        # line carries the full good qty (piece qty = good qty) and the
        # percentage allocates the piece amount
        self.node_dip.with_context(mes_skip_route_lock=True).write({'piece_unit_price': 0.5})
        t0 = datetime(2026, 11, 28, 8, 0, 0)
        t1 = datetime(2026, 11, 28, 12, 0, 0)
        rep = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node_dip.id,
            'workcenter_id': self.wc_dip.id,
            'team_id': team.id,
            'allocation_mode': 'weight',
            'start_time': t0,
            'end_time': t1,
            'qty_good': 30.0,
        })
        rep.action_confirm()
        self.assertEqual(len(rep.line_ids), 3)
        self.assertAlmostEqual(rep.total_weight, 100.0, places=2)
        # quantities are typed per operator: none is derived from the report
        for line in rep.line_ids:
            self.assertAlmostEqual(line.piece_qty, 0.0, places=4)
        self.assertAlmostEqual(rep.labor_hours, 12.0, places=2)
        leader_line = rep.line_ids.filtered(lambda l: l.employee_id == emp_leader)
        self.assertAlmostEqual(leader_line.weight, 40.0, places=2)
        # quantities split by weight: 30 x 40% / 30% / 30%
        for line, qty in zip(rep.line_ids, (12.0, 9.0, 9.0)):
            line.piece_qty = qty
        # amount = operator qty x unit price
        self.assertAlmostEqual(leader_line.piece_amount, 12.0 * 0.5, places=2)
        self.assertAlmostEqual(
            sum(rep.line_ids.mapped('piece_amount')), round(30.0 * 0.5, 2), places=2)

    def test_02_team_onchange_bring_members(self):
        """Selecting the production team on the form populates the operator
        lines straight away (no Load Team button needed)."""
        emp_leader = self.env['hr.employee'].create({'name': 'Onchange Leader'})
        emp_op1 = self.env['hr.employee'].create({'name': 'Onchange Op B'})
        team = self.env['mes.team'].create({
            'code': f'{self.uniq}-TEAM-ONCHG',
            'name': 'Onchange Crew',
            'shift': 'night',
            'default_allocation_mode': 'weight',
            'member_ids': [
                fields.Command.create({'employee_id': emp_leader.id, 'weight': 60.0}),
                fields.Command.create({'employee_id': emp_op1.id, 'weight': 40.0}),
            ],
        })
        mo = self._create_mo(qty=10.0)
        rep = self.env['mes.work.report'].new({
            'mo_id': mo.id,
            'node_id': self.node_dip.id,
            'workcenter_id': self.wc_dip.id,
            'report_type': 'normal',
        })
        rep.team_id = team
        rep._onchange_team_id()
        # shift/allocation follow the team
        self.assertEqual(rep.shift, 'night')
        self.assertEqual(rep.allocation_mode, 'weight')
        # members are brought out with their weights (nothing saved yet)
        self.assertEqual(len(rep.line_ids), 2)
        self.assertEqual(
            set(rep.line_ids.mapped('employee_id').ids),
            {emp_leader.id, emp_op1.id},
        )
        self.assertEqual(
            sorted(rep.line_ids.mapped('weight')),
            [40.0, 60.0],
        )

        # a team without on-duty members explains itself instead of silently
        # bringing nobody out
        empty_team = self.env['mes.team'].create({
            'code': f'{self.uniq}-TEAM-EMPTY',
            'name': 'Empty Crew',
            'member_ids': [
                fields.Command.create({'employee_id': emp_op1.id, 'active': False}),
            ],
        })
        rep.team_id = empty_team
        with self.assertRaisesRegex(UserError, 'no active on-duty members'):
            rep._onchange_team_id()


@tagged('post_install', '-at_install')
class TestMesWorkReportPieceAmount(TransactionCase):
    """Work report line piece_unit_price bring-out and piece_amount computation
    through the team member loading path (migrated from mes_core when the team
    domain moved to mes_team)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context={'mail_create_nolog': True, 'tracking_disable': True})
        cls.product = cls.env['product.product'].create({
            'name': 'Piece Rate Product',
            'type': 'consu',
            'is_storable': True,
        })
        cls.workcenter = cls.env['mrp.workcenter'].create({
            'name': 'Piece Station 1',
            'wc_type': 'station',
            'station_code': 'ST-PP-01',
            'andon_fpy_window': 0,
            'andon_consecutive_ng_limit': 0,
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Piece Rate Route B',
            'code': 'RT-PIECE-02',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_pack = cls.env['mes.operation.template'].create({
            'code': 'PACK-' + uuid4().hex[:6].upper(),
            'name': 'Packing',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.workcenter.id])],
        })
        cls.node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_pack.id,
            'code': 'PACK',
            'name': 'Packing',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'report_mode': 'manual_batch',
            'piece_unit_price': 0.5,
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id,
            'product_qty': 100.0,
            'mes_route_id': cls.route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        cls.mo.action_confirm()
        cls.team = cls.env['mes.team'].create({
            'code': 'TEAM-PP',
            'name': 'Piece Rate Team',
            'shift': 'day',
            'member_ids': [
                fields.Command.create({'employee_id': emp.id})
                for emp in cls.env['hr.employee'].create([
                    {'name': 'Operator Piece One'},
                    {'name': 'Operator Piece Two'},
                ])
            ],
        })

    def _create_report(self, report_type='normal', qty_good=10.0):
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_pack.id,
            'workcenter_id': self.workcenter.id,
            'team_id': self.team.id,
            'report_type': report_type,
            'start_time': fields.Datetime.now(),
            'end_time': fields.Datetime.now(),
            'qty_good': qty_good,
            'qty_ng': 0.0,
            'qty_scrap': 0.0,
        })
        report.action_load_team_members()
        return report

    def test_01_auto_lines_bring_node_unit_price(self):
        report = self._create_report(qty_good=10.0)
        self.assertEqual(len(report.line_ids), 2)
        for line in report.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 0.5, places=4)

    def test_02_piece_amount_formula(self):
        report = self._create_report(qty_good=10.0)
        report.action_confirm()
        # the crew is split 50% / 50% by the two team members
        self.assertAlmostEqual(sum(report.line_ids.mapped('weight')), 100.0, places=2)
        for line in report.line_ids:
            # quantities are typed per operator line
            self.assertAlmostEqual(line.piece_qty, 0.0, places=4)
            self.assertAlmostEqual(line.weight, 50.0, places=2)
            self.assertAlmostEqual(line.piece_amount, 0.0, places=4)
        for line in report.line_ids:
            line.piece_qty = 5.0
        for line in report.line_ids:
            # amount = operator qty x unit price = 5 x 0.5
            self.assertAlmostEqual(line.piece_amount, 5.0 * 0.5, places=4)

        # Direct line formula
        line = self.env['mes.work.report.line'].create({
            'report_id': report.id,
            'employee_id': self.team.member_ids[:1].employee_id.id,
            'weight': 100.0,
            'piece_qty': 8.0,
            'piece_unit_price': 1.25,
        })
        # the quantity typed on the line is kept as-is
        self.assertAlmostEqual(line.piece_qty, 8.0, places=4)
        self.assertAlmostEqual(line.piece_amount, 8.0 * 1.25, places=4)

    def test_03_rework_pays_node_price(self):
        # A normal report with 2 NG builds the pending NG pool (2) first
        normal = self._create_report(report_type='normal', qty_good=4.0)
        normal.write({'qty_ng': 2.0})
        normal.action_confirm()
        # Rework report recovering the 2 NG: normal node unit price ->
        # each recovered piece is paid like a normal piece
        rework = self._create_report(report_type='rework', qty_good=2.0)
        rework.action_confirm()
        self.assertTrue(rework.line_ids)
        for line in rework.line_ids:
            self.assertAlmostEqual(line.piece_unit_price, 0.5, places=4)
            line.piece_qty = 1.0
            # amount = operator qty x unit price = 1 x 0.5
            self.assertAlmostEqual(line.piece_amount, 1.0 * 0.5, places=4)
