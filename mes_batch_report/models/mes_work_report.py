# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, models


class MesWorkReport(models.Model):
    _inherit = 'mes.work.report'

    def _mes_is_receipt_eligible(self):
        """A report posts finished goods only on the terminal batch operation."""
        self.ensure_one()
        if self.report_type != 'normal' or self.is_aggregated_from_pass:
            return False
        if not self.mo_id or not self.node_id or not self.mo_id.mes_route_id:
            return False
        terminal_batch_nodes = self.mo_id.mes_route_id._get_terminal_nodes().filtered(
            lambda node: node.track_mode == 'batch_report'
        )
        return self.node_id in terminal_batch_nodes

    def _mes_auto_post_receipts(self):
        """Post the finished-goods receipt of the orders behind the eligible reports."""
        reports = self.filtered(lambda report: report._mes_is_receipt_eligible())
        if not reports:
            return self.env['stock.picking']
        return reports.mapped('mo_id')._mes_post_receipts_for_mos()

    def _mes_open_pickings_action(self, pickings):
        if len(pickings) == 1:
            return {
                'name': _('Finished Goods Receipt'),
                'type': 'ir.actions.act_window',
                'res_model': 'stock.picking',
                'res_id': pickings.id,
                'view_mode': 'form',
                'target': 'current',
            }
        if len(pickings) > 1:
            return {
                'name': _('Finished Goods Receipts'),
                'type': 'ir.actions.act_window',
                'res_model': 'stock.picking',
                'domain': [('id', 'in', pickings.ids)],
                'view_mode': 'list,form',
                'target': 'current',
            }
        return None

    def action_confirm(self):
        reports = self.filtered(lambda report: report.state == 'draft')
        res = super().action_confirm()
        if not self.env.context.get('mes_auto_receipt'):
            return res
        pickings = reports._mes_auto_post_receipts()
        if pickings:
            return self._mes_open_pickings_action(pickings)
        return res

    @api.model
    def action_create_and_confirm(self, vals):
        return super(
            MesWorkReport, self.with_context(mes_auto_receipt=True)
        ).action_create_and_confirm(vals)
