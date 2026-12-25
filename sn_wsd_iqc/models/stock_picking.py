# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Incoming inspection gate and inspection request of the receipts.

The receipt of a three-step reception is followed by the quality control
transfer; one and two-step receptions gate the receipt itself. An incoming
inspection is created for every material an effective incoming spec covers,
the transfer is refused until those inspections pass, and the request printed
with the goods lists the materials the quality control has to look at.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .qms_inspection import sn_iqc_stamp_data_uri


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    sn_iqc_control_picking = fields.Boolean(
        string='IQC Controlled Operation',
        compute='_compute_sn_iqc_control_picking',
        help='Operation whose validation is gated by the incoming inspection: '
             'the quality control transfer of a three-step reception, otherwise '
             'the receipt itself.',
    )
    sn_iqc_inspection_count = fields.Integer(
        string='IQC Inspection Count',
        compute='_compute_sn_iqc_inspection_count',
    )
    sn_iqc_is_reception_receipt = fields.Boolean(
        string='Reception Receipt',
        compute='_compute_sn_iqc_is_reception_receipt',
        help='Receipt of a three-step reception: the operation the inspection '
             'request is printed on.',
    )
    sn_iqc_request_reviewer_id = fields.Many2one(
        'res.users',
        string='Inspection Request Reviewer',
        default=lambda self: self.env.user,
        help='Person who reviews the inspection request printed on the receipt.',
    )
    sn_iqc_validated_by_id = fields.Many2one(
        'res.users',
        string='Validated By',
        copy=False,
        readonly=True,
        help='User who validated the transfer. The inspection request prints '
             'this user on the prepared and the reviewed lines, together with '
             'the validation date, because the same person signs the sheet.',
    )

    def _sn_iqc_get_sheet_signer(self):
        """User printed on the prepared and reviewed lines of the sheets.

        The validator signs the sheet once the transfer is validated; the
        chosen reviewer stands in while the transfer still waits, and the
        creator covers the records that pre-date the validation stamp.
        """
        self.ensure_one()
        return (self.sn_iqc_validated_by_id
                or self.sn_iqc_request_reviewer_id
                or self.create_uid)

    @api.depends('picking_type_id', 'return_id')
    def _compute_sn_iqc_control_picking(self):
        for picking in self:
            picking.sn_iqc_control_picking = picking._sn_iqc_is_control_picking()

    @api.depends('qms_inspection_ids', 'qms_inspection_ids.stage',
                 'qms_inspection_ids.state')
    def _compute_sn_iqc_inspection_count(self):
        for picking in self:
            picking.sn_iqc_inspection_count = len(
                picking.qms_inspection_ids.filtered(
                    lambda inspection: inspection.stage == 'iqc'
                    and inspection.state != 'cancelled'))

    @api.depends('picking_type_id')
    def _compute_sn_iqc_is_reception_receipt(self):
        for picking in self:
            picking_type = picking.picking_type_id
            warehouse = picking_type.warehouse_id
            picking.sn_iqc_is_reception_receipt = bool(
                warehouse
                and warehouse.reception_steps == 'three_steps'
                and picking_type == warehouse.in_type_id
            )

    def _sn_iqc_control_type(self):
        """Operation type the incoming inspection gates."""
        self.ensure_one()
        picking_type = self.picking_type_id
        if not picking_type or not picking_type.warehouse_id:
            return self.env['stock.picking.type']
        warehouse = picking_type.warehouse_id
        if warehouse.reception_steps == 'three_steps' \
                and warehouse.qc_type_id and warehouse.qc_type_id.active:
            return warehouse.qc_type_id
        return warehouse.in_type_id

    def _sn_iqc_is_control_picking(self):
        self.ensure_one()
        if self.return_id or not self.picking_type_id:
            return False
        control_type = self._sn_iqc_control_type()
        return bool(control_type and self.picking_type_id == control_type)

    def _sn_iqc_required_moves(self):
        self.ensure_one()
        return self.move_ids.filtered(
            lambda move: move.state not in ('cancel', 'done')
            and move.product_id
            and move.product_id.is_storable
            and move.product_uom_qty > 0
        )

    def _sn_iqc_spec_for_product(self, product):
        return self.env['qms.spec']._sn_iqc_match_spec(
            product,
            partner=self.partner_id,
            company=self.company_id,
            node=False,
        )

    # ------------------------------------------------------------------
    # Creation of the incoming inspections
    # ------------------------------------------------------------------
    def _sn_iqc_lot_for_product(self, product):
        """Lot the incoming batch carries, numbered when the transfer has none."""
        move_lines = self.move_line_ids.filtered(
            lambda line: line.product_id == product)
        upstream = self.move_ids.filtered(
            lambda move: move.product_id == product
        ).move_orig_ids.picking_id.move_line_ids.filtered(
            lambda line: line.product_id == product)
        lines = move_lines | upstream
        lots = lines.mapped('lot_id')
        if len(lots) == 1:
            return lots
        if len(lots) > 1:
            return self.env['stock.lot']
        supplier_batch = next(
            (line.supplier_batch_no for line in lines
             if line.supplier_batch_no), '')
        lot_model = self.env['stock.lot']
        proxy = lot_model.new({
            'name': '/',
            'product_id': product.id,
            'company_id': (self.company_id or self.env.company).id,
        })
        rule = self.env['sn.code.rule']._find_rule(proxy)
        if not rule:
            return lot_model
        return lot_model.create({
            'name': rule.render(proxy),
            'product_id': product.id,
            'company_id': (self.company_id or self.env.company).id,
            'supplier_batch_no': supplier_batch or False,
        })

    def _sn_iqc_lot_qty_for_product(self, product, spec):
        source = spec.sn_iqc_lot_qty_source if spec else 'picking_product'
        lines = self.move_line_ids.filtered(
            lambda line: line.product_id == product)
        qty = sum(lines.mapped('quantity_product_uom'))
        if source == 'move_line' or not qty:
            demand = sum(
                move.product_uom._compute_quantity(
                    move.product_uom_qty, product.uom_id)
                for move in self.move_ids.filtered(
                    lambda move: move.product_id == product)
            )
            if not qty:
                qty = demand
        return int(round(qty or 0))

    def _sn_iqc_create_inspections(self):
        """Create one incoming inspection per material an effective spec covers."""
        inspections = self.env['qms.inspection']
        for picking in self.filtered(lambda record: record._sn_iqc_is_control_picking()):
            picking_inspections = self.env['qms.inspection']
            products = picking._sn_iqc_required_moves().mapped('product_id')
            for product in products:
                spec = picking._sn_iqc_spec_for_product(product)
                if not spec:
                    continue
                existing = self.env['qms.inspection'].search([
                    ('stage', '=', 'iqc'),
                    ('picking_id', '=', picking.id),
                    ('product_id', '=', product.id),
                    ('spec_id', '=', spec.id),
                    ('state', '!=', 'cancelled'),
                ], limit=1)
                if existing:
                    lot = picking._sn_iqc_lot_for_product(product)
                    if not existing.lot_id and len(lot) == 1:
                        existing.lot_id = lot.id
                    if not existing.sn_iqc_lot_qty:
                        existing.sn_iqc_lot_qty = \
                            picking._sn_iqc_lot_qty_for_product(product, spec)
                    picking_inspections |= existing
                    continue
                lot = picking._sn_iqc_lot_for_product(product)
                lot_qty = picking._sn_iqc_lot_qty_for_product(product, spec)
                inspection = self.env['qms.inspection'].create({
                    'stage': 'iqc',
                    'picking_id': picking.id,
                    'partner_id': picking.partner_id.id if picking.partner_id else False,
                    'product_id': product.id,
                    'spec_id': spec.id,
                    'aql_plan_id': spec.aql_plan_id.id if spec.aql_plan_id else False,
                    'lot_id': lot.id if len(lot) == 1 else False,
                    'total_qty': max(lot_qty, 1),
                    'sn_iqc_lot_qty': lot_qty,
                    'sn_iqc_sampling_method': spec.sn_iqc_sampling_method,
                    'sn_iqc_lot_qty_source': spec.sn_iqc_lot_qty_source,
                    'sn_iqc_sample_selection_method': spec.sn_iqc_sample_selection_method,
                    'sn_iqc_sampling_standard_id': spec.sn_iqc_sampling_standard_id.id,
                    'sn_iqc_inspection_basis': spec.sn_iqc_inspection_basis,
                    'company_id': (picking.company_id or self.env.company).id,
                })
                inspection.action_load_spec_and_aql()
                picking_inspections |= inspection
            inspections |= picking_inspections
            if picking_inspections:
                picking.write({
                    'qms_iqc_required': True,
                    'qms_iqc_state': 'pending',
                })
                picking_inspections._sn_iqc_sync_picking()
        return inspections

    def action_create_iqc_inspection(self):
        """Create the IQC inspections of the transfer and open them."""
        self.ensure_one()
        created = super().action_create_iqc_inspection()
        for inspection in created:
            spec = inspection.spec_id or self._sn_iqc_spec_for_product(
                inspection.product_id)
            if spec:
                inspection.write({
                    'spec_id': spec.id,
                    'aql_plan_id': spec.aql_plan_id.id if spec.aql_plan_id else False,
                    'sn_iqc_lot_qty': self._sn_iqc_lot_qty_for_product(
                        inspection.product_id, spec),
                    'sn_iqc_sampling_method': spec.sn_iqc_sampling_method,
                    'sn_iqc_lot_qty_source': spec.sn_iqc_lot_qty_source,
                    'sn_iqc_sample_selection_method': spec.sn_iqc_sample_selection_method,
                    'sn_iqc_sampling_standard_id': spec.sn_iqc_sampling_standard_id.id,
                    'sn_iqc_inspection_basis': spec.sn_iqc_inspection_basis,
                })
                inspection.action_load_spec_and_aql()
            lot = self._sn_iqc_lot_for_product(inspection.product_id)
            if len(lot) == 1:
                inspection.lot_id = lot.id
            inspection._sn_iqc_apply_sampling(
                inspection.spec_id, inspection.aql_plan_id)
        if created:
            self.write({
                'qms_iqc_required': True,
                'qms_iqc_state': 'pending',
            })
            created._sn_iqc_sync_picking()
        return created

    def action_create_iqc_inspections(self):
        self.ensure_one()
        self._sn_iqc_create_inspections()
        return self.action_open_iqc_inspections()

    def action_open_iqc_inspections(self):
        self.ensure_one()
        action = {
            'type': 'ir.actions.act_window',
            'name': _('IQC Inspections'),
            'res_model': 'qms.inspection',
            'view_mode': 'list,form',
            'domain': [('picking_id', '=', self.id), ('stage', '=', 'iqc')],
            'context': {
                'default_picking_id': self.id,
                'default_stage': 'iqc',
                'default_partner_id': self.partner_id.id if self.partner_id else False,
                'default_company_id': self.company_id.id,
            },
        }
        if len(self.qms_inspection_ids.filtered(lambda i: i.stage == 'iqc')) == 1:
            action['res_id'] = self.qms_inspection_ids.filtered(
                lambda i: i.stage == 'iqc')[:1].id
            action['view_mode'] = 'form,list'
        return action

    # ------------------------------------------------------------------
    # Receipt hooks and validation gate
    # ------------------------------------------------------------------
    def action_confirm(self):
        result = super().action_confirm()
        self._sn_iqc_create_inspections()
        return result

    def action_assign(self):
        result = super().action_assign()
        self._sn_iqc_create_inspections()
        return result

    def _pre_action_done_hook(self):
        result = super()._pre_action_done_hook()
        if result is not True:
            return result
        self._sn_iqc_create_inspections()
        self._sn_iqc_check_before_validate()
        return True

    def _action_done(self):
        for picking in self.filtered(lambda record: record._sn_iqc_is_control_picking()):
            picking._sn_iqc_check_before_validate()
        result = super()._action_done()
        done = self.filtered(lambda record: record.state == 'done')
        if done:
            done.write({'sn_iqc_validated_by_id': self.env.user.id})
        self._sn_iqc_create_downstream_inspections()
        return result

    def _sn_iqc_check_before_validate(self):
        for picking in self.filtered(lambda record: record._sn_iqc_is_control_picking()):
            products = picking._sn_iqc_required_moves().mapped('product_id')
            required_products = products.filtered(
                lambda product: picking._sn_iqc_spec_for_product(product))
            if not required_products:
                continue
            inspections = self.env['qms.inspection'].search([
                ('stage', '=', 'iqc'),
                ('picking_id', '=', picking.id),
                ('product_id', 'in', required_products.ids),
                ('state', '!=', 'cancelled'),
            ])
            found_products = inspections.mapped('product_id')
            missing_products = required_products - found_products
            if missing_products:
                raise UserError(_(
                    'IQC inspections are required for these materials before '
                    'validating %(picking)s: %(products)s',
                    picking=picking.display_name,
                    products=', '.join(missing_products.mapped('display_name')),
                ))
            incomplete = inspections.filtered(
                lambda inspection: inspection.state != 'done'
                or inspection.result not in ('pass', 'concession'))
            if incomplete:
                raise UserError(_(
                    'Complete and pass all IQC inspections before validating '
                    '%(picking)s: %(inspections)s',
                    picking=picking.display_name,
                    inspections=', '.join(incomplete.mapped('display_name')),
                ))
        return True

    def _sn_iqc_create_downstream_inspections(self):
        downstream = self.env['stock.picking']
        for move in self.move_ids:
            downstream |= move.move_dest_ids.picking_id
        downstream._sn_iqc_create_inspections()

    # ------------------------------------------------------------------
    # Inspection request
    # ------------------------------------------------------------------
    @api.model
    def _sn_iqc_format_number(self, value):
        text = ('%.6f' % (value or 0.0)).rstrip('0').rstrip('.')
        return text or '0'

    @api.model
    def _sn_iqc_format_batches(self, lot_names):
        shown = lot_names[:3]
        text = ', '.join(shown)
        if len(lot_names) > len(shown):
            text = '%s (+%d)' % (text, len(lot_names) - len(shown))
        return text

    def _qms_is_move_inspection_waived(self, move):
        """Whether the material of a receipt is exempt from incoming inspection."""
        self.ensure_one()
        if self.picking_type_code != 'incoming' \
                and not self._sn_iqc_is_control_picking():
            return True
        return not self._sn_iqc_spec_for_product(move.product_id)

    def _qms_get_inspection_request_lines(self):
        self.ensure_one()
        moves = self.move_ids.filtered(
            lambda move: move.state != 'cancel' and move.product_id
        ).sorted(lambda move: (move.sequence, move.id))
        rows = []
        for index, move in enumerate(moves, start=1):
            product = move.product_id
            lot_names = []
            for operation_line in move.move_line_ids:
                lot_name = (
                    operation_line.supplier_batch_no
                    or operation_line.lot_name
                    or operation_line.lot_id.name
                )
                if lot_name and lot_name not in lot_names:
                    lot_names.append(lot_name)
            rows.append({
                'sequence': index,
                'product_code': product.default_code or '',
                'product_name': product.name or '',
                'product_spec': product.material_specification or '',
                'weight': (self._sn_iqc_format_number(product.weight)
                           if product.weight else ''),
                'quantity': self._sn_iqc_format_number(
                    move.quantity or move.product_uom_qty),
                'uom': move.product_uom.name or '',
                'lot_name': self._sn_iqc_format_batches(lot_names),
                'warehouse': move._sn_print_warehouse_name(),
                'origin': self._sn_iqc_purchase_numbers(move) or self.origin or '',
                'waived': self._qms_is_move_inspection_waived(move),
            })
        return rows

    @api.model
    def _sn_iqc_purchase_numbers(self, move):
        """Number of the purchase order of a move, as Kingdee knows it.

        The paper sheet names the order by the number the two systems share:
        the Kingdee number once the order is pushed, else its own name.
        """
        orders = move.purchase_line_id.order_id
        if not orders and move.move_orig_ids:
            orders = move.move_orig_ids.purchase_line_id.order_id
        return ', '.join(
            (getattr(order, 'kingdee_number', False) or order.name or '').strip()
            for order in orders)

    @api.model
    def _sn_iqc_get_stamp_data_uri(self):
        return sn_iqc_stamp_data_uri()

    def action_sn_iqc_print_request_prn(self):
        """Download the ESC/P stream for the SNERP desktop print bridge."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': '/sn_wsd_iqc/inspection_request/prn?ids=%s' % self.id,
            'target': 'self',
        }
