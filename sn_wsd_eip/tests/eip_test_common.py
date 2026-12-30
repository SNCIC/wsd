"""Shared station-pass fixtures for the EIP collection tests.

Everything rides the lean MES kernel: one product, one linear DAG
route (A -> B -> C) with a work center per node, one MO per test, and
``mes.unit.action_pass`` as the pass channel. The EIP collection row
is born from the ``mes.pass.log`` create hook."""

from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, freeze_time, tagged

from odoo.addons.mes_core.tests.common import activate_routes


def eip_create_company(env, name):
    """Create an extra company for the isolation tests.

    Odoo 19 creates the partner of a new company without a company
    (``default_company_id=False``), but the Kingdee hook on
    ``res.partner.create`` assigns every new partner to the current
    company; the warehouse Odoo then builds for the new company (test
    mode only) fails its company check. Create the partner first,
    undo the Kingdee assignment (the plain write is not intercepted)
    and hand it to the company create, which then skips its own
    partner creation."""
    partner = env['res.partner'].create({'name': name, 'is_company': True})
    partner.write({'company_id': False})
    return env['res.company'].create({
        'name': name, 'partner_id': partner.id})


@tagged('post_install', '-at_install')
class EipCaptureCase(TransactionCase):
    """Route A(1003 FCT) -> B(1011 aging) -> C(unmapped): one mapped
    entry node, one mapped mid node, one deliberately unmapped node."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.product = cls.env['product.product'].create({
            'name': 'P-EIP', 'uom_id': cls.uom_unit.id,
            'default_code': 'DWG-EIP',
            'material_specification': 'DDS102 220V 5(60)A',
        })
        cls.wc_a = cls.env['mrp.workcenter'].create({
            'name': 'WC-EIP-FCT', 'station_code': 'WCEIPFCT'})
        cls.wc_b = cls.env['mrp.workcenter'].create({
            'name': 'WC-EIP-AGING', 'station_code': 'WCEIPAG'})
        cls.wc_c = cls.env['mrp.workcenter'].create({
            'name': 'WC-EIP-OTHER', 'station_code': 'WCEIPO'})
        # operation templates carry the station pass rights (master data):
        # every node runs one template, each station carries the template it
        # may run on operation_template_ids
        Template = cls.env['mes.operation.template']
        cls.tpl_a = Template.create({
            'code': 'EIPFCT', 'name': 'EIP-FCT', 'node_type': 'start',
            'company_id': cls.company.id,
        })
        cls.tpl_b = Template.create({
            'code': 'EIPAG', 'name': 'EIP-AGING', 'node_type': 'normal',
            'company_id': cls.company.id,
        })
        cls.tpl_c = Template.create({
            'code': 'EIPO', 'name': 'EIP-OTHER', 'node_type': 'normal',
            'company_id': cls.company.id,
        })
        cls.wc_a.write({'operation_template_ids': [
            fields.Command.set([cls.tpl_a.id])]})
        cls.wc_b.write({'operation_template_ids': [
            fields.Command.set([cls.tpl_b.id])]})
        cls.wc_c.write({'operation_template_ids': [
            fields.Command.set([cls.tpl_c.id])]})
        cls.route = cls.env['mes.route'].create({
            'name': 'RT-EIP', 'code': 'RTEIP', 'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_a = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'EIPFCT',
            'name': 'EIP-FCT',
            'node_type': 'start',
            'template_id': cls.tpl_a.id,
        })
        cls.node_b = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'EIPAG',
            'name': 'EIP-AGING',
            'node_type': 'normal',
            'min_stay_minutes': 60,
            'template_id': cls.tpl_b.id,
        })
        cls.node_c = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'code': 'EIPO',
            'name': 'EIP-OTHER',
            'node_type': 'normal',
            'template_id': cls.tpl_c.id,
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id,
             'from_node_id': cls.node_a.id, 'to_node_id': cls.node_b.id,
             'condition_type': 'pass'},
            {'route_id': cls.route.id,
             'from_node_id': cls.node_b.id, 'to_node_id': cls.node_c.id,
             'condition_type': 'pass'},
        ])
        # activation goes through the shared helper: the Kingdee gate (when
        # installed on the database) requires an audited route
        activate_routes(cls.route)
        Mapping = cls.env['sn.wsd.eip.operation.mapping']
        Mapping.create({'node_id': cls.node_a.id, 'info_code': '1003'})
        Mapping.create({'node_id': cls.node_b.id, 'info_code': '1011'})
        cls.nodes = {'a': cls.node_a, 'b': cls.node_b, 'c': cls.node_c}
        cls.wcs = {'a': cls.wc_a, 'b': cls.wc_b, 'c': cls.wc_c}

    # ------------------------------------------------------------------
    # fixtures
    # ------------------------------------------------------------------
    def _make_mo(self):
        """One manufacturing order on the shared route."""
        return self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 10,
            'company_id': self.company.id,
            'mes_route_id': self.route.id,
        })

    def _make_unit(self, sn_name, mo):
        """One tracked unit of the MO, waiting at the route entry."""
        return self.env['mes.unit'].create({
            'sn': sn_name,
            'unit_type': 'pcba',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': self.route.id,
            'company_id': mo.company_id.id,
            'allowed_next_node_ids': [
                fields.Command.set([self.node_a.id])],
        })

    def _unit(self, sn_name, mo):
        unit = self.env['mes.unit'].search([
            ('sn', '=', sn_name), ('mo_id', '=', mo.id)], limit=1)
        return unit or self._make_unit(sn_name, mo)

    def _make_workcenter(self, code):
        return self.env['mrp.workcenter'].create({
            'name': 'WC-%s' % code, 'station_code': code})

    def _wcs(self):
        return dict(self.wcs)

    def _pass(self, mo, wc_key, sn_name, result, repair=False):
        """One completed pass at the node of ``wc_key``. Aging nodes
        (min stay) get a check-in three hours before the verdict; an
        NG verdict may close its repair cycle so a re-test can
        follow."""
        node = self.nodes[wc_key]
        wc = self.wcs[wc_key]
        unit = self._unit(sn_name, mo)
        verdict = 'pass' if result == 'ok' else 'fail'
        if node.min_stay_minutes and not unit.aging_checkin_at:
            with freeze_time(fields.Datetime.now() - timedelta(hours=3)):
                unit.action_pass(node, wc, aging_action='check_in')
        res = unit.action_pass(node, wc, result=verdict)
        if verdict == 'fail' and repair and res.get('repair_order_id'):
            repair_order = self.env['mes.repair.order'].browse(
                res['repair_order_id'])
            repair_order.action_start_repair()
            repair_order.action_complete_repair()
        return unit

    def _rows(self, sn_name):
        return self.env['sn.wsd.eip.pass.record'].sudo().search([
            ('sn_name', '=', sn_name)])
