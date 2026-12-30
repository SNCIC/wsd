from collections import defaultdict
from datetime import datetime, time

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command


class SnMrpRun(models.Model):
    """One replenishment calculation, the 运算编号 of the plan orders.

    A run is the batch of plan orders produced by one calculation: the plan
    orders keep the number of their run, which is how the planners query the
    result of a calculation.
    """

    _name = 'sn.mrp.run'
    _description = 'Replenishment Run'
    _order = 'id desc'

    name = fields.Char(
        string='Run Number',
        required=True,
        copy=False,
        readonly=True,
        default='/',
    )
    date = fields.Datetime(
        string='Run Date',
        required=True,
        default=fields.Datetime.now,
        readonly=True,
    )
    user_id = fields.Many2one(
        comodel_name='res.users',
        string='Run By',
        required=True,
        default=lambda self: self.env.user,
        readonly=True,
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    state = fields.Selection(
        selection=[
            ('done', 'Computed'),
            ('closed', 'Closed'),
        ],
        string='Status',
        default='done',
        required=True,
        readonly=True,
    )
    plan_ids = fields.One2many(
        comodel_name='sn.mrp.plan',
        inverse_name='run_id',
        string='Plan Orders',
        readonly=True,
    )
    plan_count = fields.Integer(
        string='Plan Orders',
        compute='_compute_plan_count',
    )
    location_scheme_id = fields.Many2one(
        comodel_name='sn.planning.location.scheme',
        string='Location Scheme',
        readonly=True,
        ondelete='set null',
        help='Location scheme the calculation ran with.',
    )
    excluded_location_ids = fields.Many2many(
        comodel_name='stock.location',
        relation='sn_mrp_run_excluded_location_rel',
        column1='run_id',
        column2='location_id',
        string='Excluded Locations',
        readonly=True,
        help='Locations whose stock was left out of this calculation, as the '
             'scheme listed them when it ran.',
    )
    note = fields.Text(string='Note')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                company = self.env['res.company'].browse(
                    vals.get('company_id')) if vals.get('company_id') else self.env.company
                vals['name'] = self.env['ir.sequence']._sn_next_by_company(
                    'sn.mrp.run', company) or '/'
        return super().create(vals_list)

    @api.depends('plan_ids')
    def _compute_plan_count(self):
        for run in self:
            run.plan_count = len(run.plan_ids)

    def action_close(self):
        self.write({'state': 'closed'})


# Supply type that follows a release type when the release type is changed by
# hand or in a batch edit. Intercompany keeps the supply type it carries.
RELEASE_TYPE_SUPPLY_TYPE = {
    'purchase_requisition': 'purchase',
    'purchase_order': 'purchase',
    'production': 'manufacture',
    'subcontract': 'subcontract',
    'subcontract_requisition': 'subcontract',
}


class SnMrpPlan(models.Model):
    """One plan order: the net requirement of a material, per demand document.

    The plan order is the Odoo counterpart of the Kingdee plan order: one
    material, one demand document, the quantities to supply, the supply type
    (purchase, subcontract, manufacture) and the release type. The release
    creates the purchasing or production document and keeps the link back.
    """

    _name = 'sn.mrp.plan'
    _description = 'Plan Order'
    _order = 'run_id desc, product_id, id'
    _check_company_auto = True

    name = fields.Char(
        string='Plan Number',
        required=True,
        copy=False,
        readonly=True,
        default='/',
    )
    run_id = fields.Many2one(
        comodel_name='sn.mrp.run',
        string='Run',
        required=True,
        ondelete='cascade',
        index=True,
    )
    run_name = fields.Char(
        related='run_id.name',
        string='Run Number',
        store=True,
        index=True,
    )
    parent_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Parent Plan Order',
        ondelete='cascade',
        index=True,
        check_company=True,
        help='Plan order of the manufactured parent that needs this material.',
    )
    parent_line_id = fields.Many2one(
        comodel_name='sn.mrp.plan.line',
        string='Parent Component Line',
        ondelete='set null',
        check_company=True,
    )
    level = fields.Integer(
        string='BOM Level',
        default=1,
        readonly=True,
        help='1 for the demand of a sales order or a production order, one more '
             'for every manufactured level above the material.',
    )
    child_plan_ids = fields.One2many(
        comodel_name='sn.mrp.plan',
        inverse_name='parent_id',
        string='Child Plan Orders',
        readonly=True,
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Planned Location',
        index=True,
        check_company=True,
        help='Location the material is planned for: the stock of the '
             'replenishment rule.',
    )
    company_id = fields.Many2one(
        related='run_id.company_id',
        store=True,
        index=True,
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        required=True,
        ondelete='restrict',
        index=True,
        check_company=True,
    )
    product_tmpl_id = fields.Many2one(
        related='product_id.product_tmpl_id',
        store=True,
    )
    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
    )
    product_uom_id = fields.Many2one(
        related='product_id.uom_id',
        string='Unit',
    )
    bom_id = fields.Many2one(
        comodel_name='mrp.bom',
        string='Bill of Materials',
        ondelete='set null',
        check_company=True,
    )
    demand_type = fields.Selection(
        selection=[
            ('sale', 'Sales Order'),
            ('forecast', 'Forecast'),
            ('production', 'Production Order'),
            ('subcontract', 'Subcontract Order'),
            ('stock_build', 'Stock Build Order'),
            ('safety_stock', 'Safety Stock'),
            ('intercompany', 'Intercompany Demand'),
            ('plan', 'Plan Order'),
        ],
        string='Demand Source',
        required=True,
        default='sale',
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sales Order',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Sales Order Line',
        ondelete='set null',
        check_company=True,
    )
    customer_id = fields.Many2one(
        related='sale_order_id.partner_id',
        string='Customer',
        store=True,
        index=True,
    )
    production_id = fields.Many2one(
        comodel_name='mrp.production',
        string='Production Order',
        ondelete='set null',
        check_company=True,
    )
    stock_build_id = fields.Many2one(
        comodel_name='sn.stock.build.order',
        string='Stock Build Order',
        ondelete='set null',
        index=True,
        check_company=True,
        help='Stock build order of the product: a demand document without a '
             'stock move.',
    )
    stock_build_line_id = fields.Many2one(
        comodel_name='sn.stock.build.line',
        string='Stock Build Line',
        ondelete='set null',
        check_company=True,
    )
    orderpoint_id = fields.Many2one(
        comodel_name='stock.warehouse.orderpoint',
        string='Replenishment Rule',
        ondelete='set null',
        check_company=True,
    )
    demand_qty = fields.Float(
        string='Net Demand',
        digits='Product Unit',
    )
    order_qty = fields.Float(
        string='Suggested Quantity',
        digits='Product Unit',
    )
    confirm_qty = fields.Float(
        string='Confirmed Quantity',
        digits='Product Unit',
        help='Quantity released to the supply document. It defaults to the '
             'suggested quantity and can be adjusted by the planner.',
    )
    release_now_qty = fields.Float(
        string='Release Now Quantity',
        digits='Product Unit',
        help='Quantity to release in the next release. Zero releases the '
             'remaining confirmed quantity.',
    )
    remaining_qty = fields.Float(
        string='Remaining Quantity',
        digits='Product Unit',
        compute='_compute_remaining_qty',
        help='Confirmed quantity not released yet.',
    )
    released_qty = fields.Float(
        string='Released Quantity',
        digits='Product Unit',
        readonly=True,
        copy=False,
        help='Quantity already released by this plan order.',
    )
    demand_date = fields.Date(string='Demand Date')
    plan_start_date = fields.Date(
        string='Suggested Start Date',
        help='Computed by the replenishment run; the planner may change it until '
             'the plan order is released. The released manufacturing order '
             'starts on this date and is numbered after its month.')
    plan_finish_date = fields.Date(
        string='Suggested Finish Date',
        help='Computed by the replenishment run; the planner may change it until '
             'the plan order is released.')
    supply_type = fields.Selection(
        selection=[
            ('purchase', 'Purchase'),
            ('subcontract', 'Subcontract'),
            ('manufacture', 'Manufacture'),
        ],
        string='Supply Type',
        required=True,
        default='purchase',
    )
    release_type = fields.Selection(
        selection=[
            ('purchase_requisition', 'Purchase Requisition'),
            ('purchase_order', 'Purchase Order'),
            ('production', 'Production Order'),
            ('subcontract', 'Subcontract Order'),
            ('subcontract_requisition', 'Subcontract Requisition'),
            ('intercompany', 'Intercompany Demand'),
        ],
        string='Release Type',
        required=True,
        default='purchase_requisition',
    )
    supplier_id = fields.Many2one(
        comodel_name='res.partner',
        string='Supplier',
        ondelete='set null',
        check_company=True,
    )
    planner_id = fields.Many2one(
        comodel_name='res.users',
        string='Planner',
        default=lambda self: self.env.user,
    )
    workshop_id = fields.Many2one(
        comodel_name='sn.mrp.workshop',
        string='Workshop',
        ondelete='set null',
        check_company=True,
    )
    subcontractor_id = fields.Many2one(
        comodel_name='res.partner',
        string='Subcontractor',
        ondelete='set null',
        check_company=True,
    )
    state = fields.Selection(
        selection=[
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('partial', 'Partially Released'),
            ('released', 'Released to Supply'),
            ('closed', 'Closed'),
        ],
        string='Status',
        default='draft',
        required=True,
        copy=False,
    )
    data_source = fields.Selection(
        selection=[
            ('compute', 'Computed'),
            ('manual', 'Manual'),
            ('split', 'Split'),
            ('merge', 'Merged'),
        ],
        string='Data Source',
        default='compute',
        required=True,
    )
    purchase_request_ids = fields.Many2many(
        comodel_name='purchase.request',
        relation='sn_mrp_plan_purchase_request_rel',
        column1='plan_id',
        column2='request_id',
        string='Purchase Requests',
        copy=False,
        readonly=True,
    )
    purchase_order_ids = fields.Many2many(
        comodel_name='purchase.order',
        relation='sn_mrp_plan_purchase_order_rel',
        column1='plan_id',
        column2='order_id',
        string='Purchase Orders',
        copy=False,
        readonly=True,
    )
    production_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='sn_mrp_plan_production_rel',
        column1='plan_id',
        column2='production_id',
        string='Production Orders',
        copy=False,
        readonly=True,
    )
    line_ids = fields.One2many(
        comodel_name='sn.mrp.plan.line',
        inverse_name='plan_id',
        string='Components',
    )
    source_ids = fields.One2many(
        comodel_name='sn.mrp.plan.source',
        inverse_name='plan_id',
        string='Merged Demand Documents',
        readonly=True,
        help='Demand documents of a plan order merged from several documents.',
    )
    source_names = fields.Char(
        string='Source Documents',
        compute='_compute_source_names',
        help='Sales orders, production orders and stock build orders the plan '
             'order supplies.',
    )
    purchase_request_count = fields.Integer(compute='_compute_document_counts')
    intercompany_order_ids = fields.Many2many(
        comodel_name='sale.order',
        relation='sn_mrp_plan_sale_order_rel',
        column1='plan_id',
        column2='order_id',
        string='Intercompany Orders',
        copy=False,
        readonly=True,
    )
    intercompany_order_count = fields.Integer(compute='_compute_document_counts')
    purchase_order_count = fields.Integer(compute='_compute_document_counts')
    production_count = fields.Integer(compute='_compute_document_counts')
    child_plan_count = fields.Integer(
        string='Child Plans',
        compute='_compute_document_counts',
    )

    @api.depends('purchase_request_ids', 'purchase_order_ids', 'production_ids',
                 'intercompany_order_ids', 'child_plan_ids')
    def _compute_document_counts(self):
        for plan in self:
            plan.purchase_request_count = len(plan.purchase_request_ids)
            plan.purchase_order_count = len(plan.purchase_order_ids)
            plan.production_count = len(plan.production_ids)
            plan.intercompany_order_count = len(plan.intercompany_order_ids)
            plan.child_plan_count = len(plan.child_plan_ids)

    def action_view_purchase_requests(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'purchase_request.purchase_request_form_action')
        action['domain'] = [('id', 'in', self.purchase_request_ids.ids)]
        return action

    def action_view_purchase_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('purchase.purchase_rfq')
        action['domain'] = [('id', 'in', self.purchase_order_ids.ids)]
        return action

    def action_view_productions(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('mrp.mrp_production_action')
        action['domain'] = [('id', 'in', self.production_ids.ids)]
        return action

    def action_view_intercompany_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('sale.action_orders')
        action['domain'] = [('id', 'in', self.intercompany_order_ids.ids)]
        return action

    def action_view_child_plans(self):
        """Open the plan orders of the components this plan was exploded into."""
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_mrp_plan')
        action['domain'] = [('parent_id', '=', self.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def action_view_stock_build(self):
        """Open the stock build order this plan was computed for."""
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_stock_build')
        action['res_id'] = self.stock_build_id.id
        action['view_mode'] = 'form'
        action['views'] = [(False, 'form')]
        action['target'] = 'current'
        return action

    @api.depends('source_ids', 'sale_order_id', 'production_id', 'stock_build_id')
    def _compute_source_names(self):
        for plan in self:
            if plan.source_ids:
                documents = (plan.source_ids.sale_order_id.mapped('name')
                             + plan.source_ids.production_id.mapped('name')
                             + plan.source_ids.stock_build_id.mapped('name'))
            else:
                documents = plan.sale_order_id.mapped('name') \
                    + plan.production_id.mapped('name') \
                    + plan.stock_build_id.mapped('name')
            plan.source_names = ', '.join(dict.fromkeys(documents))

    def _sn_document_share(self, sale_id=False, production_id=False):
        """Remaining quantity of the plan order planned for one document.

        A plan order of one document holds its whole remaining quantity for
        it. A merged plan order shares its remaining quantity among its
        sources, in proportion to the quantity each source asked.
        """
        self.ensure_one()
        if not self.source_ids:
            if sale_id and self.sale_order_id.id == sale_id:
                return self.remaining_qty
            if production_id and self.production_id.id == production_id:
                return self.remaining_qty
            return 0.0
        total = sum(self.source_ids.mapped('qty'))
        if total <= 0:
            return 0.0
        matched = sum(
            source.qty for source in self.source_ids
            if (sale_id and source.sale_order_id.id == sale_id)
            or (production_id and source.production_id.id == production_id))
        return self.remaining_qty * matched / total

    def _origin_names(self):
        """Document names of the released order: the plans and their builds."""
        names = list(self.mapped('name')) + list(
            self.stock_build_id.mapped('name'))
        return ', '.join(dict.fromkeys(names))

    @api.depends('confirm_qty', 'released_qty')
    def _compute_remaining_qty(self):
        for plan in self:
            plan.remaining_qty = max(plan.confirm_qty - plan.released_qty, 0.0)

    @api.constrains('plan_start_date', 'plan_finish_date')
    def _check_plan_dates(self):
        for plan in self:
            if (plan.plan_start_date and plan.plan_finish_date
                    and plan.plan_finish_date < plan.plan_start_date):
                raise ValidationError(_(
                    'Plan order %(plan)s finishes before it starts: the suggested '
                    'finish date %(finish)s is earlier than the suggested start '
                    'date %(start)s.',
                    plan=plan.name, finish=plan.plan_finish_date,
                    start=plan.plan_start_date))

    def _plan_datetime(self, date, hour):
        """UTC datetime of a plan date at a local hour of the planner.

        The plan dates are calendar days; the manufacturing order needs a
        moment. The day is read in the time zone of the user (China by default)
        so that the order keeps the same calendar day, hence the same month in
        its number, whatever the server time zone.
        """
        if not date:
            return False
        tz = pytz.timezone(self.env.user.tz or 'Asia/Shanghai')
        local = tz.localize(datetime.combine(date, time(hour, 0)))
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    def _release_qty(self):
        self.ensure_one()
        remaining = max(self.confirm_qty - self.released_qty, 0.0)
        if self.release_now_qty > 0:
            return min(self.release_now_qty, remaining)
        return remaining

    @api.model_create_multi
    def create(self, vals_list):
        counters = {}
        runs = {}
        for vals in vals_list:
            run_id = vals.get('run_id')
            if not run_id:
                if vals.get('name', '/') == '/':
                    company = self.env['res.company'].browse(
                        vals.get('company_id')) if vals.get('company_id') else self.env.company
                    vals['name'] = self.env['ir.sequence']._sn_next_by_company(
                        'sn.mrp.plan', company) or '/'
                continue
            if run_id not in runs:
                run = self.env['sn.mrp.run'].sudo().browse(run_id)
                context = dict(self.env.context)
                if run.company_id:
                    context['allowed_company_ids'] = [run.company_id.id]
                run_env = self.env(context=context, su=True)['sn.mrp.run'].browse(run_id)
                runs[run_id] = run_env
                counters[run_id] = len(run_env.plan_ids)
            counters[run_id] += 1
            vals['name'] = '%s-%02d' % (runs[run_id].name, counters[run_id])
        plans = super().create(vals_list)
        self.env['sn.replenishment.demand']._mark_stale(plans.mapped('company_id'))
        return plans

    def write(self, vals):
        supply_type = RELEASE_TYPE_SUPPLY_TYPE.get(vals.get('release_type'))
        if supply_type and 'supply_type' not in vals:
            vals = dict(vals, supply_type=supply_type)
        res = super().write(vals)
        if {'state', 'confirm_qty', 'released_qty', 'location_id', 'company_id'} & set(vals):
            self.env['sn.replenishment.demand']._mark_stale(self.mapped('company_id'))
        return res

    @api.onchange('release_type')
    def _onchange_release_type(self):
        supply_type = RELEASE_TYPE_SUPPLY_TYPE.get(self.release_type)
        if supply_type:
            self.supply_type = supply_type

    def unlink(self):
        companies = self.mapped('company_id')
        res = super().unlink()
        self.env['sn.replenishment.demand']._mark_stale(companies)
        return res

    def action_confirm(self):
        for plan in self:
            if plan.confirm_qty <= 0:
                raise UserError(_('Plan order %(plan)s has no confirmed quantity.', plan=plan.name))
        self.write({'state': 'confirmed'})

    def action_release(self):
        plans = self.filtered(
            lambda plan: plan.state in ('draft', 'confirmed', 'partial')
            and plan._release_qty() > 0)
        if not plans:
            return True
        quantities = {plan.id: plan._release_qty() for plan in plans}
        for company in plans.company_id:
            context = dict(self.env.context, allowed_company_ids=[company.id])
            scoped = plans.filtered(
                lambda plan, c=company: plan.company_id == c).with_env(
                    self.env(context=context))
            scoped._release_purchase_requisitions()
            scoped._release_purchase_orders()
            for plan in scoped.filtered(
                    lambda plan: plan.release_type in ('production', 'subcontract')):
                release = getattr(plan, '_release_%s' % plan.release_type)
                release()
            scoped._release_intercompanies()
            for plan in scoped:
                plan.released_qty += quantities[plan.id]
                if plan.released_qty >= plan.confirm_qty - 0.0001:
                    plan.state = 'released'
                elif plan.released_qty > 0:
                    plan.state = 'partial'
                else:
                    plan.state = 'confirmed'
            scoped.write({'release_now_qty': 0.0})
        return True

    def action_close(self):
        self.write({'state': 'closed'})

    def _release_purchase_requisitions(self):
        """One request per company and planner, one line per material."""
        plans = self.filtered(lambda plan: plan.release_type in (
            'purchase_requisition', 'subcontract_requisition'))
        plans.filtered(
            lambda plan: plan.release_type == 'subcontract_requisition',
        )._prepare_subcontract_releases()
        groups = defaultdict(lambda: self.env['sn.mrp.plan'])
        for plan in plans:
            groups[
                (plan.company_id.id, plan.planner_id.id or self.env.uid,
                 plan.release_type)
            ] |= plan
        for (company_id, user_id, _release_type), group in groups.items():
            request = self.env['purchase.request'].sudo().create({
                'requested_by': user_id,
                'company_id': company_id,
                'origin': group._origin_names(),
                'line_ids': [
                    Command.create(vals) for vals in group._merged_purchase_line_vals()
                ],
            })
            group.sudo().purchase_request_ids = [Command.link(request.id)]

    def _prepare_subcontract_releases(self):
        """Make the subcontractor of every plan valid before any request."""
        for plan in self:
            plan._prepare_subcontract_release()

    def _prepare_subcontract_release(self):
        """Check the subcontractor and its vendor price before release."""
        self.ensure_one()
        subcontractor = self._get_subcontractor()
        self.bom_id._sn_ensure_subcontractor(subcontractor)
        product = self.product_id.with_company(self.company_id)
        seller = product._select_seller(
            partner_id=subcontractor, quantity=self._release_qty())
        if not seller:
            seller = product.seller_ids.filtered(
                lambda item: item.partner_id == subcontractor
                and (not item.company_id or item.company_id == self.company_id)
                and (not item.partner_id.company_id
                     or item.partner_id.company_id == self.company_id))[:1]
        if not seller:
            raise UserError(_(
                'Product %(product)s has no vendor price for the subcontractor '
                '%(subcontractor)s: add it to the vendor pricelist.',
                product=self.product_id.display_name,
                subcontractor=subcontractor.display_name))
        return subcontractor

    def _requisition_subcontractor(self):
        self.ensure_one()
        if self.release_type != 'subcontract_requisition':
            return self.env['res.partner']
        return self._get_subcontractor()

    def _release_purchase_orders(self):
        """One request for quotation per company and vendor, one line per material."""
        plans = self.filtered(lambda plan: plan.release_type == 'purchase_order')
        groups = defaultdict(lambda: self.env['sn.mrp.plan'])
        for plan in plans:
            groups[(plan.company_id.id, plan._get_supplier().id)] |= plan
        for (company_id, supplier_id), group in groups.items():
            order = self.env['purchase.order'].sudo().create({
                'partner_id': supplier_id,
                'company_id': company_id,
                'origin': group._origin_names(),
                'order_line': [
                    Command.create(vals) for vals in group._merged_purchase_line_vals(order=True)
                ],
            })
            group.sudo().purchase_order_ids = [Command.link(order.id)]

    def _merged_purchase_line_vals(self, order=False):
        """Merge the plans of the same product into one purchasing line.

        A purchase requisition of a subcontracting plan also keeps the
        subcontractor: two plans of the same material for different
        subcontractors must stay on separate request lines.
        """
        merged = {}
        for plan in self:
            date = plan.plan_finish_date or plan.demand_date or fields.Date.today()
            subcontractor = self.env['res.partner'] if order else \
                plan._requisition_subcontractor()
            key = (plan.product_id.id, subcontractor.id or 0)
            values = merged.get(key)
            if not values:
                merged[key] = {
                    'plan': plan,
                    'qty': plan._release_qty(),
                    'date': date,
                    'subcontractor': subcontractor,
                }
            else:
                values['qty'] += plan._release_qty()
                if date and (not values['date'] or date < values['date']):
                    values['date'] = date
        return [
            values['plan']._purchase_line_vals(
                order=order, qty=values['qty'], date=values['date'],
                subcontractor=values['subcontractor'])
            for values in merged.values()
        ]

    def _release_production(self):
        self.ensure_one()
        if not self.bom_id:
            raise UserError(_('Plan order %(plan)s has no bill of materials.', plan=self.name))
        # The order runs on the workshop of its bill of materials: the type also
        # gives the source and destination locations and the order number.
        warehouse = self.orderpoint_id.warehouse_id or self.env['stock.warehouse'].search(
            [('company_id', '=', self.company_id.id)], limit=1)
        picking_type = self.bom_id.picking_type_id or (
            warehouse.manu_type_id if warehouse else self.env['stock.picking.type'])
        # The rule and the sales order of the plan are handed to the order: the
        # rule keeps the quantity of the order in the replenishment forecast so
        # a new calculation does not order it again, and the sales reference
        # keeps the components of the order on the sales document they serve.
        values = {
            'product_id': self.product_id.id,
            'bom_id': self.bom_id.id,
            'picking_type_id': picking_type.id or False,
            'product_qty': self._release_qty(),
            'product_uom_id': self.product_uom_id.id,
            'company_id': self.company_id.id,
            'origin': self.name,
            'orderpoint_id': self.orderpoint_id.id or False,
            'reference_ids': [Command.set(self._sale_references().ids)],
            'date_deadline': self.plan_finish_date and fields.Datetime.to_datetime(self.plan_finish_date),
        }
        # The planned start of the order is the suggested start of the plan:
        # the order number takes its year and month from the planned start,
        # so a plan dated next month gives an order numbered in next month.
        date_start = self._plan_datetime(self.plan_start_date, 8)
        if date_start:
            values['date_start'] = date_start
        production = self.env['mrp.production'].sudo().create(values)
        self.sudo().production_ids = [Command.link(production.id)]

    def _sale_references(self):
        """Stock references of the sales order, shared with the released orders."""
        self.ensure_one()
        sale = self.sale_order_id
        if not sale or 'stock_reference_ids' not in sale._fields:
            return self.env['stock.reference']
        return sale.sudo().stock_reference_ids

    def _release_subcontract(self):
        """Create the purchase order to the subcontractor.

        Subcontracting is a purchase of the finished product to the
        subcontractor in Odoo: confirming the purchase order creates the
        receipt and ``mrp_subcontracting`` generates the subcontracting
        manufacturing order from the receipt move. The plan order therefore
        creates the RFQ to the subcontractor and does not create a
        manufacturing order itself.
        """
        self.ensure_one()
        subcontractor = self._prepare_subcontract_release()
        order = self.env['purchase.order'].sudo().create({
            'partner_id': subcontractor.id,
            'company_id': self.company_id.id,
            'origin': self._origin_names(),
            'order_line': [
                Command.create(self._purchase_line_vals(
                    order=True, supplier=subcontractor)),
            ],
        })
        references = self._sale_references()
        if references:
            order.sudo().write({
                'reference_ids': [Command.set(references.ids)],
            })
        self.sudo().purchase_order_ids = [Command.link(order.id)]

    def _get_subcontractor(self):
        self.ensure_one()
        if not self.bom_id or self.bom_id.type != 'subcontract':
            raise UserError(_(
                'Plan order %(plan)s needs a subcontracting bill of materials.',
                plan=self.name))
        subcontractor = self.subcontractor_id or self.bom_id.subcontractor_ids[:1]
        if not subcontractor:
            raise UserError(_(
                'Plan order %(plan)s has no subcontractor: set one on the bill '
                'of materials or on the plan order.', plan=self.name))
        return subcontractor

    def _release_intercompanies(self):
        """One inter-company sale order per buyer, one line per material.

        The plan is computed in the supplying company: the confirmed sale order
        is turned into the purchase order of the buying company by the trade
        agreement of sn_wsd_inter_company.
        """
        plans = self.filtered(lambda plan: plan.release_type == 'intercompany')
        groups = defaultdict(lambda: self.env['sn.mrp.plan'])
        for plan in plans:
            agreement, buyer = plan._intercompany_target()
            groups[(plan.company_id.id, agreement.id, buyer.id)] |= plan
        for (company_id, agreement_id, buyer_id), group in groups.items():
            agreement = self.env['sn.intercompany.agreement'].sudo().browse(agreement_id)
            buyer = self.env['res.company'].browse(buyer_id)
            lines = {}
            dates = []
            for plan in group:
                price = plan.product_id.lst_price or plan.product_id.standard_price
                if hasattr(agreement, '_price_for'):
                    price = agreement._price_for(plan.product_id, price, buyer)
                values = lines.get(plan.product_id.id)
                if not values:
                    lines[plan.product_id.id] = {
                        'product_id': plan.product_id.id,
                        'product_uom_qty': plan._release_qty(),
                        'price_unit': price,
                    }
                else:
                    values['product_uom_qty'] += plan.confirm_qty
                if plan.plan_finish_date or plan.demand_date:
                    dates.append(plan.plan_finish_date or plan.demand_date)
            order = self.env['sale.order'].sudo().with_company(
                self.env['res.company'].browse(company_id)).with_context(
                    sn_skip_zero_price_check=True).create({
                        'partner_id': buyer.partner_id.id,
                        'date_order': fields.Datetime.now(),
                        'commitment_date': fields.Datetime.to_datetime(
                            min(dates) if dates else fields.Date.today()),
                        'order_line': [Command.create(vals) for vals in lines.values()],
                    })
            order.action_confirm()
            group.sudo().intercompany_order_ids = [Command.link(order.id)]

    def _intercompany_target(self):
        self.ensure_one()
        company = self.company_id
        agreement = self.env['sn.intercompany.agreement'].sudo().search([
            ('state', '=', 'running'), ('active', '=', True),
            '|',
            '&', ('company_a_id', '=', company.id), ('a_sells_to_b', '=', True),
            '&', ('company_b_id', '=', company.id), ('b_sells_to_a', '=', True),
        ], limit=1)
        if not agreement:
            raise UserError(_(
                'No running inter-company agreement sells from %(company)s to '
                'another company.', company=company.name))
        buyer = agreement.company_b_id if agreement.company_a_id == company else agreement.company_a_id
        if not buyer.partner_id:
            raise UserError(_('Company %(company)s has no partner.', company=buyer.name))
        return agreement, buyer

    def _purchase_line_vals(self, order=False, qty=None, date=None, supplier=False,
                            subcontractor=False):
        self.ensure_one()
        quantity = qty if qty is not None else self._release_qty()
        date = date or self.plan_finish_date or self.demand_date or fields.Date.today()
        supplier = supplier or subcontractor or self._get_supplier()
        seller = self.product_id.with_company(self.company_id)._select_seller(
            partner_id=supplier, quantity=quantity)
        vals = {
            'product_id': self.product_id.id,
            'product_qty': quantity,
            'product_uom_id': self.product_id.uom_id.id,
            'name': self.product_id.display_name,
        }
        if order:
            vals.update({
                'price_unit': seller.price if seller else self.product_id.standard_price,
                'date_planned': fields.Datetime.to_datetime(date),
            })
        else:
            vals['date_required'] = date
            if subcontractor:
                vals['sn_subcontractor_id'] = subcontractor.id
        return vals

    def _get_supplier(self):
        self.ensure_one()
        if self.supplier_id:
            return self.supplier_id
        seller = self.product_id.with_company(self.company_id).seller_ids.filtered(
            lambda item: (
                not item.company_id or item.company_id == self.company_id)
            and (not item.partner_id.company_id
                 or item.partner_id.company_id == self.company_id))[:1]
        if not seller:
            raise UserError(_(
                'Plan order %(plan)s has no supplier: add a vendor to the product.',
                plan=self.name))
        return seller.partner_id


class SnMrpPlanLine(models.Model):
    """Material requirement of a manufactured plan order (the BOM explosion)."""

    _name = 'sn.mrp.plan.line'
    _description = 'Plan Order Component'
    _order = 'plan_id, sequence, id'
    _check_company_auto = True

    plan_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Plan Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        related='plan_id.company_id',
        store=True,
        index=True,
        readonly=True,
    )
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Component Material',
        required=True,
        ondelete='restrict',
        check_company=True,
    )
    product_uom_id = fields.Many2one(
        related='product_id.uom_id',
        string='Unit',
    )
    bom_line_id = fields.Many2one(
        comodel_name='mrp.bom.line',
        string='Bill of Materials Line',
        ondelete='set null',
        check_company=True,
    )
    dosage_type = fields.Selection(
        selection=[
            ('fixed', 'Fixed'),
            ('variable', 'Variable'),
        ],
        string='Dosage Type',
        default='variable',
    )
    std_qty = fields.Float(
        string='Standard Quantity',
        digits='Product Unit',
    )
    plan_qty = fields.Float(
        string='Planned Issue Quantity',
        digits='Product Unit',
    )
    must_qty = fields.Float(
        string='Quantity to Issue',
        digits='Product Unit',
        help='Quantity still missing after the stock and the planned supply of '
             'the component: it is the quantity planned for the components.',
    )
    available_qty = fields.Float(
        string='Available Quantity',
        digits='Product Unit',
        help='Stock and planned supply of the component that covers part of the '
             'standard quantity when the plan order is computed.',
    )
    child_plan_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Child Plan Order',
        ondelete='set null',
        check_company=True,
        help='Plan order of this component, created when the parent order was '
             'exploded.',
    )
    scrap_rate = fields.Float(
        string='Scrap Rate',
        digits='Percent',
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Location',
        ondelete='set null',
        check_company=True,
    )
    supply_type = fields.Selection(
        selection=[
            ('purchase', 'Purchase'),
            ('subcontract', 'Subcontract'),
            ('manufacture', 'Manufacture'),
        ],
        string='Supply Type',
        default='purchase',
    )
    offset_days = fields.Integer(string='Offset (Days)')


