# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import date, timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import TransactionCase, freeze_time, tagged

ALL_MES_MODULES = (
    'mes_core', 'mes_smt', 'mes_qms', 'mes_pmc',
    'mes_barcode_label', 'mes_eam', 'mes_subcontract', 'mes_andon_board',
)


@tagged('post_install', '-at_install')
class TestE2EFullFlow(TransactionCase):
    """Cross-module electronics factory closed loop (purchase -> IQC -> PMC -> SMT -> DIP -> FCT
    -> final assembly -> pack -> FQC/OQC -> shipment -> subcontract / consignment reconciliation).

    Runs only when all 8 MES modules are installed.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        installed = cls.env['ir.module.module'].search_count([
            ('name', 'in', ALL_MES_MODULES),
            ('state', '=', 'installed'),
        ])
        cls.all_mes_installed = installed == len(ALL_MES_MODULES)
        if not cls.all_mes_installed:
            return
        cls._setup_master_data()

    def setUp(self):
        super().setUp()
        if not self.all_mes_installed:
            self.skipTest("Requires all 8 MES modules installed")

    # ------------------------------------------------------------------
    # Master data
    # ------------------------------------------------------------------
    @classmethod
    def _prod(cls, name, **kw):
        vals = {'name': name, 'type': 'consu', 'is_storable': True}
        vals.update(kw)
        return cls.env['product.product'].create(vals)

    @classmethod
    def _wc(cls, name, code, **kw):
        vals = {
            'name': name, 'wc_type': 'station', 'station_code': code,
            'andon_fpy_window': 0, 'andon_consecutive_ng_limit': 0,
        }
        vals.update(kw)
        return cls.env['mrp.workcenter'].create(vals)

    @classmethod
    def _route(cls, code, name, nodes, edges=True):
        """nodes: list of (code, node_type, workcenters, extra_vals) -> (route, {code: node})."""
        route = cls.env['mes.route'].create({
            'name': name, 'code': code, 'version': '1.0', 'default_track_mode': 'sn_pass',
        })
        node_map = {}
        for idx, (ncode, ntype, wcs, extra) in enumerate(nodes, start=1):
            vals = {
                'route_id': route.id, 'sequence': idx * 10, 'code': ncode,
                'name': ncode, 'node_type': ntype,
                'workcenter_ids': [Command.set(wcs.ids)] if wcs else [],
            }
            vals.update(extra or {})
            node_map[ncode] = cls.env['mes.route.node'].create(vals)
        ordered = [n[0] for n in nodes if n[1] != 'repair']
        edge_vals = [
            {
                'route_id': route.id,
                'from_node_id': node_map[a].id,
                'to_node_id': node_map[b].id,
                'condition_type': 'pass',
            }
            for a, b in zip(ordered, ordered[1:])
        ]
        cls.env['mes.route.edge'].create(edge_vals)
        return route, node_map

    @classmethod
    def _setup_master_data(cls):
        env = cls.env
        cls.company = env.company
        cls.today = fields.Date.context_today(env.user)
        cls.warehouse = env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = env.ref('stock.stock_location_suppliers')
        cls.customer_loc = env.ref('stock.stock_location_customers')
        cls.semi_loc = env['stock.location'].create({
            'name': 'E2E Semi-Finished Store',
            'usage': 'internal',
            'location_id': cls.stock_loc.id,
        })

        # Partners
        Partner = env['res.partner']
        cls.vendor = Partner.create({'name': 'E2E Components Vendor', 'is_company': True})
        cls.consignor = Partner.create({'name': 'E2E OEM Consignor', 'is_company': True})
        cls.export_customer = Partner.create({
            'name': 'E2E Export Grid Customer', 'is_company': True,
            'qms_fg_qc_trigger_mode': 'before_shipment',
        })
        cls.domestic_customer = Partner.create({'name': 'E2E Domestic Utility', 'is_company': True})

        # Products
        cls.cap = cls._prod('E2E Cap 100nF', tracking='lot')
        cls.cap_alt = cls._prod('E2E Cap 100nF Murata Alt', tracking='lot')
        cls.mcu = cls._prod('E2E MCU QFN64', tracking='lot', msl_level='3')
        cls.relay = cls._prod('E2E DIP Relay', tracking='lot')
        cls.paste_product = cls._prod('E2E SAC305 Paste', tracking='lot', is_solder_paste=True)
        cls.housing = cls._prod('E2E Meter Housing')
        cls.pcba = cls._prod('E2E Meter Main PCBA')
        cls.fg = cls._prod('E2E Smart Meter FG')
        cls.other_pcba = cls._prod('E2E Other Board')
        cls.general_res = cls._prod('E2E General Resistor')

        # Double-sided PCBA BOM
        cls.pcba_bom = env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba.product_tmpl_id.id,
            'product_qty': 1.0,
            'smt_points_top': 300,
            'smt_points_bot': 200,
            'tooling_code': 'E2E-STN-PCBA',
            'bom_line_ids': [
                Command.create({
                    'product_id': cls.cap.id, 'product_qty': 8.0, 'mount_side': 'bot',
                    'designators': 'C1-C8', 'feed_mode': 'reel',
                }),
                Command.create({
                    'product_id': cls.cap.id, 'product_qty': 12.0, 'mount_side': 'top',
                    'designators': 'C9-C20', 'feed_mode': 'reel',
                }),
                Command.create({
                    'product_id': cls.mcu.id, 'product_qty': 1.0, 'mount_side': 'top',
                    'designators': 'U1', 'feed_mode': 'reel', 'is_key_component': True,
                }),
                Command.create({
                    'product_id': cls.relay.id, 'product_qty': 1.0, 'mount_side': 'dip',
                    'designators': 'K1', 'feed_mode': 'batch',
                }),
            ],
        })
        cls.fg_bom = env['mrp.bom'].create({
            'product_tmpl_id': cls.fg.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [
                Command.create({'product_id': cls.pcba.id, 'product_qty': 1.0}),
                Command.create({'product_id': cls.housing.id, 'product_qty': 1.0}),
            ],
        })
        env['mes.bom.substitute'].create({
            'scope': 'bom',
            'bom_id': cls.pcba_bom.id,
            'product_id': cls.cap.id,
            'substitute_product_id': cls.cap_alt.id,
            'priority': 10,
            'ratio': 1.0,
            'allow_mix': True,
        })

        # PCBA work centers
        cls.wc_printer = cls._wc('E2E Printer', 'E2E-PRT-01')
        cls.wc_bot = cls._wc('E2E SMT BOT', 'E2E-SMT-BOT', fai_allowed_qty=2)
        cls.wc_top = cls._wc('E2E SMT TOP', 'E2E-SMT-TOP')
        cls.wc_dip = cls._wc('E2E DIP Wave', 'E2E-DIP-01')
        cls.wc_fct = cls._wc('E2E FCT', 'E2E-FCT-01', andon_consecutive_ng_limit=3)
        cls.defect = env['mes.defect.code'].create({
            'code': 'E2E-FCT-NG', 'name': 'FCT Function Fail', 'category': 'smt',
        })
        cls.pcba_route, cls.pn = cls._route('RT-E2E-PCBA', 'E2E PCBA Double Side Route', [
            ('PRINT_BOT', 'start', cls.wc_printer, None),
            ('MOUNT_BOT', 'normal', cls.wc_bot, None),
            ('MOUNT_TOP', 'normal', cls.wc_top, None),
            ('DIP', 'normal', cls.wc_dip, None),
            ('FCT', 'inspect', cls.wc_fct, None),
            ('REPAIR', 'repair', env['mrp.workcenter'], None),
        ])
        env['mes.route.edge'].create({
            'route_id': cls.pcba_route.id,
            'from_node_id': cls.pn['FCT'].id,
            'to_node_id': cls.pn['REPAIR'].id,
            'condition_type': 'fail',
        })
        cls.pcba_route.action_activate()

        # Final assembly work centers (6 processes)
        cls.wc_asm = cls._wc('E2E Assembly', 'E2E-ASM-01')
        cls.wc_dbg = cls._wc('E2E Debug', 'E2E-DBG-01')
        cls.wc_age = cls._wc('E2E Aging', 'E2E-AGE-01')
        cls.wc_cal = cls._wc('E2E Meter Calibration', 'E2E-CAL-01')
        cls.wc_vfy = cls._wc('E2E Meter Verification', 'E2E-VFY-01')
        cls.wc_pack = cls._wc('E2E Packing', 'E2E-PCK-01')
        cls.fg_route, cls.fn = cls._route('RT-E2E-FG', 'E2E Meter Final Route', [
            ('ASSY', 'start', cls.wc_asm, None),
            ('DEBUG', 'normal', cls.wc_dbg, None),
            ('AGING', 'normal', cls.wc_age, {'min_stay_minutes': 60}),
            ('CALIB', 'inspect', cls.wc_cal, None),
            ('VERIFY', 'inspect', cls.wc_vfy, None),
            ('PACK', 'pack', cls.wc_pack, None),
        ])
        cls.fg_route.action_activate()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _receive(self, partner, lines, owner=None):
        """Create a supplier receipt, gate it with IQC, then putaway reels as stock.lot.

        lines: [(product, qty, reel_code, vendor_lot)].
        Returns (picking, {reel_code: lot}).
        """
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.warehouse.in_type_id.id,
            'location_id': self.supplier_loc.id,
            'location_dest_id': self.stock_loc.id,
            'partner_id': partner.id,
            'move_ids': [
                Command.create({
                    'product_id': prod.id,
                    'product_uom_qty': qty,
                    'product_uom': prod.uom_id.id,
                    'location_id': self.supplier_loc.id,
                    'location_dest_id': self.stock_loc.id,
                })
                for prod, qty, _code, _vlot in lines
            ],
        })
        picking.action_confirm()
        inspections = picking.action_create_iqc_inspection()
        self.assertEqual(len(inspections), len(lines))
        self.assertEqual(picking.qms_iqc_state, 'pending')
        with self.assertRaises(UserError):
            picking.button_validate()
        for insp in inspections:
            insp.action_submit_result()
            self.assertEqual(insp.result, 'pass')
        self.assertEqual(picking.qms_iqc_state, 'passed')

        lots = {}
        picking.move_ids.move_line_ids.unlink()
        for move, (prod, qty, code, vlot) in zip(picking.move_ids, lines):
            lot = self.env['stock.lot'].create({
                'name': code,
                'product_id': prod.id,
                'vendor_lot': vlot,
                'vendor_id': partner.id if not owner else self.vendor.id,
                'initial_qty': qty,
            })
            lots[code] = lot
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'picking_id': picking.id,
                'product_id': prod.id,
                'product_uom_id': prod.uom_id.id,
                'location_id': self.supplier_loc.id,
                'location_dest_id': self.stock_loc.id,
                'quantity': qty,
                'lot_id': lot.id,
                'owner_id': owner.id if owner else False,
            })
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        return picking, lots

    def _walk(self, units, steps):
        for unit in units:
            for node, wc in steps:
                res = unit.action_pass(node, wc, result='pass')
                self.assertEqual(res['status'], 'ok', f"{unit.sn}@{node.code}")

    def _daily_check(self, equipment, values=(0.6, 'pass')):
        check = self.env['eam.daily.check'].create({
            'equipment_id': equipment.id, 'check_date': self.today, 'shift': 'day',
        })
        check.line_ids[0].measured_val = values[0]
        check.line_ids[1].result = values[1]
        check.action_submit()
        return check

    def _on_hand(self, product):
        quants = self.env['stock.quant'].search([
            ('product_id', '=', product.id), ('location_id', 'child_of', self.stock_loc.id),
        ])
        return sum(quants.mapped('quantity'))

    def _device_api(self, device, endpoint, payload):
        body, status = device._process_idempotent_api(endpoint, payload, remote_ip='10.0.0.9')
        return body

    # ------------------------------------------------------------------
    # The closed loop
    # ------------------------------------------------------------------
    def test_01_full_electronics_flow(self):
        env = self.env
        now = fields.Datetime.now()

        # ============ Step 1: purchase / consignment receipt -> IQC -> reel lots ============
        reel_rule = env['mes.barcode.rule'].create({
            'name': 'E2E Reel Rule', 'code': 'RULE-E2E-REEL', 'scene': 'reel', 'reset_period': 'none',
            'segment_ids': [
                Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'RL'}),
                Command.create({'sequence': 20, 'segment_type': 'sequence', 'padding': 5, 'radix': '10'}),
            ],
        })
        reel_codes = reel_rule.action_generate_codes(count=4)
        self.assertEqual(len(set(reel_codes)), 4)

        _pick_v, lots_v = self._receive(self.vendor, [
            (self.cap, 120.0, reel_codes[0], 'DC2026W45'),
            (self.cap_alt, 500.0, reel_codes[1], 'DC2026W46'),
            (self.relay, 20.0, reel_codes[2], 'RLY-2026W40'),
        ])
        _pick_c, lots_c = self._receive(
            self.consignor, [(self.mcu, 20.0, reel_codes[3], 'MCU-2026W38')], owner=self.consignor,
        )
        lot_cap, lot_alt, lot_relay = (lots_v[reel_codes[i]] for i in range(3))
        lot_mcu = lots_c[reel_codes[3]]
        self.assertEqual(lot_mcu.msd_state, 'sealed')
        consigned_quant = env['stock.quant'].search([
            ('product_id', '=', self.mcu.id), ('lot_id', '=', lot_mcu.id),
            ('location_id', '=', self.stock_loc.id),
        ])
        self.assertEqual(consigned_quant.owner_id, self.consignor)
        self.assertEqual(consigned_quant.material_pool, 'consignment')

        # Housings are bought without IQC gate
        env['stock.quant']._update_available_quantity(self.housing, self.stock_loc, 20.0)

        # ============ Step 2: PMC global kitting + substitutes + MO-PCBA / MO-FG ============
        mo_pcba = env['mrp.production'].create({
            'product_id': self.pcba.id,
            'product_qty': 10.0,
            'bom_id': self.pcba_bom.id,
            'mes_route_id': self.pcba_route.id,
            'customer_id': self.consignor.id,
            'location_dest_id': self.semi_loc.id,
            'date_deadline': now + timedelta(days=2),
        })
        mo_pcba.action_confirm()
        mo_fg = env['mrp.production'].create({
            'product_id': self.fg.id,
            'product_qty': 4.0,
            'bom_id': self.fg_bom.id,
            'mes_route_id': self.fg_route.id,
            'customer_id': self.export_customer.id,
            'pmc_parent_mo_id': mo_pcba.id,
        })
        mo_fg.action_confirm()

        # Consignment isolation: another customer's MO cannot reserve the consigned MCU
        other_mo = env['mrp.production'].create({
            'product_id': self.other_pcba.id,
            'product_qty': 5.0,
            'bom_id': env['mrp.bom'].create({
                'product_tmpl_id': self.other_pcba.product_tmpl_id.id,
                'bom_line_ids': [Command.create({'product_id': self.mcu.id, 'product_qty': 1.0})],
            }).id,
            'customer_id': self.domestic_customer.id,
        })
        other_mo.action_confirm()
        other_mo.action_assign()
        self.assertEqual(sum(other_mo.move_raw_ids.move_line_ids.mapped('quantity')), 0.0)
        other_mo.action_cancel()

        run = env['pmc.kitting.run'].create({'mo_ids': [Command.set([mo_pcba.id, mo_fg.id])]})
        run.action_compute_kitting()
        line_pcba = run.line_ids.filtered(lambda ln: ln.mo_id == mo_pcba)
        self.assertAlmostEqual(line_pcba.kitting_rate, 100.0)
        self.assertEqual(line_pcba.shortage_count, 0)
        line_fg = run.line_ids.filtered(lambda ln: ln.mo_id == mo_fg)
        self.assertLess(line_fg.kitting_rate, 100.0)  # PCBA not yet produced

        run.action_apply_substitutes(mo_ids=mo_pcba)
        cap_moves = mo_pcba.move_raw_ids.filtered(lambda m: m.product_id == self.cap)
        alt_moves = mo_pcba.move_raw_ids.filtered(lambda m: m.product_id == self.cap_alt)
        self.assertAlmostEqual(sum(cap_moves.mapped('product_uom_qty')), 120.0)
        self.assertAlmostEqual(sum(alt_moves.mapped('product_uom_qty')), 80.0)
        self.assertTrue(all(m.original_product_id == self.cap and m.is_substituted for m in alt_moves))
        mo_pcba.action_assign()
        self.assertEqual(mo_pcba.reservation_state, 'assigned')
        mcu_lines = mo_pcba.move_raw_ids.filtered(lambda m: m.product_id == self.mcu).move_line_ids
        self.assertEqual(mcu_lines.mapped('owner_id'), self.consignor)

        # High-frequency rush insertion simulation (APS)
        aps_line_1 = self._wc(
            'E2E APS SMT Line 1', 'E2E-APS-01', wc_type='line', resource_mode='takt',
            effective_cph=20000.0, standard_setup_minutes=30.0,
            same_tooling_setup_minutes=15.0, same_product_setup_minutes=5.0,
        )
        aps_line_2 = self._wc(
            'E2E APS SMT Line 2', 'E2E-APS-02', wc_type='line', resource_mode='takt',
            effective_cph=20000.0, standard_setup_minutes=30.0,
            same_tooling_setup_minutes=15.0, same_product_setup_minutes=5.0,
        )
        aps_aging = self._wc(
            'E2E APS Aging', 'E2E-APS-AGE', resource_mode='capacity',
            batch_capacity=400, fixed_cycle_hours=4.0, standard_setup_minutes=0.0,
        )
        run_h, setup_m = aps_line_1._compute_pmc_duration_hours(mo_pcba)
        self.assertAlmostEqual(run_h, 0.25)  # 10 boards * 500 pts / 20000 CPH
        blocker_bom = env['mrp.bom'].create({
            'product_tmpl_id': self.other_pcba.product_tmpl_id.id,
            'smt_points_top': 300, 'smt_points_bot': 200, 'tooling_code': 'E2E-STN-BLK',
            'bom_line_ids': [Command.create({'product_id': self.general_res.id, 'product_qty': 1.0})],
        })
        blocker_mo = env['mrp.production'].create({
            'product_id': self.other_pcba.id, 'product_qty': 200.0, 'bom_id': blocker_bom.id,
        })
        blocker_mo.action_confirm()
        slot_blocker = env['pmc.schedule.slot'].create({
            'mo_id': blocker_mo.id, 'workcenter_id': aps_line_1.id,
            'start_time': now + timedelta(hours=1), 'end_time': now + timedelta(hours=6, minutes=30),
            'run_hours': 5.0, 'setup_minutes': 30.0,
        })
        self.assertEqual(slot_blocker.zone, 'frozen')
        slot_pcba = env['pmc.schedule.slot'].create({
            'mo_id': mo_pcba.id, 'workcenter_id': aps_line_1.id,
            'start_time': now + timedelta(hours=10), 'end_time': now + timedelta(hours=15, minutes=30),
            'run_hours': 5.0, 'setup_minutes': 30.0,
        })
        self.assertEqual(slot_pcba.zone, 'slushy')
        slot_fg = env['pmc.schedule.slot'].create({
            'mo_id': mo_fg.id, 'workcenter_id': aps_aging.id,
            'start_time': slot_pcba.end_time + timedelta(hours=2),
            'end_time': slot_pcba.end_time + timedelta(hours=6),
        })
        rush_product = self._prod('E2E Rush Board')
        rush_mo = env['mrp.production'].create({
            'product_id': rush_product.id,
            'product_qty': 200.0,
            'is_rush': True,
            'bom_id': env['mrp.bom'].create({
                'product_tmpl_id': rush_product.product_tmpl_id.id,
                'smt_points_top': 300, 'smt_points_bot': 200, 'tooling_code': 'E2E-STN-RUSH',
                'bom_line_ids': [Command.create({'product_id': self.general_res.id, 'product_qty': 1.0})],
            }).id,
        })
        rush_mo.action_confirm()
        sim_cmp = env['pmc.rush.simulation'].create({
            'rush_mo_id': rush_mo.id,
            'candidate_workcenter_ids': [Command.set([aps_line_1.id, aps_line_2.id])],
        })
        sim_cmp.action_simulate()
        self.assertEqual(sim_cmp.recommended_workcenter_id, aps_line_2)
        orig_end = slot_pcba.end_time
        orig_fg_start = slot_fg.start_time
        sim_l1 = env['pmc.rush.simulation'].create({
            'rush_mo_id': rush_mo.id,
            'candidate_workcenter_ids': [Command.set([aps_line_1.id])],
            'force_break_frozen': False,
        })
        sim_l1.action_simulate()
        self.assertEqual(slot_pcba.end_time, orig_end)  # what-if never mutates real slots
        self.assertEqual(sim_l1.impact_line_ids.mapped('mo_id'), mo_pcba)
        sim_l1.action_confirm_rush()
        self.assertEqual(sim_l1.state, 'confirmed')
        self.assertGreater(slot_pcba.end_time, orig_end)
        self.assertGreater(slot_fg.start_time, orig_fg_start)

        # ============ Step 3: equipment daily check + metrology calibration lock ============
        daily_tpl = env['eam.daily.check.template'].create({
            'name': 'E2E SMT Mounter Daily Check', 'code': 'TPL-E2E-SMT',
            'item_ids': [
                Command.create({
                    'sequence': 10, 'name': 'Air Pressure', 'value_type': 'numeric',
                    'min_val': 0.5, 'max_val': 0.7, 'uom': 'MPa', 'is_mandatory': True,
                }),
                Command.create({
                    'sequence': 20, 'name': 'Safety Cover', 'value_type': 'pass_fail', 'is_mandatory': True,
                }),
            ],
        })
        eq_top = env['maintenance.equipment'].create({
            'name': 'E2E TOP Mounter', 'equipment_code': 'E2E-EQ-TOP', 'workcenter_id': self.wc_top.id,
            'asset_class': 'production', 'require_daily_check': True, 'check_template_id': daily_tpl.id,
        })
        bench_fct = env['maintenance.equipment'].create({
            'name': 'E2E FCT Power Source', 'equipment_code': 'E2E-MET-FCT', 'workcenter_id': self.wc_fct.id,
            'asset_class': 'metrology', 'cal_lock_on_expire': True,
            'last_calibration_date': self.today - timedelta(days=370),
            'next_calibration_date': self.today - timedelta(days=5),
            'cal_cert_no': 'CERT-E2E-OLD',
        })
        self.assertEqual(bench_fct.cal_status, 'expired')
        self.assertIn(bench_fct, bench_fct.action_check_calibration_status()['locked'])
        self.assertTrue(self.wc_fct.eam_locked)

        # ============ Step 4: SMT BOT -> TOP -> DIP -> FCT ============
        units = mo_pcba.action_generate_mes_units(unit_type='pcba', qty=10)
        spare = mo_pcba.action_generate_mes_units(unit_type='pcba', prefix='E2E-SPARE', qty=1)
        self.assertEqual(len(units), 10)

        # 4.1 Solder paste thaw -> mix -> open on printer, stencil mounted
        paste_lot = env['stock.lot'].create({
            'name': 'E2E-PASTE-01', 'product_id': self.paste_product.id, 'vendor_lot': 'SAC-2026W44',
        })
        t_thaw = now - timedelta(hours=6)
        paste_lot.action_paste_start_thaw(temperature=23.5, now=t_thaw)
        t_mix = t_thaw + timedelta(hours=4, minutes=30)
        paste_lot.action_paste_start_mix(now=t_mix)
        with self.assertRaises(UserError):  # cannot open before mixing is finished
            paste_lot.action_paste_open_use(mo_pcba, self.wc_printer, now=t_mix + timedelta(minutes=1))
        paste_lot.action_paste_finish_mix(now=t_mix + timedelta(minutes=5))
        paste_feed = paste_lot.action_paste_open_use(
            mo_pcba, self.wc_printer, temperature=24.0, now=now - timedelta(minutes=60),
        )
        self.assertEqual(paste_lot.paste_state, 'in_use')
        self.assertTrue(paste_feed.is_active)

        stencil = env['mes.tooling'].create({
            'code': 'E2E-STN-BOT', 'name': 'E2E BOT Stencil', 'tooling_type': 'stencil',
            'product_ids': [Command.set([self.pcba.id])], 'mount_side': 'bot',
            'min_tension': 35.0, 'max_tension': 50.0, 'clean_interval': 0, 'max_use_count': 1000,
        })
        with self.assertRaises(UserError):  # wrong side
            stencil.action_mount_machine_tooling(
                mo_pcba, self.wc_printer, mount_side='top', tension_values=[42, 43, 41, 44, 42],
            )
        stencil.action_mount_machine_tooling(
            mo_pcba, self.wc_printer, mount_side='bot', tension_values=[42.0, 43.5, 41.8, 44.0, 42.5],
        )
        self.assertEqual(stencil.state, 'in_use')

        # 4.2 SMT programs (feeder tables) + reel loading poka-yoke
        prog_bot = env['mes.smt.program'].create({
            'name': 'E2E BOT Program', 'code': 'PRG-E2E-BOT', 'product_id': self.pcba.id,
            'bom_id': self.pcba_bom.id, 'mount_side': 'bot',
            'slot_ids': [Command.create({
                'slot_no': 'B01', 'product_id': self.cap.id,
                'substitute_product_ids': [Command.set([self.cap_alt.id])],
                'designators': 'C1-C8', 'qty_per_board': 8.0,
            })],
        })
        prog_top = env['mes.smt.program'].create({
            'name': 'E2E TOP Program', 'code': 'PRG-E2E-TOP', 'product_id': self.pcba.id,
            'bom_id': self.pcba_bom.id, 'mount_side': 'top',
            'slot_ids': [
                Command.create({
                    'slot_no': 'T01', 'product_id': self.cap.id,
                    'substitute_product_ids': [Command.set([self.cap_alt.id])],
                    'designators': 'C9-C20', 'qty_per_board': 12.0,
                }),
                Command.create({
                    'slot_no': 'T02', 'product_id': self.mcu.id, 'designators': 'U1', 'qty_per_board': 1.0,
                }),
            ],
        })
        for prog in (prog_bot, prog_top):
            self.assertTrue(prog.action_validate_against_bom())
            prog.action_activate()
        Feed = env['mes.station.feed']
        t_load = now - timedelta(hours=1)
        with self.assertRaises(UserError):  # relay reel on a capacitor slot
            Feed.action_load_reel(mo_pcba, self.wc_bot, prog_bot, 'B01', lot_relay, now=t_load)
        Feed.action_load_reel(mo_pcba, self.wc_bot, prog_bot, 'B01', lot_cap, feeder_code='FD-B01', now=t_load)
        Feed.action_load_reel(
            mo_pcba, self.wc_top, prog_top, 'T01', lot_alt, feeder_code='FD-T01', now=t_load,
        )  # approved substitute reel
        with self.assertRaises(UserError):  # sealed MSD reel must not be fed
            lot_mcu._check_msd_ready_for_feed(now=t_load)
        lot_mcu.action_msd_unpack(temperature=25.0, humidity=55.0, now=now - timedelta(hours=2))
        self.assertEqual(lot_mcu.msd_state, 'exposed')
        Feed.action_load_reel(mo_pcba, self.wc_top, prog_top, 'T02', lot_mcu, feeder_code='FD-T02', now=t_load)
        with self.assertRaises(UserError):  # cap reel is not allowed at DIP
            Feed.action_load_batch(mo_pcba, self.wc_dip, lot_cap, now=t_load)
        Feed.action_load_batch(mo_pcba, self.wc_dip, lot_relay, now=t_load)

        # 4.3 PRINT_BOT (paste + stencil) for all units
        self._walk(units, [(self.pn['PRINT_BOT'], self.wc_printer)])
        self.assertEqual(stencil.total_use_count, 10)

        # 4.4 MOUNT_BOT under FAI hard lock: 2 first articles, then locked until sign-off
        fai = self.wc_bot.action_trigger_fai(mo=mo_pcba, node=self.pn['MOUNT_BOT'])
        self.assertEqual(self.wc_bot.fai_status, 'pending')
        self._walk(units[:2], [(self.pn['MOUNT_BOT'], self.wc_bot)])
        with self.assertRaises(UserError):
            units[2].action_pass(self.pn['MOUNT_BOT'], self.wc_bot, result='pass')
        fai.action_submit_result()
        self.assertEqual(fai.result, 'pass')
        self.assertEqual(self.wc_bot.fai_status, 'passed')
        self._walk(units[2:], [(self.pn['MOUNT_BOT'], self.wc_bot)])

        # 4.5 MOUNT_TOP requires the daily check of the current shift
        with self.assertRaises(UserError):
            units[0].action_pass(self.pn['MOUNT_TOP'], self.wc_top, result='pass')
        bad_check = self._daily_check(eq_top, values=(0.2, 'pass'))
        self.assertEqual(bad_check.state, 'failed')
        with self.assertRaises(UserError):
            units[0].action_pass(self.pn['MOUNT_TOP'], self.wc_top, result='pass')
        good_check = self._daily_check(eq_top)
        self.assertEqual(good_check.state, 'passed')
        self._walk(units, [(self.pn['MOUNT_TOP'], self.wc_top)])
        self.assertTrue(lot_mcu.action_msd_check_floor_life(now=now))
        with self.assertRaises(UserError):  # 200h later the MSL3 floor life (168h) is exceeded
            lot_mcu._check_msd_ready_for_feed(now=now + timedelta(hours=200))

        # 4.6 DIP: wave pallet batch pass for 4 units, remaining 6 individually
        pallet = env['mes.tooling'].create({
            'code': 'E2E-PAL-01', 'name': 'E2E Wave Pallet', 'tooling_type': 'wave_pallet',
            'product_ids': [Command.set([self.pcba.id])], 'capacity': 4,
            'max_use_count': 100, 'clean_interval': 0,
        })
        self.assertEqual(len(pallet.action_bind_units(units[:4])), 4)
        pallet_res = pallet.action_carrier_pass(self.pn['DIP'], self.wc_dip, result='pass')
        self.assertEqual(len(pallet_res), 4)
        pallet.action_unbind_all(increment_use=True)
        self.assertEqual(pallet.total_use_count, 1)
        self._walk(units[4:], [(self.pn['DIP'], self.wc_dip)])

        # Dual-dimension recall: affected units by reel and by vendor date code
        self.assertEqual(Feed.get_affected_units_by_lot(lot_cap), units)
        self.assertEqual(Feed.get_affected_units_by_vendor_lot('DC2026W45'), units)

        # 4.7 FCT: expired metrology instrument locks the station
        fct_items = [{
            'code': 'VCC', 'name': 'VCC Rail', 'lower': 3.2, 'upper': 3.4, 'value': 3.3, 'uom': 'V', 'result': 'pass',
        }]
        with self.assertRaises(UserError):
            units[0].action_pass(
                self.pn['FCT'], self.wc_fct, result='pass', equipment_code='E2E-MET-FCT', test_items=fct_items,
            )
        recal = env['eam.calibration.record'].create({
            'equipment_id': bench_fct.id, 'calibration_date': self.today,
            'next_calibration_date': self.today + timedelta(days=365),
            'cert_no': 'CERT-E2E-NEW', 'agency': 'NIM Lab', 'result': 'pass',
        })
        recal.action_confirm()
        self.assertEqual(bench_fct.cal_status, 'valid')
        self.assertFalse(self.wc_fct.eam_locked)

        # Andon escalation rule (L1 immediate, L2 after 15 min, L3 after 30 min)
        grp_user = env.ref('mes_core.mes_core_group_user')
        grp_mgr = env.ref('mes_core.mes_core_group_manager')
        l1_user, l2_user = (env['res.users'].create({
            'name': f'E2E Andon {lvl}', 'login': f'e2e_andon_{lvl}', 'email': f'{lvl}@example.com',
            'group_ids': [Command.set([grp_user.id])],
        }) for lvl in ('l1', 'l2'))
        l3_user = env['res.users'].create({
            'name': 'E2E Andon l3', 'login': 'e2e_andon_l3', 'email': 'l3@example.com',
            'group_ids': [Command.set([grp_mgr.id])],
        })
        env['mes.andon.rule'].create({
            'name': 'E2E FCT NG Escalation', 'trigger_rule': 'consecutive_ng',
            'l1_delay_minutes': 0, 'l2_delay_minutes': 15, 'l3_delay_minutes': 30,
            'l1_user_ids': [Command.set([l1_user.id])],
            'l2_user_ids': [Command.set([l2_user.id])],
            'l3_user_ids': [Command.set([l3_user.id])],
            'webhook_channel': 'wecom',
            'webhook_url': 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=e2e-dry-run',
            'dry_run': True,
        })

        # One NG -> repair loop -> forced re-test PASS
        res_ng = units[0].action_pass(
            self.pn['FCT'], self.wc_fct, result='fail', defect_code=self.defect,
            equipment_code='E2E-MET-FCT', test_items=[dict(fct_items[0], value=2.1, result='fail')],
        )
        self.assertEqual(units[0].state, 'ng')
        repair = env['mes.repair.order'].browse(res_ng['repair_order_id'])
        self.assertTrue(repair)
        with self.assertRaises(UserError):  # blocked from skipping the repair
            units[0].action_pass(self.pn['FCT'], self.wc_fct, result='pass')
        repair.action_start_repair()
        repair.action_complete_repair()
        self.assertEqual(units[0].state, 'in_progress')
        self.assertEqual(units[0].allowed_next_node_ids, self.pn['FCT'])
        res_retest = units[0].action_pass(
            self.pn['FCT'], self.wc_fct, result='pass', equipment_code='E2E-MET-FCT', test_items=fct_items,
        )
        self.assertTrue(res_retest['is_rework'])
        self.assertEqual(units[0].state, 'done')
        self.assertEqual(units[0].repair_count, 1)

        for unit in units[4:]:
            res = unit.action_pass(
                self.pn['FCT'], self.wc_fct, result='pass', equipment_code='E2E-MET-FCT', test_items=fct_items,
            )
            self.assertEqual(res['status'], 'ok')
            self.assertEqual(unit.state, 'done')

        # 3 consecutive NG on FCT -> Andon lock + escalation
        for unit in units[1:4]:
            unit.action_pass(self.pn['FCT'], self.wc_fct, result='fail', defect_code=self.defect)
        self.assertTrue(self.wc_fct.locked_by_quality)
        alert = env['qms.andon.alert'].search([
            ('workcenter_id', '=', self.wc_fct.id), ('state', '=', 'locked'),
        ], limit=1)
        self.assertEqual(alert.trigger_rule, 'consecutive_ng')
        self.assertEqual(alert.escalation_level, 'l1')
        self.assertEqual(len(alert.push_log_ids), 1)
        env['qms.andon.alert']._cron_escalate_andon_alerts(now=alert.locked_at + timedelta(minutes=16))
        self.assertEqual(alert.escalation_level, 'l2')
        env['qms.andon.alert']._cron_escalate_andon_alerts(now=alert.locked_at + timedelta(minutes=35))
        self.assertEqual(alert.escalation_level, 'l3')
        self.assertEqual(len(alert.push_log_ids), 3)

        repairs = units[1:4].repair_order_ids.filtered(lambda r: r.state != 'done')
        self.assertEqual(len(repairs), 3)
        for rep in repairs:
            rep.action_start_repair()
            rep.action_complete_repair()
        with self.assertRaises(UserError):  # retest blocked while the line is locked
            units[1].action_pass(self.pn['FCT'], self.wc_fct, result='pass')
        with self.assertRaises(UserError):
            alert.action_unlock()  # containment action is mandatory
        alert.action_taken = 'Replaced FCT fixture pogo pins and re-verified golden sample.'
        alert.action_unlock()
        self.assertFalse(self.wc_fct.locked_by_quality)
        for unit in units[1:4]:
            res = unit.action_pass(self.pn['FCT'], self.wc_fct, result='pass')
            self.assertTrue(res['is_rework'])
            self.assertEqual(unit.state, 'done')
        self.assertEqual(set(units.mapped('state')), {'done'})

        # 4.8 Solder paste open-time expiry locks the printer
        paste_lot.write({'open_expire_at': fields.Datetime.now() - timedelta(minutes=5)})
        with self.assertRaises(UserError):
            spare.action_pass(self.pn['PRINT_BOT'], self.wc_printer, result='pass')
        self.assertFalse(paste_lot.action_paste_check_expiry())
        self.assertEqual(paste_lot.paste_state, 'scrapped')
        self.assertFalse(paste_feed.is_active)

        # ============ Step 5a: MO-PCBA summary write-back -> semi-finished store ============
        batch = env['mes.erp.sync.batch'].create({'mo_id': mo_pcba.id, 'sync_mode': 'complete_mo'})
        batch.action_collect_units()
        self.assertEqual(batch.qty_done, 10.0)
        self.assertEqual(spare.state, 'new')
        batch.action_sync_to_erp()
        self.assertEqual(batch.state, 'synced')
        self.assertEqual(mo_pcba.state, 'done')
        semi_quants = env['stock.quant'].search([
            ('product_id', '=', self.pcba.id), ('location_id', '=', self.semi_loc.id),
        ])
        self.assertAlmostEqual(sum(semi_quants.mapped('quantity')), 10.0)
        mcu_done_lines = mo_pcba.move_raw_ids.filtered(lambda m: m.product_id == self.mcu).move_line_ids
        self.assertEqual(sum(mcu_done_lines.mapped('quantity')), 10.0)
        self.assertEqual(mcu_done_lines.owner_id, self.consignor)

        # ============ Step 5b: final assembly (6 processes) + device REST API ============
        fg_units = mo_fg.action_generate_mes_units(unit_type='fg', qty=4)
        pcba_done = units[:4]
        Device = env['mes.iot.device']
        dev_dbg = Device.create({
            'name': 'E2E Debug Gateway', 'code': 'E2E-GW-DBG', 'workcenter_id': self.wc_dbg.id,
            'default_node_id': self.fn['DEBUG'].id, 'api_token': 'e2e-token-dbg-123456',
        })
        dev_age = Device.create({
            'name': 'E2E Aging Gateway', 'code': 'E2E-GW-AGE', 'workcenter_id': self.wc_age.id,
            'default_node_id': self.fn['AGING'].id, 'api_token': 'e2e-token-age-123456',
        })
        dev_cal = Device.create({
            'name': 'E2E Calibration Bench Gateway', 'code': 'E2E-GW-CAL', 'workcenter_id': self.wc_cal.id,
            'default_node_id': self.fn['CALIB'].id, 'api_token': 'e2e-token-cal-123456',
        })
        dev_vfy = Device.create({
            'name': 'E2E Verification Gateway', 'code': 'E2E-GW-VFY', 'workcenter_id': self.wc_vfy.id,
            'default_node_id': self.fn['VERIFY'].id, 'api_token': 'e2e-token-vfy-123456',
        })

        # 5.1 Assembly: bind PCBA + housing, scan ASSY
        for fg_unit, pcba_unit in zip(fg_units, pcba_done):
            self.assertEqual(pcba_unit.state, 'done')
            fg_unit.action_bind_component(self.pcba.id, child_unit_id=pcba_unit.id)
            fg_unit.action_bind_component(self.housing.id, component_sn=f'HSG-{fg_unit.sn}')
            self.assertEqual(len(fg_unit.component_ids), 2)
            self.assertEqual(fg_unit.action_pass(self.fn['ASSY'], self.wc_asm)['status'], 'ok')

        # 5.2 Debug via REST API (idempotent replay)
        for idx, fg_unit in enumerate(fg_units):
            payload = {'request_id': f'E2E-DBG-{idx}', 'sn': fg_unit.sn, 'result': 'pass'}
            body = self._device_api(dev_dbg, 'pass', payload)
            self.assertTrue(body['ok'], body)
            self.assertFalse(body['idempotent_replay'])
        replay = self._device_api(
            dev_dbg, 'pass', {'request_id': 'E2E-DBG-0', 'sn': fg_units[0].sn, 'result': 'pass'},
        )
        self.assertTrue(replay['idempotent_replay'])
        self.assertEqual(env['mes.pass.log'].search_count([
            ('unit_id', '=', fg_units[0].id), ('node_id', '=', self.fn['DEBUG'].id),
        ]), 1)

        # 5.3 Aging: dwell-time poka-yoke through the API
        t0 = fields.Datetime.now()
        with freeze_time(t0):
            for idx, fg_unit in enumerate(fg_units):
                body = self._device_api(dev_age, 'pass', {
                    'request_id': f'E2E-AGE-IN-{idx}', 'sn': fg_unit.sn, 'aging_action': 'check_in',
                })
                self.assertTrue(body['ok'], body)
                self.assertEqual(body['data']['status'], 'checked_in')
        with freeze_time(t0 + timedelta(minutes=30)):
            body = self._device_api(dev_age, 'pass', {
                'request_id': 'E2E-AGE-EARLY', 'sn': fg_units[0].sn, 'result': 'pass',
                'aging_action': 'check_out',
            })
            self.assertFalse(body['ok'])
            self.assertEqual(fg_units[0].current_node_id, self.fn['DEBUG'])
        with freeze_time(t0 + timedelta(minutes=65)):
            for idx, fg_unit in enumerate(fg_units):
                body = self._device_api(dev_age, 'pass', {
                    'request_id': f'E2E-AGE-OUT-{idx}', 'sn': fg_unit.sn, 'result': 'pass',
                    'aging_action': 'check_out',
                })
                self.assertTrue(body['ok'], body)
                self.assertEqual(fg_unit.current_node_id, self.fn['AGING'])

        # 5.4 Meter calibration: expired reference bench rejects uploads, then recalibration unlocks
        bench_cal = env['maintenance.equipment'].create({
            'name': 'E2E Meter Calibration Bench', 'equipment_code': 'E2E-MET-CAL',
            'workcenter_id': self.wc_cal.id, 'asset_class': 'metrology', 'cal_lock_on_expire': True,
            'last_calibration_date': self.today - timedelta(days=400),
            'next_calibration_date': self.today - timedelta(days=10), 'cal_cert_no': 'CERT-CAL-OLD',
        })
        bench_cal.action_check_calibration_status()
        calib_items = [{
            'code': 'ERR_1.0Ib', 'name': '1.0Ib Error', 'lower': -0.5, 'upper': 0.5,
            'value': 0.12, 'uom': '%', 'result': 'pass',
        }]
        blocked = self._device_api(dev_cal, 'test_result', {
            'request_id': 'E2E-CAL-BLOCKED', 'sn': fg_units[0].sn, 'result': 'pass',
            'equipment_code': 'E2E-MET-CAL', 'items': calib_items,
        })
        self.assertFalse(blocked['ok'])
        env['eam.calibration.record'].create({
            'equipment_id': bench_cal.id, 'calibration_date': self.today,
            'next_calibration_date': self.today + timedelta(days=365),
            'cert_no': 'CERT-CAL-NEW', 'agency': 'NIM Lab', 'result': 'pass',
        }).action_confirm()
        for idx, fg_unit in enumerate(fg_units):
            payload = {
                'request_id': f'E2E-CAL-{idx}', 'sn': fg_unit.sn, 'result': 'pass',
                'equipment_code': 'E2E-MET-CAL', 'channel_no': f'CH-{idx + 1}', 'items': calib_items,
            }
            body = self._device_api(dev_cal, 'test_result', payload)
            self.assertTrue(body['ok'], body)
            self.assertTrue(body['data']['test_record_id'])
        replay = self._device_api(dev_cal, 'test_result', {
            'request_id': 'E2E-CAL-0', 'sn': fg_units[0].sn, 'result': 'pass',
        })
        self.assertTrue(replay['idempotent_replay'])
        records = env['mes.test.record'].search([('unit_id', '=', fg_units[0].id)])
        self.assertEqual(len(records), 1)
        self.assertEqual(records.item_ids.item_code, 'ERR_1.0Ib')
        self.assertEqual(records.channel_no, 'CH-1')

        # 5.5 Meter verification
        for idx, fg_unit in enumerate(fg_units):
            body = self._device_api(dev_vfy, 'test_result', {
                'request_id': f'E2E-VFY-{idx}', 'sn': fg_unit.sn, 'result': 'pass',
                'items': [{
                    'code': 'CLOCK_ERR', 'name': 'Clock Error', 'lower': -0.5, 'upper': 0.5,
                    'value': 0.1, 'uom': 's/d', 'result': 'pass',
                }],
            })
            self.assertTrue(body['ok'], body)
            self.assertEqual(fg_unit.current_node_id, self.fn['VERIFY'])

        # 5.6 Packing: external nameplate pool + box codes + ZPL anti-reprint
        pool = env['mes.sn.pool'].create({
            'name': 'E2E Nameplate Pool', 'code': 'POOL-E2E-NP', 'pool_type': 'nameplate',
            'partner_id': self.export_customer.id, 'product_id': self.fg.id, 'low_watermark': 1,
            'import_text': 'E2E-NP-0001\nE2E-NP-0002\nE2E-NP-0003\nE2E-NP-0004\nE2E-NP-0005',
        })
        self.assertEqual(len(pool.action_import_lines()), 5)
        box_rule = env['mes.barcode.rule'].create({
            'name': 'E2E Box Rule', 'code': 'RULE-E2E-BOX', 'scene': 'box', 'reset_period': 'none',
            'segment_ids': [
                Command.create({'sequence': 10, 'segment_type': 'fixed', 'value': 'E2EBX'}),
                Command.create({'sequence': 20, 'segment_type': 'sequence', 'padding': 4, 'radix': '10'}),
            ],
        })
        box_codes = box_rule.action_generate_codes(count=2)
        boxes = env['mes.package'].create([
            {'code': code, 'mo_id': mo_fg.id, 'product_id': self.fg.id, 'capacity': 2}
            for code in box_codes
        ])
        np_tmpl = env['mes.label.template'].create({
            'name': 'E2E Nameplate ZPL', 'code': 'TMPL-E2E-NP', 'scene': 'nameplate', 'engine': 'zpl',
            'is_default': True, 'enforce_unique_print': True,
            'zpl_body': '^XA^FO20,20^FD{{ barcode }}^FS^FO20,60^FD{{ product_code }}^FS^XZ',
        })
        box_tmpl = env['mes.label.template'].create({
            'name': 'E2E Box ZPL', 'code': 'TMPL-E2E-BOX', 'scene': 'box', 'engine': 'zpl',
            'is_default': True, 'enforce_unique_print': True,
            'zpl_body': '^XA^FD{{ barcode }}^FS^XZ',
        })
        for idx, fg_unit in enumerate(fg_units):
            self.assertEqual(fg_unit.action_pass(self.fn['PACK'], self.wc_pack)['status'], 'ok')
            self.assertEqual(fg_unit.state, 'done')
            line = pool.action_allocate(count=1, unit=fg_unit)
            self.assertEqual(fg_unit.external_sn, line.sn)
            box = boxes[idx // 2]
            box.action_bind_unit(fg_unit)
            print_res = fg_unit.action_print_unit_label(template=np_tmpl, scene='nameplate')
            self.assertEqual(print_res['print_seq'], 1)
            self.assertIn(line.sn, print_res['zpl_output'])
            with self.assertRaises(UserError):  # anti-reprint hard block
                fg_unit.action_print_unit_label(template=np_tmpl, scene='nameplate')
        with self.assertRaises(UserError):  # pool line already bound cannot be re-bound
            pool.line_ids.filtered(lambda ln: ln.state == 'bound')[0].action_bind_unit(fg_units[3])
        self.assertEqual(pool.bound_count, 4)
        self.assertEqual(pool.available_count, 1)
        self.assertTrue(pool.is_low_watermark)
        for box in boxes:
            self.assertEqual(box.state, 'sealed')
            self.assertEqual(box.qc_state, 'pending_fqc')
            self.assertEqual(box.action_print_package_label(template=box_tmpl)['print_seq'], 1)
            with self.assertRaises(UserError):
                box.action_print_package_label(template=box_tmpl)
        self.assertEqual(len(fg_units.mapped('external_sn')), 4)
        self.assertEqual(set(fg_units.mapped('package_id').ids), set(boxes.ids))

        # ============ Step 6: FQC/OQC gates -> inbound -> shipment ============
        def _delivery(partner, box, qty):
            picking = env['stock.picking'].create({
                'picking_type_id': self.warehouse.out_type_id.id,
                'location_id': self.stock_loc.id,
                'location_dest_id': self.customer_loc.id,
                'partner_id': partner.id,
                'mes_package_ids': [Command.set([box.id])],
                'move_ids': [Command.create({
                    'product_id': self.fg.id, 'product_uom_qty': qty, 'product_uom': self.fg.uom_id.id,
                    'location_id': self.stock_loc.id, 'location_dest_id': self.customer_loc.id,
                })],
            })
            picking.action_confirm()
            return picking

        pick_export = _delivery(self.export_customer, boxes[0], 2.0)
        pick_domestic = _delivery(self.domestic_customer, boxes[1], 2.0)
        for box in boxes:
            with self.assertRaises(UserError):
                box.action_check_inbound_allowed()
        with self.assertRaises(UserError):  # un-inspected goods cannot be shipped
            pick_domestic.button_validate()

        fqc = env['qms.inspection'].create({
            'stage': 'fqc', 'product_id': self.fg.id, 'package_ids': [Command.set(boxes.ids)],
            'total_qty': 4,
            'line_ids': [Command.create({
                'code': 'CHK-3CODE', 'name': '3-Code Binding', 'input_type': 'pass_fail',
                'defect_level': 'cr', 'auto_validator': 'verify_3codes',
            })],
        })
        fqc.action_submit_result()
        self.assertEqual(fqc.result, 'pass')
        for box in boxes:
            self.assertEqual(box.qc_state, 'passed')
            self.assertTrue(box.action_check_inbound_allowed())

        # MO-FG summary write-back (FQC passed, so inbound is allowed)
        mo_fg.action_assign()
        batch_fg = env['mes.erp.sync.batch'].create({'mo_id': mo_fg.id, 'sync_mode': 'complete_mo'})
        batch_fg.action_collect_units()
        self.assertEqual(batch_fg.qty_done, 4.0)
        batch_fg.action_sync_to_erp()
        self.assertEqual(mo_fg.state, 'done')
        self.assertAlmostEqual(self._on_hand(self.fg), 4.0)

        # Domestic customer: FQC is enough
        pick_domestic.action_assign()
        pick_domestic.move_ids.picked = True
        pick_domestic.button_validate()
        self.assertEqual(pick_domestic.state, 'done')

        # Export customer: OQC before shipment is required on top of FQC
        pick_export.action_assign()
        pick_export.move_ids.picked = True
        with self.assertRaises(UserError):
            pick_export.button_validate()
        oqc = pick_export.action_create_oqc_inspection()
        self.assertEqual(pick_export.qms_oqc_state, 'pending')
        with self.assertRaises(UserError):
            pick_export.button_validate()
        oqc.action_submit_result()
        self.assertEqual(oqc.result, 'pass')
        self.assertEqual(pick_export.qms_oqc_state, 'passed')
        self.assertTrue(boxes[0].oqc_passed)
        pick_export.button_validate()
        self.assertEqual(pick_export.state, 'done')
        self.assertAlmostEqual(self._on_hand(self.fg), 0.0)

        # ============ Step 6b: consignment reconciliation ============
        wiz = env['pmc.consignment.statement.wizard'].create({
            'partner_id': self.consignor.id,
            'date_from': now - timedelta(days=1),
            'date_to': fields.Datetime.now() + timedelta(hours=1),
            'product_ids': [Command.set([self.mcu.id])],
        })
        wiz.action_generate()
        self.assertEqual(len(wiz.line_ids), 1)
        stmt_line = wiz.line_ids[0]
        self.assertAlmostEqual(stmt_line.opening_qty, 0.0)
        self.assertAlmostEqual(stmt_line.incoming_qty, 20.0)
        self.assertAlmostEqual(stmt_line.production_consumed_qty, 10.0)
        self.assertAlmostEqual(stmt_line.closing_qty, 10.0)

        # ============ Step 6c: subcontract resupply -> IQC receipt -> backflush -> statement ============
        subcontractor = env['res.partner'].create({
            'name': 'E2E SMT Subcontractor', 'is_company': True, 'mes_subcon_enabled': True,
            'mes_subcon_iqc_required': True, 'mes_subcon_loss_rate': 0.5, 'mes_subcon_auto_backflush': True,
        })
        subcon_loc = subcontractor.action_create_subcon_location()
        sub_prod = self._prod('E2E Bracket Assembly', standard_price=50.0)
        sub_comp = self._prod('E2E Bracket Screw', tracking='lot', standard_price=0.1)
        subcon_bom = env['mrp.bom'].create({
            'product_tmpl_id': sub_prod.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'subcontract',
            'subcontractor_ids': [Command.set([subcontractor.id])],
            'mes_subcon_loss_rate': 0.3,
            'mes_subcon_iqc_required': True,
            'bom_line_ids': [Command.create({
                'product_id': sub_comp.id, 'product_qty': 5.0, 'mes_subcon_loss_rate': 1.0,
            })],
        })
        lot_screw = env['stock.lot'].create({
            'name': 'E2E-REEL-SCREW', 'product_id': sub_comp.id, 'company_id': self.company.id,
        })
        env['stock.quant']._update_available_quantity(sub_comp, self.stock_loc, 1000.0, lot_id=lot_screw)
        resupply = env['stock.picking'].create({
            'picking_type_id': self.warehouse.subcontracting_resupply_type_id.id,
            'partner_id': subcontractor.id,
            'location_id': self.stock_loc.id,
            'location_dest_id': subcon_loc.id,
            'move_ids': [Command.create({
                'product_id': sub_comp.id, 'product_uom_qty': 1000.0, 'product_uom': sub_comp.uom_id.id,
                'location_id': self.stock_loc.id, 'location_dest_id': subcon_loc.id,
            })],
        })
        resupply.action_confirm()
        resupply.action_assign()
        for ml in resupply.move_line_ids:
            ml.write({'lot_id': lot_screw.id, 'quantity': 1000.0})
        resupply.button_validate()
        reel = env['mes.subcon.reel'].search([('picking_id', '=', resupply.id)])
        self.assertEqual(len(reel), 1)
        self.assertEqual(reel.reel_code, 'E2E-REEL-SCREW')
        self.assertAlmostEqual(reel.qty_balance, 1000.0)

        receipt = env['stock.picking'].create({
            'picking_type_id': self.warehouse.in_type_id.id,
            'partner_id': subcontractor.id,
            'location_id': self.supplier_loc.id,
            'location_dest_id': self.stock_loc.id,
            'mes_is_subcon_receipt': True,
            'move_ids': [Command.create({
                'product_id': sub_prod.id, 'product_uom_qty': 20.0, 'product_uom': sub_prod.uom_id.id,
                'location_id': self.supplier_loc.id, 'location_dest_id': self.stock_loc.id,
            })],
        })
        receipt.action_confirm()
        self.assertEqual(receipt.qms_iqc_state, 'pending')
        receipt.move_ids.quantity = 20.0
        with self.assertRaises(UserError):
            receipt.button_validate()
        iqc = receipt.qms_inspection_ids[0]
        iqc.action_start()
        iqc.action_submit_result()
        self.assertEqual(receipt.qms_iqc_state, 'passed')
        backflush = receipt.mes_subcon_backflush_ids
        self.assertEqual(len(backflush), 1)
        backflush.action_execute_backflush()
        self.assertEqual(backflush.state, 'done')
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        self.assertAlmostEqual(reel.qty_theoretical_used, 100.0)
        self.assertAlmostEqual(reel.qty_balance, 1000.0 - 100.0 - reel.qty_actual_loss)
        self.assertLess(reel.qty_balance, 1000.0)

        statement = env['mes.subcon.statement'].create({
            'partner_id': subcontractor.id,
            'date_from': date.today().replace(day=1),
            'date_to': date.today() + timedelta(days=1),
        })
        statement.action_generate_lines()
        self.assertAlmostEqual(statement.total_issued_qty, 1000.0)
        statement.action_confirm()
        statement.action_settle()
        self.assertEqual(statement.state, 'settled')
