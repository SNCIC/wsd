# Part of Odoo. See LICENSE file for full copyright and licensing details.

from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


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
        cls.tpl_start = cls.env['mes.operation.template'].create({
            'code': f'{cls.uniq}-SMT', 'name': 'SMT Placement', 'node_type': 'start',
        })
        cls.wc.write({'operation_template_ids': [fields.Command.link(cls.tpl_start.id)]})
        cls.route = cls.env['mes.route'].create({
            'name': 'Wizard Serial Route',
            'code': f'RT-WZD-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_start = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_start.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        activate_routes(cls.route)

        cls.lot_route = cls.env['mes.route'].create({
            'name': 'Wizard Lot Route',
            'code': f'RT-WZDLOT-{cls.uniq}',
            'version': '1.0',
            'default_track_mode': 'lot_pass',
        })
        cls.env['mes.route.node'].create({
            'route_id': cls.lot_route.id,
            'sequence': 10,
            'template_id': cls.env['mes.operation.template'].create({
                'code': f'{cls.uniq}-LOTOP', 'name': 'Lot Operation',
                'node_type': 'start',
            }).id,
            'code': 'LOTOP',
            'name': 'Lot Operation',
            'node_type': 'start',
        })
        activate_routes(cls.lot_route)

    def _create_mo(self, qty=10.0, route=None):
        mo = self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'mes_route_id': (route or self.route).id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _make_wizard(self, mo, unit_type='pcba', qty=10.0, lot_size=1.0, prefix=None,
                      sn_mode='auto', sn_start='1', sn_end=False, sn_padding=5):
        return self.env['mes.generate.units.wizard'].create({
            'mo_id': mo.id,
            'unit_type': unit_type,
            'qty': qty,
            'lot_size': lot_size,
            'prefix': prefix,
            'sn_mode': sn_mode,
            'sn_start': sn_start,
            'sn_end': sn_end,
            'sn_padding': sn_padding,
        })

    def _make_range_wizard(self, mo, sn_start, sn_end, sn_padding=3, unit_type='pcba', prefix=None):
        return self._make_wizard(
            mo, unit_type=unit_type, qty=1.0, prefix=prefix,
            sn_mode='range', sn_start=sn_start, sn_end=sn_end, sn_padding=sn_padding,
        )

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
        # Single-unit MOs default to the custom SN range mode
        self.assertEqual(ctx['default_sn_mode'], 'range')

        # Lot routes default to flow cards, prefill the remaining qty and
        # keep the auto numbering (ranges do not apply to flow cards)
        mo_lot = self._create_mo(qty=8.0, route=self.lot_route)
        action_lot = mo_lot.action_open_generate_mes_units_wizard()
        self.assertEqual(action_lot['context']['default_unit_type'], 'lot')
        self.assertEqual(action_lot['context']['default_qty'], 8.0)
        self.assertEqual(action_lot['context']['default_sn_mode'], 'auto')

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
        self.assertTrue(units.sorted('id')[0].sn.endswith('00001'))

        # Second batch continues SN numbering from the existing count
        wizard2 = self._make_wizard(mo, unit_type='pcba', qty=6.0)
        self.assertEqual(wizard2.existing_unit_count, 4)
        wizard2.action_generate()
        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        self.assertEqual(mo.mes_unit_count, 10)
        all_sns = mo.mes_unit_ids.mapped('sn')
        self.assertEqual(len(set(all_sns)), 10)  # no duplicate SNs across batches

        # SNs follow the default prefix pattern MO-NAME-UNITTYPENNNNN (number
        # glued to the prefix, no separator)
        self.assertTrue(all(sn.startswith(mo.name.replace('/', '-') + '-PCBA') for sn in all_sns))

    def test_03_spare_generation_above_order_qty(self):
        """Generating more units than the order qty: the surplus is still
        created as spare SNs."""
        mo = self._create_mo(qty=5.0)
        wizard = self._make_wizard(mo, unit_type='fg', qty=7.0, prefix='SPARE-FG')
        wizard.action_generate()
        units = mo.mes_unit_ids.sorted('id')
        self.assertEqual(len(units), 7)
        self.assertEqual(set(units.mapped('unit_type')), {'fg'})
        self.assertTrue(all(sn.startswith('SPARE-FG') for sn in units.mapped('sn')))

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

    # ------------------------------------------------------------------
    # Range mode: explicit SN number range, independent of the MO qty
    # ------------------------------------------------------------------

    def test_09_range_generation_001_to_100(self):
        """A 1-100 range generates exactly 100 units, regardless of the (much
        smaller) order quantity. With no prefix the numbers ARE the SNs."""
        mo = self._create_mo(qty=8.0)
        wizard = self._make_range_wizard(mo, sn_start='1', sn_end='100')
        self.assertEqual(wizard.range_unit_count, 100)
        wizard.action_generate()

        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        units = mo.mes_unit_ids
        self.assertEqual(len(units), 100)
        self.assertEqual(mo.mes_unit_count, 100)
        self.assertEqual(set(units.mapped('unit_type')), {'pcba'})
        self.assertTrue(all(u.qty == 1.0 and u.initial_qty == 1.0 for u in units))
        sns = set(units.mapped('sn'))
        self.assertIn('1', sns)
        self.assertIn('100', sns)
        self.assertEqual(len(sns), 100)
        # every unit may start at the route start node
        self.assertTrue(all(
            u.allowed_next_node_ids == self.node_start for u in units))

    def test_10_range_not_bound_to_order_qty(self):
        """Range counts far above and below the order qty are both valid."""
        mo = self._create_mo(qty=20000.0)
        units = mo.action_generate_mes_units(
            unit_type='fg', sn_start=101, sn_end=300, sn_padding=5)
        self.assertEqual(len(units), 200)
        # and a range larger than the qty works too (spare numbering)
        units2 = mo.action_generate_mes_units(
            unit_type='fg', sn_start=500, sn_end=900, sn_padding=5)
        self.assertEqual(len(units2), 401)
        self.assertEqual(mo.mes_unit_count, 601)

    def test_11_range_custom_prefix_and_padding(self):
        """Custom prefix and padding shape the generated SNs."""
        mo = self._create_mo(qty=10.0)
        units = mo.action_generate_mes_units(
            unit_type='pcba', prefix='BOARD', sn_start=7, sn_end=9, sn_padding=4)
        self.assertEqual(units.mapped('sn'), ['BOARD0007', 'BOARD0008', 'BOARD0009'])

    def test_12_range_duplicate_sns_rejected(self):
        """Regenerating an overlapping range fails with the conflicting SNs."""
        mo = self._create_mo(qty=10.0)
        mo.action_generate_mes_units(unit_type='pcba', prefix='DUP', sn_start=1, sn_end=5, sn_padding=3)
        # exact overlap
        with self.assertRaisesRegex(UserError, 'DUP001'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='DUP', sn_start=1, sn_end=3, sn_padding=3)
        # partial overlap
        with self.assertRaisesRegex(UserError, 'DUP004'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='DUP', sn_start=3, sn_end=8, sn_padding=3)
        # same number rendered with a different padding still conflicts logically
        with self.assertRaisesRegex(UserError, 'DUP002'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='DUP', sn_start=2, sn_end=2, sn_padding=5)
        # a disjoint range is fine
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='DUP', sn_start=6, sn_end=9, sn_padding=3)
        self.assertEqual(len(units), 4)
        self.assertEqual(mo.mes_unit_count, 9)

    def test_13_range_validation_errors(self):
        """Range guard clauses: lot type, digits-only, 18-digit cap, start/end
        order, and padding limits (padding only applies with a prefix)."""
        mo = self._create_mo(qty=10.0)
        with self.assertRaisesRegex(UserError, 'only supported for single-unit'):
            mo.action_generate_mes_units(unit_type='lot', sn_start='1', sn_end='10')
        with self.assertRaisesRegex(UserError, 'digits only'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='12A', sn_end='20')
        with self.assertRaisesRegex(UserError, 'cannot exceed 18 digits'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='1' * 19, sn_end='2' * 19)
        with self.assertRaisesRegex(UserError, 'Start number must be at least 1'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='0', sn_end='10')
        with self.assertRaisesRegex(UserError, 'cannot be lower than start'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='10', sn_end='5')
        # padding checks only apply when a prefix is given
        with self.assertRaisesRegex(UserError, 'padding must be between 1 and 10'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='P', sn_start='1', sn_end='10', sn_padding=0)
        # 100000 does not fit in 5 digits
        with self.assertRaisesRegex(UserError, 'does not fit in 5 digit'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='P', sn_start='1', sn_end='100000', sn_padding=5)
        # wizard-level validation mirrors the model-level one
        wizard = self._make_range_wizard(mo, sn_start='10', sn_end='5')
        with self.assertRaisesRegex(UserError, 'cannot be lower than start'):
            wizard.action_generate()

    def test_14_range_bulk_sql_path(self):
        """Ranges at or above BULK_CREATE_THRESHOLD insert through the
        generate_series statement and land identically to the ORM path."""
        mo = self._create_mo(qty=5.0)
        unit_model = self.env['mes.unit']
        count = unit_model.BULK_CREATE_THRESHOLD + 1
        import time
        t0 = time.time()
        units = mo.action_generate_mes_units(
            unit_type='pcba', prefix='BULK', sn_start=1, sn_end=count, sn_padding=5)
        elapsed = time.time() - t0

        self.assertEqual(len(units), count)
        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        self.assertEqual(mo.mes_unit_count, count)
        prefix = 'BULK'
        sns = set(units.mapped('sn'))
        self.assertIn('BULK00001', sns)
        self.assertIn(f"BULK{count:05d}", sns)
        self.assertEqual(len(sns), count)
        # spot-check ORM-visible columns written by the raw INSERT
        sample = units[:1] + units[-1:]
        for u in sample:
            self.assertEqual(u.unit_type, 'pcba')
            self.assertEqual((u.qty, u.initial_qty), (1.0, 1.0))
            self.assertEqual(u.state, 'new')
            self.assertEqual(u.mo_id, mo)
            self.assertEqual(u.product_id, mo.product_id)
            self.assertEqual(u.route_id, mo.mes_route_id)
            self.assertEqual(u.company_id, mo.company_id)
            self.assertTrue(u.create_uid)
            self.assertTrue(u.create_date)
        self.assertEqual(sample.mapped('allowed_next_node_ids'), self.node_start)
        # 2001 rows via one INSERT should stay well under a second-ish budget;
        # generous CI margin to avoid flakiness
        self.assertLess(elapsed, 15.0)

    def test_15_range_below_threshold_uses_orm(self):
        """Small ranges keep using the ORM create() path."""
        from unittest.mock import patch
        mo = self._create_mo(qty=5.0)
        with patch.object(type(self.env['mes.unit']), '_create_units_by_range',
                          side_effect=AssertionError('should not bulk insert')) as mock_bulk:
            units = mo.action_generate_mes_units(
                unit_type='pcba', prefix='ORM', sn_start=1, sn_end=3, sn_padding=5)
        mock_bulk.assert_not_called()
        self.assertEqual(units.mapped('sn'), ['ORM00001', 'ORM00002', 'ORM00003'])

    def test_16_lot_resets_range_mode(self):
        """Switching the wizard to Lot / Flow Cards resets a range sn_mode."""
        mo = self._create_mo(qty=10.0)
        wizard = self._make_range_wizard(mo, sn_start=1, sn_end=100, sn_padding=3)
        wizard.unit_type = 'lot'
        wizard._onchange_unit_type()
        self.assertEqual(wizard.sn_mode, 'auto')

    # ------------------------------------------------------------------
    # Range mode without a prefix: the start/end numbers ARE the complete SNs
    # ------------------------------------------------------------------

    def test_17_range_without_prefix_generates_complete_sns(self):
        """Leaving the prefix empty generates the start/end numbers verbatim as
        complete SNs (e.g. 126120000001-126120000012), independent of the MO qty."""
        mo = self._create_mo(qty=8.0)
        wizard = self._make_range_wizard(mo, sn_start='126120000001', sn_end='126120000012')
        self.assertEqual(wizard.range_unit_count, 12)
        wizard.action_generate()

        mo.invalidate_recordset(['mes_unit_ids', 'mes_unit_count'])
        units = mo.mes_unit_ids.sorted('sn')
        self.assertEqual(len(units), 12)
        self.assertEqual(mo.mes_unit_count, 12)
        self.assertEqual(set(units.mapped('unit_type')), {'pcba'})
        self.assertTrue(all(u.qty == 1.0 and u.initial_qty == 1.0 for u in units))
        self.assertTrue(all(u.state == 'new' for u in units))
        expected = [f'1261200000{n:02d}' for n in range(1, 13)]
        self.assertEqual(units.mapped('sn'), expected)
        self.assertTrue(all(u.allowed_next_node_ids == self.node_start for u in units))

    def test_18_range_without_prefix_keeps_leading_zeros(self):
        """The width of the start number is kept: leading zeros survive."""
        mo = self._create_mo(qty=5.0)
        units = mo.action_generate_mes_units(
            unit_type='fg', sn_start='000000012345', sn_end='000000012350')
        expected = [f'0000000123{n:02d}' for n in range(45, 51)]
        self.assertEqual(units.sorted('sn').mapped('sn'), expected)

    def test_19_range_without_prefix_validation(self):
        """Range guard clauses on the numbers themselves: digits only, 18-digit
        cap, start >= 1, and start <= end (wizard mirrors the model)."""
        mo = self._create_mo(qty=10.0)
        with self.assertRaisesRegex(UserError, 'digits only'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='12612000000A', sn_end='126120000012')
        with self.assertRaisesRegex(UserError, 'cannot exceed 18 digits'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='1' * 19, sn_end='2' * 19)
        with self.assertRaisesRegex(UserError, 'Start number must be at least 1'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='0', sn_end='10')
        wizard = self._make_range_wizard(mo, sn_start='126120000012', sn_end='126120000001')
        self.assertEqual(wizard.range_unit_count, 0)
        with self.assertRaisesRegex(UserError, 'cannot be lower than start'):
            wizard.action_generate()

    def test_20_range_without_prefix_conflicts(self):
        """Conflicts among plain numeric SNs are detected numerically across
        widths; prefix-family SNs never collide with a plain numeric range."""
        mo = self._create_mo(qty=10.0)
        mo.action_generate_mes_units(unit_type='pcba', sn_start='126120000001', sn_end='126120000005')
        # overlapping regeneration lists the conflicting SNs
        with self.assertRaisesRegex(UserError, '126120000003'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='126120000003', sn_end='126120000008')
        # a shorter digit SN inside the numeric range is a logical conflict
        self.env['mes.unit'].create({
            'sn': '42',
            'unit_type': 'pcba',
            'qty': 1.0,
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': mo.mes_route_id.id,
        })
        with self.assertRaisesRegex(UserError, '42'):
            mo.action_generate_mes_units(unit_type='pcba', sn_start='40', sn_end='45')
        # the same numbers WITH a prefix are a different family and coexist
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='N', sn_start='40', sn_end='42', sn_padding=3)
        self.assertEqual(units.mapped('sn'), ['N040', 'N041', 'N042'])
        self.assertEqual(mo.mes_unit_count, 9)

    def test_21_range_without_prefix_bulk_sql_path(self):
        """Prefix-less ranges at or above BULK_CREATE_THRESHOLD insert through
        the generate_series statement with the plain padded-number expression."""
        mo = self._create_mo(qty=5.0)
        count = self.env['mes.unit'].BULK_CREATE_THRESHOLD + 1
        units = mo.action_generate_mes_units(
            unit_type='pcba', sn_start='500000000001', sn_end=f'5000000{count:05d}')
        self.assertEqual(len(units), count)
        sns = set(units.mapped('sn'))
        self.assertEqual(len(sns), count)
        self.assertIn('500000000001', sns)
        self.assertIn(f'5000000{count:05d}', sns)
        # spot-check the raw-INSERT columns
        for u in units[:1] + units[-1:]:
            self.assertEqual(u.unit_type, 'pcba')
            self.assertEqual((u.qty, u.initial_qty), (1.0, 1.0))
            self.assertEqual(u.state, 'new')
            self.assertEqual(u.mo_id, mo)
            self.assertTrue(u.create_uid)
        self.assertEqual((units[:1] + units[-1:]).mapped('allowed_next_node_ids'), self.node_start)

    def test_22_range_with_prefix_padding_still_enforced(self):
        """With a prefix the padding keeps its meaning and its limits."""
        mo = self._create_mo(qty=10.0)
        units = mo.action_generate_mes_units(unit_type='pcba', prefix='P', sn_start='7', sn_end='9', sn_padding=4)
        self.assertEqual(units.mapped('sn'), ['P0007', 'P0008', 'P0009'])
        with self.assertRaisesRegex(UserError, 'does not fit in 2 digit'):
            mo.action_generate_mes_units(unit_type='pcba', prefix='P', sn_start='1', sn_end='100', sn_padding=2)

    def test_23_output_qty_sums_done_units_only(self):
        """MO output qty aggregates done unit quantities, ignoring other states."""
        mo = self._create_mo(qty=10.0)
        units = mo.action_generate_mes_units(unit_type='pcba', qty=4.0)
        units[0].write({'state': 'done'})
        units[1].write({'state': 'done'})
        units[2].write({'state': 'scrapped'})
        # units[3] stays 'new'
        mo.invalidate_recordset(['mes_output_qty', 'mes_unit_count', 'mes_done_unit_count', 'mes_scrapped_unit_count'])
        self.assertEqual(mo.mes_output_qty, 2.0)
        self.assertEqual(mo.mes_unit_count, 4)
        self.assertEqual(mo.mes_done_unit_count, 2)
        self.assertEqual(mo.mes_scrapped_unit_count, 1)

        # Zero output before anything passes
        mo2 = self._create_mo(qty=5.0)
        mo2.action_generate_mes_units(unit_type='pcba', qty=3.0)
        mo2.invalidate_recordset(['mes_output_qty'])
        self.assertEqual(mo2.mes_output_qty, 0.0)

    def test_24_output_qty_sums_lot_card_quantities(self):
        """Lot flow cards contribute their qty, not a unit count."""
        mo = self._create_mo(qty=10.0, route=self.lot_route)
        lots = mo.action_generate_mes_units(unit_type='lot', qty=10.0, lot_size=4.0)
        self.assertEqual([l.qty for l in lots.sorted('id')], [4.0, 4.0, 2.0])
        lots.sorted('id')[:2].write({'state': 'done'})  # 8.0 passed
        mo.invalidate_recordset(['mes_output_qty'])
        self.assertEqual(mo.mes_output_qty, 8.0)
