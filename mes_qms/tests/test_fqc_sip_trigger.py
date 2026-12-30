# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestFqcSipTrigger(TransactionCase):
    """FQC inspections created automatically from the FQC SIP (qms.spec
    auto_trigger): the quality document owns the trigger, not the route
    node (the former node-level trigger_fqc flag is gone)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['qms.spec'].search([]).write({'active': False})
        cls.company = cls.env.company

        cls.fg_product = cls.env['product.product'].create({
            'name': 'FQC Trigger Energy Meter',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.env['product.category'].create({
                'name': 'FQC Trigger Electronics',
            }).id,
        })

        cls.wc_pack = cls.env['mrp.workcenter'].create({
            'name': 'FQC Trigger Packing Line',
            'wc_type': 'station',
            'station_code': 'FQC-PACK-01',
        })

    def _node_fqcs(self, mo, node, include_cancelled=True):
        """FQC inspections triggered for the given MO at the given route node."""
        domain = [
            ('stage', '=', 'fqc'),
            ('mo_id', '=', mo.id),
            ('node_id', '=', node.id),
        ]
        if not include_cancelled:
            domain.append(('state', '!=', 'cancelled'))
        return self.env['qms.inspection'].search(domain)

    def _make_trigger_route(self):
        """Active route with one start node carrying no quality flags."""
        route = self.env['mes.route'].create({
            'name': 'FQC SIP Trigger Route',
            'code': 'RT-FQC-SIP-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        tpl = self.env['mes.operation.template'].create({
            'code': 'ASM2-' + uuid4().hex[:6].upper(),
            'name': 'Final Assembly 2',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [Command.set([self.wc_pack.id])],
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'template_id': tpl.id,
            'code': 'ASM2',
            'name': 'Final Assembly 2',
            'node_type': 'start',
        })
        activate_routes(route)
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': 10.0,
            'mes_route_id': route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo, node

    def _make_fqc_spec(self, auto=True):
        return self.env['qms.spec'].create({
            'name': 'FQC SIP %s' % ('Auto' if auto else 'Manual'),
            'code': 'SIP-FQC-%s' % ('TRIG-ON' if auto else 'TRIG-OFF'),
            'stage': 'fqc',
            'product_id': self.fg_product.id,
            'auto_trigger': auto,
        })

    # ------------------------------------------------------------------
    # SIP "Auto Create Inspection" automatic trigger
    # ------------------------------------------------------------------
    def test_10_sip_trigger_creates_fqc_on_good_output(self):
        """An FQC SIP with auto_trigger auto-creates one FQC per MO+node (AQL
        on MO planned qty) on the first good output, without duplicates."""
        spec = self._make_fqc_spec(auto=True)
        mo, node = self._make_trigger_route()
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-SIP', qty=2)

        units[0].action_pass(node, self.wc_pack, result='pass')
        fqcs = self._node_fqcs(mo, node)
        self.assertEqual(len(fqcs), 1)
        fqc = fqcs[0]
        self.assertEqual(fqc.state, 'draft')
        self.assertEqual(fqc.product_id, self.fg_product)
        self.assertEqual(fqc.workcenter_id, self.wc_pack)
        self.assertEqual(fqc.spec_id, spec)
        self.assertEqual(fqc.total_qty, 10)  # AQL based on MO planned qty

        # A second good output at the same node does not duplicate the FQC
        units[1].action_pass(node, self.wc_pack, result='pass')
        self.assertEqual(len(self._node_fqcs(mo, node)), 1)

        # Cancelling it -> the next good output creates a fresh FQC
        # (Odoo 19: qms.inspection cancelled state is 'cancelled')
        fqc.action_cancel()
        self.assertEqual(fqc.state, 'cancelled')
        more = mo.action_generate_mes_units(unit_type='fg', prefix='FG-SIP2', qty=1)
        more[0].action_pass(node, self.wc_pack, result='pass')
        active = self._node_fqcs(mo, node, include_cancelled=False)
        self.assertEqual(len(active), 1)
        self.assertEqual(active.state, 'draft')

    def test_11_sip_without_trigger_creates_no_fqc(self):
        """An FQC SIP without the auto flag (or no SIP at all) never
        auto-creates FQC inspections."""
        mo, node = self._make_trigger_route()
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NOTRIG', qty=1)
        units[0].action_pass(node, self.wc_pack, result='pass')
        self.assertFalse(self._node_fqcs(mo, node))

        self._make_fqc_spec(auto=False)
        more = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NOTRIG2', qty=1)
        more[0].action_pass(node, self.wc_pack, result='pass')
        self.assertFalse(self._node_fqcs(mo, node))

    def test_12_route_node_flag_removed(self):
        """The trigger moved off the process route: mes.route.node carries no
        quality trigger flag anymore."""
        self.assertNotIn('trigger_fqc', self.env['mes.route.node']._fields)
