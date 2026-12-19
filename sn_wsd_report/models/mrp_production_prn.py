from odoo import models

from ..report.mrp_production_task_order_prn import preview_task_orders


class MrpProduction(models.Model):
    """Dot-matrix task order data and print actions of a manufacturing order."""

    _name = 'mrp.production'
    _inherit = ['mrp.production', 'sn.prn.mixin']

    def _sn_get_task_order_prn_preview(self):
        """Data of the preview page of the task order sheet.

        The page shows the rasters the ESC/P stream is built from and carries
        the link that hands the same sheet to the dot-matrix printer.
        """
        self.ensure_one()
        return {
            'images': preview_task_orders(self),
            'print_url': '/sn_wsd_report/mrp_production_task_order/prn?ids=%s'
                         % self.id,
            'print_label': self.env._('Print'),
        }

    def action_task_order_prn_preview(self):
        """Show the dot-matrix task order sheet in the browser."""
        self.ensure_one()
        return self.env.ref(
            'sn_wsd_report.action_report_mrp_production_task_order'
        ).report_action(self, config=False)

    def action_print_task_order_prn(self):
        """Download the ESC/P stream of the task order for the bridge."""
        return self._sn_prn_action(
            '/sn_wsd_report/mrp_production_task_order/prn')
