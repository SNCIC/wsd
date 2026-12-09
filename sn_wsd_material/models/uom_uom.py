from odoo import fields, models


class UomUom(models.Model):
    """Mark the units that are delivery packagings.

    Odoo 19 expresses a packaging as a unit of measure containing a whole
    number of the reference unit (``relative_uom_id`` / ``relative_factor``).
    The flag lets the material master offer only those units as a minimum
    packaging instead of every unit of the database.
    """

    _inherit = 'uom.uom'

    sn_is_packaging_uom = fields.Boolean(
        string='Packaging Unit',
        help='Units of this kind are delivery packagings, e.g. a reel of 5K '
             'pieces. They can be selected as the minimum packaging of a '
             'material.',
    )
