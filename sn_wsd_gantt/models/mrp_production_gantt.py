# Phase 1C: sn_wsd_gantt is decoupled from sn_wsd_mrp (sn.wsd.mes.order) and
# mounts the native mrp.production directly.
#
# - ``x_gantt_color``: non-stored integer computed from the MO state. The
#   gantt renderer's getColorIndex() maps every string to color index 0, so
#   color="state" paints all pills the same; color="x_gantt_color" gives one
#   palette entry per MO state (same fix the old LOCAL PATCH #9 applied to
#   sn.wsd.mes.order).
# - ``write()``: a drag & drop in the gantt view writes date_start and
#   date_finished together. The native ``_compute_date_finished`` recomputes
#   the end date from date_start + BOM delay for unplanned MOs, which would
#   silently discard the dragged end date; protecting the field during the
#   write keeps the pill exactly where the planner dropped it.
from odoo import api, fields, models

GANTT_STATE_COLORS = {
    'draft': 2,
    'confirmed': 8,
    'progress': 10,
    'to_close': 3,
    'done': 4,
    'cancel': 1,
}


class MrpProductionGantt(models.Model):
    _inherit = 'mrp.production'

    x_gantt_color = fields.Integer(
        string='Gantt Color',
        compute='_compute_x_gantt_color',
        help='Gantt pill color index derived from the manufacturing order state.',
    )

    @api.depends('state')
    def _compute_x_gantt_color(self):
        for order in self:
            order.x_gantt_color = GANTT_STATE_COLORS.get(order.state, 0)

    def write(self, vals):
        """Keep end dates dragged in the gantt view.

        Only applies when both scheduling dates are written together (the
        exact signature of a gantt drag); single-field writes keep the
        native behavior, including the automatic recompute.
        """
        if 'date_start' in vals and 'date_finished' in vals:
            with self.env.protecting([self._fields['date_finished']], self):
                return super().write(vals)
        return super().write(vals)
