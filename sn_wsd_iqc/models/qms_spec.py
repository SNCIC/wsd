# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


SAMPLING_METHOD_SELECTION = [
    ('fixed', 'Fixed Quantity'),
    ('aql', 'AQL'),
    ('full', '100% Inspection'),
]

LOT_QTY_SOURCE_SELECTION = [
    ('picking_product', 'Transfer Product Quantity'),
    ('move_line', 'Operation Line Quantity'),
    ('manual', 'Manual'),
]

SAMPLE_SELECTION_METHOD_SELECTION = [
    ('manual', 'Manual'),
    ('systematic', 'Systematic'),
]

IQC_STATE_SELECTION = [
    ('draft', 'Draft'),
    ('effective', 'Effective'),
    ('obsolete', 'Obsolete'),
]


class QmsSpec(models.Model):
    _inherit = 'qms.spec'

    sn_iqc_state = fields.Selection(
        IQC_STATE_SELECTION,
        string='IQC Status',
        default='effective',
        required=True,
        help='Incoming inspection schemes only trigger on effective specs. '
             'Draft specs stay editable, obsolete ones keep their history.',
    )
    sn_iqc_product_tmpl_ids = fields.Many2many(
        'product.template',
        'sn_wsd_iqc_spec_product_tmpl_rel',
        'spec_id',
        'product_tmpl_id',
        string='IQC Products',
        check_company=True,
    )
    sn_iqc_product_categ_ids = fields.Many2many(
        'product.category',
        'sn_wsd_iqc_spec_product_categ_rel',
        'spec_id',
        'categ_id',
        string='IQC Product Categories',
    )
    sn_iqc_item_group_ids = fields.Many2many(
        'sn.wsd.iqc.item.group',
        'sn_wsd_iqc_spec_item_group_rel',
        'spec_id',
        'group_id',
        string='Inspection Item Groups',
        check_company=True,
    )
    sn_iqc_inspection_basis = fields.Char(
        string='Inspection Basis',
        tracking=True,
        help='Standard the incoming inspection follows, printed on the '
             'inspection record and copied onto the inspections taken from '
             'this spec.',
    )
    sn_iqc_sampling_method = fields.Selection(
        SAMPLING_METHOD_SELECTION,
        string='Sampling Method',
        default='fixed',
        required=True,
        tracking=True,
    )
    sn_iqc_lot_qty_source = fields.Selection(
        LOT_QTY_SOURCE_SELECTION,
        string='Lot Quantity Source',
        default='picking_product',
        required=True,
        tracking=True,
    )
    sn_iqc_sample_selection_method = fields.Selection(
        SAMPLE_SELECTION_METHOD_SELECTION,
        string='Sample Selection',
        default='systematic',
        required=True,
        tracking=True,
    )
    sn_iqc_sample_size = fields.Integer(string='Sample Size', default=1)
    sn_iqc_accept_qty = fields.Integer(string='Accept Qty', default=0)
    sn_iqc_reject_qty = fields.Integer(string='Reject Qty', default=1)
    sn_iqc_sampling_standard_id = fields.Many2one(
        'sn.wsd.iqc.sampling.standard',
        string='Sampling Matrix',
        check_company=True,
        default=lambda self: self.env.ref(
            'sn_wsd_iqc.sampling_standard_gb2828',
            raise_if_not_found=False,
        ),
    )

    @api.constrains('sn_iqc_sample_size', 'sn_iqc_accept_qty', 'sn_iqc_reject_qty')
    def _check_sn_iqc_sampling_numbers(self):
        for spec in self:
            if spec.sn_iqc_sample_size <= 0:
                raise ValidationError(_('The IQC sample size must be greater than zero.'))
            if spec.sn_iqc_accept_qty < 0 or spec.sn_iqc_reject_qty < 0:
                raise ValidationError(_('The IQC acceptance numbers cannot be negative.'))
            if spec.sn_iqc_reject_qty and spec.sn_iqc_accept_qty > spec.sn_iqc_reject_qty:
                raise ValidationError(_(
                    'The IQC acceptance quantity must not exceed the rejection quantity.'))

    @api.model
    def _sn_iqc_match_spec(self, product, partner=None, company=None, node=None):
        """Effective incoming inspection scheme matching a receipt material.

        The scope widens from the single product/category of the generic SIP to
        the multi-product and multi-category lists the incoming schemes always
        had. Priority follows the same order: partner, product, product
        template, category. A spec bound to a category also covers the
        materials of all its child categories.
        """
        company = company or self.env.company
        if not product:
            return self.browse()
        candidates = self.search([
            ('stage', '=', 'iqc'),
            ('active', '=', True),
            ('sn_iqc_state', '=', 'effective'),
            ('company_id', 'in', [company.id, False]),
        ])
        if not candidates:
            return self.browse()

        product_tmpl = product.product_tmpl_id
        categ = product.categ_id
        partner_id = partner.id if partner else False
        best_spec = self.browse()
        best_score = -1
        for spec in candidates:
            if spec.partner_id and spec.partner_id.id != partner_id:
                continue
            if spec.product_id and spec.product_id.id != product.id:
                continue
            if spec.categ_id:
                prod_categ = categ
                matched = False
                while prod_categ:
                    if spec.categ_id.id == prod_categ.id:
                        matched = True
                        break
                    prod_categ = prod_categ.parent_id
                if not matched:
                    continue
            if spec.sn_iqc_product_tmpl_ids and product_tmpl not in spec.sn_iqc_product_tmpl_ids:
                continue
            if spec.sn_iqc_product_categ_ids and categ not in spec.sn_iqc_product_categ_ids:
                continue
            score = 0
            if spec.partner_id:
                score += 1000
            if spec.product_id:
                score += 100
            if product_tmpl in spec.sn_iqc_product_tmpl_ids:
                score += 50
            if categ and categ in spec.sn_iqc_product_categ_ids:
                score += 20
            if spec.categ_id:
                score += 10
            if score > best_score:
                best_score = score
                best_spec = spec
        return best_spec


