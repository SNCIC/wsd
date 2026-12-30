# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64
from uuid import uuid4

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mes_core.tests.common import activate_routes


@tagged('post_install', '-at_install')
class TestMesQms(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['qms.spec'].search([]).write({'active': False})
        cls.company = cls.env.company
        cls.aql_plan = cls.env.ref('mes_qms.qms_aql_plan_default_level_ii')

        cls.categ_electronics = cls.env['product.category'].create({
            'name': 'QMS Test Electronics',
        })
        cls.raw_product = cls.env['product.product'].create({
            'name': '0603 100nF Capacitor QMS',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.categ_electronics.id,
        })
        cls.fg_product = cls.env['product.product'].create({
            'name': 'Smart Energy Meter QMS',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.categ_electronics.id,
        })

        cls.vendor = cls.env['res.partner'].create({
            'name': 'Shenzhen Precision Components Ltd.',
            'is_company': True,
        })
        cls.customer_std = cls.env['res.partner'].create({
            'name': 'Domestic Grid Utility Co.',
            'is_company': True,
        })
        cls.customer_export = cls.env['res.partner'].create({
            'name': 'EuroGrid Export Customer',
            'is_company': True,
        })

        cls.wc_smt = cls.env['mrp.workcenter'].create({
            'name': 'QMS SMT Line 1',
            'wc_type': 'station',
            'station_code': 'QMS-SMT-01',
            'andon_consecutive_ng_limit': 3,
            'andon_fpy_window': 30,
            'andon_fpy_min_rate': 95.0,
            'batch_yield_min_rate': 95.0,
        })
        cls.wc_batch = cls.env['mrp.workcenter'].create({
            'name': 'QMS DIP Batch Station',
            'wc_type': 'station',
            'station_code': 'QMS-DIP-01',
            'batch_yield_min_rate': 95.0,
        })
        cls.wc_pack = cls.env['mrp.workcenter'].create({
            'name': 'QMS Packing Station',
            'wc_type': 'station',
            'station_code': 'QMS-PACK-01',
        })

        cls.uniq = 'QMS' + uuid4().hex[:6].upper()
        cls.route = cls.env['mes.route'].create({
            'name': 'QMS Test Route',
            'code': 'RT-QMS-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.tpl_smt = cls.env['mes.operation.template'].create({
            'code': f'SMT-{cls.uniq}',
            'name': 'SMT Placement',
            'node_type': 'start',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_smt.id])],
        })
        cls.node_smt = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'template_id': cls.tpl_smt.id,
            'code': 'SMT',
            'name': 'SMT Placement',
            'node_type': 'start',
        })
        cls.tpl_pack = cls.env['mes.operation.template'].create({
            'code': f'PACK-{cls.uniq}',
            'name': 'Final Packing',
            'node_type': 'pack',
            'track_mode': 'sn_pass',
            'workcenter_ids': [fields.Command.set([cls.wc_pack.id])],
        })
        cls.node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'template_id': cls.tpl_pack.id,
            'code': 'PACK',
            'name': 'Final Packing',
            'node_type': 'pack',
        })
        cls.tpl_batch = cls.env['mes.operation.template'].create({
            'code': f'DIP_BATCH-{cls.uniq}',
            'name': 'DIP Batch Station',
            'node_type': 'normal',
            'track_mode': 'batch_report',
            'workcenter_ids': [fields.Command.set([cls.wc_batch.id])],
        })
        cls.node_batch = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 30,
            'template_id': cls.tpl_batch.id,
            'code': 'DIP_BATCH',
            'name': 'DIP Batch Station',
            'node_type': 'normal',
            'track_mode': 'batch_report',
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_smt.id,
            'to_node_id': cls.node_pack.id,
            'condition_type': 'pass',
        })
        activate_routes(cls.route)

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.fg_product.id,
            'product_qty': 1000.0,
            'mes_route_id': cls.route.id,
        })

        cls.defect_cold_solder = cls.env['mes.defect.code'].create({
            'code': 'QMS-DEF-01',
            'name': 'Cold Solder Joint',
            'category': 'smt',
        })

        cls.approver_user_2 = cls.env['res.users'].create({
            'name': 'QMS Engineering Approver',
            'login': 'qms_eng_approver_test',
            'email': 'qms_eng@example.com',
            'group_ids': [fields.Command.link(cls.env.ref('mes_core.mes_core_group_manager').id)],
        })

    def test_01_aql_sampling_and_dynamic_switching(self):
        """Test GB/T 2828.1 AQL sampling calculation and Normal/Reduced/Tightened transitions."""
        # Normal inspection for lot=1000 (Code letter J, n=80, MA 0.65: Ac=1/Re=2, MI 1.5: Ac=3/Re=4)
        res_norm = self.aql_plan.compute_sampling(1000, strictness='normal')
        self.assertEqual(res_norm['sample_letter'], 'J')
        self.assertEqual(res_norm['sample_qty'], 80)
        self.assertEqual(res_norm['ac_ma'], 1)
        self.assertEqual(res_norm['re_ma'], 2)
        self.assertEqual(res_norm['ac_mi'], 3)
        self.assertEqual(res_norm['re_mi'], 4)

        # Tightened inspection for lot=1000 (MA 0.65: n=125, Ac=1/Re=2; MI 1.5: Ac=2/Re=3)
        res_tight = self.aql_plan.compute_sampling(1000, strictness='tightened')
        self.assertEqual(res_tight['sample_qty'], 125)
        self.assertEqual(res_tight['ac_mi'], 2)
        self.assertEqual(res_tight['re_mi'], 3)

        # Reduced inspection for lot=1000 (n=32)
        res_red = self.aql_plan.compute_sampling(1000, strictness='reduced')
        self.assertEqual(res_red['sample_qty'], 32)

        # Dynamic switching: 5 consecutive IQC passes -> auto switch to reduced
        for _idx in range(5):
            insp = self.env['qms.inspection'].create({
                'stage': 'iqc',
                'product_id': self.raw_product.id,
                'partner_id': self.vendor.id,
                'aql_plan_id': self.aql_plan.id,
                'total_qty': 1000,
            })
            insp.action_load_spec_and_aql()
            insp.action_submit_result()
            self.assertEqual(insp.result, 'pass')

        self.assertEqual(
            self.aql_plan._get_effective_strictness(product=self.raw_product, partner=self.vendor, stage='iqc'),
            'reduced',
        )

        # Dynamic switching: 2 failures in last 5 -> auto switch to tightened
        for _idx in range(2):
            insp = self.env['qms.inspection'].create({
                'stage': 'iqc',
                'product_id': self.raw_product.id,
                'partner_id': self.vendor.id,
                'aql_plan_id': self.aql_plan.id,
                'total_qty': 1000,
                'line_ids': [
                    fields.Command.create({
                        'name': 'Critical Short Check',
                        'input_type': 'pass_fail',
                        'defect_level': 'cr',
                        'pass_fail_val': 'fail',
                        'ng_qty': 1,
                    }),
                ],
            })
            insp.action_submit_result()
            self.assertEqual(insp.result, 'fail')

        self.assertEqual(
            self.aql_plan._get_effective_strictness(product=self.raw_product, partner=self.vendor, stage='iqc'),
            'tightened',
        )

    def test_02_sip_priority_and_five_input_types(self):
        """Test SIP priority (Customer > Product > Category) and all 5 dynamic input types."""
        spec_cat = self.env['qms.spec'].create({
            'code': 'SIP-CAT-OQC',
            'name': 'Category OQC SIP',
            'stage': 'oqc',
            'categ_id': self.categ_electronics.id,
            'aql_plan_id': self.aql_plan.id,
        })
        spec_prod = self.env['qms.spec'].create({
            'code': 'SIP-PROD-OQC',
            'name': 'Product OQC SIP',
            'stage': 'oqc',
            'product_id': self.fg_product.id,
            'aql_plan_id': self.aql_plan.id,
        })
        spec_cust = self.env['qms.spec'].create({
            'code': 'SIP-CUST-OQC',
            'name': 'Export Customer OQC SIP',
            'stage': 'oqc',
            'partner_id': self.customer_export.id,
            'product_id': self.fg_product.id,
            'aql_plan_id': self.aql_plan.id,
            'item_ids': [
                fields.Command.create({
                    'code': 'T-PF', 'name': 'Visual Check', 'input_type': 'pass_fail', 'defect_level': 'mi',
                }),
                fields.Command.create({
                    'code': 'T-NUM', 'name': 'Clock Error', 'input_type': 'numeric', 'defect_level': 'ma',
                    'lower_limit': -0.5, 'upper_limit': 0.5, 'uom': 's/d',
                }),
                fields.Command.create({
                    'code': 'T-TXT', 'name': 'Firmware Version', 'input_type': 'text', 'defect_level': 'mi',
                }),
                fields.Command.create({
                    'code': 'T-SEL', 'name': 'Plug Type', 'input_type': 'selection',
                    'selection_options': 'EU,US,UK', 'defect_level': 'ma',
                }),
                fields.Command.create({
                    'code': 'T-PHO', 'name': 'Shipping Mark Photo', 'input_type': 'photo', 'defect_level': 'mi',
                }),
            ],
        })

        # Priority checks
        matched_cust = self.env['qms.spec']._match_spec('oqc', product=self.fg_product, partner=self.customer_export)
        self.assertEqual(matched_cust, spec_cust)

        matched_prod = self.env['qms.spec']._match_spec('oqc', product=self.fg_product, partner=self.customer_std)
        self.assertEqual(matched_prod, spec_prod)

        matched_cat = self.env['qms.spec']._match_spec('oqc', product=self.raw_product, partner=self.customer_std)
        self.assertEqual(matched_cat, spec_cat)

        # Execute inspection with all 5 input types
        insp = self.env['qms.inspection'].create({
            'stage': 'oqc',
            'product_id': self.fg_product.id,
            'partner_id': self.customer_export.id,
            'total_qty': 100,
        })
        insp.action_start()
        self.assertEqual(insp.spec_id, spec_cust)
        self.assertEqual(len(insp.line_ids), 5)

        # Submitting without filling required fields must raise UserError
        with self.assertRaises(UserError):
            insp.action_submit_result()

        lines_by_code = {l.code: l for l in insp.line_ids}
        lines_by_code['T-PF'].pass_fail_val = 'pass'
        lines_by_code['T-NUM'].measured_values = '0.10, -0.20, 0.40'
        lines_by_code['T-TXT'].measured_text = 'FW-v2.3.1'
        lines_by_code['T-SEL'].measured_selection = 'EU'
        lines_by_code['T-PHO'].photo = base64.b64encode(b'fake-jpeg-bytes').decode('ascii')

        insp.action_submit_result()
        self.assertEqual(insp.result, 'pass')
        self.assertAlmostEqual(lines_by_code['T-NUM'].measured_avg, 0.1, places=3)

    def test_02b_sip_operation_template_binding(self):
        """A template-bound SIP matches the same operation across every route instance.

        Routes instantiate one node per batch/version, so binding a SIP to a
        template must match nodes from any route carrying that template, while
        an exact node binding only matches its own instance and outranks the
        template binding.
        """
        tpl = self.env['mes.operation.template'].create({
            'code': 'OP-ASM',
            'name': 'Final Assembly',
            'category': 'assembly',
        })
        route_b = self.env['mes.route'].create({
            'name': 'QMS Test Route B',
            'code': 'RT-QMS-01',
            'version': '2.0',
            'default_track_mode': 'sn_pass',
        })
        route_c = self.env['mes.route'].create({
            'name': 'QMS Test Route C',
            'code': 'RT-QMS-01',
            'version': '3.0',
            'default_track_mode': 'sn_pass',
        })
        node_a = self.env['mes.route.node'].create({
            'route_id': route_c.id,
            'sequence': 90,
            'code': 'ASM-A',
            'name': 'Assembly A',
            'template_id': tpl.id,
        })
        node_b = self.env['mes.route.node'].create({
            'route_id': route_b.id,
            'sequence': 10,
            'code': 'ASM-B',
            'name': 'Assembly B',
            'template_id': tpl.id,
        })
        tpl_other = self.env['mes.operation.template'].create({
            'code': f'TST-A-{self.uniq}',
            'name': 'Testing A',
            'node_type': 'normal',
            'track_mode': 'sn_pass',
        })
        node_other = self.env['mes.route.node'].create({
            'route_id': route_b.id,
            'sequence': 95,
            'template_id': tpl_other.id,
            'code': 'TST-A',
            'name': 'Testing A',
        })
        spec_tpl = self.env['qms.spec'].create({
            'code': 'SIP-TPL-FAI',
            'name': 'Assembly FAI SIP (Template)',
            'stage': 'fai',
            'product_id': self.fg_product.id,
            'operation_template_id': tpl.id,
        })
        spec_plain = self.env['qms.spec'].create({
            'code': 'SIP-PLAIN-FAI',
            'name': 'Generic Product FAI SIP',
            'stage': 'fai',
            'product_id': self.fg_product.id,
        })

        # Template binding matches both route instances of the same operation
        self.assertEqual(
            self.env['qms.spec']._match_spec('fai', product=self.fg_product, node=node_a),
            spec_tpl,
        )
        # A node instantiated from another operation falls back to the generic
        # product SIP (the template binding no longer matches it)
        self.assertEqual(
            self.env['qms.spec']._match_spec('fai', product=self.fg_product, node=node_other),
            spec_plain,
        )
        # The template binding outranks the generic product SIP on its nodes
        self.assertEqual(
            self.env['qms.spec']._match_spec('fai', product=self.fg_product, node=node_b),
            spec_tpl,
        )
        # Without a node, the generic product SIP applies
        self.assertEqual(
            self.env['qms.spec']._match_spec('fai', product=self.fg_product),
            spec_plain,
        )

    def test_03_fai_hard_lock_dual_mode(self):
        """Test FAI hard lock on workcenter for both sn_pass and batch_report modes."""
        # FAI orders must carry check items before they can be judged
        self.env['qms.spec'].create({
            'name': 'FAI SIP Energy Meter',
            'code': 'SIP-FAI-QMS-03',
            'stage': 'fai',
            'product_id': self.fg_product.id,
            'fai_allowed_qty': 2,
            'item_ids': [fields.Command.create({
                'code': 'FAI-DIM-01',
                'name': 'First Article Key Dimension',
            })],
        })
        units = self.mo.action_generate_mes_units(unit_type='pcba', qty=4)

        # Trigger FAI on SMT workcenter (window sized by the SIP: 2)
        fai_insp = self.wc_smt.action_trigger_fai(mo=self.mo, node=self.node_smt)
        self.assertEqual(self.wc_smt.fai_status, 'pending')
        self.assertTrue(fai_insp)

        # First 2 units pass as first articles
        units[0].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')
        units[1].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')
        self.assertEqual(self.wc_smt.fai_pass_count, 2)

        # 3rd unit is hard-blocked until FAI sign-off
        with self.assertRaises(UserError):
            units[2].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')

        # Approve FAI -> line unlocks and 3rd unit passes
        # A FAI inspection without a work center cannot be judged (the verdict
        # would have no station to unlock and be silently lost).
        orphan_fai = self.env['qms.inspection'].create({
            'stage': 'fai',
            'product_id': self.fg_product.id,
            'mo_id': self.mo.id,
            'total_qty': 1,
        })
        with self.assertRaises(UserError):
            orphan_fai.action_submit_result()

        fai_insp.line_ids.write({'pass_fail_val': 'pass'})
        fai_insp.action_submit_result()
        self.assertEqual(fai_insp.result, 'pass')
        self.assertEqual(self.wc_smt.fai_status, 'passed')

        res = units[2].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

        # Batch report mode: FAI pending blocks confirming normal work report
        fai_batch = self.wc_batch.action_trigger_fai(mo=self.mo, node=self.node_batch)
        report = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'report_type': 'normal',
            'qty_good': 100.0,
            'qty_ng': 0.0,
        })
        with self.assertRaises(UserError):
            report.action_confirm()

        fai_batch.line_ids.write({'pass_fail_val': 'pass'})
        fai_batch.action_submit_result()
        self.assertEqual(self.wc_batch.fai_status, 'passed')
        report.action_confirm()
        self.assertEqual(report.state, 'confirmed')

    def test_04_ipqc_andon_auto_lock_and_unlock(self):
        """Test IPQC Andon auto-lock on 3 consecutive NG passes and unlock with containment action."""
        self.wc_smt.write({'fai_status': 'not_required', 'locked_by_quality': False})
        units = self.mo.action_generate_mes_units(unit_type='pcba', prefix='ANDON', qty=4)

        # 3 consecutive NG passes trigger Andon lock
        for idx in range(3):
            units[idx].action_pass(
                node=self.node_smt,
                workcenter=self.wc_smt,
                result='fail',
                defect_code=self.defect_cold_solder,
            )

        self.assertTrue(self.wc_smt.locked_by_quality)
        alert = self.env['qms.andon.alert'].search([
            ('workcenter_id', '=', self.wc_smt.id),
            ('state', '=', 'locked'),
        ], limit=1)
        self.assertTrue(alert)
        self.assertEqual(alert.trigger_rule, 'consecutive_ng')
        self.assertTrue(alert.downtime_log_id)

        # 4th unit is blocked while locked
        with self.assertRaises(UserError):
            units[3].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')

        # Unlock without action_taken must fail
        with self.assertRaises(UserError):
            alert.action_unlock()

        # Document containment action and unlock
        alert.action_taken = 'Adjusted solder paste stencil alignment and verified SPI.'
        alert.action_unlock()
        self.assertEqual(alert.state, 'unlocked')
        self.assertFalse(self.wc_smt.locked_by_quality)
        self.assertTrue(alert.downtime_log_id.end_time)

        # 4th unit can now pass
        res = units[3].action_pass(node=self.node_smt, workcenter=self.wc_smt, result='pass')
        self.assertEqual(res['status'], 'ok')

        # Batch report low-yield auto-lock (opt-in via batch_yield_min_rate = 95.0 on wc_batch)
        self.wc_batch.write({'fai_status': 'not_required', 'locked_by_quality': False, 'batch_yield_min_rate': 95.0})
        low_yield_rep = self.env['mes.work.report'].create({
            'mo_id': self.mo.id,
            'node_id': self.node_batch.id,
            'workcenter_id': self.wc_batch.id,
            'report_type': 'normal',
            'qty_good': 80.0,
            'qty_ng': 20.0,
        })
        low_yield_rep.action_confirm()
        self.assertTrue(self.wc_batch.locked_by_quality)
        batch_alert = self.env['qms.andon.alert'].search([
            ('workcenter_id', '=', self.wc_batch.id),
            ('trigger_rule', '=', 'batch_yield'),
            ('state', '=', 'locked'),
        ], limit=1)
        self.assertTrue(batch_alert)

    def test_05_fqc_3code_and_oqc_shipment_gate(self):
        """Test FQC 3-code verification on units and OQC outgoing picking gate without packages."""
        units = self.mo.action_generate_mes_units(unit_type='fg', prefix='FG-QC', qty=2)
        box = self.env['mes.package'].create({
            'product_id': self.fg_product.id,
            'mo_id': self.mo.id,
            'capacity': 2,
        })
        box.action_bind_unit(units[0], external_sn='NP-QMS-0001')
        box.action_bind_unit(units[1], external_sn='NP-QMS-0002')
        self.assertEqual(box.state, 'sealed')

        # Run FQC with verify_3codes auto-validator on unit_ids -> PASS
        fqc = self.env['qms.inspection'].create({
            'stage': 'fqc',
            'product_id': self.fg_product.id,
            'unit_ids': [fields.Command.set(units.ids)],
            'total_qty': 2,
            'line_ids': [
                fields.Command.create({
                    'code': 'CHK-3CODE',
                    'name': '3-Code Binding',
                    'input_type': 'pass_fail',
                    'defect_level': 'cr',
                    'auto_validator': 'verify_3codes',
                }),
            ],
        })
        fqc.action_submit_result()
        self.assertEqual(fqc.result, 'pass')

        # Outgoing picking OQC gate (based on picking moves, not packages)
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.company.id)], limit=1)
        out_picking = self.env['stock.picking'].create({
            'picking_type_id': warehouse.out_type_id.id,
            'location_id': warehouse.lot_stock_id.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'partner_id': self.customer_export.id,
            'move_ids': [
                fields.Command.create({
                    'product_id': self.fg_product.id,
                    'product_uom_qty': 2.0,
                    'product_uom': self.fg_product.uom_id.id,
                    'location_id': warehouse.lot_stock_id.id,
                    'location_dest_id': self.env.ref('stock.stock_location_customers').id,
                }),
            ],
        })
        oqc = out_picking.action_create_oqc_inspection()
        self.assertEqual(out_picking.qms_oqc_state, 'pending')

        # Shipment blocked while OQC is pending
        with self.assertRaises(UserError):
            out_picking.button_validate()

        # Pass OQC -> shipment unblocks
        oqc.action_submit_result()
        self.assertEqual(oqc.result, 'pass')
        self.assertEqual(out_picking.qms_oqc_state, 'passed')

        # 3. Delivery of a batch lot without MES packages: the OQC gate works on
        #    the picking itself, so the inspection is created from the moves.
        out_picking_batch = self.env['stock.picking'].create({
            'picking_type_id': warehouse.out_type_id.id,
            'location_id': warehouse.lot_stock_id.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'partner_id': self.customer_export.id,
            'move_ids': [
                fields.Command.create({
                    'product_id': self.fg_product.id,
                    'product_uom_qty': 50.0,
                    'product_uom': self.fg_product.uom_id.id,
                    'location_id': warehouse.lot_stock_id.id,
                    'location_dest_id': self.env.ref('stock.stock_location_customers').id,
                }),
            ],
        })

        oqc_batch = out_picking_batch.action_create_oqc_inspection()
        self.assertEqual(len(oqc_batch), 1)
        self.assertEqual(oqc_batch.total_qty, 50.0)
        self.assertEqual(out_picking_batch.qms_oqc_state, 'pending')

        # Shipment blocked while the OQC of the delivery is pending
        with self.assertRaises(UserError):
            out_picking_batch.button_validate()

        oqc_batch.action_submit_result()
        self.assertEqual(oqc_batch.result, 'pass')
        self.assertEqual(out_picking_batch.qms_oqc_state, 'passed')

    def test_06_iqc_gate_and_mrb_ncr_dispositions(self):
        """Test IQC quarantine gate, auto NCR creation, MRB dual-sign concession, and rework link."""
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.company.id)], limit=1)
        in_picking = self.env['stock.picking'].create({
            'picking_type_id': warehouse.in_type_id.id,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': warehouse.lot_stock_id.id,
            'partner_id': self.vendor.id,
            'move_ids': [
                fields.Command.create({
                    'product_id': self.raw_product.id,
                    'product_uom_qty': 500.0,
                    'product_uom': self.raw_product.uom_id.id,
                    'location_id': self.env.ref('stock.stock_location_suppliers').id,
                    'location_dest_id': warehouse.lot_stock_id.id,
                }),
            ],
        })
        iqc = in_picking.action_create_iqc_inspection()
        self.assertEqual(in_picking.qms_iqc_state, 'pending')

        # Putaway validation blocked while IQC is pending
        with self.assertRaises(UserError):
            in_picking.button_validate()

        # Fail IQC -> auto-creates MRB NCR
        self.env['qms.inspection.line'].create({
            'inspection_id': iqc.id,
            'name': 'LCR Capacitance',
            'input_type': 'numeric',
            'defect_level': 'cr',
            'lower_limit': 95.0,
            'upper_limit': 105.0,
            'measured_values': '82.0',
        })
        iqc.action_submit_result()
        self.assertEqual(iqc.result, 'fail')
        self.assertEqual(in_picking.qms_iqc_state, 'failed')
        ncr = iqc.ncr_id
        self.assertTrue(ncr)
        self.assertEqual(ncr.state, 'open')

        # Concession requires at least 2 MRB approvers
        admin_user = self.env.ref('base.user_admin')
        ncr.write({
            'disposition': 'concession',
            'mrb_approver_ids': [fields.Command.set([admin_user.id])],
        })
        with self.assertRaises(UserError):
            ncr.action_approve_mrb()

        ncr.write({
            'mrb_approver_ids': [fields.Command.set([admin_user.id, self.approver_user_2.id])],
        })
        ncr.action_approve_mrb()
        self.assertEqual(ncr.state, 'approved')
        self.assertTrue(ncr.concession_tag.startswith('CONC-'))

        ncr.action_execute_disposition()
        self.assertEqual(ncr.state, 'closed')
        self.assertEqual(in_picking.qms_iqc_state, 'passed')

        # Rework disposition creates linked batch repair order with defect lines
        ncr_rework = self.env['qms.ncr'].create({
            'stage': 'ipqc',
            'product_id': self.fg_product.id,
            'mo_id': self.mo.id,
            'defect_qty': 5.0,
            'disposition': 'rework',
        })
        ncr_rework.action_approve_mrb()
        ncr_rework.action_execute_disposition()
        self.assertTrue(ncr_rework.repair_order_id)
        self.assertEqual(ncr_rework.repair_order_id.repair_mode, 'batch')
        self.assertEqual(ncr_rework.repair_order_id.qty_ng, 5.0)

        # Scrap disposition creates linked Odoo 20 scrap stock.move (is_scrap=True)
        ncr_scrap = self.env['qms.ncr'].create({
            'stage': 'iqc',
            'product_id': self.raw_product.id,
            'defect_qty': 3.0,
            'disposition': 'scrap',
        })
        ncr_scrap.action_approve_mrb()
        ncr_scrap.action_execute_disposition()
        self.assertTrue(ncr_scrap.scrap_move_id)
        self.assertEqual(ncr_scrap.scrap_move_id.location_dest_id.usage, 'inventory')
        self.assertEqual(ncr_scrap.scrap_move_id.product_uom_qty, 3.0)

    def test_07_qms_report_templates_render_html(self):
        """Both QWeb print reports render HTML without wkhtmltopdf.

        The reports are rendered through ``_render_qweb_html`` only, so the
        unit test checks that the QWeb templates compile and that their
        helper methods feed the sheet (stage-adaptive title, AQL sampling
        block, check line requirement/measured values, waived material
        marks) in a headless test database.
        """
        # 1. A completed incoming inspection with a tolerance-judged numeric
        #    item and a pass/fail item: the quality inspection report prints
        #    its detail and verdict.
        inspection = self.env['qms.inspection'].create({
            'stage': 'iqc',
            'product_id': self.raw_product.id,
            'partner_id': self.vendor.id,
            'aql_plan_id': self.aql_plan.id,
            'total_qty': 500,
            'line_ids': [
                fields.Command.create({
                    'code': 'R-NUM',
                    'name': 'LCR Capacitance',
                    'input_type': 'numeric',
                    'defect_level': 'ma',
                    'lower_limit': 95.0,
                    'upper_limit': 105.0,
                    'uom': 'nF',
                    'measured_values': '99.8, 100.2',
                }),
                fields.Command.create({
                    'code': 'R-PF',
                    'name': 'Visual Check',
                    'input_type': 'pass_fail',
                    'defect_level': 'cr',
                    'pass_fail_val': 'pass',
                }),
            ],
        })
        inspection.action_submit_result()
        self.assertEqual(inspection.result, 'pass')

        inspection_html, report_type = self.env['ir.actions.report']._render_qweb_html(
            'mes_qms.report_qms_inspection', inspection.ids)
        self.assertEqual(report_type, 'html')
        inspection_html = inspection_html.decode('utf-8')
        # Stage-adaptive sheet title, header data, sampling block, check line
        # detail, verdict and signature bands all read on the sheet.
        self.assertIn('Incoming Quality Inspection Report (IQC)', inspection_html)
        self.assertIn(inspection.code, inspection_html)
        self.assertIn(self.raw_product.name, inspection_html)
        self.assertIn('LCR Capacitance', inspection_html)
        self.assertIn('95 ~ 105 nF', inspection_html)
        self.assertIn('99.8, 100.2 (avg 100)', inspection_html)
        self.assertIn('PASS', inspection_html)
        self.assertIn('Reviewer / Approver Signature', inspection_html)

        # 2. An incoming receipt carrying one material ruled by an IQC SIP
        #    and one material without any incoming specification: the request
        #    sheet marks only the second one waived.
        self.env['qms.spec'].create({
            'code': 'SIP-IQC-REPORT',
            'name': 'Capacitor Incoming SIP',
            'stage': 'iqc',
            'product_id': self.raw_product.id,
        })
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.company.id)], limit=1)
        supplier_loc = self.env.ref('stock.stock_location_suppliers')
        receipt = self.env['stock.picking'].create({
            'picking_type_id': warehouse.in_type_id.id,
            'location_id': supplier_loc.id,
            'location_dest_id': warehouse.lot_stock_id.id,
            'partner_id': self.vendor.id,
            'move_ids': [
                fields.Command.create({
                    'product_id': self.raw_product.id,
                    'product_uom_qty': 500.0,
                    'product_uom': self.raw_product.uom_id.id,
                    'location_id': supplier_loc.id,
                    'location_dest_id': warehouse.lot_stock_id.id,
                }),
                fields.Command.create({
                    'product_id': self.fg_product.id,
                    'product_uom_qty': 20.0,
                    'product_uom': self.fg_product.uom_id.id,
                    'location_id': supplier_loc.id,
                    'location_dest_id': warehouse.lot_stock_id.id,
                }),
            ],
        })
        request_lines = receipt._qms_get_inspection_request_lines()
        self.assertEqual(len(request_lines), 2)
        self.assertFalse(request_lines[0]['waived'])
        self.assertTrue(request_lines[1]['waived'])
        self.assertFalse(receipt._qms_is_inspection_request_waived(request_lines))

        request_html, report_type = self.env['ir.actions.report']._render_qweb_html(
            'mes_qms.report_qms_inspection_request', receipt.ids)
        self.assertEqual(report_type, 'html')
        request_html = request_html.decode('utf-8')
        # Sheet title, receipt header data, material detail and the per-move
        # waived marks read on the request handed to QC.
        self.assertIn('Incoming Inspection Request', request_html)
        self.assertIn(receipt.name, request_html)
        self.assertIn(self.vendor.name, request_html)
        self.assertIn(self.raw_product.name, request_html)
        self.assertIn(self.fg_product.name, request_html)
        self.assertIn('500', request_html)
        self.assertIn('To Inspect', request_html)
        self.assertIn('Waived', request_html)
        self.assertIn('QC Inspector', request_html)
