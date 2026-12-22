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
    included_location_ids = fields.Many2many(
        comodel_name='stock.location',
        relation='sn_mrp_compute_wizard_included_location_rel',
        column1='wizard_id',
        column2='location_id',
        string='Included Locations',
        domain="[('usage', 'in', ('internal', 'view')), "
               "('company_id', 'in', [company_id, False])]",
        default=lambda self: self._default_included_location_ids(),
        help='Only stock of the selected locations and of all their sub-locations '
             'participates in this calculation. Leave empty to include all '
             'planning locations.',
    )
    sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        string='Sales Orders',
        domain="[('state', '=', 'sale'), ('company_id', '=', company_id)]",
        help='Sales orders to calculate, when the scope is a selection of them.',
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

    @api.model
    def _default_included_location_ids(self):
        company_id = self.env.context.get('default_company_id')
        company = (self.env['res.company'].browse(company_id)
                   if company_id else self.env.company)
        return company.sn_planning_included_location_ids

    def action_compute(self):
        self.ensure_one()
        company = self.company_id
        if company.id not in self.env.companies.ids:
            raise AccessError(_(
                'You are not allowed to calculate plan orders for %(company)s.',
                company=company.display_name))
        if self.scope == 'sale':
            if not self.sale_order_ids:
                raise UserError(_('Select the sales orders to calculate.'))
            if self.sale_order_ids.filtered(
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
        included_locations = self.included_location_ids
        invalid = included_locations.filtered(
            lambda location: location.usage not in ('internal', 'view')
            or (location.company_id and location.company_id != company))
        if invalid:
            raise UserError(_(
                'The included locations must be internal locations of %(company)s.',
                company=company.display_name))
        included_subtree = (
            self.env['stock.location'].sudo().with_context(
                active_test=False).search([
                    ('id', 'child_of', included_locations.ids)])
            if included_locations else self.env['stock.location'])
        env = self.env(context=dict(
            self.env.context,
            allowed_company_ids=[company.id],
            sn_planning_included_location_ids=included_subtree.ids))
        wizard = self.with_env(env)
        Demands = env['sn.replenishment.demand']
        Demands._refresh_demands(company)
        domain = [('company_id', '=', company.id)]
        if self.scope == 'sale':
            domain.append(('sale_order_id', 'in', self.sale_order_ids.ids))
        elif self.scope == 'stock_build':
            domain.append(('stock_build_id', 'in', self.stock_build_ids.ids))
        rows = Demands.search(domain)
        if not rows:
            raise UserError(_('No shortage was found for the selected scope.'))
        run = env['sn.mrp.run'].create({
            'company_id': company.id,
            'included_location_ids': [Command.set(included_locations.ids)],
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
        wizard._restore_planning_stored_fields(company, included_locations)
        action = env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_mrp_plan')
        action['domain'] = [('run_id', '=', run.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def _restore_planning_stored_fields(self, company, included_locations):
        """Restore stored planning values when a run overrides the setting."""
        if included_locations == company.sudo().sn_planning_included_location_ids:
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
                       stock_build_line=False):
        """Values of one plan order, shared by the demands and their components."""
        supply_type, release_type, bom = self._supply(product, orderpoint)
        plan_start = demand_date
        if bom and bom.produce_delay:
            plan_start = demand_date - relativedelta(days=bom.produce_delay)
        supplier = False
        if supply_type == 'purchase':
            seller = product.with_company(self.company_id).seller_ids.filtered(
                lambda item: (
                    not item.company_id or item.company_id == self.company_id)
                and (not item.partner_id.company_id
                     or item.partner_id.company_id == self.company_id))[:1]
            supplier = seller.partner_id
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
            'plan_finish_date': demand_date,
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
        """
        allocated = defaultdict(float)
        level = 1
        current = plans.filtered(self._is_explodable)
        while current and level < self._MAX_BOM_LEVEL:
            requirements = self._component_requirements(current)
            created = self.env['sn.mrp.plan']
            for requirement in requirements.values():
                product = self.env['product.product'].browse(requirement['product_id'])
                available = self._available_qty(product, requirement['locations'])
                available += self._open_supply(product, requirement['locations'], run)
                free = max(available - allocated[product.id], 0.0)
                net = max(requirement['qty'] - free, 0.0)
                requirement['available'] = min(requirement['qty'], free)
                if net <= 0:
                    self._apply_requirement(requirement, self.env['sn.mrp.plan'])
                    continue
                allocated[product.id] += net
                child = self.env['sn.mrp.plan'].create(self._child_plan_vals(
                    run, requirement, net, level + 1))
                created |= child
                self._apply_requirement(requirement, child)
            current = created.filtered(self._is_explodable)
            level += 1

    def _is_explodable(self, plan):
        return bool(plan.bom_id) and plan.supply_type in ('manufacture', 'subcontract')

    def _component_requirements(self, plans):
        """Group the component needs of the plans by material and demand document."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        stores_by_location = Orderpoint._orderpoint_workshop_stores()
        included = Orderpoint._sn_included_subtree_for_company(self.company_id)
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
            for line in bom.bom_line_ids:
                qty = line.product_qty * factor
                if qty <= 0:
                    continue
                plan_line = plan.line_ids.filtered(
                    lambda item, bom_line=line: item.bom_line_id == bom_line)[:1]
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

    def _child_plan_vals(self, run, requirement, qty, level):
        product = self.env['product.product'].browse(requirement['product_id'])
        sale = requirement['sale_ids'][:1]
        production = requirement['production_ids'][:1] if len(
            requirement['production_ids']) == 1 else self.env['mrp.production']
        sale_line = requirement['sale_line_ids'][:1] if len(
            requirement['sale_line_ids']) == 1 else self.env['sale.order.line']
        stock_build = requirement['stock_builds'][:1] if len(
            requirement['stock_builds']) == 1 else self.env['sn.stock.build.order']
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
        )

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

    def _location_in_scope(self, location, locations):
        """True when the location belongs to the planned scope of any location."""
        Orderpoint = self.env['stock.warehouse.orderpoint']
        stores_by_location = Orderpoint._orderpoint_workshop_stores()
        for scope in locations:
            stores = stores_by_location.get(scope.id, self.env['stock.location'])
            if Orderpoint._sn_location_in_scope(location, scope, stores):
                return True
        return False

    # ------------------------------------------------------------------
    # Supply type of a material
    # ------------------------------------------------------------------
    def _supply(self, product, orderpoint):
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
