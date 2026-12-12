# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class EamManufacturer(models.Model):
    """Equipment manufacturer master data.

    The equipment administrators (maintenance equipment manager) maintain the
    makers of the equipment here. A manufacturer may carry the supplier its
    equipment is normally bought from: choosing the manufacturer on an
    equipment then pre-fills that supplier (see the onchange on
    maintenance.equipment).
    """

    _name = 'eam.manufacturer'
    _description = 'Equipment Manufacturer'
    _order = 'name, id'
    _check_company_auto = True

    name = fields.Char(
        string='Manufacturer Name',
        required=True,
        index=True,
    )
    code = fields.Char(
        string='Manufacturer Code',
        copy=False,
        index='btree_not_null',
    )
    supplier_id = fields.Many2one(
        comodel_name='res.partner',
        string='Default Supplier',
        check_company=True,
        # is_company keeps the domain valid on databases without account.
        domain=[('is_company', '=', True)],
        help='Supplier pulled onto the equipment when this manufacturer is '
             'chosen. Leave empty when the equipment may be bought anywhere.',
    )
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        help='Leave empty to share the manufacturer with every company.',
    )
    note = fields.Text(string='Note')

    _name_company_uniq = models.Constraint(
        'unique (name, company_id)',
        'A manufacturer with this name already exists for the company.',
    )
