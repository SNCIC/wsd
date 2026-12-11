from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class SnTransferNotice(models.Model):
    """Notice the sales staff sends to the warehouse for an internal transfer.

    The sales staff selects the order lines concerned by the transfer, the
    notice asks the warehouse to move the material from one location to
    another, and the keeper prepares and validates the transfer from the
    notice. The transfers of the notice are created when it is sent to the
    warehouse, so the keeper finds the documents in the standard transfer
    menus as well.
    """

    _name = 'sn.transfer.notice'
    _description = 'Internal Transfer Notice'
    _inherit = ['sn.notice.mixin']

    _sn_sequence_code = 'sn.transfer.notice'
    _sn_print_route = '/sn_wsd_notice/transfer_notice/prn'

    source_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='From Location',
        required=True,
        check_company=True,
        domain="[('usage', '=', 'internal')]",
        help='Location the material leaves.',
    )
    destination_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='To Location',
        required=True,
        check_company=True,
        domain="[('usage', '=', 'internal')]",
        help='Location the material is transferred to.',
    )
    date_transfer = fields.Date(
        string='Transfer Date',
        default=fields.Date.context_today,
    )
    line_ids = fields.One2many(
        comodel_name='sn.transfer.notice.line',
        inverse_name='notice_id',
        string='Transfer Lines',
        copy=True,
    )
    picking_ids = fields.Many2many(
        comodel_name='stock.picking',
        string='Transfers',
        compute='_compute_picking_ids',
        store=True,
        help='Transfers created for the notice when it was sent to the '
             'warehouse.',
    )
    sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        string='Sale Orders',
        compute='_compute_sale_order_ids',
        store=True,
    )
    picking_count = fields.Integer(
        string='Transfers',
        compute='_compute_picking_count',
    )

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for notice in self:
            notice.picking_count = len(notice.picking_ids)

    @api.depends('line_ids.picking_id')
    def _compute_picking_ids(self):
        for notice in self:
            notice.picking_ids = notice.line_ids.picking_id

    @api.depends('line_ids.sale_line_id')
    def _compute_sale_order_ids(self):
        for notice in self:
            notice.sale_order_ids = notice.line_ids.sudo().sale_line_id.order_id

    @api.constrains('source_location_id', 'destination_location_id')
    def _check_locations(self):
        for notice in self:
            if (notice.source_location_id
                    and notice.source_location_id
                    == notice.destination_location_id):
                raise ValidationError(_(
                    'The notice %(name)s transfers the material to the '
                    'location it already is in.',
                    name=notice.name,
                ))

    def _sn_get_picking_type(self):
        """Operation type of the transfer the notice asks for."""
        self.ensure_one()
        warehouse = (self.warehouse_id
                     or self.source_location_id.warehouse_id
                     or self.destination_location_id.warehouse_id)
        if not warehouse:
            warehouse = self.env['stock.warehouse'].search(
                [('company_id', '=', self.company_id.id)], limit=1)
        if not warehouse or not warehouse.int_type_id:
            raise UserError(_(
                'No internal transfer operation type is configured for the '
                'warehouse of the notice %(name)s.',
                name=self.name,
            ))
        return warehouse.int_type_id

    def _sn_check_before_confirm(self):
        super()._sn_check_before_confirm()
        lines = self.line_ids
        missing = lines.filtered(lambda line: not line.product_id)
        if missing:
            raise UserError(_(
                'The notice %(name)s has lines without material.',
                name=self.name,
            ))
        empty = lines.filtered(lambda line: line.quantity <= 0)
        if empty:
            raise UserError(_(
                'The following lines of the notice %(name)s have no quantity '
                'to transfer: %(lines)s',
                name=self.name,
                lines=', '.join(empty.mapped('product_id.display_name')),
            ))

    def _sn_confirm(self):
        """Create the internal transfer the keeper validates."""
        self.ensure_one()
        picking_type = self._sn_get_picking_type()
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': self.source_location_id.id,
            'location_dest_id': self.destination_location_id.id,
            'origin': self.name,
            'user_id': self.keeper_user_id.id,
            'company_id': self.company_id.id,
        })
        for line in self.line_ids:
            move = self.env['stock.move'].create(line._sn_prepare_move_values(
                picking))
            line.move_id = move
        picking.action_confirm()

    def _sn_cancel(self):
        """Cancel the transfers the notice has not validated yet."""
        self.ensure_one()
        pickings = self.picking_ids.filtered(
            lambda picking: picking.state not in ('done', 'cancel'))
        if pickings:
            pickings.action_cancel()

    def _sn_check_validate(self):
        super()._sn_check_validate()
        # The keeper may have changed a quantity on the notice: the demand of
        # the transfer follows, so a lowered line leaves nothing behind and a
        # raised line is not booked as an over-delivery.
        for line in self.line_ids:
            move = line.move_id
            if move and move.state not in ('done', 'cancel'):
                move.product_uom_qty = line.quantity

    # ------------------------------------------------------------------
    # Data of the consolidated sheet
    # ------------------------------------------------------------------
    def _sn_get_prn_rows(self):
        """Rows of the consolidated sheet, in the order of the transfers."""
        self.ensure_one()
        rows = []
        lines = self.line_ids.sorted(
            lambda line: (line.picking_name or '', line.sequence, line.id))
        for index, line in enumerate(lines, start=1):
            rows.append({
                'sequence': index,
                'transfer': line.picking_name or '',
                'product_code': line.product_code or '',
                'product_name': line.product_name or '',
                'specification': line.material_specification or '',
                'uom': line.product_uom_id.name or '',
                'quantity': self._sn_prn_number(line.quantity),
                'note': line.note or '',
            })
        return rows

    def _sn_get_prn_total(self):
        """Total quantity of the transfer, printed in the total row."""
        self.ensure_one()
        return self._sn_prn_number(sum(self.line_ids.mapped('quantity')))


