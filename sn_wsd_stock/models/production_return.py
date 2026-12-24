from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    """Production returns: unused components sent back from the workshop.

    A production return is a transfer of the production return operation type
    of the warehouse. It moves the components from the workshop store (the
    destination of the pick components transfer) back to the warehouse stock
    and names the manufacturing order the components were issued for, the
    returner and the return type the Kingdee production return carries.

    The document can be created from the menu or from the return wizard of a
    pick components transfer: the wizard switches the operation type to the
    production return and brings the order and the locations along.
    """

    _inherit = 'stock.picking'

    sn_production_return = fields.Boolean(
        string='Production Return',
        compute='_compute_sn_production_return',
        store=True,
        index=True,
        help='The transfer is a production return: components sent back from '
             'the workshop store to the warehouse stock.',
    )
    sn_return_production_id = fields.Many2one(
        'mrp.production',
        string='Return Manufacturing Order',
        check_company=True,
        index='btree_not_null',
        ondelete='restrict',
        help='Manufacturing order whose components are returned.',
    )
    sn_return_type = fields.Selection(
        selection=[
            ('1', 'Good Material Return'),
            ('2', 'Incoming Defect Return'),
        ],
        string='Return Type',
        default='1',
        required=True,
        help='Return type written on the Kingdee production return lines: '
             'good material or material returned for an incoming defect.',
    )
    sn_return_employee_id = fields.Many2one(
        'hr.employee',
        string='Returner',
        check_company=True,
        help='Employee handing the components back to the warehouse.',
    )

    @api.depends(
        'picking_type_id',
        'picking_type_id.warehouse_id',
        'picking_type_id.warehouse_id.sn_production_return_type_id',
    )
    def _compute_sn_production_return(self):
        for picking in self:
            picking_type = picking.picking_type_id
            warehouse = picking_type.warehouse_id
            picking.sn_production_return = bool(
                warehouse
                and warehouse.sn_production_return_type_id
                and picking_type == warehouse.sn_production_return_type_id
            )

    @api.onchange('sn_return_production_id')
    def _onchange_sn_return_production_id(self):
        if not self.sn_return_production_id:
            return
        production = self.sn_return_production_id
        if not self.origin:
            self.origin = production.name
        warehouse = (
            production.picking_type_id.warehouse_id
            or self.picking_type_id.warehouse_id)
        location = production._sn_return_source_location()
        if not location and warehouse:
            location = warehouse.pbm_loc_id or warehouse.lot_stock_id
        if location:
            self.location_id = location
        if warehouse and warehouse.lot_stock_id:
            self.location_dest_id = warehouse.lot_stock_id

    @api.constrains('sn_production_return', 'sn_return_production_id')
    def _check_sn_return_production_company(self):
        for picking in self.filtered('sn_return_production_id'):
            production = picking.sn_return_production_id
            if production.company_id != picking.company_id:
                raise UserError(_(
                    'The manufacturing order %(order)s belongs to another company '
                    'than the transfer %(document)s.',
                ) % {
                    'order': production.display_name,
                    'document': picking.display_name,
                })

    def _sn_check_production_return(self):
        """Refuse a production return without its order and its returner."""
        for picking in self.filtered('sn_production_return'):
            if not picking.sn_return_production_id:
                raise UserError(_(
                    'Select the manufacturing order of the production return %s '
                    'before validating it.',
                ) % picking.display_name)
            if not picking.sn_return_employee_id:
                raise UserError(_(
                    'Select the returner of the production return %s before '
                    'validating it.',
                ) % picking.display_name)

    def action_sn_load_production_components(self):
        """Add the issued components of the order still on the workshop side.

        The quantities are the completed lines of the pick components transfers
        of the order less what the completed production returns of the same
        order already sent back. The lines are loaded as demand only: the
        reservation assigns the batches of the source location as usual.
        """
        self.ensure_one()
        if not self.sn_production_return:
            raise UserError(_(
                '%s is not a production return.', self.display_name))
        if self.state not in ('draft', 'confirmed', 'assigned'):
            raise UserError(_(
                'The components can only be loaded on an open production return.'))
        production = self.sn_return_production_id
        if not production:
            raise UserError(_(
                'Select the manufacturing order before loading its components.'))
        if self.move_ids.filtered(lambda move: move.state == 'done'):
            raise UserError(_(
                'The production return %s already holds completed movements.',
            ) % self.display_name)
        warehouse = (
            self.picking_type_id.warehouse_id
            or production.picking_type_id.warehouse_id)
        if not warehouse or not warehouse.pbm_type_id:
            raise UserError(_(
                'The manufacturing order %s has no pick components operation.',
            ) % production.display_name)
        issue_pickings = production.picking_ids.filtered(
            lambda picking: picking.picking_type_id == warehouse.pbm_type_id
            and picking.state == 'done')
        if not issue_pickings:
            raise UserError(_(
                'The manufacturing order %s has no completed material issue to '
                'return from.',
            ) % production.display_name)
        returned = self._sn_component_quantities(
            self.env['stock.picking'].search([
                ('sn_production_return', '=', True),
                ('sn_return_production_id', '=', production.id),
                ('state', '=', 'done'),
                ('id', '!=', self.id),
            ]))
        rows = {}
        lines = []
        for document in issue_pickings:
            for line in document.move_line_ids.filtered(
                    lambda line: line.quantity > 0 and line.product_id):
                key = (line.product_id.id, (line.product_uom_id
                                            or line.product_id.uom_id).id)
                quantity = line.quantity
                # Already returned quantities are removed in order, per product
                # and unit of measure, so the remainder never goes negative.
                available = returned.get(key, 0.0)
                taken = min(available, quantity)
                returned[key] = available - taken
                quantity -= taken
                if quantity <= 0:
                    continue
                rows.setdefault(
                    key,
                    {
                        'product_id': line.product_id.id,
                        'product_uom': key[1],
                        'quantity': 0.0,
                    })
                rows[key]['quantity'] += quantity
        for (product_id, uom_id), info in rows.items():
            if info['quantity'] <= 0:
                continue
            location = self.location_id or warehouse.pbm_loc_id \
                or warehouse.lot_stock_id
            destination = self.location_dest_id or warehouse.lot_stock_id
            lines.append({
                'product_id': product_id,
                'product_uom': uom_id,
                'product_uom_qty': info['quantity'],
                'location_id': location.id,
                'location_dest_id': destination.id,
                'company_id': self.company_id.id,
                'picking_id': self.id,
            })
        if not lines:
            raise UserError(_(
                'No component of the manufacturing order %s is left on the '
                'workshop side to return.',
            ) % production.display_name)
        self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel'))._do_unreserve()
        self.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel')).unlink()
        self.env['stock.move'].create(lines)
        if self.state == 'draft':
            self.action_confirm()
        else:
            self.move_ids._action_confirm()
        self.action_assign()
        return True

    def _sn_component_quantities(self, pickings):
        """Completed component quantities keyed by product and unit."""
        quantities = defaultdict(float)
        for line in pickings.move_line_ids.filtered(
                lambda line: line.quantity > 0 and line.product_id):
            uom = line.product_uom_id or line.product_id.uom_id
            quantities[(line.product_id.id, uom.id)] += line.quantity
        return quantities

    def _action_done(self):
        self._sn_check_production_return()
        return super()._action_done()


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    def _sn_return_source_location(self):
        """Workshop location the components of this order come from.

        The destination of the completed pick components transfers of the
        order is the workshop store the components were delivered to; the
        store configured on the workshop of the bill of materials is the
        fallback for an order whose transfer was done before a store was
        linked.
        """
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if warehouse and warehouse.pbm_type_id:
            pickings = self.picking_ids.filtered(
                lambda picking: picking.picking_type_id == warehouse.pbm_type_id
                and picking.state == 'done').sorted('id')
            if pickings and pickings[-1].location_dest_id:
                return pickings[-1].location_dest_id
        workshop = self.bom_id.x_workshop_id
        if workshop and workshop.component_location_id:
            return workshop.component_location_id
        return self.env['stock.location']
