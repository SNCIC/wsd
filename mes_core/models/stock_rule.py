# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, models


class StockRule(models.Model):
    _inherit = 'stock.rule'

    @api.model
    def run(self, procurements, raise_user_error=True):
        """Drop component supply procurements of deferred manufacturing orders.

        Confirmation no longer creates the Pick Components transfer:
        ``mrp.production.action_confirm`` (mes_core override) flags every
        confirmed order with ``mes_pick_components_deferred``. mrp attaches
        ``production_group_id`` to the procurement values of every component
        (and kit phantom) demand coming from a manufacturing order, and
        mes_core adds ``mes_supply_production_id`` (the raw move's own
        order). While the order still carries the flag, its procurements
        are dropped here and no warehouse supply transfer is created. The
        Pick Components button clears the flag and re-runs the same
        procurement, so the transfer appears exactly on demand — per order,
        not per production group: after a split, MO0001 and MO0001-001
        each get their own transfer.
        """
        if procurements:
            procurements = self._mes_drop_deferred_component_procurements(procurements)
        return super().run(procurements, raise_user_error=raise_user_error)

    @api.model
    def _mes_drop_deferred_component_procurements(self, procurements):
        """Filter out manufacturing-order component procurements to defer.

        A procurement is deferred when it carries ``mes_supply_production_id``
        and that order still waits for the manual Pick Components request
        (the flag is set). Procurements without the field (other groups,
        plain stock or sales procurements, kit phantom demands resolved
        before the raw moves exist) are kept untouched.
        """
        deferred_by_mo = {}
        kept = []
        for procurement in procurements:
            values = procurement.values or {}
            mo_id = values.get('mes_supply_production_id')
            if not mo_id:
                kept.append(procurement)
                continue
            if mo_id not in deferred_by_mo:
                deferred_by_mo[mo_id] = self.env['mrp.production'].sudo().browse(
                    mo_id).mes_pick_components_deferred
            if not deferred_by_mo[mo_id]:
                kept.append(procurement)
        return kept

    def _get_stock_move_values(self, product_id, product_qty, product_uom,
                               location_id, name, origin, company_id, values):
        res = super()._get_stock_move_values(
            product_id, product_qty, product_uom, location_id, name,
            origin, company_id, values)
        if values.get('mes_supply_production_id'):
            res['mes_supply_production_id'] = values.get('mes_supply_production_id')
        return res

    def _get_custom_move_fields(self):
        fields_ = super()._get_custom_move_fields()
        if 'mes_supply_production_id' not in fields_:
            fields_.append('mes_supply_production_id')
        return fields_
