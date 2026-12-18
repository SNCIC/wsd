# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models


QMS_STAGE_SELECTION = [
    ('iqc', 'IQC (Incoming)'),
    ('fai', 'FAI (First Article)'),
    ('ipqc', 'IPQC (In-Process)'),
    ('fqc', 'FQC (Final Before Inbound)'),
    ('oqc', 'OQC (Outgoing Before Shipment)'),
]

QMS_INPUT_TYPE_SELECTION = [
    ('pass_fail', 'Pass / Fail'),
    ('numeric', 'Numeric Measurement'),
    ('text', 'Text Input'),
    ('selection', 'Custom Selection'),
    ('photo', 'Mandatory Photo Evidence'),
]

QMS_DEFECT_LEVEL_SELECTION = [
    ('cr', 'CR (Critical)'),
    ('ma', 'MA (Major)'),
    ('mi', 'MI (Minor)'),
]

QMS_AUTO_VALIDATOR_SELECTION = [
    ('none', 'Manual Only'),
    ('verify_3codes', 'Auto Verify 3-Code Binding (SN / Nameplate / Carton)'),
]


class QmsCheckItemLibrary(models.Model):
    _name = 'qms.check.item.library'
    _description = 'QMS Enterprise Check Item Library'
    _order = 'code, id'

    _code_uniq = models.Constraint(
        'unique (code)',
        'Check item library code must be unique.',
    )

    code = fields.Char(string='Item Code', required=True, index=True)
    name = fields.Char(string='Check Item Name', required=True)
    category = fields.Selection(
        [
            ('appearance', 'Appearance / Cosmetic'),
            ('dimension', 'Dimension / Mechanical'),
            ('electrical', 'Electrical / Functional'),
            ('packaging', 'Packaging / 3-Code'),
            ('label', 'Label / RoHS / Date Code'),
            ('process', 'Process / ESD / Environment'),
            ('other', 'Other'),
        ],
        string='Category',
        default='appearance',
        required=True,
    )
    input_type = fields.Selection(
        QMS_INPUT_TYPE_SELECTION,
        string='Input Type',
        default='pass_fail',
        required=True,
    )
    defect_level = fields.Selection(
        QMS_DEFECT_LEVEL_SELECTION,
        string='Defect Level',
        default='ma',
        required=True,
    )
    lower_limit = fields.Float(string='Lower Limit', digits=(16, 4))
    upper_limit = fields.Float(string='Upper Limit', digits=(16, 4))
    uom = fields.Char(string='Unit of Measure')
    selection_options = fields.Char(
        string='Selection Options',
        help='Comma-separated allowed options when Input Type is Custom Selection.',
    )
    auto_validator = fields.Selection(
        QMS_AUTO_VALIDATOR_SELECTION,
        string='Auto Validator',
        default='none',
        required=True,
    )
    is_required = fields.Boolean(string='Required', default=True)
    description = fields.Text(string='Inspection Method / Standard')
    active = fields.Boolean(default=True)


