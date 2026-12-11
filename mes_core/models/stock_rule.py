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
        (and kit phantom) demand coming from a manufacturing order, so while
        all the confirmed productions of the group still carry the flag, their
        procurements are dropped here and no warehouse supply transfer is
        created. The Pick Components button clears the flag and re-runs the
        same procurement, so the transfer appears exactly on demand.

        Draft productions of the group that carry no flag are ignored (see
        ``_mes_drop_deferred_component_procurements``): they have no
        confirmed component demand, and counting them would break the
        deferral of a confirmed sibling — that happens after a partial
        split that keeps the original order (and other split children) in
        draft state while one child is confirmed.
        """
        if procurements:
            procurements = self._mes_drop_deferred_component_procurements(procurements)
        return super().run(procurements, raise_user_error=raise_user_error)

    @api.model
    def _mes_drop_deferred_component_procurements(self, procurements):
        """Filter out manufacturing-order component procurements to defer.

        A procurement is deferred when it targets a production group whose
        live productions all still wait for the manual Pick Components
        request. A production that is still in draft state *and* carries no
        deferral flag is ignored: it has no confirmed component demand and
        was never asked to defer (e.g. the original order and
        not-yet-confirmed siblings left by a partial split). Note the
        production currently being confirmed is still in draft state when
        ``run`` executes (``state`` is written at the end of
        ``action_confirm``), but it already carries the flag and counts.
        Anything else (other groups, plain stock or sales procurements,
        mixed groups) is kept untouched.
        """
        deferred_by_group = {}
        kept = []
        for procurement in procurements:
            values = procurement.values or {}
            group_id = values.get('production_group_id')
            if not group_id:
                kept.append(procurement)
                continue
            if group_id not in deferred_by_group:
                group = self.env['mrp.production.group'].sudo().browse(group_id)
                productions = group.production_ids.filtered(
                    lambda mo: mo.state != 'cancel'
                    and not (mo.state == 'draft' and not mo.mes_pick_components_deferred))
                deferred_by_group[group_id] = bool(productions) and all(
                    productions.mapped('mes_pick_components_deferred'))
            if not deferred_by_group[group_id]:
                kept.append(procurement)
        return kept
