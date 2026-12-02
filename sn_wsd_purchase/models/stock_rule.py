from odoo import api, models

from .demand_source import (
    demand_source_create_values,
    demand_source_merged_values,
    SOURCE_KEYS,
)


class StockRule(models.Model):
    _inherit = 'stock.rule'

    @api.model
    def _prepare_purchase_request_line(self, request_id, procurement):
        """Carry the demand snapshot of the shortage onto the request line."""
        values = super()._prepare_purchase_request_line(request_id, procurement)
        values.update(demand_source_create_values(procurement.values))
        return values

    @api.model
    def _merge_procurements(self, procurements_to_merge):
        """Merge the snapshots of every procurement sharing the same order line.

        The native merge keeps the values of an arbitrary procurement of the
        group, which would drop the sale orders of the others: a purchase line
        covering three shortages would only show the first one. The documents
        are therefore collected over the whole group.
        """
        groups = [list(group) for group in procurements_to_merge]
        merged = super()._merge_procurements(groups)
        for group, procurement in zip(groups, merged):
            sale_ids = []
            mo_ids = []
            required_dates = []
            texts = {key: [] for key in SOURCE_KEYS
                     if key not in ('sn_source_sale_ids', 'sn_source_mo_ids',
                                    'sn_source_required_date')}
            for item in group:
                values = item.values
                for sale_id in values.get('sn_source_sale_ids') or []:
                    if sale_id not in sale_ids:
                        sale_ids.append(sale_id)
                for mo_id in values.get('sn_source_mo_ids') or []:
                    if mo_id not in mo_ids:
                        mo_ids.append(mo_id)
                required_date = values.get('sn_source_required_date')
                if required_date:
                    required_dates.append(required_date)
                for key, items in texts.items():
                    for text in (values.get(key) or '').split(', '):
                        if text and text not in items:
                            items.append(text)
            # The merged procurement values are a mutable copy made by the
            # native merge, the named tuple wrapping them is not.
            procurement.values.update({
                'sn_source_sale_ids': sale_ids,
                'sn_source_mo_ids': mo_ids,
                'sn_source_required_date': min(required_dates) if required_dates else False,
            })
            for key, items in texts.items():
                procurement.values[key] = ', '.join(items) or False
        return merged

    def _update_purchase_order_line(self, product_id, product_qty, product_uom,
                                    company_id, values, line):
        """Add the snapshot to the line a later procurement is merged into."""
        res = super()._update_purchase_order_line(
            product_id, product_qty, product_uom, company_id, values, line)
        existing = {
            'sn_source_contracts': line.sn_source_contracts,
            'sn_source_customers': line.sn_source_customers,
            'sn_source_supply_numbers': line.sn_source_supply_numbers,
            'sn_source_asset_numbers': line.sn_source_asset_numbers,
            'sn_required_date': line.sn_required_date,
        }
        res.update(demand_source_merged_values(existing, values))
        return res
