from odoo import fields, models


class SnMrpWorkshop(models.Model):
    """Manufacturing workshop master data.

    Lean version relocated from the retired sn_wsd_mrp module: the BOM import
    wizard of sn_wsd_bom maps the workshop column of the ERP export onto these
    records and writes the workshop on the bill of materials. The production
    lines and the line-side replenishment rules of the old module belong to
    the retired scheduling stack and are not carried over.
    """

    _name = 'sn.mrp.workshop'
    _description = 'Manufacturing Workshop'
    _order = 'sequence, code, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    code = fields.Char(index=True, copy=False)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    component_location_id = fields.Many2one(
        'stock.location',
        string='Component Location',
        check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
        help='Internal location where components are delivered before manufacturing.',
    )
    finished_product_location_id = fields.Many2one(
        'stock.location',
        string='Finished Product Location',
        check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
        help='Internal location where finished products are stored before being transferred to stock.',
    )
    note = fields.Text()

    _sn_mrp_workshop_company_code_unique = models.Constraint(
        'unique(company_id, code)',
        'The workshop code must be unique per company.',
    )
