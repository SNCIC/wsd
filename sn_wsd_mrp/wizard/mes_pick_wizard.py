from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesPickWizard(models.TransientModel):
    """Material picking dialog (领料弹窗), two modes:

    - normal pick: how many finished units to issue with this batch
      (架构设计 3.3 ``qty_this``); batches accumulate up to the order
      quantity.
    - supplement (补料, 2026-09-12 挑料口径取代按台数超领): pick the few
      BoM components actually needed, one quantity each, reason required.
      Off-the-books: never touches the net picked quantity or the plan cap.
    """
    _name = 'sn.wsd.mes.pick.wizard'
    _description = 'MES Material Picking Wizard'

    mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='MES Order', required=True,
    )
    name = fields.Char(related='mes_order_id.name')
    production_id = fields.Many2one(
        'mrp.production', related='mes_order_id.production_id',
    )
    planned_qty = fields.Float(related='mes_order_id.planned_qty')
    picked_qty = fields.Float(related='mes_order_id.picked_qty')
    remaining_qty = fields.Float(
        string='Remaining Quantity', compute='_compute_remaining_qty',
    )
    mode = fields.Selection(
        [('normal', 'Normal Pick'), ('supplement', 'Supplement')],
        string='Mode', required=True, default='normal',
    )
    qty_this = fields.Float(string='Quantity To Pick')
    use_line_side = fields.Boolean(
        string='Use Line-side Stock First', default=True,
        help='Claim free line-side stock of this workshop first and only '
             'issue the shortfall from the warehouse. Uncheck to issue '
             'everything from the warehouse (e.g. the on-hand batches are not '
             'usable).',
    )
    line_side_preview = fields.Text(
        string='Line-side Preview', compute='_compute_line_side_preview',
        help='Per component: demand, how much can be claimed from the line '
             'side, and how much has to come from the warehouse.',
    )
    over_reason = fields.Text(
        string='Supplement Reason',
        help='Why is material needed (consumption make-up, shortage, ...)? '
             'Stored on the supplement picking.',
    )
    supplement_line_ids = fields.One2many(
        'sn.wsd.mes.pick.wizard.line', 'wizard_id', string='Supplement Lines',
    )
    bom_product_ids = fields.Many2many(
        'product.product', compute='_compute_bom_products',
        help='Components offered for supplements: the BoM lines of this '
             "order's side.",
    )

    @api.depends('mes_order_id', 'mes_order_id.picking_ids.x_mes_order_qty',
                 'mes_order_id.picking_ids.state',
                 'mes_order_id.picking_ids.x_is_over_pick',
                 'mes_order_id.x_line_side_claim_qty')
    def _compute_remaining_qty(self):
        for wizard in self:
            # 剩余量按「已覆盖台数」口径：未作废领料单（含未验证）也占
            # 额度（2026-12-01 口径变更），否则同单并存多张草稿单会超排产
            wizard.remaining_qty = (
                wizard.mes_order_id.planned_qty
                - wizard.mes_order_id._mes_covered_qty())

    @api.depends('mes_order_id')
    def _compute_bom_products(self):
        for wizard in self:
            bom = wizard.mes_order_id.production_id.bom_id
            lines = bom.bom_line_ids if bom else False
            if lines and wizard.mes_order_id.x_side:
                lines = lines.filtered(
                    lambda l: l.x_board_side == wizard.mes_order_id.x_side)
            wizard.bom_product_ids = lines.mapped('product_id') if lines else False

    @api.depends('mes_order_id', 'qty_this', 'use_line_side', 'mode')
    def _compute_line_side_preview(self):
        for wizard in self:
            order = wizard.mes_order_id
            if not order or wizard.mode != 'normal' or not wizard.use_line_side \
                    or wizard.qty_this <= 0:
                wizard.line_side_preview = False
                continue
            rows = order._mes_line_side_preview(wizard.qty_this)
            if not rows:
                wizard.line_side_preview = False
                continue
            lines = ['%-18s %10s %10s %10s' % (
                _('Component'), _('Demand'), _('Line-side'), _('Warehouse'))]
            for name, demand, claim, lead in rows:
                lines.append('%-18s %10.2f %10.2f %10.2f' % (
                    name[:18], demand, claim, lead))
            wizard.line_side_preview = '\n'.join(lines)

    @api.onchange('mes_order_id')
    def _onchange_mes_order_id(self):
        if self.mes_order_id:
            self.qty_this = (
                self.mes_order_id.planned_qty
                - self.mes_order_id._mes_covered_qty())

    def action_pick(self):
        self.ensure_one()
        order = self.mes_order_id
        if order.state not in ('released', 'picked', 'in_progress'):
            raise UserError(_(
                'Only active MES orders (released, picked or in progress) '
                'can pick material (current: %s).', order.state))
        if self.mode == 'supplement':
            # 挑料补料（账外）：只发勾选的料×数量，原因必填
            if not (self.over_reason or '').strip():
                raise ValidationError(_('A supplement reason is required.'))
            if not self.supplement_line_ids:
                raise ValidationError(
                    _('Select at least one component to supplement.'))
            picking = order.action_generate_over_picking(
                [{'product_id': line.product_id.id, 'qty': line.qty}
                 for line in self.supplement_line_ids],
                self.over_reason)
            return self._notify_picking_created(_(
                'Supplement picking %(name)s created for %(count)s '
                'component line(s).',
                name=picking.name, count=len(self.supplement_line_ids)))
        if self.qty_this <= 0 or self.qty_this != int(self.qty_this):
            raise ValidationError(
                _('The picked quantity must be a positive whole number of units.'))
        # 封顶按「已覆盖台数」：未作废领料单（含未验证）+ 划归台数
        # （2026-12-01 口径变更：草稿单也占额度）
        covered = order._mes_covered_qty()
        if order.planned_qty - covered <= 0.0001:
            raise UserError(_(
                'Nothing left to pick on MES order %(order)s.', order=order.name))
        if self.qty_this + covered > order.planned_qty + 0.0001:
            raise ValidationError(_(
                'Over-picking: only %(remaining)s unit(s) remain on %(order)s.',
                remaining=order.planned_qty - covered, order=order.name))
        picking = order.action_generate_picking(
            qty_this=self.qty_this, use_line_side=self.use_line_side)
        if not picking:
            return self._notify_picking_created(_(
                'All components were covered by line-side stock: no '
                'requisition was needed. %(qty)s unit(s) of %(order)s are now '
                'claimed on the line side.',
                qty=self.qty_this, order=order.name), title=_('Claimed'))
        return self._notify_picking_created(_(
            'Picking %(name)s created for %(qty)s unit(s) of %(order)s.',
            name=picking.name, qty=self.qty_this, order=order.name))

    def _notify_picking_created(self, message, title=None):
        """右上角成功提示（与排产/设备向导同款），随后关闭向导。"""
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': title or _('Picking Created'),
                'message': message,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }


class MesPickWizardLine(models.TransientModel):
    _name = 'sn.wsd.mes.pick.wizard.line'
    _description = 'MES Supplement Wizard Line'

    wizard_id = fields.Many2one(
        'sn.wsd.mes.pick.wizard', required=True, ondelete='cascade',
    )
    product_id = fields.Many2one(
        'product.product', string='Component', required=True,
        domain="[('id', 'in', parent.bom_product_ids)]",
        check_company=False,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
    )
    product_uom_id = fields.Many2one(related='product_id.uom_id')
    # 默认 1：挑料组件加行时会保存父向导（multi_add 语义），默认 0 会被
    # “数量必须为正”约束当场拦下，导致加行报错、弹窗卡住
    qty = fields.Float(string='Quantity', required=True, default=1)

    @api.constrains('qty')
    def _check_qty(self):
        for line in self:
            if line.qty <= 0:
                raise ValidationError(
                    _('Every supplement quantity must be positive.'))
