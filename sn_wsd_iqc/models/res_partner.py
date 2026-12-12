# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    manufacturer = fields.Char(
        string='Manufacturer',
        help='Maker of the materials bought from this supplier. Defaulted '
             'from the supplier on the incoming inspection record and kept '
             'editable there: a distributor may not be the maker.',
    )
