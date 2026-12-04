from odoo import fields, models


class MrpBomLine(models.Model):
    _inherit = 'mrp.bom.line'

    material_specification = fields.Char(
        related='product_id.material_specification',
        string='Material Specification',
        readonly=True,
    )

    # Material loss of a BOM component, formerly provided by sn_wsd_mrp and
    # kept here so the ERP bill of materials does not lose the field: the
    # standard usage is the quantity written on the line, while production
    # issues that quantity plus the loss. The rate is stored as a percentage,
    # the same value the account shows (for instance ``54.8`` for 54.8 %).
    loss_rate = fields.Float(
        string='Loss Rate (%)',
        default=0.0,
        digits=(16, 4),
        help='Material loss of this component, as a percentage of the standard '
             'quantity. Production consumes the standard quantity multiplied '
             'by 1 + loss rate / 100, as in the ERP bill of materials.',
    )

    _loss_rate_not_negative = models.Constraint(
        'CHECK (loss_rate >= 0)',
        'The loss rate of a component must not be negative.',
    )

    def _get_qty_with_loss(self):
        """Return the quantity consumed by production, loss included."""
        self.ensure_one()
        return self.product_qty * (1.0 + (self.loss_rate or 0.0) / 100.0)
