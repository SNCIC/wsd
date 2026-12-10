# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _search_picking_for_assignation(self):
        """Isolate MES partial-sync store push moves from the native picking merge.

        When ``mes_erp_partial_sync`` posts a finished move partially, the
        3-step push rule creates a Store Finished Product move for the posted
        quantity. Natively that move is merged into the oldest open store
        picking of the production group, which conflicts with the module's
        explicit picking policy (accumulate into the resolved target picking,
        or open a new one on a lot change). Under the ``mes_isolate_store_push``
        context flag the search returns no candidate, so the pushed move gets
        its own picking which the sync batch then merges - or keeps -
        explicitly.
        """
        if self.env.context.get('mes_isolate_store_push') and self._mes_is_mo_store_push():
            return self.env['stock.picking']
        return super()._search_picking_for_assignation()

    def _mes_is_mo_store_push(self):
        """True for store moves pushed from a manufacturing order finished move."""
        self.ensure_one()
        return bool(
            self.rule_id
            and not self.production_id
            and not self.raw_material_production_id
            and self.production_group_id
            and any(origin.production_id for origin in self.move_orig_ids)
        )
