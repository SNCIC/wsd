# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIncomingInspection(TransactionCase):
    """Incoming inspection on the quality control transfer."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        if not cls.warehouse.qc_type_id:
            cls.warehouse.reception_steps = 'three_steps'
        cls.product = cls.env['product.product'].create({
            'name': 'IQC Test Material',
            'default_code': 'IQC-TEST-1',
            'is_storable': True,
            'tracking': 'lot',
        })
        cls.vendor = cls.env['res.partner'].create({
            'name': 'IQC Test Vendor',
            'is_company': True,
            'manufacturer': 'IQC Test Maker',
        })
        cls.spec = cls.env['qms.spec'].create({
            'code': 'SIP-IQC-TEST-1',
            'name': 'IQC Test Spec',
            'stage': 'iqc',
            'product_id': cls.product.id,
            'sn_iqc_state': 'effective',
            'sn_iqc_sampling_method': 'fixed',
            'sn_iqc_sample_size': 2,
            'item_ids': [
                fields.Command.create({
                    'code': 'N1',
                    'name': 'Length',
                    'input_type': 'numeric',
                    'defect_level': 'ma',
                    'lower_limit': 9.0,
                    'upper_limit': 11.0,
                    'sn_iqc_nominal_value': 10.0,
                    'sn_iqc_sample_record_mode': 'per_sample',
                }),
            ],
        })
        cls.picking = cls.env['stock.picking'].create({
            'picking_type_id': cls.warehouse.qc_type_id.id,
            'location_id': cls.warehouse.wh_input_stock_loc_id.id,
            'location_dest_id': cls.warehouse.wh_qc_stock_loc_id.id,
            'partner_id': cls.vendor.id,
            'move_ids': [
                fields.Command.create({
                    'product_id': cls.product.id,
                    'product_uom_qty': 20.0,
                    'product_uom': cls.product.uom_id.id,
                    'location_id': cls.warehouse.wh_input_stock_loc_id.id,
                    'location_dest_id': cls.warehouse.wh_qc_stock_loc_id.id,
                }),
            ],
        })
        cls.picking.action_confirm()

    def _inspection(self):
        return self.picking.qms_inspection_ids.filtered(
            lambda inspection: inspection.stage == 'iqc')[:1]

    def test_01_control_transfer_creates_inspection_and_block(self):
        inspection = self._inspection()
        self.assertTrue(inspection)
        self.assertTrue(self.picking.qms_iqc_required)
        self.assertEqual(self.picking.qms_iqc_state, 'pending')
        self.assertEqual(len(inspection.sn_iqc_sample_ids), 2)
        self.assertEqual(len(inspection.sn_iqc_sample_value_ids), 2)
        self.picking.move_ids.quantity = 20
        self.picking.move_ids.picked = True
        with self.assertRaises(UserError):
            self.picking.button_validate()

    def test_02_pass_releases_the_receipt(self):
        inspection = self._inspection()
        inspection.action_set_all_pass()
        inspection.action_submit_result()
        self.assertEqual(inspection.result, 'pass')
        self.assertEqual(self.picking.qms_iqc_state, 'passed')

    def test_03_failure_holds_the_batch_and_concession_releases_it(self):
        lot = self.env['stock.lot'].create({
            'name': 'IQC-TEST-LOT-1',
            'product_id': self.product.id,
            'company_id': self.env.company.id,
        })
        inspection = self._inspection()
        inspection.lot_id = lot
        inspection.action_set_all_pass()
        inspection.sn_iqc_sample_value_ids[0].write({
            'measured_value': 5.0,
            'measured_at': fields.Datetime.now(),
        })
        inspection.line_ids._sn_iqc_evaluate_values()
        inspection.action_submit_result()
        self.assertEqual(inspection.result, 'fail')
        self.assertEqual(lot.sn_hold_state, 'blocked')
        self.assertTrue(inspection.ncr_id)
        inspection.action_mark_concession()
        self.assertEqual(inspection.result, 'concession')
        self.assertEqual(self.picking.qms_iqc_state, 'passed')
        self.assertEqual(lot.sn_hold_state, 'none')

    def test_04_request_records_the_material(self):
        lines = self.picking._qms_get_inspection_request_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['product_code'], 'IQC-TEST-1')
        self.assertEqual(lines[0]['warehouse'], self.warehouse.name)
        self.assertFalse(lines[0]['waived'])

    def test_05_report_renders(self):
        inspection = self._inspection()
        inspection.action_set_all_pass()
        html, report_type = self.env['ir.actions.report']._render_qweb_html(
            'sn_wsd_iqc.report_sn_iqc_record', inspection.ids)
        self.assertEqual(report_type, 'html')
        self.assertIn(b'Inspection Record of Purchased', html)
        request_html, request_type = self.env['ir.actions.report']._render_qweb_html(
            'sn_wsd_iqc.report_sn_iqc_inspection_request', self.picking.ids)
        self.assertEqual(request_type, 'html')
        self.assertIn(b'Incoming Inspection Request', request_html)
