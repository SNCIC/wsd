# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesSmtReelPokaTracePaste(TransactionCase):
    """Requirement 6/7/8: reel dual-station poka-yoke, material reverse trace
    wizard, and the shopfloor PDA solder paste app RPCs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.vendor = cls.env['res.partner'].create({
            'name': 'Fenghua Electronics Co.',
            'is_company': True,
        })

        cls.pcba_product = cls.env['product.product'].create({
            'name': 'Smart Meter Main PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.cap_100nf = cls.env['product.product'].create({
            'name': '0603 100nF Capacitor',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.res_10k = cls.env['product.product'].create({
            'name': '0603 10K Resistor',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.paste_product = cls.env['product.product'].create({
            'name': 'SAC305 Lead-Free Solder Paste',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'is_solder_paste': True,
        })

        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.cap_100nf.id,
                    'product_qty': 8.0,
                    'mount_side': 'bot',
                    'designators': 'C1-C8',
                    'feed_mode': 'reel',
                }),
            ],
        })

        cls.wc_printer = cls.env['mrp.workcenter'].create({
            'name': 'SMT Printer 1',
            'wc_type': 'station',
            'station_code': 'ST-PRT-01',
        })
        cls.wc_smt_bot = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line 1 BOT',
            'wc_type': 'station',
            'station_code': 'ST-SMT-BOT-01',
        })
        cls.wc_smt_top = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line 1 TOP',
            'wc_type': 'station',
            'station_code': 'ST-SMT-TOP-01',
        })

        # The tracking mode is pinned: the plant default of a new route on
        # this database is batch quantity reporting, while this suite traces
        # boards through SN passes.
        cls.uniq = 'DS2' + uuid4().hex[:6].upper()
        cls.route = cls.env['mes.route'].create({
            'name': 'Double-Side PCBA Route',
            'code': 'RT-DS-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_bot = cls.env['mes.operation.template'].create({
            'code': f'SMT_BOT-{cls.uniq}',
            'name': 'SMT BOT',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_smt_bot.id])],
        })
        cls.node_bot = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_bot.id,
            'code': 'SMT_BOT',
            'name': 'SMT BOT',
            'node_type': 'start',
        })
        cls.tpl_top = cls.env['mes.operation.template'].create({
            'code': f'SMT_TOP-{cls.uniq}',
            'name': 'SMT TOP',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_smt_top.id])],
        })
        cls.node_top = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_top.id,
            'code': 'SMT_TOP',
            'name': 'SMT TOP',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_bot.id,
            'to_node_id': cls.node_top.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.pcba_product.id,
            'product_qty': 10.0,
            'bom_id': cls.bom.id,
            'mes_route_id': cls.route.id,
        })

        # BOT program with two slots accepting the same capacitor product
        cls.prog_bot = cls.env['mes.smt.program'].create({
            'name': 'PCBA BOT Program',
            'code': 'PRG-BOT-01',
            'product_id': cls.pcba_product.id,
            'bom_id': cls.bom.id,
            'mount_side': 'bot',
            'slot_ids': [
                fields.Command.create({'slot_no': 'B01', 'product_id': cls.cap_100nf.id}),
                fields.Command.create({'slot_no': 'B02', 'product_id': cls.cap_100nf.id}),
            ],
        })
        cls.prog_bot.action_activate()

    # ------------------------------------------------------------------
    # Requirement 6: same reel cannot be active on two machines / slots
    # ------------------------------------------------------------------

    def test_07_reel_dual_station_poka_yoke(self):
        feed_model = self.env['mes.station.feed']
        reel = self.env['stock.lot'].create({
            'name': 'R-REQ6-0001',
            'product_id': self.cap_100nf.id,
            'vendor_lot': 'DC2026W50',
            'vendor_id': self.vendor.id,
        })
        t0 = datetime(2026, 12, 1, 8, 0, 0)

        # Baseline: valid load on BOT line slot B01
        feed1 = feed_model.action_load_reel(
            self.mo, self.wc_smt_bot, self.prog_bot, 'B01', reel, now=t0
        )
        self.assertTrue(feed1.is_active)

        # Same reel on a different machine (TOP line) -> must be blocked,
        # with the error naming the machine/slot where the reel is active now
        with self.assertRaises(UserError) as ctx_err:
            feed_model.action_load_reel(
                self.mo, self.wc_smt_top, self.prog_bot, 'B01', reel, now=t0 + timedelta(minutes=5)
            )
        self.assertIn('SMT Line 1 BOT', str(ctx_err.exception))
        self.assertIn('R-REQ6-0001', str(ctx_err.exception))
        self.assertIn('B01', str(ctx_err.exception))

        # Same reel on the same machine but a different slot -> also blocked
        with self.assertRaises(UserError):
            feed_model.action_load_reel(
                self.mo, self.wc_smt_bot, self.prog_bot, 'B02', reel, now=t0 + timedelta(minutes=6)
            )

        # Same reel on the very same machine + slot (re-scan / splice) -> allowed,
        # previous feed auto-closed
        feed1b = feed_model.action_load_reel(
            self.mo, self.wc_smt_bot, self.prog_bot, 'B01', reel, now=t0 + timedelta(minutes=7)
        )
        self.assertFalse(feed1.is_active)
        self.assertTrue(feed1b.is_active)

        # Unload then transfer to the other machine -> allowed
        feed1b.action_unload(now=t0 + timedelta(minutes=10))
        feed2 = feed_model.action_load_reel(
            self.mo, self.wc_smt_top, self.prog_bot, 'B01', reel, now=t0 + timedelta(minutes=11)
        )
        self.assertTrue(feed2.is_active)
        self.assertEqual(feed2.workcenter_id, self.wc_smt_top)

    # ------------------------------------------------------------------
    # Requirement 7: material reverse traceability (feed grid + unit button)
    # ------------------------------------------------------------------

    def test_08_material_trace_wizard_and_unit_feeds_button(self):
        feed_model = self.env['mes.station.feed']

        reel_a = self.env['stock.lot'].create({
            'name': 'R-REQ7-0001',
            'product_id': self.cap_100nf.id,
            'vendor_lot': 'DC2026W51',
        })
        reel_b = self.env['stock.lot'].create({
            'name': 'R-REQ7-0002',
            'product_id': self.cap_100nf.id,
            'vendor_lot': 'DC2026W51',
        })

        t0 = datetime(2026, 12, 1, 8, 0, 0)
        feed_a = feed_model.action_load_reel(self.mo, self.wc_smt_bot, self.prog_bot, 'B01', reel_a, now=t0)
        u1, u2 = self.mo.action_generate_mes_units(unit_type='pcba', prefix='TRU', qty=2)
        u1.action_pass(self.node_bot, self.wc_smt_bot, result='pass')
        u1.pass_log_ids.write({'pass_time': t0 + timedelta(minutes=10)})

        t1 = t0 + timedelta(hours=1)
        feed_a.action_unload(now=t1)
        feed_b = feed_model.action_load_reel(self.mo, self.wc_smt_bot, self.prog_bot, 'B01', reel_b, now=t1)
        u2.action_pass(self.node_bot, self.wc_smt_bot, result='pass')
        u2.pass_log_ids.write({'pass_time': t1 + timedelta(minutes=10)})

        # --- Lot-mode reverse trace (feed API)
        units = feed_model.get_affected_units_by_lot(reel_a)
        self.assertEqual(units, u1)

        # --- Vendor-lot (Date Code) dual-dimension recall (feed API)
        units = feed_model.get_affected_units_by_vendor_lot('DC2026W51')
        self.assertEqual(units, u1 | u2)

        # --- Per-feed drill-down action
        act = feed_a.action_view_affected_units()
        self.assertEqual(act['res_model'], 'mes.unit')
        self.assertEqual(act['domain'], [('id', 'in', u1.ids)])
        self.assertIn('R-REQ7-0001', act['name'])

        # --- Forward trace entry point on the unit form: related station feeds
        unit_act = u1.action_view_station_feeds()
        self.assertEqual(unit_act['res_model'], 'mes.station.feed')
        self.assertEqual(unit_act['domain'], [('id', 'in', feed_a.ids)])
        self.assertIn(u1.sn, unit_act['name'])
        unit2_act = u2.action_view_station_feeds()
        self.assertEqual(unit2_act['domain'], [('id', 'in', feed_b.ids)])

    # ------------------------------------------------------------------
    # Requirement 8: PDA solder paste app RPCs with full poka-yoke
    # ------------------------------------------------------------------

    def _make_paste_lot(self, name, **vals):
        defaults = {
            'name': name,
            'product_id': self.paste_product.id,
            # zero thresholds so the flow can run instantly in tests
            'min_thaw_hours': 0.0,
            'min_mix_minutes': 0.0,
            'max_open_hours': 12.0,
        }
        defaults.update(vals)
        return self.env['stock.lot'].create(defaults)

    def test_09_pda_paste_context_and_full_lifecycle(self):
        paste_log_model = self.env['mes.paste.log']
        paste_lot = self._make_paste_lot('PDA-PASTE-01')

        # --- Context payload
        ctx = paste_log_model.pda_get_paste_context()
        self.assertIn('mos', ctx)
        self.assertIn('workcenters', ctx)
        self.assertIn('paste_lots', ctx)
        self.assertTrue(any(m['id'] == self.mo.id for m in ctx['mos']))
        self.assertTrue(any(w['id'] == self.wc_printer.id for w in ctx['workcenters']))
        ser = next(l for l in ctx['paste_lots'] if l['id'] == paste_lot.id)
        self.assertEqual(ser['paste_state'], 'refrigerated')
        self.assertEqual(ser['thaw_count'], 0)
        self.assertFalse(ser['mix_done'])

        # --- Input validation
        with self.assertRaises(UserError):
            paste_log_model.pda_execute_paste_action('NO-SUCH-LOT-XYZ', 'thaw_start')
        with self.assertRaises(UserError):
            paste_log_model.pda_execute_paste_action('PDA-PASTE-01', 'unsupported_action')

        reel = self.env['stock.lot'].create({
            'name': 'R-REQ8-0001',
            'product_id': self.cap_100nf.id,
        })
        with self.assertRaises(UserError):
            paste_log_model.pda_execute_paste_action(reel.id, 'thaw_start')

        # --- Full lifecycle by lot id and by barcode name
        res = paste_log_model.pda_execute_paste_action(paste_lot.id, 'thaw_start', temperature=23.5)
        self.assertEqual(res['paste_state'], 'thawing')
        self.assertEqual(res['thaw_count'], 1)
        self.assertGreater(res['thaw_remaining_min'], -1)

        res = paste_log_model.pda_execute_paste_action('PDA-PASTE-01', 'mix_start', temperature=24.0)
        self.assertEqual(res['paste_state'], 'mixing')

        res = paste_log_model.pda_execute_paste_action('PDA-PASTE-01', 'mix_end', temperature=24.0)
        self.assertTrue(res['mix_done'])

        # open_use without MO / workcenter -> blocked
        with self.assertRaises(UserError):
            paste_log_model.pda_execute_paste_action('PDA-PASTE-01', 'open_use')

        res = paste_log_model.pda_execute_paste_action(
            'PDA-PASTE-01', 'open_use',
            mo_ref=self.mo.id, workcenter_ref=self.wc_printer.id, temperature=24.0,
        )
        self.assertEqual(res['paste_state'], 'in_use')
        self.assertGreater(res['open_remaining_min'], 700.0)

        feed = self.env['mes.station.feed'].search([
            ('feed_mode', '=', 'paste'),
            ('lot_id', '=', paste_lot.id),
            ('is_active', '=', True),
        ])
        self.assertEqual(len(feed), 1)
        self.assertEqual(feed.mo_id, self.mo)
        self.assertEqual(feed.workcenter_id, self.wc_printer)

        # Lifecycle log trail recorded for the PDA actions
        actions = paste_lot.paste_log_ids.mapped('action')
        self.assertIn('thaw_start', actions)
        self.assertIn('mix_start', actions)
        self.assertIn('mix_end', actions)
        self.assertIn('open_use', actions)

        # An opened jar cannot go back to the fridge -> blocked
        with self.assertRaises(UserError):
            paste_log_model.pda_execute_paste_action('PDA-PASTE-01', 'return_fridge')

        # Scrap from PDA unloads the active paste feed
        res = paste_log_model.pda_execute_paste_action(
            'PDA-PASTE-01', 'scrap', note='PDA scrap test'
        )
        self.assertEqual(res['paste_state'], 'scrapped')
        self.assertFalse(feed.is_active)
        self.assertIn('scrap', paste_lot.paste_log_ids.mapped('action'))

        # Scrapped paste disappears from the active PDA list
        ctx = paste_log_model.pda_get_paste_context()
        self.assertFalse(any(l['id'] == paste_lot.id for l in ctx['paste_lots']))

    def test_10_pda_paste_countdown_serialization_and_expiry(self):
        paste_log_model = self.env['mes.paste.log']
        now = fields.Datetime.now()

        # Thawing countdown: 4h minimum, 24h maximum
        lot_thaw = self._make_paste_lot(
            'PDA-CNT-THAW',
            min_thaw_hours=4.0,
            max_thaw_hours=24.0,
        )
        lot_thaw.write({
            'paste_state': 'thawing',
            'thaw_start_at': now - timedelta(minutes=30),
        })
        ser = paste_log_model._serialize_paste_lot(lot_thaw, now)
        self.assertAlmostEqual(ser['thaw_elapsed_min'], 30.0, places=0)
        self.assertAlmostEqual(ser['thaw_remaining_min'], 210.0, places=0)
        self.assertFalse(ser['is_expired'])

        # Thaw beyond max window -> flagged expired (poka-yoke scrap on mix)
        lot_thaw.write({'thaw_start_at': now - timedelta(hours=25)})
        ser = paste_log_model._serialize_paste_lot(lot_thaw, now)
        self.assertTrue(ser['is_expired'])
        self.assertEqual(ser['thaw_remaining_min'], 0.0)

        # Mixing countdown: 3 min minimum mixing
        lot_mix = self._make_paste_lot('PDA-CNT-MIX', min_mix_minutes=3.0)
        lot_mix.write({
            'paste_state': 'mixing',
            'mix_start_at': now - timedelta(minutes=1),
        })
        ser = paste_log_model._serialize_paste_lot(lot_mix, now)
        self.assertAlmostEqual(ser['mix_remaining_min'], 2.0, places=0)
        self.assertFalse(ser['mix_done'])

        # Open shelf-life countdown and expiry lock
        lot_open = self._make_paste_lot('PDA-CNT-OPEN')
        lot_open.write({
            'paste_state': 'in_use',
            'open_expire_at': now + timedelta(hours=2),
        })
        ser = paste_log_model._serialize_paste_lot(lot_open, now)
        self.assertAlmostEqual(ser['open_remaining_min'], 120.0, places=0)
        self.assertFalse(ser['is_expired'])

        lot_open.write({'open_expire_at': now - timedelta(minutes=5)})
        ser = paste_log_model._serialize_paste_lot(lot_open, now)
        self.assertTrue(ser['is_expired'])
        self.assertEqual(ser['open_remaining_min'], 0.0)
