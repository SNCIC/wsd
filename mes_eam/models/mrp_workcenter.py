# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    equipment_ids = fields.One2many(
        'maintenance.equipment',
        'workcenter_id',
        string='Bound Equipment',
    )
    equipment_count = fields.Integer(
        string='Equipment Count',
        compute='_compute_equipment_count',
    )
    current_shift = fields.Selection(
        [
            ('day', 'Day Shift'),
            ('night', 'Night Shift'),
            ('mid', 'Mid Shift'),
        ],
        string='Current Shift',
        default='day',
        required=True,
        help='Active shift on this work center, used for daily check validation.',
    )
    eam_locked = fields.Boolean(
        string='EAM Locked',
        compute='_compute_eam_locked',
    )

    def _compute_equipment_count(self):
        data = self.env['maintenance.equipment']._read_group(
            [('workcenter_id', 'in', self.ids)], ['workcenter_id'], ['__count']
        )
        mapped = {wc.id: count for wc, count in data}
        for wc in self:
            wc.equipment_count = mapped.get(wc.id, 0)

    @api.depends('equipment_ids.is_station_locked', 'equipment_ids.active')
    def _compute_eam_locked(self):
        for wc in self:
            wc.eam_locked = any(
                eq.active and eq.is_station_locked for eq in wc.equipment_ids
            )

    def _check_eam_station_ready(self, check_date=None):
        """Opt-in guard: only enforces checks for active equipment bound to this workcenter."""
        for wc in self:
            # Least-privilege sudo: Odoo 19 maintenance equipment_rule_user hides unfollowed
            # equipment from shopfloor operators, which would silently bypass EAM station guards.
            active_eqs = wc.sudo().equipment_ids.filtered('active')
            if active_eqs:
                active_eqs._check_station_guard(shift=wc.current_shift, check_date=check_date)

    def _record_eam_pass_counter(self, qty=1.0):
        """Increment counter-based PM metrics on bound equipment after a station pass."""
        if qty <= 0:
            return
        for wc in self:
            for eq in wc.sudo().equipment_ids.filtered(lambda e: e.active and e.counter_per_pass > 0):
                # Least-privilege sudo: pass-time counter is a system action; operators only read equipment.
                eq.sudo().action_add_counter(eq.counter_per_pass * qty)

    def _mes_check_execution_guards(self, mo, node, qty=1.0, mode='sn_pass', **kwargs):
        res = super()._mes_check_execution_guards(mo, node, qty=qty, mode=mode, **kwargs)
        self._check_eam_station_ready()
        return res

    def _mes_on_execution_completed(self, mo, node, qty_good=1.0, qty_ng=0.0, qty_scrap=0.0, mode='sn_pass', **kwargs):
        res = super()._mes_on_execution_completed(
            mo, node, qty_good=qty_good, qty_ng=qty_ng, qty_scrap=qty_scrap, mode=mode, **kwargs
        )
        if not kwargs.get('is_panel'):
            total_qty = qty_good + qty_ng + qty_scrap
            self._record_eam_pass_counter(qty=total_qty)
        return res
