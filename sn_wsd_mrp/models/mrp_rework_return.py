from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare


class StockWarehouseDisassemblyReturn(models.Model):
    """Dedicated per-warehouse disassembly return operation type (WH/DR)
    for materials stripped off finished goods during rework."""

    _inherit = 'stock.warehouse'

    picking_type_disassembly_return_id = fields.Many2one(
        'stock.picking.type',
        string='Disassembly Return Operation',
        copy=False,
        help='Internal operation type used to return components disassembled '
             'during rework from production back to stock; created on first use.',
    )


class StockPickingDisassemblyReturn(models.Model):
    """Link disassembly return pickings back to their rework MO and auto-mint
    material SNs for tracked lines left without a lot/SN at validation."""

    _inherit = 'stock.picking'

    x_disassembly_production_id = fields.Many2one(
        'mrp.production',
        string='Rework Manufacturing Order',
        copy=False,
        index=True,
        check_company=True,
        help='Rework manufacturing order from which the disassembled '
             'components were returned.',
    )

    def action_open_disassembly_production(self):
        self.ensure_one()
        if not self.x_disassembly_production_id:
            return False
        return {
            'type': 'ir.actions.act_window',
            'name': _('Rework Manufacturing Order'),
            'res_model': 'mrp.production',
            'res_id': self.x_disassembly_production_id.id,
            'view_mode': 'form',
        }

    def button_validate(self):
        disassembly_pickings = self.filtered(
            lambda p: p.x_disassembly_production_id
            and p.state not in ('done', 'cancel')
        )
        if disassembly_pickings:
            disassembly_pickings._disassembly_ensure_move_lots()
        return super().button_validate()

    def _disassembly_ensure_move_lots(self):
        """Ensure every tracked move on a disassembly return has lot/SN lines.

        用户已在弹窗或退料单上手动填写/选择批次或序列号的行原样保留；未指定
        批次/SN 的跟踪料在验证前按退料数量自动新发物料 SN，不阻塞仓库入库。
        """
        StockMoveLine = self.env['stock.move.line']
        for picking in self:
            minted_lots = self.env['stock.lot']
            for move in picking.move_ids.filtered(
                lambda m: m.state not in ('done', 'cancel')
            ):
                if move.product_id.tracking == 'none':
                    if float_compare(
                        move.quantity, 0.0,
                        precision_rounding=move.product_uom.rounding,
                    ) <= 0 and float_compare(
                        move.product_uom_qty, 0.0,
                        precision_rounding=move.product_uom.rounding,
                    ) > 0:
                        move.quantity = move.product_uom_qty
                    if not move.picked and float_compare(
                        move.quantity, 0.0,
                        precision_rounding=move.product_uom.rounding,
                    ) > 0:
                        move.picked = True
                    continue

                rounding = move.product_uom.rounding
                # 区分已有批次/SN的行与待补齐的空占位行
                lot_lines = move.move_line_ids.filtered(
                    lambda ml: (ml.lot_id or (ml.lot_name or '').strip())
                    and float_compare(
                        ml.quantity, 0.0, precision_rounding=rounding
                    ) > 0
                )
                blank_lines = move.move_line_ids - lot_lines
                target_qty = move.quantity if float_compare(
                    move.quantity, 0.0, precision_rounding=rounding
                ) > 0 else move.product_uom_qty
                covered_qty = sum(lot_lines.mapped('quantity'))
                remaining = target_qty - covered_qty

                if blank_lines:
                    blank_lines.unlink()

                if lot_lines:
                    unpicked = lot_lines.filtered(lambda ml: not ml.picked)
                    if unpicked:
                        unpicked.picked = True

                if float_compare(remaining, 0.0, precision_rounding=rounding) <= 0:
                    continue

                if move.product_id.tracking == 'serial':
                    if float_compare(
                        remaining, round(remaining), precision_rounding=rounding
                    ) != 0:
                        raise ValidationError(_(
                            'Serial-tracked product %(product)s requires a '
                            'whole number quantity for disassembly return.',
                            product=move.product_id.display_name,
                        ))
                    count = int(round(remaining))
                    line_vals = []
                    for _idx in range(count):
                        lot = picking._disassembly_mint_component_lot(move, 1.0)
                        minted_lots |= lot
                        line_vals.append({
                            'move_id': move.id,
                            'picking_id': picking.id,
                            'product_id': move.product_id.id,
                            'product_uom_id': move.product_uom.id,
                            'quantity': 1.0,
                            'lot_id': lot.id,
                            'lot_name': lot.name,
                            'location_id': move.location_id.id,
                            'location_dest_id': move.location_dest_id.id,
                            'company_id': picking.company_id.id,
                            'picked': True,
                            **picking._disassembly_line_lot_vals(lot),
                        })
                    if line_vals:
                        StockMoveLine.create(line_vals)
                else:
                    lot = picking._disassembly_mint_component_lot(move, remaining)
                    minted_lots |= lot
                    StockMoveLine.create({
                        'move_id': move.id,
                        'picking_id': picking.id,
                        'product_id': move.product_id.id,
                        'product_uom_id': move.product_uom.id,
                        'quantity': remaining,
                        'lot_id': lot.id,
                        'lot_name': lot.name,
                        'location_id': move.location_id.id,
                        'location_dest_id': move.location_dest_id.id,
                        'company_id': picking.company_id.id,
                        'picked': True,
                        **picking._disassembly_line_lot_vals(lot),
                    })

            if minted_lots:
                picking.message_post(
                    body=_(
                        'Minted material SN(s) for disassembly return: %s',
                        ', '.join(minted_lots.mapped('name')),
                    ),
                    subtype_xmlid='mail.mt_note',
                )

    def _disassembly_mint_component_lot(self, move, qty):
        """Hook: mint a new lot/SN for a tracked disassembled component.

        sn_wsd_stock 覆写本方法按标准 5 段物料 SN 规则发码；此处提供兜底实现，
        确保独立加载 sn_wsd_mrp 时验证流程同样可执行。
        """
        self.ensure_one()
        product = move.product_id
        StockLot = self.env['stock.lot']
        base = '%s-%s' % (self.name or 'DR', product.default_code or product.id)
        idx = 1
        while True:
            candidate = '%s-%03d' % (base, idx)
            exists = StockLot.search_count([
                ('name', '=', candidate),
                ('product_id', '=', product.id),
                '|', ('company_id', '=', False),
                ('company_id', '=', self.company_id.id),
            ])
            if not exists:
                return StockLot.create({
                    'name': candidate,
                    'product_id': product.id,
                    'company_id': self.company_id.id,
                })
            idx += 1

    def _disassembly_line_lot_vals(self, lot):
        """Hook for extra stock.move.line values derived from a minted lot."""
        return {}


