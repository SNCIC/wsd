from odoo import api, models

# Directions that consume the stock: goods leaving to a customer or entering
# production. Moving goods inside the warehouse, sending them back to the
# vendor, scrapping or counting them stays allowed, so a held batch can be
# moved to a quarantine area or disposed of.
CONSUMING_USAGES = ('customer', 'production')


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _action_done(self):
        self._sn_check_quality_hold()
        return super()._action_done()

    def _sn_check_quality_hold(self):
        """Refuse to consume a batch or a material under quality hold.

        The check sits on the move line so it covers every path that books the
        stock: the standard transfers, the barcode flows and the MES receipts.
        """
        for line in self:
            if line.quantity <= 0:
                continue
            if line.location_id.usage != 'internal':
                continue
            if line.location_dest_id.usage not in CONSUMING_USAGES:
                continue
            if line.lot_id:
                line.lot_id._sn_check_usable()
            line.product_id.product_tmpl_id._sn_check_usable()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines._sn_issue_reel_sync_qty()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if 'lot_id' in vals:
            # Only the lines the batch was put on: the quantity written by the
            # sync itself does not carry a batch, so it cannot loop.
            self.filtered('lot_id')._sn_issue_reel_sync_qty()
        return result

    def _sn_issue_reel_sync_qty(self):
        """Issue an electronic reel as the whole reel, not the demand.

        A reel cannot be cut: a material issue documents the reel leaving the
        stock, so the quantity of the line is the current balance of its batch
        at the source location, even when the manufacturing order asked for
        less. The material left over stays on the line side and is returned by
        the usual return. The rule covers the material issue document of the
        current flow (the pick components picking) and the issue, return and
        over-pick of the retired MES requisitions, on both directions: the
        source location of a return is the line side, where the reels came
        back from. Every other material moves the exact demand quantity.
        """
        candidates = []
        for line in self:
            picking = line.picking_id or line.move_id.picking_id
            if not picking or picking.state in ('done', 'cancel'):
                continue
            if not picking._sn_is_mes_requisition():
                continue
            if line.product_id.tracking != 'lot' or not line.lot_id:
                continue
            candidates.append(line)
        if not candidates:
            return
        products = self.env['product.product'].browse(
            {line.product_id.id for line in candidates})
        flags = products._reel_material_flags()
        for line in candidates:
            if not flags.get(line.product_id.id):
                continue
            balance = line._sn_issue_reel_balance()
            if balance > 0 and abs(line.quantity - balance) > 0.0001:
                line.quantity = balance

    def _sn_issue_reel_balance(self):
        """Stock of the batch at the source location of the line.

        The batch of the line is the reel: the quantity read here is what the
        reel still holds where the operation takes it, not what the order
        asked for.
        """
        self.ensure_one()
        groups = self.env['stock.quant']._read_group(
            [
                ('product_id', '=', self.product_id.id),
                ('lot_id', '=', self.lot_id.id),
                ('location_id', '=', self.location_id.id),
                ('quantity', '>', 0),
            ],
            groupby=[],
            aggregates=['quantity:sum'],
        )
        return (groups[0][0] or 0.0) if groups else 0.0
