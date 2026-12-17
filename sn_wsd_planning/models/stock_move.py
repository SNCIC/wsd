from odoo import api, fields, models


class StockMove(models.Model):
    _inherit = 'stock.move'

    def create(self, vals_list):
        moves = super().create(vals_list)
        self.env['sn.replenishment.demand']._mark_stale(
            moves.mapped('company_id'))
        return moves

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

    # Demand drill-down of the replenishment report. A move knows the sale
    # line it fulfils and the reference shared by the documents of its flow,
    # but the purchasing clerk reading the replenishment needs the names on
    # one line: the documents are resolved here once instead of asking every
    # reader to walk the chain.
    sn_sale_order_names = fields.Char(
        string='Sales Orders',
        compute='_compute_sn_demand_source',
        help='Sales orders this move works for.',
    )
    sn_sale_contract_numbers = fields.Char(
        string='Contracts',
        compute='_compute_sn_demand_source',
        help='Contract numbers of the sales orders, the order number when the '
             'order carries no contract.',
    )
    sn_customer_names = fields.Char(
        string='Customers',
        compute='_compute_sn_demand_source',
        help='Customers of the sales orders this move works for.',
    )
    sn_demand_mo_name = fields.Char(
        string='Demand Production Order',
        compute='_compute_sn_demand_source',
        help='Manufacturing order consuming this move.',
    )
    sn_demand_required_date = fields.Date(
        string='Required Date',
        compute='_compute_sn_demand_source',
        help='Date the demand needs the material, read on the sale order line '
             'or on the production plan.',
    )

    def _sn_demand_sale_orders(self):
        self.ensure_one()
        sales = None
        if 'sale_line_id' in self._fields and self.sale_line_id:
            sales = self.sale_line_id.order_id
        if 'sale.order' in self.env and 'sale_ids' in self.env['stock.reference']._fields:
            reference_sales = self.reference_ids.sale_ids
            if self.raw_material_production_id:
                reference_sales |= self.raw_material_production_id.reference_ids.sale_ids
            if reference_sales:
                sales = reference_sales if sales is None else sales | reference_sales
        return sales

    @api.depends(
        'reference_ids',
        'raw_material_production_id',
        'date',
    )
    def _compute_sn_demand_source(self):
        for move in self:
            sales = move._sn_demand_sale_orders()
            sales = sales.sorted('name') if sales else []
            production = move.raw_material_production_id
            move.sn_sale_order_names = ', '.join(
                dict.fromkeys(sale.name for sale in sales)) or False
            contracts = []
            for sale in sales:
                if 'contract_number' in sale._fields and sale.contract_number:
                    contracts.append(sale.contract_number)
                else:
                    contracts.append(sale.name)
            move.sn_sale_contract_numbers = ', '.join(
                dict.fromkeys(contracts)) or False
            move.sn_customer_names = ', '.join(dict.fromkeys(
                [sale.partner_id.name or '' for sale in sales])) or False
            move.sn_demand_mo_name = production.name or False
            move.sn_demand_required_date = move._sn_demand_required_date(
                sales, production)

    def _sn_demand_required_date(self, sales, production):
        self.ensure_one()
        dates = []
        if 'sale_line_id' in self._fields and self.sale_line_id:
            line = self.sale_line_id
            date = line.sn_delivery_date if 'sn_delivery_date' in line._fields else False
            date = date or line.order_id.commitment_date
            if date:
                dates.append(date.date() if hasattr(date, 'date') else date)
        if production:
            dates.append(
                production.date_start.date() if production.date_start else False)
        if not dates and self.date:
            dates.append(self.date.date())
        dates = [date for date in dates if date]
        return min(dates) if dates else False
