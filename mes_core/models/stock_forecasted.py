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

    # ------------------------------------------------------------------
    # Warehouse-location domains as SQL subqueries
    #
    # 主仓的库位树有 1.7 万个节点。stock 的报表链路把整棵树物化成
    # ``wh_location_ids`` 列表，再以 ``('location_id', 'in', [...17389 ids])``
    # 的形式下发到 ~8 条 move/quant 查询里；每条大 IN(含 NOT IN)在
    # PostgreSQL 里都是 0.4~1.7s，加上 ``search_read`` 物化 17389 行的
    # 1.4s，构成了 Forecasted 弹窗约 6s 的固定开销（2026-12-16 生产实测）。
    # 这里在库位集合等于上下文仓库视图库位子树这一报表链路的恒成立
    # 前提下，把 ``in/not in <list>`` 换成等价的 ``in/not in <Query>``
    # （``child_of`` 走 ``parent_path`` 前缀子查询），语义完全一致。
    # ------------------------------------------------------------------

    def _mes_wh_location_query(self, wh_location_ids):
        """Return a ``stock.location`` Query covering ``wh_location_ids``.

        Returns None when the passed value is not the subtree of the
        warehouse the report is running against (callers then fall back to
        the stock implementation). A Query passed through by an upstream
        caller (``_get_forecast_availability_outgoing``) is returned as-is.
        """
        from odoo.tools.query import Query
        if isinstance(wh_location_ids, Query):
            return wh_location_ids
        if not wh_location_ids or len(wh_location_ids) < 2:
            return None
        warehouse = self._get_warehouse()
        if not warehouse or not warehouse.view_location_id:
            return None
        view = warehouse.view_location_id
        # the report always builds wh_location_ids as child_of the same
        # warehouse view location (stock ``_get_report_data``); cheap sanity
        # check on the extremes before trusting the rewrite
        if wh_location_ids[0] != view.id and view.id not in wh_location_ids:
            return None
        return self.env['stock.location']._search([('id', 'child_of', view.id)])

    def _move_domain(self, product_template_ids, product_ids, wh_location_ids):
        query = self._mes_wh_location_query(wh_location_ids)
        if query is None:
            return super()._move_domain(product_template_ids, product_ids, wh_location_ids)
        move_domain = self._product_domain(product_template_ids, product_ids)
        move_domain += [('product_uom_qty', '!=', 0)]
        out_domain = move_domain + [
            '&',
            ('location_id', 'in', query),
            '|',
            ('location_dest_id', 'not in', query),
            '&',
            ('forecasted_location_id', '!=', False),
            ('forecasted_location_id', 'not in', query),
        ]
        in_domain = move_domain + [
            '&',
            ('location_id', 'not in', query),
            ('location_dest_id', 'in', query),
        ]
        return in_domain, out_domain

    def _get_quant_domain(self, location_ids, products):
        query = self._mes_wh_location_query(location_ids)
        if query is None:
            return super()._get_quant_domain(location_ids, products)
        return [
            ('location_id', 'in', query),
            ('quantity', '>', 0),
            ('product_id', 'in', products.ids),
        ]

    def _get_report_data(self, product_template_ids=False, product_ids=False):
        assert product_template_ids or product_ids
        res = {}
        warehouse = self._get_warehouse()
        # same as stock's implementation, but the warehouse subtree ids are
        # fetched with a single parent_path query instead of an ORM
        # search_read that materializes every location record
        view = warehouse.view_location_id
        self.env.cr.execute(
            "SELECT id FROM stock_location WHERE id = %s OR parent_path LIKE %s",
            (view.id, view.parent_path + '%'),
        )
        wh_location_ids = [row[0] for row in self.env.cr.fetchall()]
        wh_stock_location = warehouse.lot_stock_id
        res.update(self._get_report_header(product_template_ids, product_ids, wh_location_ids))
        res['lines'] = self._get_report_lines(product_template_ids, product_ids, wh_location_ids, wh_stock_location)
        res['user_can_edit_pickings'] = self.env.user.has_group('stock.group_stock_user')
        return res
