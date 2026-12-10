# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, models
from odoo.exceptions import UserError


class MesWorkReport(models.Model):
    """Wage-correction entry point injected on the core work report."""

    _inherit = 'mes.work.report'

    def action_open_wage_fix_wizard(self):
        """Controlled correction of piece-rate data on confirmed/cancelled
        reports (wages live in MES only, so this stays available after the
        ERP sync; the wizard leaves a before/after trail in the chatter)."""
        self.ensure_one()
        if self.state == 'draft':
            raise UserError(_(
                'Report %s is still a draft: edit the operator lines directly.',
                self.display_name,
            ))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Wage Correction'),
            'res_model': 'mes.work.report.wage.fix.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_report_id': self.id},
        }
