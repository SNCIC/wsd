# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesSmtLineScope(TransactionCase):
    """SMT parallel dual placement (M1 + M2) with SPI / AOI head & tail scans.

    Covers the production-line scope model: line-level forward trace
    (SPI -> AOI window pulls the reels mounted on both placement machines),
    line-level reverse recall, program / machine ownership poka-yoke, the
    line-level current-MO binding fallback, and the line-level MSD material
    lock in execution guards.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.vendor = cls.env['res.partner'].create({
            'name': 'SMT Line Components Co.',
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
        cls.mcu_msl3 = cls.env['product.product'].create({
            'name': 'ARM Cortex-M4 MCU (QFN64)',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
            'msl_level': '3',
        })

        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                fields.Command.create({
                    'product_id': cls.cap_100nf.id,
                    'product_qty': 8.0,
                    'mount_side': 'top',
                    'designators': 'C1-C8',
                    'feed_mode': 'reel',
                }),
            ],
        })

        # SMT line A with SPI / M1 / M2 / AOI stations; only SPI & AOI scan
        cls.wc_line = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line A',
            'wc_type': 'line',
            'station_code': 'LN-SMT-A',
        })
        cls.wc_spi = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line A SPI',
            'wc_type': 'station',
            'station_code': 'ST-SMT-A-SPI',
            'parent_id': cls.wc_line.id,
        })
        cls.wc_m1 = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line A Placer M1',
            'wc_type': 'station',
            'station_code': 'ST-SMT-A-M1',
            'parent_id': cls.wc_line.id,
        })
        cls.wc_m2 = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line A Placer M2',
            'wc_type': 'station',
            'station_code': 'ST-SMT-A-M2',
            'parent_id': cls.wc_line.id,
        })
        cls.wc_aoi = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line A AOI',
            'wc_type': 'station',
            'station_code': 'ST-SMT-A-AOI',
            'parent_id': cls.wc_line.id,
        })
        # Standalone station (no line attribution) -> legacy single-station trace
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'DIP Wave Station',
            'wc_type': 'station',
            'station_code': 'ST-DIP-WAVE-A',
        })
        # Second line to prove scope isolation between lines
        cls.wc_line_b = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line B',
            'wc_type': 'line',
            'station_code': 'LN-SMT-B',
        })
        cls.wc_m1b = cls.env['mrp.workcenter'].create({
            'name': 'SMT Line B Placer M1',
            'wc_type': 'station',
            'station_code': 'ST-SMT-B-M1',
            'parent_id': cls.wc_line_b.id,
        })

        # Route with head & tail scans only: SPI -> AOI. The tracking mode is
        # pinned: the plant default of a new route is batch quantity reporting,
        # while this suite traces individual boards through SN passes.
        cls.uniq = 'SMTA' + uuid4().hex[:6].upper()
        cls.route = cls.env['mes.route'].create({
            'name': 'SMT Line A Route',
            'code': 'RT-SMT-A',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_spi = cls.env['mes.operation.template'].create({
            'code': f'SPI-{cls.uniq}',
            'name': 'SPI Solder Paste Inspection',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_spi.id])],
        })
        cls.node_spi = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_spi.id,
            'code': 'SPI',
            'name': 'SPI Solder Paste Inspection',
            'node_type': 'start',
        })
        cls.tpl_aoi = cls.env['mes.operation.template'].create({
            'code': f'AOI-{cls.uniq}',
            'name': 'AOI Final Inspection',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_aoi.id])],
        })
        cls.node_aoi = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_aoi.id,
            'code': 'AOI',
            'name': 'AOI Final Inspection',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_spi.id,
            'to_node_id': cls.node_aoi.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.pcba_product.id,
            'product_qty': 10.0,
            'bom_id': cls.bom.id,
            'mes_route_id': cls.route.id,
        })

        # M1 / M2 keep their own station-bound feeder tables
        cls.prog_m1 = cls.env['mes.smt.program'].create({
            'name': 'PCBA M1 Program',
            'code': 'PRG-SMTA-M1',
            'product_id': cls.pcba_product.id,
            'bom_id': cls.bom.id,
            'mount_side': 'top',
            'workcenter_id': cls.wc_m1.id,
            'slot_ids': [
                fields.Command.create({'slot_no': 'A01', 'product_id': cls.cap_100nf.id}),
                fields.Command.create({'slot_no': 'A02', 'product_id': cls.cap_100nf.id}),
            ],
        })
        cls.prog_m1.action_activate()
        cls.prog_m2 = cls.env['mes.smt.program'].create({
            'name': 'PCBA M2 Program',
            'code': 'PRG-SMTA-M2',
            'product_id': cls.pcba_product.id,
            'bom_id': cls.bom.id,
            'mount_side': 'top',
            'workcenter_id': cls.wc_m2.id,
            'slot_ids': [
                fields.Command.create({'slot_no': 'B01', 'product_id': cls.cap_100nf.id}),
                fields.Command.create({'slot_no': 'B02', 'product_id': cls.cap_100nf.id}),
            ],
        })
        cls.prog_m2.action_activate()
        # Line-bound program shared by every station of line A
        cls.prog_line = cls.env['mes.smt.program'].create({
            'name': 'PCBA Line A Program',
            'code': 'PRG-SMTA-LINE',
            'product_id': cls.pcba_product.id,
            'bom_id': cls.bom.id,
            'mount_side': 'top',
            'workcenter_id': cls.wc_line.id,
            'slot_ids': [fields.Command.create({'slot_no': 'L01', 'product_id': cls.cap_100nf.id})],
        })
        cls.prog_line.action_activate()
        # Unbound program usable on any station
        cls.prog_shared = cls.env['mes.smt.program'].create({
            'name': 'PCBA Shared Program',
            'code': 'PRG-SMTA-SHARED',
            'product_id': cls.pcba_product.id,
            'bom_id': cls.bom.id,
            'mount_side': 'top',
            'slot_ids': [fields.Command.create({'slot_no': 'S01', 'product_id': cls.cap_100nf.id})],
        })
        cls.prog_shared.action_activate()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _make_reel(self, name, vendor_lot='DC2026W50'):
        return self.env['stock.lot'].create({
            'name': name,
            'product_id': self.cap_100nf.id,
            'vendor_lot': vendor_lot,
            'vendor_id': self.vendor.id,
        })

    def _pass_at(self, unit, node, workcenter, t):
        """Run a station pass and stamp the created log with the given pass time."""
        unit.action_pass(node, workcenter, result='pass')
        unit.pass_log_ids.filtered(
            lambda l: l.node_id == node and l.workcenter_id == workcenter
        ).write({'pass_time': t})

    # ------------------------------------------------------------------
    # 1. Line-level SPI -> AOI forward trace
    # ------------------------------------------------------------------

    def test_01_line_forward_trace_spi_aoi_window(self):
        """The SPI -> AOI window pulls every reel active on M1 / M2 / the line.

        Includes the mid-window reel splice on M2 (over the reflow) and rejects
        reels mounted before SPI or after AOI. Standalone station logs keep the
        exact single-station point match.
        """
        feed_model = self.env['mes.station.feed']
        t = datetime(2026, 12, 10, 8, 0, 0)
        t_spi = t + timedelta(minutes=10)
        t_mid = t + timedelta(minutes=30)
        t_aoi = t + timedelta(minutes=70)

        # M1 reel already mounted and unloaded before the line started -> excluded
        feed_r0 = feed_model.action_load_reel(
            self.mo, self.wc_m1, self.prog_m1, 'A02', self._make_reel('R-LINE-R0'),
            now=t - timedelta(hours=2),
        )
        feed_r0.action_unload(now=t - timedelta(hours=1))
        # M1 main reel mounted before SPI, still on the machine
        feed_r1 = feed_model.action_load_reel(
            self.mo, self.wc_m1, self.prog_m1, 'A01', self._make_reel('R-LINE-R1'), now=t,
        )
        # M2 reel splice mid-window (over the reflow): R2 closes at t_mid, R3 takes over
        feed_r2 = feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_m2, 'B01', self._make_reel('R-LINE-R2'), now=t,
        )
        feed_r3 = feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_m2, 'B01', self._make_reel('R-LINE-R3'), now=t_mid,
        )
        self.assertFalse(feed_r2.is_active)
        # M2 reel mounted after the board left AOI (next order) -> excluded
        feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_m2, 'B02', self._make_reel('R-LINE-R4'),
            now=t_aoi + timedelta(minutes=30),
        )
        # Standalone DIP station feed (no line attribution)
        feed_dip = feed_model.action_load_batch(
            self.mo, self.wc_dip, self._make_reel('R-LINE-DIP'), now=t - timedelta(minutes=10),
        )

        u1, u2 = self.mo.action_generate_mes_units(unit_type='pcba', prefix='LNU', qty=2)
        self._pass_at(u1, self.node_spi, self.wc_spi, t_spi)
        self._pass_at(u1, self.node_aoi, self.wc_aoi, t_aoi)
        # Standalone pass log at DIP (point-in-time match against feed_dip)
        self.env['mes.pass.log'].create({
            'unit_id': u1.id,
            'mo_id': self.mo.id,
            'node_id': self.node_aoi.id,
            'workcenter_id': self.wc_dip.id,
            'result': 'pass',
            'pass_time': t + timedelta(minutes=20),
        })

        # Full line window [t_spi, t_aoi]: M1 active reel + both M2 splice reels + DIP
        self.assertEqual(
            feed_model.get_feeds_for_unit(u1),
            feed_r1 | feed_r2 | feed_r3 | feed_dip,
        )
        # Partial window (SPI scanned only): R3 mounted later is not part of it
        self._pass_at(u2, self.node_spi, self.wc_spi, t + timedelta(minutes=15))
        self.assertEqual(feed_model.get_feeds_for_unit(u2), feed_r1 | feed_r2)

    # ------------------------------------------------------------------
    # 2. Line-level reverse recall
    # ------------------------------------------------------------------

    def test_02_line_reverse_recall_by_lot(self):
        """Recall every board whose line pass window intersects the reel window.

        Boards strictly before the reel was mounted or after it was unloaded
        must not be recalled.
        """
        feed_model = self.env['mes.station.feed']
        t = datetime(2026, 12, 10, 8, 0, 0)
        reel_a = self._make_reel('R-RCL-A', vendor_lot='DC-RCL-A')
        reel_b = self._make_reel('R-RCL-B', vendor_lot='DC-RCL-B')
        # M1 reel active [8:00, 9:00]; M2 reel open-ended from 8:00
        feed_a = feed_model.action_load_reel(self.mo, self.wc_m1, self.prog_m1, 'A01', reel_a, now=t)
        feed_a.action_unload(now=t + timedelta(hours=1))
        feed_model.action_load_reel(self.mo, self.wc_m2, self.prog_m2, 'B01', reel_b, now=t)

        b1, b2, b3, b4 = self.mo.action_generate_mes_units(unit_type='pcba', prefix='RCU', qty=4)
        # Per-board line windows: b1 [8:10, 8:50], b2 [9:30, 10:00],
        # b3 [7:30, 7:45] (before both reels), b4 [8:20, 9:30] (straddles feed_a end)
        self._pass_at(b1, self.node_spi, self.wc_spi, t + timedelta(minutes=10))
        self._pass_at(b1, self.node_aoi, self.wc_aoi, t + timedelta(minutes=50))
        self._pass_at(b2, self.node_spi, self.wc_spi, t + timedelta(minutes=90))
        self._pass_at(b2, self.node_aoi, self.wc_aoi, t + timedelta(minutes=120))
        self._pass_at(b3, self.node_spi, self.wc_spi, t - timedelta(minutes=30))
        self._pass_at(b3, self.node_aoi, self.wc_aoi, t - timedelta(minutes=15))
        self._pass_at(b4, self.node_spi, self.wc_spi, t + timedelta(minutes=20))
        self._pass_at(b4, self.node_aoi, self.wc_aoi, t + timedelta(minutes=90))

        # Closed reel A [8:00, 9:00]: b2 (after unload) and b3 (before load) excluded
        self.assertEqual(feed_model.get_affected_units_by_lot(reel_a), b1 | b4)
        # Open-ended reel B [8:00, +inf): every board that entered the line after 8:00
        self.assertEqual(feed_model.get_affected_units_by_lot(reel_b), b1 | b2 | b4)

    # ------------------------------------------------------------------
    # 3. Program / machine ownership poka-yoke
    # ------------------------------------------------------------------

    def test_03_program_machine_ownership_poka_yoke(self):
        """M1 picking M2's station-bound program is blocked; line / shared programs fit."""
        feed_model = self.env['mes.station.feed']
        now = fields.Datetime.now()

        # M1 mistakenly loads with M2's station-bound program -> blocked
        with self.assertRaises(UserError) as err:
            feed_model.action_load_reel(
                self.mo, self.wc_m1, self.prog_m2, 'B01', self._make_reel('R-OWN-01'), now=now,
            )
        self.assertIn(self.prog_m2.code, str(err.exception))
        self.assertIn(self.wc_m1.name, str(err.exception))

        # Line-bound program is valid on any station of the line
        feed_line = feed_model.action_load_reel(
            self.mo, self.wc_m1, self.prog_line, 'L01', self._make_reel('R-OWN-02'), now=now,
        )
        self.assertEqual(feed_line.workcenter_id, self.wc_m1)

        # Line-bound program on another line's station -> blocked
        with self.assertRaises(UserError):
            feed_model.action_load_reel(
                self.mo, self.wc_m1b, self.prog_line, 'L01', self._make_reel('R-OWN-03'), now=now,
            )

        # Station-bound program on its own machine and unbound program anywhere are fine
        feed_m2 = feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_m2, 'B02', self._make_reel('R-OWN-04'), now=now,
        )
        self.assertEqual(feed_m2.program_id, self.prog_m2)
        feed_shared = feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_shared, 'S01', self._make_reel('R-OWN-05'), now=now,
        )
        self.assertEqual(feed_shared.program_id, self.prog_shared)

    # ------------------------------------------------------------------
    # 4. Line-level current MO binding fallback
    # ------------------------------------------------------------------

    def test_04_line_current_mo_binding_fallback(self):
        """M1 / M2 inherit the line MO binding; station binding takes precedence."""
        feed_model = self.env['mes.station.feed']
        now = fields.Datetime.now()
        mo2 = self.env['mrp.production'].create({
            'product_id': self.pcba_product.id,
            'product_qty': 5.0,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
        })

        # Only the line carries the binding: M1 load inherits it and passes
        self.wc_line.current_mo_id = self.mo
        feed1 = feed_model.action_load_reel(
            self.mo, self.wc_m1, self.prog_m1, 'A01', self._make_reel('R-MO-01'), now=now,
        )
        self.assertTrue(feed1.is_active)

        # Line now runs another MO -> M1 load for self.mo is blocked via the fallback
        self.wc_line.current_mo_id = mo2
        with self.assertRaises(UserError) as err:
            feed_model.action_load_reel(
                self.mo, self.wc_m1, self.prog_m1, 'A02', self._make_reel('R-MO-02'), now=now,
            )
        self.assertIn(mo2.name, str(err.exception))

        # Station-level binding takes precedence over the line fallback
        self.wc_m2.current_mo_id = mo2
        self.wc_line.current_mo_id = self.mo
        with self.assertRaises(UserError):
            feed_model.action_load_reel(
                self.mo, self.wc_m2, self.prog_m2, 'B01', self._make_reel('R-MO-03'), now=now,
            )

        # No binding anywhere -> free to load
        self.wc_line.current_mo_id = False
        self.wc_m2.current_mo_id = False
        feed2 = feed_model.action_load_reel(
            self.mo, self.wc_m2, self.prog_m2, 'B01', self._make_reel('R-MO-04'), now=now,
        )
        self.assertTrue(feed2.is_active)

    # ------------------------------------------------------------------
    # 5. Line-level MSD material lock in execution guards
    # ------------------------------------------------------------------

    def test_05_line_msd_guard_blocks_spi_aoi_pass(self):
        """An expired MSD reel still mounted on M2 blocks SPI / AOI scans on the line."""
        feed_model = self.env['mes.station.feed']
        now = fields.Datetime.now()

        prog_msd = self.env['mes.smt.program'].create({
            'name': 'PCBA M2 MSD Program',
            'code': 'PRG-SMTA-M2-MSD',
            'product_id': self.pcba_product.id,
            'bom_id': self.bom.id,
            'mount_side': 'top',
            'workcenter_id': self.wc_m2.id,
            'slot_ids': [fields.Command.create({'slot_no': 'B01', 'product_id': self.mcu_msl3.id})],
        })
        prog_msd.action_activate()

        msd_reel = self.env['stock.lot'].create({
            'name': 'MSD-M2-001',
            'product_id': self.mcu_msl3.id,
            'vendor_lot': 'MCU-2026W50',
        })
        # Unpack 150h ago (MSL-3 floor life: 168h) -> 18h left when mounted on M2
        msd_reel.action_msd_unpack(temperature=25.0, humidity=50.0, now=now - timedelta(hours=150))
        msd_feed = feed_model.action_load_reel(
            self.mo, self.wc_m2, prog_msd, 'B01', msd_reel, now=now - timedelta(hours=149),
        )
        self.assertTrue(msd_feed.is_active)

        u_a, u_b, u_c = self.mo.action_generate_mes_units(unit_type='pcba', prefix='MSU', qty=3)
        # u_b / u_c clear SPI while the reel is still within floor life; u_b also clears AOI
        u_b.action_pass(self.node_spi, self.wc_spi, result='pass')
        u_c.action_pass(self.node_spi, self.wc_spi, result='pass')
        u_b.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertEqual(u_b.state, 'done')

        # Floor-life lock happens while the reel is still mounted on M2
        msd_reel.write({'msd_state': 'expired'})

        # SPI scan (head of the line) is blocked by the M2 reel
        with self.assertRaises(UserError) as err:
            u_a.action_pass(self.node_spi, self.wc_spi, result='pass')
        self.assertIn(msd_reel.name, str(err.exception))

        # AOI scan (tail of the line) is blocked as well
        with self.assertRaises(UserError) as err:
            u_c.action_pass(self.node_aoi, self.wc_aoi, result='pass')
        self.assertIn(msd_reel.name, str(err.exception))

        # A standalone station outside the line is not locked by the M2 reel
        self.wc_dip._mes_check_execution_guards(self.mo, self.node_spi)

        # Unmounting the reel releases the line lock and the pass goes through
        msd_feed.action_unload()
        res = u_a.action_pass(self.node_spi, self.wc_spi, result='pass')
        self.assertEqual(res['status'], 'ok')

    # ------------------------------------------------------------------
    # 6. PDA context payload with line-scope fields
    # ------------------------------------------------------------------

    def test_06_pda_context_line_scope_fields(self):
        """PDA context returns parent_id / wc_type / program workcenter and MO fallback."""
        feed_model = self.env['mes.station.feed']
        self.wc_line.current_mo_id = self.mo

        ctx = feed_model.pda_get_feed_context()

        spi_ctx = next(w for w in ctx['workcenters'] if w['id'] == self.wc_spi.id)
        self.assertEqual(spi_ctx['parent_id'], self.wc_line.id)
        self.assertEqual(spi_ctx['wc_type'], 'station')
        self.assertEqual(spi_ctx['current_mo_id'], self.mo.id)

        line_ctx = next(w for w in ctx['workcenters'] if w['id'] == self.wc_line.id)
        self.assertEqual(line_ctx['parent_id'], 0)
        self.assertEqual(line_ctx['wc_type'], 'line')
        self.assertEqual(line_ctx['current_mo_id'], self.mo.id)

        dip_ctx = next(w for w in ctx['workcenters'] if w['id'] == self.wc_dip.id)
        self.assertEqual(dip_ctx['parent_id'], 0)
        self.assertEqual(dip_ctx['wc_type'], 'station')
        self.assertEqual(dip_ctx['current_mo_id'], 0)

        m1_ctx = next(p for p in ctx['programs'] if p['id'] == self.prog_m1.id)
        self.assertEqual(m1_ctx['workcenter_id'], self.wc_m1.id)
        line_prog_ctx = next(p for p in ctx['programs'] if p['id'] == self.prog_line.id)
        self.assertEqual(line_prog_ctx['workcenter_id'], self.wc_line.id)
        shared_ctx = next(p for p in ctx['programs'] if p['id'] == self.prog_shared.id)
        self.assertEqual(shared_ctx['workcenter_id'], 0)
