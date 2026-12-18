from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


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
    sn_min_packaging_uom_id = fields.Many2one(
        comodel_name='uom.uom',
        string='Min Packaging',
        domain="[('sn_is_packaging_uom', '=', True)]",
        tracking=True,
        help='Delivery packaging of the material. The replenishment rule '
             'rounds the quantity to order up to a whole multiple of it.',
    )

    @api.constrains('sn_min_packaging_uom_id', 'uom_id')
    def _check_sn_min_packaging(self):
        for template in self:
            packaging = template.sn_min_packaging_uom_id
            if not packaging:
                continue
            if packaging == template.uom_id:
                raise ValidationError(_(
                    'The minimum packaging of %(product)s cannot be its own '
                    'unit of measure.',
                    product=template.display_name,
                ))
            if not packaging.sn_is_packaging_uom:
                raise ValidationError(_(
                    'The minimum packaging of %(product)s must be a '
                    'packaging unit.',
                    product=template.display_name,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        templates._sn_link_min_packaging()
        return templates

    def write(self, vals):
        res = super().write(vals)
        if 'sn_min_packaging_uom_id' in vals:
            self._sn_link_min_packaging()
        return res

    def _sn_link_min_packaging(self):
        """Make the minimum packaging selectable as a packaging of the product.

        The unit selector of the purchase and sale lines, and the multiple of
        the replenishment rule, only accept a unit listed in ``uom_ids``. The
        chosen packaging is therefore linked once here instead of being
        maintained a second time on the Packagings field.
        """
        for template in self.filtered('sn_min_packaging_uom_id'):
            packaging = template.sn_min_packaging_uom_id
            if packaging not in template.uom_ids:
                template.uom_ids = [fields.Command.link(packaging.id)]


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
    sn_min_packaging_uom_id = fields.Many2one(
        related='product_tmpl_id.sn_min_packaging_uom_id',
        string='Min Packaging',
        store=True,
        readonly=False,
    )


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    @api.depends_context(
        'display_only_code', 'formatted_display_name', 'display_default_code',
        'lang',
    )
    def _compute_display_name(self):
        """Show only the material code when the field asks for it.

        Product pickers whose column is the material code read the product
        with this context so the dropdown and the label show the code alone,
        while the name has its own column.
        """
        if self.env.context.get('display_only_code'):
            for template in self:
                template.display_name = template.default_code or ''
            return
        return super()._compute_display_name()


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.depends_context(
        'display_only_code', 'display_default_code', 'seller_id', 'company_id',
        'partner_id', 'formatted_display_name', 'lang',
    )
    def _compute_display_name(self):
        """Code-only label for the material code pickers."""
        if self.env.context.get('display_only_code'):
            for product in self:
                product.display_name = product.default_code or ''
            return
        return super()._compute_display_name()