class QmsSpec(models.Model):
    _name = 'qms.spec'
    _description = 'QMS Dynamic Inspection Specification (SIP)'
    _inherit = ['mail.thread']
    _order = 'stage, code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'SIP specification code must be unique per company.',
    )

    name = fields.Char(string='Specification Name', required=True, tracking=True)
    code = fields.Char(string='Spec Code', required=True, index=True, tracking=True)
    stage = fields.Selection(
        QMS_STAGE_SELECTION,
        string='Inspection Stage',
        required=True,
        index=True,
        tracking=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Customer / Supplier',
        index='btree_not_null',
        help='Highest priority match: specific customer (FQC/OQC) or supplier (IQC).',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        index='btree_not_null',
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    categ_id = fields.Many2one(
        'product.category',
        string='Product Category',
        index='btree_not_null',
    )
    operation_template_id = fields.Many2one(
        'mes.operation.template',
        string='Operation Template',
        index='btree_not_null',
        help='Match any route node instantiated from this standard operation. '
             'The same operation appears under many node ids (one per route '
             'version), so the template is the only stable binding.',
    )
    aql_plan_id = fields.Many2one(
        'qms.aql.plan',
        string='AQL Sampling Plan',
        check_company=True,
    )
    auto_trigger = fields.Boolean(
        string='Auto Create Inspection',
        default=False,
        tracking=True,
        help='Shop-floor auto gate, FAI and FQC stages only: '
             'FAI - the first-article inspection is created automatically when the first unit '
             'of a product this station has not first-articled yet passes; '
             'FQC - the FQC inspection is created automatically on the first good output '
             'of each MO at this operation. Other stages ignore this flag.',
    )
    fai_allowed_qty = fields.Integer(
        string='FAI Allowed First Articles',
        default=3,
        required=True,
        help='Maximum number of first-article units allowed to pass before FAI sign-off. '
             'FAI stage only: it sizes the first-article window opened on each station.',
    )
    item_ids = fields.One2many('qms.spec.item', 'spec_id', string='Check Items', copy=True)
    active = fields.Boolean(default=True)
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )

    @api.model
    def _match_spec(self, stage, product=None, partner=None, node=None, company=None):
        """Match SIP by strict priority: Customer/Partner > Product > Category > Generic Default.

        Within the same scope tier, an operation template binding takes precedence
        over a generic (unbound) specification.
        """
        company = company or self.env.company
        domain = [
            ('stage', '=', stage),
            ('active', '=', True),
            ('company_id', 'in', [company.id, False]),
        ]
        candidates = self.search(domain)
        if not candidates:
            return self.browse()

        product_id = product.id if product else False
        categ_id = product.categ_id.id if product and product.categ_id else False
        partner_id = partner.id if partner else False

        best_spec = self.browse()
        best_score = -1
        for spec in candidates:
            # Reject mismatched explicit constraints
            if spec.partner_id and spec.partner_id.id != partner_id:
                continue
            if spec.product_id and spec.product_id.id != product_id:
                continue
            if spec.categ_id and spec.categ_id.id != categ_id:
                continue
            # Operation constraint: a template binding matches every node the
            # routes instantiated from the same standard operation.
            node_template_id = (node.template_id.id if node and node.template_id else False)
            if spec.operation_template_id and spec.operation_template_id.id != node_template_id:
                continue

            # Weighted priority: partner (1000) > product (100) > category (10)
            # > operation template (2)
            score = 0
            if spec.partner_id:
                score += 1000
            if spec.product_id:
                score += 100
            if spec.categ_id:
                score += 10
            if spec.operation_template_id:
                score += 2
            if score > best_score:
                best_score = score
                best_spec = spec
        return best_spec

    @api.model
    def _has_auto_trigger(self, stage, company=None):
        """Cheap pre-check for station-pass hooks: skip spec matching entirely
        when no active SIP of this stage is configured for auto creation."""
        company = company or self.env.company
        return bool(self.search_count([
            ('stage', '=', stage),
            ('auto_trigger', '=', True),
            ('active', '=', True),
            ('company_id', 'in', [company.id, False]),
        ]))


class QmsSpecItem(models.Model):
    _name = 'qms.spec.item'
    _description = 'QMS SIP Check Item'
    _order = 'sequence, id'

    spec_id = fields.Many2one(
        'qms.spec',
        string='Specification',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10, required=True)
    library_item_id = fields.Many2one(
        'qms.check.item.library',
        string='Library Item',
    )
    code = fields.Char(string='Item Code', required=True)
    name = fields.Char(string='Item Name', required=True)
    input_type = fields.Selection(
        QMS_INPUT_TYPE_SELECTION,
        string='Input Type',
        default='pass_fail',
        required=True,
    )
    defect_level = fields.Selection(
        QMS_DEFECT_LEVEL_SELECTION,
        string='Defect Level',
        default='ma',
        required=True,
    )
    lower_limit = fields.Float(string='Lower Limit', digits=(16, 4))
    upper_limit = fields.Float(string='Upper Limit', digits=(16, 4))
    uom = fields.Char(string='Unit')
    selection_options = fields.Char(string='Selection Options')
    auto_validator = fields.Selection(
        QMS_AUTO_VALIDATOR_SELECTION,
        string='Auto Validator',
        default='none',
        required=True,
    )
    is_required = fields.Boolean(string='Required', default=True)

    @api.onchange('library_item_id')
    def _onchange_library_item_id(self):
        for item in self:
            lib = item.library_item_id
            if lib:
                item.code = lib.code
                item.name = lib.name
                item.input_type = lib.input_type
                item.defect_level = lib.defect_level
                item.lower_limit = lib.lower_limit
                item.upper_limit = lib.upper_limit
                item.uom = lib.uom
                item.selection_options = lib.selection_options
                item.auto_validator = lib.auto_validator
                item.is_required = lib.is_required
