# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command, _, models
from odoo.exceptions import UserError


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    def action_open_batch_work_report_wizard(self):
        """Open the batch work report wizard for the selected manufacturing orders."""
        if not self:
            raise UserError(_('Please select at least one manufacturing order.'))
        invalid = self.filtered(
            lambda mo: mo.state not in ('confirmed', 'progress', 'to_close') or not mo.mes_route_id
        )
        if invalid:
            raise UserError(_(
                'Batch work report is only available on confirmed or in-progress '
                'orders with an MES route: %s',
                ', '.join(invalid.mapped('name')[:5]),
            ))
        if len(self.company_id) > 1:
            raise UserError(_('Selected manufacturing orders must belong to the same company.'))
        if len(self.mes_route_id) > 1:
            raise UserError(_('Selected manufacturing orders must use the same MES route.'))
        wizard = self.env['mes.batch.work.report.wizard'].create({
            'mo_ids': [Command.set(self.ids)],
        })
        wizard._onchange_mo_ids()
        return {
            'name': _('批量报工'),
            'type': 'ir.actions.act_window',
            'res_model': 'mes.batch.work.report.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def _mes_post_receipts_for_mos(self):
        """Post one finished-goods receipt per order and merge the generated pickings."""
        pickings = self.env['stock.picking']
        for mo in self:
            if mo.state in ('done', 'cancel'):
                continue
            if mo.product_id.tracking == 'serial':
                units = self.env['mes.unit'].search([
                    ('mo_id', '=', mo.id),
                    ('unit_type', '!=', 'panel'),
                    ('state', '=', 'done'),
                    ('synced_to_erp', '=', False),
                ])
                if not units:
                    continue
                pickings |= mo._mes_post_manual_receipt(unit_ids=units)
            else:
                qty = mo._mes_get_unreceipted_qty()
                if qty <= 0.0:
                    continue
                pickings |= mo._mes_post_manual_receipt(qty_done=qty)
        return pickings._mes_merge_store_pickings()
