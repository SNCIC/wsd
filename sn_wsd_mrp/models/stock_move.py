from collections import defaultdict

from odoo import api, fields, models

from .constants import STOCK_FIRST_PROCURE_METHOD


class StockMove(models.Model):
    _inherit = 'stock.move'

    x_mo_total_consumed_qty = fields.Float(
        string='Total Consumed',
        compute='_compute_x_mo_total_consumed_qty',
        digits='Product Unit',
    )

    def _adjust_procure_method(self, picking_type_code=False):
        res = super()._adjust_procure_method(picking_type_code)
        # A workshop store component without any bill of materials has nothing
        # to manufacture: the store demand would find no replenishment rule and
        # confirming the order would fail. Keep it on "take from stock", which
        # is what used to happen before the store rules existed. On the stock
        # first supply method the move itself is already "take from stock" and
        # the shortage is procured through its rule, so the rule has to be read
        # instead of the move.
        for move in self:
            if not move.raw_material_production_id:
                continue
            rule = move.rule_id
            procures = move.procure_method == 'make_to_order' or (
                rule and rule.procure_method == STOCK_FIRST_PROCURE_METHOD)
            if not procures:
                continue
            if not rule or not rule.x_workshop_store_rule or rule.action != 'pull':
                continue
            boms = move.product_id.bom_ids.filtered(
                lambda bom: bom.active and bom.type == 'normal')
            if not boms:
                move.procure_method = 'make_to_stock'
                move.rule_id = False
        return res

    def _prepare_procurement_qty(self):
        """Plan a workshop store over the stock of its warehouse.

        The line side store hangs directly under the warehouse and is fed by
        the requisition flow, so it stays empty most of the time while the
        warehouse holds the material. The shortage of the stock first supply
        method is measured on the source location only: an empty store would
        procure its whole demand and manufacture a sub-level order even when
        the warehouse has the component in stock. The quantity the store cannot
        account for is planned from the warehouse stock here, and only the rest
        is manufactured.
        """
        quantities = super()._prepare_procurement_qty()
        stores = self.env['sn.mrp.workshop'].search([
            ('component_location_id', '!=', False),
        ]).component_location_id
        if not stores:
            return quantities
        consumed = self.env.context.get('consumed_from_stock_dict')
        if consumed is None:
            consumed = defaultdict(float)
        for index, move in enumerate(self):
            rule = move.rule_id
            if not rule or rule.action != 'pull' \
                    or rule.procure_method != STOCK_FIRST_PROCURE_METHOD:
                continue
            store = move.location_id
            if store not in stores or not quantities[index]:
                continue
            stock_location = store.warehouse_id.lot_stock_id
            if not stock_location or stock_location == store:
                continue
            if stock_location.parent_path \
                    and store.parent_path.startswith(stock_location.parent_path):
                # The store is part of the stock tree: its own quants are
                # already counted, the warehouse pool would double count them.
                continue
            key = (stock_location.id, move.product_id.id)
            available = move.product_id.with_context(
                location=stock_location.id).free_qty - consumed[key]
            if available <= 0:
                continue
            in_move_uom = move.product_id.uom_id._compute_quantity(
                available, move.product_uom, rounding_method='HALF-UP')
            supplied = min(quantities[index], in_move_uom)
            quantities[index] -= supplied
            consumed[key] += move.product_uom._compute_quantity(
                supplied, move.product_id.uom_id, rounding_method='HALF-UP')
        return quantities

    @api.depends(
        'quantity',
        'state',
        'raw_material_production_id.move_raw_ids.quantity',
        'raw_material_production_id.move_raw_ids.state',
        'raw_material_production_id.move_raw_ids.product_id',
        'raw_material_production_id.move_raw_ids.bom_line_id',
        'raw_material_production_id.move_raw_ids.operation_id',
    )
    def _compute_x_mo_total_consumed_qty(self):
        for move in self:
            production = move.raw_material_production_id
            if not production:
                move.x_mo_total_consumed_qty = move.quantity
                continue

            related_moves = production.move_raw_ids.filtered(
                lambda candidate:
                    candidate.product_id == move.product_id
                    and candidate.bom_line_id == move.bom_line_id
                    and candidate.operation_id == move.operation_id
                    and candidate.state != 'cancel'
            )
            move.x_mo_total_consumed_qty = sum(related_moves.mapped('quantity'))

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
            plan_date = False
            if 'x_mes_order_ids' in production._fields and production.x_mes_order_ids:
                plans = [date for date in production.x_mes_order_ids.mapped('date_plan') if date]
                plan_date = min(plans) if plans else False
            dates.append(plan_date or (
                production.date_start.date() if production.date_start else False))
        if not dates and self.date:
            dates.append(self.date.date())
        dates = [date for date in dates if date]
        return min(dates) if dates else False
