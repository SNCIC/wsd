from odoo import api, fields, models

from .constants import STOCK_FIRST_PROCURE_METHOD
from .mrp_base_config import MTO_ROUTE_XMLID


class StockRule(models.Model):
    _inherit = 'stock.rule'

    x_workshop_store_rule = fields.Boolean(
        string='Workshop Store Rule',
        copy=False,
        help='Rule derived from the workshop store configuration. It keeps the '
             'sub-level BOM of a workshop manufacturing order manufactured when '
             'the store hangs outside the warehouse stock chain.',
    )

    @api.model
    def sn_apply_stock_first_mto(self):
        """Replenish from stock before triggering the next rule.

        Every product of the catalogue carries the MTO route, so a confirmed
        sale order used to procure its whole bill of materials whatever the
        stock on hand: the "trigger another rule" supply method ignores the
        available quantity by definition. On the "take from stock, if
        unavailable, trigger another rule" method the rule still closes the
        chain, but only the shortage is procured (``stock.rule._run_pull``
        keeps the delivery on "take from stock", ``stock.move._action_confirm``
        then procures the missing quantity with ``_prepare_procurement_qty``).

        Cancellation propagation is raised at the same time: a replenishment
        rule belongs to the demand it was launched for, so cancelling the
        demand has to take the replenishment down with it.

        The method is idempotent and only touches the rules of the MTO route
        still on the "trigger another rule" method, so it can run again after a
        warehouse was added.
        """
        mto_route = self.env.ref(MTO_ROUTE_XMLID, raise_if_not_found=False)
        rules = self.browse()
        if mto_route:
            rules = self.sudo().with_context(active_test=False).search([
                ('route_id', '=', mto_route.id),
                ('procure_method', '=', 'make_to_order'),
            ])
        if rules:
            rules.write({
                'procure_method': STOCK_FIRST_PROCURE_METHOD,
                'propagate_cancel': True,
            })
        return rules
