# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesSmt(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.vendor = cls.env['res.partner'].create({
            'name': 'Fenghua Electronics Co.',
            'is_company': True,
        })

        # Products (Odoo 20: type='consu' + is_storable=True)
        cls.pcba_product = cls.env['product.product'].create({
            'name': 'Smart Meter Main PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.other_pcba = cls.env['product.product'].create({
            'name': 'Other Board PCBA',
            'type': 'consu',
            'is_storable': True,
        })
        cls.cap_100nf = cls.env['product.product'].create({
            'name': '0603 100nF Capacitor',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.cap_100nf_alt = cls.env['product.product'].create({
            'name': '0603 100nF Capacitor (Murata Alt)',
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
        cls.mcu_msl3 = cls.env['product.product'].create({
            'name': 'ARM Cortex-M4 MCU (QFN64)',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'msl_level': '3',
        })
        cls.dip_relay = cls.env['product.product'].create({
            'name': 'DIP Power Relay 12V',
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

        # Double-sided BOM (same capacitor split across BOT & TOP + MSD MCU + DIP relay)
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
                fields.Command.create({
                    'product_id': cls.cap_100nf.id,
                    'product_qty': 12.0,
                    'mount_side': 'top',
                    'designators': 'C9-C20',
                    'feed_mode': 'reel',
                }),
                fields.Command.create({
                    'product_id': cls.mcu_msl3.id,
                    'product_qty': 1.0,
                    'mount_side': 'top',
                    'designators': 'U1',
                    'feed_mode': 'reel',
                    'is_key_component': True,
                }),
                fields.Command.create({
                    'product_id': cls.dip_relay.id,
                    'product_qty': 1.0,
                    'mount_side': 'dip',
                    'designators': 'K1',
                    'feed_mode': 'batch',
                }),
            ],
        })

        # Workcenters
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
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'DIP Wave Line 1',
            'wc_type': 'station',
            'station_code': 'ST-DIP-WAVE-01',
        })

        # Route: SMT-BOT -> SMT-TOP -> DIP. The tracking mode is pinned: the
        # plant default of a new route on this database is batch quantity
        # reporting, while this suite traces boards through SN passes.
        cls.uniq = 'DS' + uuid4().hex[:6].upper()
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
            'workcenter_ids': [fields.Command.set([cls.wc_printer.id, cls.wc_smt_bot.id])],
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
        cls.tpl_dip = cls.env['mes.operation.template'].create({
            'code': f'DIP-{cls.uniq}',
            'name': 'DIP Wave',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_dip.id])],
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl_dip.id,
            'code': 'DIP',
            'name': 'DIP Wave',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create([
            {'route_id': cls.route.id, 'from_node_id': cls.node_bot.id, 'to_node_id': cls.node_top.id, 'condition_type': 'pass'},
            {'route_id': cls.route.id, 'from_node_id': cls.node_top.id, 'to_node_id': cls.node_dip.id, 'condition_type': 'pass'},
        ])
        activate_routes(cls.route)

        # Manufacturing Order
        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.pcba_product.id,
            'product_qty': 10.0,
            'bom_id': cls.bom.id,
            'mes_route_id': cls.route.id,
        })

    def test_01_bom_double_side_and_program_validation(self):
        """Test double-sided BOM designator parsing, reverse lookup, and SMT program BOM validation."""
        lines = self.bom._find_bom_lines_by_designator('C15')
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.mount_side, 'top')
        self.assertEqual(lines.product_id, self.cap_100nf)

        bot_lines = self.bom._find_bom_lines_by_designator('C5')
        self.assertEqual(bot_lines.mount_side, 'bot')

        # Incomplete TOP program missing MCU U1 -> validation must fail
        prog_top = self.env['mes.smt.program'].create({
            'name': 'PCBA TOP Program',
            'code': 'PRG-TOP-01',
            'product_id': self.pcba_product.id,
            'bom_id': self.bom.id,
            'mount_side': 'top',
            'slot_ids': [
                fields.Command.create({
                    'slot_no': 'F01',
                    'product_id': self.cap_100nf.id,
                    'substitute_product_ids': [fields.Command.set([self.cap_100nf_alt.id])],
                    'designators': 'C9-C20',
                    'qty_per_board': 12.0,
                }),
            ],
        })
        with self.assertRaises(UserError):
            prog_top.action_validate_against_bom()

        # Add missing MCU slot -> validation passes and activates
        self.env['mes.smt.slot'].create({
            'program_id': prog_top.id,
            'slot_no': 'F02',
            'product_id': self.mcu_msl3.id,
            'designators': 'U1',
            'qty_per_board': 1.0,
        })
        self.assertTrue(prog_top.action_validate_against_bom())
        prog_top.action_activate()
        self.assertEqual(prog_top.state, 'active')

    def test_02_smt_reel_dip_batch_poka_yoke_and_time_window_trace(self):
        """Test SMT feeder poka-yoke, substitute allowance, DIP batch feed, and dual-dimension recall."""
        prog_bot = self.env['mes.smt.program'].create({
            'name': 'PCBA BOT Program',
            'code': 'PRG-BOT-01',
            'product_id': self.pcba_product.id,
            'bom_id': self.bom.id,
            'mount_side': 'bot',
            'slot_ids': [
                fields.Command.create({
                    'slot_no': 'B01',
                    'product_id': self.cap_100nf.id,
                    'substitute_product_ids': [fields.Command.set([self.cap_100nf_alt.id])],
                }),
            ],
        })
        prog_bot.action_activate()

        reel_cap_1 = self.env['stock.lot'].create({
            'name': 'R2611270001',
            'product_id': self.cap_100nf.id,
            'vendor_lot': 'DC2026W45',
            'vendor_id': self.vendor.id,
            'initial_qty': 5000.0,
        })
        reel_cap_2 = self.env['stock.lot'].create({
            'name': 'R2611270002',
            'product_id': self.cap_100nf_alt.id,
            'vendor_lot': 'DC2026W45',
            'vendor_id': self.vendor.id,
            'initial_qty': 5000.0,
        })
        reel_wrong = self.env['stock.lot'].create({
            'name': 'R2611279999',
            'product_id': self.res_10k.id,
            'vendor_lot': 'DC-WRONG',
        })

        t0 = datetime(2026, 11, 27, 8, 0, 0)
        feed_model = self.env['mes.station.feed']

        # Wrong material on slot B01 -> blocked
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog_bot, 'B01', reel_wrong, now=t0)

        # Valid primary reel on slot B01
        feed1 = feed_model.action_load_reel(
            self.mo, self.wc_smt_bot, prog_bot, 'B01', reel_cap_1, feeder_code='FD-01', now=t0
        )
        self.assertTrue(feed1.is_active)

        # Unit 1 passes during feed1 window
        units = self.mo.action_generate_mes_units(unit_type='pcba', prefix='SMTU', qty=2)
        u1, u2 = units[0], units[1]
        u1.action_pass(self.node_bot, self.wc_smt_bot, result='pass')
        u1.pass_log_ids.write({'pass_time': t0 + timedelta(minutes=10)})

        # Splice / change to approved substitute reel -> auto-closes feed1
        t1 = t0 + timedelta(minutes=30)
        feed2 = feed_model.action_load_reel(
            self.mo, self.wc_smt_bot, prog_bot, 'B01', reel_cap_2, feeder_code='FD-01', now=t1
        )
        self.assertFalse(feed1.is_active)
        self.assertEqual(feed1.unloaded_at, t1)
        self.assertTrue(feed2.is_active)

        # Unit 2 passes during feed2 window
        u2.action_pass(self.node_bot, self.wc_smt_bot, result='pass')
        u2.pass_log_ids.write({'pass_time': t1 + timedelta(minutes=10)})

        # Single-reel recall
        self.assertEqual(feed_model.get_affected_units_by_lot(reel_cap_1), u1)
        self.assertEqual(feed_model.get_affected_units_by_lot(reel_cap_2), u2)

        # Dual-dimension vendor Date Code recall -> returns both u1 and u2
        self.assertEqual(feed_model.get_affected_units_by_vendor_lot('DC2026W45'), u1 | u2)

        # DIP batch poka-yoke
        bag_relay = self.env['stock.lot'].create({
            'name': 'BAG-RLY-01',
            'product_id': self.dip_relay.id,
            'vendor_lot': 'RLY-2026W46',
        })
        # Non-DIP material rejected
        with self.assertRaises(UserError):
            feed_model.action_load_batch(self.mo, self.wc_dip, reel_wrong, now=t1)
        dip_feed = feed_model.action_load_batch(self.mo, self.wc_dip, bag_relay, now=t1)
        self.assertEqual(dip_feed.feed_mode, 'batch')
        self.assertTrue(dip_feed.is_active)

    def test_03_solder_paste_lifecycle_and_expiry_lock(self):
        """Test solder paste thawing, fridge return limit, mixing, open-use feed, and expiry pass lock."""
        paste_lot = self.env['stock.lot'].create({
            'name': 'PASTE-20261127-01',
            'product_id': self.paste_product.id,
            'vendor_lot': 'SAC-2026W44',
        })
        self.assertTrue(paste_lot.is_solder_paste)
        self.assertEqual(paste_lot.paste_state, 'refrigerated')

        t0 = datetime(2026, 11, 27, 6, 0, 0)

        # 1st thaw -> return unopened to fridge
        paste_lot.action_paste_start_thaw(temperature=23.5, now=t0)
        self.assertEqual(paste_lot.thaw_count, 1)
        paste_lot.action_paste_return_fridge(temperature=5.0, now=t0 + timedelta(hours=1))
        self.assertEqual(paste_lot.paste_state, 'refrigerated')

        # 2nd thaw -> try mixing after only 2h (< 4h min) -> blocked
        t_thaw2 = t0 + timedelta(hours=2)
        paste_lot.action_paste_start_thaw(temperature=24.0, now=t_thaw2)
        self.assertEqual(paste_lot.thaw_count, 2)
        with self.assertRaises(UserError):
            paste_lot.action_paste_start_mix(now=t_thaw2 + timedelta(hours=2))

        # Mix after 4.5h -> allowed; finish mix after 1 min (< 3 min) -> blocked
        t_mix = t_thaw2 + timedelta(hours=4, minutes=30)
        paste_lot.action_paste_start_mix(now=t_mix)
        with self.assertRaises(UserError):
            paste_lot.action_paste_finish_mix(now=t_mix + timedelta(minutes=1))

        # Open before finish mix -> blocked
        with self.assertRaises(UserError):
            paste_lot.action_paste_open_use(self.mo, self.wc_printer, now=t_mix + timedelta(minutes=2))

        # Finish mix after 5 min, then open & load onto printer
        paste_lot.action_paste_finish_mix(now=t_mix + timedelta(minutes=5))
        t_open = t_mix + timedelta(minutes=10)
        paste_feed = paste_lot.action_paste_open_use(self.mo, self.wc_printer, temperature=24.0, now=t_open)
        self.assertEqual(paste_lot.paste_state, 'in_use')
        self.assertEqual(paste_feed.feed_mode, 'paste')
        self.assertTrue(paste_feed.is_active)

        # Simulate open expiry in the past -> station pass must be blocked
        paste_lot.write({'open_expire_at': fields.Datetime.now() - timedelta(minutes=5)})
        u = self.mo.action_generate_mes_units(unit_type='pcba', prefix='PSTU', qty=1)[0]
        with self.assertRaises(UserError):
            u.action_pass(self.node_bot, self.wc_printer, result='pass')
        # Explicit expiry check persists scrap lock and unloads active feed
        self.assertFalse(paste_lot.action_paste_check_expiry())
        self.assertEqual(paste_lot.paste_state, 'scrapped')
        self.assertFalse(paste_feed.is_active)

        # Test max thaw count block on a second jar
        paste_lot2 = self.env['stock.lot'].create({
            'name': 'PASTE-20261127-02',
            'product_id': self.paste_product.id,
            'max_thaw_count': 2,
        })
        paste_lot2.action_paste_start_thaw(now=t0)
        paste_lot2.action_paste_return_fridge(now=t0 + timedelta(hours=1))
        paste_lot2.action_paste_start_thaw(now=t0 + timedelta(hours=2))
        paste_lot2.action_paste_return_fridge(now=t0 + timedelta(hours=3))
        with self.assertRaises(UserError):
            paste_lot2.action_paste_start_thaw(now=t0 + timedelta(hours=4))

    def test_04_msd_floor_life_dry_cabinet_and_baking_poka_yoke(self):
        """Test IPC/JEDEC J-STD-033 MSD unpack, dry cabinet pause, expiry lock, and baking limits."""
        msd_lot = self.env['stock.lot'].create({
            'name': 'MSD-MCU-001',
            'product_id': self.mcu_msl3.id,
            'vendor_lot': 'MCU-2026W40',
        })
        self.assertEqual(msd_lot.msl_level, '3')
        self.assertEqual(msd_lot.msd_state, 'sealed')

        t0 = datetime(2026, 11, 20, 8, 0, 0)

        # Sealed MSD lot cannot be fed to SMT
        with self.assertRaises(UserError):
            msd_lot._check_msd_ready_for_feed(now=t0)

        # Unpack -> exposed for 100h -> dry cabinet pauses timer
        msd_lot.action_msd_unpack(temperature=25.0, humidity=55.0, now=t0)
        self.assertEqual(msd_lot.msd_state, 'exposed')
        t_cab = t0 + timedelta(hours=100)
        msd_lot.action_msd_to_dry_cabinet(cabinet_code='DRY-01', humidity=3.0, now=t_cab)
        self.assertEqual(msd_lot.msd_state, 'dry_cabinet')
        self.assertAlmostEqual(msd_lot.exposed_minutes, 6000.0, places=1)

        # Cannot feed while in dry cabinet
        with self.assertRaises(UserError):
            msd_lot._check_msd_ready_for_feed(now=t_cab + timedelta(hours=50))

        # Take out of dry cabinet after 500h (paused time does not count!) -> still 68h left
        t_out = t_cab + timedelta(hours=500)
        msd_lot.action_msd_from_dry_cabinet(cabinet_code='DRY-01', now=t_out)
        self.assertTrue(msd_lot._check_msd_ready_for_feed(now=t_out + timedelta(hours=60)))

        # Exceed remaining 68h (at +70h) -> blocks feed and check_floor_life persists expired lock
        t_exp = t_out + timedelta(hours=70)
        with self.assertRaises(UserError):
            msd_lot._check_msd_ready_for_feed(now=t_exp)
        self.assertFalse(msd_lot.action_msd_check_floor_life(now=t_exp))
        self.assertEqual(msd_lot.msd_state, 'expired')

        # Baking poka-yoke: MSL-3 requires 24h bake; finishing after 10h -> blocked
        msd_lot.action_msd_start_bake(oven_code='OVEN-01', now=t_exp)
        self.assertEqual(msd_lot.msd_state, 'baking')
        with self.assertRaises(UserError):
            msd_lot.action_msd_finish_bake(oven_code='OVEN-01', now=t_exp + timedelta(hours=10))

        # Finish after 24h -> floor life resets, bake_count=1
        t_baked1 = t_exp + timedelta(hours=24)
        msd_lot.action_msd_finish_bake(oven_code='OVEN-01', now=t_baked1)
        self.assertEqual(msd_lot.msd_state, 'exposed')
        self.assertEqual(msd_lot.exposed_minutes, 0.0)
        self.assertEqual(msd_lot.bake_count, 1)

        # 2nd bake cycle -> bake_count=2
        msd_lot.action_msd_start_bake(oven_code='OVEN-01', now=t_baked1 + timedelta(hours=1))
        msd_lot.action_msd_finish_bake(oven_code='OVEN-01', now=t_baked1 + timedelta(hours=26))
        self.assertEqual(msd_lot.bake_count, 2)

        # 3rd bake cycle exceeds max_bake_count (2) -> blocked!
        with self.assertRaises(UserError):
            msd_lot.action_msd_start_bake(oven_code='OVEN-01', now=t_baked1 + timedelta(hours=27))

    def test_05_tooling_stencil_tension_cleaning_and_carrier_batch_pass(self):
        """Test stencil product/side/5-pt tension poka-yoke, panel clean count lock, and Type B carrier."""
        stencil = self.env['mes.tooling'].create({
            'code': 'STN-PCBA-BOT-01',
            'name': 'PCBA BOT Stencil',
            'tooling_type': 'stencil',
            'product_ids': [fields.Command.set([self.pcba_product.id])],
            'mount_side': 'bot',
            'min_tension': 35.0,
            'max_tension': 50.0,
            'clean_interval': 2,
            'max_use_count': 5,
        })

        # Wrong side (TOP) -> blocked
        with self.assertRaises(UserError):
            stencil.action_mount_machine_tooling(
                self.mo, self.wc_printer, mount_side='top', tension_values=[42, 43, 41, 44, 42]
            )
        # Wrong tension count (only 3 points) -> blocked
        with self.assertRaises(UserError):
            stencil.action_mount_machine_tooling(
                self.mo, self.wc_printer, mount_side='bot', tension_values=[42, 43, 41]
            )
        # Out-of-spec tension (30.0 < 35.0) -> blocked
        with self.assertRaises(UserError):
            stencil.action_mount_machine_tooling(
                self.mo, self.wc_printer, mount_side='bot', tension_values=[42, 30, 41, 44, 42]
            )

        # Valid 5-point tension -> mounts cleanly
        stencil.action_mount_machine_tooling(
            self.mo, self.wc_printer, mount_side='bot', tension_values=[42.0, 43.5, 41.8, 44.0, 42.5]
        )
        self.assertEqual(stencil.state, 'in_use')

        # Create a panel with 2 child boards -> 1 panel pass increments stencil count by 1 (not 2!)
        panel = self.env['mes.unit'].create({
            'sn': 'PNL-SMT-001',
            'unit_type': 'panel',
            'mo_id': self.mo.id,
            'product_id': self.pcba_product.id,
            'route_id': self.route.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_bot.id])],
        })
        c1, c2 = self.env['mes.unit'].create([
            {
                'sn': 'PNL-SMT-001-A',
                'unit_type': 'pcba',
                'parent_id': panel.id,
                'mo_id': self.mo.id,
                'product_id': self.pcba_product.id,
                'route_id': self.route.id,
                'allowed_next_node_ids': [fields.Command.set([self.node_bot.id])],
            },
            {
                'sn': 'PNL-SMT-001-B',
                'unit_type': 'pcba',
                'parent_id': panel.id,
                'mo_id': self.mo.id,
                'product_id': self.pcba_product.id,
                'route_id': self.route.id,
                'allowed_next_node_ids': [fields.Command.set([self.node_bot.id])],
            },
        ])
        panel.action_pass(self.node_bot, self.wc_printer, result='pass')
        self.assertEqual(stencil.total_use_count, 1)
        self.assertEqual(stencil.since_clean_count, 1)

        # 2nd pass hits clean_interval=2 -> locks stencil to cleaning_required
        u_extra = self.mo.action_generate_mes_units(unit_type='pcba', prefix='CLN', qty=2)
        u_extra[0].action_pass(self.node_bot, self.wc_printer, result='pass')
        self.assertEqual(stencil.state, 'cleaning_required')

        # 3rd pass blocked until stencil is cleaned!
        with self.assertRaises(UserError):
            u_extra[1].action_pass(self.node_bot, self.wc_printer, result='pass')
        stencil.action_clean()
        self.assertEqual(stencil.state, 'in_use')
        self.assertEqual(stencil.since_clean_count, 0)
        u_extra[1].action_pass(self.node_bot, self.wc_printer, result='pass')
        self.assertEqual(stencil.total_use_count, 3)

        # Type B Carrier: Wave Pallet dynamic binding, batch pass, unbind & lifetime lock
        pallet = self.env['mes.tooling'].create({
            'code': 'PAL-WAVE-01',
            'name': 'Wave Pallet #1',
            'tooling_type': 'wave_pallet',
            'product_ids': [fields.Command.set([self.pcba_product.id])],
            'capacity': 2,
            'max_use_count': 1,
            'clean_interval': 0,
        })
        # Advance c1, c2 through SMT_TOP so their next allowed node is DIP
        c1.action_pass(self.node_top, self.wc_smt_top, result='pass')
        c2.action_pass(self.node_top, self.wc_smt_top, result='pass')

        # Incompatible product blocked
        wrong_mo = self.env['mrp.production'].create({
            'product_id': self.other_pcba.id,
            'product_qty': 1.0,
            'mes_route_id': self.route.id,
        })
        wrong_unit = wrong_mo.action_generate_mes_units(unit_type='pcba', prefix='WRG', qty=1)[0]
        with self.assertRaises(UserError):
            pallet.action_bind_units(wrong_unit)

        # Bind c1 & c2 -> carrier batch pass at DIP -> unbind increments oven count to max (1) -> scrapped
        bindings = pallet.action_bind_units(c1 | c2)
        self.assertEqual(len(bindings), 2)
        res_list = pallet.action_carrier_pass(self.node_dip, self.wc_dip, result='pass')
        self.assertEqual(len(res_list), 2)
        self.assertEqual(c1.state, 'done')
        self.assertEqual(c2.state, 'done')

        pallet.action_unbind_all(increment_use=True)
        self.assertEqual(pallet.total_use_count, 1)
        self.assertEqual(pallet.state, 'scrapped')
        # Scrapped carrier cannot bind again
        with self.assertRaises(UserError):
            pallet.action_bind_units(u_extra[0])

    def test_06_pda_smt_and_dip_feed_rpc(self):
        """Test unified PDA RPCs for SMT reel loading, wrong-material blocking, DIP batch loading, and unload."""
        feed_model = self.env['mes.station.feed']
        act = feed_model.action_open_pda_feed()
        self.assertEqual(act['tag'], 'mes_core_pda_workbench')
        self.assertEqual(act['context']['default_pda_app'], 'smt_feed')

        prog = self.env['mes.smt.program'].create({
            'name': 'PDA BOT Program',
            'code': 'PRG-PDA-BOT',
            'product_id': self.pcba_product.id,
            'bom_id': self.bom.id,
            'mount_side': 'bot',
            'slot_ids': [
                fields.Command.create({
                    'slot_no': 'P01',
                    'product_id': self.cap_100nf.id,
                }),
            ],
        })
        prog.action_activate()

        good_reel = self.env['stock.lot'].create({
            'name': 'PDA-REEL-CAP-01',
            'product_id': self.cap_100nf.id,
            'vendor_lot': 'DC2026W48',
        })
        wrong_reel = self.env['stock.lot'].create({
            'name': 'PDA-REEL-RES-01',
            'product_id': self.res_10k.id,
        })

        # Wrong material blocked via PDA RPC
        with self.assertRaises(UserError):
            feed_model.pda_load_feed(
                'reel',
                self.mo.name,
                self.wc_smt_bot.id,
                'PDA-REEL-RES-01',
                program_ref='PRG-PDA-BOT',
                slot_no='P01',
            )

        # Valid SMT reel load via PDA RPC
        loaded = feed_model.pda_load_feed(
            'reel',
            self.mo.id,
            self.wc_smt_bot.id,
            'PDA-REEL-CAP-01',
            program_ref=prog.id,
            slot_no='P01',
            feeder_code='FD-P01',
        )
        self.assertEqual(loaded['slot_no'], 'P01')
        self.assertEqual(loaded['lot_name'], 'PDA-REEL-CAP-01')

        ctx = feed_model.pda_get_feed_context(workcenter_id=self.wc_smt_bot.id)
        self.assertTrue(any(f['id'] == loaded['id'] for f in ctx['active_feeds']))

        # Unload via PDA RPC
        unloaded = feed_model.pda_unload_feed(loaded['id'])
        self.assertEqual(unloaded['lot_name'], 'PDA-REEL-CAP-01')
        self.assertFalse(feed_model.browse(loaded['id']).is_active)

        # DIP batch load via PDA RPC
        dip_lot = self.env['stock.lot'].create({
            'name': 'PDA-DIP-RLY-01',
            'product_id': self.dip_relay.id,
        })
        dip_res = feed_model.pda_load_feed('batch', self.mo.id, self.wc_dip.id, 'PDA-DIP-RLY-01')
        self.assertEqual(dip_res['feed_mode'], 'batch')
        self.assertEqual(dip_res['lot_name'], 'PDA-DIP-RLY-01')

    def test_07_workcenter_feeder_check_modes(self):
        """Test configurable mrp.workcenter.smt_feeder_check_mode: none, basic, and strict."""
        feed_model = self.env['mes.station.feed']
        feeder_model = self.env['mes.feeder']
        now = fields.Datetime.now()
        today = now.date()

        prog = self.env['mes.smt.program'].create({
            'name': 'Feeder Check Program',
            'code': 'PRG-FEEDER-CHK',
            'product_id': self.pcba_product.id,
            'bom_id': self.bom.id,
            'mount_side': 'bot',
            'slot_ids': [
                fields.Command.create({
                    'slot_no': 'F01',
                    'feeder_type': '8mm',
                    'product_id': self.cap_100nf.id,
                }),
                fields.Command.create({
                    'slot_no': 'F02',
                    'feeder_type': '12mm',
                    'product_id': self.res_10k.id,
                }),
            ],
        })
        prog.action_activate()

        lot_cap_1 = self.env['stock.lot'].create({'name': 'FD-REEL-CAP-01', 'product_id': self.cap_100nf.id})
        lot_cap_2 = self.env['stock.lot'].create({'name': 'FD-REEL-CAP-02', 'product_id': self.cap_100nf.id})
        lot_res_1 = self.env['stock.lot'].create({'name': 'FD-REEL-RES-01', 'product_id': self.res_10k.id})

        # 1. Mode 'none' (default): feeder_code is optional
        self.assertEqual(self.wc_smt_bot.smt_feeder_check_mode, 'none')
        f_none = feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code=False, now=now)
        self.assertTrue(f_none.is_active)
        f_none.action_unload(now=now)

        # 2. Mode 'basic': feeder_code required & no duplicate active slot
        self.wc_smt_bot.smt_feeder_check_mode = 'basic'
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code=False, now=now)

        f_basic = feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-BASIC-01', now=now)
        self.assertEqual(f_basic.feeder_code, 'FD-BASIC-01')

        # Duplicate active feeder on another slot blocked
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F02', lot_res_1, feeder_code='FD-BASIC-01', now=now)

        # Reloading the same slot with the same feeder (splicing/changeover) is allowed
        f_basic_2 = feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_2, feeder_code='FD-BASIC-01', now=now)
        self.assertFalse(f_basic.is_active)
        self.assertTrue(f_basic_2.is_active)
        f_basic_2.action_unload(now=now)

        # 3. Mode 'strict': must exist in mes.feeder, be available, not overdue, and match feeder_type
        self.wc_smt_bot.smt_feeder_check_mode = 'strict'
        # Unregistered feeder blocked
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-UNKNOWN', now=now)

        feeder_8mm = feeder_model.create({
            'code': 'FD-8MM-001',
            'name': '8mm Electric Feeder #1',
            'feeder_type': '8mm',
            'maintenance_interval_days': 90,
            'next_maintenance_date': today + timedelta(days=30),
        })
        feeder_12mm = feeder_model.create({
            'code': 'FD-12MM-001',
            'name': '12mm Electric Feeder #1',
            'feeder_type': '12mm',
            'maintenance_interval_days': 90,
            'next_maintenance_date': today + timedelta(days=30),
        })

        # Feeder type mismatch blocked (12mm feeder on 8mm slot F01)
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-12MM-001', now=now)

        # Overdue maintenance blocked
        feeder_8mm.next_maintenance_date = today - timedelta(days=1)
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-8MM-001', now=now)

        # Maintenance workflow: start -> blocked -> complete -> available with updated due date
        feeder_8mm.action_start_maintenance()
        self.assertEqual(feeder_8mm.state, 'maintenance')
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-8MM-001', now=now)
        feeder_8mm.action_complete_maintenance(maintenance_date=today)
        self.assertEqual(feeder_8mm.state, 'available')
        self.assertEqual(feeder_8mm.next_maintenance_date, today + timedelta(days=90))

        # Valid load transitions feeder to in_use and links feeder_id
        f_strict = feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F01', lot_cap_1, feeder_code='FD-8MM-001', now=now)
        self.assertEqual(f_strict.feeder_id, feeder_8mm)
        self.assertEqual(feeder_8mm.state, 'in_use')
        self.assertEqual(feeder_8mm.current_workcenter_id, self.wc_smt_bot)
        self.assertEqual(feeder_8mm.current_slot_no, 'F01')

        # Cannot start maintenance or scrap while in_use
        with self.assertRaises(UserError):
            feeder_8mm.action_start_maintenance()
        with self.assertRaises(UserError):
            feeder_8mm.action_scrap()

        # Unload releases feeder back to available
        f_strict.action_unload(now=now)
        self.assertEqual(feeder_8mm.state, 'available')
        self.assertFalse(feeder_8mm.current_workcenter_id)

        # Scrap blocks loading
        feeder_12mm.action_scrap()
        self.assertEqual(feeder_12mm.state, 'scrapped')
        with self.assertRaises(UserError):
            feed_model.action_load_reel(self.mo, self.wc_smt_bot, prog, 'F02', lot_res_1, feeder_code='FD-12MM-001', now=now)

        # PDA context exposes smt_feeder_check_mode
        ctx = feed_model.pda_get_feed_context(workcenter_id=self.wc_smt_bot.id)
        wc_ctx = next(w for w in ctx['workcenters'] if w['id'] == self.wc_smt_bot.id)
        self.assertEqual(wc_ctx['smt_feeder_check_mode'], 'strict')
