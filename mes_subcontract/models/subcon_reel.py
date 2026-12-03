# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesSubconReel(models.Model):
    _name = 'mes.subcon.reel'
    _description = 'Subcontractor Virtual Location Reel Ledger'
    _inherit = ['mail.thread']
    _order = 'issue_date desc, id desc'
    _rec_name = 'code'
    _check_company_auto = True

    _code_uniq = models.UniqueIndex('(code)')

    code = fields.Char(
        string='Ledger No.',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Subcontractor',
        required=True,
        index=True,
        tracking=True,
    )
    location_id = fields.Many2one(
        'stock.location',
        string='Subcontractor Location',
        domain="[('usage', '=', 'internal')]",
        check_company=True,
        index=True,
    )
    purchase_id = fields.Many2one(
        'purchase.order',
        string='Purchase Order',
        check_company=True,
        index='btree_not_null',
    )
    picking_id = fields.Many2one(
        'stock.picking',
        string='Issue Transfer',
        check_company=True,
        index='btree_not_null',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Component',
        required=True,
        check_company=True,
        index=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Reel / Lot',
        domain="[('product_id', '=', product_id)]",
        check_company=True,
        index='btree_not_null',
    )
    reel_code = fields.Char(
        string='Reel ID',
        index=True,
        help='Unique reel or batch identifier sent to the subcontractor.',
    )
    issue_date = fields.Date(
        string='Issue Date',
        required=True,
        default=fields.Date.context_today,
        index=True,
    )
    qty_issued = fields.Float(
        string='Issued Qty',
        required=True,
        default=0.0,
        digits='Product Unit',
        tracking=True,
    )
    qty_theoretical_used = fields.Float(
        string='Theoretical Consumed',
        default=0.0,
        digits='Product Unit',
    )
    qty_allowed_loss = fields.Float(
        string='Allowed Loss',
        default=0.0,
        digits='Product Unit',
    )
    qty_actual_loss = fields.Float(
        string='Actual Loss',
        default=0.0,
        digits='Product Unit',
    )
    qty_excess_loss = fields.Float(
        string='Excess Loss',
        compute='_compute_quantities',
        store=True,
        digits='Product Unit',
    )
    qty_returned = fields.Float(
        string='Returned Qty',
        default=0.0,
        digits='Product Unit',
    )
    qty_balance = fields.Float(
        string='Balance Qty',
        compute='_compute_quantities',
        store=True,
        digits='Product Unit',
    )
    unit_price = fields.Float(
        string='Unit Cost',
        digits='Product Price',
        help='Component unit cost used for excess loss deduction.',
    )
    state = fields.Selection(
        [
            ('issued', 'Issued'),
            ('partial', 'Partially Consumed'),
            ('consumed', 'Consumed'),
            ('returned', 'Returned'),
        ],
        string='Status',
        default='issued',
        required=True,
        index=True,
        tracking=True,
    )
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )

    @api.constrains('qty_issued', 'qty_returned')
    def _check_quantities(self):
        for rec in self:
            if rec.qty_issued < 0:
                raise ValidationError(_('Issued quantity cannot be negative.'))
            if rec.qty_returned < 0:
                raise ValidationError(_('Returned quantity cannot be negative.'))

    @api.depends(
        'qty_issued',
        'qty_theoretical_used',
        'qty_allowed_loss',
        'qty_actual_loss',
        'qty_returned',
    )
    def _compute_quantities(self):
        for rec in self:
            rec.qty_excess_loss = max(0.0, rec.qty_actual_loss - rec.qty_allowed_loss)
            rec.qty_balance = (
                rec.qty_issued
                - rec.qty_theoretical_used
                - rec.qty_actual_loss
                - rec.qty_returned
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == _('New'):
                vals['code'] = self.env['ir.sequence'].next_by_code('mes.subcon.reel') or _('New')
            if not vals.get('location_id') and vals.get('partner_id'):
                partner = self.env['res.partner'].browse(vals['partner_id'])
                company = (
                    self.env['res.company'].browse(vals['company_id'])
                    if vals.get('company_id')
                    else self.env.company
                )
                loc = partner.with_company(company).property_stock_subcontractor or company.subcontracting_location_id
                if loc:
                    vals['location_id'] = loc.id
            if not vals.get('reel_code') and vals.get('lot_id'):
                lot = self.env['stock.lot'].browse(vals['lot_id'])
                vals['reel_code'] = lot.name
            if not vals.get('unit_price') and vals.get('product_id'):
                product = self.env['product.product'].browse(vals['product_id'])
                vals['unit_price'] = product.standard_price
        return super().create(vals_list)

    def _refresh_state(self):
        """Update reel lifecycle state from consumption and return balances."""
        for rec in self:
            if rec.qty_balance <= 1e-6:
                if rec.qty_returned > 0 and rec.qty_theoretical_used <= 1e-6 and rec.qty_actual_loss <= 1e-6:
                    rec.state = 'returned'
                else:
                    rec.state = 'consumed'
            elif rec.qty_theoretical_used > 0 or rec.qty_actual_loss > 0 or rec.qty_returned > 0:
                rec.state = 'partial'
            else:
                rec.state = 'issued'

    def action_record_return(self, qty=None):
        """Record returned component quantity from subcontractor back to warehouse."""
        for rec in self:
            return_qty = rec.qty_balance if qty is None else qty
            if return_qty <= 0:
                raise UserError(_('Return quantity must be greater than zero on reel %s.', rec.code))
            if return_qty > rec.qty_balance + 1e-6:
                raise UserError(_(
                    'Return quantity (%(ret).4f) exceeds remaining balance (%(bal).4f) on reel %(code)s.',
                    ret=return_qty,
                    bal=rec.qty_balance,
                    code=rec.code,
                ))
            rec.qty_returned += return_qty
            rec._refresh_state()
        return True
