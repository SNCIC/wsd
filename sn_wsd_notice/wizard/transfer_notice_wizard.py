from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command


class SnTransferNoticeWizard(models.TransientModel):
    """Choose the locations, the keeper and the quantities of a transfer.

    The sales staff selects the order lines concerned by the transfer and says
    where the material goes: the notice created here asks the warehouse to
    move it, and the keeper validates the transfer from the notice.
    """

    _name = 'sn.transfer.notice.wizard'
    _description = 'Create Internal Transfer Notice'

    sale_line_ids = fields.Many2many(
        comodel_name='sale.order.line',
        string='Order Lines',
        help='Order lines the notice is created from.',
    )
    keeper_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Warehouse Keeper',
        required=True,
        default=lambda self: self.env.company.sn_notice_keeper_id,
        help='User the warehouse validation of the notice is assigned to.',
    )
    source_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='From Location',
        required=True,
        domain="[('usage', '=', 'internal')]",
        help='Location the material leaves.',
    )
    destination_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='To Location',
        required=True,
        domain="[('usage', '=', 'internal')]",
        help='Location the material is transferred to.',
    )
    date_transfer = fields.Date(
        string='Transfer Date',
        default=fields.Date.context_today,
    )
    note = fields.Text(string='Remark')
    line_ids = fields.One2many(
        comodel_name='sn.transfer.notice.wizard.line',
        inverse_name='wizard_id',
        string='Transfer Lines',
    )
    warning = fields.Text(
        string='Skipped Lines',
        readonly=True,
        help='Order lines left out of the notice, with the reason why.',
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        sale_line_ids = self.env.context.get('default_sale_line_ids') or []
        sale_lines = self.env['sale.order.line'].browse(sale_line_ids)
        if 'source_location_id' in fields_list and not res.get(
                'source_location_id'):
            warehouse = sale_lines.sudo().order_id.warehouse_id[:1]
            if warehouse and warehouse.lot_stock_id:
                res['source_location_id'] = warehouse.lot_stock_id.id
        if 'line_ids' in fields_list and not res.get('line_ids'):
            res.update(self._sn_prepare_lines(sale_lines))
        return res

    def _sn_prepare_lines(self, sale_lines):
        """One wizard line per order line still to deliver."""
        commands = []
        skipped = []
        for sale_line in sale_lines:
            if sale_line.state != 'sale':
                skipped.append(_(
                    '%(line)s: the order is not confirmed.',
                    line=sale_line.display_name))
                continue
            if not sale_line.product_id:
                skipped.append(_(
                    '%(line)s: the line carries no material.',
                    line=sale_line.display_name))
                continue
            quantity = sale_line.qty_to_deliver
            if quantity <= 0:
                skipped.append(_(
                    '%(line)s: nothing left to deliver.',
                    line=sale_line.display_name))
                continue
            commands.append(Command.create({
                'sale_line_id': sale_line.id,
                'product_id': sale_line.product_id.id,
                'product_uom_id': sale_line.product_uom_id.id,
                'quantity': quantity,
                'note': sale_line.note,
            }))
        return {
            'line_ids': commands,
            'warning': '\n'.join(skipped) or False,
        }

    def action_create(self):
        """Create the notice and open it."""
        self.ensure_one()
        lines = self.line_ids.filtered(lambda line: line.quantity > 0)
        if not lines:
            raise UserError(_(
                'Set a quantity on at least one line before creating the '
                'notice.'))
        if self.source_location_id == self.destination_location_id:
            raise UserError(_(
                'The material cannot be transferred to the location it '
                'already is in.'))
        orders = lines.sale_line_id.order_id
        if len(orders.company_id) > 1:
            raise UserError(_(
                'The selected lines do not belong to the same company.'))
        company = (orders.company_id
                   or self.source_location_id.company_id
                   or self.env.company)
        warehouse = (self.source_location_id.warehouse_id
                     or orders.warehouse_id[:1]
                     or self.env['stock.warehouse'].search(
                         [('company_id', '=', company.id)], limit=1))
        notice = self.env['sn.transfer.notice'].create({
            'company_id': company.id,
            'warehouse_id': warehouse.id,
            'keeper_user_id': self.keeper_user_id.id,
            'source_location_id': self.source_location_id.id,
            'destination_location_id': self.destination_location_id.id,
            'date_transfer': self.date_transfer,
            'note': self.note,
            'line_ids': [Command.create({
                'sale_line_id': line.sale_line_id.id,
                'product_id': line.product_id.id,
                'product_uom_id': line.product_uom_id.id,
                'quantity': line.quantity,
                'note': line.note,
            }) for line in lines],
        })
        return {
            'type': 'ir.actions.act_window',
            'name': notice.name,
            'res_model': 'sn.transfer.notice',
            'res_id': notice.id,
            'view_mode': 'form',
            'target': 'current',
        }


class SnTransferNoticeWizardLine(models.TransientModel):
    """Transfer line of the notice wizard, read on a sale order line."""

    _name = 'sn.transfer.notice.wizard.line'
    _description = 'Transfer Notice Wizard Line'
    _order = 'wizard_id, id'

    wizard_id = fields.Many2one(
        comodel_name='sn.transfer.notice.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade',
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Order Line',
        required=True,
        ondelete='cascade',
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        required=True,
        ondelete='cascade',
    )
    product_code = fields.Char(
        string='Product Code',
        related='product_id.default_code',
    )
    product_name = fields.Char(
        string='Product Name',
        related='product_id.name',
    )
    material_specification = fields.Char(
        string='Specification',
        related='product_id.material_specification',
    )
    product_uom_id = fields.Many2one(
        comodel_name='uom.uom',
        string='Unit',
        required=True,
    )
    product_uom_qty = fields.Float(
        string='Ordered',
        related='sale_line_id.product_uom_qty',
    )
    quantity = fields.Float(
        string='Quantity',
        digits='Product Unit',
        required=True,
    )
    note = fields.Char(string='Remark')
