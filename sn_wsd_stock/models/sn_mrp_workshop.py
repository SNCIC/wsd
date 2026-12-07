from odoo import api, fields, models


class SnMrpWorkshop(models.Model):
    """Line-side hold area of the workshop store.

    A material on hold must stay untouchable by the shop floor, and Odoo
    reservation has no notion of a flag on a quant: it reserves any free quant
    of the source location. The workshop therefore keeps its blocked stock in
    a location next to the store, so every flow that picks from the store
    leaves it alone without a change in the consumption code.
    """

    _inherit = 'sn.mrp.workshop'

    pending_location_id = fields.Many2one(
        'stock.location',
        string='Pending Location',
        check_company=True,
        readonly=True,
        copy=False,
        help='Internal location where the line-side components marked as on hold '
             'are kept. The shop floor never consumes them: a material on hold '
             'is not available for a claim, so the requisition buys the quantity '
             'from the warehouse instead.',
    )

    def _pending_location_name(self, location):
        return '%s (Pending)' % location.name

    def _ensure_pending_location(self):
        """Link the workshop store and its hold area."""
        for workshop in self:
            line_side = workshop.component_location_id
            if not line_side or not line_side.active:
                continue
            pending = line_side._ensure_line_side_hold_area()
            if workshop.pending_location_id != pending:
                workshop.pending_location_id = pending

    @api.model_create_multi
    def create(self, vals_list):
        workshops = super().create(vals_list)
        workshops._ensure_pending_location()
        return workshops

    def write(self, vals):
        res = super().write(vals)
        if {'component_location_id', 'company_id'} & set(vals):
            self._ensure_pending_location()
        return res
