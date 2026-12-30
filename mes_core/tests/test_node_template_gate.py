# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""The template gate: route nodes exist only through the operation-template
library, and node identity derives from the template when the client does
not send it."""
from uuid import uuid4

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestNodeTemplateGate(TransactionCase):

    def _template(self, **extra):
        uniq = 'TG' + uuid4().hex[:6].upper()
        vals = {
            'code': f'TG-{uniq}', 'name': f'TG Op {uniq}',
            'node_type': 'normal', 'track_mode': 'sn_pass',
        }
        vals.update(extra)
        return self.env['mes.operation.template'].create(vals)

    def _route(self):
        uniq = 'TG' + uuid4().hex[:6].upper()
        return self.env['mes.route'].create({
            'name': f'TG Route {uniq}', 'code': f'RT-TG-{uniq}',
            'version': '1.0', 'default_track_mode': 'sn_pass'})

    def test_template_less_node_rejected(self):
        route = self._route()
        with self.assertRaises(ValidationError):
            self.env['mes.route.node'].create({
                'route_id': route.id, 'code': 'HAND', 'name': 'Hand-typed',
                'node_type': 'normal'})

    def test_designer_requires_template(self):
        route = self._route()
        with self.assertRaises(UserError):
            route.create_dag_node({
                'code': 'HAND', 'name': 'Hand-typed', 'node_type': 'normal'})

    def test_identity_derives_from_template(self):
        route = self._route()
        tpl = self._template()
        n1 = self.env['mes.route.node'].create({
            'route_id': route.id, 'template_id': tpl.id, 'node_type': 'start'})
        self.assertEqual(n1.code, tpl.code)
        self.assertEqual(n1.name, tpl.name)
        self.assertEqual(n1.track_mode, tpl.track_mode)
        # second visit of the same operation keeps the template and gets the
        # dedup suffix: station rights (template-based) admit both nodes
        n2 = self.env['mes.route.node'].create({
            'route_id': route.id, 'template_id': tpl.id})
        self.assertEqual(n2.template_id, tpl)
        self.assertEqual(n2.code, f'{tpl.code}-2')
        self.assertEqual(n2.name, tpl.name)

    def test_explicit_code_wins_over_derivation(self):
        route = self._route()
        tpl = self._template()
        node = self.env['mes.route.node'].create({
            'route_id': route.id, 'template_id': tpl.id, 'code': 'KEEP'})
        self.assertEqual(node.code, 'KEEP')

    def test_business_workcenters_follow_master_data(self):
        """The business work centers of a node are the stations configured
        on its operation — and live: reconfiguring the station list moves
        the node with it, route untouched."""
        wc_a1 = self.env['mrp.workcenter'].create({
            'name': 'TG A1', 'wc_type': 'station'})
        wc_a9 = self.env['mrp.workcenter'].create({
            'name': 'TG A9', 'wc_type': 'station'})
        tpl = self._template(workcenter_ids=[Command.set([wc_a1.id])])
        route = self._route()
        node = self.env['mes.route.node'].create({
            'route_id': route.id, 'template_id': tpl.id})
        self.assertEqual(node._business_workcenter_ids(), wc_a1)
        # master-data change re-routes the node instantly
        wc_a9.write({'operation_template_ids': [Command.link(tpl.id)]})
        self.assertEqual(node._business_workcenter_ids(), wc_a1 + wc_a9)
        # node-level list (Kingdee-only) never joins the business set
        node.write({'workcenter_ids': [Command.link(wc_a9.id)]})
        self.assertEqual(node._business_workcenter_ids(), wc_a1 + wc_a9)

    def test_migration_context_exempts_the_gate(self):
        route = self._route()
        node = self.env['mes.route.node'].with_context(
            mes_skip_template_check=True).create({
                'route_id': route.id, 'code': 'LEGACY', 'name': 'Legacy',
                'node_type': 'normal'})
        self.assertFalse(node.template_id)

    def test_station_runs_at_most_one_operation(self):
        """One station, one operation: a station configured with two
        operations makes scan-pass resolution ambiguous."""
        station = self.env['mrp.workcenter'].create({
            'name': 'TG Single', 'wc_type': 'station',
            'operation_template_ids': [Command.set([self._template().id])]})
        with self.assertRaises(ValidationError):
            station.write({
                'operation_template_ids': [
                    Command.link(self._template().id)]})

    def test_operation_side_write_enforces_the_rule_too(self):
        """Linking a second operation onto an occupied station from the
        operation form is rejected as well."""
        station = self.env['mrp.workcenter'].create({'name': 'TG Occ'})
        self._template(workcenter_ids=[Command.set([station.id])])
        with self.assertRaises(ValidationError):
            self._template(workcenter_ids=[Command.set([station.id])])

    def test_one_operation_on_several_stations(self):
        """The reverse direction is fine: one operation, many stations."""
        stations = self.env['mrp.workcenter'].create([
            {'name': 'TG Multi 1'}, {'name': 'TG Multi 2'}])
        tpl = self._template(
            workcenter_ids=[Command.set(stations.ids)])
        self.assertEqual(stations.operation_template_ids, tpl)
