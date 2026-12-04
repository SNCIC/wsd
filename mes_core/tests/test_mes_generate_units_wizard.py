# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesGenerateUnitsWizard(TransactionCase):
    """Requirement: custom-quantity MES unit generation wizard supporting
    partial batches, spare SNs above the order qty, and lot flow cards."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uniq = 'WZD' + uuid4().hex[:6].upper()
        cls.product = cls.env['product.product'].create({
            'name': 'Wizard Smart Meter FG',
            'type': 'consu',
            'is_storable': True,
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Wizard SMT Station',
            'wc_type': 'station',
            'station_code': f'{cls.uniq}-ST-SMT',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Wizard Serial Route',
            'code': f'RT-WZD-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_start = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
            'workcenter_ids': [fields.Command.set([cls.wc.id])],
        })
        cls.route.action_activate()

        cls.lot_route = cls.env['mes.route'].create({
            'name': 'Wizard Lot Route',
            'code': f'RT-WZDLOT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'lot_pass',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.lot_route.id,
            'sequence': 10,
            'code': 'LOTOP',
            'name': 'Lot Operation',
            'node_type': 'start',
        })
        cls.lot_route.action_activate()

    def _create_mo(self, qty=10.0, route=None):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'mes_route_id': (route or self.route).id,
        })
        mo.action_confirm()
        return mo

    def _make_wizard(self, mo, unit_type='pcba', qty=10.0, lot_size=1.0, prefix=None):
        return self.env['mes.generate.units.wizard'].create({
            'mo_id': mo.id,
            'unit_type': unit_type,
            'qty': qty,
            'lot_size': lot_size,
            'prefix': prefix,
        })

    def test_01_open_wizard_action_context(self):
        """The MO button opens the wizard with sensible defaults."""
        mo = self._create_mo(qty=10.0)
        action = mo.action_open_generate_mes_units_wizard()
        self.assertEqual(action['res_model'], 'mes.generate.units.wizard')
        self.assertEqual(action['view_mode'], 'form')
        self.assertEqual(action['target'], 'new')
        ctx = action['context']
        self.assertEqual(ctx['default_mo_id'], mo.id)
        self.assertEqual(ctx['default_unit_type'], 'pcba')
        self.assertEqual(ctx['default_qty'], 10.0)

        # Lot routes default to flow cards and prefill the remaining qty
        mo_lot = self._create_mo(qty=8.0, route=self.lot_route)
        action_lot = mo_lot.action_open_generate_mes_units_wizard()
        self.assertEqual(action_lot['context']['default_unit_type'], 'lot')
        self.assertEqual(action_lot['context']['default_qty'], 8.0)

        # MO without route refuses to open the wizard
        mo_noroute = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': 5.0,
        })
        with self.assertRaises(UserError):
            mo_noroute.action_open_generate_mes_units_wizard()

    def test_02_partial_generation_below_order_qty(self):
        """Generating fewer units than the order qty: batches can be completed
        across several wizard runs."""
        mo = self._create_mo(qty=10.0)
        wizard = self._make_wizard(mo, unit_type='pcba', qty=4.0)
        self.assertEqual(wizard.mo_qty, 10.0)
        self.assertEqual(wizard.existing_unit_count, 0)
        res = wizard.action_generate()
        # Success feedback: notification that closes the wizard dialog
        self.assertEqual(res['type'], 'ir.actions.client')
        self.assertEqual(res['tag'], 'display_notification')
        self.assertIn('Successfully generated 4', res['params']['message'])
        self.assertIn(mo.name, res['params']['message'])
        self.assertEqual(res['params']['next'], {'type': 'ir.actions.act_window_close'})

        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        units = mo.mes_unit_ids
        self.assertEqual(len(units), 4)
        self.assertEqual(mo.mes_unit_count, 4)
        self.assertEqual(set(units.mapped('unit_type')), {'pcba'})
        self.assertTrue(all(u.state == 'new' for u in units))
        self.assertTrue(all(u.qty == 1.0 and u.initial_qty == 1.0 for u in units))
        self.assertTrue(units.sorted('id')[0].sn.endswith('-00001'))

        # Second batch continues SN numbering from the existing count
        wizard2 = self._make_wizard(mo, unit_type='pcba', qty=6.0)
        self.assertEqual(wizard2.existing_unit_count, 4)
        wizard2.action_generate()
        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        self.assertEqual(mo.mes_unit_count, 10)
        all_sns = mo.mes_unit_ids.mapped('sn')
        self.assertEqual(len(set(all_sns)), 10)  # no duplicate SNs across batches

        # SNs follow the default prefix pattern MO-NAME-UNITTYPE-NNNNN
        self.assertTrue(all(sn.startswith(mo.name.replace('/', '-') + '-PCBA-') for sn in all_sns))

    def test_03_spare_generation_above_order_qty(self):
        """Generating more units than the order qty: the surplus is still
        created as spare SNs."""
        mo = self._create_mo(qty=5.0)
        wizard = self._make_wizard(mo, unit_type='fg', qty=7.0, prefix='SPARE-FG')
        wizard.action_generate()
        units = mo.mes_unit_ids.sorted('id')
        self.assertEqual(len(units), 7)
        self.assertEqual(set(units.mapped('unit_type')), {'fg'})
        self.assertTrue(all(sn.startswith('SPARE-FG-') for sn in units.mapped('sn')))

    def test_04_lot_flow_cards_with_lot_size(self):
        """Lot generation splits the requested qty into flow cards of lot_size."""
        mo = self._create_mo(qty=10.0, route=self.lot_route)
        wizard = self._make_wizard(mo, unit_type='lot', qty=10.0, lot_size=4.0)
        wizard.action_generate()

        lots = mo.mes_unit_ids.sorted('id')
        self.assertEqual(len(lots), 3)
        self.assertEqual([l.qty for l in lots], [4.0, 4.0, 2.0])
        self.assertEqual([l.initial_qty for l in lots], [4.0, 4.0, 2.0])
        self.assertEqual(set(lots.mapped('unit_type')), {'lot'})
        # Each card starts at the route start node
        self.assertEqual(lots.mapped('allowed_next_node_ids'), self.lot_route._get_start_nodes())

    def test_05_lot_generation_without_lot_size(self):
        """Direct calls without lot_size put the whole qty into a single flow card."""
        mo = self._create_mo(qty=6.0, route=self.lot_route)
        lots = mo.action_generate_mes_units(unit_type='lot', qty=6.0)
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots.qty, 6.0)
        self.assertEqual(lots.initial_qty, 6.0)

    def test_06_serialized_qty_must_be_whole(self):
        """Serialized unit generation requires a whole number >= 1."""
        mo = self._create_mo(qty=10.0)
        with self.assertRaises(UserError):
            mo.action_generate_mes_units(unit_type='pcba', qty=0.5)

    def test_07_wizard_validation_errors(self):
        """Wizard validates qty and lot size before generating."""
        mo = self._create_mo(qty=10.0)
        wizard = self._make_wizard(mo, unit_type='pcba', qty=0.0)
        with self.assertRaisesRegex(UserError, 'Quantity to generate must be greater than zero'):
            wizard.action_generate()
        wizard_lot = self._make_wizard(mo, unit_type='lot', qty=10.0, lot_size=0.0)
        with self.assertRaisesRegex(UserError, 'Qty per Lot / Flow Card must be greater than zero'):
            wizard_lot.action_generate()

    def test_08_existing_callers_still_work(self):
        """Legacy direct calls (API/tests) keep working with int qty."""
        mo = self._create_mo(qty=10.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=2)
        self.assertEqual(len(units), 2)
        units = mo.action_generate_mes_units(unit_type='pcba')
        self.assertEqual(len(units), 10)
        self.assertEqual(mo.mes_unit_count, 12)
