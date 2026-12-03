from odoo import fields, models


class MrpBomLine(models.Model):
    """Material loss of a BOM component.

    The ERP bill of materials carries a variable loss rate per component: the
    standard usage is the quantity written on the line, while production issues
    that quantity plus the loss. The rate is stored as a percentage, the same
    value the account shows (for instance ``54.8`` for 54.8 %).
    """

    _inherit = 'mrp.bom.line'

    loss_rate = fields.Float(
        string='Loss Rate (%)',
        default=0.0,
        digits=(16, 4),
        help='Material loss of this component, as a percentage of the standard '
             'quantity. Production consumes the standard quantity multiplied '
             'by 1 + loss rate / 100, as in the ERP bill of materials.',
    )

    _loss_rate_not_negative = models.Constraint(
        'CHECK (loss_rate >= 0)',
        'The loss rate of a component must not be negative.',
    )

    def _get_qty_with_loss(self):
        """Return the quantity consumed by production, loss included."""
        self.ensure_one()
        return self.product_qty * (1.0 + (self.loss_rate or 0.0) / 100.0)


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    def explode(self, product, quantity, picking_type=False,
                never_attribute_values=False):
        """Explode the bill of materials with the loss of its components.

        The quantity of a component is the usage of the line plus its loss, so
        the moves of a manufacturing order, the kits and the procurement ask
        for the quantity production really consumes. The method follows
        ``mrp.bom.explode``; the only difference is the quantity of a line,
        which is read through ``_get_qty_with_loss`` before the unit of measure
        rounds it up.
        """
        self = self.with_context(  # noqa: PLW0642
            bom_cost_share_cache=self.env.context.get('bom_cost_share_cache') or {})
        product_ids = set()
        product_boms = {}

        def update_product_boms():
            products = self.env['product.product'].browse(product_ids)
            product_boms.update(self._bom_find(
                products,
                picking_type=picking_type or self.picking_type_id,
                company_id=self.company_id.id,
                bom_type='phantom'))
            # Set missing keys to default value
            for product in products:
                product_boms.setdefault(product, self.env['mrp.bom'])

        boms_done = [(self, self.env['mrp.bom.line']._prepare_bom_done_values(
            quantity, product, quantity, []))]
        lines_done = []

        bom_lines = []
        for bom_line in self.bom_line_ids:
            product_id = bom_line.product_id
            bom_lines.append((bom_line, product, quantity, False))
            product_ids.add(product_id.id)
        update_product_boms()
        product_ids.clear()
        while bom_lines:
            current_line, current_product, current_qty, parent_line = bom_lines[0]
            bom_lines = bom_lines[1:]

            if current_line._skip_bom_line(current_product, never_attribute_values):
                continue

            line_quantity = current_qty * current_line._get_qty_with_loss()
            if current_line.product_id not in product_boms:
                update_product_boms()
                product_ids.clear()
            bom = product_boms.get(current_line.product_id)
            if bom:
                converted_line_quantity = current_line.product_uom_id._compute_quantity(
                    line_quantity / bom.product_qty, bom.product_uom_id, round=False
                )
                bom_lines = [
                    (line, current_line.product_id, converted_line_quantity, current_line)
                    for line in bom.bom_line_ids
                ] + bom_lines
                for bom_line in bom.bom_line_ids:
                    if bom_line.product_id not in product_boms:
                        product_ids.add(bom_line.product_id.id)
                boms_done.append((bom, current_line._prepare_bom_done_values(
                    converted_line_quantity, current_product, quantity, boms_done)))
            else:
                # We round up here because the user expects that if he has to
                # consume a little more, the whole UOM unit should be consumed.
                line_quantity = current_line.product_uom_id.round(
                    line_quantity, rounding_method='UP')
                lines_done.append((current_line, current_line._prepare_line_done_values(
                    line_quantity, current_product, quantity, parent_line, boms_done)))

        lines_done = self._round_last_line_done(lines_done)
        return boms_done, lines_done
