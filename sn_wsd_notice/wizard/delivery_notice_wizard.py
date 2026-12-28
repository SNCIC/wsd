from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command


class SnDeliveryNoticeWizard(models.TransientModel):
    """Choose the keeper and the quantities of a delivery notice.

    The order lines selected in the order details are expanded into one
    delivery line per delivery move, so the notice shows the delivery orders
    the lines are shipped with and the quantities can be adjusted one by one
    before the notice is created.
    """

    _name = 'sn.delivery.notice.wizard'
    _description = 'Create Sales Delivery Notice'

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
    date_delivery = fields.Date(
        string='Delivery Date',
        default=fields.Date.context_today,
    )
    note = fields.Text(string='Remark')
    line_ids = fields.One2many(
        comodel_name='sn.delivery.notice.wizard.line',
        inverse_name='wizard_id',
        string='Delivery Lines',
    )
    warning = fields.Text(
        string='Skipped Lines',
        readonly=True,
        help='Order lines left out of the notice, with the reason why.',
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if 'line_ids' not in fields_list or res.get('line_ids'):
            return res
        sale_line_ids = self.env.context.get('default_sale_line_ids') or []
        sale_lines = self.env['sale.order.line'].browse(sale_line_ids)
        res.update(self._sn_prepare_lines(sale_lines))
        return res

    def _sn_prepare_lines(self, sale_lines):
        """One wizard line per delivery move of the selected order lines."""
        commands = []
        skipped = []
        claimed_moves = self.env['sn.delivery.notice.line'].sudo().search([
            ('notice_id.state', 'in', ('draft', 'confirmed')),
            ('quantity', '>', 0),
        ]).move_id
        for sale_line in sale_lines:
            if sale_line.state != 'sale':
                skipped.append(_(
                    '%(line)s: the order is not confirmed.',
                    line=sale_line.display_name))
                continue
            if sale_line.order_id.sn_closed:
                skipped.append(_(
                    '%(line)s: the order is closed.',
                    line=sale_line.display_name))
                continue
            moves = sale_line._sn_get_delivery_moves().filtered(
                lambda move: move.product_uom_qty > 0)
            if not moves:
                skipped.append(_(
                    '%(line)s: no delivery left to ship.',
                    line=sale_line.display_name))
                continue
            for move in moves:
                if move in claimed_moves:
                    skipped.append(_(
                        '%(line)s: the delivery %(picking)s is already on '
                        'another notice.',
                        line=sale_line.display_name,
                        picking=move.picking_id.name))
                    continue
                commands.append(Command.create({
                    'sale_line_id': sale_line.id,
                    'move_id': move.id,
                    'quantity': move.product_uom_qty,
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
        for line in lines:
            if line.quantity > line.product_uom_qty:
                raise UserError(_(
                    'Line %(product)s: the quantity to deliver (%(quantity)s) '
                    'is above the ordered quantity (%(demand)s).',
                    product=line.product_name,
                    quantity=line.quantity,
                    demand=line.product_uom_qty,
                ))
        orders = lines.sale_line_id.order_id
        closed_orders = orders.filtered('sn_closed')
        if closed_orders:
            raise UserError(_(
                'The order %(order)s is closed: no delivery notice can be '
                'created.',
                order=closed_orders[:1].name,
            ))
        partners = orders.partner_id
        if len(partners) != 1:
            raise UserError(_(
                'One notice carries the lines of one customer: %(count)s '
                'customers are selected.',
                count=len(partners),
            ))
        if len(orders.company_id) != 1:
            raise UserError(_(
                'The selected lines do not belong to the same company.'))
        company = orders.company_id
        warehouse = orders.warehouse_id[:1] or self.env['stock.warehouse'].search(
            [('company_id', '=', company.id)], limit=1)
        notice = self.env['sn.delivery.notice'].create({
            'partner_id': partners.id,
            'company_id': company.id,
            'warehouse_id': warehouse.id,
            'keeper_user_id': self.keeper_user_id.id,
            'date_delivery': self.date_delivery,
            'note': self.note,
            'line_ids': [Command.create({
                'sale_line_id': line.sale_line_id.id,
                'move_id': line.move_id.id,
                'quantity': line.quantity,
                'note': line.note,
            }) for line in lines],
        })
        return {
            'type': 'ir.actions.act_window',
            'name': notice.name,
            'res_model': 'sn.delivery.notice',
            'res_id': notice.id,
            'view_mode': 'form',
            'target': 'current',
        }


class SnDeliveryNoticeWizardLine(models.TransientModel):
    """Delivery line of the notice wizard, read on a delivery move."""

    _name = 'sn.delivery.notice.wizard.line'
    _description = 'Delivery Notice Wizard Line'
    _order = 'wizard_id, id'

    wizard_id = fields.Many2one(
        comodel_name='sn.delivery.notice.wizard',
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
    move_id = fields.Many2one(
        comodel_name='stock.move',
        string='Delivery Move',
        required=True,
        ondelete='cascade',
    )
    picking_id = fields.Many2one(
        comodel_name='stock.picking',
        string='Delivery Order',
        related='move_id.picking_id',
    )
    picking_name = fields.Char(
        string='Delivery No.',
        related='move_id.picking_id.name',
    )
    product_code = fields.Char(
        string='Product Code',
        related='move_id.product_id.default_code',
    )
    product_name = fields.Char(
        string='Product Name',
        related='move_id.product_id.name',
    )
    material_specification = fields.Char(
        string='Specification',
        related='move_id.product_id.material_specification',
    )
    product_uom_id = fields.Many2one(
        comodel_name='uom.uom',
        string='Unit',
        related='move_id.product_uom',
    )
    product_uom_qty = fields.Float(
        string='Ordered',
        related='move_id.product_uom_qty',
    )
    quantity = fields.Float(
        string='Deliver Now',
        digits='Product Unit',
        required=True,
    )
    note = fields.Char(string='Remark')
