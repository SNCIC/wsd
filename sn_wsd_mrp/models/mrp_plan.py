from odoo import _, api, fields, models
from odoo.exceptions import UserError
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
        default=lambda self: self.env['ir.sequence'].next_by_code('sn.mrp.run') or '/',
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
    note = fields.Text(string='Note')

    @api.depends('plan_ids')
    def _compute_plan_count(self):
        for run in self:
            run.plan_count = len(run.plan_ids)

    def action_close(self):
        self.write({'state': 'closed'})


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
        default=lambda self: self.env['ir.sequence'].next_by_code('sn.mrp.plan') or '/',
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
    )
    demand_type = fields.Selection(
        selection=[
            ('sale', 'Sales Order'),
            ('forecast', 'Forecast'),
            ('production', 'Production Order'),
            ('subcontract', 'Subcontract Order'),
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
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Sales Order Line',
        ondelete='set null',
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
    )
    orderpoint_id = fields.Many2one(
        comodel_name='stock.warehouse.orderpoint',
        string='Replenishment Rule',
        ondelete='set null',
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
    demand_date = fields.Date(string='Demand Date')
    plan_start_date = fields.Date(string='Suggested Start Date')
    plan_finish_date = fields.Date(string='Suggested Finish Date')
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
            ('production_line', 'Production Line'),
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
    )
    production_line_id = fields.Many2one(
        comodel_name='sn.mrp.production.line',
        string='Production Line',
        ondelete='set null',
    )
    subcontractor_id = fields.Many2one(
        comodel_name='res.partner',
        string='Subcontractor',
        ondelete='set null',
    )
    state = fields.Selection(
        selection=[
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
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
    mes_order_ids = fields.Many2many(
        comodel_name='sn.wsd.mes.order',
        relation='sn_mrp_plan_mes_order_rel',
        column1='plan_id',
        column2='mes_order_id',
        string='MES Orders',
        copy=False,
        readonly=True,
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
    mes_order_count = fields.Integer(compute='_compute_document_counts')
    purchase_order_count = fields.Integer(compute='_compute_document_counts')
    production_count = fields.Integer(compute='_compute_document_counts')

    @api.depends('purchase_request_ids', 'purchase_order_ids', 'production_ids',
                 'mes_order_ids', 'intercompany_order_ids')
    def _compute_document_counts(self):
        for plan in self:
            plan.purchase_request_count = len(plan.purchase_request_ids)
            plan.purchase_order_count = len(plan.purchase_order_ids)
            plan.production_count = len(plan.production_ids)
            plan.mes_order_count = len(plan.mes_order_ids)
            plan.intercompany_order_count = len(plan.intercompany_order_ids)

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

    def action_view_mes_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('sn_wsd_mrp.action_sn_wsd_mes_orders')
        action['domain'] = [('id', 'in', self.mes_order_ids.ids)]
        return action

    def action_confirm(self):
        for plan in self:
            if plan.confirm_qty <= 0:
                raise UserError(_('Plan order %(plan)s has no confirmed quantity.', plan=plan.name))
        self.write({'state': 'confirmed'})

    def action_release(self):
        released = self.env['sn.mrp.plan']
        for plan in self:
            if plan.state not in ('draft', 'confirmed'):
                continue
            if plan.confirm_qty <= 0:
                continue
            release = getattr(plan, '_release_%s' % plan.release_type, None)
            if not release:
                raise UserError(_(
                    'Releasing plan order %(plan)s as %(type)s is not available yet.',
                    plan=plan.name, type=plan.release_type))
            release()
            plan.state = 'released'
            released |= plan
        return True

    def action_close(self):
        self.write({'state': 'closed'})

    def _release_purchase_requisition(self):
        self.ensure_one()
        request = self.env['purchase.request'].sudo().create({
            'requested_by': self.planner_id.id or self.env.uid,
            'company_id': self.company_id.id,
            'origin': self.name,
            'line_ids': [Command.create(self._purchase_line_vals())],
        })
        self.sudo().purchase_request_ids = [Command.link(request.id)]

    def _release_purchase_order(self):
        self.ensure_one()
        supplier = self._get_supplier()
        order = self.env['purchase.order'].sudo().create({
            'partner_id': supplier.id,
            'company_id': self.company_id.id,
            'origin': self.name,
            'order_line': [Command.create(self._purchase_line_vals(order=True))],
        })
        self.sudo().purchase_order_ids = [Command.link(order.id)]

    def _release_production(self):
        self.ensure_one()
        if not self.bom_id:
            raise UserError(_('Plan order %(plan)s has no bill of materials.', plan=self.name))
        production = self.env['mrp.production'].sudo().create({
            'product_id': self.product_id.id,
            'bom_id': self.bom_id.id,
            'product_qty': self.confirm_qty,
            'product_uom_id': self.product_uom_id.id,
            'company_id': self.company_id.id,
            'origin': self.name,
            'date_start': self.plan_start_date and fields.Datetime.to_datetime(self.plan_start_date),
            'date_deadline': self.plan_finish_date and fields.Datetime.to_datetime(self.plan_finish_date),
        })
        self.sudo().production_ids = [Command.link(production.id)]


    def _release_subcontract(self):
        """Create the subcontracting manufacturing order (Odoo standard)."""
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
        company = self.company_id
        if 'subcontractor_id' not in self.env['mrp.production']._fields:
            raise UserError(_('The subcontracting module is not installed.'))
        location = False
        if 'property_stock_subcontractor' in subcontractor._fields:
            location = subcontractor.with_company(company).property_stock_subcontractor
        location = location or getattr(company, 'subcontracting_location_id', False)
        if not location:
            raise UserError(_('The subcontracting location is not configured.'))
        warehouse = self.orderpoint_id.warehouse_id or self.env['stock.warehouse'].search(
            [('company_id', '=', company.id)], limit=1)
        vals = {
            'company_id': company.id,
            'subcontractor_id': subcontractor.id,
            'product_id': self.product_id.id,
            'product_uom_id': self.product_uom_id.id,
            'bom_id': self.bom_id.id,
            'location_src_id': location.id,
            'location_dest_id': location.id,
            'product_qty': self.confirm_qty,
            'origin': self.name,
        }
        if warehouse and 'subcontracting_type_id' in warehouse._fields \
                and warehouse.subcontracting_type_id:
            vals['picking_type_id'] = warehouse.subcontracting_type_id.id
        if self.plan_start_date:
            vals['date_start'] = fields.Datetime.to_datetime(self.plan_start_date)
        if self.plan_finish_date:
            vals['date_deadline'] = fields.Datetime.to_datetime(self.plan_finish_date)
        production = self.env['mrp.production'].sudo().create(vals)
        self.sudo().production_ids = [Command.link(production.id)]

    def _release_production_line(self):
        """Create the manufacturing order and schedule it on the production line."""
        self.ensure_one()
        line = self.production_line_id or self.workshop_id.production_line_ids[:1]
        if not line:
            raise UserError(_(
                'Plan order %(plan)s has no production line: set the workshop or '
                'the line of the plan order.', plan=self.name))
        self._release_production()
        production = self.production_ids[:1]
        side = 'single'
        board_side = getattr(self.product_id, 'x_board_side', False)
        if board_side == 'double':
            side = 'top'
        mes = self.env['sn.wsd.mes.order'].sudo().create({
            'production_id': production.id,
            'production_line_id': line.id,
            'date_plan': self.plan_start_date or self.demand_date or fields.Date.context_today(self),
            'planned_qty': self.confirm_qty,
            'x_side': side,
        })
        self.sudo().mes_order_ids = [Command.link(mes.id)]


    def _release_intercompany(self):
        """Sell the supply to the counterpart company under the agreement.

        The plan is computed in the supplying company: the inter-company sale
        order confirmed here is turned into the matching purchase order of the
        buying company by the trade agreement of sn_wsd_inter_company.
        """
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
        partner = buyer.partner_id
        if not partner:
            raise UserError(_('Company %(company)s has no partner.', company=buyer.name))
        price = self.product_id.lst_price or self.product_id.standard_price
        if hasattr(agreement, '_price_for'):
            price = agreement._price_for(self.product_id, price, buyer)
        order = self.env['sale.order'].sudo().with_company(company).with_context(
            sn_skip_zero_price_check=True).create({
                'partner_id': partner.id,
                'date_order': fields.Datetime.now(),
                'commitment_date': fields.Datetime.to_datetime(
                    self.plan_finish_date or self.demand_date or fields.Date.today()),
                'order_line': [Command.create({
                    'product_id': self.product_id.id,
                    'product_uom_qty': self.confirm_qty,
                    'price_unit': price,
                })],
            })
        order.action_confirm()
        self.sudo().intercompany_order_ids = [Command.link(order.id)]

    def _purchase_line_vals(self, order=False):
        self.ensure_one()
        supplier = self._get_supplier()
        seller = self.product_id.with_company(self.company_id)._select_seller(
            partner_id=supplier, quantity=self.confirm_qty)
        vals = {
            'product_id': self.product_id.id,
            'product_qty': self.confirm_qty,
            'product_uom_id': self.product_id.uom_id.id,
            'name': self.product_id.display_name,
        }
        if order:
            vals.update({
                'price_unit': seller.price if seller else self.product_id.standard_price,
                'date_planned': fields.Datetime.to_datetime(
                    self.plan_finish_date or self.demand_date or fields.Date.today()),
            })
        else:
            vals['date_required'] = self.demand_date or fields.Date.today()
        return vals

    def _get_supplier(self):
        self.ensure_one()
        if self.supplier_id:
            return self.supplier_id
        seller = self.product_id.seller_ids[:1]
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

    plan_id = fields.Many2one(
        comodel_name='sn.mrp.plan',
        string='Plan Order',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Component Material',
        required=True,
        ondelete='restrict',
    )
    product_uom_id = fields.Many2one(
        related='product_id.uom_id',
        string='Unit',
    )
    bom_line_id = fields.Many2one(
        comodel_name='mrp.bom.line',
        string='Bill of Materials Line',
        ondelete='set null',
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
    )
    scrap_rate = fields.Float(
        string='Scrap Rate',
        digits='Percent',
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Location',
        ondelete='set null',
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
