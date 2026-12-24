from odoo import fields, models


class MrpWorkcenter(models.Model):
    _inherit = 'mrp.workcenter'

    return_location_id = fields.Many2one(
        'stock.location',
        string='Return Line-side Location',
        check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id), ('sn_line_side_store_id', '=', False)]",
        help='Default destination location under warehouse stock for leftover '
             'production returns (e.g. WH/Stock/SMT-LINE). Inherited upward '
             'through parent work centers when left empty.',
    )

    def _sn_get_return_location(self):
        """Return the nearest configured line-side return location up the hierarchy."""
        self.ensure_one()
        current = self
        seen = set()
        while current and current.id not in seen:
            seen.add(current.id)
            if current.return_location_id:
                return current.return_location_id
            current = current.parent_id
        return self.env['stock.location']
