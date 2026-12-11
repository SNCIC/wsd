# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class StockForecasted_Product_Product(models.AbstractModel):
    """Batched manufacturing-order reads for the Forecasted report.

    ``mrp``'s extension of ``_prepare_report_line``
    (addons/mrp/report/stock_forecasted.py) attaches, for every report line
    whose move-out is a manufacturing-order component, the result of
    ``raw_material_production_id.read(['id', 'unreserve_visible',
    'reserve_visible', 'priority'])``.

    ``unreserve_visible``/``reserve_visible`` are computed fields whose
    compute (addons/mrp/models/mrp_production.py::_compute_unreserve_visible)
    walks the order's whole ``move_raw_ids`` relation and, per raw move, its
    ``move_line_ids``, ``picked`` and ``state``. On large SMT orders (58-72
    component lines, dozens of reserved move lines, mts_else_mto lineside
    split) that read costs seconds, and because it is issued per *report
    line* the total cost grows with (lines x components): the Forecasted
    popup on a component of MO/SMT/2612000019 measured ~58s in production
    (2026-12-11) while the same popup on a 2-line MO was ~3s.

    This override produces the exact same line payloads but reads each
    manufacturing order once per report request (transaction-scoped cache)
    instead of once per line, making the report cost linear in the number of
    distinct orders.
    """

    _inherit = 'stock.forecasted_product_product'

    def _mes_mo_report_read_cache(self):
        """``{production_id: read dict}`` cache shared by all lines of the
        current report request.

        Kept on the cursor (transaction lifetime): it never outlives the
        request, so no invalidation is needed — the forecast report does not
        write to manufacturing orders.
        """
        cr = self.env.cr
        cache = getattr(cr, 'mes_forecasted_mo_cache', None)
        if cache is None:
            cache = cr.mes_forecasted_mo_cache = {}
        return cache

    def _prepare_report_line(self, quantity, move_out=None, move_in=None,
                             replenishment_filled=True, product=False,
                             reserved_move=False, in_transit=False, read=True):
        # Defer to the full chain (stock + mrp + ...) unchanged: mrp's link
        # reads the production there. For move-outs of large orders we then
        # replace the per-line read result with the cached per-order one.
        line = super()._prepare_report_line(
            quantity, move_out, move_in, replenishment_filled, product,
            reserved_move, in_transit, read)
        if (not move_out or not read
                or not move_out.raw_material_production_id
                or 'move_out' not in line or not line['move_out']):
            return line
        production = move_out.raw_material_production_id
        cache = self._mes_mo_report_read_cache()
        cached = cache.get(production.id)
        if cached is None:
            cached = production.read(
                fields=['id', 'unreserve_visible', 'reserve_visible',
                        'priority'])[0]
            cache[production.id] = cached
        line['move_out']['raw_material_production_id'] = dict(cached)
        return line