class SnMrpPlanSource(models.Model):
    """One demand document behind a plan order merged from several documents.

    A merged plan order supplies the same material for several sales orders,
    production orders or stock build orders. Each source keeps the document and
    the quantity it asked, so the shortage of a document still sees the part of
    the plan order planned for it and a new calculation does not plan it again.
    """

    _name = 'sn.mrp.plan.source'
    _description = 'Plan Order Demand Source'
    _order = 'plan_id, demand_date, id'
    _check_company_auto = True

    plan_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Plan Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(
        related='plan_id.company_id',
        store=True,
        index=True,
    )
    demand_type = fields.Selection(
        selection=[
            ('sale', 'Sales Order'),
            ('forecast', 'Forecast'),
            ('production', 'Production Order'),
            ('subcontract', 'Subcontract Order'),
            ('stock_build', 'Stock Build Order'),
            ('safety_stock', 'Safety Stock'),
            ('intercompany', 'Intercompany Demand'),
            ('plan', 'Plan Order'),
        ],
        string='Demand Source',
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sales Order',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Sales Order Line',
        ondelete='set null',
        check_company=True,
    )
    customer_id = fields.Many2one(
        related='sale_order_id.partner_id',
        string='Customer',
    )
    production_id = fields.Many2one(
        comodel_name='mrp.production',
        string='Production Order',
        ondelete='set null',
        index=True,
        check_company=True,
    )
    stock_build_id = fields.Many2one(
        comodel_name='sn.stock.build.order',
        string='Stock Build Order',
        ondelete='set null',
        check_company=True,
    )
    parent_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Parent Plan Order',
        ondelete='set null',
        check_company=True,
    )
    demand_qty = fields.Float(
        string='Net Demand',
        digits='Product Unit',
    )
    qty = fields.Float(
        string='Suggested Quantity',
        digits='Product Unit',
        help='Part of the suggested quantity of the plan order planned for '
             'this document.',
    )
    demand_date = fields.Date(string='Demand Date')