class SnTransferNoticeLine(models.Model):
    """One material of the transfer notice."""

    _name = 'sn.transfer.notice.line'
    _description = 'Internal Transfer Notice Line'
    _order = 'notice_id, sequence, id'
    _check_company_auto = True

    notice_id = fields.Many2one(
        comodel_name='sn.transfer.notice',
        string='Notice',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        related='notice_id.company_id',
        store=True,
        index=True,
    )
    # Header information of the notice, carried on its lines so the detail
    # report can print it once per notice (see the merged cells list of
    # sn_wsd_list).
    notice_name = fields.Char(
        string='Notice No.',
        related='notice_id.name',
        store=True,
        index=True,
        help='Number of the notice, the one the detail report sorts on.',
    )
    notice_date = fields.Date(
        string='Transfer Date',
        related='notice_id.date_transfer',
        store=True,
    )
    notice_state = fields.Selection(
        string='Status',
        related='notice_id.state',
        store=True,
        index=True,
    )
    source_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='From Location',
        related='notice_id.source_location_id',
        store=True,
        index=True,
    )
    destination_location_id = fields.Many2one(
        comodel_name='stock.location',
        string='To Location',
        related='notice_id.destination_location_id',
        store=True,
        index=True,
    )
    keeper_user_id = fields.Many2one(
        comodel_name='res.users',
        string='Warehouse Keeper',
        related='notice_id.keeper_user_id',
        store=True,
    )
    sale_order_id = fields.Many2one(
        comodel_name='sale.order',
        string='Sale Order',
        related='sale_line_id.order_id',
        store=True,
        index=True,
    )
    sale_line_id = fields.Many2one(
        comodel_name='sale.order.line',
        string='Order Line',
        ondelete='restrict',
        index=True,
    )
    product_id = fields.Many2one(
        comodel_name='product.product',
        string='Product',
        required=True,
        check_company=True,
        index=True,
    )
    product_code = fields.Char(
        string='Product Code',
        related='product_id.default_code',
        store=True,
    )
    product_name = fields.Char(
        string='Product Name',
        related='product_id.name',
    )
    material_specification = fields.Char(
        string='Specification',
        related='product_id.material_specification',
        store=True,
    )
    product_uom_id = fields.Many2one(
        comodel_name='uom.uom',
        string='Unit',
        required=True,
        compute='_compute_product_uom_id',
        store=True,
        readonly=False,
    )
    quantity = fields.Float(
        string='Quantity',
        digits='Product Unit',
        default=0.0,
        help='Quantity the warehouse transfers on this line. The keeper may '
             'change it before validating the notice.',
    )
    move_id = fields.Many2one(
        comodel_name='stock.move',
        string='Transfer Move',
        ondelete='restrict',
        check_company=True,
        readonly=True,
        copy=False,
        help='Move created on the internal transfer when the notice is sent '
             'to the warehouse.',
    )
    picking_id = fields.Many2one(
        comodel_name='stock.picking',
        string='Transfer Document',
        related='move_id.picking_id',
        store=True,
        index=True,
    )
    picking_name = fields.Char(
        string='Transfer No.',
        related='picking_id.name',
        store=True,
    )
    done_quantity = fields.Float(
        string='Transferred',
        compute='_compute_done_quantity',
        help='Quantity actually booked on the line once the notice is '
             'validated.',
    )
    note = fields.Char(string='Remark')

    @api.depends('product_id')
    def _compute_product_uom_id(self):
        for line in self:
            line.product_uom_id = line.product_id.uom_id

    @api.depends('move_id.quantity', 'move_id.state')
    def _compute_done_quantity(self):
        for line in self:
            move = line.sudo().move_id
            line.done_quantity = move.quantity if move else 0.0

    def action_open_notice(self):
        """Open the notice of the line.

        The transfer notice detail report lists the lines of the notices and
        prints the notice header once per notice: clicking a line opens the
        notice it belongs to, which the line is maintained on.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sn.transfer.notice',
            'res_id': self.notice_id.id,
            'view_mode': 'form',
        }

    @api.constrains('notice_id', 'sale_line_id')
    def _check_same_customer(self):
        for line in self:
            order = line.sudo().sale_line_id.order_id
            notice = line.notice_id
            if order and notice.company_id and order.company_id != notice.company_id:
                raise ValidationError(_(
                    'The order line %(line)s belongs to the company '
                    '%(company)s, not to %(notice_company)s.',
                    line=line.sale_line_id.display_name,
                    company=order.company_id.display_name,
                    notice_company=notice.company_id.display_name,
                ))

    def _sn_prepare_move_values(self, picking):
        """Values of the stock move the notice creates on its transfer."""
        self.ensure_one()
        return {
            'product_id': self.product_id.id,
            'product_uom_qty': self.quantity,
            'product_uom': self.product_uom_id.id,
            'location_id': picking.location_id.id,
            'location_dest_id': picking.location_dest_id.id,
            'picking_id': picking.id,
            'company_id': picking.company_id.id,
            'origin': self.notice_id.name,
        }
