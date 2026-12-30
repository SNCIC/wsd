"""Station master-data pass rights (work center -> operation templates).

The station's ``operation_template_ids`` list is the only pass authority:

- a station carrying the node's operation template passes;
- a station without it gets the actionable 1022 (its own operations and
  the order's next step are in the message);
- a rework/retest node (second visit of the same operation, dedup-suffixed
  code) shares the template and passes on the same station;
- the node-level work center list (Kingdee accounting data) never takes
  part: filling it with an unrelated work center changes nothing.
"""

from datetime import datetime

from odoo.fields import Command
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes
from odoo.addons.sn_wsd_api.models.api_scan_pass import ApiUnprocessable


@tagged('post_install', '-at_install')
class TestStationMasterDataPass(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.company_registry = 'SMD'
        cls.product = cls.env['product.product'].create({
            'name': 'SMD Product', 'default_code': 'SMDPROD',
            'type': 'consu', 'is_storable': True,
        })
        Template = cls.env['mes.operation.template']
        cls.tpl_a = Template.create({
            'code': 'SMD-A', 'name': 'SMD Operation A', 'node_type': 'start',
            'company_id': cls.company.id,
        })
        cls.tpl_b = Template.create({
            'code': 'SMD-B', 'name': 'SMD Operation B', 'node_type': 'normal',
            'company_id': cls.company.id,
        })
        Workcenter = cls.env['mrp.workcenter']
        # one station, one operation: A1 runs A, B1 runs B, A9 runs nothing
        cls.wc_a1 = Workcenter.create({
            'name': 'SMD-A1', 'code': 'SMDA1', 'station_code': 'SMDA1',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_a.id])],
        })
        cls.wc_b1 = Workcenter.create({
            'name': 'SMD-B1', 'code': 'SMDB1', 'station_code': 'SMDB1',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
            'operation_template_ids': [Command.set([cls.tpl_b.id])],
        })
        cls.wc_a9 = Workcenter.create({
            'name': 'SMD-A9', 'code': 'SMDA9', 'station_code': 'SMDA9',
            'wc_type': 'station',
            'andon_consecutive_ng_limit': 0, 'andon_fpy_window': 0,
        })
        # route A -> B -> A again (retest): the third node keeps the
        # template and gets the dedup-suffixed code SMD-A-2
        cls.route = cls.env['mes.route'].create({
            'name': 'SMD Route', 'code': 'SMDRT', 'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        Node = cls.env['mes.route.node']
        cls.node_a = Node.create({
            'route_id': cls.route.id, 'sequence': 10, 'code': 'SMD-A',
            'name': 'SMD Operation A', 'node_type': 'start',
            'template_id': cls.tpl_a.id,
        })
        cls.node_b = Node.create({
            'route_id': cls.route.id, 'sequence': 20, 'code': 'SMD-B',
            'name': 'SMD Operation B', 'node_type': 'normal',
            'template_id': cls.tpl_b.id,
        })
        cls.node_a2 = Node.create({
            'route_id': cls.route.id, 'template_id': cls.tpl_a.id,
        })
        Edge = cls.env['mes.route.edge']
        Edge.create({
            'route_id': cls.route.id, 'from_node_id': cls.node_a.id,
            'to_node_id': cls.node_b.id, 'condition_type': 'pass',
        })
        Edge.create({
            'route_id': cls.route.id, 'from_node_id': cls.node_b.id,
            'to_node_id': cls.node_a2.id, 'condition_type': 'pass',
        })
        activate_routes(cls.route)
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.product.id, 'product_qty': 10,
            'date_start': datetime(2026, 6, 1, 8, 0, 0),
            'mes_route_id': cls.route.id, 'company_id': cls.company.id,
        })
        cls.mo.action_confirm()
        cls.employee = cls.env['hr.employee'].search(
            [('barcode', '=', 'SMDOP')], limit=1) or cls.env[
            'hr.employee'].create({'name': 'SMD Op', 'barcode': 'SMDOP'})
        cls.service = cls.env['sn.wsd.api.service']
        cls.unit = cls.service._resolve_or_create_unit(
            'SMD-SN-001', cls.wc_a1, cls.company)

    def _payload(self, **kw):
        payload = {
            'M_DATA_AUTH': 'SMD',
            'M_SN': 'SMD-SN-001',
            'M_WORK_STATIONSN': 'SMDA1',
            'M_EMP': 'SMDOP',
            'M_TEST_RESULT': 'OK',
        }
        payload.update(kw)
        return payload

    def test_01_station_with_operation_passes(self):
        """A1 carries operation A -> the start scan passes and the unit is
        parked on B."""
        self.assertEqual(self.node_a2.code, 'SMD-A-2')
        result = self.service.scan_pass(self._payload())
        self.assertTrue(result['ok'])
        unit = self.env['mes.unit'].sudo().search(
            [('sn', '=', 'SMD-SN-001')], limit=1)
        self.assertEqual(unit.current_node_id, self.node_a)
        self.assertEqual(unit.allowed_next_node_ids, self.node_b)

    def test_02_station_without_operation_gets_actionable_1022(self):
        """A9 carries no operation of this route -> graded 1022 whose
        message names A9's own operations and the order's next step."""
        with self.assertRaises(ApiUnprocessable) as ctx:
            self.service.scan_pass(self._payload(M_WORK_STATIONSN='SMDA9'))
        self.assertEqual(ctx.exception.error_code, 1022)
        message = str(ctx.exception)
        self.assertIn('SMD-A9', message)
        self.assertIn('SMD Operation A', message)
        self.assertIn('无', message)

    def test_03_retest_node_shares_the_template_and_passes(self):
        """The retest leg (same template, dedup code SMD-A-2) passes on the
        same station: template-based rights admit both visits."""
        self.service.scan_pass(self._payload())            # A on A1
        self.service.scan_pass(self._payload(
            M_WORK_STATIONSN='SMDB1'))                     # B on B1
        result = self.service.scan_pass(self._payload())   # A-2 on A1
        self.assertTrue(result['ok'])
        self.assertTrue(result['finished'])
        unit = self.env['mes.unit'].sudo().search(
            [('sn', '=', 'SMD-SN-001')], limit=1)
        self.assertEqual(unit.state, 'done')

    def test_04_kingdee_node_list_never_gates_passes(self):
        """Filling the node work center list (Kingdee-only data) with an
        unrelated work center changes nothing: A1 still passes, A9 is still
        rejected with 1022."""
        # the Kingdee sync writes the account work center on the node with
        # its unlocking contexts; business matching must ignore it
        self.node_a.with_context(
            sn_kingdee_syncing=True, mes_skip_route_lock=True,
        ).write({'workcenter_ids': [Command.link(self.wc_a9.id)]})
        result = self.service.scan_pass(self._payload())
        self.assertTrue(result['ok'])
        # a fresh unit for the rejection leg
        self.service._resolve_or_create_unit(
            'SMD-SN-002', self.wc_a1, self.company)
        with self.assertRaises(ApiUnprocessable) as ctx:
            self.service.scan_pass(self._payload(
                M_SN='SMD-SN-002', M_WORK_STATIONSN='SMDA9'))
        self.assertEqual(ctx.exception.error_code, 1022)
