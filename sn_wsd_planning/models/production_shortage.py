from collections import defaultdict

from odoo import api, fields, models
from odoo.tools.float_utils import float_compare, float_is_zero

OPEN_PRODUCTION_STATES = ('confirmed', 'progress', 'to_close')


class SnProductionShortage(models.Model):
    """Shortage of one component of one open manufacturing order.

    The planning department follows the components the open orders still
    need. A row is the component demand of one order: what it requires, what
    already reached the line (reserved on, or consumed by, its component
    moves) and what is still to be issued. The on-hand stock of the warehouse
    is allocated over the orders of the same warehouse, earliest planned
    start first; what the stock cannot cover is the shortage. The confirmed
    purchase quantity not received yet is allocated the same way, so the
    planner sees which orders are still short once the purchases arrive.

    The rows are a snapshot rebuilt by ``_rebuild`` each time the report is
    opened or refreshed.
    """

    _name = 'sn.production.shortage'
    _description = 'Production Material Shortage'
    _order = 'date_start, production_id, product_id, id'
    _check_company_auto = True

    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    production_id = fields.Many2one(
        comodel_name='mrp.production',
        string='Manufacturing Order',
        required=True,
        ondelete='cascade',
        index=True,
        check_company=True,
    )
    production_state = fields.Selection(
        related='production_id.state',
        string='Order Status',
    )
    date_start = fields.Datetime(
        string='Planned Start',
        help="Planned start of the manufacturing order. The stock goes to the "
             "orders that start first.",
    )
    finished_product_id = fields.Many2one(
        comodel_name='product.product',
        string='Finished Product',
        check_company=True,
    )
    production_qty = fields.Float(
        string='Order Quantity',
        digits='Product Unit',
    )
    warehouse_id = fields.Many2one(
        comodel_name='stock.warehouse',
        string='Warehouse',
        check_company=True,
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Component',
        required=True,
        ondelete='cascade',
        index=True,
        check_company=True,
    )
    default_code = fields.Char(
        related='product_id.default_code',
        string='Component Code',
    )
    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
    )
    product_uom_id = fields.Many2one(
        related='product_id.uom_id',
        string='Unit',
    )
    required_qty = fields.Float(
        string='Required',
        digits='Product Unit',
        help="Component quantity the order needs, in the unit of the product.",
    )
    issued_qty = fields.Float(
        string='Issued',
        digits='Product Unit',
        help="Quantity already at the line for this order: consumed, or "
             "reserved on its component moves outside the stock location.",
    )
    unissued_qty = fields.Float(
        string='To Issue',
        digits='Product Unit',
        help="Required minus issued.",
    )
    available_qty = fields.Float(
        string='Available Stock',
        digits='Product Unit',
        help="On-hand stock of the component in the stock location of the "
             "warehouse, less what deliveries and other documents already "
             "reserved. It is shared by every order of the warehouse.",
    )
    allocated_qty = fields.Float(
        string='Covered by Stock',
        digits='Product Unit',
        help="Part of the quantity to issue the on-hand stock covers, given "
             "to the orders in order of planned start.",
    )
    shortage_qty = fields.Float(
        string='Shortage',
        digits='Product Unit',
        help="Quantity to issue that the on-hand stock does not cover.",
    )
    incoming_qty = fields.Float(
        string='Incoming',
        digits='Product Unit',
        help="Quantity of confirmed purchase orders not received yet, for "
             "this component and warehouse, shared by every order.",
    )
    incoming_date = fields.Datetime(
        string='Earliest Arrival',
        help="Earliest expected arrival of the purchase quantity not received "
             "yet.",
    )
    purchase_refs = fields.Char(
        string='Purchase Orders',
        help="Confirmed purchase orders with quantity still to receive.",
    )
    requested_qty = fields.Float(
        string='Requested, Not Ordered',
        digits='Product Unit',
        help="Quantity of approved or in-progress purchase requests not on a "
             "confirmed purchase order yet, for this component and warehouse, "
             "shared by every order. It is not counted as incoming.",
    )
    purchase_request_refs = fields.Char(
        string='Purchase Requests',
        help="Purchase requests with quantity not on a confirmed purchase "
             "order yet.",
    )
    remaining_shortage_qty = fields.Float(
        string='Short After Arrival',
        digits='Product Unit',
        help="Shortage left once the incoming purchase quantity has arrived, "
             "given to the orders in order of planned start.",
    )
    shortage_status = fields.Selection(
        selection=[
            ('ready', 'Covered by Stock'),
            ('incoming', 'Covered by Incoming'),
            ('short', 'Short'),
        ],
        string='Material Status',
        index=True,
    )

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    @api.model
    def action_open_report(self):
        """Rebuild the rows of the user's companies, then open the list."""
        self._rebuild(self.env.companies)
        return self.env['ir.actions.act_window']._for_xml_id(
            'sn_wsd_planning.action_sn_production_shortage')

    def action_refresh(self):
        self._rebuild(self.env.companies)
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_open_production(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'mrp.production',
            'res_id': self.production_id.id,
            'view_mode': 'form',
        }

    @api.model
    def _rebuild(self, companies):
        """Replace the rows of ``companies`` with the current shortage."""
        shortage = self.sudo()
        shortage.search([('company_id', 'in', companies.ids)]).unlink()
        values = []
        for company in companies:
            values += self._compute_rows(company)
        if values:
            shortage.create(values)

    @api.model
    def _compute_rows(self, company):
        """Row values of the open manufacturing orders of ``company``."""
        Move = self.env['stock.move'].sudo().with_company(company)
        moves = Move.search([
            ('company_id', '=', company.id),
            ('raw_material_production_id.state', 'in', OPEN_PRODUCTION_STATES),
            ('state', '!=', 'cancel'),
            ('product_id.is_storable', '=', True),
        ])
        if not moves:
            return []

        # Component demand per order: required and issued, in product unit.
        demand = {}
        for move in moves:
            production = move.raw_material_production_id
            product = move.product_id
            key = (production.id, product.id)
            row = demand.get(key)
            if row is None:
                row = demand[key] = {
                    'production': production,
                    'product': product,
                    'required': 0.0,
                    'issued': 0.0,
                }
            row['required'] += move.product_qty
            # Consumed, or reserved at the line. A reservation in the stock
            # location itself (one-step manufacturing) is not issued yet: that
            # stock is still counted as on hand.
            stock_location = (production.warehouse_id
                              or production.picking_type_id.warehouse_id).lot_stock_id
            in_stock = stock_location and move.location_id.parent_path.startswith(
                stock_location.parent_path)
            if move.state == 'done' or not in_stock:
                row['issued'] += move.product_uom._compute_quantity(
                    move.quantity, product.uom_id, rounding_method='HALF-UP')

        # Orders of one warehouse and component share its stock and its
        # incoming purchases, earliest planned start first.
        groups = defaultdict(list)
        for row in demand.values():
            production = row['production']
            row['warehouse'] = production.warehouse_id or production.picking_type_id.warehouse_id
            groups[(row['warehouse'].id, row['product'].id)].append(row)

        product_ids = {product_id for __, product_id in groups}
        incoming = self._incoming_purchases(company, product_ids)
        requested = self._requested_not_ordered(company, product_ids)

        values = []
        for (warehouse_id, product_id), rows in groups.items():
            product = rows[0]['product']
            rounding = product.uom_id.rounding
            warehouse = rows[0]['warehouse']
            on_hand = self._available_stock(company, warehouse, product)
            incoming_row = incoming.get((warehouse_id, product_id), {})
            incoming_qty = incoming_row.get('qty', 0.0)
            requested_row = requested.get((warehouse_id, product_id), {})
            stock_left = max(on_hand, 0.0)
            incoming_left = incoming_qty
            rows.sort(key=lambda r: (
                r['production'].date_start or fields.Datetime.now(),
                r['production'].name or '',
                r['production'].id))
            for row in rows:
                production = row['production']
                unissued = max(row['required'] - row['issued'], 0.0)
                if float_is_zero(unissued, precision_rounding=rounding):
                    unissued = 0.0
                allocated = min(unissued, stock_left)
                stock_left -= allocated
                shortage = unissued - allocated
                from_incoming = min(shortage, incoming_left)
                incoming_left -= from_incoming
                remaining = shortage - from_incoming
                if float_compare(shortage, 0.0, precision_rounding=rounding) <= 0:
                    status = 'ready'
                    shortage = remaining = 0.0
                elif float_compare(remaining, 0.0, precision_rounding=rounding) <= 0:
                    status = 'incoming'
                    remaining = 0.0
                else:
                    status = 'short'
                values.append({
                    'company_id': company.id,
                    'production_id': production.id,
                    'date_start': production.date_start,
                    'finished_product_id': production.product_id.id,
                    'production_qty': production.product_qty,
                    'warehouse_id': warehouse.id or False,
                    'product_id': product.id,
                    'required_qty': row['required'],
                    'issued_qty': row['issued'],
                    'unissued_qty': unissued,
                    'available_qty': on_hand,
                    'allocated_qty': allocated,
                    'shortage_qty': shortage,
                    'incoming_qty': incoming_qty,
                    'incoming_date': incoming_row.get('date') or False,
                    'purchase_refs': incoming_row.get('refs') or False,
                    'requested_qty': requested_row.get('qty', 0.0),
                    'purchase_request_refs': requested_row.get('refs') or False,
                    'remaining_shortage_qty': remaining,
                    'shortage_status': status,
                })
        return values

    @api.model
    def _available_stock(self, company, warehouse, product):
        """On-hand quantity of ``product`` in the stock location of
        ``warehouse`` the orders can use: the stock reserved by deliveries
        and other documents is left out, while the stock reserved for
        production (component moves, component pickings) stays in."""
        if not warehouse:
            return 0.0
        location = warehouse.lot_stock_id
        on_hand = product.with_company(company).with_context(
            location=location.id).qty_available
        move_lines = self.env['stock.move.line'].sudo().search([
            ('company_id', '=', company.id),
            ('product_id', '=', product.id),
            ('location_id', 'child_of', location.id),
            ('state', 'not in', ('done', 'cancel')),
            ('move_id.raw_material_production_id', '=', False),
            ('picking_code', '!=', 'internal'),
        ])
        reserved = sum(
            line.product_uom_id._compute_quantity(
                line.quantity, product.uom_id, rounding_method='HALF-UP')
            for line in move_lines)
        return max(on_hand - reserved, 0.0)

    @api.model
    def _requested_not_ordered(self, company, product_ids):
        """Quantity of open purchase requests not on a confirmed purchase
        order yet, per warehouse and product: ``{(warehouse_id, product_id):
        {qty, refs}}``. A quotation not confirmed yet does not count as
        ordered."""
        if not product_ids:
            return {}
        lines = self.env['purchase.request.line'].sudo().search([
            ('company_id', '=', company.id),
            ('request_id.state', 'in', ('to_approve', 'approved', 'in_progress')),
            ('cancelled', '=', False),
            ('product_id', 'in', list(product_ids)),
        ])
        result = {}
        for line in lines:
            product = line.product_id
            uom = line.product_uom_id or product.uom_id
            ordered = sum(
                po_line.product_uom_id._compute_quantity(
                    po_line.product_qty, uom, rounding_method='HALF-UP')
                if po_line.product_uom_id else po_line.product_qty
                for po_line in line.purchase_lines
                if po_line.order_id.state == 'purchase')
            pending = uom._compute_quantity(
                line.product_qty - ordered, product.uom_id, rounding_method='HALF-UP')
            if float_compare(pending, 0.0, precision_rounding=product.uom_id.rounding) <= 0:
                continue
            warehouse = line.request_id.picking_type_id.warehouse_id
            entry = result.setdefault((warehouse.id, product.id), {
                'qty': 0.0, 'refs': []})
            entry['qty'] += pending
            if line.request_id.name not in entry['refs']:
                entry['refs'].append(line.request_id.name)
        for entry in result.values():
            entry['refs'] = ', '.join(entry['refs'])
        return result

    @api.model
    def _incoming_purchases(self, company, product_ids):
        """Confirmed purchase quantity not received yet, per warehouse and
        product: ``{(warehouse_id, product_id): {qty, date, refs}}``."""
        if not product_ids:
            return {}
        lines = self.env['purchase.order.line'].sudo().search([
            ('company_id', '=', company.id),
            ('order_id.state', '=', 'purchase'),
            ('product_id', 'in', list(product_ids)),
            ('display_type', '=', False),
        ])
        result = {}
        for line in lines:
            product = line.product_id
            received = line.product_uom_id._compute_quantity(
                line.qty_received, product.uom_id, rounding_method='HALF-UP') \
                if line.product_uom_id else line.qty_received
            pending = line.product_uom_qty - received
            if float_compare(pending, 0.0, precision_rounding=product.uom_id.rounding) <= 0:
                continue
            warehouse = line.order_id.picking_type_id.warehouse_id
            entry = result.setdefault((warehouse.id, product.id), {
                'qty': 0.0, 'date': False, 'refs': []})
            entry['qty'] += pending
            if line.date_planned and (not entry['date'] or line.date_planned < entry['date']):
                entry['date'] = line.date_planned
            if line.order_id.name not in entry['refs']:
                entry['refs'].append(line.order_id.name)
        for entry in result.values():
            entry['refs'] = ', '.join(entry['refs'])
        return result
