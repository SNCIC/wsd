from odoo import models
from odoo.tools import float_repr


class StockForecasted_Product_Product(models.AbstractModel):
    _inherit = 'stock.forecasted_product_product'

    def _get_report_header(self, product_template_ids, product_ids, wh_location_ids):
        """Batch the stock valuation computed by stock_account's header.

        stock_account's ``_get_report_header`` runs
        ``sum(search(domain).mapped('value'))``: ``value`` is computed per
        quant and each record re-reads ``product.qty_available`` /
        ``total_value`` in a fresh valuation context (no cache), so a
        lot-tracked component with hundreds of positive quants in the
        warehouse costs seconds per quant — the Forecasted popup on
        [E.02.001.1017] (268 positive quants in 主仓) measured ~185s in
        production (2026-12-16). Recompute the same value with a
        ``value:sum`` read_group, which the ``stock.quant`` override in this
        module already batches per (product|lot, company).
        """
        res = super()._get_report_header(product_template_ids, product_ids, wh_location_ids)
        if 'value' not in res:
            # stock_account skipped the valuation (no manager access / no locations)
            return res
        company = self.env['stock.location'].browse(wh_location_ids[0]).company_id
        # same warehouse subtree as wh_location_ids, as a parent_path subquery
        # instead of a huge IN(...) list (主仓 1.7 万库位, see mes_core)
        view = self._get_warehouse().view_location_id
        location_term = (
            ('location_id', 'in', self.env['stock.location']._search([('id', 'child_of', view.id)]))
            if view.id == wh_location_ids[0] else
            ('location_id', 'in', wh_location_ids)
        )
        domain_quants = [
            ('company_id', '=', company.id),
            location_term,
        ]
        if product_template_ids:
            domain_quants += [('product_id.product_tmpl_id', 'in', product_template_ids)]
        else:
            domain_quants += [('product_id', 'in', product_ids)]
        # _read_group returns one row per group as a tuple, even with no groupby
        # and a single aggregate: [(value,)]. Unpack the inner tuple as well.
        [(value,)] = self.env['stock.quant']._read_group(domain_quants, aggregates=['value:sum'])
        currency = self.env.company.currency_id
        value = float_repr(value or 0.0, precision_digits=currency.decimal_places)
        if currency.position == 'after':
            value = '%s %s' % (value, currency.symbol)
        else:
            value = '%s %s' % (currency.symbol, value)
        res['value'] = value
        return res
