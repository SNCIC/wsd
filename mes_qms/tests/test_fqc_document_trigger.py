# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestFqcDocumentTrigger(TransactionCase):
    """FQC inspections triggered automatically by MES route nodes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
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

    def _make_trigger_route(self, trigger=True):
        """Active route whose start node enables (or not) the FQC trigger."""
        route = self.env['mes.route'].create({
            'name': 'FQC Node Trigger Route',
            'code': 'RT-FQC-NODE-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'ASM2',
            'name': 'Final Assembly 2',
            'node_type': 'start',
            'trigger_fqc': trigger,
            'workcenter_ids': [Command.set([self.wc_pack.id])],
        })
        route.action_activate()
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': 10.0,
            'mes_route_id': route.id,
        })
        mo.action_confirm()
        return mo, node

    # ------------------------------------------------------------------
    # Route node "Trigger FQC" automatic trigger
    # ------------------------------------------------------------------
    def test_10_node_trigger_creates_fqc_on_good_output(self):
        """A node with trigger_fqc auto-creates one FQC per MO+node (AQL on MO
        planned qty) on the first good output, without duplicates."""
        mo, node = self._make_trigger_route(trigger=True)
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NODE', qty=2)

        units[0].action_pass(node, self.wc_pack, result='pass')
        fqcs = self._node_fqcs(mo, node)
        self.assertEqual(len(fqcs), 1)
        fqc = fqcs[0]
        self.assertEqual(fqc.state, 'draft')
        self.assertEqual(fqc.product_id, self.fg_product)
        self.assertEqual(fqc.workcenter_id, self.wc_pack)
        self.assertEqual(fqc.total_qty, 10)  # AQL based on MO planned qty

        # A second good output at the same node does not duplicate the FQC
        units[1].action_pass(node, self.wc_pack, result='pass')
        self.assertEqual(len(self._node_fqcs(mo, node)), 1)

        # Cancelling it -> the next good output creates a fresh FQC
        # (Odoo 19: qms.inspection cancelled state is 'cancelled')
        fqc.action_cancel()
        self.assertEqual(fqc.state, 'cancelled')
        more = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NODE2', qty=1)
        more[0].action_pass(node, self.wc_pack, result='pass')
        active = self._node_fqcs(mo, node, include_cancelled=False)
        self.assertEqual(len(active), 1)
        self.assertEqual(active.state, 'draft')

    def test_11_node_without_trigger_creates_no_fqc(self):
        """Nodes without trigger_fqc never auto-create FQC inspections."""
        mo, node = self._make_trigger_route(trigger=False)
        self.assertFalse(node.trigger_fqc)
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NOTRIG', qty=1)
        units[0].action_pass(node, self.wc_pack, result='pass')
        self.assertFalse(self._node_fqcs(mo, node))
