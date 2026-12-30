# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Cross-order one-code-through (SMT -> DIP same SN) claim tests.

Two independent manufacturing orders (different products, lot-traced ERP
stock, no panel splitting): the SMT order finishes a board, the DIP order
claims the very same SN at its first station and carries it on. Covers the
pre-assigned / dynamic modes, the six claim guards, multi-lot issuance
caps, claim revocation, and the (sn, mo_id) uniqueness + lookup scoping.
"""

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesCrossMoClaim(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.resistor = cls.env['product.product'].create({
            'name': 'R 10k',
            'type': 'consu',
            'is_storable': True,
        })
        # SMT order output: the bare PCBA after SMT + AOI
        cls.pcba_smt = cls.env['product.product'].create({
            'name': 'PCBA-SMT',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        # DIP order output: the same board after DIP + wave solder
        cls.pcba_dip = cls.env['product.product'].create({
            'name': 'PCBA-DIP',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.pcba_other = cls.env['product.product'].create({
            'name': 'PCBA-OTHER',
            'type': 'consu',
            'is_storable': True,
        })
        cls.bom_dip = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_dip.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': cls.pcba_smt.id,
                'product_qty': 1.0,
            })],
        })
        cls.bom_other = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.pcba_other.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [fields.Command.create({
                'product_id': cls.resistor.id,
                'product_qty': 1.0,
            })],
        })

        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'XMO SMT Station',
            'wc_type': 'station',
            'station_code': 'XMO-ST-SMT',
        })
        cls.wc_smt_end = cls.env['mrp.workcenter'].create({
            'name': 'XMO AOI Station',
            'wc_type': 'station',
            'station_code': 'XMO-ST-AOI',
        })
        cls.wc_dip = cls.env['mrp.workcenter'].create({
            'name': 'XMO DIP Start Station',
            'wc_type': 'station',
            'station_code': 'XMO-ST-DIP1',
        })
        cls.wc_dip_end = cls.env['mrp.workcenter'].create({
            'name': 'XMO Wave Station',
            'wc_type': 'station',
            'station_code': 'XMO-ST-DIP2',
        })

        # SMT route: SMT -> AOI (terminal)
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': 'XMO-SMT', 'name': 'XMO SMT Placement', 'node_type': 'start',
        })
        cls.tpl_aoi = cls.env['mes.operation.template'].create({
            'code': 'XMO-AOI', 'name': 'XMO AOI Inspection', 'node_type': 'normal',
        })
        cls.wc_smt.write({'operation_template_ids': [fields.Command.link(cls.tpl_smt.id)]})
        cls.wc_smt_end.write({'operation_template_ids': [fields.Command.link(cls.tpl_aoi.id)]})
        cls.route_smt = cls.env['mes.route'].create({
            'name': 'XMO SMT Route',
            'code': 'XMO-RT-SMT',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route_smt.id,
            'sequence': 10,
            'template_id': cls.tpl_smt.id,
            'code': 'XMO-SMT',
            'name': 'XMO SMT Placement',
            'node_type': 'start',
        })
        cls.node_smt_end = cls.env['mes.route.node'].create({
            'route_id': cls.route_smt.id,
            'sequence': 20,
            'template_id': cls.tpl_aoi.id,
            'code': 'XMO-AOI',
            'name': 'XMO AOI Inspection',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_smt.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_smt_end.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route_smt)

        # DIP route: DIP insert -> wave
        cls.tpl_dip = cls.env['mes.operation.template'].create({
            'code': 'XMO-DIP', 'name': 'XMO DIP Insert', 'node_type': 'start',
        })
        cls.tpl_wave = cls.env['mes.operation.template'].create({
            'code': 'XMO-WAVE', 'name': 'XMO Wave Solder', 'node_type': 'normal',
        })
        cls.wc_dip.write({'operation_template_ids': [fields.Command.link(cls.tpl_dip.id)]})
        cls.wc_dip_end.write({'operation_template_ids': [fields.Command.link(cls.tpl_wave.id)]})
        cls.route_dip = cls.env['mes.route'].create({
            'name': 'XMO DIP Route',
            'code': 'XMO-RT-DIP',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_dip = cls.env['mes.route.node'].create({
            'route_id': cls.route_dip.id,
            'sequence': 10,
            'template_id': cls.tpl_dip.id,
            'code': 'XMO-DIP',
            'name': 'XMO DIP Insert',
            'node_type': 'start',
        })
        cls.node_dip_end = cls.env['mes.route.node'].create({
            'route_id': cls.route_dip.id,
            'sequence': 20,
            'template_id': cls.tpl_wave.id,
            'code': 'XMO-WAVE',
            'name': 'XMO Wave Solder',
            'node_type': 'normal',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route_dip.id,
            'from_node_id': cls.node_dip.id,
            'to_node_id': cls.node_dip_end.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route_dip)

        cls.unit = cls.env['mes.unit']

    @classmethod
    def _create_mo(cls, product, qty, bom, route):
        mo = cls.env['mrp.production'].create({
            'product_id': product.id,
            'product_qty': qty,
            'bom_id': bom.id,
            'mes_route_id': route.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })
        mo.action_confirm()
        return mo

    def _create_smt_unit(self, mo, sn):
        return self.unit.create({
            'sn': sn,
            'unit_type': 'pcba',
            'mo_id': mo.id,
            'product_id': mo.product_id.id,
            'route_id': mo.mes_route_id.id,
            'allowed_next_node_ids': [fields.Command.set([self.node_smt.id])],
            'company_id': mo.company_id.id,
        })

    def _finish_smt_unit(self, unit):
        """Drive an SMT unit through its whole (two-node) route."""
        unit.action_pass(self.node_smt, self.wc_smt, result='pass')
        unit.action_pass(self.node_smt_end, self.wc_smt_end, result='pass')
        self.assertEqual(unit.state, 'done')
        return unit

    def _scan(self, sn, node, workcenter, mo, **kwargs):
        return self.unit.action_scan_pass(
            sn=sn, node_id=node.id, workcenter_id=workcenter.id,
            mo_id=mo.id, **kwargs)

    # ------------------------------------------------------------------
    # pre-assigned vs dynamic mode
    # ------------------------------------------------------------------
    def test_01_generation_flips_mode_to_pre_assigned(self):
        mo = self._create_mo(self.pcba_smt, 3.0, self.bom_other, self.route_smt)
        self.assertEqual(mo.mes_sn_mode, 'dynamic')
        mo.action_generate_mes_units(unit_type='pcba', qty=2)
        self.assertEqual(mo.mes_sn_mode, 'pre_assigned')
        # a dynamic first-scan registration must NOT flip the mode
        mo2 = self._create_mo(self.pcba_smt, 3.0, self.bom_other, self.route_smt)
        self._scan('XMO-DYN-001', self.node_smt, self.wc_smt, mo2)
        self.assertEqual(mo2.mes_sn_mode, 'dynamic')
        self._scan('XMO-DYN-002', self.node_smt, self.wc_smt, mo2)
        self.assertEqual(mo2.mes_sn_mode, 'dynamic')

    def test_02_pre_assigned_rejects_foreign_sn(self):
        mo = self._create_mo(self.pcba_smt, 3.0, self.bom_other, self.route_smt)
        mo.action_generate_mes_units(unit_type='pcba', qty=2)
        with self.assertRaises(UserError):
            self._scan('XMO-NOT-MINE', self.node_smt, self.wc_smt, mo)
        # own pre-assigned SN still passes
        res = self._scan(mo.mes_unit_ids[0].sn, self.node_smt, self.wc_smt, mo)
        self.assertEqual(res['status'], 'ok')

    # ------------------------------------------------------------------
    # dynamic claim: one code through both orders
    # ------------------------------------------------------------------
    def test_03_claim_passes_and_keeps_smt_history(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        mo_dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        src = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0001'))
        smt_log_count = len(src.pass_log_ids)

        res = self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, mo_dip)
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['claimed_from_mo'], mo_smt.name)

        claimed = self.unit.search([
            ('sn', '=', 'XMO-SN-0001'), ('mo_id', '=', mo_dip.id)])
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed.source_unit_id, src)
        self.assertEqual(claimed.state, 'in_progress')
        self.assertEqual(claimed.allowed_next_node_ids, self.node_dip_end)
        # genealogy: component row on the DIP unit pointing at the SMT unit
        self.assertEqual(claimed.component_ids.child_unit_id, src)
        self.assertEqual(claimed.component_ids.product_id, self.pcba_smt)
        # SMT history untouched
        self.assertEqual(src.state, 'done')
        self.assertEqual(len(src.pass_log_ids), smt_log_count)

        # the claimed unit finishes the DIP route under the same SN
        claimed.action_pass(self.node_dip_end, self.wc_dip_end, result='pass')
        self.assertEqual(claimed.state, 'done')
        # invalidate the cached count computes before reading them back
        mo_dip.invalidate_recordset()
        self.assertEqual(mo_dip.mes_done_unit_count, 1)

    def test_04_one_board_claimed_once_1_smt_to_2_dip(self):
        mo_smt = self._create_mo(self.pcba_smt, 3.0, self.bom_other, self.route_smt)
        dip_a = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        dip_b = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        dip_a.mes_source_mo_ids = [fields.Command.link(mo_smt.id)]
        dip_b.mes_source_mo_ids = [fields.Command.link(mo_smt.id)]
        sn1 = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0001'))
        sn2 = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0002'))

        # DIP-A claims board 1
        self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, dip_a)
        # DIP-B cannot steal board 1 (anti double claim)
        with self.assertRaises(UserError):
            self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, dip_b)
        # DIP-B claims board 2 instead
        self._scan('XMO-SN-0002', self.node_dip, self.wc_dip, dip_b)
        self.assertEqual(sn1.downstream_unit_ids.mo_id, dip_a)
        self.assertEqual(sn2.downstream_unit_ids.mo_id, dip_b)

    def test_05_source_binding_and_missing_source(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        mo_other = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        dip.mes_source_mo_ids = [fields.Command.link(mo_smt.id)]
        self._finish_smt_unit(self._create_smt_unit(mo_other, 'XMO-SN-0001'))

        # source order not among the configured sources
        with self.assertRaises(UserError):
            self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, dip)
        # source-bound order never auto-registers an unknown SN
        with self.assertRaises(UserError):
            self._scan('XMO-SN-9999', self.node_dip, self.wc_dip, dip)

    def test_06_bom_mismatch_blocks_claim(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        # a DIP-order-shaped MO whose BOM does not consume PCBA-SMT
        mo_wrong = self._create_mo(self.pcba_other, 2.0, self.bom_other, self.route_dip)
        self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0001'))
        with self.assertRaises(UserError):
            self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, mo_wrong)

    def test_07_plan_cap_blocks_claim_and_registration(self):
        mo_smt = self._create_mo(self.pcba_smt, 3.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 1.0, self.bom_dip, self.route_dip)
        self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0001'))
        self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-SN-0002'))
        self._scan('XMO-SN-0001', self.node_dip, self.wc_dip, dip)
        with self.assertRaises(UserError):
            self._scan('XMO-SN-0002', self.node_dip, self.wc_dip, dip)

    def test_08_dynamic_registration_rules(self):
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        # no history at all: registers on the selected order at a start node
        res = self._scan('XMO-FRESH-001', self.node_dip, self.wc_dip, dip)
        self.assertEqual(res['status'], 'ok')
        self.assertFalse(res.get('claimed_from_mo'))
        fresh = self.unit.search([('sn', '=', 'XMO-FRESH-001'), ('mo_id', '=', dip.id)])
        self.assertEqual(len(fresh), 1)
        self.assertFalse(fresh.source_unit_id)
        # a live (not done) SN of another order is never re-registered
        self._create_smt_unit(mo_smt, 'XMO-LIVE-001')
        with self.assertRaises(UserError):
            self._scan('XMO-LIVE-001', self.node_dip, self.wc_dip, dip)
        # non-start node rejects an unknown SN (no silent mid-route entry)
        with self.assertRaises(UserError):
            self._scan('XMO-FRESH-002', self.node_dip_end, self.wc_dip_end, dip)
        # plan cap reached -> no more registration
        dip2 = self._create_mo(self.pcba_dip, 1.0, self.bom_dip, self.route_dip)
        self._scan('XMO-FRESH-010', self.node_dip, self.wc_dip, dip2)
        with self.assertRaises(UserError):
            self._scan('XMO-FRESH-011', self.node_dip, self.wc_dip, dip2)

    def test_09_same_sn_distinct_mo_uniqueness(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-DUP-SN'))
        self._scan('XMO-DUP-SN', self.node_dip, self.wc_dip, dip)
        # (sn, mo_id) unique: same SN twice on the same order is impossible
        with self.assertRaises(Exception):
            self.unit.create({
                'sn': 'XMO-DUP-SN',
                'unit_type': 'pcba',
                'mo_id': dip.id,
                'product_id': dip.product_id.id,
                'route_id': dip.mes_route_id.id,
                'company_id': dip.company_id.id,
            })

    # ------------------------------------------------------------------
    # lookup scoping and station binding
    # ------------------------------------------------------------------
    def test_10_find_unit_by_barcode_scoping(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        src = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-LOOKUP'))
        self._scan('XMO-LOOKUP', self.node_dip, self.wc_dip, dip)
        scoped = self.unit._find_unit_by_barcode('XMO-LOOKUP', mo=mo_smt)
        self.assertEqual(scoped, src)
        scoped_dip = self.unit._find_unit_by_barcode('XMO-LOOKUP', mo=dip)
        self.assertEqual(scoped_dip.mo_id, dip)
        # global legacy lookup prefers the in-flight DIP record
        self.assertEqual(self.unit._find_unit_by_barcode('XMO-LOOKUP'), scoped_dip)
        # all-terminal: newest record wins (id desc)
        scoped_dip.action_pass(self.node_dip_end, self.wc_dip_end, result='pass')
        latest = self.unit._find_unit_by_barcode('XMO-LOOKUP')
        self.assertEqual(latest, scoped_dip)

    def test_11_explicit_mo_overrides_station_binding(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-BIND'))
        # the DIP station still carries the SMT order as current MO
        self.wc_dip.current_mo_id = mo_smt.id
        res = self._scan('XMO-BIND', self.node_dip, self.wc_dip, dip)
        self.assertEqual(res['status'], 'ok')
        # legacy scan (no explicit order) keeps the strict station binding:
        # the claimed DIP unit scanned at a station bound to the SMT order
        with self.assertRaises(UserError):
            self.unit.action_scan_pass(
                sn='XMO-BIND', node_id=self.node_dip.id,
                workcenter_id=self.wc_dip.id)

    # ------------------------------------------------------------------
    # multi-lot issuance checks
    # ------------------------------------------------------------------
    def _issue_supply(self, mo, product, lot, qty):
        """Simulate a done two-step supply picking move linked upstream of the MO raw move."""
        move = self.env['stock.move'].create({
            'product_id': product.id,
            'product_uom_qty': qty,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.env.ref('stock.stock_location_stock').id,
            'state': 'done',
        })
        self.env['stock.move.line'].create({
            'move_id': move.id,
            'product_id': product.id,
            'quantity': qty,
            'lot_id': lot.id,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.env.ref('stock.stock_location_stock').id,
        })
        raw = mo.move_raw_ids.filtered(lambda m: m.product_id == product)[:1]
        raw.move_orig_ids = [fields.Command.link(move.id)]
        return move

    def _sync_unit_lot(self, unit, lot):
        """Mark a unit as ERP-received under ``lot`` (as a manual receipt would)."""
        unit.write({'erp_lot_id': lot.id, 'synced_to_erp': True})
        self.assertEqual(unit.erp_lot_id, lot)

    def _lot(self, name):
        return self.env['stock.lot'].create({
            'name': name,
            'product_id': self.pcba_smt.id,
            'company_id': self.company.id,
        })

    def test_12_issued_lot_map_multi_lot(self):
        dip = self._create_mo(self.pcba_dip, 5.0, self.bom_dip, self.route_dip)
        lot_a, lot_b, lot_c = self._lot('XMO-LOT-A'), self._lot('XMO-LOT-B'), self._lot('XMO-LOT-C')
        self._issue_supply(dip, self.pcba_smt, lot_a, 2.0)
        self._issue_supply(dip, self.pcba_smt, lot_b, 1.0)
        lot_map = dip._get_mes_issued_lot_qty_map(self.pcba_smt)
        self.assertEqual(lot_map, {lot_a.id: 2.0, lot_b.id: 1.0})
        self.assertEqual(dip._get_mes_issued_lot_qty_map(self.resistor), {})

    def test_13_lot_check_cross_lot_and_cap(self):
        mo_smt = self._create_mo(self.pcba_smt, 5.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 5.0, self.bom_dip, self.route_dip)
        dip.mes_check_issued_lot = True
        lot_a, lot_b, lot_c = self._lot('XMO-LOT-A'), self._lot('XMO-LOT-B'), self._lot('XMO-LOT-C')
        self._issue_supply(dip, self.pcba_smt, lot_a, 2.0)
        self._issue_supply(dip, self.pcba_smt, lot_b, 1.0)

        sns = []
        for idx in range(4):
            unit = self._finish_smt_unit(self._create_smt_unit(mo_smt, f'XMO-LOT-{idx:03d}'))
            self._sync_unit_lot(unit, [lot_a, lot_a, lot_b, lot_c][idx])
            sns.append(unit)

        # two claims from lot A fit the issued 2
        self._scan(sns[0].sn, self.node_dip, self.wc_dip, dip)
        self._scan(sns[1].sn, self.node_dip, self.wc_dip, dip)
        # the third lot-A board exceeds the issued 2 (already fully claimed)
        # (sns[0]/sns[1] are lot A; lot B board passes, lot C board is rejected)
        self._scan(sns[2].sn, self.node_dip, self.wc_dip, dip)
        with self.assertRaises(UserError):
            self._scan(sns[3].sn, self.node_dip, self.wc_dip, dip)
        # extra lot-A board -> exhausted lot
        extra = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-LOT-EXTRA'))
        self._sync_unit_lot(extra, lot_a)
        with self.assertRaises(UserError):
            self._scan(extra.sn, self.node_dip, self.wc_dip, dip)

    def test_14_lot_check_requires_synced_lot(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        dip.mes_check_issued_lot = True
        lot_a = self._lot('XMO-LOT-A')
        self._issue_supply(dip, self.pcba_smt, lot_a, 2.0)
        src = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-NOSYNC'))
        # source order never synced to ERP: no lot -> claim rejected
        with self.assertRaises(UserError):
            self._scan(src.sn, self.node_dip, self.wc_dip, dip)

    # ------------------------------------------------------------------
    # claim revocation
    # ------------------------------------------------------------------
    def test_15_unclaim_and_reclaim(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        src = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-UNCLAIM'))
        res = self._scan(src.sn, self.node_dip, self.wc_dip, dip)
        claimed = self.unit.browse(res['unit_id'])
        dip_sn = claimed.id

        claimed.action_unclaim_from_mo()
        self.assertFalse(self.unit.browse(dip_sn).exists())
        self.assertFalse(src.downstream_unit_ids)
        self.assertEqual(len(self.unit.search([('sn', '=', src.sn)])), 1)

        # the board can be claimed again (e.g. on another order)
        dip2 = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        res2 = self._scan(src.sn, self.node_dip, self.wc_dip, dip2)
        self.assertEqual(res2['claimed_from_mo'], mo_smt.name)

    def test_16_unclaim_guards(self):
        mo_smt = self._create_mo(self.pcba_smt, 2.0, self.bom_other, self.route_smt)
        dip = self._create_mo(self.pcba_dip, 2.0, self.bom_dip, self.route_dip)
        src = self._finish_smt_unit(self._create_smt_unit(mo_smt, 'XMO-GUARD'))

        # non-claimed units cannot be unclaimed
        with self.assertRaises(UserError):
            src.action_unclaim_from_mo()

        res = self._scan(src.sn, self.node_dip, self.wc_dip, dip)
        claimed = self.unit.browse(res['unit_id'])
        # non-manager rejected
        operator = self.env['res.users'].create({
            'name': 'XMO Operator',
            'login': 'xmo_operator',
            'email': 'xmo.operator@example.com',
        })
        with self.assertRaises(UserError):
            claimed.with_user(operator).action_unclaim_from_mo()
        # passed beyond the first station -> no revocation
        claimed.action_pass(self.node_dip_end, self.wc_dip_end, result='pass')
        with self.assertRaises(UserError):
            claimed.action_unclaim_from_mo()
        # ERP-synced claim cannot be revoked either
        res2 = self._scan(
            self._finish_smt_unit(
                self._create_smt_unit(mo_smt, 'XMO-GUARD2')).sn,
            self.node_dip, self.wc_dip, dip)
        claimed2 = self.unit.browse(res2['unit_id'])
        claimed2.write({'synced_to_erp': True})
        with self.assertRaises(UserError):
            claimed2.action_unclaim_from_mo()
