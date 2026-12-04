# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class EamSparePartLine(models.Model):
    _name = 'eam.spare.part.line'
    _description = 'EAM Maintenance Spare Part Consumption Line'
    _order = 'id'
    _check_company_auto = True

    _qty_positive = models.Constraint(
        'CHECK (qty > 0)',
        'Spare part quantity must be strictly positive.',
    )

    request_id = fields.Many2one(
        'maintenance.request',
        string='Maintenance Request',
        required=True,
        ondelete='cascade',
        index=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Spare Part',
        required=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Lot / Serial Number',
        domain="[('product_id', '=', product_id)]",
        check_company=True,
    )
    qty = fields.Float(string='Quantity', default=1.0, required=True)
    uom_id = fields.Many2one(
        'uom.uom',
        string='Unit',
        related='product_id.uom_id',
        readonly=True,
    )
    location_src_id = fields.Many2one(
        'stock.location',
        string='Source Location',
        domain="[('usage', '=', 'internal')]",
        check_company=True,
    )
    picking_id = fields.Many2one(
        'stock.picking',
        string='Spare Issue Transfer',
        readonly=True,
        index='btree_not_null',
    )
    state = fields.Selection(
        [
            ('draft', 'Pending'),
            ('issued', 'Issued'),
        ],
        string='Status',
        default='draft',
        required=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='request_id.company_id',
        store=True,
    )

    @api.constrains('qty')
    def _check_qty(self):
        for line in self:
            if line.qty <= 0:
                raise ValidationError(_('Spare part quantity must be greater than zero.'))


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    eam_request_id = fields.Many2one(
        'maintenance.request',
        string='Maintenance Request',
        index='btree_not_null',
    )