class QmsSpecItem(models.Model):
    _inherit = 'qms.spec.item'

    sn_iqc_nominal_value = fields.Float(string='Nominal Value', digits=(16, 4))
    sn_iqc_tolerance = fields.Float(
        string='Tolerance (±)',
        digits=(16, 4),
        help='Half width of the band auto-generated measurements scatter in, '
             'around the nominal value. Generated figures stay inside the '
             'item limits; when it is left at zero the symmetric deviation of '
             'the limits is used instead.',
    )
    sn_iqc_decimal_places = fields.Integer(string='Decimal Places', default=2)
    sn_iqc_expected_value = fields.Char(string='Expected Value')
    sn_iqc_instruction = fields.Text(string='Inspection Method / Standard')
    sn_iqc_sample_record_mode = fields.Selection(
        [('per_lot', 'One Value per Lot'), ('per_sample', 'One Value per Sample')],
        string='Sample Record Mode',
        default='per_lot',
        required=True,
    )

    @api.onchange('library_item_id')
    def _onchange_library_item_id(self):
        """Copy the incoming fields of the library item onto the spec item."""
        super()._onchange_library_item_id()
        for item in self:
            library = item.library_item_id
            if not library:
                continue
            item.sn_iqc_nominal_value = library.sn_iqc_nominal_value
            item.sn_iqc_tolerance = library.sn_iqc_tolerance
            item.sn_iqc_decimal_places = library.sn_iqc_decimal_places
            item.sn_iqc_expected_value = library.sn_iqc_expected_value
            if library.description and not item.sn_iqc_instruction:
                item.sn_iqc_instruction = library.description
            item.sn_iqc_sample_record_mode = library.sn_iqc_sample_record_mode


class QmsCheckItemLibrary(models.Model):
    _inherit = 'qms.check.item.library'

    sn_iqc_nominal_value = fields.Float(string='Nominal Value', digits=(16, 4))
    sn_iqc_tolerance = fields.Float(
        string='Tolerance (±)',
        digits=(16, 4),
        help='Half width of the band auto-generated measurements scatter in, '
             'around the nominal value. Generated figures stay inside the '
             'item limits; when it is left at zero the symmetric deviation of '
             'the limits is used instead.',
    )
    sn_iqc_decimal_places = fields.Integer(string='Decimal Places', default=2)
    sn_iqc_expected_value = fields.Char(string='Expected Value')
    sn_iqc_sample_record_mode = fields.Selection(
        [('per_lot', 'One Value per Lot'), ('per_sample', 'One Value per Sample')],
        string='Sample Record Mode',
        default='per_lot',
        required=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'sn_iqc_sample_record_mode' not in vals \
                    and vals.get('input_type') == 'numeric':
                vals['sn_iqc_sample_record_mode'] = 'per_sample'
        return super().create(vals_list)


class SnIqcItemGroup(models.Model):
    _name = 'sn.wsd.iqc.item.group'
    _description = 'Incoming Inspection Item Group'
    _order = 'code, id'
    _check_company_auto = True

    name = fields.Char(string='Group Name', required=True)
    code = fields.Char(string='Group Code', required=True, index=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )
    item_ids = fields.Many2many(
        'qms.check.item.library',
        'sn_wsd_iqc_item_group_library_rel',
        'group_id',
        'item_id',
        string='Check Items',
    )
    note = fields.Text(string='Notes')

    _code_company_uniq = models.Constraint(
        'unique(company_id, code)',
        'The item group code must be unique per company.',
    )
