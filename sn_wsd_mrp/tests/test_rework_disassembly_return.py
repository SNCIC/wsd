from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestReworkDisassemblyReturn(TransactionCase):
    """Rework MO component clearing and post-completion disassembly return.

    覆盖核心业务：
    1. 草稿制造订单切类型为返工 → 清空原 BOM 组件行，手工新增 B1/B2 后续改数不重展 BOM；
    2. 确认后订单类型只读（服务端拦截修改）；
    3. 返工单完工后通过「拆卸退料」退回原装在成品上的 C1（不限本单已发料），
       生成生产→仓库退料单，跟踪料支持手填或留空验证时自动新发 SN，入库并双向关联。
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1
        )
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'Rework WS', 'code': 'RWWS',
        })
        if cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.workshop.component_location_id = cls.env['stock.location'].create({
                'name': 'RW-WS-COMP',
                'usage': 'internal',
                'location_id': cls.wh.pbm_loc_id.id,
            }).id
        if cls.wh.manufacture_steps == 'pbm_sam' and cls.wh.sam_loc_id:
            cls.workshop.finished_product_location_id = cls.env['stock.location'].create({
                'name': 'RW-WS-FP',
                'usage': 'internal',
                'location_id': cls.wh.sam_loc_id.id,
            }).id

        Product = cls.env['product.product']
        cls.prod_a = Product.create({
            'name': 'Product A', 'default_code': 'RW-PROD-A',
            'is_storable': True, 'tracking': 'none',
        })
        cls.comp_b1 = Product.create({
            'name': 'Component B1', 'default_code': 'RW-COMP-B1',
            'is_storable': True, 'tracking': 'none',
        })
        cls.comp_b2 = Product.create({
            'name': 'Component B2', 'default_code': 'RW-COMP-B2',
            'is_storable': True, 'tracking': 'none',
        })
        cls.comp_c1 = Product.create({
            'name': 'Original C1 Untracked', 'default_code': 'RW-COMP-C1',
            'is_storable': True, 'tracking': 'none',
        })
        cls.comp_c1_lot = Product.create({
            'name': 'Original C1 Lot', 'default_code': 'RW-COMP-C1L',
            'is_storable': True, 'tracking': 'lot',
        })
        cls.comp_c1_serial = Product.create({
            'name': 'Original C1 Serial', 'default_code': 'RW-COMP-C1S',
            'is_storable': True, 'tracking': 'serial',
        })
        cls.comp_orig2 = Product.create({
            'name': 'Original C2', 'default_code': 'RW-COMP-C2',
            'is_storable': True, 'tracking': 'none',
        })
        cls.bom_a = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.prod_a.product_tmpl_id.id,
            'product_qty': 1.0,
            'type': 'normal',
            'consumption': 'flexible',
            'x_workshop_id': cls.workshop.id,
            'bom_line_ids': [
                Command.create({'product_id': cls.comp_c1.id, 'product_qty': 1.0}),
                Command.create({'product_id': cls.comp_orig2.id, 'product_qty': 2.0}),
            ],
        })

    def _create_mo(self, order_type='production', qty=2.0):
        return self.env['mrp.production'].create({
            'product_id': self.prod_a.id,
            'bom_id': self.bom_a.id,
            'product_qty': qty,
            'x_order_type': order_type,
        })

    def _finish_mo(self, mo):
        mo.action_confirm()
        mo.qty_producing = mo.product_qty
        for move in mo.move_raw_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
            move.quantity = move.product_uom_qty
            move.picked = True
        mo.button_mark_done()
        self.assertEqual(mo.state, 'done')
        return mo

    def _qty_at(self, product, location, lot=None):
        domain = [
            ('product_id', '=', product.id),
            ('location_id', '=', location.id),
        ]
        if lot:
            domain.append(('lot_id', '=', lot.id))
        quants = self.env['stock.quant'].search(domain)
        return sum(quants.mapped('quantity'))

    # ------------------------------------------------------------------
    # 1. 订单类型切换清空组件 & 非草稿只读约束
    # ------------------------------------------------------------------

    def test_switch_to_rework_clears_components_via_form(self):
        """UI 表单：选产品带出 BOM 后切返工清空组件；手工加 B1/B2 后改数不重展 BOM。"""
        with Form(self.env['mrp.production']) as f:
            f.product_id = self.prod_a
            f.bom_id = self.bom_a
            f.product_qty = 2.0
            self.assertEqual(
                {rec['product_id'] for rec in f.move_raw_ids._records},
                {self.comp_c1.id, self.comp_orig2.id},
            )
            f.x_order_type = 'rework'
            self.assertEqual(len(f.move_raw_ids), 0)

            with f.move_raw_ids.new() as line:
                line.product_id = self.comp_b1
                line.product_uom_qty = 2.0
            with f.move_raw_ids.new() as line:
                line.product_id = self.comp_b2
                line.product_uom_qty = 4.0

            # 修改数量不应把原 BOM 组件 C1/C2 重新塞回来
            f.product_qty = 5.0
            self.assertEqual(
                {rec['product_id'] for rec in f.move_raw_ids._records},
                {self.comp_b1.id, self.comp_b2.id},
            )
        mo = f.save()
        self.assertEqual(mo.x_order_type, 'rework')
        self.assertEqual(
            set(mo.move_raw_ids.mapped('product_id').ids),
            {self.comp_b1.id, self.comp_b2.id},
        )

    def test_switch_to_rework_clears_components_via_write(self):
        """后端 write 切返工：连同 BOM 行和已有手工行全部清空。"""
        mo = self._create_mo(order_type='production', qty=2.0)
        self.assertEqual(len(mo.move_raw_ids), 2)
        mo.write({
            'move_raw_ids': [Command.create({
                'product_id': self.comp_b1.id,
                'product_uom': self.comp_b1.uom_id.id,
                'product_uom_qty': 1.0,
                'location_id': mo.location_src_id.id,
                'location_dest_id': mo.production_location_id.id,
                'company_id': mo.company_id.id,
            })],
        })
        self.assertEqual(len(mo.move_raw_ids), 3)

        mo.write({'x_order_type': 'rework'})
        self.assertFalse(mo.move_raw_ids)

    def test_create_rework_order_starts_with_empty_components(self):
        """直接创建返工单（即使带 BOM）也不展开原 BOM 组件。"""
        mo = self._create_mo(order_type='rework', qty=3.0)
        self.assertFalse(mo.move_raw_ids)

    def test_switch_back_to_production_restores_bom(self):
        """草稿返工单切回常规生产时重新展开 BOM。"""
        mo = self._create_mo(order_type='rework', qty=2.0)
        self.assertFalse(mo.move_raw_ids)
        mo.write({'x_order_type': 'production'})
        self.assertEqual(
            set(mo.move_raw_ids.mapped('product_id').ids),
            {self.comp_c1.id, self.comp_orig2.id},
        )

    def test_order_type_locked_after_confirm(self):
        """确认后（非草稿态）不允许修改订单类型。"""
        mo = self._create_mo(order_type='production', qty=1.0)
        mo.action_confirm()
        with self.assertRaises(UserError):
            mo.write({'x_order_type': 'rework'})

        rework_mo = self._create_mo(order_type='rework', qty=1.0)
        rework_mo.action_confirm()
        with self.assertRaises(UserError):
            rework_mo.write({'x_order_type': 'production'})

    # ------------------------------------------------------------------
    # 2. 返工完工后拆卸退料
    # ------------------------------------------------------------------

    def test_disassembly_return_gate_rejects_non_rework_and_undone(self):
        """常规生产单即使完工、返工单未完工，均禁止打开或确认拆卸退料。"""
        regular_done = self._finish_mo(self._create_mo(order_type='production'))
        with self.assertRaises(UserError):
            regular_done.action_open_disassembly_return_wizard()

        rework_draft = self._create_mo(order_type='rework')
        with self.assertRaises(UserError):
            rework_draft.action_open_disassembly_return_wizard()

        rework_confirmed = self._create_mo(order_type='rework')
        rework_confirmed.action_confirm()
        with self.assertRaises(UserError):
            rework_confirmed.action_open_disassembly_return_wizard()

        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': rework_confirmed.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1.id,
                'quantity': 1.0,
            })],
        })
        with self.assertRaises(UserError):
            wiz.action_confirm()

    def test_rework_issue_b1_b2_and_disassembly_return_untracked_c1(self):
        """核心场景：订单 A 返工发 B1/B2，完工后拆卸退回原装未发过的 C1。"""
        mo = self._create_mo(order_type='production', qty=2.0)
        mo.write({'x_order_type': 'rework'})
        self.assertFalse(mo.move_raw_ids)
        mo.write({
            'move_raw_ids': [
                Command.create({
                    'product_id': self.comp_b1.id,
                    'product_uom': self.comp_b1.uom_id.id,
                    'product_uom_qty': 2.0,
                    'location_id': mo.location_src_id.id,
                    'location_dest_id': mo.production_location_id.id,
                    'company_id': mo.company_id.id,
                }),
                Command.create({
                    'product_id': self.comp_b2.id,
                    'product_uom': self.comp_b2.uom_id.id,
                    'product_uom_qty': 2.0,
                    'location_id': mo.location_src_id.id,
                    'location_dest_id': mo.production_location_id.id,
                    'company_id': mo.company_id.id,
                }),
            ],
        })
        self._finish_mo(mo)

        before_qty = self._qty_at(self.comp_c1, self.wh.lot_stock_id)
        action = mo.action_open_disassembly_return_wizard()
        self.assertEqual(
            action['res_model'], 'sn.wsd.rework.disassembly.return.wizard'
        )
        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].with_context(
            action['context']
        ).create({
            'line_ids': [Command.create({
                'product_id': self.comp_c1.id,
                'quantity': 2.0,
            })],
        })
        self.assertEqual(wiz.location_dest_id, self.wh.lot_stock_id)
        ret_action = wiz.action_confirm()

        picking = self.env['stock.picking'].browse(ret_action['res_id'])
        self.assertEqual(picking.x_disassembly_production_id, mo)
        self.assertEqual(picking.location_id.usage, 'production')
        self.assertEqual(picking.location_dest_id, self.wh.lot_stock_id)
        self.assertEqual(
            picking.picking_type_id, self.wh.picking_type_disassembly_return_id
        )
        self.assertEqual(picking.state, 'assigned')
        self.assertEqual(mo.x_disassembly_return_count, 1)

        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(
            self._qty_at(self.comp_c1, self.wh.lot_stock_id),
            before_qty + 2.0,
        )

        # 双向智能按钮跳转
        view_returns = mo.action_view_disassembly_returns()
        self.assertEqual(view_returns['res_id'], picking.id)
        back_mo = picking.action_open_disassembly_production()
        self.assertEqual(back_mo['res_id'], mo.id)

    def test_disassembly_return_lot_tracked_existing_new_and_auto_mint(self):
        """批次跟踪料 C1：支持已有批次、新批次、留空验证自动发码、单据手工补填不覆盖。"""
        mo = self._finish_mo(self._create_mo(order_type='rework', qty=1.0))
        existing_lot = self.env['stock.lot'].create({
            'name': 'RW-EXIST-LOT-001',
            'product_id': self.comp_c1_lot.id,
            'company_id': self.company.id,
        })

        # 1) 弹窗指定已有批次 + 弹窗指定新批次 + 弹窗留空自动发码
        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [
                Command.create({
                    'product_id': self.comp_c1_lot.id,
                    'quantity': 3.0,
                    'lot_name': existing_lot.name,
                }),
                Command.create({
                    'product_id': self.comp_c1_lot.id,
                    'quantity': 4.0,
                    'lot_name': 'RW-NEW-LOT-002',
                }),
                Command.create({
                    'product_id': self.comp_c1_lot.id,
                    'quantity': 5.0,
                }),
            ],
        })
        ret = wiz.action_confirm()
        picking = self.env['stock.picking'].browse(ret['res_id'])
        # 留空行在验证前不提前建 lot
        self.assertEqual(len(picking.move_line_ids), 2)

        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(
            self._qty_at(self.comp_c1_lot, self.wh.lot_stock_id, existing_lot),
            3.0,
        )
        new_lot = self.env['stock.lot'].search([
            ('name', '=', 'RW-NEW-LOT-002'),
            ('product_id', '=', self.comp_c1_lot.id),
            '|', ('company_id', '=', False),
            ('company_id', '=', self.company.id),
        ])
        self.assertEqual(len(new_lot), 1)
        self.assertEqual(
            self._qty_at(self.comp_c1_lot, self.wh.lot_stock_id, new_lot),
            4.0,
        )
        minted_lots = (
            picking.move_ids.move_line_ids.mapped('lot_id')
            - existing_lot - new_lot
        )
        self.assertEqual(len(minted_lots), 1)
        self.assertEqual(
            self._qty_at(self.comp_c1_lot, self.wh.lot_stock_id, minted_lots),
            5.0,
        )

        # 2) 留空建单后，验证前仓库手工在单据上补填批次 → 验证保留手工批次，不覆盖
        wiz2 = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1_lot.id,
                'quantity': 2.0,
            })],
        })
        picking2 = self.env['stock.picking'].browse(
            wiz2.action_confirm()['res_id']
        )
        move2 = picking2.move_ids
        self.env['stock.move.line'].create({
            'move_id': move2.id,
            'picking_id': picking2.id,
            'product_id': self.comp_c1_lot.id,
            'product_uom_id': self.comp_c1_lot.uom_id.id,
            'quantity': 2.0,
            'lot_name': 'RW-MANUAL-WH-003',
            'location_id': move2.location_id.id,
            'location_dest_id': move2.location_dest_id.id,
            'company_id': self.company.id,
            'picked': True,
        })
        picking2.button_validate()
        self.assertEqual(
            picking2.move_ids.move_line_ids.mapped('lot_id.name'),
            ['RW-MANUAL-WH-003'],
        )
        self.assertEqual(mo.x_disassembly_return_count, 2)

    def test_disassembly_return_serial_tracked_single_and_multi_auto_mint(self):
        """序列号跟踪料 C1：单台手填 SN、多台留空逐台自动发 SN、非法填法拦截。"""
        mo = self._finish_mo(self._create_mo(order_type='rework', qty=1.0))

        # 数量 != 1 时指定单序列号应拦截
        bad_wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1_serial.id,
                'quantity': 2.0,
                'lot_name': 'RW-SN-SINGLE',
            })],
        })
        with self.assertRaises(ValidationError):
            bad_wiz.action_confirm()

        # 非整数数量应拦截
        frac_wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1_serial.id,
                'quantity': 1.5,
            })],
        })
        with self.assertRaises(ValidationError):
            frac_wiz.action_confirm()

        # 1 台手填 SN + 3 台留空逐台自动新发 SN
        wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [
                Command.create({
                    'product_id': self.comp_c1_serial.id,
                    'quantity': 1.0,
                    'lot_name': 'RW-SN-HAND-001',
                }),
                Command.create({
                    'product_id': self.comp_c1_serial.id,
                    'quantity': 3.0,
                }),
            ],
        })
        picking = self.env['stock.picking'].browse(
            wiz.action_confirm()['res_id']
        )
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        lots = picking.move_ids.move_line_ids.mapped('lot_id')
        self.assertEqual(len(lots), 4)
        self.assertIn('RW-SN-HAND-001', lots.mapped('name'))
        self.assertEqual(
            self._qty_at(self.comp_c1_serial, self.wh.lot_stock_id), 4.0
        )

    def test_disassembly_return_validation_errors(self):
        """空明细行、数量 <= 0、非内部库位均拦截。"""
        mo = self._finish_mo(self._create_mo(order_type='rework', qty=1.0))

        # 空明细行
        empty_wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
        })
        with self.assertRaises(ValidationError):
            empty_wiz.action_confirm()

        # 数量 <= 0
        zero_wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': self.wh.lot_stock_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1.id,
                'quantity': 0.0,
            })],
        })
        with self.assertRaises(ValidationError):
            zero_wiz.action_confirm()

        # 非内部库位
        bad_loc_wiz = self.env['sn.wsd.rework.disassembly.return.wizard'].create({
            'production_id': mo.id,
            'location_dest_id': mo.production_location_id.id,
            'line_ids': [Command.create({
                'product_id': self.comp_c1.id,
                'quantity': 1.0,
            })],
        })
        with self.assertRaises(ValidationError):
            bad_loc_wiz.action_confirm()
