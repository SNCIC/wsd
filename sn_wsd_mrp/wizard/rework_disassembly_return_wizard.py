from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare
from odoo.tools.misc import clean_context


class ReworkDisassemblyReturnWizard(models.TransientModel):
    """Post-completion disassembly return wizard on a rework MO.

    返工完工后登记从原成品上拆下来的物料（如 C1，不受本单已发组件 B1/B2 限制），
    生成从虚拟生产库位到目标仓库库位的拆卸退料单（WH/DR），验证时入库并回挂原返工单。
    """

    _name = 'sn.wsd.rework.disassembly.return.wizard'
    _description = 'Rework Disassembly Return Wizard'

    production_id = fields.Many2one(
        'mrp.production',
        string='Rework Manufacturing Order',
        required=True,
        readonly=True,
        check_company=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='production_id.company_id',
        store=True,
        readonly=True,
    )
    location_dest_id = fields.Many2one(
        'stock.location',
        string='Destination Location',
        required=True,
        check_company=True,
        domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        help='Warehouse stock location receiving the disassembled materials.',
    )
    line_ids = fields.One2many(
        'sn.wsd.rework.disassembly.return.wizard.line',
        'wizard_id',
        string='Disassembled Materials',
    )

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        production_id = vals.get('production_id') or self.env.context.get('default_production_id')
        if production_id and 'location_dest_id' in fields_list and not vals.get('location_dest_id'):
            production = self.env['mrp.production'].browse(production_id)
            warehouse = production.picking_type_id.warehouse_id
            if not warehouse:
                warehouse = self.env['stock.warehouse'].search(
                    [('company_id', '=', production.company_id.id)], limit=1
                )
            if warehouse and warehouse.lot_stock_id:
                vals['location_dest_id'] = warehouse.lot_stock_id.id
        return vals

    def action_confirm(self):
        self.ensure_one()
        production = self.production_id
        if production.x_order_type != 'rework':
            raise UserError(_(
                'Disassembly return is only available for rework orders.'
            ))
        if production.state != 'done':
            raise UserError(_(
                'Disassembly return is only available after the manufacturing '
                'order is done.'
            ))
        if not self.location_dest_id or self.location_dest_id.usage != 'internal':
            raise ValidationError(_(
                'Destination location must be an internal stock location.'
            ))
        if not self.line_ids:
            raise ValidationError(_(
                'Add at least one disassembled material line.'
            ))

        for line in self.line_ids:
            rounding = line.product_uom_id.rounding or 0.0001
            if float_compare(line.quantity, 0.0, precision_rounding=rounding) <= 0:
                raise ValidationError(_(
                    'Return quantity must be greater than zero for %(product)s.',
                    product=line.product_id.display_name,
                ))
            lot_name = (line.lot_name or '').strip()
            if line.product_id.tracking == 'serial':
                if float_compare(
                    line.quantity, round(line.quantity), precision_rounding=rounding
                ) != 0:
                    raise ValidationError(_(
                        'Serial-tracked product %(product)s requires a whole '
                        'number quantity.',
                        product=line.product_id.display_name,
                    ))
                if lot_name and float_compare(
                    line.quantity, 1.0, precision_rounding=rounding
                ) != 0:
                    raise ValidationError(_(
                        'Quantity must be 1 when specifying a serial number '
                        'for %(product)s. Leave it empty to auto-generate one '
                        'SN per unit.',
                        product=line.product_id.display_name,
                    ))

        warehouse = (
            self.location_dest_id.warehouse_id
            or production.picking_type_id.warehouse_id
            or self.env['stock.warehouse'].search(
                [('company_id', '=', production.company_id.id)], limit=1
            )
        )
        if not warehouse:
            raise UserError(_(
                'No warehouse found for company %(company)s.',
                company=production.company_id.display_name,
            ))

        location_src = production.production_location_id
        if not location_src:
            location_src = self.env['stock.location'].search([
                ('usage', '=', 'production'),
                ('company_id', 'in', [production.company_id.id, False]),
            ], limit=1)
        if not location_src:
            raise UserError(_(
                'No production location configured for %(order)s.',
                order=production.display_name,
            ))

        # 清理向导的 default_* 上下文（尤其是 default_production_id），
        # 避免泄漏到 stock.move.production_id 把退料行误挂成 MO 产出移动。
        clean_env = self.env(context=clean_context(self.env.context))
        picking_type = production.with_env(clean_env)._disassembly_return_picking_type(warehouse)
        picking = clean_env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': location_src.id,
            'location_dest_id': self.location_dest_id.id,
            'origin': production.name,
            'company_id': production.company_id.id,
            'x_disassembly_production_id': production.id,
        })

        line_move_pairs = []
        StockMove = clean_env['stock.move']
        for line in self.line_ids:
            move = StockMove.create({
                'product_id': line.product_id.id,
                'product_uom': line.product_uom_id.id,
                'product_uom_qty': line.quantity,
                'picking_id': picking.id,
                'picking_type_id': picking_type.id,
                'location_id': location_src.id,
                'location_dest_id': self.location_dest_id.id,
                'company_id': production.company_id.id,
                'origin': production.name,
            })
            line_move_pairs.append((line, move))

        # merge=False 保留弹窗逐行独立 move（同料多行不同批次/SN 互不覆盖），
        # 并直接对 move 调用 _action_assign 避免空集报错。
        picking._check_company()
        picking.move_ids.filtered(
            lambda m: m.state == 'draft'
        )._action_confirm(merge=False)
        picking.move_ids.filtered(
            lambda m: m.state not in ('draft', 'cancel', 'done')
        )._action_assign()

        StockLot = clean_env['stock.lot']
        StockMoveLine = clean_env['stock.move.line']
        for line, move in line_move_pairs:
            if line.product_id.tracking == 'none':
                move.quantity = line.quantity
                move.picked = True
                continue
            lot_name = (line.lot_name or '').strip()
            if lot_name:
                if move.move_line_ids:
                    move.move_line_ids.unlink()
                existing_lot = StockLot.search([
                    ('name', '=', lot_name),
                    ('product_id', '=', line.product_id.id),
                    '|', ('company_id', '=', False),
                    ('company_id', '=', production.company_id.id),
                ], limit=1)
                ml_vals = {
                    'move_id': move.id,
                    'picking_id': picking.id,
                    'product_id': line.product_id.id,
                    'product_uom_id': line.product_uom_id.id,
                    'quantity': line.quantity,
                    'lot_name': existing_lot.name if existing_lot else lot_name,
                    'location_id': move.location_id.id,
                    'location_dest_id': move.location_dest_id.id,
                    'company_id': production.company_id.id,
                    'picked': True,
                }
                if existing_lot:
                    ml_vals['lot_id'] = existing_lot.id
                StockMoveLine.create(ml_vals)
            else:
                # 留空批次/SN：不提前建 lot，待仓库核对填码或验证时自动新发物料 SN
                if move.move_line_ids:
                    move.move_line_ids.unlink()

        production.message_post(
            body=_(
                'Created disassembly return %(picking)s for %(count)s line(s).',
                picking=picking.name,
                count=len(self.line_ids),
            ),
            subtype_xmlid='mail.mt_note',
        )
        return {
            'type': 'ir.actions.act_window',
            'name': _('Disassembly Return'),
            'res_model': 'stock.picking',
            'res_id': picking.id,
            'view_mode': 'form',
            'target': 'current',
        }


