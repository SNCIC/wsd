from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Kinds of operation a stock move belongs to, in the order the detail reports
# list them. The kind is read on the operation type of the transfer: the
# operation types are created with the warehouse and have no xmlid, so a
# report cannot filter on a fixed record. The code of the operation type
# cannot tell them apart either: the other receipts, the vendor return and
# the receipt share the incoming code, the other deliveries and the delivery
# share the outgoing code, and the quality control, the storage and the
# finished goods receipt share the internal one. The inventory losses and
# gains have no operation type any more: the difference of a physical
# inventory is booked on the stock moves of the stock module, whose side
# carrying the inventory usage location gives the direction.
SN_OPERATION_KINDS = [
    ('receipt', 'Receipt'),
    ('consignment_in', 'Consignment Receipt'),
    ('qc', 'Quality Control'),
    ('storage', 'Storage'),
    ('other_in', 'Other Receipt'),
    ('other_out', 'Other Delivery'),
    ('inventory_loss', 'Inventory Loss'),
    ('inventory_gain', 'Inventory Gain'),
    ('vendor_return', 'Return to Vendor'),
    ('pick', 'Pick'),
    ('pack', 'Pack'),
    ('delivery', 'Delivery'),
    ('outsourcing_issue', 'Outsourcing Issue'),
    ('internal', 'Internal Transfer'),
    ('manufacture', 'Manufacturing'),
    ('pbm', 'Picking Before Manufacturing'),
    ('sam', 'Stock After Manufacturing'),
    ('mes_issue', 'Material Issue'),
    ('mes_return', 'Material Return'),
    ('mes_over_pick', 'Material Over-pick'),
    ('mes_fg_receipt', 'Finished Goods Receipt'),
]

# Operation kinds of the retired MES requisitions. The production databases
# still carry the operation types they were booked with (the material issue,
# the return, the over-pick and the completion receipt), but the transfers are
# no longer linked to the warehouse: the issue and the return were replaced by
# the native pick components picking, the completion receipt by the native
# store-after-manufacturing picking, and the warehouse link was what used to
# read the kind. Their sequence code is the only marker left, and no other
# operation type uses it.
LEGACY_MES_KINDS = {
    'sn.wsd.mes.picking.issue': 'mes_issue',
    'sn.wsd.mes.picking.return': 'mes_return',
    'sn.wsd.mes.picking.over': 'mes_over_pick',
    'sn.wsd.mes.picking.receipt': 'mes_fg_receipt',
}

# Documents of one print job: the print bridge hands the buffer of a job to the
# spooler as a whole, the same limit as the print controllers of sn_wsd_prn.
SN_PRINT_MAX_DOCUMENTS = 50


