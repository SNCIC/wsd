from odoo import fields
from odoo.tests import TransactionCase

from .pick_gate import give_pick


class MesOrderCommon(TransactionCase):
    """Shared fixtures and helpers for sn_wsd_mrp tests (no test_* methods)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.uom_unit = cls.env.ref('uom.product_uom_unit')
        cls.wh = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-T', 'code': 'WST'})
        cls.line = cls.env['sn.mrp.production.line'].create({
            'name': 'LA', 'code': 'LA', 'workshop_id': cls.workshop.id,
        })
        # BOM 车间独立于产线车间：多步仓库下 MO 源库位跟随 BOM 车间线边库，
        # 同车间会让 MES 领料"源=目的地"。
        cls.bom_workshop = cls.env['sn.mrp.workshop'].create({
            'name': 'WS-BOM', 'code': 'WSB'})
        if cls.wh and cls.wh.manufacture_steps != 'mrp_one_step' and cls.wh.pbm_loc_id:
            cls.bom_workshop.component_location_id = cls.env['stock.location'].create({
                'name': 'BOM-WS-COMP', 'usage': 'internal',
                'location_id': cls.wh.pbm_loc_id.id,
            }).id
        if cls.wh and cls.wh.manufacture_steps == 'pbm_sam' and cls.wh.sam_loc_id:
            cls.bom_workshop.finished_product_location_id = cls.env['stock.location'].create({
                'name': 'BOM-WS-FP', 'usage': 'internal',
                'location_id': cls.wh.sam_loc_id.id,
            }).id

        Operation = cls.env['sn.wsd.operation']
        cls.op_in = Operation.create({'name': 'OP-IN', 'code': 'IN1'})
        cls.op_out = Operation.create({'name': 'OP-OUT', 'code': 'OUT1'})
        cls.route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT', 'code': 'RT', 'x_workshop_id': cls.workshop.id,
        })
        cls.route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_in.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_out.id, 'sequence': 20}),
            ],
            'x_daily_input_operation_id': cls.op_in.id,
            'x_daily_output_operation_id': cls.op_out.id,
            'x_workorder_input_operation_id': cls.op_in.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.route.id, 'x_drawing_no': 'DWG-MES-TEST',
        })
        route_ops = cls.route.route_operation_ids.sorted('sequence')
        route_ops[0].x_allow_entry = True
        route_ops[1].x_allow_exit = True
        route_ops[1].blocked_by_route_operation_ids = [(6, 0, route_ops[0].ids)]

        cls.reel_category = cls.env['product.category'].create({
            'name': 'REEL-TEST', 'x_is_reel_material': True,
        })
        cls.defect_code = cls.env['sn.wsd.quality.defect.code'].search(
            [('company_id', 'in', [cls.company.id, False])], limit=1)
        if not cls.defect_code:
            cls.defect_code = cls.env['sn.wsd.quality.defect.code'].create({
                'name': 'Test NG', 'code': 'TNG',
                'category': 'other', 'severity': 'minor',
            })
        cls.scrap_reason = cls.env['sn.wsd.scrap.reason'].search(
            [('company_id', 'in', [cls.company.id, False])], limit=1)
        if not cls.scrap_reason:
            cls.scrap_reason = cls.env['sn.wsd.scrap.reason'].create({
                'name': 'Test Scrap', 'code': 'TSCR'})

    # ------------------------------------------------------------------
    # common builders
    # ------------------------------------------------------------------

    def _make_product(self, name='P-MES', drawing='DWG-MES-TEST',
                      board_side='single', **extra):
        vals = {
            'name': name, 'uom_id': self.uom_unit.id,
            'default_code': drawing, 'x_board_side': board_side,
        }
        vals.update(extra)
        return self.env['product.product'].create(vals)

    def _make_component(self, name='COMP', tracking='none', **extra):
        vals = {
            'name': name, 'uom_id': self.uom_unit.id,
            'is_storable': True, 'tracking': tracking,
        }
        vals.update(extra)
        return self.env['product.product'].create(vals)

    def _make_mo(self, qty=10000, product=None, bom=None, drawing='DWG-MES-TEST'):
        product = product or self._make_product(drawing=drawing)
        vals = {
            'product_id': product.id, 'product_qty': qty,
            'company_id': self.company.id,
        }
        if bom:
            vals['bom_id'] = bom.id
        return self.env['mrp.production'].create(vals)

    def _make_bom_mo(self, qty=10, component=None, bom_qty=1.0, comp_qty=2.0,
                     drawing='DWG-MES-TEST', bom_workshop=None, bom_lines=None):
        """MO backed by a BOM (default: 1 component line, 2 per finished unit)."""
        product = self._make_product(name='P-MES-BOM', drawing=drawing)
        if bom_lines is None:
            component = component or self._make_component('COMP')
            line_cmds = [(0, 0, {
                'product_id': component.id,
                'product_qty': comp_qty,
                'product_uom_id': self.uom_unit.id,
            })]
        else:
            line_cmds = [(0, 0, {
                'product_id': comp.id,
                'product_qty': cqty,
                'product_uom_id': self.uom_unit.id,
                **extra,
            }) for comp, cqty, extra in bom_lines]
        bom = self.env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_uom_id': self.uom_unit.id,
            'product_qty': bom_qty,
            'type': 'normal',
            'x_workshop_id': (bom_workshop or self.bom_workshop).id,
            'bom_line_ids': line_cmds,
        })
        return self._make_mo(qty=qty, product=product, bom=bom)

    def _make_order(self, mo, qty, line=None, manage_mode=None):
        vals = {
            'production_id': mo.id,
            'production_line_id': (line or self.line).id,
            'date_plan': fields.Date.today(),
            'planned_qty': qty,
        }
        if manage_mode:
            vals['x_manage_mode'] = manage_mode
        return self.env['sn.wsd.mes.order'].create(vals)

    def _set_line_side(self, parent=None, name='LINE-SIDE'):
        vals = {'name': name, 'usage': 'internal'}
        if parent:
            vals['location_id'] = parent.id
        line_side = self.env['stock.location'].create(vals)
        self.workshop.component_location_id = line_side.id
        return line_side

    def _gate_online(self, order):
        """上线硬闸脚手架：占位领料单过闸，上线后取消，不污染 picking_ids 断言。"""
        picking = give_pick(self.env, order)
        order.action_online()
        picking.action_cancel()
        return order

    def _make_online_order(self, qty=4, mode='station'):
        mo = self._make_mo(qty=10)
        order = self._make_order(mo, qty, manage_mode=mode if mode != 'station' else None)
        return self._gate_online(order)

    def _make_workcenter(self, operation, line=False, workshop=False):
        return self.env['mrp.workcenter'].create({
            'name': 'WC-%s' % (operation.code or operation.name),
            'x_workshop_id': (workshop or self.workshop).id,
            'x_operation_id': operation.id,
            'x_production_line_id': line.id if line else False,
        })

    def _stock(self, location, product, qty, lot=False):
        vals = {
            'product_id': product.id,
            'location_id': location.id,
            'quantity': qty,
        }
        if lot:
            vals['lot_id'] = lot.id
        return self.env['stock.quant'].create(vals)

    def _stock_component(self, mo, qty=100):
        return self._stock(
            mo.location_src_id, mo.bom_id.bom_line_ids.product_id, qty)

    def _stock_line_side(self, order, qty=100):
        component = order.production_id.bom_id.bom_line_ids.product_id
        if not component.is_storable:
            component.is_storable = True
        line_side = order.production_line_id.workshop_id.component_location_id
        Quant = self.env['stock.quant']
        if not Quant.search([('product_id', '=', component.id),
                             ('location_id', '=', line_side.id)]):
            Quant.create({'product_id': component.id,
                          'location_id': line_side.id, 'quantity': qty})
        quant = Quant.search([('product_id', '=', component.id),
                              ('location_id', '=', line_side.id)], limit=1)
        free = quant.quantity - quant.reserved_quantity
        if free > 0.0001:
            order._mes_reserve_line_side(
                component, quant.lot_id, free, line_side)
        return component, line_side

    def _validate_picking(self, picking):
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        return picking

    def _rop(self, order, operation):
        return order.x_mes_route_id.operation_ids.filtered(
            lambda op: op.operation_id == operation)[:1]

    def _done_workcenters(self):
        return (
            self._make_workcenter(self.op_in, line=self.line),
            self._make_workcenter(self.op_out, line=self.line),
        )

    def _order_with_output(self, mo_qty=10, planned_qty=4, sn='126100000006'):
        """One online station-mode order with a single SN walked through
        both operations (output quantity = 1)."""
        self._set_line_side()
        mo = self._make_bom_mo(qty=mo_qty)
        order = self._make_order(mo, planned_qty)
        self._gate_online(order)
        wc_in, wc_out = self._done_workcenters()
        serial = order.scan_enter(sn, wc_in)
        order.leave_station(serial, 'ok')
        order.scan_enter(sn, wc_out)
        order.leave_station(serial, 'ok')
        self.assertEqual(order.x_output_qty, 1.0)
        return order

    def _leave_ng(self, order, serial):
        kwargs = {'ng_defect': self.defect_code} if 'sn.wsd.quality.defect.code' in self.env else {}
        order.leave_station(serial, 'ng', **kwargs)
        return kwargs.get('ng_defect', False)


class MesStationCommon(MesOrderCommon):
    """3-operation station-mode fixture (A -> B -> C) with reusable workcenters."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Operation = cls.env['sn.wsd.operation']
        cls.op_a = Operation.create({'name': 'STN-A', 'code': 'STNA', 'x_max_test_count': 9})
        cls.op_b = Operation.create({'name': 'STN-B', 'code': 'STNB', 'x_max_test_count': 3})
        cls.op_c = Operation.create({'name': 'STN-C', 'code': 'STNC', 'x_max_test_count': 3})
        cls.stn_route = cls.env['sn.wsd.process.route'].with_context(
            sn_wsd_skip_flow_versioning=True,
        ).create({
            'name': 'RT-STN', 'code': 'RTSTN',
            'x_workshop_id': cls.workshop.id,
        })
        cls.stn_route.write({
            'state': 'confirmed',
            'x_production_side': 'single',
            'route_operation_ids': [
                (0, 0, {'operation_id': cls.op_a.id, 'sequence': 10}),
                (0, 0, {'operation_id': cls.op_b.id, 'sequence': 20}),
                (0, 0, {'operation_id': cls.op_c.id, 'sequence': 30}),
            ],
            'x_daily_input_operation_id': cls.op_a.id,
            'x_daily_output_operation_id': cls.op_b.id,
            'x_workorder_input_operation_id': cls.op_a.id,
        })
        cls.env['sn.wsd.process.route.drawing'].create({
            'route_id': cls.stn_route.id, 'x_drawing_no': 'DWG-STN',
        })
        route_ops = cls.stn_route.route_operation_ids.sorted('sequence')
        route_ops[0].x_allow_entry = True
        route_ops[2].x_allow_exit = True
        route_ops[1].blocked_by_route_operation_ids = [(6, 0, route_ops[0].ids)]
        route_ops[2].blocked_by_route_operation_ids = [(6, 0, route_ops[1].ids)]

        cls.wc_a = cls.env['mrp.workcenter'].create({
            'name': 'WC-STNA', 'x_workshop_id': cls.workshop.id,
            'x_operation_id': cls.op_a.id, 'x_production_line_id': cls.line.id,
        })
        cls.wc_b = cls.env['mrp.workcenter'].create({
            'name': 'WC-STNB', 'x_workshop_id': cls.workshop.id,
            'x_operation_id': cls.op_b.id, 'x_production_line_id': cls.line.id,
        })
        cls.wc_c = cls.env['mrp.workcenter'].create({
            'name': 'WC-STNC', 'x_workshop_id': cls.workshop.id,
            'x_operation_id': cls.op_c.id, 'x_production_line_id': cls.line.id,
        })
        cls.wcs = {'a': cls.wc_a, 'b': cls.wc_b, 'c': cls.wc_c}

    def _make_station_order(self, qty=4, product=False):
        if not product:
            product = self._make_product(name='P-STN', drawing='DWG-STN')
        mo = self._make_mo(
            qty=max(10, qty), product=product,
            bom=product.bom_ids[:1] if product.bom_ids else None)
        order = self._make_order(mo, qty)
        give_pick(self.env, order)
        order.action_online()
        return order

    def _make_scrap_product(self, name='P-STN-SCRAP'):
        self._set_line_side(name='STN-LINE-SIDE')
        component = self._make_component('STN-COMP')
        product = self._make_product(name=name, drawing='DWG-STN')
        self.env['mrp.bom'].create({
            'product_tmpl_id': product.product_tmpl_id.id,
            'product_id': product.id,
            'product_uom_id': self.uom_unit.id,
            'product_qty': 1.0,
            'type': 'normal',
            'x_workshop_id': self.workshop.id,
            'bom_line_ids': [(0, 0, {
                'product_id': component.id,
                'product_qty': 2.0,
                'product_uom_id': self.uom_unit.id,
            })],
        })
        return product

    def _pass(self, order, wc, sn_name, result='ok'):
        serial = order.scan_enter(sn_name, wc)
        order.leave_station(
            serial, result,
            ng_defect=self.defect_code if result == 'ng' else False)
        return serial

    def _walk_to(self, order, sn_name, target):
        serial = False
        for key in ('a', 'b', 'c'):
            if key == target:
                return serial
            serial = self._pass(order, self.wcs[key], sn_name, 'ok')
        return serial

    def _rows(self, serial, operation=False, order=False, result=False):
        domain = [('serial_identity_id', '=', serial.id)]
        if operation:
            domain.append(('route_operation_id.operation_id', '=', operation.id))
        if order:
            domain.append(('mes_order_id', '=', order.id))
        if result:
            domain.append(('result', '=', result))
        return self.env['sn.wsd.serial.operation.history'].search(
            domain, order='id asc')

    def _close_repair(self, serial, sn_name, order, rop, entry_rop):
        repair = self.env['sn.wsd.repair.order'].create({
            'serial_identity_id': serial.id,
            'serial_no': sn_name,
            'mes_order_id': order.id,
            'route_operation_id': rop.id,
            'repair_entry_route_operation_id': entry_rop.id,
            'defect_code_id': self.defect_code.id,
            'defect_line_ids': [(0, 0, {
                'defect_code_id': self.defect_code.id, 'qty': 1})],
        })
        repair.action_report_repair()
        repair.action_start_repair()
        repair.action_repair_ok()
        self.assertEqual(repair.state, 'done')
        return repair
