# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPdaBluetoothPrint(TransactionCase):

    def test_cpcl_and_tspl_pda_print_api(self):
        product = self.env['product.product'].create({
            'name': 'Batch Sensor X1',
            'default_code': 'SENS-X1',
            'type': 'consu',
            'is_storable': True,
            'tracking': 'lot',
        })
        lot = self.env['stock.lot'].create({
            'name': 'LOT-BT-20261204-001',
            'product_id': product.id,
            'company_id': self.env.company.id,
        })
        cpcl_tmpl = self.env['mes.label.template'].create({
            'name': 'PDA Bluetooth CPCL Lot Label',
            'code': 'TMPL-CPCL-LOT-TEST',
            'scene': 'lot',
            'engine': 'cpcl',
            'product_id': product.id,
            'zpl_body': '! 0 200 200 240 1\nBARCODE 128 1 1 50 30 30 {{ barcode }}\nTEXT 4 0 30 100 {{ product_code }}\nPRINT',
        })
        res = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=lot.name,
            lot_id=lot.id,
            engine='cpcl',
        )
        self.assertEqual(res['engine'], 'cpcl')
        self.assertIn('LOT-BT-20261204-001', res['raw_command'])
        self.assertIn('SENS-X1', res['raw_command'])
        self.assertTrue(res['log_id'])
        self.assertEqual(cpcl_tmpl.engine, 'cpcl')

        tspl_tmpl = self.env['mes.label.template'].create({
            'name': 'PDA Bluetooth TSPL Lot Label',
            'code': 'TMPL-TSPL-LOT-TEST',
            'scene': 'lot',
            'engine': 'tspl',
            'product_id': product.id,
            'zpl_body': 'SIZE 50 mm,30 mm\nCLS\nBARCODE 30,30,"128",60,1,0,2,2,"{{ barcode }}"\nPRINT 1',
        })
        lot2 = self.env['stock.lot'].create({
            'name': 'LOT-BT-20261204-002',
            'product_id': product.id,
            'company_id': self.env.company.id,
        })
        res2 = self.env['mes.label.template'].action_pda_print_label(
            scene='lot',
            barcode_val=lot2.name,
            lot_id=lot2.id,
            engine='tspl',
        )
        self.assertEqual(res2['engine'], 'tspl')
        self.assertIn('LOT-BT-20261204-002', res2['raw_command'])
        self.assertEqual(tspl_tmpl.engine, 'tspl')
