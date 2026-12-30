from collections import defaultdict

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command


class SnMrpComputeWizard(models.TransientModel):
    """Build the plan orders of a replenishment calculation."""

    _name = 'sn.mrp.compute.wizard'
    _description = 'Replenishment Calculation'

    # A bill of materials never needs more levels: the guard only stops a
    # circular structure from looping forever.
    _MAX_BOM_LEVEL = 10

    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )
    location_scheme_id = fields.Many2one(
        comodel_name='sn.planning.location.scheme',
        string='Location Scheme',
        domain="[('company_id', '=', company_id)]",
        default=lambda self: self._default_location_scheme_id(),
        help='Locations left out of this calculation. Without a scheme every '
             'planning location takes part.',
    )
    sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        string='Sales Orders',
        domain="[('state', '=', 'sale'), ('company_id', '=', company_id)]",
        help='Sales orders to calculate, when the scope is a selection of them.',
    )
    sale_line_ids = fields.Many2many(
        comodel_name='sale.order.line',
        relation='sn_mrp_compute_wizard_sale_line_rel',
        column1='wizard_id',
        column2='line_id',
        string='Sales Order Lines',
        domain="[('order_id.state', '=', 'sale'), ('company_id', '=', company_id), "
               "('display_type', '=', False)]",
        help='Sales order lines to calculate, when the scope is a selection '
             'of sales orders: only the shortages of the selected lines, and '
             'of the manufacturing orders made for them, are calculated.',
    )
    scope = fields.Selection(
        selection=[
            ('all', 'Every Shortage of the Company'),
            ('sale', 'Selected Sales Orders'),
            ('stock_build', 'Selected Stock Build Orders'),
        ],
        string='Calculation Scope',
        required=True,
        default='all',
        help='A stock build order is a demand document without a stock move: '
             'it is calculated on its own, or with every shortage of the '
             'company, and never through the sales orders.',
    )
    stock_build_ids = fields.Many2many(
        comodel_name='sn.stock.build.order',
        string='Stock Build Orders',
        domain="[('state', '=', 'confirmed'), ('company_id', '=', company_id)]",
    )
    start_date = fields.Date(
        string='Start Date',
        help='Optional. The manufactured and subcontracted plan orders of the '
             'selected demands start on this date instead of the date computed '
             'back from the demand date; their components are planned before '
             'it. Leave it empty to keep the computed dates.',
    )
    merge_same_material = fields.Boolean(
        string='Merge Same Material',
        default=True,
        help='After the calculation, the purchased plan orders of the same '
             'material, location, release type and supplier become one plan '
             'order. The documents it supplies stay listed on it as demand '
             'sources. Manufactured and subcontracted plan orders stay one '
             'per demand document.',
    )

    @api.model
    def _default_location_scheme_id(self):
        company_id = self.env.context.get('default_company_id')
        company = (self.env['res.company'].browse(company_id)
                   if company_id else self.env.company)
        return company.sn_planning_location_scheme_id

    @api.onchange('company_id')
    def _onchange_company_id_location_scheme(self):
        if self.location_scheme_id.company_id != self.company_id:
            self.location_scheme_id = self.company_id.sn_planning_location_scheme_id

    def action_compute(self):
        self.ensure_one()
        company = self.company_id
        if company.id not in self.env.companies.ids:
            raise AccessError(_(
                'You are not allowed to calculate plan orders for %(company)s.',
                company=company.display_name))
        if self.scope == 'sale':
            if not self.sale_line_ids and not self.sale_order_ids:
                raise UserError(_('Select the sales order lines to calculate.'))
            if (self.sale_order_ids | self.sale_line_ids.order_id).filtered(
                    lambda sale: sale.company_id != company):
                raise UserError(_(
                    'The selected sales orders must belong to %(company)s.',
                    company=company.display_name))
        elif self.scope == 'stock_build':
            if not self.stock_build_ids:
                raise UserError(_('Select the stock build orders to calculate.'))
            if self.stock_build_ids.filtered(
                    lambda order: order.company_id != company):
                raise UserError(_(
                    'The selected stock build orders must belong to %(company)s.',
                    company=company.display_name))
        scheme = self.location_scheme_id
        if scheme and scheme.company_id != company:
            raise UserError(_(
                'The location scheme must belong to %(company)s.',
                company=company.display_name))
        included_subtree = scheme._sn_included_subtree()
        env = self.env(context=dict(
            self.env.context,
            allowed_company_ids=[company.id],
            sn_planning_included_location_ids=included_subtree.ids))
        wizard = self.with_env(env)
        Demands = env['sn.replenishment.demand']
        Demands._refresh_demands(company)
        domain = [('company_id', '=', company.id)]
        if self.scope == 'sale':
            domain.append(('sale_order_id', 'in',
                           (self.sale_order_ids | self.sale_line_ids.order_id).ids))
        elif self.scope == 'stock_build':
            domain.append(('stock_build_id', 'in', self.stock_build_ids.ids))
        rows = Demands.search(domain)
        if self.scope == 'sale' and self.sale_line_ids:
            rows = wizard._sn_filter_rows_by_sale_lines(rows, self.sale_line_ids)
        if not rows:
            raise UserError(_('No shortage was found for the selected scope.'))
        run = env['sn.mrp.run'].create({
            'company_id': company.id,
            'location_scheme_id': scheme.id,
            'excluded_location_ids': [Command.set(scheme.excluded_location_ids.ids)],
        })
        groups = defaultdict(lambda: env['sn.replenishment.demand'])
        for row in rows:
            key = (row.product_id.id, row.sale_order_id.id,
                   row.production_id.id, row.stock_build_line_id.id)
            groups[key] |= row
        plan_vals = []
        for (product_id, sale_id, production_id, stock_build_line_id), group in groups.items():
            vals = wizard._plan_vals(
                run, product_id, sale_id, production_id, stock_build_line_id, group)
            if vals:
                plan_vals.append(vals)
        if not plan_vals:
            raise UserError(_(
                'The selected demands have no quantity left to order: they are '
                'already planned, released or supplied.'))
        plans = env['sn.mrp.plan'].create(plan_vals)
        wizard._explode_children(run, plans)
        if self.merge_same_material:
            wizard._merge_same_material(run)
        wizard._round_purchase_to_min_packaging(run)
        wizard._restore_planning_stored_fields(company, scheme)
        action = env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_mrp_plan')
        action['domain'] = [('run_id', '=', run.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    # ------------------------------------------------------------------
    # Minimum packaging of the material
    # ------------------------------------------------------------------
    @api.model
    def _min_packaging_qty(self, product, qty):
        """``qty`` rounded up to whole minimum packages of ``product``.

        Same rounding as the replenishment rule
        (``stock.warehouse.orderpoint._get_multiple_rounded_qty``): the
        material is bought by whole reels or boxes, so a plan order must not
        ask the supplier for a broken package.
        """
        packaging = product.sn_min_packaging_uom_id
        uom = product.uom_id
        if not packaging or qty <= 0 or packaging == uom:
            return qty
        packages = uom._compute_quantity(uom.round(qty), packaging)
        packages = fields.Float.round(packages, precision_digits=0, rounding_method='UP')
        return packaging._compute_quantity(packages, uom)

    def _round_purchase_to_min_packaging(self, run):
        """Round the purchased plan orders of the run up to whole packages.

        Done after the merge, so the documents sharing a material share the
        packages instead of each one opening a package of its own. The net
        demand stays as calculated; the extra quantity goes to stock.
        """
        plans = run.plan_ids.filtered(
            lambda plan: plan.supply_type == 'purchase' and plan.state == 'draft')
        for plan in plans:
            qty = self._min_packaging_qty(plan.product_id, plan.order_qty)
            if fields.Float.compare(
                    qty, plan.order_qty,
                    precision_rounding=plan.product_id.uom_id.rounding) > 0:
                plan.write({'order_qty': qty, 'confirm_qty': qty})

    # ------------------------------------------------------------------
    # Merge of the plan orders of the same material
    # ------------------------------------------------------------------
    _MERGE_SUPPLY_TYPES = ('purchase',)

    def _merge_key(self, plan):
        return (plan.product_id.id, plan.location_id.id, plan.release_type,
                plan.supplier_id.id, plan.subcontractor_id.id)

    @staticmethod
    def _single(records):
        return records if len(records) == 1 else records[:0]

    def _merge_same_material(self, run):
        """Merge the purchased plan orders of one material into one plan order.

        The netting is already done: each plan order holds the quantity its
        document still lacks. The plan orders of the same material, location,
        release type and supplier are summed into the first one, which lists
        every document as a demand source and replaces the others on the
        component lines of their parents. Manufactured and subcontracted plan
        orders carry the explosion of their own bill of materials and stay
        one per demand document. The plan orders of the run are numbered
        again so the numbers stay consecutive.
        """
        Plan = self.env['sn.mrp.plan']
        Source = self.env['sn.mrp.plan.source']
        plans = run.plan_ids.filtered(
            lambda plan: plan.supply_type in self._MERGE_SUPPLY_TYPES
            and plan.state == 'draft')
        groups = defaultdict(lambda: Plan)
        for plan in plans.sorted('id'):
            groups[self._merge_key(plan)] |= plan
        source_vals = []
        removed = Plan
        for group in groups.values():
            if len(group) < 2:
                continue
            keeper = group[0]
            for plan in group:
                source_vals.append({
                    'plan_id': keeper.id,
                    'demand_type': plan.demand_type,
                    'sale_order_id': plan.sale_order_id.id,
                    'sale_line_id': plan.sale_line_id.id,
                    'production_id': plan.production_id.id,
                    'stock_build_id': plan.stock_build_id.id,
                    'parent_id': plan.parent_id.id,
                    'demand_qty': plan.demand_qty,
                    'qty': plan.order_qty,
                    'demand_date': plan.demand_date,
                })
            dates = [date for date in group.mapped('demand_date') if date]
            starts = [date for date in group.mapped('plan_start_date') if date]
            finishes = [date for date in group.mapped('plan_finish_date') if date]
            types = set(group.mapped('demand_type'))
            keeper.write({
                'demand_qty': sum(group.mapped('demand_qty')),
                'order_qty': sum(group.mapped('order_qty')),
                'confirm_qty': sum(group.mapped('confirm_qty')),
                'demand_date': min(dates) if dates else False,
                'plan_start_date': min(starts) if starts else False,
                'plan_finish_date': min(finishes) if finishes else False,
                'level': min(group.mapped('level')),
                'demand_type': types.pop() if len(types) == 1 else 'plan',
                'sale_order_id': self._single(group.sale_order_id).id,
                'sale_line_id': self._single(group.sale_line_id).id,
                'production_id': self._single(group.production_id).id,
                'stock_build_id': self._single(group.stock_build_id).id,
                'stock_build_line_id': self._single(group.stock_build_line_id).id,
                'parent_id': self._single(group.parent_id).id,
                'parent_line_id': self._single(group.parent_line_id).id,
                'data_source': 'merge',
            })
            others = group - keeper
            parent_lines = self.env['sn.mrp.plan.line'].search([
                ('child_plan_id', 'in', others.ids)])
            if parent_lines:
                parent_lines.write({'child_plan_id': keeper.id})
            removed |= others
        if source_vals:
            Source.create(source_vals)
        if removed:
            removed.unlink()
            for index, plan in enumerate(run.plan_ids.sorted('id'), start=1):
                name = '%s-%02d' % (run.name, index)
                if plan.name != name:
                    plan.name = name

    def _restore_planning_stored_fields(self, company, scheme):
        """Restore stored planning values when a run uses another scheme than
        the default one of the company."""
        if scheme == company.sudo().sn_planning_location_scheme_id:
            return
        context = {
            key: value for key, value in self.env.context.items()
            if key != 'sn_planning_included_location_ids'
        }
        context['allowed_company_ids'] = [company.id]
        env = self.env(context=context)
        Orderpoint = env['stock.warehouse.orderpoint']
        orderpoints = Orderpoint.search([('company_id', '=', company.id)])
        if orderpoints:
            orderpoints._compute_qty_to_order_computed()
            orderpoints._compute_sn_demand()
        env['sn.replenishment.demand']._mark_stale(company)

    # ------------------------------------------------------------------
    # Plan orders of the demand documents
    # ------------------------------------------------------------------
    def _sn_filter_rows_by_sale_lines(self, rows, sale_lines):
        """Keep the shortages of the selected sales order lines.

        A row of a sales order line is kept when its line is selected. A row
        without a line (the components of a manufacturing order, or a move
        of the order without a line) is kept when the order it serves was
        made for a selected line: the plan order the manufacturing order was
        released from names that line; without such a plan, the product of
        the manufacturing order, or of the row, must be the product of a
        selected line of the same sales order.
        """
        selected_ids = set(sale_lines.ids)
        products_by_sale = defaultdict(set)
        for line in sale_lines:
            products_by_sale[line.order_id.id].add(line.product_id.id)
        productions = rows.filtered(
            lambda row: not row.sale_line_id).production_id
        plan_line_by_name = {}
        origins = [name for name in productions.mapped('origin') if name]
        if origins:
            plans = self.env['sn.mrp.plan'].sudo().search([
                ('name', 'in', origins),
                ('company_id', '=', self.company_id.id),
                ('sale_line_id', '!=', False),
            ])
            plan_line_by_name = {
                plan.name: plan.sale_line_id.id for plan in plans}
        kept = self.env['sn.replenishment.demand']
        for row in rows:
            if row.sale_line_id:
                if row.sale_line_id.id in selected_ids:
                    kept |= row
                continue
            production = row.production_id
            plan_line_id = plan_line_by_name.get(production.origin) if (
                production and production.origin) else None
            if plan_line_id:
                if plan_line_id in selected_ids:
                    kept |= row
                continue
            product = production.product_id if production else row.product_id
            if product.id in products_by_sale.get(row.sale_order_id.id, ()):
                kept |= row
        return kept

    def _plan_vals(self, run, product_id, sale_id, production_id,
                   stock_build_line_id, group):
        product = self.env['product.product'].browse(product_id)
        orderpoint = group[0].orderpoint_id
        confirm = sum(group.mapped('suggested_qty'))
        if confirm <= 0:
            return False
        demand = sum(group.mapped('demand_qty'))
        dates = [date for date in group.mapped('required_date') if date]
        demand_date = min(dates) if dates else fields.Date.context_today(self)
        sale = self.env['sale.order'].browse(sale_id) if sale_id else self.env['sale.order']
        production = self.env['mrp.production'].browse(
            production_id) if production_id else self.env['mrp.production']
        stock_build_line = self.env['sn.stock.build.line'].browse(
            stock_build_line_id) if stock_build_line_id else self.env['sn.stock.build.line']
        stock_build = stock_build_line.order_id
        if stock_build_line:
            demand_type = 'stock_build'
        elif production_id:
            demand_type = 'production'
        elif sale_id:
            demand_type = 'sale'
        else:
            demand_type = 'safety_stock'
        return self._plan_vals_for(
            run,
            product,
            qty=confirm,
            demand=demand,
            demand_date=demand_date,
            sale=sale,
            production=production,
            sale_line=group[0].sale_line_id,
            orderpoint=orderpoint,
            demand_type=demand_type,
            location=self._planning_location(product, orderpoint),
            stock_build=stock_build,
            stock_build_line=stock_build_line,
        )

    def _plan_vals_for(self, run, product, qty, demand, demand_date, sale=False,
                       production=False, sale_line=False, orderpoint=False,
                       demand_type='plan', parent=False, parent_line=False,
                       level=1, location=False, stock_build=False,
                       stock_build_line=False, cache=None):
        """Values of one plan order, shared by the demands and their components."""
        supply_type, release_type, bom = self._supply(product, orderpoint, cache)
        plan_start = demand_date
        plan_finish = demand_date
        if bom and bom.produce_delay:
            plan_start = demand_date - relativedelta(days=bom.produce_delay)
        if self.start_date and not parent and supply_type != 'purchase':
            # The planner fixed the start of the top-level orders: the finish
            # follows the lead time of the bill and the components are planned
            # before the start, the plan orders keep the demand date as is.
            plan_start = self.start_date
            plan_finish = self.start_date + relativedelta(
                days=(bom.produce_delay if bom else 0) or 0)
        supplier = False
        if supply_type == 'purchase':
            seller = product.with_company(self.company_id).seller_ids.filtered(
                lambda item: (
                    not item.company_id or item.company_id == self.company_id)
                and (not item.partner_id.company_id
                     or item.partner_id.company_id == self.company_id))[:1]
            supplier = seller.partner_id
        if supply_type == 'subcontract':
            # Rounded before the explosion, so the components sent to the
            # subcontractor match the whole packages ordered from them.
            qty = self._min_packaging_qty(product, qty)
        workshop = False
        if bom and 'x_workshop_id' in bom._fields and bom.x_workshop_id:
            if not bom.x_workshop_id.company_id \
                    or bom.x_workshop_id.company_id == self.company_id:
                workshop = bom.x_workshop_id
        return {
            'run_id': run.id,
            'product_id': product.id,
            'parent_id': parent.id if parent else False,
            'parent_line_id': parent_line.id if parent_line else False,
            'level': level,
            'location_id': location.id if location else False,
            'bom_id': bom.id if bom else False,
            'demand_type': demand_type,
            'sale_order_id': sale.id if sale else False,
            'sale_line_id': sale_line.id if sale_line else False,
            'production_id': production.id if production else False,
            'stock_build_id': stock_build.id if stock_build else False,
            'stock_build_line_id': stock_build_line.id if stock_build_line else False,
            'orderpoint_id': orderpoint.id if orderpoint else False,
            'demand_qty': demand,
            'order_qty': qty,
            'confirm_qty': qty,
            'demand_date': demand_date,
            'plan_start_date': plan_start,
            'plan_finish_date': plan_finish,
            'supply_type': supply_type,
            'release_type': release_type,
            'supplier_id': supplier.id if supplier else False,
            'workshop_id': workshop.id if workshop else False,
            'subcontractor_id': self._subcontractor(product, bom, supply_type),
            'line_ids': [
                Command.create(self._line_vals(line, bom, qty))
                for line in (bom.bom_line_ids if bom else [])
            ],
        }

    # ------------------------------------------------------------------
    # Explosion of the bills of materials
    # ------------------------------------------------------------------
    def _explode_children(self, run, plans):
        """Plan the components of the manufactured plan orders, level by level.

        The stock and the planned supply of a component cover part of the
        requirement of the parent; the rest becomes a plan order of the
        component, and a manufactured component is exploded the same way. The
        quantity already allocated in this run is kept so two parents sharing
        the same component do not consume the same stock twice.

        Each level reads the stock, the planned supply and the replenishment
        rules of all its components at once and creates its plan orders in
        one batch: a run easily holds tens of thousands of plan orders, and
        one query or one create per component made the calculation take
        minutes. The components are still allocated one after the other, in
        the same order, so the result does not change.
        """
        Plan = self.env['sn.mrp.plan']
        cache = self._explosion_cache()
        allocated = defaultdict(float)
        level = 1
        current = plans.filtered(self._is_explodable)
        while current and level < self._MAX_BOM_LEVEL:
            requirements = list(self._component_requirements(current, cache).values())
            products = self.env['product.product'].browse(
                list(dict.fromkeys(req['product_id'] for req in requirements)))
            available = self._available_qty_batch(requirements, cache)
            open_supply = self._open_supply_batch(requirements, products, run, cache)
            orderpoints = self._component_orderpoints(
                products, [req['location'] for req in requirements])
            child_vals = []
            children_index = []
            for index, requirement in enumerate(requirements):
                product_id = requirement['product_id']
                total = available[index] + open_supply[index]
                free = max(total - allocated[product_id], 0.0)
                net = max(requirement['qty'] - free, 0.0)
                requirement['available'] = min(requirement['qty'], free)
                if net <= 0:
                    children_index.append(None)
                    continue
                allocated[product_id] += net
                orderpoint = orderpoints.get(
                    (product_id, requirement['location'].id),
                    self.env['stock.warehouse.orderpoint'])
                children_index.append(len(child_vals))
                child_vals.append(self._child_plan_vals(
                    run, requirement, net, level + 1,
                    orderpoint=orderpoint, cache=cache))
            created = Plan.create(child_vals) if child_vals else Plan
            self._apply_requirements(
                [(requirement, created[child] if child is not None else Plan)
                 for requirement, child in zip(requirements, children_index)],
                cache)
            current = created.filtered(self._is_explodable)
            level += 1

    def _explosion_cache(self):
        """Values read once per calculation instead of once per component."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        return {
            'stores': Orderpoint._orderpoint_workshop_stores(),
            'included': Orderpoint._sn_included_subtree_for_company(self.company_id),
            'supply': {},
        }

    def _is_explodable(self, plan):
        return bool(plan.bom_id) and plan.supply_type in ('manufacture', 'subcontract')

    def _component_requirements(self, plans, cache=None):
        """Group the component needs of the plans by material and demand document."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        cache = cache or self._explosion_cache()
        stores_by_location = cache['stores']
        included = cache['included']
        requirements = {}
        for plan in plans:
            bom = plan.bom_id
            if not plan.confirm_qty:
                continue
            stores = stores_by_location.get(
                plan.location_id.id, self.env['stock.location'])
            if not Orderpoint._sn_planning_scope_included(
                    plan.location_id, stores, included):
                continue
            factor = plan.confirm_qty / (bom.product_qty or 1.0)
            demand_date = plan.plan_start_date or plan.demand_date \
                or fields.Date.context_today(self)
            demand_date = demand_date - relativedelta(days=bom.days_to_prepare_mo or 0)
            # The order takes its components from the source of its operation
            # type: the store of the workshop holds them, so its stock covers
            # the need when it is not part of the planned scope already.
            source = bom.picking_type_id.default_location_src_id
            plan_lines = {}
            for item in plan.line_ids:
                plan_lines.setdefault(item.bom_line_id.id, item)
            for line in bom.bom_line_ids:
                qty = line.product_qty * factor
                if qty <= 0:
                    continue
                plan_line = plan_lines.get(line.id)
                if not plan_line:
                    continue
                key = (line.product_id.id, plan.sale_order_id.id,
                       plan.stock_build_id.id)
                requirement = requirements.get(key)
                if not requirement:
                    requirement = requirements[key] = {
                        'product_id': line.product_id.id,
                        'sale_order_id': plan.sale_order_id.id,
                        'sale_ids': self.env['sale.order'],
                        'sale_line_ids': self.env['sale.order.line'],
                        'production_ids': self.env['mrp.production'],
                        'stock_builds': self.env['sn.stock.build.order'],
                        'qty': 0.0,
                        'demand_date': False,
                        'location': plan.location_id,
                        'locations': self.env['stock.location'],
                        'contributions': [],
                        'available': 0.0,
                    }
                requirement['qty'] += qty
                if plan.sale_order_id:
                    requirement['sale_ids'] |= plan.sale_order_id
                if plan.sale_line_id:
                    requirement['sale_line_ids'] |= plan.sale_line_id
                if plan.production_id:
                    requirement['production_ids'] |= plan.production_id
                if plan.stock_build_id:
                    requirement['stock_builds'] |= plan.stock_build_id
                if demand_date and (not requirement['demand_date']
                                    or demand_date < requirement['demand_date']):
                    requirement['demand_date'] = demand_date
                if plan.location_id:
                    requirement['locations'] |= plan.location_id
                if source and Orderpoint._sn_location_has_included(
                        source, included) and not Orderpoint._sn_location_in_scope(
                        source, plan.location_id, stores, included):
                    requirement['locations'] |= source
                requirement['contributions'].append((plan, plan_line, qty))
        return requirements

    def _child_plan_vals(self, run, requirement, qty, level, orderpoint=None,
                         cache=None):
        product = self.env['product.product'].browse(requirement['product_id'])
        sale = requirement['sale_ids'][:1]
        production = requirement['production_ids'][:1] if len(
            requirement['production_ids']) == 1 else self.env['mrp.production']
        sale_line = requirement['sale_line_ids'][:1] if len(
            requirement['sale_line_ids']) == 1 else self.env['sale.order.line']
        stock_build = requirement['stock_builds'][:1] if len(
            requirement['stock_builds']) == 1 else self.env['sn.stock.build.order']
        if orderpoint is None:
            orderpoint = self._component_orderpoint(product, requirement['location'])
        parent, parent_line, _qty = requirement['contributions'][0]
        return self._plan_vals_for(
            run,
            product,
            qty=qty,
            demand=requirement['qty'],
            demand_date=requirement['demand_date'] or fields.Date.context_today(self),
            sale=sale,
            production=production,
            sale_line=sale_line,
            orderpoint=orderpoint,
            demand_type='plan',
            parent=parent,
            parent_line=parent_line,
            level=level,
            location=requirement['location'] or parent.location_id,
            stock_build=stock_build,
            cache=cache,
        )

    def _apply_requirements(self, pairs, cache=None):
        """Write the component lines of the parents, grouped by identical values."""
        Line = self.env['sn.mrp.plan.line']
        groups = defaultdict(lambda: Line)
        for requirement, child in pairs:
            requirement['child'] = child
            supply_type = child.supply_type if child else False
            net = child.confirm_qty if child else 0.0
            total = requirement['qty'] or 1.0
            for _parent, line, qty in requirement['contributions']:
                share = qty / total
                values = (
                    ('available_qty', requirement['available'] * share),
                    ('must_qty', net * share),
                    ('supply_type', supply_type or self._supply(
                        line.product_id, False, cache)[0]),
                    ('child_plan_id', child.id if child else False),
                )
                groups[values] |= line
        for values, lines in groups.items():
            lines.write(dict(values))

    def _apply_requirement(self, requirement, child):
        """Write the component lines of the parent with the net quantity."""
        requirement['child'] = child
        supply_type = child.supply_type if child else False
        net = child.confirm_qty if child else 0.0
        total = requirement['qty'] or 1.0
        for _parent, line, qty in requirement['contributions']:
            share = qty / total
            line.write({
                'available_qty': requirement['available'] * share,
                'must_qty': net * share,
                'supply_type': supply_type or self._supply(line.product_id, False)[0],
                'child_plan_id': child.id if child else False,
            })

    # ------------------------------------------------------------------
    # Stock and planned supply of a component
    # ------------------------------------------------------------------
    def _planning_location(self, product, orderpoint):
        """Location the material is planned for, the stock rule one by default."""
        if orderpoint:
            return orderpoint.location_id
        warehouse = self.env['stock.warehouse'].search(
            [('company_id', '=', self.company_id.id)], limit=1)
        return warehouse.lot_stock_id

    def _component_orderpoint(self, product, location):
        if not location:
            return self.env['stock.warehouse.orderpoint']
        return self.env['stock.warehouse.orderpoint'].search([
            ('product_id', '=', product.id),
            ('location_id', '=', location.id),
            ('company_id', '=', self.company_id.id),
        ], limit=1)

    def _component_orderpoints(self, products, locations):
        """Replenishment rule of each component and location, read at once."""
        location_ids = list({location.id for location in locations if location})
        if not products or not location_ids:
            return {}
        rules = self.env['stock.warehouse.orderpoint'].search([
            ('product_id', 'in', products.ids),
            ('location_id', 'in', location_ids),
            ('company_id', '=', self.company_id.id),
        ])
        result = {}
        for rule in rules:
            result.setdefault((rule.product_id.id, rule.location_id.id), rule)
        return result

    def _available_locations(self, locations, cache):
        """Locations whose forecast covers a requirement, workshop stores included."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        stores_by_location = cache['stores']
        included = cache['included']
        seen = self.env['stock.location']
        result = []
        for location in locations:
            if not location or location in seen or not Orderpoint._sn_location_has_included(
                    location, included):
                continue
            seen |= location
            result.append(location)
            for store in stores_by_location.get(
                    location.id, self.env['stock.location']):
                if store in seen or not Orderpoint._sn_location_has_included(
                        store, included):
                    continue
                seen |= store
                result.append(store)
        return result

    def _available_qty_batch(self, requirements, cache):
        """Forecast of the locations of each requirement, in the same order.

        The forecast of all the components needed at one location is computed
        in one go, then summed per requirement like ``_available_qty`` does.
        """
        Product = self.env['product.product']
        scopes = [self._available_locations(req['locations'], cache)
                  for req in requirements]
        products_by_location = defaultdict(set)
        for requirement, scope in zip(requirements, scopes):
            for location in scope:
                products_by_location[location].add(requirement['product_id'])
        forecast = {}
        for location, product_ids in products_by_location.items():
            products = Product.browse(list(product_ids)).with_company(
                self.company_id).with_context(
                    sn_planning_included_location_ids=cache['included'].ids,
                    location=location.id)
            for product in products:
                forecast[product.id, location.id] = product.virtual_available
        return [
            sum(forecast[requirement['product_id'], location.id] for location in scope)
            for requirement, scope in zip(requirements, scopes)
        ]

    def _open_supply_batch(self, requirements, products, run, cache):
        """Planned supply of each requirement, in the same order.

        The open plan orders of other runs and the manufacturing orders they
        released are read once for all the components, then counted per
        requirement like ``_open_supply`` does.
        """
        Orderpoint = self.env['stock.warehouse.orderpoint']
        included = cache['included']
        plans_by_product = defaultdict(list)
        for plan in self.env['sn.mrp.plan'].search([
            ('product_id', 'in', products.ids),
            ('run_id', '!=', run.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'partial')),
        ]):
            if plan.location_id and not Orderpoint._sn_location_has_included(
                    plan.location_id, included):
                continue
            plans_by_product[plan.product_id.id].append(
                (plan.location_id, plan.remaining_qty))
        productions_by_product = defaultdict(list)
        for production in self.env['mrp.production'].search([
            ('product_id', 'in', products.ids),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'progress', 'to_close')),
            ('origin', '=like', 'MRP%'),
        ]):
            destination = production.move_finished_ids[:1].location_dest_id
            if destination and not Orderpoint._sn_location_has_included(
                    destination, included):
                continue
            productions_by_product[production.product_id.id].append(
                (destination, production.product_qty - production.qty_produced))
        result = []
        for requirement in requirements:
            locations = requirement['locations']
            total = 0.0
            for location, qty in plans_by_product.get(requirement['product_id'], ()):
                if location and locations and location not in locations:
                    continue
                total += qty
            for destination, qty in productions_by_product.get(
                    requirement['product_id'], ()):
                if destination and self._location_in_scope(
                        destination, locations, cache):
                    continue
                total += qty
            result.append(total)
        return result

    def _available_qty(self, product, locations):
        """Stock and pending moves of the locations the material can be taken from."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        stores_by_location = Orderpoint._orderpoint_workshop_stores()
        included = Orderpoint._sn_included_subtree_for_company(self.company_id)
        seen = self.env['stock.location']
        total = 0.0
        product = product.with_company(self.company_id).with_context(
            sn_planning_included_location_ids=included.ids)
        for location in locations:
            if not location or location in seen or not Orderpoint._sn_location_has_included(
                    location, included):
                continue
            seen |= location
            total += product.with_context(location=location.id).virtual_available
            for store in stores_by_location.get(
                    location.id, self.env['stock.location']):
                if store in seen or not Orderpoint._sn_location_has_included(
                        store, included):
                    continue
                seen |= store
                total += product.with_context(location=store.id).virtual_available
        return total

    def _open_supply(self, product, locations, run):
        """Planned supply of a component: open plan orders and released orders.

        A plan order of another run and the manufacturing orders it released
        are supply of the material. A manufacturing order whose finished move
        already lands in the planned locations is counted by the forecast and
        is left out here.
        """
        Orderpoint = self.env['stock.warehouse.orderpoint']
        included = Orderpoint._sn_included_subtree_for_company(self.company_id)
        total = 0.0
        plans = self.env['sn.mrp.plan'].search([
            ('product_id', '=', product.id),
            ('run_id', '!=', run.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'partial')),
        ])
        for plan in plans:
            if plan.location_id and not Orderpoint._sn_location_has_included(
                    plan.location_id, included):
                continue
            if plan.location_id and locations and plan.location_id not in locations:
                continue
            total += plan.remaining_qty
        productions = self.env['mrp.production'].search([
            ('product_id', '=', product.id),
            ('company_id', '=', self.company_id.id),
            ('state', 'in', ('draft', 'confirmed', 'progress', 'to_close')),
            ('origin', '=like', 'MRP%'),
        ])
        for production in productions:
            destination = production.move_finished_ids[:1].location_dest_id
            if destination and not Orderpoint._sn_location_has_included(
                    destination, included):
                continue
            if destination and self._location_in_scope(destination, locations):
                continue
            total += production.product_qty - production.qty_produced
        return total

    def _location_in_scope(self, location, locations, cache=None):
        """True when the location belongs to the planned scope of any location."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        stores_by_location = (cache['stores'] if cache
                              else Orderpoint._orderpoint_workshop_stores())
        for scope in locations:
            stores = stores_by_location.get(scope.id, self.env['stock.location'])
            if Orderpoint._sn_location_in_scope(location, scope, stores):
                return True
        return False

    # ------------------------------------------------------------------
    # Supply type of a material
    # ------------------------------------------------------------------
    def _supply(self, product, orderpoint, cache=None):
        if cache is None:
            return self._supply_uncached(product, orderpoint)
        key = (product.id, orderpoint.id if orderpoint else False)
        if key not in cache['supply']:
            cache['supply'][key] = self._supply_uncached(product, orderpoint)
        return cache['supply'][key]

    def _supply_uncached(self, product, orderpoint):
        actions = set(orderpoint.rule_ids.mapped('action')) if orderpoint else set()
        subcontract = self.env['mrp.bom']._sn_subcontract_bom_for(
            product, self.company_id)
        if subcontract:
            return 'subcontract', self._subcontract_release(product), subcontract
        boms = product.bom_ids.filtered(
            lambda bom: bom.active and (
                not bom.company_id or bom.company_id == self.company_id))
        normal_boms = boms.filtered(lambda bom: bom.type == 'normal')
        normal = (
            normal_boms.filtered(lambda bom: bom.company_id == self.company_id)
            or normal_boms)[:1]
        if 'manufacture' in actions or (not actions and normal):
            return 'manufacture', 'production', normal
        return 'purchase', self._purchase_release(product), self.env['mrp.bom']

    def _subcontractor(self, product, bom, supply_type):
        if supply_type != 'subcontract' or not bom:
            return False
        # Only a supplier of the bill is proposed: when the bill names none the
        # planner selects one on the plan order before releasing it.
        subcontractor = bom.subcontractor_ids[:1]
        return subcontractor.id if subcontractor else False

    def _subcontract_release(self, product):
        company = product.company_id or self.company_id or self.env.company
        if 'purchase_request' in product._fields and (
            product.with_company(company).purchase_request
            or company.sn_replenishment_purchase_request
        ):
            return 'subcontract_requisition'
        return 'subcontract'

    def _purchase_release(self, product):
        company = product.company_id or self.company_id or self.env.company
        if 'purchase_request' in product._fields and (
            product.with_company(company).purchase_request
            or company.sn_replenishment_purchase_request
        ):
            return 'purchase_requisition'
        return 'purchase_order'

    def _line_vals(self, bom_line, bom, qty):
        factor = qty / (bom.product_qty or 1.0)
        quantity = bom_line.product_qty * factor
        return {
            'product_id': bom_line.product_id.id,
            'bom_line_id': bom_line.id,
            'dosage_type': 'variable',
            'std_qty': quantity,
            'plan_qty': quantity,
            'must_qty': quantity,
        }
