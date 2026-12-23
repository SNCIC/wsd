# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMesBatchSplitReceipt(TransactionCase):
    """Receipts of split sibling orders must each push their own picking.

    Reproduces the production incident of MO/ZS/2612000030: the original
    order stays draft while split children are reported one by one. Each
    receipt pushes a store move and chains it back on the reported order's
    finished move; the core then backfills that link on every sibling
    finished move it recomputes (``_get_move_finished_values`` group
    fallback), so the next child's receipt would skip its own push
    (``_skip_push``) and leave its goods without a picking.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('stock.group_adv_location')
        cls.warehouse = cls.env['stock.warehouse'].search([], limit=1)
        cls.warehouse.manufacture_steps = 'pbm_sam'
        cls.component = cls.env['product.product'].create({
            'name': 'Split Receipt Component',
            'type': 'consu',
            'is_storable': True,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Split Receipt Product',
            'type': 'consu',
            'is_storable': True,
            'default_code': 'SR-P1',
        })
        cls.bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': cls.product.product_tmpl_id.id,
            'product_qty': 1.0,
            'bom_line_ids': [Command.create({
                'product_id': cls.component.id,
                'product_qty': 1.0,
            })],
        })
        cls.wc = cls.env['mrp.workcenter'].create({
            'name': 'Split Receipt WC',
            'wc_type': 'station',
            'station_code': 'SR-ST',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'Split Receipt Route',
            'code': 'RT-SR',
            'version': '1.0',
            'default_track_mode': 'batch_report',
        })
        cls.node = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'SR-ASM',
            'name': 'Final Assembly',
            'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc.id])],
            'track_mode': 'batch_report',
            'piece_unit_price': 10.0,
        })
        cls.route.action_activate()

    def _stock_component(self, qty):
        self.env['stock.quant']._update_available_quantity(
            self.component, self.warehouse.pbm_loc_id, qty
        )

    def _create_mo(self, qty):
        self._stock_component(qty)
        return self.env['mrp.production'].create({
            'product_id': self.product.id,
            'product_qty': qty,
            'bom_id': self.bom.id,
            'mes_route_id': self.route.id,
            'picking_type_id': self.warehouse.manu_type_id.id,
            # MO confirmation requires a planned start (mes_core)
            'date_start': fields.Datetime.now(),
        })

    def _split(self, mo, amounts):
        """Split the draft original like the shop floor does.

        ``ignore_mo_ids`` keeps the original's finished moves from being
        deleted and rebuilt mid-split (the rebuild would skew the split
        unit factors); the freshly created child still recomputes its own
        finished moves, which is where the core backfills the group's
        destination links.
        """
        res = mo.with_context(
            split_keep_original=True, ignore_mo_ids=mo.ids,
        )._split_productions({mo: amounts})
        # Two splits run as two separate requests in production; flush the
        # name renames so a same-transaction second split does not collide
        # with the pending temporary names.
        self.env.flush_all()
        # The split child does not inherit the planned start (date_start is
        # copy=False in core), and MO confirmation requires one: fill it in
        # like the planner would before the shop floor reports on the child.
        for production in res:
            if not production.date_start:
                production.date_start = fields.Datetime.now()
        return res

    def _report_and_receive(self, mo, qty):
        report = self.env['mes.work.report'].create({
            'mo_id': mo.id,
            'node_id': self.node.id,
            'workcenter_id': self.wc.id,
            'qty_good': qty,
        })
        return report.with_context(mes_auto_receipt=True).action_confirm()

    def test_01_split_child_after_receipt_gets_own_picking(self):
        mo = self._create_mo(30.0)
        # First split: the draft original keeps 20, child -001 takes 10.
        bo1 = self._split(mo, [20.0, 10.0])[1]

        action = self._report_and_receive(bo1, 10.0)
        self.assertTrue(action and action.get('res_model') == 'stock.picking')
        picking1 = self.env['stock.picking'].browse(action['res_id'])
        self.assertAlmostEqual(sum(picking1.move_ids.mapped('product_uom_qty')), 10.0)
        store_move1 = picking1.move_ids

        # Second split of the same draft original, after -001's receipt.
        bo2 = self._split(mo, [10.0, 10.0])[1]

        # The child must not inherit -001's store push link: that move's
        # quantity was frozen at -001's receipt and can never carry this
        # order's goods.
        self.assertFalse(
            bo2.move_finished_ids.mapped('move_dest_ids'),
            'The split child inherited the sibling receipt store push link.',
        )

        action = self._report_and_receive(bo2, 10.0)
        self.assertTrue(action and action.get('res_model') == 'stock.picking')
        picking2 = self.env['stock.picking'].browse(action['res_id'])
        self.assertAlmostEqual(sum(picking2.move_ids.mapped('product_uom_qty')), 10.0)
        self.assertNotEqual(picking2.move_ids, store_move1)
        self.assertAlmostEqual(bo2.qty_produced, 10.0)
        # The -002 push feeds its own finished move, not -001's store move.
        self.assertEqual(
            picking2.move_ids.mapped('move_orig_ids.production_id'),
            bo2,
        )

    def test_02_receipt_strips_preexisting_inherited_link(self):
        """Defense in depth: a link stamped before the fix is dropped at
        receipt time, so the order still gets its own picking."""
        mo = self._create_mo(30.0)
        bo1 = self._split(mo, [20.0, 10.0])[1]
        bo2 = self._split(mo, [10.0, 10.0])[1]

        action = self._report_and_receive(bo1, 10.0)
        picking1 = self.env['stock.picking'].browse(action['res_id'])

        # Simulate a legacy inherited link (as found on the production
        # database): chain bo2's finished move onto -001's store move.
        bo2.move_finished_ids.move_dest_ids = [
            Command.link(picking1.move_ids.id),
        ]

        action = self._report_and_receive(bo2, 10.0)
        self.assertTrue(action and action.get('res_model') == 'stock.picking')
        picking2 = self.env['stock.picking'].browse(action['res_id'])
        self.assertNotEqual(picking2.move_ids, picking1.move_ids)
        self.assertAlmostEqual(sum(picking2.move_ids.mapped('product_uom_qty')), 10.0)
        self.assertAlmostEqual(bo2.qty_produced, 10.0)
