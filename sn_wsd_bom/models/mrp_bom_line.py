import json
from fractions import Fraction
from urllib.parse import urlencode

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .bom_export import BOM_DETAIL_EXPORT_URL

# The ERP expresses the component usage as numerator / denominator. In the live
# Kingdee accounts every denominator is an integer (measured up to 200000 on
# 2026-12-08) while the numerator may be a decimal (0.00089, 0.05, 0.12, ...), so
# the numerator is a float and the denominator an integer. The bound is a sanity
# guard for a derived fraction, not a limit of the account.
MAX_FRACTION_DENOMINATOR = 1000000

# Board side of a component line: which side of the board the material goes
# on. A single-side product uses "single" only, a double-side product its Top
# (T) and Bottom (B) sides.
SIDE_SELECTION = [
    ('single', 'Single'),
    ('top', 'Top (T)'),
    ('bottom', 'Bottom (B)'),
]


def fraction_from_qty(qty):
    """Return ``(numerator, denominator)`` for a component quantity.

    Fallback only: used when a quantity comes from a source that has no
    fraction and no denominator can be kept (a report row without its line). The
    value stored by the ERP is rounded, so the closest fraction is a best
    effort, not the original numerator/denominator.
    """
    fraction = Fraction(float(qty or 0.0)).limit_denominator(
        MAX_FRACTION_DENOMINATOR)
    return float(fraction.numerator), fraction.denominator


