from collections import defaultdict

from odoo import api, fields, models, _, Command
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_date


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
    x_mes_order_id = fields.Many2one(
        'sn.wsd.mes.order',
        string='MES Order',
        compute='_compute_x_mes_order_id',
        readonly=True,
        check_company=True,
    )
    x_customer_id = fields.Many2one(
        'res.partner',
        string='Source Customer',
        compute='_compute_x_customer_id',
        store=False,
    )
    x_customer_display_name = fields.Char(
        string='Customer',
        compute='_compute_x_customer_id',
        store=False,
    )
    x_actual_start_date = fields.Date(
        string='Actual Start Date',
        compute='_compute_x_production_actual_dates',
        store=True,
    )
    x_actual_finished_date = fields.Date(
        string='Actual Completion Date',
        compute='_compute_x_production_actual_dates',
        store=True,
    )
    # native schedule dates relabelled for the workshop vocabulary:
    # date_start = 计划开始日期, date_deadline = 计划结束日期
    date_start = fields.Datetime(string='Planned Start Date')
    date_deadline = fields.Datetime(string='Planned End Date')
    x_route_id = fields.Many2one(
        'sn.wsd.process.route',
        string='Process Route (Independent)',
        copy=True,
        tracking=True,
        help='Independent route snapshot; no longer derived from the BOM.',
    )

    x_order_type = fields.Selection(
        [('production', 'Regular Production'), ('rework', 'Rework Order')],
        string='Order Type',
        default='production',
        required=True,
        copy=True,
        index=True,
        tracking=True,
        help='Kind of manufacturing order: regular production or rework. '
             'Switching a draft order to rework clears its BOM components '
             '(the rework feed is edited by hand); rework orders issue only '
             'the components added after the switch.',
    )
    x_nameplate_begin = fields.Char(string='Nameplate Begin')
    x_nameplate_end = fields.Char(string='Nameplate End')
    x_contract_no = fields.Char(string='Contract No.')

    # Sale information of the replenishment need, read from the sale
    # references forwarded by the replenishment report.
    sn_sale_order_names = fields.Char(
        string='Sale Orders',
        compute='_compute_sn_sale_info',
        store=False,
        help='Sales orders behind the replenishment need of this manufacturing '
             'order.',
    )
    sn_sale_contract_number = fields.Char(
        string='Sale Contract Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Contract number of the source sales orders. Empty contract '
             'numbers fall back to the order number.',
    )
    sn_sale_supply_order_number = fields.Char(
        string='Sale Supply Order Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Supply order number the customer issued for the source sales '
             'orders.',
    )
    sn_sale_asset_number = fields.Char(
        string='Sale Asset Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Asset number the customer assigned to the equipment of the '
             'source sales orders.',
    )

    @api.depends(
        'company_id', 'bom_id', 'product_id', 'product_qty', 'product_uom_id',
        'location_src_id', 'never_product_template_attribute_value_ids',
        'x_order_type',
    )
    def _compute_move_raw_ids(self):
        rework_drafts = self.filtered(
            lambda p: p.state == 'draft' and p.x_order_type == 'rework'
        )
        regular = self - rework_drafts
        if regular:
            super(MrpProduction, regular)._compute_move_raw_ids()
        if not rework_drafts or self.env.context.get('skip_compute_move_raw_ids'):
            return
        for production in rework_drafts:
            # 返工草稿单不按 BOM 展开组件：剔除 BOM 带出的组件行，保留手工
            # 新增的返工领料行，后续改数量/库位不会再把原 BOM 重新塞回。
            bom_moves = production.move_raw_ids.filtered(lambda m: m.bom_line_id)
            if bom_moves:
                production.move_raw_ids = [Command.delete(m.id) for m in bom_moves]

    @api.onchange('x_order_type')
    def _onchange_x_order_type_clear_components(self):
        for production in self:
            if production.state == 'draft' and production.x_order_type == 'rework':
                if production.move_raw_ids:
                    production.move_raw_ids = [
                        Command.delete(move.id) for move in production.move_raw_ids
                    ]

    def write(self, vals):
        if 'x_order_type' in vals:
            locked = self.filtered(
                lambda p: p.state != 'draft' and p.x_order_type != vals['x_order_type']
            )
            if locked:
                raise UserError(_(
                    'Order type can only be changed while the manufacturing '
                    'order is in draft state.'
                ))
        switching_to_rework = self.env['mrp.production']
        if vals.get('x_order_type') == 'rework' and 'move_raw_ids' not in vals:
            switching_to_rework = self.filtered(
                lambda p: p.state == 'draft' and p.x_order_type != 'rework'
            )
        res = super().write(vals)
        if switching_to_rework:
            # 后端直写切返工（未走 UI onchange）时同步清空原有草稿组件行
            moves_to_clear = switching_to_rework.move_raw_ids.filtered(
                lambda m: m.state == 'draft'
            )
            if moves_to_clear:
                moves_to_clear.unlink()
        return res

    @api.onchange('product_id')
    def _onchange_x_route_id_from_drawing_no(self):
        # The route is resolved through the product's 图号 (drawing number):
        # MO 图号 -> route drawing bindings -> current released route. Seed
        # x_route_id from that match, but only when it is empty so a
        # manually chosen route is preserved.
        for production in self:
            if production.x_route_id:
                continue
            route = self.env['sn.wsd.process.route']._find_current_route_by_drawing_no(
                production.product_id.default_code, production.company_id.id)
            if route:
                production.x_route_id = route

    @api.model_create_multi
    def create(self, vals_list):
        productions = super().create(vals_list)
        # Snapshot the current effective route for the product's 图号 into
        # x_route_id at creation (unless explicitly set). The onchange only
        # fires from the UI form, so programmatic creation (import, ...)
        # needs this explicit seeding.
        for production in productions:
            if not production.x_route_id:
                route = self.env['sn.wsd.process.route']._find_current_route_by_drawing_no(
                    production.product_id.default_code, production.company_id.id)
                if route:
                    production.x_route_id = route
        return productions

    x_is_eip_material = fields.Boolean(
        string='EIP',
        related='product_id.is_eip_material',
        store=True,
        readonly=True,
    )
    x_is_nqi_material = fields.Boolean(
        string='NQI',
        related='product_id.is_nqi_material',
        store=True,
        readonly=True,
    )
    x_workshop_id = fields.Many2one(
        'sn.mrp.workshop',
        string='Workshop',
        compute='_compute_x_process_scope',
        store=True,
        readonly=False,
        precompute=True,
        check_company=True,
        tracking=True,
        index=True,
    )

    x_meter_product_type = fields.Selection(
        [
            ('single_phase', 'Single Phase'),
            ('three_phase', 'Three Phase'),
            ('collector', 'Collector'),
            ('terminal', 'Terminal'),
            ('other', 'Other'),
        ],
        string='Meter Product Type',
    )
    x_meter_model = fields.Char(string='Meter Model')
    x_voltage_spec = fields.Char(string='Voltage Spec')
    x_current_spec = fields.Char(string='Current Spec')
    x_accuracy_class = fields.Char(string='Accuracy Class')
    x_comm_protocol = fields.Char(string='Communication Protocol')
    x_firmware_version = fields.Char(string='Firmware Version')
    x_parameter_template = fields.Char(string='Parameter Template')
    x_inspection_standard = fields.Char(string='Inspection Standard')
    x_customer_project = fields.Char(string='Customer Project')
    x_tender_no = fields.Char(string='Tender No.')
    x_production_batch_no = fields.Char(string='Production Batch No.')
    x_delivery_batch_no = fields.Char(string='Delivery Batch No.')
    x_need_burn_firmware = fields.Boolean(string='Need Firmware Burning', default=True)
    x_need_initial_calibration = fields.Boolean(string='Need Initial Calibration', default=True)
    x_need_aging = fields.Boolean(string='Need Aging', default=True)
    x_need_final_verification = fields.Boolean(string='Need Final Verification', default=True)
    x_need_sealing = fields.Boolean(string='Need Sealing', default=True)
    x_need_carton_traceability = fields.Boolean(string='Need Carton Traceability', default=True)
    x_meter_pack_record_ids = fields.One2many('sn.wsd.meter.pack.record', 'production_id', string='Pack Records')
    x_process_document_ids = fields.One2many(
        'production.process.document', 'production_id', string='Process Documents')
    x_meter_pack_record_count = fields.Integer(compute='_compute_meter_pack_stats')

    @api.depends('x_mes_order_ids.state', 'x_mes_order_ids.date_plan')
    def _compute_x_mes_order_id(self):
        for production in self:
            orders = production.x_mes_order_ids.filtered(
                lambda order: order.state != 'cancelled'
            ).sorted(lambda order: (order.date_plan, order.id))
            production.x_mes_order_id = orders[:1]

    def _get_meter_packed_serials(self):
        """Identities packed for this MO: pack records are the single
        source of truth since the stage-archive model was removed."""
        self.ensure_one()
        return self.x_meter_pack_record_ids.mapped('serial_identity_id')

    @api.depends('x_meter_pack_record_ids')
    def _compute_meter_pack_stats(self):
        for production in self:
            production.x_meter_pack_record_count = len(production.x_meter_pack_record_ids)
    @api.depends(
        'state',
        'reservation_state',
        'date_start',
        'move_raw_ids',
        'move_raw_ids.state',
        'move_raw_ids.forecast_availability',
        'move_raw_ids.forecast_expected_date',
    )
    def _compute_components_availability(self):
        super()._compute_components_availability()
        productions = self.filtered(lambda production: production.state not in ('cancel', 'done', 'draft'))
        if not productions:
            return

        # The native implementation already forced the batch computation of
        # forecast_availability on every raw move (see _compute_components_availability
        # in addons/mrp/models/mrp_production.py). Recomputing it here per record
        # was duplicated work and the main cost of the manufacturing order list,
        # so the open moves are only regrouped in memory below.
        open_moves_by_production = defaultdict(list)
        for move in productions.move_raw_ids:
            if move.state not in ('done', 'cancel'):
                open_moves_by_production[move.raw_material_production_id.id].append(move)

        for production in productions:
            raw_moves = self.env['stock.move'].concat(*open_moves_by_production[production.id])
            production.components_availability_state = 'available'
            production.components_availability = _('Available')
            if any(
                move.product_id
                and move.product_id.uom_id.compare(
                    move.forecast_availability,
                    0 if move.state == 'draft' else move.product_qty,
                ) == -1
                for move in raw_moves
            ):
                production.components_availability = _('Not Available')
                production.components_availability_state = 'unavailable'
            else:
                forecast_date = max(raw_moves.filtered('forecast_expected_date').mapped('forecast_expected_date'), default=False)
                if forecast_date:
                    production.components_availability = _('Exp %s', format_date(self.env, forecast_date))
                    if production.date_start:
                        production.components_availability_state = 'late' if forecast_date > production.date_start else 'expected'

    @api.depends('reference_ids', 'move_dest_ids')
    def _compute_x_customer_id(self):
        for production in self:
            customer = self.env['res.partner']
            if 'sale_line_id' in production._fields:
                customer = production.sale_line_id.order_partner_id
            if not customer and 'sale_ids' in production.reference_ids._fields:
                reference_customers = production.reference_ids.sale_ids.partner_id
                if len(reference_customers) == 1:
                    customer = reference_customers
            if not customer and 'sale_line_id' in production.move_dest_ids._fields:
                sale_lines = production.move_dest_ids.sale_line_id
                destination_customers = sale_lines.order_partner_id
                if len(destination_customers) == 1:
                    customer = destination_customers
            production.x_customer_id = customer
            production.x_customer_display_name = customer.x_customer_alias or customer.name

    @api.depends('reference_ids')
    def _compute_sn_sale_info(self):
        """Sale information of the sale references carried by the MO."""
        for production in self:
            sales = production.reference_ids.sale_ids
            production.sn_sale_order_names = ', '.join(sorted(set(sales.mapped('name'))))
            has_contract = 'contract_number' in sales._fields
            production.sn_sale_contract_number = ', '.join(sorted({
                sale.contract_number or sale.name
                for sale in sales if has_contract
            }))
            supply_numbers = sales.mapped('sn_supply_order_number') \
                if 'sn_supply_order_number' in sales._fields else []
            production.sn_sale_supply_order_number = ', '.join(sorted({
                number for number in supply_numbers if number
            }))
            asset_numbers = sales.mapped('sn_asset_number') \
                if 'sn_asset_number' in sales._fields else []
            production.sn_sale_asset_number = ', '.join(sorted({
                number for number in asset_numbers if number
            }))

    @api.depends(
        'state',
        'date_start',
        'date_finished',
    )
    def _compute_x_production_actual_dates(self):
        for production in self:
            start_times = [production.date_start] if production.date_start else []
            end_times = [production.date_finished] if production.date_finished else []
            production.x_actual_start_date = fields.Date.to_date(min(start_times)) if start_times else False
            production.x_actual_finished_date = fields.Date.to_date(max(end_times)) if end_times else False

    @api.depends(
        'bom_id',
        'bom_id.x_workshop_id',
    )
    def _compute_x_process_scope(self):
        for production in self:
            bom = production.bom_id
            if not bom:
                production.x_workshop_id = False
                continue
            production.x_workshop_id = bom.x_workshop_id

    @api.depends(
        'picking_type_id',
        'x_workshop_id',
        'x_workshop_id.component_location_id',
        'x_workshop_id.finished_product_location_id',
    )
    def _compute_locations(self):
        preserved_locations = {
            production.id: (production.location_src_id, production.location_dest_id)
            for production in self
            if production.id and production.state != 'draft'
        }
        super()._compute_locations()
        for production in self.filtered(lambda record: record.id in preserved_locations):
            production.location_src_id, production.location_dest_id = preserved_locations[production.id]
        self.filtered(lambda production: production.state == 'draft')._apply_workshop_manufacturing_locations()

    def _apply_workshop_manufacturing_locations(self):
        for production in self:
            # Subcontracting orders must keep the subcontracting location as
            # their component source: the resupply route (stock -> subcontracting)
            # is what generates the material issue picking for the vendor. Moving
            # the source to a workshop line-side location breaks that pull chain,
            # so the components never leave the warehouse on a document.
            if 'subcontractor_id' in production._fields and production.subcontractor_id:
                continue
            warehouse = production.picking_type_id.warehouse_id
            workshop = production.x_workshop_id
            if not warehouse or not workshop:
                continue
            # The MO always consumes from the workshop line-side location,
            # whatever the step mode: with one-step manufacturing no native
            # picking is created at confirm (material requisitions are issued
            # from the MES orders instead), with multi-step the workshop
            # locations keep feeding the native chain.
            if workshop.component_location_id:
                production.location_src_id = workshop.component_location_id
            if warehouse.manufacture_steps == 'pbm_sam' and workshop.finished_product_location_id:
                production.location_dest_id = workshop.finished_product_location_id

    def _check_workshop_manufacturing_locations(self):
        for production in self:
            warehouse = production.picking_type_id.warehouse_id
            if not warehouse or warehouse.manufacture_steps == 'mrp_one_step':
                continue
            workshop = production.x_workshop_id
            if not workshop:
                raise ValidationError(_(
                    "A workshop must be selected before confirming the multi-step manufacturing order '%s'.",
                    production.display_name,
                ))
            component_location = workshop.component_location_id
            if not component_location:
                raise ValidationError(_(
                    "A component location must be configured for workshop '%s' before confirming a two-step or three-step manufacturing order.",
                    workshop.display_name,
                ))
            production._check_workshop_location(
                component_location,
                warehouse.pbm_loc_id,
                _('component'),
                _('pre-production'),
            )
            if warehouse.manufacture_steps != 'pbm_sam':
                continue
            finished_product_location = workshop.finished_product_location_id
            if not finished_product_location:
                raise ValidationError(_(
                    "A finished product location must be configured for workshop '%s' before confirming a three-step manufacturing order.",
                    workshop.display_name,
                ))
            production._check_workshop_location(
                finished_product_location,
                warehouse.sam_loc_id,
                _('finished product'),
                _('post-production'),
            )

    def _check_workshop_location(self, location, parent_location, location_label, parent_label):
        self.ensure_one()
        if not location.active:
            raise ValidationError(_(
                "The %(location_label)s location '%(location)s' of workshop '%(workshop)s' must be active.",
                location_label=location_label,
                location=location.display_name,
                workshop=self.x_workshop_id.display_name,
            ))
        if location.company_id != self.company_id:
            raise ValidationError(_(
                "The %(location_label)s location '%(location)s' of workshop '%(workshop)s' must belong to the manufacturing order company.",
                location_label=location_label,
                location=location.display_name,
                workshop=self.x_workshop_id.display_name,
            ))
        if not parent_location or location == parent_location or not location._child_of(parent_location):
            raise ValidationError(_(
                "The %(location_label)s location of workshop '%(workshop)s' must be located under the %(parent_label)s location '%(parent_location)s'.",
                location_label=location_label,
                workshop=self.x_workshop_id.display_name,
                parent_label=parent_label,
                parent_location=parent_location.display_name if parent_location else '-',
            ))

    @api.onchange('bom_id')
    def _onchange_bom_id_sync_process_scope(self):
        for production in self:
            production._compute_x_process_scope()

    # NOTE: the production line and the online stage no longer live on the
    # MO — going online is a MES-order (制令单) action (x_online_date +
    # action_online in the execution layer).

    def action_cancel(self):
        res = super().action_cancel()
        # cascade: cancelling the MO revokes its still-released MES orders
        # (partially issued batches included, same policy as force close)
        released_orders = self.x_mes_order_ids.filtered(
            lambda order: order.state == 'released')
        if released_orders:
            released_orders.with_context(mes_force_cancel=True).action_cancel()
        return res

    def action_force_close(self):
        """Manual bail-out: close the MO with what actually happened.

        Approved flow (强制关闭): revoke the still-released MES orders
        (issued partial batches included, their pickings stay on the books),
        keep the real consumption / production quantities, void the remaining
        demand WITHOUT creating backorders, then mark the MO done.
        """
        for production in self:
            if production.state in ('done', 'cancel'):
                raise UserError(_(
                    'Only open manufacturing orders can be force closed: %s',
                    production.display_name))
            released_orders = production.x_mes_order_ids.filtered(
                lambda order: order.state == 'released')
            if released_orders:
                released_orders.with_context(mes_force_cancel=True).action_cancel()
            # keep whatever actually happened, void the rest (no backorder)
            for move in production.move_raw_ids.filtered(
                    lambda m: m.state not in ('done', 'cancel')):
                if move.quantity:
                    move.picked = True
            for move in production.move_finished_ids.filtered(
                    lambda m: m.state not in ('done', 'cancel')):
                if move.quantity:
                    move.picked = True
            production.with_context(skip_backorder=True)._post_inventory(
                cancel_backorder=True)
            remaining_moves = (production.move_raw_ids | production.move_finished_ids).filtered(
                lambda move: move.state not in ('done', 'cancel'))
            if remaining_moves:
                remaining_moves.write({
                    'state': 'done',
                    'product_uom_qty': 0.0,
                })
            production.write({
                'date_finished': fields.Datetime.now(),
                'priority': '0',
                'is_locked': True,
                'state': 'done',
            })
        return True

    def action_confirm(self):
        draft_productions = self.filtered(lambda production: production.state == 'draft')
        draft_productions._apply_workshop_manufacturing_locations()
        draft_productions._check_workshop_manufacturing_locations()
        draft_productions._ensure_workshop_replenishment()
        return super().action_confirm()

    def _ensure_workshop_replenishment(self):
        """Guarantee the workshop store pull rules exist before the components
        are confirmed.

        The component demand starts at the workshop line-side location, so the
        native stock -> production MTO rule cannot pick it up. Without the
        workshop rules the components fall back to "take from stock", the
        procurement never runs and the whole sub-level BOM stays unmanufactured
        (no child manufacturing order). Re-checking here also covers a workshop
        whose store was re-pointed, a workshop added after the module upgrade,
        and the child orders generated by the manufacture rule itself.
        """
        workshops = self.x_workshop_id
        if workshops:
            workshops._ensure_line_side_replenishment()

    def _check_sn_uniqueness(self):
        self.ensure_one()
        if self._get_meter_packed_serials():
            return True
        return super()._check_sn_uniqueness()

    def _should_use_meter_mes_done_flow(self):
        self.ensure_one()
        return bool(self.product_tracking != 'lot' and self._get_meter_packed_serials())

    def _smt_backfill_raw_moves(self):
        """完工倒冲回填钩子：把消耗流水的批次与净值回填到领料 move。
        实现在 sn_wsd_smt（覆写本方法）；未装该模块时无可回填流水，
        空实现即原生 BOM 倒冲。"""
        return False

    def _meter_mes_mark_done(self):
        for production in self:
            packed_serials = production._get_meter_packed_serials()
            if not packed_serials:
                continue
            done_qty = production.product_uom_id.round(min(len(packed_serials), production.product_qty))
            production.write({
                'qty_producing': done_qty,
                'qty_produced': done_qty,
            })
            production._smt_backfill_raw_moves()

            moves_to_do = production.move_raw_ids.filtered(lambda move: move.state not in ('done', 'cancel') and move.picked)
            moves_to_cancel = production.move_raw_ids.filtered(lambda move: move.state not in ('done', 'cancel') and not move.picked)
            if moves_to_do:
                moves_to_do.with_context(skip_mo_check=True)._action_done(cancel_backorder=True)
            if moves_to_cancel:
                moves_to_cancel.with_context(skip_mo_check=True)._action_cancel()

            finished_moves = production.move_finished_ids.filtered(lambda move: move.state not in ('done', 'cancel'))
            main_finished_moves = finished_moves.filtered(lambda move: move.product_id == production.product_id)
            extra_vals = production._prepare_finished_extra_vals()
            for move in main_finished_moves:
                move._set_quantity_done(done_qty)
                move.picked = bool(done_qty)
                if extra_vals and move.move_line_ids:
                    move.move_line_ids.write(extra_vals)
            byproduct_moves = finished_moves - main_finished_moves
            byproduct_moves.filtered(lambda move: not move.picked).picked = True

            production.x_meter_pack_record_ids.action_sync_stock_package()

            done_finished_moves = finished_moves.filtered(lambda move: move.picked)
            if done_finished_moves:
                done_finished_moves = done_finished_moves._action_done(cancel_backorder=True)
            else:
                done_finished_moves = self.env['stock.move']

            consume_move_lines = production.move_raw_ids.filtered(lambda move: move.state == 'done').mapped('move_line_ids')
            production.move_finished_ids.move_line_ids.consume_line_ids = [fields.Command.set(consume_move_lines.ids)]

            remaining_moves = (production.move_raw_ids | production.move_finished_ids).filtered(
                lambda move: move.state not in ('done', 'cancel')
            )
            if remaining_moves:
                remaining_moves.write({
                    'state': 'done',
                    'product_uom_qty': 0.0,
                })

            production.write({
                'date_finished': fields.Datetime.now(),
                'priority': '0',
                'is_locked': True,
                'state': 'done',
            })
            done_finished_moves._trigger_assign()
        return True

    def action_meter_recover_done_state(self):
        for production in self:
            if not production._should_use_meter_mes_done_flow():
                continue
            main_finished_moves = production.move_finished_ids.filtered(lambda move: move.product_id == production.product_id)
            cancelled_finished_moves = main_finished_moves.filtered(lambda move: move.state == 'cancel')
            active_finished_moves = main_finished_moves.filtered(lambda move: move.state not in ('done', 'cancel'))
            if cancelled_finished_moves and not active_finished_moves:
                template_move = cancelled_finished_moves[0]
                new_move_vals = template_move.copy_data({
                    'state': 'confirmed',
                    'picked': False,
                    'quantity': 0.0,
                    'lot_ids': [fields.Command.clear()],
                    'move_line_ids': [fields.Command.clear()],
                })[0]
                self.env['stock.move'].create(new_move_vals)
            if production.state == 'cancel':
                production.write({
                    'state': 'progress',
                    'is_locked': False,
                })
            production._meter_mes_mark_done()
        return True

    def button_mark_done(self):
        meter_productions = self.filtered(lambda production: production._should_use_meter_mes_done_flow())
        other_productions = self - meter_productions
        if meter_productions:
            res = meter_productions.pre_button_mark_done()
            if res is not True:
                return res
            meter_productions._meter_mes_mark_done()
        if other_productions:
            return super(MrpProduction, other_productions).button_mark_done()
        return True

    def _sn_recover_cancelled_finished_moves(self):
        for production in self:
            main_finished_moves = production.move_finished_ids.filtered(
                lambda move: move.product_id == production.product_id
            )
            cancelled_finished_moves = main_finished_moves.filtered(lambda move: move.state == 'cancel')
            active_finished_moves = main_finished_moves.filtered(lambda move: move.state not in ('done', 'cancel'))
            if cancelled_finished_moves and not active_finished_moves:
                template_move = cancelled_finished_moves[0]
                new_move_vals = template_move.copy_data({
                    'state': 'confirmed',
                    'picked': False,
                    'quantity': 0.0,
                    'lot_ids': [fields.Command.clear()],
                    'move_line_ids': [fields.Command.clear()],
                })[0]
                self.env['stock.move'].create(new_move_vals)
            if production.state == 'cancel':
                production.write({
                    'state': 'progress',
                    'is_locked': False,
                })
        return True

    def _sn_post_finished_shortfall(self):
        for production in self:
            shortfall_qty = production.product_qty - production.qty_produced
            if production.product_uom_id.compare(shortfall_qty, 0.0) <= 0:
                continue
            production._sn_recover_cancelled_finished_moves()
            production.write({
                'state': 'progress',
                'is_locked': False,
                'qty_producing': production.product_qty,
            })
            production.set_qty_producing()
            for move in production.move_finished_ids.filtered(
                lambda stock_move: stock_move.product_id == production.product_id
                and stock_move.state not in ('done', 'cancel')
            ):
                if move.has_tracking != 'none' and production.lot_producing_ids:
                    move.lot_ids = [fields.Command.set(production.lot_producing_ids.ids)]
                move._set_quantity_done(shortfall_qty)
                if move.has_tracking != 'none' and production.lot_producing_ids:
                    move.move_line_ids.filtered(lambda line: not line.picked).unlink()
                    if not move.move_line_ids.filtered(lambda line: line.quantity > 0 and line.picked):
                        lot_ids = production.lot_producing_ids
                        if move.has_tracking == 'serial':
                            line_commands = [
                                fields.Command.create({
                                    'product_id': move.product_id.id,
                                    'product_uom_id': move.product_uom.id,
                                    'quantity': 1.0,
                                    'picked': True,
                                    'lot_id': lot.id,
                                    'location_id': move.location_id.id,
                                    'location_dest_id': move.location_dest_id.id,
                                })
                                for lot in lot_ids[:int(shortfall_qty)]
                            ]
                        else:
                            line_commands = [fields.Command.create({
                                'product_id': move.product_id.id,
                                'product_uom_id': move.product_uom.id,
                                'quantity': shortfall_qty,
                                'picked': True,
                                'lot_id': lot_ids[0].id,
                                'location_id': move.location_id.id,
                                'location_dest_id': move.location_dest_id.id,
                            })]
                        move.move_line_ids = line_commands
                move.picked = True
            shortfall_moves = production.move_finished_ids.filtered(
                lambda move: move.product_id == production.product_id
                and move.state not in ('done', 'cancel')
                and move.quantity > 0
                and move.picked
            )
            shortfall_moves.with_context(skip_mo_check=True)._action_done(cancel_backorder=True)
            remaining_moves = production.move_finished_ids.filtered(
                lambda move: move.state not in ('done', 'cancel')
            )
            if remaining_moves:
                remaining_moves.write({
                    'state': 'done',
                    'product_uom_qty': 0.0,
                })
            production.write({
                'date_finished': fields.Datetime.now(),
                'priority': '0',
                'is_locked': True,
                'state': 'done',
            })
            production.move_finished_ids.filtered(lambda move: move.state == 'done')._trigger_assign()
        return True

    def action_api_sync_workorders(self):
        for production in self.filtered(lambda record: record.state not in ('done', 'cancel') and record.bom_id):
            production._link_bom(production.bom_id)
            production.action_confirm()
        return True

    def action_api_mark_done(self):
        shortfall_done_productions = self.filtered(
            lambda production: production.state == 'done'
            and production.product_uom_id.compare(production.product_qty - production.qty_produced, 0.0) > 0
        )
        if shortfall_done_productions:
            shortfall_done_productions._sn_post_finished_shortfall()
        productions_to_mark_done = self - shortfall_done_productions
        if not productions_to_mark_done:
            return True
        for production in productions_to_mark_done:
            if production.state in ('done', 'cancel'):
                production._sn_recover_cancelled_finished_moves()
            if not production.qty_producing:
                production.qty_producing = production.product_qty - production.qty_produced
            production.set_qty_producing()
            for move in production.move_raw_ids.filtered(lambda stock_move: stock_move.state not in ('done', 'cancel')):
                if move.quantity:
                    move.picked = True
            for move in production.move_finished_ids.filtered(lambda stock_move: stock_move.state not in ('done', 'cancel')):
                if move.product_id == production.product_id:
                    if move.has_tracking == 'lot' and production.lot_producing_ids:
                        move.lot_ids = [fields.Command.set(production.lot_producing_ids.ids)]
                    if move.has_tracking != 'serial' and not move.quantity:
                        move._set_quantity_done(production.qty_producing)
                if move.quantity:
                    move.picked = True
        result = super(MrpProduction, productions_to_mark_done.with_context(skip_backorder=True)).button_mark_done()
        productions_to_mark_done._sn_recover_cancelled_finished_moves()
        for production in productions_to_mark_done.filtered(lambda record: record.state not in ('done', 'cancel')):
            production.with_context(skip_backorder=True)._post_inventory(cancel_backorder=True)
            remaining_moves = (production.move_raw_ids | production.move_finished_ids).filtered(
                lambda move: move.state not in ('done', 'cancel')
            )
            if remaining_moves:
                remaining_moves.write({
                    'state': 'done',
                    'product_uom_qty': 0.0,
                })
            production.write({
                'date_finished': fields.Datetime.now(),
                'priority': '0',
                'is_locked': True,
                'state': 'done',
            })
            production.move_finished_ids.filtered(lambda move: move.state == 'done')._trigger_assign()
        return result if result is not None else True

    def action_open_pack_records(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Pack Records',
            'res_model': 'sn.wsd.meter.pack.record',
            'view_mode': 'list,form',
            'domain': [('production_id', '=', self.id)],
            'context': {'default_production_id': self.id},
        }

    def _sn_product_sequence(self):
        """SN numbering sequence of this product: drawing-number prefix +
        serial. Shared by the order-form batch button, the next-sn endpoint
        and the laser print-requests endpoint, so numbers never repeat
        across MES orders of the same product."""
        self.ensure_one()
        prefix = self.product_id.default_code or ''
        code = 'sn.wsd.serial.identity.product.%s' % self.product_id.id
        sequence = self.env['ir.sequence'].sudo().search([('code', '=', code)], limit=1)
        if not sequence:
            sequence = self.env['ir.sequence'].sudo().create({
                'name': 'SN %s' % self.display_name,
                'code': code,
                'prefix': prefix,
                'padding': 5,
                'company_id': self.company_id.id,
            })
        return sequence
