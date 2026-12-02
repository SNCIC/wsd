from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare
from odoo.tools.misc import clean_context


class MrpUnbuild(models.Model):
    """Unbuild without a manufacturing order (purchased finished goods).

    外购成品拆解（unbuild-order-adaptation，2026-12-02 口径）：标准
    ``mrp.unbuild`` 的批次域锁死 MO 产出批次、无 MO 时 tracking 组件直接
    报错，外购件无 MO 无消耗流水可回溯，走不通。本继承放开批次候选为
    在库物料SN（一台一 lot 表SN码或一批一码 5 段码皆可），并在执行时给
    tracking 组件按来料 5 段码体系新发物料SN（批次段=拆解单号，可直接
    搜回来源）；有 MO 的拆解维持标准行为（还原 MO 消耗的原批次）。
    """

    _inherit = 'mrp.unbuild'

    lot_producing_ids = fields.Many2many(
        'stock.lot', string='Lot/Serial Numbers',
        related=False,
        compute='_compute_lot_producing_ids')

    @api.depends('mo_id', 'mo_id.lot_producing_ids', 'product_id')
    def _compute_lot_producing_ids(self):
        for order in self:
            if order.mo_id:
                order.lot_producing_ids = order.mo_id.lot_producing_ids
            elif order.product_id:
                groups = self.env['stock.quant']._read_group(
                    [
                        ('product_id', '=', order.product_id.id),
                        ('lot_id', '!=', False),
                        ('location_id.usage', '=', 'internal'),
                        ('quantity', '>', 0),
                    ],
                    groupby=['lot_id'],
                    aggregates=['quantity:sum'],
                )
                lot_ids = [lot.id for lot, _qty in groups]
                order.lot_producing_ids = [(6, 0, lot_ids)]
            else:
                order.lot_producing_ids = [(5, 0, 0)]

    def action_unbuild(self):
        """Unbuild without an MO: consume the finished lot, mint component SNs.

        有 MO 原样走标准 super（还原原组件批次）；无 MO 分支镜像标准流程
        去掉 MO 历史回溯循环——成品 move 挂所选 lot，tracking 组件每行
        ``_unbuild_mint_component_lot`` 新发一个物料SN 建 move line，
        tracking=none 组件裸数量。byproduct 行跟踪时仍要求选 MO（与标准
        口径一致，外购成品 BOM 正常不含跟踪 byproduct）。
        """
        self.ensure_one()
        if self.mo_id:
            return super().action_unbuild()
        self = self.with_env(self.env(context=clean_context(self.env.context)))  # noqa: PLW0642
        if self.product_id.tracking != 'none' and not self.lot_id.id:
            raise UserError(_('You should provide a lot number for the final product.'))

        consume_moves = self._generate_consume_moves()
        consume_moves._action_confirm()
        produce_moves = self._generate_produce_moves()
        produce_moves._action_confirm()
        produce_moves.quantity = 0

        finished_moves = consume_moves.filtered(lambda m: m.product_id == self.product_id)
        consume_moves -= finished_moves
        if any(m.product_id.tracking != 'none' for m in consume_moves):
            raise UserError(_(
                "Please specify a manufacturing order.\n"
                "It will allow us to retrieve the lots/serial numbers of the "
                "correct components and/or byproducts."))

        for finished_move in finished_moves:
            if float_compare(
                finished_move.product_uom_qty, finished_move.quantity,
                precision_rounding=finished_move.product_uom.rounding,
            ) > 0:
                self.env['stock.move.line'].create(
                    self._prepare_finished_move_line_vals(finished_move))

        minted_lots = self.env['stock.lot']
        for move in produce_moves:
            if move.product_id.tracking == 'none':
                move.quantity = move.product_uom.round(move.product_uom_qty)
                continue
            lot = self._unbuild_mint_component_lot(move)
            minted_lots |= lot
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'lot_id': lot.id,
                'lot_name': lot.name,
                'quantity': move.product_uom_qty,
                'quantity_product_uom': move.product_uom_qty,
                'product_id': move.product_id.id,
                'product_uom_id': move.product_uom.id,
                'location_id': move.location_id.id,
                'location_dest_id': move.location_dest_id.id,
                'company_id': move.company_id.id,
            })

        (finished_moves | consume_moves | produce_moves).picked = True
        finished_moves._action_done()
        consume_moves._action_done()
        produce_moves._action_done()
        self.message_post(
            body=_("Unbuilt %(qty)s %(measure)s from lot %(lot)s; minted "
                   "material SNs: %(lots)s",
                   qty=self.product_qty, measure=self.product_uom_id.name,
                   lot=self.lot_id.name or _('(untracked)'),
                   lots=", ".join(minted_lots.mapped('name')) or _('none')),
            subtype_xmlid='mail.mt_note',
        )
        return self.write({'state': 'done'})

    def _unbuild_mint_component_lot(self, move):
        """Mint a material SN lot for a tracked component recovered by unbuild.

        与来料/完工同构的 5 段码 ``料号$公司码$批次段$数量$序号``——批次段=
        拆解单号（回链来源），数量=该组件行拆出数量（整数段），序号复用
        来料全局序列 ``sn.wsd.material.serial``。lot 批次属性对齐来料侧。
        """
        self.ensure_one()
        product = move.product_id
        product_code = (product.default_code or '').strip()
        if not product_code:
            raise ValidationError(_(
                'Product %(product)s must have an internal reference to '
                'generate its material SN.', product=product.display_name))
        sequence = self.env['ir.sequence'].next_by_code(
            'sn.wsd.material.serial')
        if not sequence:
            raise UserError(_('The material serial sequence is not configured.'))
        company_code = (self.company_id.partner_id.ref or '').strip()
        qty = int(round(move.product_uom_qty))
        name = '$'.join([
            product_code, company_code, self.name, str(qty), sequence])
        if self.env['stock.lot'].search_count([
            ('name', '=', name),
            ('product_id', '=', product.id),
            '|', ('company_id', '=', False),
            ('company_id', '=', self.company_id.id),
        ]):
            raise ValidationError(
                _('The material SN already exists: %s', name))
        return self.env['stock.lot'].create({
            'name': name,
            'product_id': product.id,
            'company_id': self.company_id.id,
            'arrival_batch_no': self.name,
            'material_sn_base': name,
            'initial_quantity': move.product_uom_qty,
        })

    def action_print_material_labels(self):
        """Print the ZPL material labels of the component lots of this order.

        复用来料标签报表：无 MO 路径收集本次新发的组件码，MO 路径收集还
        原的原组件码（补打同版式）。
        """
        self.ensure_one()
        lots = self.produce_line_ids.move_line_ids.filtered(
            lambda ml: ml.product_id != self.product_id
            and ml.product_id.tracking != 'none'
        ).mapped('lot_id')
        if not lots:
            raise UserError(_(
                'Nothing to print: no tracked component lot on this '
                'unbuild order.'))
        action = self.env.ref(
            'sn_wsd_stock.action_report_incoming_material_label_zpl'
        ).report_action(lots, config=False)
        action['close_on_report_download'] = True
        return action
