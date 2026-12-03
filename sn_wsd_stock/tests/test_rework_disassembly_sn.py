from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestReworkDisassemblyMaterialSn(TransactionCase):
    """sn_wsd_stock integration for rework disassembly returns:
    5-segment material SN minting, operation kind classification and label print."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1
        )
        cls.seq = cls.env['ir.sequence'].search(
            [('code', '=', 'sn.wsd.material.serial')], limit=1
        )
        cls.company_code = (cls.company.partner_id.ref or '').strip()
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'RW Stock WS', 'code': 'RWSTK',
        })
        if cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.workshop.component_location_id = cls.env['stock.location'].create({
                'name': 'RWSTK-COMP',
                'usage': 'internal',
                'location_id': cls.wh.pbm_loc_id.id,
            }).id
        if cls.wh.manufacture_steps == 'pbm_sam' and cls.wh.sam_loc_id:
            cls.workshop.finished_product_location_id = cls.env['stock.location'].create({
                'name': 'RWSTK-FP',
                'usage': 'internal',
                'location_id': cls.wh.sam_loc_id.id,
            }).id

        Product = cls.env['product.product']
        cls.finished = Product.create({
            'name': 'RW Meter A', 'default_code': 'RW-MTR-A',
            'is_storable': True, 'tracking': 'none',
        })
        cls.c1_lot = Product.create({
            'name': 'Disassembled PCB C1', 'default_code': 'PCB-RW-C1',
            'is_storable': True, 'tracking': 'lot',
        })
        cls.c1_no_code = Product.create({
            'name': 'No Code Component', 'default_code': False,
            'is_storable': True, 'tracking': 'lot',
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.finished.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'normal',
            'consumption': 'flexible',
            'x_workshop_id': cls.workshop.id,
        })

    def _done_rework_mo(self):
        mo = self.env['mrp.production'].create({
            'product_id': self.finished.id,
            'bom_id': self.bom.id,
            'product_qty': 1.0,
            'x_order_type': 'rework',
        })
        mo.action_confirm()
        mo.qty_producing = mo.product_qty
        mo.button_mark_done()
        self.assertEqual(mo.state, 'done')
        return mo

    def test_disassembly_return_mints_5_segment_material_sn_and_classifies_move(self):
        """验证留空批次的拆卸退料单：新发标准 5 段物料 SN + 操作分类 + 可打标签。"""
        mo = self._done_rework_mo()
        self.seq.write({'number_next_actual': 777})
        expected_seq = self.seq.get_next_char(777)

        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.c1_lot.id,
                'quantity': 6.0,
            })],
        })
        picking = self.env['stock.picking'].browse(
            wiz.action_confirm()['res_id']
        )
        picking.button_validate()
        self.assertEqual(picking.state, 'done')

        expected_name = '$'.join([
            'PCB-RW-C1', self.company_code, picking.name, '6', expected_seq,
        ])
        lot = picking.move_ids.move_line_ids.lot_id
        self.assertEqual(len(lot), 1)
        self.assertEqual(lot.name, expected_name)
        self.assertEqual(lot.arrival_batch_no, picking.name)
        self.assertEqual(lot.supplier_batch_no, picking.name)
        self.assertEqual(lot.material_sn_base, expected_name)
        self.assertEqual(lot.initial_quantity, 6.0)
        self.assertEqual(lot.source_picking_id, picking)

        self.assertEqual(
            picking.move_ids.sn_operation_kind, 'mes_disassembly_return'
        )
        self.assertTrue(picking.can_print_material_labels)
        report_action = picking.action_open_material_label_wizard()
        self.assertEqual(report_action.get('type'), 'ir.actions.report')

    def test_disassembly_return_missing_internal_reference_raises(self):
        """跟踪料缺少内部参考（料号）时，自动新发物料 SN 应拦截报错。"""
        mo = self._done_rework_mo()
        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.c1_no_code.id,
                'quantity': 1.0,
            })],
        })
        picking = self.env['stock.picking'].browse(
            wiz.action_confirm()['res_id']
        )
        with self.assertRaises(ValidationError):
            picking.button_validate()
