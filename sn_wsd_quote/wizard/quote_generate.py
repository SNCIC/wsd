from odoo import fields, models

# Depth guard of the BoM explosion: a BoM loop would otherwise never end.
MAX_BOM_LEVEL = 12


class SnWsdQuoteGenerate(models.TransientModel):
    """Fill the cost lines of a quotation estimate from a bill of materials.

    The materials are exploded down to the purchased components: every leaf
    becomes a material line carrying the quantity it takes to build one unit of
    the quoted product and the latest purchase price of the material. The
    operations are read from the MES route (the selected route, or the default
    route of the product), priced by the piece unit price of each node.
    """

    _name = 'sn.wsd.quote.generate'
    _description = 'Generate Quotation Estimate Cost'

    quote_id = fields.Many2one(
        comodel_name='sn.wsd.quote',
        string='Quotation Estimate',
        required=True,
        ondelete='cascade',
    )
    bom_id = fields.Many2one(
        comodel_name='mrp.bom',
        string='Bill of Materials',
        required=True,
    )
    route_id = fields.Many2one(
        comodel_name='mes.route',
        string='Process Route',
        domain="[('state', '=', 'active'), ('is_mo_override', '=', False)]",
        help='MES route the operation costs are read from. Defaults to the '
             'default route of the quoted product.',
    )
    explode_sub_boms = fields.Boolean(
        string='Explode Sub-BoMs',
        default=True,
        help='Cost the materials of the sub-assemblies instead of the '
             'sub-assembly itself. Kits are always exploded.',
    )
    include_operations = fields.Boolean(
        string='Include Operations',
        default=True,
    )
    clear_existing = fields.Boolean(
        string='Replace Existing Lines',
        default=True,
        help='Remove the cost lines of the estimate before generating the new '
             'ones.',
    )

    def action_generate(self):
        self.ensure_one()
        quote = self.quote_id
        route = self.route_id or quote.product_id.mes_default_route_id
        if self.clear_existing:
            quote.line_ids.unlink()
        vals_list = []
        self._explode_bom(self.bom_id, 1.0 / (self.bom_id.product_qty or 1.0),
                          vals_list)
        if self.include_operations and route:
            vals_list += self._operation_values(quote, route)
        self.env['sn.wsd.quote.line'].create(
            [dict(vals, quote_id=quote.id) for vals in vals_list])
        quote.write({
            'bom_id': self.bom_id.id,
            'route_id': route.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sn.wsd.quote',
            'res_id': quote.id,
            'view_mode': 'form',
            'target': 'current',
        }

    # ------------------------------------------------------------------
    # BoM explosion
    # ------------------------------------------------------------------
    def _explode_bom(self, bom, ratio, vals_list, level=0):
        """Append one material line per purchased component.

        ``ratio`` is the number of BoM cycles needed to build one unit of the
        quoted product.
        """
        if level > MAX_BOM_LEVEL:
            return
        quote = self.quote_id
        for line in bom.bom_line_ids.sorted(lambda line: (line.sequence, line.id)):
            product = line.product_id
            if not product:
                continue
            quantity = ratio * line.product_qty
            quantity = line.product_uom_id._compute_quantity(
                quantity, product.uom_id)
            child_bom = line.child_bom_id
            if child_bom and (child_bom.type == 'phantom' or self.explode_sub_boms):
                self._explode_bom(
                    child_bom, quantity / (child_bom.product_qty or 1.0),
                    vals_list, level + 1)
                continue
            cost = product.with_company(quote.company_id)._sn_get_cost_in_uom(
                product.uom_id)
            vals_list.append({
                'line_type': 'material',
                'sequence': 10 + len(vals_list),
                'product_id': product.id,
                'name': product.display_name,
                'uom_id': product.uom_id.id,
                'quantity': quantity,
                'loss_percent': 0.0,
                'unit_price': cost['price'],
                'price_date': cost['date'],
                'price_source': cost['source'],
                'is_fixed': False,
            })

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------
    def _operation_values(self, quote, route):
        """One operation line per process node of the MES route.

        The price is the piece unit price of the node in force on the quotation
        date: the same price the MES work reports settle the piece-rate payroll
        on, resolved the way the account resolves the operation price of a
        reporting date. A node without a price stays at zero, the price-missing
        flag of the line points it out.
        """
        vals_list = []
        sequence = 500
        Rate = self.env['mes.node.rate'].sudo()
        for node in route.node_ids.sorted(
                lambda node: (node.sequence, node.id)):
            vals_list.append({
                'line_type': 'operation',
                'sequence': sequence,
                'operation_id': node.id,
                'name': node.name,
                'quantity': 1.0,
                'loss_percent': 0.0,
                'unit_price': Rate._price_for(node, quote.date),
                'is_fixed': False,
            })
            sequence += 10
        return vals_list