class MrpProductionDisassemblyReturn(models.Model):
    """Rework post-completion disassembly return entry and traceability."""

    _inherit = 'mrp.production'

    x_disassembly_return_ids = fields.One2many(
        'stock.picking',
        'x_disassembly_production_id',
        string='Disassembly Returns',
    )
    x_disassembly_return_count = fields.Integer(
        string='Disassembly Returns Count',
        compute='_compute_x_disassembly_return_count',
    )

    @api.depends('x_disassembly_return_ids')
    def _compute_x_disassembly_return_count(self):
        for production in self:
            production.x_disassembly_return_count = len(
                production.x_disassembly_return_ids
            )

    def _disassembly_return_picking_type(self, warehouse):
        """Dedicated per-warehouse disassembly return operation type (WH/DR),
        created on first use. Allows both existing lots and minting new lots."""
        self.ensure_one()
        if warehouse.picking_type_disassembly_return_id:
            return warehouse.picking_type_disassembly_return_id
        seq = self.env['ir.sequence'].sudo().create({
            'name': _('Disassembly Return') + ': ' + warehouse.name,
            'code': 'sn.wsd.mes.picking.disassembly_return',
            'prefix': (warehouse.code or 'WH') + '/DR/',
            'padding': 4,
            'company_id': warehouse.company_id.id,
        })
        picking_type = self.env['stock.picking.type'].sudo().create({
            'name': _('Disassembly Return'),
            'code': 'internal',
            'sequence_code': 'sn.wsd.mes.picking.disassembly_return',
            'sequence_id': seq.id,
            'warehouse_id': warehouse.id,
            'company_id': warehouse.company_id.id,
            'default_location_src_id': self.production_location_id.id,
            'default_location_dest_id': warehouse.lot_stock_id.id,
            'use_create_lots': True,
            'use_existing_lots': True,
        })
        # 同 _mes_return_picking_type：懒创建后按 po 补写 zh_CN 名称
        zh_name = self.with_context(lang='zh_CN').env._('Disassembly Return')
        if zh_name != 'Disassembly Return':
            picking_type.with_context(lang='zh_CN').name = zh_name
        warehouse.sudo().picking_type_disassembly_return_id = picking_type.id
        return picking_type

    def action_open_disassembly_return_wizard(self):
        self.ensure_one()
        if self.x_order_type != 'rework':
            raise UserError(_(
                'Disassembly return is only available for rework orders.'
            ))
        if self.state != 'done':
            raise UserError(_(
                'Disassembly return is only available after the manufacturing '
                'order is done.'
            ))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Disassembly Return'),
            'res_model': 'sn.wsd.rework.disassembly.return.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_production_id': self.id,
            },
        }

    def action_view_disassembly_returns(self):
        self.ensure_one()
        pickings = self.x_disassembly_return_ids
        action = {
            'type': 'ir.actions.act_window',
            'name': _('Disassembly Returns'),
            'res_model': 'stock.picking',
            'view_mode': 'list,form',
            'domain': [('x_disassembly_production_id', '=', self.id)],
            'context': {'create': False},
        }
        if len(pickings) == 1:
            action.update({
                'view_mode': 'form',
                'res_id': pickings.id,
            })
        return action