class MrpBomLine(models.Model):
    """Parent information carried down to the component lines.

    The BOM details list shows every component line on its own row, the way the
    Kingdee BOM detail list does: the columns of the parent BOM are printed on
    the first line of that BOM only. Storing the related values keeps the list
    sortable, groupable and searchable on the parent columns.

    The usage fraction (numerator / denominator), the board side and the
    advance issue flag are the ERP BoM fields formerly provided by the retired
    sn_wsd_mrp module, relocated here. The loss rate lives in sn_wsd_material.
    """

    _inherit = 'mrp.bom.line'

    bom_code = fields.Char(
        string='BOM Version',
        related='bom_id.code',
        store=True,
        index=True,
        readonly=True,
    )
    bom_version = fields.Integer(
        string='Version',
        related='bom_id.version',
        store=True,
        readonly=True,
    )
    bom_active = fields.Boolean(
        string='Data Status',
        related='bom_id.active',
        store=True,
        index=True,
        readonly=True,
        help='Production ready BOMs are active, superseded ones are archived.',
    )
    parent_product_code = fields.Char(
        string='Parent Product Code',
        related='bom_id.product_tmpl_id.default_code',
        store=True,
        index=True,
        readonly=True,
    )
    # Not stored: the product name is translatable, a stored related field
    # would keep the value of the language used when the line was written.
    parent_product_name = fields.Char(
        string='Parent Product Name',
        related='bom_id.product_tmpl_id.name',
        readonly=True,
    )
    parent_material_specification = fields.Char(
        string='Parent Specification',
        related='bom_id.material_specification',
        store=True,
        readonly=True,
    )
    categ_id = fields.Many2one(
        'product.category',
        string='BOM Group',
        related='bom_id.product_tmpl_id.categ_id',
        store=True,
        index=True,
        readonly=True,
        help='Product category of the parent product, used as the BOM group '
             'of the details list.',
    )
    workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        related='bom_id.x_workshop_id',
        store=True,
        index=True,
        readonly=True,
    )
    # The remaining header columns of the Bill of Materials list, carried on
    # the component lines so the flat list keeps the fields of the BOM list.
    bom_type = fields.Selection(
        related='bom_id.type',
        store=True,
        readonly=True,
        string='BoM Type',
    )
    bom_picking_type_id = fields.Many2one(
        'stock.picking.type',
        related='bom_id.picking_type_id',
        store=True,
        readonly=True,
        string='Operation Type',
    )
    bom_product_id = fields.Many2one(
        'product.product',
        related='bom_id.product_id',
        store=True,
        readonly=True,
        string='Product Variant',
    )
    bom_remark = fields.Char(
        related='bom_id.remark',
        store=True,
        readonly=True,
        string='BOM Remark',
    )
    bom_product_qty = fields.Float(
        related='bom_id.product_qty',
        store=True,
        readonly=True,
        string='BOM Quantity',
    )
    bom_product_uom_id = fields.Many2one(
        'uom.uom',
        related='bom_id.product_uom_id',
        store=True,
        readonly=True,
        string='BOM Unit',
    )

    # ------------------------------------------------------------------
    # ERP usage fraction (numerator / denominator)
    # ------------------------------------------------------------------
    product_code = fields.Char(
        string='Material Code',
        related='product_id.default_code',
        store=True,
        index=True,
        readonly=True,
    )
    product_name = fields.Char(
        string='Material Name',
        related='product_id.name',
        readonly=True,
    )
    material_code_id = fields.Many2one(
        'product.product',
        string='Material Code',
        compute='_compute_material_code_id',
        readonly=False,
        help='Select the material by its code: the component product is set '
             'to the picked material, the same way the product field does.',
    )

    @api.depends('product_id')
    def _compute_material_code_id(self):
        for line in self:
            line.material_code_id = line.product_id

    @api.onchange('material_code_id')
    def _onchange_material_code_id(self):
        for line in self:
            line.product_id = line.material_code_id
    product_image_128 = fields.Image(
        string='Image',
        related='product_id.image_128',
        readonly=True,
    )
    product_image_1920 = fields.Image(
        string='Image',
        related='product_id.image_1920',
        readonly=True,
    )
    remark = fields.Char(
        string='Remark',
        help='Free-text remark of the component line.',
    )
    qty_numerator = fields.Float(
        string='Numerator',
        default=1.0,
        digits=(16, 6),
        help='The component quantity is the numerator divided by the '
             'denominator, as in the ERP bill of materials.',
    )
    qty_denominator = fields.Integer(
        string='Denominator',
        default=1,
        help='The component quantity is the numerator divided by the '
             'denominator, as in the ERP bill of materials.',
    )

    _qty_denominator_not_zero = models.Constraint(
        'CHECK (qty_denominator <> 0)',
        'The denominator of the component quantity must not be zero.',
    )

    # ------------------------------------------------------------------
    # Board side and advance issue (ERP electronics BoM flags)
    # ------------------------------------------------------------------
    x_board_side = fields.Selection(
        SIDE_SELECTION,
        string='Board Side',
        help='Which side of the board this component goes on. New lines '
             'default to the board type of the BOM product: single-board '
             'products default to Single, double-board products to Top (T).',
    )
    x_advance_issue = fields.Boolean(
        string='Advance Issue',
        help='Pre-issued to the line side instead of being picked per '
             'manufacturing order.',
    )

    @api.model
    def _qty_from_fraction(self, numerator, denominator):
        if not denominator:
            raise ValidationError(
                _('The denominator of the component quantity must not be zero.'))
        return numerator / denominator

    @api.model
    def _qty_fraction(self, qty, denominator=1):
        """Return the usage fraction of a quantity, keeping the denominator.

        The ERP states the component usage as numerator / denominator and the
        side the user edits must stay the side that changes: a quantity written
        without a fraction only moves the numerator, the denominator the line
        already has is kept. A denominator the account cannot hold (absent, zero
        or above the bound) falls back to the closest fraction.
        """
        denominator = int(denominator or 0)
        if 0 < denominator <= MAX_FRACTION_DENOMINATOR:
            numerator = float(qty or 0.0) * denominator
            if denominator != 1:
                numerator = round(numerator, 6)
            return numerator, denominator
        return fraction_from_qty(qty)

    @api.onchange('qty_numerator', 'qty_denominator')
    def _onchange_qty_fraction(self):
        for line in self:
            if line.qty_denominator:
                line.product_qty = line.qty_numerator / line.qty_denominator

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('x_board_side'):
                template = self.env['mrp.bom'].browse(
                    vals.get('bom_id')).product_tmpl_id
                vals['x_board_side'] = (
                    'top' if template.x_board_side == 'double' else 'single')
            if 'qty_numerator' in vals or 'qty_denominator' in vals:
                # The fraction is the source of truth: the ERP expresses the
                # component usage as numerator / denominator.
                vals['product_qty'] = self._qty_from_fraction(
                    vals.get('qty_numerator', 1.0),
                    vals.get('qty_denominator', 1))
            elif 'product_qty' in vals:
                # Catalog, import, scripts and copies only provide the
                # quantity; the numerator carries it and the denominator stays.
                vals['qty_numerator'], vals['qty_denominator'] = self._qty_fraction(
                    vals['product_qty'])
        return super().create(vals_list)

    def write(self, vals):
        qty_fields = {'product_qty', 'qty_numerator', 'qty_denominator'}
        if not qty_fields.intersection(vals):
            return super().write(vals)
        if 'qty_numerator' not in vals and 'qty_denominator' not in vals:
            # Only the quantity changed: write() is called by the catalog, the
            # ECO rebase and external scripts, so the numerator follows the
            # quantity while the denominator stays what the line already had.
            if len(self) == 1:
                numerator, denominator = self._qty_fraction(
                    vals['product_qty'], self.qty_denominator)
                return super().write(dict(
                    vals, qty_numerator=numerator,
                    qty_denominator=denominator))
            result = True
            for line in self:
                numerator, denominator = self._qty_fraction(
                    vals['product_qty'], line.qty_denominator)
                line_vals = dict(
                    vals,
                    qty_numerator=numerator,
                    qty_denominator=denominator,
                )
                result = super(MrpBomLine, line).write(line_vals) and result
            return result
        if len(self) == 1:
            numerator = vals.get('qty_numerator', self.qty_numerator)
            denominator = vals.get('qty_denominator', self.qty_denominator)
            return super().write(dict(
                vals,
                qty_numerator=numerator,
                qty_denominator=denominator,
                product_qty=self._qty_from_fraction(numerator, denominator),
            ))
        result = True
        for line in self:
            numerator = vals.get('qty_numerator', line.qty_numerator)
            denominator = vals.get('qty_denominator', line.qty_denominator)
            line_vals = dict(
                vals,
                qty_numerator=numerator,
                qty_denominator=denominator,
                product_qty=self._qty_from_fraction(numerator, denominator),
            )
            result = super(MrpBomLine, line).write(line_vals) and result
        return result

    @api.onchange('product_id')
    def _onchange_product_id_board_side(self):
        """New line board side follows the board type of the BOM product."""
        for line in self:
            template = line.bom_id.product_tmpl_id
            line.x_board_side = (
                'top' if template.x_board_side == 'double' else 'single')


    def action_open_bom(self):
        """Open the bill the line belongs to, for the detail list."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "mrp.bom",
            "res_id": self.bom_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_new_bom(self):
        """Open a new bill of materials from the flat list."""
        return {
            "type": "ir.actions.act_window",
            "name": _("Bill of Materials"),
            "res_model": "mrp.bom",
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "current",
        }

    def action_open_bom_list(self):
        """Open the BOM header list, with its kanban and form views."""
        action = self.env["ir.actions.actions"]._for_xml_id(
            "sn_wsd_plm.mrp_bom_action_kanban")
        action["target"] = "current"
        return action

    def action_export_xlsx(self):
        """Download the BOM detail rows matching the current search."""
        domain = self.env.context.get('active_domain')
        params = {}
        if domain:
            params['domain'] = json.dumps(domain)
        url = BOM_DETAIL_EXPORT_URL
        if params:
            url = '%s?%s' % (url, urlencode(params))
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'self'}