class StockMove(models.Model):
    """Columns of the operation detail reports.

    Every operation type of a warehouse has its own detail report. A purchase
    reception goes through up to three operations whose types the warehouse
    reception steps create: the receipt itself, the quality control and the
    storage transfer. The other receipts and deliveries, the vendor returns,
    the pick, pack and delivery steps, the internal transfers, the
    manufacturing operations and the finished goods receipts each have their
    own type too. The reports list one line per move of those operations; the
    document information the lines repeat is carried by related fields so that
    the list can print it once per document (see the merged cells list of
    ``sn_wsd_list``).
    """

    _inherit = 'stock.move'

    sn_reception_step = fields.Selection(
        selection=[
            ('receipt', 'Receipt'),
            ('qc', 'Quality Control'),
            ('storage', 'Storage'),
        ],
        string='Reception Step',
        compute='_compute_sn_reception_step',
        store=True,
        index=True,
        help='Step of the reception this operation belongs to, following the '
             'operation types of the warehouse reception. With a one-step '
             'reception the receipt is also the storage operation, so it '
             'shows up in both reports.',
    )
    sn_operation_kind = fields.Selection(
        selection=SN_OPERATION_KINDS,
        string='Operation Kind',
        compute='_compute_sn_operation_kind',
        store=True,
        index=True,
        help='Kind of operation this move belongs to, read on the operation '
             'type of its transfer. It drives the operation detail reports '
             'and tells the operations sharing an incoming, outgoing or '
             'internal code apart.',
    )
    sn_warehouse_id = fields.Many2one(
        'stock.warehouse',
        related='picking_type_id.warehouse_id',
        string='Operation Warehouse',
        readonly=True,
        store=True,
        help='Warehouse of the operation type of the move. The warehouse '
             'field of the move is the one the procurement routes read, not '
             'the one the operation belongs to.',
    )
    sn_picking_date = fields.Datetime(
        related='picking_id.scheduled_date',
        string='Scheduled Date',
        readonly=True,
        store=True,
    )
    sn_validation_date = fields.Datetime(
        related='picking_id.date_done',
        string='Validation Date',
        readonly=True,
        store=True,
        help='Date the operation of the document was validated. Empty while '
             'the document is still open.',
    )
    sn_picking_partner_id = fields.Many2one(
        related='picking_id.partner_id',
        string='Vendor',
        readonly=True,
        store=True,
    )
    sn_picking_origin = fields.Char(
        related='picking_id.origin',
        string='Transfer Source',
        readonly=True,
        store=True,
    )
    sn_picking_state = fields.Selection(
        related='picking_id.state',
        string='Transfer Status',
        readonly=True,
        store=True,
    )
    sn_picking_user_id = fields.Many2one(
        related='picking_id.user_id',
        string='Responsible',
        readonly=True,
        store=True,
    )
    sn_picking_print_count = fields.Integer(
        related='picking_id.sn_prn_print_count',
        string='Print Count',
        readonly=True,
        help='Number of times the document of the line has been printed. The '
             'counter belongs to the document, so the reports print it once '
             'per document.',
    )
    sn_lot_names = fields.Char(
        string='Batches',
        compute='_compute_sn_batch_names',
        help='Batches the operation lines of this move carry.',
    )
    sn_supplier_batch_no = fields.Char(
        string='Supplier Batch',
        compute='_compute_sn_batch_names',
        help='Supplier batches read on the operation lines of this move.',
    )
    sn_issue_type_id = fields.Many2one(
        related='picking_id.sn_issue_type_id',
        string='Issue Type',
        readonly=True,
        store=True,
    )
    sn_receive_type_id = fields.Many2one(
        related='picking_id.sn_receive_type_id',
        string='Receipt Type',
        readonly=True,
        store=True,
    )
    sn_issue_department_id = fields.Many2one(
        related='picking_id.sn_issue_department_id',
        string='Issuing Department',
        readonly=True,
        store=True,
    )
    sn_issue_employee_id = fields.Many2one(
        related='picking_id.sn_issue_employee_id',
        string='Issuing Employee',
        readonly=True,
        store=True,
    )
    sn_receive_department_id = fields.Many2one(
        related='picking_id.sn_receive_department_id',
        string='Receiving Department',
        readonly=True,
        store=True,
    )
    sn_receive_employee_id = fields.Many2one(
        related='picking_id.sn_receive_employee_id',
        string='Receiving Employee',
        readonly=True,
        store=True,
    )
    sn_production_id = fields.Many2one(
        'mrp.production',
        string='Production Order',
        compute='_compute_sn_production_id',
        store=True,
        index=True,
    )
    sn_production_name = fields.Char(
        related='sn_production_id.name',
        string='Manufacturing Order Name',
        store=True,
        index=True,
        help='Name of the manufacturing order the move belongs to, used to '
             'order the manufacturing detail report by manufacturing order '
             'number.',
    )
    sn_workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        related='picking_id.sn_workshop_id',
        readonly=True,
    )
    sn_inventory_session = fields.Char(
        string='Inventory Session',
        compute='_compute_sn_inventory_session',
        help='Document the line is merged on in the inventory detail reports: '
             'the transfer of a former inventory loss or gain, or one '
             'application of the physical inventory, named and dated the same '
             'for every line it booked.',
    )
    sn_inventory_user_id = fields.Many2one(
        'res.users',
        string='Counted By',
        compute='_compute_sn_inventory_user_id',
        help='User who counted the stock: the responsible of the transfer of a '
             'former inventory loss or gain, the user who applied the '
             'physical inventory otherwise.',
    )
    sn_inventory_stock_location_id = fields.Many2one(
        'stock.location',
        string='Stock Location',
        compute='_compute_sn_inventory_stock_location_id',
        help='Internal location whose stock the difference of the inventory '
             'loss or gain was booked on.',
    )
    sn_putaway_location_id = fields.Many2one(
        'stock.location',
        string='Putaway Location',
        compute='_compute_sn_putaway_location_id',
        help='Storage location the putaway rules of the product send it to '
             'when it arrives in the destination location of the move. The '
             'goods are actually placed there when the operation is '
             'validated, on the lines split per batch.',
    )
    sn_issue_putaway_location_id = fields.Many2one(
        'stock.location',
        string='Putaway Location',
        compute='_compute_sn_issue_putaway_location_id',
        help='Storage location the putaway rules of the product designate in '
             'the stock area of the warehouse the material is issued from: '
             'the rack the balance report shows for the material.',
    )

    @api.depends('picking_id', 'reference', 'date')
    def _compute_sn_inventory_session(self):
        for move in self:
            if move.picking_id:
                move.sn_inventory_session = 'picking-%s' % move.picking_id.id
            elif move.date:
                move.sn_inventory_session = '%s/%s' % (
                    move.reference or '',
                    fields.Datetime.to_string(move.date),
                )
            else:
                move.sn_inventory_session = move.reference or False

    @api.depends('picking_id.user_id', 'create_uid')
    def _compute_sn_inventory_user_id(self):
        for move in self:
            move.sn_inventory_user_id = (
                move.picking_id.user_id or move.create_uid)

    @api.depends('sn_operation_kind', 'location_id', 'location_dest_id')
    def _compute_sn_inventory_stock_location_id(self):
        for move in self:
            if move.sn_operation_kind == 'inventory_gain':
                move.sn_inventory_stock_location_id = move.location_dest_id
            elif move.sn_operation_kind == 'inventory_loss':
                move.sn_inventory_stock_location_id = move.location_id
            else:
                move.sn_inventory_stock_location_id = False

    @api.depends('product_id', 'location_dest_id')
    def _compute_sn_putaway_location_id(self):
        """Storage location the putaway rules of each product designate.

        The core putaway reads its rules on the destination location of the
        move, which is the stock area of the warehouse for a reception, and
        applies them on the move lines when they are assigned: the move keeps
        the stock area and the lines get the rack. The report shows the rack
        the rules of the product designate, not the lines, so that a move
        split per batch still shows one location.
        """
        rules = self.env['stock.putaway.rule']
        for arrival, moves in self.grouped('location_dest_id').items():
            targets = rules._sn_get_putaway_targets(moves.product_id, arrival)
            for move in moves:
                move.sn_putaway_location_id = targets.get(move.product_id.id)

    @api.depends('product_id', 'picking_type_id.warehouse_id',
                 'location_id.warehouse_id', 'location_dest_id.warehouse_id')
    def _compute_sn_issue_putaway_location_id(self):
        """Rack the putaway rules of the product designate for an issue.

        A material issue leaves the stock: the arrival location of the move is
        the production one, where no putaway rule applies, so the rack is read
        from the stock area of the warehouse the material leaves from, the
        same one the balance report uses for the storage location.
        """
        rules = self.env['stock.putaway.rule']
        self.sn_issue_putaway_location_id = False
        warehouses = (self.picking_type_id.warehouse_id
                      | self.location_id.warehouse_id
                      | self.location_dest_id.warehouse_id)
        for warehouse in warehouses:
            moves = self.filtered(
                lambda move, warehouse=warehouse:
                    move._sn_issue_warehouse() == warehouse)
            if not moves:
                continue
            targets = rules._sn_get_putaway_targets(
                moves.product_id, warehouse.lot_stock_id)
            for move in moves:
                move.sn_issue_putaway_location_id = targets.get(
                    move.product_id.id)

    def _sn_issue_warehouse(self):
        """Warehouse of the operation the move belongs to, if any."""
        self.ensure_one()
        return (self.picking_type_id.warehouse_id
                or self.location_id.warehouse_id
                or self.location_dest_id.warehouse_id)

    @api.depends('picking_type_id', 'picking_type_id.warehouse_id.reception_steps')
    def _compute_sn_reception_step(self):
        for move in self:
            move.sn_reception_step = move._get_sn_reception_step()

    def _get_sn_reception_step(self):
        """Reception step the move belongs to.

        The quality control and storage operation types only exist once the
        warehouse reception is set to three or two steps, so their activity is
        what tells the steps apart. The quality control step has no operation
        on a one- or two-step reception, and the receipt of a one-step
        reception already reaches the stock: the receipt report lists it and
        the storage report adds it through the one-step fallback of its
        action.

        Only the operation types of the reception are recognized: the other
        receipts (goods entering the stock without a purchase order) are also
        incoming transfers, but they are not part of a purchase reception and
        stay out of the three reports.
        """
        self.ensure_one()
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id
        if not warehouse:
            return False
        qc_type = warehouse.qc_type_id
        if qc_type and qc_type.active and picking_type == qc_type:
            return 'qc'
        store_type = warehouse.store_type_id
        if store_type and store_type.active and picking_type == store_type:
            return 'storage'
        if picking_type == warehouse.in_type_id:
            return 'receipt'
        return False

    @api.depends(
        'picking_type_id',
        'picking_type_id.warehouse_id',
        'picking_type_id.warehouse_id.in_type_id',
        'picking_type_id.warehouse_id.qc_type_id',
        'picking_type_id.warehouse_id.store_type_id',
        'picking_type_id.warehouse_id.pick_type_id',
        'picking_type_id.warehouse_id.pack_type_id',
        'picking_type_id.warehouse_id.out_type_id',
        'picking_type_id.warehouse_id.int_type_id',
        'picking_type_id.warehouse_id.other_in_type_id',
        'picking_type_id.warehouse_id.other_out_type_id',
        'picking_type_id.warehouse_id.sn_consignment_in_type_id',
        'picking_type_id.warehouse_id.sn_outsourcing_issue_type_id',
        'picking_type_id.warehouse_id.sn_unstored_return_type_id',
        'picking_type_id.warehouse_id.sn_production_return_type_id',
        'picking_type_id.warehouse_id.manu_type_id',
        'picking_type_id.warehouse_id.pbm_type_id',
        'picking_type_id.warehouse_id.sam_type_id',
        'picking_type_id.sequence_code',
        'is_inventory',
        'location_id.usage',
        'location_dest_id.usage',
        'picking_id.sn_inventory_operation',
        'production_id',
        'raw_material_production_id',
    )
    def _compute_sn_operation_kind(self):
        for move in self:
            move.sn_operation_kind = move._get_sn_operation_kind()

    def _get_sn_operation_kind(self):
        """Kind of operation the move belongs to.

        A physical inventory has no transfer: the stock module books the
        difference of a counting on a move of its own, entering the stock
        (gain) or leaving it (loss), and the side carrying the ``inventory``
        usage location tells the two apart. The inventory losses and gains of
        the former feature were transfers of their own operation types; their
        types are archived and no longer linked to the warehouse, so their
        documents keep the kind they were booked with, read on the marker the
        transfer carries.

        For the other moves, the kind is read by comparing the operation type
        of the transfer with the operation types of its warehouse, never on the
        code or the name of the type: several types share the incoming,
        outgoing and internal codes (other receipts, vendor returns, quality
        control, storage and the MES operations), so a code cannot tell them
        apart.

        A manufacturing move has no transfer either: it is read on the
        production order it consumes for or produces. The activity of the
        operation type is not checked here, so the archived types still report
        their history; the reception step of the three reception reports keeps
        its own activity rule to preserve their behaviour.

        The material issue, the return and the over-pick of the retired MES
        requisitions keep their kind as well: their operation types are no
        longer linked to the warehouse, so they are read on the sequence code
        of the type (see ``LEGACY_MES_KINDS``). The issue of the current flow
        is the native pick components picking, whose kind stays ``pbm``.
        """
        self.ensure_one()
        if self.is_inventory:
            return self._get_sn_inventory_kind()
        if self.production_id or self.raw_material_production_id:
            return 'manufacture'
        inventory_operation = self.picking_id.sn_inventory_operation
        if inventory_operation == 'loss':
            return 'inventory_loss'
        if inventory_operation == 'gain':
            return 'inventory_gain'
        picking_type = self.picking_type_id
        warehouse = picking_type.warehouse_id
        legacy_kind = LEGACY_MES_KINDS.get(picking_type.sequence_code)
        if legacy_kind:
            return legacy_kind
        if not warehouse:
            return False
        operation_types = (
            (warehouse.in_type_id, 'receipt'),
            (warehouse.sn_consignment_in_type_id, 'consignment_in'),
            (warehouse.qc_type_id, 'qc'),
            (warehouse.store_type_id, 'storage'),
            (warehouse.other_in_type_id, 'other_in'),
            (warehouse.other_out_type_id, 'other_out'),
            (warehouse.sn_unstored_return_type_id, 'vendor_return'),
            (warehouse.sn_production_return_type_id, 'mes_return'),
            (warehouse.pick_type_id, 'pick'),
            (warehouse.pack_type_id, 'pack'),
            (warehouse.out_type_id, 'delivery'),
            (warehouse.sn_outsourcing_issue_type_id, 'outsourcing_issue'),
            (warehouse.int_type_id, 'internal'),
            (warehouse.manu_type_id, 'manufacture'),
            (warehouse.pbm_type_id, 'pbm'),
            (warehouse.sam_type_id, 'sam'),
        )
        for operation_type, kind in operation_types:
            if operation_type and picking_type == operation_type:
                return kind
        return False

    def _sn_is_returnable_other_operation_move(self):
        """Whether the move ends on an other operation virtual location.

        The other deliveries leave the stock for the virtual location of their
        type, whose ``inventory`` usage makes the stock return wizard skip
        them along with the inventory adjustments and the scraps. Those moves
        stay returnable: their destination is one of the virtual locations of
        the other operation types and they are neither inventory adjustments
        nor scraps.
        """
        self.ensure_one()
        return (
            not self.is_inventory
            and not self.scrap_id
            and self.location_dest_usage == 'inventory'
            and self.location_dest_id._sn_is_other_operation_location()
        )

    def _get_sn_inventory_kind(self):
        """Inventory loss or gain the official physical inventory booked.

        The stock module applies a counting through the inventory location of
        the product: the goods enter the stock from there on a gain and leave
        the stock to there on a loss.
        """
        self.ensure_one()
        if not self.is_inventory:
            return False
        if (self.location_id.usage == 'inventory'
                and self.location_dest_id.usage == 'internal'):
            return 'inventory_gain'
        if (self.location_id.usage == 'internal'
                and self.location_dest_id.usage == 'inventory'):
            return 'inventory_loss'
        return False

    def sn_action_open_document(self):
        """Open the document behind a line of the operation detail reports.

        The operation detail reports list the moves of the operations, one line
        per move, and print the document information once per document:
        clicking a line opens the document of the operation instead of the
        move, which carries no information of its own.

        A manufacturing move has no transfer: it belongs to its production
        order, which is the document its report lists. Every other move opens
        its transfer, the former inventory operations included, and falls back
        on the stock module on the stock move itself when the operation was
        booked without one (see ``action_open_reference``).
        """
        self.ensure_one()
        production = self.sn_production_id
        if (self.sn_operation_kind == 'manufacture'
                and production
                and production.has_access('read')):
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'mrp.production',
                'res_id': production.id,
                'view_mode': 'form',
            }
        return self.action_open_reference()

    def _sn_get_mes_issue_prn_pickings(self):
        """Documents printed from a selection of material issue lines.

        The detail reports list the lines of the documents, so a selection
        carries several lines of the same transfer: the sheet is printed once
        per document, and the print count of each document advances by one. A
        cancelled document is left out, as on its form, where the print
        buttons are hidden.
        """
        pickings = self.mapped('picking_id').filtered(
            lambda picking: picking.sn_prn_mes_issue
            and picking.state != 'cancel')
        if not pickings:
            raise UserError(_(
                'Select the lines of at least one material issue document.'))
        if len(pickings) > SN_PRINT_MAX_DOCUMENTS:
            raise UserError(_(
                'One print job takes at most %(limit)s documents: the '
                'selection holds %(count)s. Split the selection.',
                limit=SN_PRINT_MAX_DOCUMENTS, count=len(pickings)))
        return pickings

    def sn_action_print_mes_issue_prn(self):
        """Download the material issue sheets of the selected documents."""
        pickings = self._sn_get_mes_issue_prn_pickings()
        return pickings.action_print_mes_issue_prn()

    def sn_action_print_mes_issue_detail_prn(self):
        """Download the detailed material issue sheets of the documents."""
        pickings = self._sn_get_mes_issue_prn_pickings()
        return pickings.action_print_mes_issue_detail_prn()

    @api.depends('production_id', 'raw_material_production_id',
                 'created_production_id', 'picking_id.origin',
                 'picking_id.sn_return_production_id')
    def _compute_sn_production_id(self):
        """Manufacturing order the move belongs to.

        The native manufacturing links the move it consumes for or produces.
        The pick components picking does not: its moves are the pull of the
        workshop store, they name the order they feed as the origin of their
        transfer. They are resolved here so the issue reports group by order;
        the lookup is batched per origin, and an origin naming no order (a
        purchase order of a receipt, a delivery of a sale) costs one query.
        """
        unresolved = self.browse()
        for move in self:
            production = (
                move.picking_id.sn_return_production_id
                or move.production_id
                or move.raw_material_production_id
                or move.created_production_id)
            move.sn_production_id = production
            if not production and move.picking_id.origin:
                unresolved |= move
        if not unresolved:
            return
        names = set()
        for move in unresolved:
            names.update(move._sn_origin_order_names())
        if not names:
            return
        orders = self.env['mrp.production'].sudo().search(
            [('name', 'in', list(names))])
        by_name = {order.name: order for order in orders}
        for move in unresolved:
            for name in move._sn_origin_order_names():
                order = by_name.get(name)
                if order:
                    move.sn_production_id = order
                    break

    def _sn_origin_order_names(self):
        """Order names carried by the origin of the transfer.

        A transfer covering several orders names them one after the other
        (``MO/1,MO/2``); a backorder carries the names it was split from.
        """
        self.ensure_one()
        origin = self.picking_id.origin or ''
        return [
            name.strip() for name in origin.replace(';', ',').split(',')
            if name.strip()
        ]

    @api.depends(
        'move_line_ids.lot_id',
        'move_line_ids.lot_name',
        'move_line_ids.supplier_batch_no',
    )
    def _compute_sn_batch_names(self):
        lots = defaultdict(set)
        supplier_batches = defaultdict(set)
        if self.ids:
            lines = self.env['stock.move.line'].search([('move_id', 'in', self.ids)])
            for line in lines:
                lot_name = line.lot_id.name or line.lot_name
                if lot_name:
                    lots[line.move_id.id].add(lot_name)
                if line.supplier_batch_no:
                    supplier_batches[line.move_id.id].add(line.supplier_batch_no)
        for move in self:
            move.sn_lot_names = ', '.join(sorted(lots.get(move.id, ()))) or False
            move.sn_supplier_batch_no = (
                ', '.join(sorted(supplier_batches.get(move.id, ()))) or False
            )

    @api.depends(
        'product_id', 'has_tracking', 'move_line_ids', 'state',
        'picking_id.picking_type_id', 'picking_id.sn_other_operation',
        'picking_id.return_id',
    )
    def _compute_show_details_visible(self):
        """Show the detail button of the other operations as soon as confirmed.

        The standard computation shows it with the multi-location, package or
        owner groups, or on a tracked product, because a regular transfer fills
        its operation lines when it reserves. An other delivery never reserves
        (its destination is a virtual location) and an other receipt only does
        when its source is a virtual one: without the groups the button would
        be missing while its dialog is the only way to enter the batch, the
        package or the location of the goods.
        """
        super()._compute_show_details_visible()
        for move in self:
            picking = move.picking_id
            if (move.product_id and move.state != 'draft' and picking
                    and (picking._sn_get_other_operation_kind()
                         or picking.sn_other_operation)):
                move.show_details_visible = True

    def _action_assign(self, force_qty=False):
        """Refuse to reserve a record under quality hold for a consuming flow.

        The reservation is what picks the batch on the operation line, so the
        check belongs here as well: without it a delivery or a production
        transfer would reserve a sealed batch and only fail when validated.
        """
        result = super()._action_assign(force_qty=force_qty)
        self._sn_check_quality_hold_reserved()
        return result

    def _sn_check_quality_hold_reserved(self):
        for move in self:
            if move.location_id.usage != 'internal':
                continue
            if move.location_dest_id.usage not in ('customer', 'production'):
                continue
            move.move_line_ids.mapped('lot_id')._sn_check_usable()
            move.product_id.product_tmpl_id._sn_check_usable()

    def _sn_print_warehouse_name(self, depth=0):
        """Warehouse a document prints for the destination of this move.

        The move keeps the arrival location while the putaway rules store the
        goods further down: the storage transfer that follows a two or three
        step receipt is read first, then the destinations of the operation
        lines, else the putaway strategy of the arrival location. Goods that
        arrive outside the stock of the warehouse (an input area) take the
        putaway of the warehouse stock. Without a putaway rule, the location
        the material was last received into applies. Each destination prints
        the owning
        warehouse of its location (``stock.location._sn_print_warehouse_name``).
        """
        self.ensure_one()
        # A two or three step receipt stores the goods with the next transfer:
        # its destination is the one that tells the warehouse.
        next_moves = self.move_dest_ids.filtered(
            lambda move: move.state != 'cancel'
            and move.picking_code == 'internal'
            and move.location_id == self.location_dest_id)
        if next_moves and depth < 3:
            names = []
            for move in next_moves:
                for name in move._sn_print_warehouse_name(depth + 1).split('、'):
                    if name and name not in names:
                        names.append(name)
            if names:
                return '、'.join(names)
        locations = self.move_line_ids.location_dest_id
        if not locations and self.location_dest_id:
            locations = self.location_dest_id._get_putaway_strategy(
                self.product_id, quantity=self.product_qty)
        # Goods received in an input or quality area, whose storage transfer
        # does not exist yet, go to the stock of the warehouse: its putaway
        # rules tell where.
        stock = self.location_dest_id.warehouse_id.lot_stock_id
        if stock and locations and not any(
                location.parent_path.startswith(stock.parent_path)
                for location in locations):
            locations = stock._get_putaway_strategy(
                self.product_id, quantity=self.product_qty)
        # No putaway rule stores the material below the stock of the
        # warehouse: the location of its last receipt tells where it is kept.
        if stock and locations and all(location == stock for location in locations):
            last = self._sn_last_received_location(stock)
            if last:
                locations = last
        names = []
        for location in locations or self.location_dest_id:
            name = location._sn_print_warehouse_name()
            if name and name not in names:
                names.append(name)
        return '、'.join(names)

    def _sn_last_received_location(self, stock):
        """Location below ``stock`` the product of this move was last stored
        into by a done receipt or storage transfer, or an empty recordset."""
        self.ensure_one()
        lines = self.env['stock.move.line'].sudo().search([
            ('product_id', '=', self.product_id.id),
            ('state', '=', 'done'),
            ('location_dest_id', 'child_of', stock.id),
            ('location_dest_id', '!=', stock.id),
            ('picking_code', 'in', ('incoming', 'internal')),
        ], order='date desc, id desc', limit=20)
        # Moves inside the stock (a transfer to a line-side store) are not a
        # receipt: the goods have to come from outside it.
        for line in lines:
            if not line.location_id.parent_path.startswith(stock.parent_path):
                return line.location_dest_id
        return self.env['stock.location']
