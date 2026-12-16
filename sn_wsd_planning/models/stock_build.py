from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command


class SnStockBuildOrder(models.Model):
    """Stock build order: the demand document of a product made for stock.

    A sale order line and a manufacturing order are demand documents: the
    replenishment calculation splits the shortage of a rule over them. A
    product made for stock has no such document, so its quantity was never
    calculated. This order is that document. It carries the quantity and the
    date the product is built for, and it is a planning document only: it
    creates no stock move, so the forecast and the picking lists are untouched.
    """

    _name = 'sn.stock.build.order'
    _description = 'Stock Build Order'
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Number',
        required=True,
        copy=False,
        readonly=True,
        default='/',
    )
    date = fields.Date(
        string='Required Date',
        required=True,
        default=fields.Date.context_today,
        help='Date the stock is built for: the demand date of the plan orders.',
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    warehouse_id = fields.Many2one(
        comodel_name='stock.warehouse',
        string='Warehouse',
        required=True,
        check_company=True,
        default=lambda self: self._default_warehouse(),
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Location',
        required=True,
        check_company=True,
        default=lambda self: self._default_location(),
        help='Stock the product is built into, the location of its replenishment rule.',
    )
    user_id = fields.Many2one(
        comodel_name='res.users',
        string='Planner',
        default=lambda self: self.env.user,
    )
    state = fields.Selection(
        selection=[
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('done', 'Done'),
            ('cancel', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        copy=False,
    )
    note = fields.Text(string='Note')
    line_ids = fields.One2many(
        comodel_name='sn.stock.build.line',
        inverse_name='order_id',
        string='Products',
    )
    plan_ids = fields.One2many(
        comodel_name='sn.mrp.plan',
        inverse_name='stock_build_id',
        string='Plan Orders',
        readonly=True,
    )
    plan_count = fields.Integer(compute='_compute_document_counts')
    purchase_request_count = fields.Integer(compute='_compute_document_counts')
    purchase_order_count = fields.Integer(compute='_compute_document_counts')
    production_count = fields.Integer(compute='_compute_document_counts')
    intercompany_order_count = fields.Integer(compute='_compute_document_counts')
    product_qty = fields.Float(
        string='Quantity',
        digits='Product Unit',
        compute='_compute_quantities',
    )
    open_qty = fields.Float(
        string='Quantity Left',
        digits='Product Unit',
        compute='_compute_quantities',
        help='Quantity of the products not released to a supply document yet.',
    )

    @api.model
    def _default_warehouse(self):
        return self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1)

    @api.model
    def _default_location(self):
        return self._default_warehouse().lot_stock_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                company = self.env['res.company'].browse(
                    vals.get('company_id')) if vals.get('company_id') else self.env.company
                vals['name'] = self.env['ir.sequence']._sn_next_by_company(
                    'sn.stock.build.order', company) or '/'
        orders = super().create(vals_list)
        self.env['sn.replenishment.demand']._mark_stale(
            orders.mapped('company_id'))
        return orders

    def write(self, vals):
        res = super().write(vals)
        self.env['sn.replenishment.demand']._mark_stale(
            self.mapped('company_id'))
        return res

    def unlink(self):
        companies = self.mapped('company_id')
        res = super().unlink()
        self.env['sn.replenishment.demand']._mark_stale(companies)
        return res

    @api.onchange('company_id')
    def _onchange_company_id(self):
        if not self.company_id:
            return
        warehouse = self.env['stock.warehouse'].search([
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        self.warehouse_id = warehouse
        self.location_id = warehouse.lot_stock_id

    @api.depends('line_ids.product_qty', 'line_ids.open_qty')
    def _compute_quantities(self):
        for order in self:
            order.product_qty = sum(order.line_ids.mapped('product_qty'))
            order.open_qty = sum(order.line_ids.mapped('open_qty'))

    @api.depends('plan_ids', 'plan_ids.purchase_request_ids',
                 'plan_ids.purchase_order_ids', 'plan_ids.production_ids',
                 'plan_ids.intercompany_order_ids')
    def _compute_document_counts(self):
        for order in self:
            order.plan_count = len(order.plan_ids)
            order.purchase_request_count = len(order.plan_ids.purchase_request_ids)
            order.purchase_order_count = len(order.plan_ids.purchase_order_ids)
            order.production_count = len(order.plan_ids.production_ids)
            order.intercompany_order_count = len(
                order.plan_ids.intercompany_order_ids)

    def action_confirm(self):
        """Confirm the order and give every product its replenishment rule.

        A rule is the carrier of the planning location, the forecast and the
        supply type; the quantity of a stock build order is the document, so
        the rule itself never orders. It is created with a zero minimum and
        maximum and a manual trigger, which keeps the automatic replenishment
        and the nightly scheduler out of the product.
        """
        for order in self:
            if not order.line_ids:
                raise UserError(_('Stock build order %(order)s has no product.',
                                  order=order.name))
            for line in order.line_ids:
                if line.product_qty <= 0:
                    raise UserError(_(
                        'Stock build order %(order)s: the quantity of %(product)s '
                        'must be positive.', order=order.name,
                        product=line.product_id.display_name))
                if not line.product_id.is_storable:
                    raise UserError(_(
                        'Stock build order %(order)s: %(product)s is not a '
                        'storable product.', order=order.name,
                        product=line.product_id.display_name))
                line._sn_orderpoint()
        self.write({'state': 'confirmed'})

    def action_draft(self):
        plans = self.plan_ids.filtered(
            lambda plan: plan.state in ('draft', 'confirmed', 'partial'))
        if plans:
            raise UserError(_(
                'Close the plan orders of this stock build order first: '
                '%(plans)s.', plans=', '.join(plans.mapped('name'))))
        self.write({'state': 'draft'})

    def action_done(self):
        for order in self:
            if order.open_qty > 0:
                raise UserError(_(
                    'Stock build order %(order)s still has %(qty)s left to '
                    'release.', order=order.name, qty=order.open_qty))
        self.write({'state': 'done'})

    def action_cancel(self):
        plans = self.plan_ids.filtered(
            lambda plan: plan.state in ('draft', 'confirmed', 'partial'))
        if plans:
            raise UserError(_(
                'Close the plan orders of this stock build order first: '
                '%(plans)s.', plans=', '.join(plans.mapped('name'))))
        self.write({'state': 'cancel'})

    def action_compute(self):
        """Run the calculation for this order only."""
        self.ensure_one()
        if self.state != 'confirmed':
            raise UserError(_('Confirm the stock build order first.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Replenishment Calculation'),
            'res_model': 'sn.mrp.compute.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_scope': 'stock_build',
                'default_stock_build_ids': [Command.set(self.ids)],
                'default_company_id': self.company_id.id,
            },
        }

    def action_view_plans(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_mrp_plan')
        action['domain'] = [('stock_build_id', '=', self.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def action_view_purchase_requests(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'purchase_request.purchase_request_form_action')
        action['domain'] = [
            ('id', 'in', self.plan_ids.purchase_request_ids.ids)]
        return action

    def action_view_purchase_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'purchase.purchase_rfq')
        action['domain'] = [('id', 'in', self.plan_ids.purchase_order_ids.ids)]
        return action

    def action_view_productions(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'mrp.mrp_production_action')
        action['domain'] = [('id', 'in', self.plan_ids.production_ids.ids)]
        return action

    def action_view_intercompany_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sale.action_orders')
        action['domain'] = [
            ('id', 'in', self.plan_ids.intercompany_order_ids.ids)]
        return action


class SnStockBuildLine(models.Model):
    """One product of a stock build order, the demand of one plan order."""

    _name = 'sn.stock.build.line'
    _description = 'Stock Build Order Line'
    _order = 'order_id, sequence, id'
    _check_company_auto = True

    order_id = fields.Many2one(
        comodel_name='sn.stock.build.order',
        string='Stock Build Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one(
        related='order_id.company_id',
        store=True,
        index=True,
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        required=True,
        ondelete='restrict',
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
    product_qty = fields.Float(
        string='Quantity',
        digits='Product Unit',
        required=True,
        default=1.0,
    )
    required_date = fields.Date(
        string='Required Date',
        help='Date this product is built for, the date of the order when empty.',
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Location',
        required=True,
        check_company=True,
        help='Stock the product is built into, the location of its replenishment rule.',
    )
    orderpoint_id = fields.Many2one(
        comodel_name='stock.warehouse.orderpoint',
        string='Replenishment Rule',
        ondelete='set null',
        readonly=True,
        help='Rule carrying the planning location of the product. It never '
             'orders: the quantity of the stock build order is the demand.',
    )
    plan_ids = fields.One2many(
        comodel_name='sn.mrp.plan',
        inverse_name='stock_build_line_id',
        string='Plan Orders',
        readonly=True,
    )
    planned_qty = fields.Float(
        string='Open Plan Quantity',
        digits='Product Unit',
        compute='_compute_plan_quantities',
        help='Quantity of the open plan orders of this line.',
    )
    released_qty = fields.Float(
        string='Released Quantity',
        digits='Product Unit',
        compute='_compute_plan_quantities',
        help='Quantity of the plan orders already released to supply.',
    )
    open_qty = fields.Float(
        string='Quantity Left',
        digits='Product Unit',
        compute='_compute_plan_quantities',
    )

    _check_product_qty = models.Constraint(
        'CHECK(product_qty > 0)',
        'The quantity of a stock build order line must be positive.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        self.env['sn.replenishment.demand']._mark_stale(
            lines.mapped('order_id.company_id'))
        return lines

    def write(self, vals):
        companies = self.mapped('order_id.company_id')
        res = super().write(vals)
        self.env['sn.replenishment.demand']._mark_stale(
            companies | self.mapped('order_id.company_id'))
        return res

    def unlink(self):
        companies = self.mapped('order_id.company_id')
        res = super().unlink()
        self.env['sn.replenishment.demand']._mark_stale(companies)
        return res

    @api.depends('product_qty', 'plan_ids.state', 'plan_ids.confirm_qty',
                 'plan_ids.released_qty')
    def _compute_plan_quantities(self):
        for line in self:
            planned = 0.0
            released = 0.0
            for plan in line.plan_ids:
                if plan.state in ('draft', 'confirmed', 'partial'):
                    planned += plan.remaining_qty
                released += plan.released_qty
            line.planned_qty = planned
            line.released_qty = released
            line.open_qty = max(line.product_qty - released, 0.0)

    @api.onchange('product_id')
    def _onchange_product_id(self):
        self.location_id = self.location_id or self.order_id.location_id

    def _sn_orderpoint(self):
        """Replenishment rule of the product for the location of the line."""
        self.ensure_one()
        Orderpoint = self.env['stock.warehouse.orderpoint'].sudo().with_context(
            allowed_company_ids=[self.company_id.id])
        location = self.location_id or self.order_id.location_id
        orderpoint = Orderpoint.search([
            ('product_id', '=', self.product_id.id),
            ('location_id', '=', location.id),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if orderpoint:
            if self.orderpoint_id != orderpoint:
                self.orderpoint_id = orderpoint.id
            return orderpoint
        values = Orderpoint._get_orderpoint_values(self.product_id.id, location.id)
        values.update({
            'name': _('Stock Build Order'),
            'warehouse_id': location.warehouse_id.id or self.order_id.warehouse_id.id,
            'company_id': self.company_id.id,
        })
        orderpoint = Orderpoint.create(values)
        self.orderpoint_id = orderpoint.id
        return orderpoint
