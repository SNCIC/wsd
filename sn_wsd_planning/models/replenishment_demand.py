from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.fields import Command


class SnReplenishmentDemand(models.Model):
    """One demand document of a shortage, one row per sale line or production.

    The replenishment report aggregates a product and a location, so a
    material needed by several orders shows as a single quantity and purchasing
    cannot tell which order the material is bought for. This model splits that
    quantity by demand document and allocates the quantity to order over the
    documents, earliest required date first.
    """

    _name = 'sn.replenishment.demand'
    _description = 'Replenishment Demand'
    _order = 'product_id, required_date, id'
    _check_company_auto = True

    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        required=True,
        ondelete='cascade',
        index=True,
        check_company=True,
    )
    product_tmpl_id = fields.Many2one(
        related='product_id.product_tmpl_id',
        store=True,
        index=True,
    )
    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
    )
    product_uom_id = fields.Many2one(
        related='product_id.uom_id',
        string='Unit',
    )
    location_id = fields.Many2one(
        comodel_name='stock.location',
        string='Location',
        required=True,
        ondelete='cascade',
        check_company=True,
    )
    warehouse_id = fields.Many2one(
        related='location_id.warehouse_id',
        store=True,
    )
    orderpoint_id = fields.Many2one(
        comodel_name='stock.warehouse.orderpoint',
        string='Replenishment Rule',
        ondelete='cascade',
        index=True,
        check_company=True,
    )
    source_type = fields.Selection(
        selection=[
            ('sale', 'Sales Order'),
            ('production', 'Production Order'),
            ('stock_build', 'Stock Build Order'),
            ('other', 'Other Demand'),
        ],
        string='Demand Type',
        required=True,
    )
    stock_build_id = fields.Many2one(
        comodel_name='sn.stock.build.order',
        string='Stock Build Order',
        ondelete='set null',
        check_company=True,
    )
    stock_build_line_id = fields.Many2one(
        comodel_name='sn.stock.build.line',
        string='Stock Build Line',
        ondelete='set null',
        check_company=True,
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sales Order',
        ondelete='set null',
        check_company=True,
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Sales Order Line',
        ondelete='set null',
        check_company=True,
    )
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Customer',
        ondelete='set null',
        check_company=True,
    )
    contract_number = fields.Char(
        string='Contract',
        help='Contract number of the sale order, the order number when the '
             'order carries no contract.',
    )
    supply_order_number = fields.Char(string='Supply Order Number')
    asset_number = fields.Char(string='Asset Number')
    production_id = fields.Many2one(
        comodel_name='mrp.production',
        string='Production Order',
        ondelete='set null',
        check_company=True,
    )
    required_date = fields.Date(
        string='Required Date',
        help='Date the demand needs the material, read on the sale order line '
             'or on the production plan.',
    )
    plan_date = fields.Date(
        string='Plan Date',
        help='Earliest daily plan day of the production order.',
    )
    demand_qty = fields.Float(
        string='Demand Quantity',
        digits='Product Unit',
    )
    ordered_qty = fields.Float(
        string='Ordered Quantity',
        digits='Product Unit',
        help='Quantity already ordered for this demand by a request or a '
             'purchase order generated from this row.',
    )
    suggested_qty = fields.Float(
        string='Suggested Quantity',
        digits='Product Unit',
        help='Part of the quantity to order allocated to this demand: the '
             'quantity to order is shared over the demands, earliest required '
             'date first.',
    )
    on_hand = fields.Float(
        string='On Hand',
        digits='Product Unit',
    )
    forecast = fields.Float(
        string='Forecast',
        digits='Product Unit',
    )
    risk_level = fields.Selection(
        selection=[
            ('none', 'No Risk'),
            ('warning', 'At Risk'),
            ('critical', 'Stockout Imminent'),
        ],
        string='Stockout Risk',
    )
    stoppage_date = fields.Date(string='Stockout Date')
    move_ids = fields.Many2many(
        comodel_name='stock.move',
        relation='sn_replenishment_demand_move_rel',
        column1='demand_id',
        column2='move_id',
        string='Stock Moves',
        readonly=True,
    )

    @api.model
    def _stale_param_key(self, company_id):
        return 'sn_wsd_planning.demand_stale.%s' % company_id

    @api.model
    def _mark_stale(self, companies=None):
        """Mark the demand rows of the given companies as stale."""
        if not companies:
            companies = self.env.company
        params = self.env['ir.config_parameter'].sudo()
        for company in companies:
            if company:
                params.set_param(self._stale_param_key(company.id), '1')

    @api.model
    def _clear_stale(self, companies=None):
        if companies is None:
            companies = self.env.companies
        params = self.env['ir.config_parameter'].sudo()
        for company in companies:
            if company:
                params.set_param(self._stale_param_key(company.id), '0')

    @api.model
    def _is_stale(self, company=None):
        company = company or self.env.company
        if not self.sudo().search_count(
                [('company_id', '=', company.id)], limit=1):
            return True
        return self.env['ir.config_parameter'].sudo().get_param(
            self._stale_param_key(company.id)) == '1'

    @api.model
    def _refresh_demands(self, companies=None):
        """Rebuild the split rows of every shortage that is not snoozed.

        The rows of a stock build order are built from the order itself: it is
        a demand document without a stock move, so the report of the
        replenishment rules never lists it. Its rule is visited even when it
        has nothing to order, because the quantity of the order is the demand
        and the rule only carries the location.

        Each company is rebuilt in its own company context so the stock,
        forecast and planned supply of another company never leak in.
        """
        companies = companies if companies is not None else self.env.companies
        for company in companies:
            if company:
                self._refresh_company_demands(company)
        return True

    @api.model
    def _refresh_company_demands(self, company):
        Orderpoint = self.env['stock.warehouse.orderpoint']
        included = Orderpoint._sn_included_subtree_for_company(company)
        context = dict(
            self.env.context,
            allowed_company_ids=[company.id],
            sn_planning_included_location_ids=included.ids,
        )
        env = self.env(context=context, su=True)
        Demands = env['sn.replenishment.demand']
        Orderpoint = env['stock.warehouse.orderpoint']
        stores_by_location = Orderpoint._orderpoint_workshop_stores()
        # The replenishment report only creates the rules of the products that
        # must be reordered; build them first so the split covers the same
        # shortages as the aggregated page. The quantity to order is computed
        # again: the plan orders and the manufacturing orders they released
        # are supply that no stock move reports.
        Orderpoint.with_context(
            force_orderpoint_recompute=True)._get_orderpoint_action()
        Demands.search([('company_id', '=', company.id)]).unlink()
        today = fields.Date.context_today(self)
        build_lines = env['sn.stock.build.line'].search([
            ('order_id.state', '=', 'confirmed'),
            ('company_id', '=', company.id),
            ('product_qty', '>', 0),
        ])
        build_lines = build_lines.filtered(
            lambda line: Orderpoint._sn_location_has_included(
                line.location_id or line.order_id.location_id, included))
        lines_by_orderpoint = {}
        for line in build_lines:
            if line.open_qty <= 0:
                continue
            orderpoint = line._sn_orderpoint()
            lines_by_orderpoint.setdefault(orderpoint.id, env[
                'sn.stock.build.line'])
            lines_by_orderpoint[orderpoint.id] |= line
        orderpoints = Orderpoint.search([
            ('company_id', '=', company.id),
            ('qty_to_order', '>', 0),
            '|', ('snoozed_until', '=', False), ('snoozed_until', '<=', today),
        ]).filtered(
            lambda orderpoint: Orderpoint._sn_planning_scope_included(
                orderpoint.location_id,
                stores_by_location.get(
                    orderpoint.location_id.id, env['stock.location']),
                included))
        orderpoint_ids = list(dict.fromkeys(
            orderpoints.ids + list(lines_by_orderpoint)))
        vals_list = []
        for orderpoint in Orderpoint.browse(orderpoint_ids):
            vals_list.extend(orderpoint._sn_demand_row_vals(
                lines_by_orderpoint.get(orderpoint.id)))
        if vals_list:
            Demands.create(vals_list)
        self._clear_stale(company)

    @api.model
    def _cron_refresh_demands(self):
        companies = self.env['res.company'].sudo().search([])
        self._refresh_demands(companies)

    @api.model
    def action_open_demands(self):
        """Open the cached rows, recomputing them only when the data moved."""
        companies = self.env.companies
        if any(self._is_stale(company) for company in companies):
            self._refresh_demands(companies)
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_replenishment_demand')
        action['context'] = dict(self.env.context, create=False)
        return action

    @api.model
    def action_refresh_demands(self):
        """Menu entry point: refresh the active companies, then open the split list."""
        self._refresh_demands(self.env.companies)
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_replenishment_demand')
        action['context'] = dict(self.env.context, create=False)
        return action

    def action_sn_open_orderpoint(self):
        """Open the replenishment rule of the demand, where the order is placed."""
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'stock.action_orderpoint_replenish')
        action['domain'] = [('id', '=', self.orderpoint_id.id)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def action_sn_replenish_row(self):
        """Order the quantity allocated to this demand only.

        The replenishment rule orders for the product, not for a document: the
        quantity is forced to the share of this demand, the order is launched,
        and the source of the demand is handed to the procurement so the
        generated request or order line carries this sale order or production
        order and no other.

        A stock build order is planned, not ordered: its row opens the
        calculation so the plan orders and the bill of materials explosion keep
        the same traceability as a sales demand.
        """
        self.ensure_one()
        if self.source_type == 'stock_build':
            return self.action_sn_compute_plan()
        orderpoint = self.orderpoint_id
        qty = self.suggested_qty or 0.0
        if not orderpoint:
            raise UserError(_('The replenishment rule of this demand no longer exists.'))
        if qty <= 0:
            raise UserError(_('This demand has nothing left to order.'))
        source = {
            'sale_ids': self.sale_order_id.ids,
            'mo_ids': self.production_id.ids,
            'required_date': self.required_date,
            'contracts': self.contract_number or '',
            'customers': self.partner_id.name or '',
            'supply_numbers': self.supply_order_number or '',
            'asset_numbers': self.asset_number or '',
        }
        orderpoint = orderpoint.with_context(dict(
            self.env.context,
            allowed_company_ids=[self.company_id.id],
            sn_demand_source_override=source))
        try:
            orderpoint.write({'qty_to_order_manual': qty})
            orderpoint.action_replenish()
        finally:
            # The orderpoint method clears the manual quantity on success; a
            # failed procurement must not leave the forced quantity behind.
            if orderpoint.exists() and orderpoint.qty_to_order_manual:
                orderpoint.qty_to_order_manual = 0.0
        return self.env['sn.replenishment.demand'].action_refresh_demands()

    def _sn_merged_source(self):
        """Demand snapshot of a selection, merged into one procurement."""
        def joined(values):
            return ', '.join(dict.fromkeys(value for value in values if value))
        dates = [date for date in self.mapped('required_date') if date]
        return {
            'sale_ids': self.sale_order_id.ids,
            'mo_ids': self.production_id.ids,
            'required_date': min(dates) if dates else False,
            'contracts': joined(self.mapped('contract_number')),
            'customers': joined(self.partner_id.mapped('name')),
            'supply_numbers': joined(self.mapped('supply_order_number')),
            'asset_numbers': joined(self.mapped('asset_number')),
        }

    def action_sn_order_selected(self):
        """Order the selected rows, document by document.

        Rows of the same replenishment rule are ordered in one procurement:
        the rule orders for the product, so the quantities are summed and the
        sources of the selected rows are handed over together. The stock build
        rows are left out: they are planned, never ordered from the rule.
        """
        rows = self.filtered(
            lambda row: row.suggested_qty > 0
            and row.source_type != 'stock_build')
        if not rows:
            raise UserError(_('Select at least one demand with a quantity to order.'))
        for orderpoint in rows.orderpoint_id:
            selected = rows.filtered(lambda row, op=orderpoint: row.orderpoint_id == op)
            qty = sum(selected.mapped('suggested_qty'))
            if qty <= 0:
                continue
            source = selected._sn_merged_source()
            targeted = orderpoint.with_context(dict(
                self.env.context,
                allowed_company_ids=[orderpoint.company_id.id],
                sn_demand_source_override=source))
            try:
                targeted.write({'qty_to_order_manual': qty})
                targeted.action_replenish()
            finally:
                if targeted.exists() and targeted.qty_to_order_manual:
                    targeted.qty_to_order_manual = 0.0
        return self.env['sn.replenishment.demand'].action_refresh_demands()

    def action_sn_order_to_max_selected(self):
        """Order up to the maximum of the rules of the selected rows."""
        orderpoints = self.filtered(
            lambda row: row.source_type != 'stock_build').orderpoint_id
        if not orderpoints:
            raise UserError(_('Select at least one demand.'))
        for company in orderpoints.company_id:
            company_orders = orderpoints.filtered(
                lambda orderpoint, c=company: orderpoint.company_id == c)
            company_orders.with_context(dict(
                self.env.context,
                allowed_company_ids=[company.id])).action_replenish(
                    force_to_max=True)
        return self.env['sn.replenishment.demand'].action_refresh_demands()

    def action_sn_snooze_selected(self):
        """Snooze the rules of the selected rows."""
        orderpoints = self.orderpoint_id
        if not orderpoints:
            raise UserError(_('Select at least one demand.'))
        action = self.env['ir.actions.actions']._for_xml_id(
            'stock.action_orderpoint_snooze')
        action['context'] = dict(self.env.context, default_orderpoint_ids=orderpoints.ids)
        return action

    def action_sn_open_moves(self):
        """Open the pending moves of the demand."""
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_demand_stock_move')
        action['domain'] = [('id', 'in', self.move_ids.ids)]
        action['context'] = dict(self.env.context, create=False)
        return action

    def action_sn_compute_plan(self):
        """Run the calculation for the stock build orders of these rows."""
        build_orders = self.stock_build_id
        if not build_orders:
            raise UserError(_('The selected rows carry no stock build order.'))
        companies = build_orders.company_id
        if len(companies) != 1:
            raise UserError(_(
                'Select stock build orders of one company only.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Replenishment Calculation'),
            'res_model': 'sn.mrp.compute.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_scope': 'stock_build',
                'default_stock_build_ids': [Command.set(build_orders.ids)],
                'default_company_id': companies.id,
            },
        }

    def action_sn_open_stock_build(self):
        """Open the stock build order of the demand."""
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id(
            'sn_wsd_planning.action_sn_stock_build')
        action['res_id'] = self.stock_build_id.id
        action['view_mode'] = 'form'
        action['views'] = [(False, 'form')]
        action['target'] = 'current'
        return action
