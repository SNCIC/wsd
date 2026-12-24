from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    """Production returns: unused components sent back from the workshop.

    A production return is a transfer of the production return operation type
    of the warehouse. It moves the components from the workshop store (the
    destination of the pick components transfer) back to the warehouse stock
    and names the manufacturing order the components were issued for, the
    returner and the return type the Kingdee production return carries.

    The document can be created from the menu or from the return wizard of a
    pick components transfer: the wizard switches the operation type to the
    production return and brings the order and the locations along.
    """

    _inherit = 'stock.picking'

    sn_production_return = fields.Boolean(
        string='Production Return',
        compute='_compute_sn_production_return',
        store=True,
        index=True,
        help='The transfer is a production return: components sent back from '
             'the workshop store to the warehouse stock.',
    )
    sn_return_production_id = fields.Many2one(
        'mrp.production',
        string='Return Manufacturing Order',
        check_company=True,
        index='btree_not_null',
        ondelete='restrict',
        help='Manufacturing order whose components are returned.',
    )
    sn_return_type = fields.Selection(
        selection=[
            ('1', 'Good Material Return'),
            ('2', 'Incoming Defect Return'),
        ],
        string='Return Type',
        default='1',
        required=True,
        help='Return type written on the Kingdee production return lines: '
             'good material or material returned for an incoming defect.',
    )
    sn_return_employee_id = fields.Many2one(
        'hr.employee',
        string='Returner',
        check_company=True,
        help='Employee handing the components back to the warehouse.',
    )

    @api.depends(
        'picking_type_id',
        'picking_type_id.warehouse_id',
        'picking_type_id.warehouse_id.sn_production_return_type_id',
    )
    def _compute_sn_production_return(self):
        for picking in self:
            picking_type = picking.picking_type_id
            warehouse = picking_type.warehouse_id
            picking.sn_production_return = bool(
                warehouse
                and warehouse.sn_production_return_type_id
                and picking_type == warehouse.sn_production_return_type_id
            )

    @api.onchange('sn_return_production_id')
    def _onchange_sn_return_production_id(self):
        if not self.sn_return_production_id:
            return
        production = self.sn_return_production_id
        if not self.origin:
            self.origin = production.name
        warehouse = (
            production.picking_type_id.warehouse_id
            or self.picking_type_id.warehouse_id)
        location = production._sn_return_source_location()
        if not location and warehouse:
            location = warehouse.pbm_loc_id or warehouse.lot_stock_id
        if location:
            self.location_id = location
        workcenter = production.workorder_ids.mapped('workcenter_id')[:1]
        if not workcenter and 'mes.work.report' in self.env:
            last_report = self.env['mes.work.report'].search([
                ('mo_id', '=', production.id),
                ('workcenter_id', '!=', False),
            ], order='id desc', limit=1)
            workcenter = last_report.workcenter_id
        dest_location = production._sn_default_return_dest_location(
            workcenter=workcenter,
        )
        if dest_location:
            self.location_dest_id = dest_location

    @api.constrains('sn_production_return', 'sn_return_production_id')
    def _check_sn_return_production_company(self):
        for picking in self.filtered('sn_return_production_id'):
            production = picking.sn_return_production_id
            if production.company_id != picking.company_id:
                raise UserError(_(
                    'The manufacturing order %(order)s belongs to another company '
                    'than the transfer %(document)s.',
                ) % {
                    'order': production.display_name,
                    'document': picking.display_name,
                })

    def _sn_check_production_return(self):
        """Refuse a production return without its order and its returner."""
        for picking in self.filtered('sn_production_return'):
            if not picking.sn_return_production_id:
                raise UserError(_(
                    'Select the manufacturing order of the production return %s '
                    'before validating it.',
                ) % picking.display_name)
            if not picking.sn_return_employee_id:
                raise UserError(_(
                    'Select the returner of the production return %s before '
                    'validating it.',
                ) % picking.display_name)

    def action_sn_load_production_components(self):
        """Add the issued components of the order still on the workshop side.

        The quantities are the completed lines of the pick components transfers
        of the order less what the completed production returns of the same
        order already sent back. The lines are loaded as demand only: the
        reservation assigns the batches of the source location as usual.
        """
        self.ensure_one()
        if not self.sn_production_return:
            raise UserError(_(
                '%s is not a production return.', self.display_name))
        if self.state not in ('draft', 'confirmed', 'assigned'):
            raise UserError(_(
                'The components can only be loaded on an open production return.'))
        production = self.sn_return_production_id
        if not production:
            raise UserError(_(
                'Select the manufacturing order before loading its components.'))
        if self.move_ids.filtered(lambda move: move.state == 'done'):
            raise UserError(_(
                'The production return %s already holds completed movements.',
            ) % self.display_name)
        warehouse = (
            self.picking_type_id.warehouse_id
            or production.picking_type_id.warehouse_id)
        if not warehouse or not warehouse.pbm_type_id:
            raise UserError(_(
                'The manufacturing order %s has no pick components operation.',
            ) % production.display_name)
        issue_pickings = production.picking_ids.filtered(
            lambda picking: picking.picking_type_id == warehouse.pbm_type_id
            and picking.state == 'done')
        if not issue_pickings:
            raise UserError(_(
                'The manufacturing order %s has no completed material issue to '
                'return from.',
            ) % production.display_name)
        returned = self._sn_component_quantities(
            self.env['stock.picking'].search([
                ('sn_production_return', '=', True),
                ('sn_return_production_id', '=', production.id),
                ('state', '=', 'done'),
                ('id', '!=', self.id),
            ]))
        rows = {}
        lines = []
        for document in issue_pickings:
            for line in document.move_line_ids.filtered(
                    lambda line: line.quantity > 0 and line.product_id):
                key = (line.product_id.id, (line.product_uom_id
                                            or line.product_id.uom_id).id)
                quantity = line.quantity
                # Already returned quantities are removed in order, per product
                # and unit of measure, so the remainder never goes negative.
                available = returned.get(key, 0.0)
                taken = min(available, quantity)
                returned[key] = available - taken
                quantity -= taken
                if quantity <= 0:
                    continue
                rows.setdefault(
                    key,
                    {
                        'product_id': line.product_id.id,
                        'product_uom': key[1],
                        'quantity': 0.0,
                    })
                rows[key]['quantity'] += quantity
        for (product_id, uom_id), info in rows.items():
            if info['quantity'] <= 0:
                continue
            location = self.location_id or warehouse.pbm_loc_id \
                or warehouse.lot_stock_id
            destination = self.location_dest_id or warehouse.lot_stock_id
            lines.append({
                'product_id': product_id,
                'product_uom': uom_id,
                'product_uom_qty': info['quantity'],
                'location_id': location.id,
                'location_dest_id': destination.id,
                'company_id': self.company_id.id,
                'picking_id': self.id,
            })
        if not lines:
            raise UserError(_(
                'No component of the manufacturing order %s is left on the '
                'workshop side to return.',
            ) % production.display_name)
        self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel'))._do_unreserve()
        self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel')).unlink()
        self.env['stock.move'].create(lines)
        if self.state == 'draft':
            self.action_confirm()
        else:
            self.move_ids._action_confirm()
        self.action_assign()
        return True

    def _sn_component_quantities(self, pickings):
        """Completed component quantities keyed by product and unit."""
        quantities = defaultdict(float)
        for line in pickings.move_line_ids.filtered(
                lambda line: line.quantity > 0 and line.product_id):
            uom = line.product_uom_id or line.product_id.uom_id
            quantities[(line.product_id.id, uom.id)] += line.quantity
        return quantities

    def _action_done(self):
        self._sn_check_production_return()
        return super()._action_done()


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    def _sn_return_source_location(self):
        """Workshop location the components of this order come from.

        The destination of the completed pick components transfers of the
        order is the workshop store the components were delivered to; the
        store configured on the workshop of the bill of materials is the
        fallback for an order whose transfer was done before a store was
        linked.
        """
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if warehouse and warehouse.pbm_type_id:
            pickings = self.picking_ids.filtered(
                lambda picking: picking.picking_type_id == warehouse.pbm_type_id
                and picking.state == 'done').sorted('id')
            if pickings and pickings[-1].location_dest_id:
                return pickings[-1].location_dest_id
        workshop = self.bom_id.x_workshop_id
        if workshop and workshop.component_location_id:
            return workshop.component_location_id
        return self.env['stock.location']

    def _sn_default_return_dest_location(self, workcenter=None, issue_src_location=None):
        """Resolve the default destination location for leftover production returns.

        Priority:
        1. Return line-side location configured on the work center hierarchy
           (``workcenter._sn_get_return_location()``).
        2. Original source sub-location of the component issue when it sits
           under the warehouse stock location (e.g. ``WH/Stock/SMT-LINE``).
        3. The warehouse stock location (``lot_stock_id``).
        """
        self.ensure_one()
        if workcenter:
            wc_location = workcenter._sn_get_return_location()
            if wc_location and not wc_location.sn_line_side_store_id:
                return wc_location
        warehouse = self.picking_type_id.warehouse_id or self.warehouse_id
        lot_stock = warehouse.lot_stock_id if warehouse else self.env['stock.location']
        if issue_src_location and lot_stock and issue_src_location.parent_path and lot_stock.parent_path:
            if (
                issue_src_location.parent_path.startswith(lot_stock.parent_path)
                and issue_src_location != lot_stock
                and not issue_src_location.sn_line_side_store_id
            ):
                return issue_src_location
        return lot_stock

    def _sn_remaining_issued_by_lot(self):
        """Compute unused issued components per (product, lot) for this MO.

        Compares done pick-components (``pbm_type_id``) move lines against:
        - done MO raw consumption (exact lot match first, then product FIFO);
        - done and already-open production returns (``sn_production_return``),
          so repeated calls never generate duplicate return pickings.
        Quantities are normalized in each product's base UoM.
        """
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id or self.warehouse_id
        if not warehouse or not warehouse.pbm_type_id:
            return []
        issue_pickings = self.picking_ids.filtered(
            lambda p: p.picking_type_id == warehouse.pbm_type_id
            and p.state == 'done'
        ).sorted('id')
        if not issue_pickings:
            return []

        buckets = []
        for picking in issue_pickings:
            issue_employee = (
                picking.sn_issue_employee_id
                if 'sn_issue_employee_id' in picking._fields
                else self.env['hr.employee']
            )
            for line in picking.move_line_ids.filtered(
                lambda ml: ml.state == 'done' and ml.quantity > 0 and ml.product_id
            ):
                product = line.product_id
                uom = line.product_uom_id or product.uom_id
                qty = uom._compute_quantity(line.quantity, product.uom_id)
                if product.uom_id.compare(qty, 0.0) <= 0:
                    continue
                buckets.append({
                    'product': product,
                    'lot': line.lot_id,
                    'qty': qty,
                    'orig_move': line.move_id,
                    'src_location': line.location_dest_id or picking.location_dest_id,
                    'issue_src_location': line.location_id or picking.location_id,
                    'issue_employee': issue_employee,
                })
        if not buckets:
            return []

        def _deduct(product, lot, qty):
            remaining = qty
            # 1) Exact (product, lot) match first
            if lot:
                for bucket in buckets:
                    if remaining <= 0:
                        break
                    if bucket['qty'] <= 0:
                        continue
                    if bucket['product'] == product and bucket['lot'] == lot:
                        taken = min(bucket['qty'], remaining)
                        bucket['qty'] -= taken
                        remaining -= taken
            # 2) Product-level FIFO fallback (untracked or mismatched consumption lot)
            if product.uom_id.compare(remaining, 0.0) > 0:
                for bucket in buckets:
                    if remaining <= 0:
                        break
                    if bucket['qty'] <= 0:
                        continue
                    if bucket['product'] == product:
                        taken = min(bucket['qty'], remaining)
                        bucket['qty'] -= taken
                        remaining -= taken

        # Deduct done raw material consumption on the MO.
        for move in self.move_raw_ids.filtered(lambda m: m.state == 'done'):
            product = move.product_id
            if move.move_line_ids:
                for ml in move.move_line_ids.filtered(lambda l: l.state == 'done' and l.quantity > 0):
                    uom = ml.product_uom_id or product.uom_id
                    _deduct(product, ml.lot_id, uom._compute_quantity(ml.quantity, product.uom_id))
            elif move.quantity > 0:
                uom = move.product_uom or product.uom_id
                _deduct(product, self.env['stock.lot'], uom._compute_quantity(move.quantity, product.uom_id))

        # Deduct done and open production returns for idempotency.
        existing_returns = self.env['stock.picking'].search([
            ('sn_production_return', '=', True),
            ('sn_return_production_id', '=', self.id),
            ('state', '!=', 'cancel'),
        ])
        for ret in existing_returns:
            for move in ret.move_ids.filtered(lambda m: m.state != 'cancel'):
                product = move.product_id
                if move.state == 'done' and move.move_line_ids:
                    for ml in move.move_line_ids.filtered(lambda l: l.state == 'done' and l.quantity > 0):
                        uom = ml.product_uom_id or product.uom_id
                        _deduct(product, ml.lot_id, uom._compute_quantity(ml.quantity, product.uom_id))
                elif move.move_line_ids:
                    for ml in move.move_line_ids.filtered(lambda l: l.quantity > 0):
                        uom = ml.product_uom_id or product.uom_id
                        _deduct(product, ml.lot_id, uom._compute_quantity(ml.quantity, product.uom_id))
                elif move.product_uom_qty > 0:
                    uom = move.product_uom or product.uom_id
                    _deduct(product, self.env['stock.lot'], uom._compute_quantity(move.product_uom_qty, product.uom_id))

        # Merge remaining positive buckets sharing (product, lot, src, issue_src, orig_move).
        merged = {}
        for bucket in buckets:
            product = bucket['product']
            qty = product.uom_id.round(bucket['qty'])
            if product.uom_id.compare(qty, 0.0) <= 0:
                continue
            key = (
                product.id,
                bucket['lot'].id or False,
                bucket['src_location'].id,
                bucket['issue_src_location'].id,
                bucket['orig_move'].id,
            )
            if key not in merged:
                merged[key] = {
                    'product': product,
                    'lot': bucket['lot'],
                    'uom': product.uom_id,
                    'quantity': qty,
                    'orig_move': bucket['orig_move'],
                    'src_location': bucket['src_location'],
                    'issue_src_location': bucket['issue_src_location'],
                    'issue_employee': bucket['issue_employee'],
                }
            else:
                merged[key]['quantity'] = product.uom_id.round(merged[key]['quantity'] + qty)
        return list(merged.values())

    def _mes_create_leftover_return_pickings(self, reports=None):
        """Create draft/ready production returns for completed orders with leftover material.

        Each leftover lot keeps its original ``stock.lot`` (never split into a
        second code) and points ``origin_returned_move_id`` back to the source
        pick-components move so Kingdee ``PRD_ReturnMtrl`` traceability works.
        """
        created = self.env['stock.picking']
        reports = reports or self.env['mes.work.report']
        for mo in self:
            if mo.state != 'done':
                continue
            warehouse = mo.picking_type_id.warehouse_id or mo.warehouse_id
            if not warehouse or not warehouse.pbm_type_id:
                continue
            leftovers = mo._sn_remaining_issued_by_lot()
            if not leftovers:
                continue
            return_type = (
                warehouse.sn_production_return_type_id
                or warehouse._ensure_production_return_type()
            )
            if not return_type:
                continue
            mo_reports = reports.filtered(lambda r: r.mo_id == mo and r.workcenter_id)
            if mo_reports:
                workcenter = mo_reports.sorted('id', reverse=True)[:1].workcenter_id
            else:
                workcenter = mo.workorder_ids.mapped('workcenter_id')[:1]
                if not workcenter and 'mes.work.report' in self.env:
                    last_report = self.env['mes.work.report'].search([
                        ('mo_id', '=', mo.id),
                        ('workcenter_id', '!=', False),
                    ], order='id desc', limit=1)
                    workcenter = last_report.workcenter_id
            current_employee = self.env['hr.employee'].search([
                ('user_id', '=', self.env.user.id),
                ('company_id', '=', mo.company_id.id),
            ], limit=1)

            groups = defaultdict(list)
            for row in leftovers:
                dest_loc = mo._sn_default_return_dest_location(
                    workcenter=workcenter,
                    issue_src_location=row['issue_src_location'],
                )
                src_loc = row['src_location'] or mo._sn_return_source_location() or warehouse.pbm_loc_id
                if not src_loc or not dest_loc or src_loc == dest_loc:
                    continue
                groups[(src_loc.id, dest_loc.id)].append(row)

            StockQuant = self.env['stock.quant']
            for (src_id, dest_id), rows in groups.items():
                issue_emp = next((r['issue_employee'] for r in rows if r['issue_employee']), self.env['hr.employee'])
                returner = current_employee or issue_emp
                picking = self.env['stock.picking'].create({
                    'picking_type_id': return_type.id,
                    'location_id': src_id,
                    'location_dest_id': dest_id,
                    'origin': mo.name,
                    'company_id': mo.company_id.id,
                    'sn_return_production_id': mo.id,
                    'sn_return_type': '1',
                    'sn_return_employee_id': returner.id if returner else False,
                })
                moves = self.env['stock.move']
                for row in rows:
                    move = self.env['stock.move'].create({
                        'product_id': row['product'].id,
                        'product_uom': row['uom'].id,
                        'product_uom_qty': row['quantity'],
                        'location_id': src_id,
                        'location_dest_id': dest_id,
                        'origin': mo.name,
                        'origin_returned_move_id': row['orig_move'].id if row['orig_move'] else False,
                        'company_id': mo.company_id.id,
                        'picking_id': picking.id,
                    })
                    moves |= move
                picking.action_confirm()
                # Reserve the exact leftover lot when present in the source location
                # so the return never picks a different reel/lot.
                untracked_moves = self.env['stock.move']
                for move, row in zip(moves, rows):
                    lot = row['lot']
                    if not lot:
                        untracked_moves |= move
                        continue
                    if move.move_line_ids:
                        move._do_unreserve()
                    quants = StockQuant._gather(
                        row['product'],
                        picking.location_id,
                        lot_id=lot,
                        strict=False,
                    )
                    available = sum(max(0.0, q.quantity - q.reserved_quantity) for q in quants)
                    reserve_qty = min(row['quantity'], available)
                    if row['uom'].compare(reserve_qty, 0.0) > 0:
                        taken = move._update_reserved_quantity(
                            reserve_qty,
                            picking.location_id,
                            lot_id=lot,
                            strict=False,
                        )
                        if row['uom'].compare(taken, row['quantity']) >= 0:
                            move.state = 'assigned'
                        elif row['uom'].compare(taken, 0.0) > 0:
                            move.state = 'partially_available'
                if untracked_moves:
                    untracked_moves._action_assign()
                created |= picking
        return created