class ReworkDisassemblyReturnWizardLine(models.TransientModel):
    """Single disassembled component line in the rework disassembly return wizard."""

    _name = 'sn.wsd.rework.disassembly.return.wizard.line'
    _description = 'Rework Disassembly Return Wizard Line'

    wizard_id = fields.Many2one(
        'sn.wsd.rework.disassembly.return.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='wizard_id.company_id',
        store=True,
        readonly=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Disassembled Material',
        required=True,
        check_company=True,
        domain="[('is_storable', '=', True)]",
    )
    product_tracking = fields.Selection(
        related='product_id.tracking',
        readonly=True,
    )
    quantity = fields.Float(
        string='Quantity',
        required=True,
        default=1.0,
        digits='Product Unit',
    )
    product_uom_id = fields.Many2one(
        'uom.uom',
        string='Unit',
        compute='_compute_product_uom_id',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
    )
    lot_name = fields.Char(
        string='Lot/Serial Number',
        help='Enter an existing or new lot/SN, or leave empty to auto-generate '
             'a material SN upon validation.',
    )

    @api.depends('product_id')
    def _compute_product_uom_id(self):
        for line in self:
            if line.product_id:
                line.product_uom_id = line.product_id.uom_id
            elif not line.product_uom_id:
                line.product_uom_id = False
