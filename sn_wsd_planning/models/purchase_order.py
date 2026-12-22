from odoo import models
from odoo.fields import Command


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    def _create_picking(self):
        res = super()._create_picking()
        self._sn_link_subcontract_plans()
        return res

    def _sn_link_subcontract_plans(self):
        """Link plan orders to the subcontracting MOs of their receipt.

        The official subcontracting flow creates the manufacturing order when
        the purchase receipt move is confirmed. The plan order only knows the
        purchase order it released, so the generated subcontracting MO is
        linked back to the plan orders of that purchase order here. A plan
        order released to a purchase request follows the purchase order its
        request was converted into, through the same allocation link.
        """
        Plan = self.env['sn.mrp.plan'].sudo()
        for order in self:
            plans = Plan.search([('purchase_order_ids', 'in', order.ids)])
            if not plans:
                plans = Plan.search([
                    ('purchase_request_ids.line_ids.purchase_lines.order_id',
                     'in', order.ids),
                ])
            if not plans:
                continue
            pickings = order.order_line.move_ids.picking_id
            if not pickings or not hasattr(pickings, '_get_subcontract_production'):
                continue
            productions = pickings.sudo()._get_subcontract_production()
            if productions:
                plans.write({
                    'production_ids': [
                        Command.link(production.id) for production in productions
                    ],
                })
