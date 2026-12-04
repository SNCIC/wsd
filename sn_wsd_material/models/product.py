from odoo import fields, models


class SnWsdBrand(models.Model):
    """Brand master data used on the products and printed on the documents.

    A brand is shared by every company: the trade mark a material is sold
    under, not the maker of the material. The maker of a supplied material
    is kept on the partner instead (res.partner.manufacturer).

    Relocated from the retired sn_wsd_mrp module so the ERP product master
    keeps the field; the purchase contract of sn_wsd_purchase prints it.
    """

    _name = 'sn.wsd.brand'
    _description = 'Product Brand'
    _order = 'sequence, name'

    name = fields.Char(
        string='Brand Name',
        required=True,
    )
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)

    _name_uniq = models.Constraint(
        'unique (name)',
        'Brand name already exists!',
    )


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # ERP product master fields formerly provided by sn_wsd_mrp. The material
    # specification itself now lives in mes_core (same field name), only the
    # generic ERP classification fields below are defined here.
    mnemonic_code = fields.Char(
        string='Mnemonic Code',
        tracking=True,
        help='Short code used to recognise the material at a glance.',
    )
    brand_id = fields.Many2one(
        comodel_name='sn.wsd.brand',
        string='Brand',
        tracking=True,
        help='Brand of the material, printed on the purchase contract.',
    )
    abc_class = fields.Selection(
        [
            ('a', 'A'),
            ('b', 'B'),
            ('c', 'C'),
        ],
        string='ABC Class',
        tracking=True,
    )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    mnemonic_code = fields.Char(
        related='product_tmpl_id.mnemonic_code',
        store=True,
        readonly=False,
    )
    brand_id = fields.Many2one(
        related='product_tmpl_id.brand_id',
        string='Brand',
        store=True,
        readonly=False,
    )
    abc_class = fields.Selection(
        related='product_tmpl_id.abc_class',
        store=True,
        readonly=False,
    )
