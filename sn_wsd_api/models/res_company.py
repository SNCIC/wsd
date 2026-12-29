from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    # 20.0 replaced the free-text partner company_registry with typed,
    # country-specific additional_identifiers. The device API resolves the
    # organization code of M_DATA_AUTH on this free-text identifier, so the
    # module keeps its own field under the 19 name.
    company_registry = fields.Char(
        string='Company ID',
        help='Organization code sent by devices in M_DATA_AUTH.',
    )
