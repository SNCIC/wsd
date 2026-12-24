from odoo import api, fields, models

from .stock_move import LEGACY_MES_KINDS


def _sn_name_key(name):
    """Letters and digits of a name, lowercased, for workshop matching."""
    return ''.join(
        char for char in (name or '').casefold() if char.isalnum())


def _sn_common_run_length(left, right):
    """Length of the longest contiguous run shared by two name keys."""
    if not left or not right:
        return 0
    longest = 0
    previous = [0] * (len(right) + 1)
    for char in left:
        current = [0] * (len(right) + 1)
        for index, other in enumerate(right, 1):
            if char == other:
                current[index] = previous[index - 1] + 1
                if current[index] > longest:
                    longest = current[index]
        previous = current
    return longest


class StockPicking(models.Model):
    """Keep the delivery address editable, and say so when it changes late.

    The address of a transfer (``partner_id``: delivery address on a delivery,
    receive-from on a receipt, contact on an internal transfer) is opened up
    in every state, so an address forgotten before validation can still be
    corrected. A change made on a done or cancelled transfer is posted on the
    chatter: the document no longer matches what was signed, delivered or
    invoiced, and the note keeps that visible.

    The material issue of a manufacturing order is the native pick components
    picking: the components leave the stock for the workshop store before the
    order consumes them, and that transfer is the issue document the shop
    floor signs and lights. The material issue features (the detail report,
    the dot-matrix sheet, the pick-to-light) are attached to it through
    ``_sn_is_material_issue``, which also recognizes the material issue of the
    retired MES requisitions, kept in the history of the databases.
    """

    _inherit = 'stock.picking'

    sn_workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        compute='_compute_sn_workshop_id',
        store=True,
        index=True,
        check_company=True,
    )

    @api.depends(
        'origin',
        'company_id',
        'move_ids.production_id',
        'move_ids.raw_material_production_id',
        'move_ids.created_production_id',
        'move_ids.mes_supply_production_id',
        'move_ids.production_group_id',
        'move_ids.production_id.bom_id.x_workshop_id',
        'move_ids.raw_material_production_id.bom_id.x_workshop_id',
        'move_ids.created_production_id.bom_id.x_workshop_id',
        'move_ids.mes_supply_production_id.bom_id.x_workshop_id',
        'move_ids.production_group_id.production_ids.bom_id.x_workshop_id',
        'move_ids.production_id.picking_type_id.name',
        'move_ids.raw_material_production_id.picking_type_id.name',
        'move_ids.created_production_id.picking_type_id.name',
        'move_ids.mes_supply_production_id.picking_type_id.name',
        'move_ids.production_group_id.production_ids.picking_type_id.name',
        'move_ids.move_orig_ids.production_id.bom_id.x_workshop_id',
        'move_ids.move_orig_ids.raw_material_production_id.bom_id.x_workshop_id',
        'move_ids.move_orig_ids.created_production_id.bom_id.x_workshop_id',
        'sn_return_production_id',
        'sn_return_production_id.bom_id.x_workshop_id',
        'sn_return_production_id.picking_type_id.name',
    )
    def _compute_sn_workshop_id(self):
        """Workshop of the manufacturing orders behind the transfers.

        A finished goods receipt is linked to its order by the finished move
        its push move comes from (``move_orig_ids``); a pick components
        picking is linked by the supply move of its components
        (``mes_supply_production_id``) or, on the historical documents, by the
        production group of its moves. The order names listed in the origin
        are the last fallback. The workshop is the one of the order's bill of
        materials, with the workshop name of the product as fallback for an
        order without a bill.
        """
        productions = self._sn_linked_productions()
        empty = self.env['mrp.production']
        for picking in self:
            workshops = self._sn_workshop_for_productions(
                productions.get(picking.id, empty), picking.company_id)
            picking.sn_workshop_id = workshops.sorted('id')[:1]

    def _sn_linked_productions(self):
        """Map picking id to the manufacturing orders linked to its moves.

        The native production links are read first, then the supply order of
        the pick components moves and, when the picking carries none, the
        orders of its production group. The order names of the origin are
        only resolved for pickings still without an order: the partial split
        leaves temporary order names on the moves it creates, so the origin
        cannot be relied on when a real link exists.
        """
        empty = self.env['mrp.production']
        result = {picking.id: empty for picking in self}
        if not self:
            return result
        production_ids = {picking.id: set() for picking in self}
        group_ids = {picking.id: set() for picking in self}
        # In a form the pickings are new records (NewId) while their moves
        # point to the saved picking: key the moves by the saved id.
        picking_keys = {}
        for picking in self:
            saved_id = picking._origin.id or picking.id
            if isinstance(saved_id, int):
                picking_keys[saved_id] = picking.id
        moves = self.env['stock.move'].sudo().search([
            ('picking_id', 'in', list(picking_keys)),
        ]) if picking_keys else self.env['stock.move']
        production_fields = (
            'production_id',
            'raw_material_production_id',
            'created_production_id',
        )
        for move in moves:
            picking_key = picking_keys.get(move.picking_id.id)
            if picking_key is None:
                continue
            linked = production_ids[picking_key]
            for source in (move, move.move_orig_ids):
                for field_name in production_fields:
                    linked.update(source.mapped(field_name).ids)
            if move.mes_supply_production_id:
                linked.add(move.mes_supply_production_id.id)
            if move.production_group_id:
                group_ids[picking_key].add(
                    move.production_group_id.id)
        for picking in self:
            if picking.sn_return_production_id:
                production_ids[picking.id].add(
                    picking.sn_return_production_id.id)
        group_productions = {}
        if any(group_ids.values()):
            all_groups = set()
            for picking_groups in group_ids.values():
                all_groups.update(picking_groups)
            for order in empty.sudo().search([
                ('production_group_id', 'in', sorted(all_groups)),
            ]):
                group_productions.setdefault(
                    order.production_group_id.id, set()).add(order.id)
        for picking in self:
            if production_ids[picking.id]:
                continue
            for group_id in group_ids[picking.id]:
                production_ids[picking.id].update(
                    group_productions.get(group_id, ()))
        origin_names = {}
        names = set()
        for picking in self:
            if production_ids[picking.id]:
                continue
            picking_names = [
                name.strip()
                for name in (picking.origin or '').replace(';', ',').split(',')
                if name.strip()
            ]
            origin_names[picking.id] = picking_names
            names.update(picking_names)
        orders_by_name = {}
        if names:
            orders = empty.sudo().search([('name', 'in', sorted(names))])
            orders_by_name = {order.name: order.id for order in orders}
        for picking in self:
            production_ids[picking.id].update(
                order_id
                for order_id in (
                    orders_by_name.get(name)
                    for name in origin_names.get(picking.id, ()))
                if order_id)
        for picking in self:
            ids = production_ids.get(picking.id)
            if ids:
                result[picking.id] = empty.sudo().browse(sorted(ids))
        return result

    def _sn_workshop_for_productions(self, productions, company):
        """Workshops of the orders, from bill, product and operation type."""
        if not productions:
            return self.env['sn.mrp.workshop']
        workshops = productions.sudo().bom_id.x_workshop_id
        workshops = workshops.filtered(
            lambda workshop: workshop and (
                not company
                or not workshop.company_id
                or workshop.company_id == company))
        if workshops:
            return workshops
        templates = productions.sudo().product_id.product_tmpl_id
        if 'kingdee_workshop_name' in templates._fields:
            names = {
                name.strip()
                for name in templates.mapped('kingdee_workshop_name')
                if name and name.strip()
            }
            if names:
                domain = [('name', 'in', sorted(names))]
                if company:
                    domain += [
                        '|', ('company_id', '=', company.id),
                        ('company_id', '=', False),
                    ]
                workshops = self.env['sn.mrp.workshop'].sudo().search(domain)
                if workshops:
                    return workshops
        picking_types = (
            productions.sudo().picking_type_id
            or productions.sudo().bom_id.picking_type_id)
        return self._sn_workshop_for_operation_types(picking_types, company)

    def _sn_workshop_for_operation_types(self, picking_types, company):
        """Workshop named by the operation types of the orders.

        A bill created without its workshop still carries the operation type
        of its workshop, and the order runs on it: the operation type name
        is the workshop name, sometimes shortened. Match the company
        workshops whose name holds the whole operation type name, or a run
        of at least three characters with it, and keep the match only when
        it is unique. A generic type (e.g. Manufacturing) matches no
        workshop and leaves the workshop empty.
        """
        if not picking_types:
            return self.env['sn.mrp.workshop']
        domain = [('company_id', '=', company.id)] if company else []
        workshops = self.env['sn.mrp.workshop'].sudo().search(domain)
        if not workshops:
            return workshops
        lang = company.partner_id.lang if company else False
        result = self.env['sn.mrp.workshop']
        for picking_type in picking_types.sudo():
            if (company and picking_type.company_id
                    and picking_type.company_id != company):
                continue
            type_name = (
                picking_type.with_context(lang=lang).name
                if lang else picking_type.name)
            type_key = _sn_name_key(type_name)
            if len(type_key) < 2:
                continue
            matches = self.env['sn.mrp.workshop']
            for workshop in workshops:
                workshop_key = _sn_name_key(workshop.name)
                if not workshop_key:
                    continue
                if (type_key in workshop_key
                        or _sn_common_run_length(type_key, workshop_key) >= 3):
                    matches |= workshop
            if len(matches) == 1:
                result |= matches
        return result

    def _get_unstored_return_picking_type(self):
        """Return operation used to send received goods back to the vendor.

        With a multi-step reception the goods go through the receipt, the
        quality control and the storage transfers. All three are returned
        through the dedicated vendor return operation: its lot options are
        disabled, so the goods not stored yet leave without a batch, while the
        goods already stored keep their batch, brought on the move line by the
        reservation, and the stock is decreased on that batch. A one-step
        reception creates the lots itself, so its return keeps the standard
        delivery operation.
        """
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if not warehouse or warehouse.reception_steps == 'one_step':
            return self.env['stock.picking.type']
        reception_types = (
            warehouse.in_type_id | warehouse.qc_type_id
            | warehouse.store_type_id)
        if self.picking_type_id not in reception_types:
            return self.env['stock.picking.type']
        return warehouse._ensure_unstored_return_type()

    def _get_vendor_return_location(self):
        """Vendor location the returned goods are sent back to."""
        self.ensure_one()
        supplier_location = self.partner_id.with_company(
            self.company_id).property_stock_supplier
        if supplier_location and supplier_location.usage == 'supplier':
            return supplier_location
        return self.env.ref('stock.stock_location_suppliers')

    def write(self, vals):
        if 'partner_id' not in vals or self.env.context.get(
                'sn_skip_picking_partner_audit'):
            return super().write(vals)
        late = self.filtered(lambda picking: picking.state in ('done', 'cancel'))
        previous = {picking.id: picking.partner_id.display_name for picking in late}
        result = super().write(vals)
        for picking in late:
            new_name = picking.partner_id.display_name or self.env._('None')
            if previous[picking.id] != new_name:
                picking.message_post(body=self.env._(
                    'Contact changed after validation by %(user)s: '
                    '%(old)s -> %(new)s',
                    user=self.env.user.display_name,
                    old=previous[picking.id] or self.env._('None'),
                    new=new_name,
                ))
        return result

    sn_other_operation = fields.Selection(
        selection=[
            ('other_in', 'Other Receipt'),
            ('other_out', 'Other Delivery'),
        ],
        string='Other Operation',
        compute='_compute_sn_other_operation',
        store=True,
        index=True,
        help='Other receipt or other delivery the transfer was created from, '
             'empty on the purchase receipts and the sales deliveries.',
    )

    @api.depends('picking_type_id', 'sn_reversal_source_id')
    def _compute_sn_other_operation(self):
        for picking in self:
            picking_type = picking.picking_type_id
            warehouse = picking_type.warehouse_id
            if picking.sn_reversal_source_id:
                picking.sn_other_operation = False
            elif warehouse and picking_type == warehouse.other_in_type_id:
                picking.sn_other_operation = 'other_in'
            elif warehouse and picking_type == warehouse.other_out_type_id:
                picking.sn_other_operation = 'other_out'
            else:
                picking.sn_other_operation = False

    sn_consignment_in = fields.Boolean(
        string='Consignment Receipt',
        compute='_compute_sn_consignment_in',
        store=True,
        index=True,
        help='The transfer is a consignment receipt: goods provided by the '
             'customer, entering the stock without a purchase order and going '
             'through the quality control and storage operations of the '
             'reception.',
    )

    @api.depends('picking_type_id')
    def _compute_sn_consignment_in(self):
        for picking in self:
            warehouse = picking.picking_type_id.warehouse_id
            picking.sn_consignment_in = bool(
                warehouse
                and picking.picking_type_id == warehouse.sn_consignment_in_type_id)

    sn_inventory_operation = fields.Selection(
        selection=[
            ('loss', 'Inventory Loss'),
            ('gain', 'Inventory Gain'),
        ],
        string='Inventory Operation',
        index=True,
        help='Inventory loss or inventory gain the transfer of the former '
             'inventory operation menus was created from. The difference of a '
             'physical inventory is booked on the stock moves directly, so '
             'only the transfers kept from the former feature carry it.',
    )

    @api.model
    def default_get(self, fields_list):
        """Default the operation of the operation menus.

        The menus cannot know the operation type of the warehouse in their
        action, so they pass the kind in the context and the default type,
        source and destination locations are read from it. The consignment
        receipt menu also creates its operation type on first use: a warehouse
        installed before the feature has none, and creating it at run time
        keeps the module upgrade safe (the barcode module adds required columns
        to the operation types and loads after this one). The inventory losses
        and gains no longer have operation types: the difference of a physical
        inventory is booked on the stock moves of the stock module.
        """
        res = super().default_get(fields_list)
        if self.env.context.get('default_picking_type_id'):
            return res
        other_operation = self.env.context.get('sn_other_operation_default')
        consignment = self.env.context.get('sn_consignment_in_default')
        production_return = self.env.context.get('sn_production_return_default')
        if not other_operation and not consignment and not production_return:
            return res
        warehouse = self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1)
        if not warehouse:
            return res
        if consignment:
            picking_type = warehouse._ensure_consignment_in_type()
        elif production_return:
            picking_type = warehouse._ensure_production_return_type()
        elif other_operation == 'other_in':
            picking_type = warehouse.other_in_type_id
        else:
            picking_type = warehouse.other_out_type_id
        if not picking_type:
            return res
        res['picking_type_id'] = picking_type.id
        if 'location_id' in fields_list:
            res['location_id'] = picking_type.default_location_src_id.id
        if 'location_dest_id' in fields_list:
            res['location_dest_id'] = picking_type.default_location_dest_id.id
        return res

    def _pre_action_done_hook(self):
        """Refuse a held batch or material before the transfer is validated.

        The move line checks the same condition when the stock is booked; this
        hook runs earlier and names the document, which is the message the
        warehouse user sees.
        """
        result = super()._pre_action_done_hook()
        if result is not True:
            return result
        self.move_line_ids._sn_check_quality_hold()
        return True

    def _sn_is_material_issue(self):
        """Whether the transfer issues material to a manufacturing order.

        The issue document of the current flow is the pick components picking
        of the warehouse: the manufacturing order pulls its components from
        the stock into the workshop store, and this transfer is the paper the
        keeper signs. The material issue, the return and the over-pick of the
        retired MES requisitions were transfers of their own operation types;
        those types are no longer linked to the warehouse, so they are
        recognized on their sequence code (see ``LEGACY_MES_KINDS``).
        """
        self.ensure_one()
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id
        if warehouse and picking_type == warehouse.pbm_type_id:
            return True
        return LEGACY_MES_KINDS.get(
            picking_type.sequence_code) == 'mes_issue'

    def _sn_is_mes_requisition(self):
        """Whether the transfer is a requisition of a manufacturing order.

        Covers the material issue document (``_sn_is_material_issue``) and the
        return and over-pick of the retired MES requisitions, which share the
        same operation type as the issue of their flow: the three of them move
        electronic reels as whole reels.
        """
        self.ensure_one()
        picking_type = self.picking_type_id
        if self._sn_is_material_issue():
            return True
        return picking_type.sequence_code in LEGACY_MES_KINDS
