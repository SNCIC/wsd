# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestFqcDocumentTrigger(TransactionCase):
    """Requirement 10: FQC inspections triggered from business documents.

    Covers:
    - Automatic FQC creation when good output is recorded at a route node
      with "Trigger FQC" enabled (AQL based on MO planned qty);
    - Automatic FQC creation when a box is sealed (per FG QC gate mode);
    - Manual "Create FQC" button on a MES package (full or tail box);
    - "Create FQC" button on a Manufacturing Order;
    - "Create FQC" button on a finished goods inbound stock transfer.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.qms_fg_qc_trigger_mode = 'before_inbound'

        cls.fg_product = cls.env['product.product'].create({
            'name': 'FQC Trigger Energy Meter',
            'type': 'consu',
            'is_storable': True,
            'categ_id': cls.env['product.category'].create({
                'name': 'FQC Trigger Electronics',
            }).id,
        })

        cls.wc_pack = cls.env['mrp.workcenter'].create({
            'name': 'FQC Trigger Packing Line',
            'wc_type': 'station',
            'station_code': 'FQC-PACK-01',
        })
        cls.route = cls.env['mes.route'].create({
            'name': 'FQC Trigger Route',
            'code': 'RT-FQC-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        cls.node_asm = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 10,
            'code': 'ASM',
            'name': 'Final Assembly',
            'node_type': 'start',
            'workcenter_ids': [Command.set([cls.wc_pack.id])],
        })
        cls.node_pack = cls.env['mes.route.node'].create({
            'route_id': cls.route.id,
            'sequence': 20,
            'code': 'PACK',
            'name': 'Final Packing',
            'node_type': 'pack',
            'workcenter_ids': [Command.set([cls.wc_pack.id])],
        })
        cls.env['mes.route.edge'].create({
            'route_id': cls.route.id,
            'from_node_id': cls.node_asm.id,
            'to_node_id': cls.node_pack.id,
            'condition_type': 'pass',
        })
        cls.route.action_activate()

        cls.mo = cls.env['mrp.production'].create({
            'product_id': cls.fg_product.id,
            'product_qty': 10.0,
            'mes_route_id': cls.route.id,
        })

    def _make_sealed_box(self, prefix, capacity=1):
        """Generate FG units and pack/seal one box, returning it."""
        units = self.mo.action_generate_mes_units(
            unit_type='fg', prefix=prefix, qty=capacity,
        )
        box = self.env['mes.package'].create({
            'product_id': self.fg_product.id,
            'mo_id': self.mo.id,
            'capacity': capacity,
        })
        for idx, unit in enumerate(units, start=1):
            box.action_bind_unit(unit, external_sn=f'NP-{prefix}-{idx:04d}')
        self.assertEqual(box.state, 'sealed')
        return box

    def _active_fqc(self, box):
        return box.inspection_ids.filtered(
            lambda i: i.stage == 'fqc' and i.state != 'cancelled'
        )

    def _node_fqcs(self, mo, node, include_cancelled=True):
        """FQC inspections triggered for the given MO at the given route node."""
        domain = [
            ('stage', '=', 'fqc'),
            ('mo_id', '=', mo.id),
            ('node_id', '=', node.id),
        ]
        if not include_cancelled:
            domain.append(('state', '!=', 'cancelled'))
        return self.env['qms.inspection'].search(domain)

    def _make_trigger_route(self, trigger=True):
        """Active route whose start node enables (or not) the FQC trigger."""
        route = self.env['mes.route'].create({
            'name': 'FQC Node Trigger Route',
            'code': 'RT-FQC-NODE-01',
            'version': '1.0',
            'default_track_mode': 'sn_pass',
        })
        node = self.env['mes.route.node'].create({
            'route_id': route.id,
            'sequence': 10,
            'code': 'ASM2',
            'name': 'Final Assembly 2',
            'node_type': 'start',
            'trigger_fqc': trigger,
            'workcenter_ids': [Command.set([self.wc_pack.id])],
        })
        route.action_activate()
        mo = self.env['mrp.production'].create({
            'product_id': self.fg_product.id,
            'product_qty': 10.0,
            'mes_route_id': route.id,
        })
        mo.action_confirm()
        return mo, node

    # ------------------------------------------------------------------
    # Route node "Trigger FQC" automatic trigger
    # ------------------------------------------------------------------
    def test_10_node_trigger_creates_fqc_on_good_output(self):
        """A node with trigger_fqc auto-creates one FQC per MO+node (AQL on MO
        planned qty) on the first good output, without duplicates."""
        mo, node = self._make_trigger_route(trigger=True)
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NODE', qty=2)

        units[0].action_pass(node, self.wc_pack, result='pass')
        fqcs = self._node_fqcs(mo, node)
        self.assertEqual(len(fqcs), 1)
        fqc = fqcs[0]
        self.assertEqual(fqc.state, 'draft')
        self.assertEqual(fqc.product_id, self.fg_product)
        self.assertEqual(fqc.workcenter_id, self.wc_pack)
        self.assertEqual(fqc.total_qty, 10)  # AQL based on MO planned qty
        self.assertFalse(fqc.package_ids)

        # A second good output at the same node does not duplicate the FQC
        units[1].action_pass(node, self.wc_pack, result='pass')
        self.assertEqual(len(self._node_fqcs(mo, node)), 1)

        # Cancelling it -> the next good output creates a fresh FQC
        # (Odoo 19: qms.inspection cancelled state is 'cancelled')
        fqc.action_cancel()
        self.assertEqual(fqc.state, 'cancelled')
        more = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NODE2', qty=1)
        more[0].action_pass(node, self.wc_pack, result='pass')
        active = self._node_fqcs(mo, node, include_cancelled=False)
        self.assertEqual(len(active), 1)
        self.assertEqual(active.state, 'draft')

    def test_11_node_without_trigger_creates_no_fqc(self):
        """Nodes without trigger_fqc never auto-create FQC inspections."""
        mo, node = self._make_trigger_route(trigger=False)
        self.assertFalse(node.trigger_fqc)
        units = mo.action_generate_mes_units(unit_type='fg', prefix='FG-NOTRIG', qty=1)
        units[0].action_pass(node, self.wc_pack, result='pass')
        self.assertFalse(self._node_fqcs(mo, node))

    # ------------------------------------------------------------------
    # Seal (action_seal) automatic trigger
    # ------------------------------------------------------------------
    def test_01_seal_auto_creates_fqc_by_gate_mode(self):
        """Sealing auto-creates FQC in inbound gate modes only."""
        box = self._make_sealed_box('FG-AUTO')
        self.assertEqual(box.qc_state, 'pending_fqc')

        fqcs = box.inspection_ids.filtered(lambda i: i.stage == 'fqc')
        self.assertEqual(len(fqcs), 1)
        fqc = fqcs[0]
        self.assertEqual(fqc.state, 'draft')
        self.assertEqual(fqc.product_id, self.fg_product)
        self.assertEqual(fqc.mo_id, self.mo)
        self.assertEqual(fqc.company_id, self.company)
        self.assertEqual(fqc.total_qty, 1)
        self.assertEqual(fqc.package_ids, box)

        # before_shipment (OQC gate): no auto FQC on seal
        self.company.qms_fg_qc_trigger_mode = 'before_shipment'
        box_oqc = self._make_sealed_box('FG-OQCONLY')
        self.assertEqual(box_oqc.qc_state, 'pending_oqc')
        self.assertFalse(box_oqc.inspection_ids.filtered(lambda i: i.stage == 'fqc'))

        # none (exempt): no auto FQC on seal
        self.company.qms_fg_qc_trigger_mode = 'none'
        box_exempt = self._make_sealed_box('FG-EXEMPT')
        self.assertEqual(box_exempt.qc_state, 'not_required')
        self.assertFalse(box_exempt.inspection_ids.filtered(lambda i: i.stage == 'fqc'))

    def test_02_seal_auto_does_not_duplicate_or_recreate_after_cancel(self):
        """Resealing does not duplicate an active FQC, but recreates one after cancellation."""
        box = self._make_sealed_box('FG-DUP')
        self.assertEqual(len(self._active_fqc(box)), 1)

        # Reopen + reseal while a draft FQC exists -> no duplicate
        box.action_reopen(reason='FQC trigger test')
        box.action_seal()
        self.assertEqual(len(self._active_fqc(box)), 1)

        # Cancel the FQC -> next seal creates a fresh inspection
        self._active_fqc(box).action_cancel()
        box.action_reopen(reason='FQC trigger test 2')
        box.action_seal()
        active = self._active_fqc(box)
        self.assertEqual(len(active), 1)
        self.assertEqual(active.state, 'draft')
        self.assertEqual(active.package_ids, box)

    # ------------------------------------------------------------------
    # MES package "Create FQC" button (full or tail box)
    # ------------------------------------------------------------------
    def test_03_package_button_requires_bound_units(self):
        """The package button refuses empty boxes; open tail boxes are allowed."""
        box = self.env['mes.package'].create({
            'product_id': self.fg_product.id,
            'mo_id': self.mo.id,
            'capacity': 5,
        })
        self.assertEqual(box.state, 'open')
        with self.assertRaises(UserError):
            box.action_create_fqc_inspection()
        self.assertFalse(box.inspection_ids)

        # A partially filled (tail) box can be inspected before sealing
        unit = self.mo.action_generate_mes_units(unit_type='fg', prefix='FG-TAIL', qty=1)
        box.action_bind_unit(unit)
        action = box.action_create_fqc_inspection()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        insp = self.env['qms.inspection'].browse(action['res_id'])
        self.assertEqual(insp.stage, 'fqc')
        self.assertEqual(insp.package_ids, box)
        self.assertEqual(insp.total_qty, 1)
        self.assertEqual(box.state, 'open')

    def test_04_package_button_creates_and_opens_inspection(self):
        """The package button creates an FQC and returns a form action."""
        # Seal under 'none' so no auto FQC exists, then use the button
        self.company.qms_fg_qc_trigger_mode = 'none'
        box = self._make_sealed_box('FG-MANUAL')

        action = box.action_create_fqc_inspection()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'qms.inspection')
        self.assertEqual(action['view_mode'], 'form')

        insp = self.env['qms.inspection'].browse(action['res_id'])
        self.assertEqual(insp.stage, 'fqc')
        self.assertEqual(insp.product_id, self.fg_product)
        self.assertEqual(insp.mo_id, self.mo)
        self.assertEqual(insp.company_id, self.company)
        self.assertEqual(insp.total_qty, 1)
        self.assertEqual(insp.package_ids, box)
        self.assertEqual(insp.state, 'draft')

    # ------------------------------------------------------------------
    # Manufacturing Order "Create FQC" button
    # ------------------------------------------------------------------
    def test_05_mo_button_blocks_draft_mo(self):
        """FQC cannot be triggered from a draft or cancelled MO."""
        self.assertEqual(self.mo.state, 'draft')
        with self.assertRaises(UserError):
            self.mo.action_create_fqc_inspection()

    def test_06_mo_button_uses_mo_planned_qty(self):
        """The MO button creates an AQL sampling FQC based on the MO planned qty."""
        self.mo.action_confirm()
        self.assertNotIn(self.mo.state, ('draft', 'cancel'))

        action = self.mo.action_create_fqc_inspection()
        self.assertEqual(action['type'], 'ir.actions.act_window')
        insp = self.env['qms.inspection'].browse(action['res_id'])
        self.assertEqual(insp.stage, 'fqc')
        self.assertEqual(insp.mo_id, self.mo)
        self.assertEqual(insp.product_id, self.fg_product)
        self.assertEqual(insp.company_id, self.company)
        self.assertFalse(insp.package_ids)
        self.assertEqual(insp.total_qty, 10)
        self.assertEqual(insp.state, 'draft')

    def test_07_mo_button_independent_of_packages(self):
        """The MO button samples on the MO planned qty and does not link boxes
        (per-box FQC is handled by the package button / seal gate)."""
        self.mo.action_confirm()
        box1 = self._make_sealed_box('FG-MOBOX1')
        box2 = self._make_sealed_box('FG-MOBOX2')

        action = self.mo.action_create_fqc_inspection()
        insp = self.env['qms.inspection'].browse(action['res_id'])
        self.assertEqual(insp.stage, 'fqc')
        self.assertEqual(insp.mo_id, self.mo)
        self.assertEqual(insp.product_id, self.fg_product)
        self.assertFalse(insp.package_ids)
        self.assertEqual(insp.total_qty, 10)  # MO planned qty, not package qty

    # ------------------------------------------------------------------
    # Finished goods inbound transfer "Create FQC" button
    # ------------------------------------------------------------------
    def _make_fg_inbound_picking(self, boxes=()):
        """Create a finished goods inbound (internal) transfer carrying boxes."""
        warehouse = self.env['stock.warehouse'].search(
            [('company_id', '=', self.company.id)], limit=1)
        fg_loc = self.env['stock.location'].create({
            'name': 'FQC Trigger FG Store',
            'usage': 'internal',
            'location_id': warehouse.view_location_id.id,
        })
        return self.env['stock.picking'].create({
            'picking_type_id': warehouse.int_type_id.id,
            'location_id': warehouse.lot_stock_id.id,
            'location_dest_id': fg_loc.id,
            'mes_package_ids': [Command.set(boxes.ids if boxes else [])],
        })

    def test_08_picking_button_creates_inspection(self):
        """The transfer button creates an FQC over its sealed pending packages."""
        box1 = self._make_sealed_box('FG-PICK1')
        box2 = self._make_sealed_box('FG-PICK2')

        picking = self._make_fg_inbound_picking(box1 | box2)
        self.assertEqual(picking.picking_type_code, 'internal')

        insp = picking.action_create_fqc_inspection()
        self.assertEqual(insp.stage, 'fqc')
        self.assertEqual(insp.picking_id, picking)
        self.assertEqual(insp.product_id, self.fg_product)
        self.assertEqual(insp.mo_id, self.mo)
        self.assertEqual(insp.company_id, self.company)
        self.assertEqual(insp.package_ids, box1 | box2)
        self.assertEqual(insp.total_qty, 2)
        self.assertIn(insp, picking.qms_inspection_ids)

        # Passing the FQC clears the inbound gate for the packages
        insp.action_submit_result()
        self.assertEqual(insp.result, 'pass')
        self.assertTrue(box1.fqc_passed and box2.fqc_passed)
        self.assertTrue(box1.action_check_inbound_allowed())
        self.assertTrue(box2.action_check_inbound_allowed())

    def test_09_picking_button_requires_pending_packages(self):
        """The transfer button refuses transfers without sealed FQC-pending packages."""
        empty_picking = self._make_fg_inbound_picking()
        with self.assertRaises(UserError):
            empty_picking.action_create_fqc_inspection()

        # Once FQC is passed, the package no longer qualifies
        box = self._make_sealed_box('FG-PICKDONE')
        picking = self._make_fg_inbound_picking(box)
        insp = picking.action_create_fqc_inspection()
        insp.action_submit_result()
        self.assertEqual(insp.result, 'pass')
        with self.assertRaises(UserError):
            picking.action_create_fqc_inspection()
