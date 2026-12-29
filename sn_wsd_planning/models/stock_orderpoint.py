from collections import defaultdict

from dateutil import relativedelta

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command, Domain
from odoo.tools import float_compare


class StockWarehouseOrderpoint(models.Model):
    """Replenishment report with the workshop stores in the stock scope.

    A workshop store hangs directly under the warehouse: it is the location the
    manufacturing order consumes the components from, but it is not a storage
    sub-location of the stock location. The native replenishment statistics
    only walk the subtree of the replenishment location, so a component demand
    issued from a store (store -> production) is invisible: the forecast says
    "short of 5898" while the replenishment report claims nothing to order.

    For planning purposes the stores of a warehouse belong to the stock
    replenishment location of that warehouse: the quantity is picked from stock
    by the requisition flow and then moved to the line. The stock location is
    therefore planned over its own subtree *plus* the stores of the same
    warehouse, which keeps the report aligned with the forecast while the
    replenishment itself still lands on the stock location (where the buy /
    manufacture rules live).
    """

    _inherit = 'stock.warehouse.orderpoint'

    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
    )
    # Demand traceability of the replenishment report. The report aggregates a
    # product and a location, which hides the documents behind the shortage:
    # purchasing receives a quantity but cannot tell which sale order, contract,
    # customer or production order it is for. The fields below resolve the
    # pending moves of the planning scope back to their documents, and simulate
    # the stock level by date to expose the day the stock runs out.
    sn_demand_sale_orders = fields.Char(
        string='Demand Sales Orders',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Sales orders of the pending demand that consumes the planned stock.',
    )
    sn_demand_contracts = fields.Char(
        string='Demand Contracts',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Contract numbers of the sales orders behind the demand, the order '
             'number when the order carries no contract.',
    )
    sn_demand_customers = fields.Char(
        string='Demand Customers',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Customers of the sales orders behind the demand.',
    )
    sn_demand_mos = fields.Char(
        string='Demand Productions',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Manufacturing orders consuming the component.',
    )
    sn_demand_qty = fields.Float(
        string='Open Demand',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        digits='Product Unit',
        help='Quantity of the pending demand leaving the planning scope.',
    )
    sn_required_date = fields.Date(
        string='Required Date',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Earliest date the demand needs the material: the delivery date of '
             'the sales order line, or the scheduled production day of the '
             'manufacturing order consuming the component.',
    )
    sn_planned_date = fields.Date(
        string='Production Plan Date',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Earliest daily plan day of the manufacturing orders consuming the '
             'component. Empty when the production is not scheduled yet.',
    )
    sn_stoppage_date = fields.Date(
        string='Stockout Date',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='First date the simulated stock level of the planning scope goes '
             'below zero: production stops on that day.',
    )
    sn_stoppage_qty = fields.Float(
        string='Stockout Quantity',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        digits='Product Unit',
        help='Largest quantity missing when the stock level goes negative.',
    )
    sn_risk_level = fields.Selection(
        selection=[
            ('none', 'No Risk'),
            ('warning', 'At Risk'),
            ('critical', 'Stockout Imminent'),
        ],
        string='Stockout Risk',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Critical when the stock runs out before the replenishment lead '
             'time: the shortage can no longer be covered by a new order.',
    )
    sn_source_count = fields.Integer(
        string='Demand Sources',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
        help='Number of sale and manufacturing documents behind the demand. '
             'More than one means the quantity is shared by several documents.',
    )
    sn_has_sale_demand = fields.Boolean(
        string='Has Sales Demand',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
    )
    sn_has_mo_demand = fields.Boolean(
        string='Has Production Demand',
        compute='_compute_sn_demand',
        store=True,
        readonly=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records.env['sn.replenishment.demand']._mark_stale(
            records.mapped('company_id'))
        return records

    def write(self, vals):
        res = super().write(vals)
        self.env['sn.replenishment.demand']._mark_stale(
            self.mapped('company_id'))
        return res

    @api.model
    def _sn_company_ids(self):
        """Companies the current context works on."""
        return self.env.companies.ids or [self.env.company.id]

    @api.model
    def _sn_included_subtree(self, locations):
        """Selected locations and all their sub-locations."""
        if not locations:
            return self.env['stock.location']
        return self.env['stock.location'].sudo().with_context(
            active_test=False).search([('id', 'child_of', locations.ids)])

    @api.model
    def _sn_included_subtree_for_company(self, company):
        """Subtree of locations included in planning for the company.

        An empty set means every planning location participates. The
        calculation wizard passes the set of the scheme picked for the run in
        the context; without it the default scheme of the company applies.

        An exclusion scheme includes nearly every location of the company,
        tens of thousands with the pick-to-light bins, and the planning code
        asks for the set once per replenishment rule: the set is built once
        per transaction and reused (the cursor cache is cleared on commit and
        rollback).
        """
        Location = self.env['stock.location'].sudo().with_context(
            active_test=False)
        cache = self.env.cr.cache.setdefault('sn_planning_included', {})
        if 'sn_planning_included_location_ids' in self.env.context:
            included_ids = self.env.context.get(
                'sn_planning_included_location_ids') or []
            if not included_ids:
                return self.env['stock.location']
            key = ('context', tuple(included_ids))
            if key not in cache:
                cache[key] = Location.search([('id', 'in', list(key[1]))])._ids
            return Location.browse(cache[key])
        if not company:
            return self.env['stock.location']
        scheme = company.sudo().sn_planning_location_scheme_id
        if not scheme or not scheme.excluded_location_ids:
            return self.env['stock.location']
        key = ('scheme', scheme.id, str(scheme.write_date))
        if key not in cache:
            cache[key] = scheme._sn_included_subtree()._ids
        return Location.browse(cache[key])

    @api.model
    def _sn_included_subtrees(self, companies):
        """Included subtree of each company, keyed by company id."""
        return {
            company.id: self._sn_included_subtree_for_company(company)
            for company in companies
        }

    @api.model
    def _sn_scope_sets(self, included_subtree):
        """Membership sets of an included subtree, built once per set.

        The first set holds the included location ids, the second the ids of
        the included locations and of all their parents: a location reaches
        an included location (itself or one of its sub-locations) exactly
        when its id is in the second set. A recordset tests membership one
        record at a time, far too slow on tens of thousands of locations.
        """
        ids = included_subtree._ids
        cache = self.env.cr.cache.setdefault('sn_planning_scope_sets', {})
        entry = cache.get(id(ids))
        if entry is None or entry[0] is not ids:
            members = frozenset(ids)
            reach = set(members)
            if ids:
                self.env.cr.execute(
                    'SELECT parent_path FROM stock_location WHERE id = ANY(%s)',
                    [list(members)])
                for (path,) in self.env.cr.fetchall():
                    reach.update(
                        int(part) for part in (path or '').split('/') if part)
            entry = (ids, members, frozenset(reach))
            cache[id(ids)] = entry
        return entry[1], entry[2]

    @api.model
    def _sn_location_included(self, location, included_subtree):
        """True when the location takes part in the calculation.

        Without a selection every planning location participates.
        """
        if not location:
            return False
        if not included_subtree:
            return True
        members, _reach = self._sn_scope_sets(included_subtree)
        return location.id in members

    @api.model
    def _sn_location_has_included(self, location, included_subtree):
        """True when the location or one of its sub-locations is included."""
        if not location:
            return False
        if not included_subtree:
            return True
        _members, reach = self._sn_scope_sets(included_subtree)
        return location.id in reach

    @api.model
    def _sn_planning_scope_included(self, planning, stores, included_subtree):
        """True when the rule planning scope intersects the included set."""
        if not included_subtree:
            return True
        if self._sn_location_has_included(planning, included_subtree):
            return True
        return any(self._sn_location_has_included(store, included_subtree)
                   for store in stores)

    def _get_product_context(self):
        self.ensure_one()
        context = super()._get_product_context()
        if self.company_id:
            context['allowed_company_ids'] = [self.company_id.id]
        included = self._sn_included_subtree_for_company(self.company_id)
        context['sn_planning_included_location_ids'] = included.ids
        return context

    @api.model
    def _orderpoint_workshop_stores(self):
        """Map a stock location id to the workshop stores planned with it."""
        company_ids = self._sn_company_ids()
        companies = self.env['res.company'].sudo().browse(company_ids)
        included_by_company = self._sn_included_subtrees(companies)
        union_included = self.env['stock.location']
        for included in included_by_company.values():
            union_included |= included

        def included_for(location):
            company = location.warehouse_id.company_id or location.company_id
            if company and company.id in included_by_company:
                return included_by_company[company.id]
            return union_included

        workshops = self.env['sn.mrp.workshop'].search([
            ('component_location_id', '!=', False),
            ('company_id', 'in', company_ids),
        ])
        stores = workshops.component_location_id.filtered(
            lambda location: not location.replenish_location
            and (not location.company_id
                 or location.company_id.id in company_ids))
        # A manufacturing operation type takes the components from the store of
        # its workshop: the location is planned with the stock of its warehouse
        # even when the workshop registry does not list it.
        operations = self.env['stock.picking.type'].search([
            ('code', '=', 'mrp_operation'),
            ('default_location_src_id', '!=', False),
            ('company_id', 'in', company_ids + [False]),
        ])
        stores |= operations.default_location_src_id.filtered(
            lambda location: not location.replenish_location
            and (not location.company_id
                 or location.company_id.id in company_ids))
        stores = stores.filtered(
            lambda location: self._sn_location_has_included(
                location, included_for(location)))
        # Only the deepest stores are kept: the forecast of a parent location
        # already holds the stock of its sub-locations, summing both would
        # count the same quantity twice.
        stores = stores.filtered(lambda location: not location.parent_path or not any(
            other != location
            and (other.parent_path or '').startswith(location.parent_path)
            for other in stores))
        result = defaultdict(lambda: self.env['stock.location'])
        for store in stores:
            stock_location = store.warehouse_id.lot_stock_id
            if not stock_location or store == stock_location:
                continue
            if stock_location.parent_path and store.parent_path.startswith(
                    stock_location.parent_path):
                # Already inside the native scope, adding it would double count.
                continue
            result[stock_location.id] |= store
        return result

    @api.model
    def _sn_location_in_scope(self, location, planning, stores, included=None):
        """True when the location belongs to the planning scope of the rule."""
        if not location:
            return False
        if included is None:
            company = self.company_id[:1] or self.env.company
            included = self._sn_included_subtree_for_company(company)
        if not self._sn_location_included(location, included):
            return False
        if location == planning or location in stores:
            return True
        path = planning.parent_path or ''
        return bool(path) and (location.parent_path or '').startswith(path)

    def _sn_sale_orders_of(self, references, company=None):
        if 'sale.order' not in self.env or 'sale_ids' not in self.env['stock.reference']._fields:
            return None
        sales = references.sale_ids
        if company:
            sales = sales.filtered(
                lambda sale: not sale.company_id or sale.company_id == company)
        return sales

    def _sn_references_of_sales(self, sale_ids):
        """Stock references of the given sales, for a demand limited order."""
        if not sale_ids or 'sale.order' not in self.env:
            return self.env['stock.reference']
        sales = self.env['sale.order'].browse(sale_ids)
        if 'stock_reference_ids' not in sales._fields:
            return self.env['stock.reference']
        return sales.stock_reference_ids

    def _sn_production_plan_date(self, production):
        """Earliest daily plan day of the manufacturing order, if scheduled."""
        if 'x_mes_order_ids' in production._fields and production.x_mes_order_ids:
            plans = [date for date in production.x_mes_order_ids.mapped('date_plan') if date]
            if plans:
                return min(plans)
        return False

    def _sn_production_required_date(self, production):
        return self._sn_production_plan_date(production) or (
            production.date_start.date() if production.date_start else False)

    def _sn_production_sale(self, production):
        """Sales order that released the manufacturing order, when known.

        A manufacturing order released by a plan order keeps the sales order in
        its references; an order created before that link existed is resolved
        through the plan order carrying its origin.
        """
        if not production:
            return self.env['sale.order']
        if 'reference_ids' in production._fields:
            sales = self._sn_sale_orders_of(
                production.reference_ids, production.company_id)
            if sales:
                return sales[:1]
        plan = self.env['sn.mrp.plan'].sudo().search([
            ('name', '=', production.origin),
            ('company_id', '=', production.company_id.id),
            ('sale_order_id', '!=', False),
        ], limit=1)
        return plan.sale_order_id

    def _sn_move_sources(self, move):
        """Documents behind a pending move: sales orders and productions."""
        sales = None
        productions = self.env['mrp.production']
        if 'sale_line_id' in move._fields and move.sale_line_id:
            sales = move.sale_line_id.order_id
        reference_sales = self._sn_sale_orders_of(
            move.reference_ids, move.company_id)
        if reference_sales:
            sales = (sales or self.env['sale.order']) | reference_sales
        production = move.raw_material_production_id
        if production:
            productions |= production
            production_sales = self._sn_sale_orders_of(
                production.reference_ids, production.company_id)
            if not production_sales:
                production_sales = self._sn_production_sale(production)
            if production_sales:
                sales = (sales or self.env['sale.order']) | production_sales
        return sales, productions

    def _sn_move_required_date(self, move, productions):
        dates = []
        if 'sale_line_id' in move._fields and move.sale_line_id:
            line = move.sale_line_id
            date = line.sn_delivery_date if 'sn_delivery_date' in line._fields else False
            date = date or line.order_id.commitment_date
            if date:
                dates.append(date.date() if hasattr(date, 'date') else date)
        for production in productions:
            date = self._sn_production_required_date(production)
            if date:
                dates.append(date)
        if not dates and move.date:
            dates.append(move.date.date())
        return min(dates) if dates else False

    def _sn_collect_demand(self, today=False):
        """Pending demand and stockout simulation of the planning scope.

        The report aggregates a product and a location, which hides the
        documents behind the shortage. This method walks the pending moves
        touching the planning scope (the location subtree plus the workshop
        stores), resolves the sale orders and manufacturing orders of the
        outgoing moves, and simulates the stock level by date: the first date
        it goes negative is the date production stops.
        """
        today = today or fields.Date.context_today(self)
        result = {}
        if not self:
            return result
        stores_by_location = self._orderpoint_workshop_stores()
        included_by_company = self._sn_included_subtrees(self.company_id)
        scope_locations = self.location_id
        for stores in stores_by_location.values():
            scope_locations |= stores
        moves = self.env['stock.move'].search([
            ('product_id', 'in', self.product_id.ids),
            ('company_id', 'in', self.company_id.ids),
            ('state', 'in', ('waiting', 'confirmed', 'assigned', 'partially_available')),
            '|',
            ('location_id', 'child_of', scope_locations.ids),
            ('location_dest_id', 'child_of', scope_locations.ids),
        ])
        moves_by_product = defaultdict(list)
        for move in moves:
            moves_by_product[move.product_id.id].append(move)
        for orderpoint in self:
            planning = orderpoint.location_id
            stores = stores_by_location.get(planning.id, self.env['stock.location'])
            included = included_by_company.get(
                orderpoint.company_id.id, self.env['stock.location'])
            sales = None
            productions = self.env['mrp.production']
            required_dates = []
            plan_dates = []
            demand_qty = 0.0
            events = []
            for move in moves_by_product.get(orderpoint.product_id.id, []):
                if move.company_id != orderpoint.company_id:
                    continue
                location_in = self._sn_location_in_scope(
                    move.location_id, planning, stores, included)
                destination_in = self._sn_location_in_scope(
                    move.location_dest_id, planning, stores, included)
                if not location_in and not destination_in:
                    continue
                qty = move.uom_id._compute_quantity(
                    move.product_uom_qty, orderpoint.product_id.uom_id,
                    rounding_method='HALF-UP')
                move_date = move.date.date() if move.date else today
                if location_in and not destination_in:
                    events.append((move_date, -qty))
                    demand_qty += qty
                    move_sales, move_productions = orderpoint._sn_move_sources(move)
                    if move_sales:
                        sales = move_sales if sales is None else sales | move_sales
                    productions |= move_productions
                    date = orderpoint._sn_move_required_date(move, move_productions)
                    if date:
                        required_dates.append(date)
                    for production in move_productions:
                        plan = orderpoint._sn_production_plan_date(production)
                        if plan:
                            plan_dates.append(plan)
                elif destination_in and not location_in:
                    events.append((move_date, qty))
            balance = orderpoint.qty_on_hand
            stoppage_date = False
            stoppage_qty = 0.0
            if balance < 0:
                stoppage_date = today
                stoppage_qty = -balance
            below_min = balance < orderpoint.product_min_qty
            horizon = today + relativedelta.relativedelta(
                days=orderpoint.get_horizon_days() or 365)
            # A receipt and a consumption on the same day are read as the
            # receipt first, so a shortage is only reported once the supply
            # planned for that day is in.
            for move_date, delta in sorted(events, key=lambda item: (item[0], -item[1])):
                if move_date > horizon:
                    break
                balance += delta
                if balance < orderpoint.product_min_qty:
                    below_min = True
                if balance < 0:
                    if not stoppage_date:
                        stoppage_date = move_date
                    stoppage_qty = max(stoppage_qty, -balance)
            lead_days = int(orderpoint.lead_days or 0)
            if stoppage_date and stoppage_date <= today + relativedelta.relativedelta(days=lead_days):
                risk_level = 'critical'
            elif stoppage_date or below_min:
                risk_level = 'warning'
            else:
                risk_level = 'none'
            sale_names = list(dict.fromkeys(sales.sorted('name').mapped('name'))) if sales else []
            mo_names = list(dict.fromkeys(productions.sorted('name').mapped('name')))
            contracts = []
            customers = []
            supply_numbers = []
            asset_numbers = []
            for sale in (sales.sorted('name') if sales else []):
                if 'contract_number' in sale._fields and sale.contract_number:
                    contracts.append(sale.contract_number)
                else:
                    contracts.append(sale.name)
                customers.append(sale.partner_id.name or '')
                if 'sn_supply_order_number' in sale._fields and sale.sn_supply_order_number:
                    supply_numbers.append(sale.sn_supply_order_number)
                if 'sn_asset_number' in sale._fields and sale.sn_asset_number:
                    asset_numbers.append(sale.sn_asset_number)
            result[orderpoint.id] = {
                'sn_demand_sale_orders': ', '.join(sale_names) or False,
                'sn_demand_contracts': ', '.join(dict.fromkeys(contracts)) or False,
                'sn_demand_customers': ', '.join(dict.fromkeys(customers)) or False,
                'sn_demand_mos': ', '.join(mo_names) or False,
                'sn_demand_qty': demand_qty,
                'sn_required_date': min(required_dates) if required_dates else False,
                'sn_planned_date': min(plan_dates) if plan_dates else False,
                'sn_stoppage_date': stoppage_date,
                'sn_stoppage_qty': stoppage_qty,
                'sn_risk_level': risk_level,
                'sn_source_count': len(sale_names) + len(mo_names),
                'sn_has_sale_demand': bool(sales),
                'sn_has_mo_demand': bool(productions),
                'sale_ids': sales.ids if sales else [],
                'mo_ids': productions.ids,
                'supply_numbers': ', '.join(dict.fromkeys(supply_numbers)),
                'asset_numbers': ', '.join(dict.fromkeys(asset_numbers)),
            }
        return result

    @api.depends(
        'product_id',
        'location_id',
        'product_min_qty',
        'product_max_qty',
        'product_id.stock_move_ids.date',
        'product_id.stock_move_ids.state',
        'product_id.stock_move_ids.product_uom_qty',
        'product_id.stock_move_ids.location_id',
        'product_id.stock_move_ids.location_dest_id',
        'product_id.stock_move_ids.reference_ids',
        'product_id.stock_move_ids.raw_material_production_id',
        'company_id.horizon_days',
        'company_id.sn_planning_location_scheme_id.excluded_location_ids',
    )
    def _compute_sn_demand(self):
        defaults = {
            'sn_demand_sale_orders': False,
            'sn_demand_contracts': False,
            'sn_demand_customers': False,
            'sn_demand_mos': False,
            'sn_demand_qty': 0.0,
            'sn_required_date': False,
            'sn_planned_date': False,
            'sn_stoppage_date': False,
            'sn_stoppage_qty': 0.0,
            'sn_risk_level': 'none',
            'sn_source_count': 0,
            'sn_has_sale_demand': False,
            'sn_has_mo_demand': False,
        }
        for orderpoint in self:
            for name, value in defaults.items():
                setattr(orderpoint, name, value)
        orderpoints = self.filtered(lambda o: o.product_id and o.location_id)
        if not orderpoints:
            return
        for orderpoint_id, values in orderpoints._sn_collect_demand().items():
            orderpoint = self.browse(orderpoint_id)
            for name in defaults:
                if name in values:
                    setattr(orderpoint, name, values[name])

    def _sn_get_demand_sources(self):
        """Snapshot of the demand documents, forwarded to the generated documents."""
        self.ensure_one()
        values = self._sn_collect_demand().get(self.id) or {}
        return {
            'sale_ids': values.get('sale_ids') or [],
            'mo_ids': values.get('mo_ids') or [],
            'required_date': values.get('sn_required_date') or False,
            'contracts': values.get('sn_demand_contracts') or '',
            'customers': values.get('sn_demand_customers') or '',
            'supply_numbers': values.get('supply_numbers') or '',
            'asset_numbers': values.get('asset_numbers') or '',
        }

    def _sn_demand_moves(self):
        """Pending moves leaving the planning scope, for the demand drill-down."""
        self.ensure_one()
        stores = self._orderpoint_workshop_stores().get(
            self.location_id.id, self.env['stock.location'])
        included = self._sn_included_subtree_for_company(self.company_id)
        moves = self.env['stock.move'].search([
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('waiting', 'confirmed', 'assigned', 'partially_available')),
            ('location_id', 'child_of', (self.location_id | stores).ids),
        ])
        return moves.filtered(lambda move: (
            self._sn_location_in_scope(
                move.location_id, self.location_id, stores, included)
            and not self._sn_location_in_scope(
                move.location_dest_id, self.location_id, stores, included)))

    def action_sn_open_demand(self):
        self.ensure_one()
        moves = self._sn_demand_moves()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_demand_stock_move')
        action['domain'] = [('id', 'in', moves.ids)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def _sn_demand_row_vals(self, stock_build_lines=None):
        """Split the shortage of this rule into one row per demand document.

        A delivery belongs to a sale order line, a workshop store consumption
        belongs to a manufacturing order; both are one row. The quantity to
        order is then shared over the rows, earliest required date first, which
        is the quantity the purchasing clerk can commit to that document.

        A stock build order is a demand document too, but it carries no stock
        move: its quantity is planned against the same stock as the documents
        of the sales orders and the manufacturing orders. The rows of a rule
        covered by a stock build order are therefore allocated over the stock
        and the planned supply actually available, earliest required date
        first, instead of over the quantity to order of the rule.
        """
        self.ensure_one()
        rows = {}
        for move in self._sn_demand_moves():
            sales, productions = self._sn_move_sources(move)
            sale_line = move.sale_line_id if (
                'sale_line_id' in move._fields and move.sale_line_id) else None
            production = move.raw_material_production_id
            if sale_line:
                key = ('sale_line', sale_line.id)
                sale = sale_line.order_id
            elif production:
                key = ('production', production.id)
                sale = sales[:1] if sales else None
            elif sales:
                key = ('sale', sales[0].id)
                sale = sales[0]
            else:
                key = ('move', move.id)
                sale = None
            row = rows.setdefault(key, {
                'company_id': self.company_id.id,
                'product_id': self.product_id.id,
                'location_id': self.location_id.id,
                'orderpoint_id': self.id,
                'source_type': 'sale' if sale_line else (
                    'production' if production else ('sale' if sale else 'other')),
                'sale_order_id': sale.id if sale else False,
                'sale_line_id': sale_line.id if sale_line else False,
                'partner_id': sale.partner_id.id if sale else False,
                'production_id': production.id if production else False,
                'required_date': False,
                'plan_date': False,
                'demand_qty': 0.0,
                'move_ids': [],
            })
            if sale:
                if 'contract_number' in sale._fields and sale.contract_number:
                    row['contract_number'] = sale.contract_number
                else:
                    row['contract_number'] = sale.name
                if 'sn_supply_order_number' in sale._fields:
                    row['supply_order_number'] = sale.sn_supply_order_number or False
                if 'sn_asset_number' in sale._fields:
                    row['asset_number'] = sale.sn_asset_number or False
            row['demand_qty'] += move.uom_id._compute_quantity(
                move.product_uom_qty, self.product_id.uom_id,
                rounding_method='HALF-UP')
            row['move_ids'].append(move.id)
            date = self._sn_move_required_date(move, productions)
            if date and (not row['required_date'] or date < row['required_date']):
                row['required_date'] = date
            if production:
                plan = self._sn_production_plan_date(production)
                if plan and (not row['plan_date'] or plan < row['plan_date']):
                    row['plan_date'] = plan
        rows = list(rows.values())
        if stock_build_lines:
            rows.extend(
                self._sn_stock_build_row_vals(line) for line in stock_build_lines)
            rows.sort(key=self._sn_row_sort_key)
            available = self._sn_pool_availability(rows)
            for row in rows:
                covered = min(row['demand_qty'], max(available, 0.0))
                available -= covered
                row['suggested_qty'] = max(row['demand_qty'] - covered, 0.0)
                self._sn_fill_row_display(row)
            return rows
        rows.sort(key=self._sn_row_sort_key)
        remaining = max(self.qty_to_order, 0.0)
        for row in rows:
            row['ordered_qty'] = self._sn_row_ordered_qty(row)
            open_qty = max(row['demand_qty'] - row['ordered_qty'], 0.0)
            suggested = min(open_qty, remaining) if remaining > 0 else 0.0
            row['suggested_qty'] = suggested
            remaining -= suggested
            self._sn_fill_row_display(row)
        return rows

    def _sn_row_sort_key(self, row):
        return (not row['required_date'],
                row['required_date'] or fields.Date.context_today(self))

    def _sn_fill_row_display(self, row):
        row['on_hand'] = self.qty_on_hand
        row['forecast'] = self.qty_forecast
        row['risk_level'] = self.sn_risk_level
        row['stoppage_date'] = self.sn_stoppage_date
        row['move_ids'] = [Command.set(row['move_ids'])]

    def _sn_stock_build_row_vals(self, line):
        """Demand row of a stock build order line, which has no stock move."""
        self.ensure_one()
        return {
            'company_id': self.company_id.id,
            'product_id': self.product_id.id,
            'location_id': self.location_id.id,
            'orderpoint_id': self.id,
            'source_type': 'stock_build',
            'stock_build_id': line.order_id.id,
            'stock_build_line_id': line.id,
            'required_date': line.required_date or line.order_id.date,
            'demand_qty': line.product_qty,
            'ordered_qty': 0.0,
            'suggested_qty': 0.0,
            'move_ids': [],
        }

    def _sn_pool_availability(self, rows):
        """Stock, incoming and planned supply shared by the rows of the pool.

        The forecast of the planned locations already nets every pending
        outgoing move, the moves of the demand rows included, and the receipt
        of a manufacturing order released by a plan order. The outgoing demand
        is added back so the pool starts from the gross supply, and the open
        plan orders, which no move reports, are added as well: a receipt
        released by a plan and the remaining quantity of that plan never count
        the same quantity twice.
        """
        self.ensure_one()
        included = self._sn_included_subtree_for_company(self.company_id)
        stores = self._orderpoint_workshop_stores().get(
            self.location_id.id, self.env['stock.location'])
        if not self._sn_planning_scope_included(
                self.location_id, stores, included):
            return 0.0
        seen = self.env['stock.location']
        available = 0.0
        for location in self.location_id | stores:
            if not location or location in seen or not self._sn_location_has_included(
                    location, included):
                continue
            seen |= location
            product_context = dict(self._get_product_context(), location=location.id)
            available += self.product_id.with_context(
                **product_context).virtual_available
        available += sum(
            row['demand_qty'] for row in rows if row.get('move_ids'))
        plans = self.env['sn.mrp.plan'].search([
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'partial')),
            '|', ('location_id', '=', self.location_id.id),
            ('location_id', '=', False),
        ])
        available += sum(plans.mapped('remaining_qty'))
        return available

    def _sn_row_ordered_qty(self, row):
        """Quantity already ordered for one demand row.

        A row ordered through its own button leaves the demand open (the
        delivery move still waits) while the quantity to order drops. Matching
        the open request and purchase lines on the row document keeps the
        suggestion at zero instead of offering the same quantity again.
        """
        total = 0.0
        document = row.get('sale_order_id')
        production = row.get('production_id')
        if not document and not production:
            return total
        PoLine = self.env['purchase.order.line'] if 'purchase.order.line' in self.env else None
        if PoLine is not None and 'sn_sale_order_ids' in PoLine._fields:
            domain = [
                ('orderpoint_id', '=', self.id),
                ('company_id', '=', self.company_id.id),
                ('state', 'in', ('draft', 'sent', 'to approve', 'purchase')),
            ]
            if document:
                domain.append(('sn_sale_order_ids', 'in', [document]))
            else:
                domain.append(('sn_mo_ids', 'in', [production]))
            for line in PoLine.search(domain):
                qty = line.uom_id._compute_quantity(
                    line.product_qty - line.qty_received,
                    self.product_id.uom_id, rounding_method='HALF-UP')
                total += max(qty, 0.0)
        RequestLine = self.env['purchase.request.line'] if 'purchase.request.line' in self.env else None
        if RequestLine is not None and 'sn_sale_order_ids' in RequestLine._fields:
            domain = [
                ('orderpoint_id', '=', self.id),
                ('request_id.company_id', '=', self.company_id.id),
                ('request_id.state', 'not in', ('cancel', 'rejected')),
                ('purchase_state', '=', False),
            ]
            if document:
                domain.append(('sn_sale_order_ids', 'in', [document]))
            else:
                domain.append(('sn_mo_ids', 'in', [production]))
            for line in RequestLine.search(domain):
                qty = line.product_uom_id._compute_quantity(
                    line.product_qty - line.purchased_qty,
                    self.product_id.uom_id, rounding_method='HALF-UP')
                total += max(qty, 0.0)
        total += self._sn_planned_qty(row)
        return total

    def _sn_planned_qty(self, row):
        """Quantity already covered by plan orders and by the orders they released.

        The shortage of a demand stays open until the supply is done, while the
        suggested quantity drops: the plan orders of the document and the
        manufacturing orders they released must not be offered again.
        """
        total = 0.0
        document = row.get('sale_order_id')
        production = row.get('production_id')
        if not document and not production:
            return total
        plans = self.env['sn.mrp.plan'].search([
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
            '|', ('location_id', '=', self.location_id.id), ('location_id', '=', False),
        ])
        for plan in plans:
            if plan.state not in ('draft', 'confirmed', 'partial'):
                continue
            share = plan._sn_document_share(sale_id=document) if document else 0.0
            if not share and production:
                share = plan._sn_document_share(production_id=production)
            total += share
        plans_by_name = {plan.name: plan for plan in plans}
        productions = self.env['mrp.production'].search([
            ('product_id', '=', self.product_id.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'progress', 'to_close')),
            ('origin', '=like', 'MRP%'),
        ])
        for production_order in productions:
            released = plans_by_name.get(production_order.origin)
            if document:
                covered = document in production_order.reference_ids.sale_ids.ids or (
                    released and released.sale_order_id.id == document)
            else:
                covered = bool(released and released.production_id.id == production)
            if not covered:
                continue
            qty = production_order.uom_id._compute_quantity(
                production_order.product_qty - production_order.qty_produced,
                self.product_id.uom_id, rounding_method='HALF-UP')
            total += max(qty, 0.0)
        return total

    def action_sn_open_demand_split(self):
        """Open the shortage of this rule, one row per demand document."""
        self.ensure_one()
        self.env['sn.replenishment.demand']._refresh_demands(self.company_id)
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_replenishment_demand')
        action['domain'] = [('orderpoint_id', '=', self.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    @api.model
    def _get_orderpoint_action(self):
        """Replenishment report, workshop stores planned with the stock."""
        def is_parent_path_in(resupply_loc, path_dict, record_loc):
            return record_loc and resupply_loc.parent_path in path_dict.get(record_loc, '')

        stores_by_location = self._orderpoint_workshop_stores()
        stock_by_store_id = {
            store.id: stock_location_id
            for stock_location_id, stores in stores_by_location.items()
            for store in stores
        }
        company_ids = self._sn_company_ids()
        companies = self.env['res.company'].sudo().browse(company_ids)
        included_by_company = self._sn_included_subtrees(companies)
        union_included = self.env['stock.location']
        for included in included_by_company.values():
            union_included |= included

        def included_for(location):
            company = location.company_id
            if company and company.id in included_by_company:
                return included_by_company[company.id]
            return union_included

        def in_scope(resupply_loc, path_dict, record_loc):
            """True when the record belongs to the planning scope of the location."""
            if not record_loc:
                return False
            if not self._sn_location_included(
                    record_loc, included_for(resupply_loc)):
                return False
            if is_parent_path_in(resupply_loc, path_dict, record_loc):
                return True
            record_id = getattr(record_loc, 'id', record_loc)
            return stock_by_store_id.get(record_id) == resupply_loc.id

        action = self.env["ir.actions.actions"]._for_xml_id("stock.action_orderpoint_replenish")
        action['context'] = self.env.context
        allowed_product_company_ids = set(company_ids)
        for company in self.env['res.company'].sudo().browse(company_ids):
            allowed_product_company_ids.update(
                int(part) for part in (company.parent_path or '').split('/')
                if part)
        # Search also with archived ones to avoid to trigger product_location_check SQL constraints later
        orderpoints = self.env['stock.warehouse.orderpoint'].with_context(
            active_test=False).search([('company_id', 'in', company_ids)])
        # Remove previous automatically created orderpoint that has been refilled.
        orderpoints_removed = orderpoints._unlink_processed_orderpoints()
        orderpoints = orderpoints - orderpoints_removed
        if self.env.context.get('force_orderpoint_recompute', False):
            orderpoints._compute_qty_to_order_computed()
            orderpoints._compute_deadline_date()
        to_refill = defaultdict(float)
        all_product_ids = self._get_orderpoint_products().filtered(
            lambda product: not product.company_id
            or product.company_id.id in allowed_product_company_ids)
        all_replenish_location_ids = self._get_orderpoint_locations().filtered(
            lambda location: (
                (not location.company_id
                 or location.company_id.id in company_ids)
                and (
                    self._sn_location_has_included(
                        location, included_for(location))
                    or bool(stores_by_location.get(location.id)))))
        ploc_per_day = defaultdict(set)

        Move = self.env['stock.move'].with_context(active_test=False)
        Quant = self.env['stock.quant'].with_context(active_test=False)
        # The domain has to reach the workshop stores as well: otherwise their
        # moves and quants are never read and the scope below is applied to
        # records that were already filtered out.
        scope_location_ids = all_replenish_location_ids
        for stores in stores_by_location.values():
            scope_location_ids |= stores
        domain_quant, domain_move_in_loc, domain_move_out_loc, __, __ = all_product_ids._get_domain_locations_new(scope_location_ids.ids)
        domain_state = Domain('state', 'in', ('waiting', 'confirmed', 'assigned', 'partially_available'))
        domain_product = Domain('product_id', 'in', all_product_ids.ids)

        domain_quant = Domain.AND((domain_product, domain_quant, Domain(
            'company_id', 'in', company_ids + [False])))
        domain_move_in = Domain.AND((domain_product, domain_state, domain_move_in_loc, Domain(
            'company_id', 'in', company_ids)))
        domain_move_out = Domain.AND((domain_product, domain_state, domain_move_out_loc, Domain(
            'company_id', 'in', company_ids)))

        moves_in = defaultdict(list)
        for item in Move._read_group(domain_move_in, ['product_id', 'location_dest_id', 'forecasted_location_id'], ['product_qty:sum']):
            moves_in[item[0]].append((item[1], item[2], item[3]))

        moves_out = defaultdict(list)
        for item in Move._read_group(domain_move_out, ['product_id', 'location_id'], ['product_qty:sum']):
            moves_out[item[0]].append((item[1], item[2]))

        quants = defaultdict(list)
        for item in Quant._read_group(domain_quant, ['product_id', 'location_id'], ['quantity:sum']):
            quants[item[0]].append((item[1], item[2]))

        path = {loc: loc.parent_path for loc in self.env['stock.location'].with_context(active_test=False).search([('id', 'child_of', all_replenish_location_ids.ids), ('company_id', 'in', company_ids + [False])])}
        for loc in all_replenish_location_ids:
            for product in all_product_ids:
                qty_available = sum(q[1] for q in quants.get(product, [(0, 0)]) if in_scope(loc, path, q[0]))
                incoming_qty = sum(m[2] for m in moves_in.get(product, [(0, 0, 0)]) if in_scope(loc, path, m[0]) or in_scope(loc, path, m[1]))
                outgoing_qty = sum(m[1] for m in moves_out.get(product, [(0, 0)]) if in_scope(loc, path, m[0]))
                if product.uom_id.compare(qty_available + incoming_qty - outgoing_qty, 0) < 0:
                    # group product by lead_days and location in order to read virtual_available
                    # in batch
                    rules = product._get_rules_from_location(loc)
                    lead_days = rules._get_lead_days(product, bypass_delay_description=True)[0]
                    ploc_per_day[lead_days['total_delay'] + lead_days['horizon_time'], loc].add(product.id)

        # recompute virtual_available with lead days, stores included
        today = fields.Datetime.now().replace(hour=23, minute=59, second=59)
        product_ids = set()
        location_ids = set()
        for (days, loc), prod_ids in ploc_per_day.items():
            products = self.env['product.product'].browse(prod_ids)
            to_date = today + relativedelta.relativedelta(days=days)
            location_company_ids = [loc.company_id.id] if loc.company_id else company_ids
            included_ids = included_for(loc).ids
            qties = products.with_context(
                allowed_company_ids=location_company_ids,
                location=loc.id,
                to_date=to_date,
                sn_planning_included_location_ids=included_ids,
            ).read(['virtual_available'])
            for store in stores_by_location.get(loc.id, self.env['stock.location']):
                store_qties = products.with_context(
                    allowed_company_ids=location_company_ids,
                    location=store.id,
                    to_date=to_date,
                    sn_planning_included_location_ids=included_ids,
                ).read(['virtual_available'])
                for qty, store_qty in zip(qties, store_qties):
                    qty['virtual_available'] += store_qty['virtual_available']
            for (product, qty) in zip(products, qties):
                if product.uom_id.compare(qty['virtual_available'], 0) < 0:
                    to_refill[(qty['id'], loc.id)] = qty['virtual_available']
                    product_ids.add(qty['id'])
                    location_ids.add(loc.id)
            products.invalidate_recordset()
        if not to_refill:
            return action

        # Remove incoming quantity from other origin than moves (e.g RFQ)
        product_ids = list(product_ids)
        location_ids = list(location_ids)
        qty_by_product_loc = self.env['product.product'].browse(product_ids)._get_quantity_in_progress(location_ids=location_ids)[0]
        rounding = self.env['decimal.precision'].precision_get('Product Unit')
        # Group orderpoint by product-location
        orderpoint_by_product_location = self.env['stock.warehouse.orderpoint']._read_group(
            [('id', 'in', orderpoints.ids), ('product_id', 'in', product_ids)],
            ['product_id', 'location_id'],
            ['id:recordset'])
        orderpoint_by_product_location = {
            (product.id, location.id): orderpoint.qty_to_order
            for product, location, orderpoint in orderpoint_by_product_location
        }
        for (product, location), product_qty in to_refill.items():
            qty_in_progress = qty_by_product_loc.get((product, location)) or 0.0
            qty_in_progress += orderpoint_by_product_location.get((product, location), 0.0)
            # Add qty to order for other orderpoint under this location.
            if not qty_in_progress:
                continue
            to_refill[(product, location)] = product_qty + qty_in_progress
        to_refill = {k: v for k, v in to_refill.items() if float_compare(
            v, 0.0, precision_digits=rounding) < 0.0}

        # With archived ones to avoid `product_location_check` SQL constraints
        orderpoint_by_product_location = self.env['stock.warehouse.orderpoint'].with_context(active_test=False)._read_group(
            [('id', 'in', orderpoints.ids), ('product_id', 'in', product_ids)],
            ['product_id', 'location_id'],
            ['id:recordset'])
        orderpoint_by_product_location = {
            (product.id, location.id): orderpoint
            for product, location, orderpoint in orderpoint_by_product_location
        }

        values_by_company = defaultdict(list)
        for (product, location_id), product_qty in to_refill.items():
            orderpoint = orderpoint_by_product_location.get((product, location_id))
            if orderpoint:
                orderpoint.qty_forecast += product_qty
            else:
                orderpoint_values = self.env['stock.warehouse.orderpoint']._get_orderpoint_values(product, location_id)
                location = self.env['stock.location'].browse(location_id)
                orderpoint_values.update({
                    'name': _('Replenishment Report'),
                    'warehouse_id': location.warehouse_id.id or self.env['stock.warehouse'].search([('company_id', '=', location.company_id.id)], limit=1).id,
                    'company_id': location.company_id.id or self.env.company.id,
                })
                values_by_company[orderpoint_values['company_id']].append(
                    orderpoint_values)

        Orderpoint = self.env['stock.warehouse.orderpoint'].with_user(SUPERUSER_ID)
        for company_id, orderpoint_values_list in values_by_company.items():
            Orderpoint.with_context(
                allowed_company_ids=[company_id]).create(orderpoint_values_list)
        return action

    @api.depends('company_id.sn_planning_location_scheme_id.excluded_location_ids')
    @api.depends_context('sn_planning_included_location_ids')
    def _compute_qty(self):
        """Expose the same scope as the replenishment report on the report columns."""
        super()._compute_qty()
        stores_by_location = self._orderpoint_workshop_stores()
        included_by_company = self._sn_included_subtrees(self.company_id)
        for orderpoint in self:
            if not orderpoint.product_id or not orderpoint.location_id:
                continue
            included = included_by_company.get(
                orderpoint.company_id.id, self.env['stock.location'])
            stores = stores_by_location.get(orderpoint.location_id.id)
            if not self._sn_planning_scope_included(
                    orderpoint.location_id, stores or self.env['stock.location'],
                    included):
                orderpoint.qty_on_hand = 0.0
                orderpoint.qty_forecast = 0.0
                continue
            if not stores:
                continue
            context = orderpoint._get_product_context()
            product = orderpoint.product_id
            for store in stores:
                if not self._sn_location_has_included(store, included):
                    continue
                store_product = product.with_context(**{**context, 'location': store.id})
                orderpoint.qty_on_hand += store_product.qty_available
                orderpoint.qty_forecast += store_product.virtual_available

    @api.depends('company_id.sn_planning_location_scheme_id.excluded_location_ids')
    def _compute_qty_to_order_computed(self):
        return super()._compute_qty_to_order_computed()

    def _get_qty_to_order(self, qty_in_progress_by_orderpoint=None):
        """Native quantity to order, with the workshop stores in the visibility forecast."""
        self.ensure_one()
        included = self._sn_included_subtree_for_company(self.company_id)
        stores = self._orderpoint_workshop_stores().get(self.location_id.id)
        if not self._sn_planning_scope_included(
                self.location_id, stores or self.env['stock.location'], included):
            return 0.0
        if not stores:
            return super()._get_qty_to_order(qty_in_progress_by_orderpoint)
        qty_to_order = 0.0
        qty_in_progress_by_orderpoint = qty_in_progress_by_orderpoint or {}
        qty_in_progress = qty_in_progress_by_orderpoint.get(self.id)
        if qty_in_progress is None:
            qty_in_progress = self._quantity_in_progress()[self.id]
        if self.uom_id.compare(self.qty_forecast, self.product_min_qty) < 0:
            product_context = self._get_product_context()
            qty_forecast_with_visibility = self.product_id.with_context(
                product_context).read(['virtual_available'])[0]['virtual_available'] + qty_in_progress
            for store in stores:
                if not self._sn_location_has_included(store, included):
                    continue
                qty_forecast_with_visibility += self.product_id.with_context(
                    **{**product_context, 'location': store.id},
                ).read(['virtual_available'])[0]['virtual_available']
            qty_to_order = max(self.product_min_qty, self.product_max_qty) - qty_forecast_with_visibility
            qty_to_order = max(self._get_multiple_rounded_qty(qty_to_order), 0.0)
        return qty_to_order

    def _quantity_in_progress(self):
        """Planned supply, so a new calculation does not order it again."""
        res = super()._quantity_in_progress()
        if not self:
            return res
        stores_by_location = self._orderpoint_workshop_stores()
        plans = self.env['sn.mrp.plan'].search([
            ('company_id', 'in', self.company_id.ids),
            ('state', 'in', ('draft', 'confirmed', 'partial')),
        ])
        productions = self.env['mrp.production'].search([
            ('company_id', 'in', self.company_id.ids),
            ('state', 'in', ('draft', 'confirmed', 'progress', 'to_close')),
            ('origin', '=like', 'MRP%'),
        ])
        for orderpoint in self:
            qty = orderpoint._sn_plan_supply_qty(
                stores_by_location, plans, productions)
            if not qty:
                continue
            qty = orderpoint.product_id.uom_id._compute_quantity(
                qty, orderpoint.uom_id, round=False)
            res[orderpoint.id] += qty
        return res

    def _sn_plan_supply_qty(self, stores_by_location, plans, productions):
        """Supply already planned by plan orders and by the orders they released.

        An open plan order and the manufacturing orders it released hold the
        quantity of their material: the quantity to order of the rule drops so
        the next calculation does not plan it again. A manufacturing order
        whose finished move already lands in the planned scope is read from the
        forecast and is left out here.
        """
        self.ensure_one()
        included = self._sn_included_subtree_for_company(self.company_id)
        stores = stores_by_location.get(
            self.location_id.id, self.env['stock.location'])
        if not self._sn_planning_scope_included(
                self.location_id, stores, included):
            return 0.0
        qty = 0.0
        for plan in plans:
            if plan.company_id != self.company_id:
                continue
            if plan.product_id != self.product_id:
                continue
            if plan.location_id and not self._sn_location_has_included(
                    plan.location_id, included):
                continue
            if plan.location_id and plan.location_id != self.location_id:
                continue
            qty += plan.remaining_qty
        for production in productions:
            if production.company_id != self.company_id:
                continue
            if production.product_id != self.product_id:
                continue
            if production.state == 'draft' and production.orderpoint_id == self:
                # Already counted by the manufacturing replenishment.
                continue
            destination = production.move_finished_ids[:1].location_dest_id
            if destination and not self._sn_location_has_included(
                    destination, included):
                continue
            if destination and self._sn_location_in_scope(
                    destination, self.location_id, stores, included):
                continue
            qty += production.uom_id._compute_quantity(
                production.product_qty - production.qty_produced,
                self.product_id.uom_id, round=False)
        return qty

    def _sn_stock_build_rules(self):
        """Rules still needed by a confirmed stock build order."""
        return self.env['sn.stock.build.line'].sudo().search([
            ('order_id.state', '=', 'confirmed'),
            ('orderpoint_id', 'in', self.ids),
            ('company_id', 'in', self.company_id.ids or self._sn_company_ids()),
        ]).orderpoint_id

    def unlink(self):
        """Keep the rules the products of an open stock build order use."""
        keep = self._sn_stock_build_rules()
        if keep:
            self -= keep
        if not self:
            return True
        companies = self.mapped('company_id')
        res = super().unlink()
        self.env['sn.replenishment.demand']._mark_stale(companies)
        return res

    @api.autovacuum
    def _unlink_processed_orderpoints(self):
        """The automatic clean-up leaves the stock build rules alone."""
        company_ids = self._sn_company_ids()
        keep = self.env['sn.stock.build.line'].sudo().search([
            ('order_id.state', '=', 'confirmed'),
            ('orderpoint_id', '!=', False),
            ('company_id', 'in', company_ids),
        ]).orderpoint_id
        domain = Domain([
            ('create_uid', '=', SUPERUSER_ID),
            ('trigger', '=', 'manual'),
            ('company_id', 'in', company_ids),
        ])
        if self.ids:
            domain &= Domain('id', 'in', self.ids)
        candidates = self.env['stock.warehouse.orderpoint'].with_context(
            active_test=False).search(domain) - keep
        if not candidates:
            return self.env['stock.warehouse.orderpoint']
        return super(StockWarehouseOrderpoint, candidates)._unlink_processed_orderpoints()

    def _sn_prepare_subcontract_procurement(self, values):
        """Route a subcontracting replenishment through the official buy rule.

        A subcontracting product must not fall back to the Manufacture route
        (which only matches normal BoMs and creates an internal manufacturing
        order). The procurement is routed to the Buy rule of the subcontractor
        so the purchase order and the official subcontracting manufacturing
        order are generated by Odoo's standard flow.
        """
        self.ensure_one()
        bom = self.env['mrp.bom']._sn_subcontract_bom_for(
            self.product_id, self.company_id)
        if not bom:
            return values
        subcontractor = self._sn_subcontractor_of_bom(bom)
        if not subcontractor:
            raise UserError(_(
                'Product %(product)s has a subcontracting bill of materials '
                'without a subcontractor: set one on the bill of materials.',
                product=self.product_id.display_name))
        seller = self._sn_subcontractor_seller(subcontractor)
        if not seller:
            raise UserError(_(
                'Product %(product)s has no vendor price for the subcontractor '
                '%(subcontractor)s: add it to the vendor pricelist.',
                product=self.product_id.display_name,
                subcontractor=subcontractor.display_name))
        rule = self.env['stock.rule'].sudo().search([
            ('action', '=', 'buy'),
            ('active', '=', True),
            '|', ('company_id', '=', False), ('company_id', '=', self.company_id.id),
            '|', ('warehouse_id', '=', False),
            ('warehouse_id', '=', self.warehouse_id.id),
        ], order='warehouse_id desc, sequence, id', limit=1)
        if rule:
            values['route_ids'] = rule.route_id
        values['supplierinfo_id'] = seller
        values['sn_subcontractor_id'] = subcontractor.id
        return values

    def _sn_subcontractor_of_bom(self, bom):
        self.ensure_one()
        product = self.product_id.with_company(self.company_id)
        sellers = product.seller_ids.filtered(
            lambda seller: seller.partner_id in bom.subcontractor_ids
            and (not seller.company_id or seller.company_id == self.company_id)
            and (not seller.partner_id.company_id
                 or seller.partner_id.company_id == self.company_id))
        if sellers:
            return sellers[:1].partner_id
        return bom.subcontractor_ids[:1]

    def _sn_subcontractor_seller(self, subcontractor):
        self.ensure_one()
        product = self.product_id.with_company(self.company_id)
        # 20.0: _select_seller returns the seller info dict.
        seller = product._select_seller(
            partner_id=subcontractor, quantity=self.qty_to_order or 0.0).get(
                'supplierinfo') or self.env['product.supplierinfo']
        if seller:
            return seller
        return product.seller_ids.filtered(
            lambda item: item.partner_id == subcontractor
            and (not item.company_id or item.company_id == self.company_id)
            and (not item.partner_id.company_id
                 or item.partner_id.company_id == self.company_id))[:1]

    def _prepare_procurement_values(self, date=False):
        """Forward the sale references of the shortage to the generated documents.

        The native hook only fills ``reference_ids`` when the scheduler passes
        an ``origins`` context, so an order launched by hand from the
        replenishment report loses the link back to the sale orders that
        created the demand. The outgoing moves of the planned scope still carry
        those references: forward them so the RFQ and the manufacturing order
        show their source sales orders.

        The same shortage is snapshotted as plain values for the purchase
        request and purchase order lines: the orderpoint procurement is a make
        to stock procurement and carries no downstream move, so the purchasing
        documents cannot rebuild the source after the fact.
        """
        values = super()._prepare_procurement_values(date=date)
        self._sn_prepare_subcontract_procurement(values)
        # A replenishment launched from one demand row carries the source of
        # that row only: the generated document must name its own sale order or
        # production order, not every document of the shortage.
        override = self.env.context.get('sn_demand_source_override')
        if override:
            sources = override
            values['reference_ids'] = self._sn_references_of_sales(
                sources.get('sale_ids') or [])
        else:
            references = values.get('reference_ids') or self.env['stock.reference']
            values['reference_ids'] = references | self._sn_get_sale_references()
            sources = self._sn_get_demand_sources()
        values.update({
            'sn_source_sale_ids': sources['sale_ids'],
            'sn_source_mo_ids': sources['mo_ids'],
            'sn_source_required_date': sources['required_date'],
            'sn_source_contracts': sources['contracts'],
            'sn_source_customers': sources['customers'],
            'sn_source_supply_numbers': sources['supply_numbers'],
            'sn_source_asset_numbers': sources['asset_numbers'],
        })
        return values

    def _sn_get_sale_references(self):
        """Sale references of the outgoing moves consuming the planned stock."""
        self.ensure_one()
        if 'sale_ids' not in self.env['stock.reference']._fields:
            return self.env['stock.reference']
        moves = self._sn_demand_moves().filtered(lambda move: move.reference_ids)
        return moves.reference_ids.filtered('sale_ids')
