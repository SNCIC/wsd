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

    def _mes_post_receipts_for_mos(self, reports=None):
        """Post one finished-goods receipt per order and merge the generated pickings."""
        pickings = self.env['stock.picking']
        for mo in self:
            if mo.state in ('done', 'cancel'):
                continue
            mo_reports = (
                reports.filtered(lambda r: r.mo_id == mo)
                if reports is not None else self.env['mes.work.report']
            )
            if mo.product_id.tracking == 'serial':
                units = self.env['mes.unit']
                if reports is not None:
                    linked_logs = self.env['mes.pass.log'].sudo().search([
                        ('work_report_id', 'in', mo_reports.ids),
                    ], order='pass_time asc, id asc')
                    if linked_logs:
                        units = linked_logs.mapped('unit_id').filtered(
                            lambda u: u.mo_id == mo
                            and u.unit_type != 'panel'
                            and u.state == 'done'
                            and not u.synced_to_erp
                        )
                    else:
                        report_good = int(round(sum(mo_reports.mapped('qty_good'))))
                        if report_good > 0:
                            units = self.env['mes.unit'].search([
                                ('mo_id', '=', mo.id),
                                ('unit_type', '!=', 'panel'),
                                ('state', '=', 'done'),
                                ('synced_to_erp', '=', False),
                            ], order='id asc', limit=report_good)
                else:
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
                if reports is not None and mo.mes_route_id:
                    terminal_nodes = mo.mes_route_id._get_terminal_nodes()
                    confirmed_terminal = self.env['mes.work.report'].search([
                        ('mo_id', '=', mo.id),
                        ('node_id', 'in', terminal_nodes.ids),
                        ('state', '=', 'confirmed'),
                    ])
                    confirmed_good = sum(confirmed_terminal.mapped('qty_good'))
                    report_cap = max(
                        0.0,
                        mo.product_uom_id.round(confirmed_good - mo.qty_produced),
                    )
                    qty = min(qty, report_cap)
                if qty <= 0.0:
                    continue
                pickings |= mo._mes_post_manual_receipt(qty_done=qty)
        return pickings._mes_merge_store_pickings()
