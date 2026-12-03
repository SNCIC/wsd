from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .constants import SIDE_LABELS, SIDE_SELECTION, STANDARD_SN_RE


class MesOrder(models.Model):
    """MES Production Order (制令单).

    The single scheduling + execution document for the electronic-line MES.
    Scheduling (排产) happens exclusively through the scheduling wizard opened
    from the MO form (架构设计 3.1): no draft, no confirmation step, the record
    is ``released`` immediately and participates in the over-scheduling check.
    "日计划" is just a grouped, read-only view of these orders (by date + line),
    not a separate model.
    """
    _name = 'sn.wsd.mes.order'
    _description = 'MES Production Order'
    _order = 'production_id, date_plan, id'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _check_company_auto = True

    name = fields.Char(
        string='MES Order No.', required=True, copy=False, readonly=True,
        default=lambda self: _('New'), index=True,
    )
    production_id = fields.Many2one(
        'mrp.production', string='Manufacturing Order', required=True,
        ondelete='cascade', index=True, check_company=True, tracking=True,
    )
    product_id = fields.Many2one(
        'product.product', string='Product',
        related='production_id.product_id', store=True,
    )
    product_code = fields.Char(
        string='Material Code', related='product_id.default_code', readonly=True,
    )
    product_name = fields.Char(
        string='Material Name', related='product_id.name', readonly=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
    )
    production_line_id = fields.Many2one(
        'sn.mrp.production.line', string='Production Line', required=True,
        check_company=True, tracking=True,
    )
    date_plan = fields.Date(string='Plan Date', required=True, tracking=True)
    x_date_plan_end = fields.Date(
        string='Plan Date End', compute='_compute_date_plan_end', store=True,
        help='Day after the plan date; used as the stop bound of the Gantt pill '
             '(each MES order occupies its whole planned day).',
    )
    planned_qty = fields.Float(string='Planned Quantity', required=True, tracking=True)
    x_side = fields.Selection(
        SIDE_SELECTION,
        string='Production Side', required=True, default='single',
        index=True, tracking=True,
        help='Board side this order produces. Over-scheduling is checked per '
             'side: Top and Bottom may each cover the full MO quantity. '
             'Single-sided products are fixed to Single.',
    )
    picked_qty = fields.Float(
        string='Picked Quantity', compute='_compute_picked_qty', store=True,
        tracking=True,
        help='Finished-unit quantity accumulated from done material pickings, '
             'plus units covered by line-side claims (no requisition).',
    )
    x_line_side_claim_qty = fields.Float(
        string='Line-side Claimed Units', default=0.0, copy=False,
        tracking=True,
        help='Finished units covered purely by claiming free line-side stock '
             '(no requisition generated because every component was already on '
             'the line side). Counts as picked for the cap and the online gate.',
    )
    x_over_pick_count = fields.Integer(
        string='Over-pick Count', compute='_compute_x_over_picked_qty',
        store=True, tracking=True,
        help='Number of done supplement (over-pick) pickings. Supplements '
             'are line-based: each picking carries only the components and '
             'quantities that were explicitly requested.',
    )
    produced_qty = fields.Float(
        string='Produced Quantity', compute='_compute_execution_qty',
        help='Mirror of the output quantity, kept in step with the order '
             'figures (read-time aggregate).',
    )
    state = fields.Selection(
        [('released', 'Released'),
         ('picked', 'Picked'),
         ('in_progress', 'In Progress'),
         ('done', 'Done'),
         ('cancelled', 'Cancelled')],
        string='State', default='released', required=True, tracking=True,
        copy=False, index=True,
    )
    picking_ids = fields.One2many(
        'stock.picking', 'x_mes_order_id', string='Material Pickings',
    )
    picking_count = fields.Integer(compute='_compute_picking_count')
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, index=True,
    )
    active = fields.Boolean(default=True)
    # ------------------------------------------------------------------
    # route execution (过站 / 报工)
    # ------------------------------------------------------------------
    x_manage_mode = fields.Selection(
        [('station', 'Station Tracking'), ('report', 'Operation Reporting')],
        string='Management Mode', default='station', required=True,
        help='Station: SNs enter/leave each operation one by one.\n'
             'Report: operations are reported by quantity, no SN tracking.\n'
             'Locked once the order goes online.',
    )
    x_is_dual_side_non_final = fields.Boolean(
        string='Dual-Sided Non-Final Side',
        compute='_compute_x_is_dual_side_non_final',
        help='True when this order is a T-side (non-final) order of a '
             'dual-sided product: it closes without stock receipt (the '
             'paired B-side order does the final completion). Controls the '
             '"Close" vs "Complete" button visibility.',
    )

    @api.depends('x_side', 'product_id.x_board_side')
    def _compute_x_is_dual_side_non_final(self):
        for order in self:
            order.x_is_dual_side_non_final = (
                order.product_id.x_board_side == 'double'
                and order.x_side == 'top'
            )
    x_online_date = fields.Datetime(
        string='Online Since', readonly=True, copy=False,
        help='Set by the "Go Online" action. SNs may only be fed in after it.',
    )
    x_online_log_ids = fields.One2many(
        'sn.wsd.mes.order.log', 'mes_order_id', string='Online Log',
    )
    # 冗余车间（来自产线）：在线制令单等列表直接展示/分组
    x_workshop_id = fields.Many2one(
        'sn.mrp.workshop', related='production_line_id.workshop_id',
        string='Workshop', store=True, index=True,
    )
    x_online_by = fields.Many2one(
        'res.users', string='Online By', compute='_compute_x_online_by',
        help='User of the latest "go online" log line.')

    x_mes_route_id = fields.Many2one(
        'sn.wsd.mes.order.route', string='MES Route', readonly=True, copy=False,
        index=True, ondelete='set null',
    )
    # Counter configuration (private route snapshot) — editable on the order
    # form; the server validates targets against the private graph on save.
    x_daily_input_operation_id = fields.Many2one(
        related='x_mes_route_id.x_daily_input_operation_id', readonly=False,
        string='制令单投入工序')
    x_daily_output_operation_id = fields.Many2one(
        related='x_mes_route_id.x_daily_output_operation_id', readonly=False,
        string='制令单产出工序')
    x_material_operation_id = fields.Many2one(
        related='x_mes_route_id.x_material_operation_id', readonly=False,
        string='物料关联工序')
    x_workorder_input_operation_id = fields.Many2one(
        related='x_mes_route_id.x_workorder_input_operation_id', readonly=False,
        string='工单投入工序')
    x_aging_start_operation_id = fields.Many2one(
        related='x_mes_route_id.x_aging_start_operation_id', readonly=False,
        string='老化开始工序')
    x_aging_end_operation_id = fields.Many2one(
        related='x_mes_route_id.x_aging_end_operation_id', readonly=False,
        string='老化结束工序')
    # Execution quantities (event-driven stored computes, always consistent
    # with the history/wip/report rows written by the very same transaction):
    # station mode counts SNs at the counter operations, report mode sums
    # the reported quantity there. Counters not configured -> stays 0.
    sn_history_ids = fields.One2many(
        'sn.wsd.serial.operation.history', 'mes_order_id',
    )
    sn_wip_ids = fields.One2many(
        'sn.wsd.serial.wip', 'mes_order_id',
    )
    sn_report_ids = fields.One2many(
        'sn.wsd.mes.operation.report', 'mes_order_id',
    )
    # Execution quantities (read-time aggregates): a station pass writes only
    # its own history/wip row, so parallel scans on one order never rewrite a
    # shared row (the previous stored computes did, and Odoo's REPEATABLE READ
    # turned that into SerializationFailure under concurrent scans). Pivot and
    # graph reporting reads the SQL view sn.wsd.mes.order.stats instead.
    x_input_qty = fields.Float(
        string='投入数量', compute='_compute_execution_qty',
        help='SNs fed into this order at the daily input operation '
             '(counted on entry); reported quantity in report mode.',
    )
    x_output_qty = fields.Float(
        string='产出数量', compute='_compute_execution_qty',
        help='SNs that left the daily output operation with result OK; '
             'reported quantity in report mode.',
    )
    x_workorder_input_qty = fields.Float(
        string='工单投入数量', compute='_compute_execution_qty',
        help='SNs that passed the work-order input operation; reported '
             'quantity in report mode.',
    )
    x_done_qty = fields.Float(
        string='完工入库数量', copy=False,
        help='Accumulated quantity received through completion receipts. '
             'The order turns Done once this reaches the output quantity.',
    )
    x_done_date = fields.Datetime(string='最后完工时间', copy=False, readonly=True)
    x_partner_id = fields.Many2one(
        'res.partner', string='客户', compute='_compute_x_partner', store=True,
        help='Customer resolved from the source sales order of the '
             'manufacturing order (empty for stock orders).',
    )
    # --- 进度带 / 追溯 / 配对单（表单一眼区） ------------------------------
    x_progress_rate = fields.Float(
        string='进度', compute='_compute_progress_band',
        help='完成比例（0-100）：单面/最终面按 完工入库÷排产，双面板 T 面'
             '（无入库收货）按 产出÷排产。',
    )
    x_yield_total = fields.Float(
        string='良率', compute='_compute_progress_band',
        help='工序数量合计口径：完成 ÷ (完成+不良+报废)。',
    )
    x_sn_count = fields.Integer(
        string='投入 SN 数', compute='_compute_sn_counts',
        help='本制令单已投板的 SN 台数（过站历史 + 当前在制去重）。',
    )
    x_sn_wip_count = fields.Integer(
        string='在制 SN 数', compute='_compute_sn_counts',
        help='当前停在本制令单某道工序的 SN 台数。',
    )
    x_paired_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='配对制令单',
        compute='_compute_x_paired_order_id',
        help='同一制造订单对侧面的制令单（双面板产品）：本面完工的板子'
             '流向该单继续生产。',
    )
    x_picking_net_qty = fields.Float(
        string='单据净台数', compute='_compute_picking_net_qty',
        help='关联单据台数合计（已取消单据不计入）。',
    )

    @api.depends('production_id')
    def _compute_x_partner(self):
        for order in self:
            partner = self.env['res.partner']
            mo = order.production_id
            if 'procurement_group_id' in mo._fields:
                group = mo.procurement_group_id
                # sale_order_id only exists when sale_stock is installed
                if group and 'sale_order_id' in group._fields:
                    partner = group.sale_order_id.partner_id
            if not partner and mo.origin:
                so = self.env['sale.order'].sudo().search(
                    [('name', '=', mo.origin)], limit=1)
                partner = so.partner_id
            order.x_partner_id = partner

    @api.depends(
        'planned_qty', 'x_done_qty', 'produced_qty', 'x_is_dual_side_non_final',
        'x_manage_mode',
        'x_route_operation_ids.x_ok_qty', 'x_route_operation_ids.x_ng_qty',
        'x_route_operation_ids.x_scrap_qty',
        'x_route_operation_ids.x_reported_ok_qty',
        'x_route_operation_ids.x_reported_ng_qty',
        'x_route_operation_ids.x_reported_scrap_qty',
    )
    def _compute_progress_band(self):
        for order in self:
            done = (order.produced_qty if order.x_is_dual_side_non_final
                    else order.x_done_qty)
            order.x_progress_rate = (
                done / order.planned_qty * 100.0 if order.planned_qty else 0.0)
            ops = order.x_route_operation_ids
            if order.x_manage_mode == 'report':
                ok = sum(ops.mapped('x_reported_ok_qty'))
                total = (ok + sum(ops.mapped('x_reported_ng_qty'))
                         + sum(ops.mapped('x_reported_scrap_qty')))
            else:
                ok = sum(ops.mapped('x_ok_qty'))
                total = (ok + sum(ops.mapped('x_ng_qty'))
                         + sum(ops.mapped('x_scrap_qty')))
            order.x_yield_total = ok / total if total else 0.0

    @api.depends('sn_history_ids.serial_identity_id',
                 'sn_wip_ids.serial_identity_id')
    def _compute_sn_counts(self):
        for order in self:
            fed = set(order.sn_history_ids.mapped('serial_identity_id').ids)
            fed |= set(order.sn_wip_ids.mapped('serial_identity_id').ids)
            order.x_sn_count = len(fed)
            order.x_sn_wip_count = len(order.sn_wip_ids)

    @api.depends('production_id', 'x_side', 'state')
    def _compute_x_paired_order_id(self):
        for order in self:
            order.x_paired_order_id = False
            if order.x_side in ('top', 'bottom') and order.production_id:
                other = 'bottom' if order.x_side == 'top' else 'top'
                order.x_paired_order_id = self.search([
                    ('production_id', '=', order.production_id.id),
                    ('x_side', '=', other),
                    ('state', '!=', 'cancelled'),
                ], limit=1)

    @api.depends('picking_ids.x_mes_order_qty', 'picking_ids.state')
    def _compute_picking_net_qty(self):
        for order in self:
            order.x_picking_net_qty = sum(
                order.picking_ids
                .filtered(lambda p: p.state != 'cancel')
                .mapped('x_mes_order_qty'))

    x_route_operation_ids = fields.One2many(
        'sn.wsd.mes.order.route.operation', 'mes_order_id',
        string='工序数量',
        help='Read-only per-operation counters mirroring the flow canvas.',
    )

    @api.depends(
        'x_manage_mode',
        'x_mes_route_id.x_daily_input_operation_id',
        'x_mes_route_id.x_daily_output_operation_id',
        'x_mes_route_id.x_workorder_input_operation_id',
        'sn_history_ids.route_operation_id', 'sn_history_ids.result',
        'sn_wip_ids.route_operation_id',
        'sn_report_ids.route_operation_id',
        'sn_report_ids.qty_ok', 'sn_report_ids.qty_ng', 'sn_report_ids.qty_scrap',
    )
    def _compute_execution_qty(self):
        """Order figures taken from the read-time counters of its counter
        operations.

        One batched aggregation covers the whole recordset (see
        ``_pass_stats``): a page of orders costs a handful of grouped queries
        instead of one history traversal per order.
        """
        RouteOp = self.env['sn.wsd.mes.order.route.operation']
        op_ids = set()
        for order in self:
            route = order.x_mes_route_id
            for op in (route.x_daily_input_operation_id,
                       route.x_daily_output_operation_id,
                       route.x_workorder_input_operation_id):
                if op:
                    op_ids.add(op.id)
        stats = RouteOp.browse(list(op_ids))._pass_stats() if op_ids else {}

        def _stat(op):
            return stats.get(op.id) if op else None

        for order in self:
            route = order.x_mes_route_id
            if order.x_manage_mode == 'report':
                def _reported(op):
                    data = _stat(op)
                    return (data['rep_ok'] + data['rep_ng'] + data['rep_scrap']
                            ) if data else 0.0

                def _ok(op):
                    data = _stat(op)
                    return data['rep_ok'] if data else 0.0
                order.x_input_qty = _reported(route.x_daily_input_operation_id)
                order.x_output_qty = _ok(route.x_daily_output_operation_id)
                order.x_workorder_input_qty = _reported(
                    route.x_workorder_input_operation_id)
            else:
                def _entered(op):
                    data = _stat(op)
                    return data['entered'] if data else 0

                def _ok(op):
                    data = _stat(op)
                    return data['ok'] if data else 0
                order.x_input_qty = _entered(route.x_daily_input_operation_id)
                order.x_output_qty = _ok(route.x_daily_output_operation_id)
                order.x_workorder_input_qty = _entered(
                    route.x_workorder_input_operation_id)
            order.produced_qty = order.x_output_qty

    _mes_order_name_uniq = models.Constraint(
        'unique(production_id, name)',
        'The MES order reference must be unique per manufacturing order.',
    )

    # ------------------------------------------------------------------
    # scheduling rules -- the server-side truth (架构设计 3.1):
    # whole units, active line, no over-scheduling (per side), under-
    # scheduling allowed. Sides are independent: a full Top side never
    # blocks scheduling the Bottom side of the same MO.
    # ------------------------------------------------------------------
    @api.constrains('production_id', 'production_line_id', 'planned_qty', 'state', 'x_side')
    def _check_scheduling_rules(self):
        for order in self:
            if order.state == 'cancelled' or not order.production_id:
                continue
            if order.planned_qty <= 0:
                raise ValidationError(_('The scheduled quantity must be greater than 0.'))
            if order.planned_qty != int(order.planned_qty):
                raise ValidationError(_('The scheduled quantity must be a whole number of units.'))
            if order.production_line_id and not order.production_line_id.active:
                raise ValidationError(_(
                    'Production line %(line)s is disabled and cannot be scheduled.',
                    line=order.production_line_id.display_name,
                ))
            mo = order.production_id
            siblings = self.search([
                ('production_id', '=', mo.id),
                ('state', '!=', 'cancelled'),
                ('x_side', '=', order.x_side),
            ])
            total = sum(siblings.mapped('planned_qty'))
            if total > mo.product_qty + 0.0001:
                already = total - order.planned_qty
                raise ValidationError(_(
                    'Over-scheduling: the total %(side)s-side scheduled quantity '
                    'of %(mo)s (%(total)s) would exceed its quantity (%(mo_qty)s). '
                    'Remaining schedulable on this side: %(remaining)s.',
                    side=_(SIDE_LABELS[order.x_side]), mo=mo.display_name,
                    total=total, mo_qty=mo.product_qty,
                    remaining=max(mo.product_qty - already, 0.0),
                ))

    # ------------------------------------------------------------------
    # the MES order side must match the product's declared board side type;
    # drawing products must declare one at all (the route snapshot raises
    # the same rule inside create, this covers later writes)
    # ------------------------------------------------------------------
    @api.constrains('x_side', 'product_id')
    def _check_side_matches_board(self):
        for order in self:
            board = order.product_id.x_board_side
            if order.product_id.default_code and not board:
                raise ValidationError(_(
                    'Product %(product)s has a drawing number but no board '
                    'side type declared. Declare it on the product before '
                    'scheduling.', product=order.product_id.display_name))
            if board == 'single' and order.x_side != 'single':
                raise ValidationError(_(
                    'Product %(product)s is a single-sided board; its MES orders '
                    'must stay on the Single side.', product=order.product_id.display_name))
            if board == 'double' and order.x_side not in ('top', 'bottom'):
                raise ValidationError(_(
                    'Product %(product)s is a double-sided board; its MES orders '
                    'must run on the Top (T) or Bottom (B) side.',
                    product=order.product_id.display_name))

    # ------------------------------------------------------------------
    # Gantt stop bound: an order occupies its whole planned day
    # ------------------------------------------------------------------
    @api.depends('date_plan')
    def _compute_date_plan_end(self):
        for order in self:
            order.x_date_plan_end = order.date_plan and order.date_plan + timedelta(days=1)

    # ------------------------------------------------------------------
    # picked_qty = accumulated finished units covered by done pickings
    # ------------------------------------------------------------------
    @api.depends('picking_ids.x_mes_order_qty', 'picking_ids.state',
                 'picking_ids.x_is_over_pick', 'x_line_side_claim_qty')
    def _compute_picked_qty(self):
        for order in self:
            # 净领口径（mes-picking-lifecycle R2/R3）：退货单的台数为负数，
            # 直接求和即净额；超领单走单独台账，不计入；未验证/取消不参与。
            # 只认领料/退料两类作业——完工入库单（FR）虽挂在制令单上且台数
            # 为正，但那是产出不是领料，计入会把已领顶到排产之上。
            # 纯线边划归（全部组件由线边空闲量覆盖、未生成领料单）按划归
            # 台数计入，否则领满判断与上线闸对这类单永远不成立
            # （line-side-material-claim）。
            def _is_issue_or_return(p):
                wh = p.picking_type_id.warehouse_id
                return p.picking_type_id in (
                    wh.picking_type_issue_id | wh.picking_type_return_id)
            done = order.picking_ids.filtered(
                lambda p: p.state == 'done' and not p.x_is_over_pick
                and _is_issue_or_return(p))
            order.picked_qty = (sum(done.mapped('x_mes_order_qty'))
                                + (order.x_line_side_claim_qty or 0.0))

    def _mes_covered_qty(self):
        """已覆盖台数（2026-12-01 口径变更：草稿领料单也占额度）。

        = 未作废领料/退料单的净台数（含未验证）+ 线边划归台数。台数封顶
        与领料剩余量读这个数；``picked_qty``（已过账净领）仍服务于退料
        上限、领满转态等已过账口径的场景，两者不混用。
        """
        self.ensure_one()

        def _is_issue_or_return(p):
            wh = p.picking_type_id.warehouse_id
            return p.picking_type_id in (
                wh.picking_type_issue_id | wh.picking_type_return_id)
        open_issue = self.picking_ids.filtered(
            lambda p: p.state != 'cancel' and not p.x_is_over_pick
            and _is_issue_or_return(p))
        return (sum(open_issue.mapped('x_mes_order_qty'))
                + (self.x_line_side_claim_qty or 0.0))

    @api.depends('picking_ids.state', 'picking_ids.x_is_over_pick')
    def _compute_x_over_picked_qty(self):
        # 补料（挑料）口径：明细账=WH/OP 单的行本身（料×数量），单头只数
        # 补料单数；台数概念不适用于补料
        for order in self:
            order.x_over_pick_count = len(order.picking_ids.filtered(
                lambda p: p.state == 'done' and p.x_is_over_pick))

    # ------------------------------------------------------------------
    # reference = MO name + per-MO sequence, with a row lock to avoid races
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        rule_env = self.env['sn.code.rule']
        # Per-MO counters: scan existing names once per MO (sudo bypasses
        # workshop record rules, active_test=False keeps archived orders in
        # the scan), then hand out max numeric tail + 1 with an in-memory
        # increment so a same-batch multi-line create cannot collide. No
        # count-based numbering: deleting or archiving an order must never
        # reissue or shift a number.
        mo_next_seq = {}
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                # coding rule first (mes-coding-rule batch 2); fallback to
                # the MO-based numbering when no rule is configured
                proxy = self.new(dict(vals, company_id=vals.get(
                    'company_id', self.env.company.id)))
                rule = rule_env._find_rule(proxy)
                if rule:
                    vals['name'] = rule.render(proxy)
                    continue
                mo_id = vals.get('production_id')
                if mo_id:
                    if mo_id not in mo_next_seq:
                        self.env.cr.execute(
                            'SELECT id FROM mrp_production '
                            'WHERE id = %s FOR UPDATE', [mo_id])
                        mo = self.env['mrp.production'].browse(mo_id)
                        prefix = '%s-' % (mo.name or 'MO')
                        max_seq = 0
                        orders = self.sudo().with_context(
                            active_test=False).search(
                            [('production_id', '=', mo_id)])
                        for name in orders.mapped('name'):
                            if not name or not name.startswith(prefix):
                                continue
                            tail = name[len(prefix):]
                            if tail.isdigit():
                                max_seq = max(max_seq, int(tail))
                        mo_next_seq[mo_id] = (mo, max_seq + 1)
                    mo, seq = mo_next_seq[mo_id]
                    vals['name'] = '%s-%d' % (mo.name or 'MO', seq)
                    mo_next_seq[mo_id] = (mo, seq + 1)
                else:
                    vals['name'] = _('New')
        orders = super().create(vals_list)
        # Route materialization: every MES order carries its own private
        # route from birth (fails hard when the drawing has no live route).
        orders._setup_route()
        return orders

    # ------------------------------------------------------------------
    # already-released orders are immutable except via cancel+reschedule (PRD R5)
    # ------------------------------------------------------------------
    def write(self, vals):
        # Only lifecycle fields may move; core scheduling fields (MO/line/
        # date/qty/side) are frozen once released.
        frozen = {'production_id', 'production_line_id', 'date_plan', 'planned_qty', 'x_side'}
        if frozen.intersection(vals):
            for order in self:
                if order.state not in ('cancelled',) and order.id:
                    raise ValidationError(_(
                        'MES order %(name)s is already released; cancel it and '
                        'reschedule instead of editing it.', name=order.name,
                    ))
        if 'x_manage_mode' in vals:
            for order in self:
                if order.x_online_date:
                    raise ValidationError(_(
                        'MES order %(name)s is already online; its management '
                        'mode can no longer be changed.', name=order.name))
        return super().write(vals)

    # ------------------------------------------------------------------
    # route lifecycle: setup / online / sync from the common route
    # ------------------------------------------------------------------
    def _setup_route(self):
        MesRoute = self.env['sn.wsd.mes.order.route']
        for order in self:
            if order.x_mes_route_id:
                continue
            order.x_mes_route_id = MesRoute._build_from_common(order).id

    def action_online(self):
        """Put the order online: SN feeding is allowed from this moment on,
        the mode is locked and the common route stops auto-syncing in.
        One online order per line: when the line is occupied the confirm
        wizard names the occupying order(s); confirming replaces them."""
        self.ensure_one()
        if self.x_online_date:
            raise ValidationError(_(
                'MES order %(name)s is already online.', name=self.name))
        if self.state == 'cancelled':
            raise ValidationError(_(
                'MES order %(name)s is cancelled and cannot go online.',
                name=self.name))
        # 排产→领料→上线：领料不可跳过（mes-picking-lifecycle R1），
        # 存在任何未取消领料单即视为"领过"，宽松口径防误拦；
        # 纯线边划归不生成领料单，按划归台数同样视为领过
        # （line-side-material-claim）
        if not self.picking_ids.filtered(lambda p: p.state != 'cancel') \
                and not self.x_line_side_claim_qty:
            raise ValidationError(_(
                'MES order %(name)s has no material requisition yet; '
                'issue material before going online.', name=self.name))
        occupying = self.search([
            ('production_line_id', '=', self.production_line_id.id),
            ('id', '!=', self.id),
            ('state', 'not in', ('cancelled', 'done')),
            ('x_online_date', '!=', False),
        ])
        if occupying:
            # 一条产线一在线单：弹确认向导（指明占用者），确认后顶替
            return {
                'type': 'ir.actions.act_window',
                'name': _('Go Online'),
                'res_model': 'sn.wsd.mes.online.confirm',
                'view_mode': 'form',
                'target': 'new',
                'context': {
                    'default_mes_order_id': self.id,
                    'default_occupying_ids': [(6, 0, occupying.ids)],
                },
            }
        return self._apply_online(occupying)

    def _apply_online(self, occupying):
        """实际置位：占用单下线（顶替）→ 在线标记/状态推进/日志。"""
        self.ensure_one()
        if occupying:
            occupying.action_offline()
        self.x_online_date = fields.Datetime.now()
        # 正常业务序（排产→领料→上线）走完的单停在 picked：
        # 上线即投产，released/picked 都转入 in_progress，否则
        # action_complete 的 in_progress 门槛会把正规流程卡死
        if self.state in ('released', 'picked'):
            self.state = 'in_progress'
        self.env['sn.wsd.mes.order.log'].create(
            {'mes_order_id': self.id, 'action': 'online'})

    def action_offline(self):
        """Take the order offline: feeding NEW SNs at start operations
        stops from this moment on. Boards already in progress stay bound
        to this order and keep flowing until they leave the end operation
        (产出不需要在线); a log line keeps who/when."""
        for order in self:
            if not order.x_online_date:
                raise ValidationError(_(
                    'MES order %(name)s is not online.', name=order.name))
            order.x_online_date = False
            self.env['sn.wsd.mes.order.log'].create(
                {'mes_order_id': order.id, 'action': 'offline'})


    def _compute_x_online_by(self):
        # the log is ordered date desc: the first online line is the latest
        Log = self.env['sn.wsd.mes.order.log']
        for order in self:
            order.x_online_by = Log.search([
                ('mes_order_id', '=', order.id),
                ('action', '=', 'online'),
            ], limit=1).user_id

    def action_sync_route(self):
        """Re-sync the private route from the current common route.

        Only allowed before going online; rows with execution records are
        frozen inside the sync itself. Accepting the common version resets
        the customized flag (the order follows the common route again)."""
        blocked = self.filtered(lambda o: o.x_online_date)
        if blocked:
            raise ValidationError(_(
                'MES order %(name)s is in production; the common route can no '
                'longer be synced into it.', name=', '.join(blocked.mapped('name'))))
        for order in self:
            route, graph = order.x_mes_route_id._resolve_common_route(order)
            order.x_mes_route_id._apply_graph(graph, route)
            order.x_mes_route_id.is_customized = False

    def action_save_route_graph(self, graph):
        """Local edit of the private route (from the order's flow editor).

        Edits only the private tables — the common route is never touched.
        Cancelled/done orders are read-only."""
        blocked = self.filtered(lambda o: o.state in ('cancelled', 'done'))
        if blocked:
            raise ValidationError(_(
                'MES order %(name)s is closed; its route can no longer be '
                'edited.', name=', '.join(blocked.mapped('name'))))
        for order in self:
            if not order.x_mes_route_id:
                raise ValidationError(_(
                    'MES order %(name)s has no private route yet.', name=order.name))
            order.x_mes_route_id.save_route_graph(graph)
        return True

    def get_route_canvas(self):
        """One-shot payload for the embedded flow editor:
        graph + per-node execution state + frozen row ids + editability."""
        self.ensure_one()
        order = self
        mr = order.x_mes_route_id
        if not mr:
            return {'graph': {'nodes': [], 'edges': []}, 'states': {},
                    'frozen_ids': [], 'editable': False, 'reason': 'no-route'}
        frozen_ids = mr.operation_ids._has_execution_records().ids
        editable = order.state not in ('cancelled', 'done')
        return {
            'graph': mr.get_route_graph(),
            'states': mr._execution_state_map(),
            'frozen_ids': frozen_ids,
            'editable': editable,
            'is_customized': mr.is_customized,
        }

    # ------------------------------------------------------------------
    # execution: reachability / station mode / report mode
    # ------------------------------------------------------------------
    def get_reachable_operations(self, serial_identity=None):
        """Operations currently enterable/reportable.

        station mode: pass the SN; report mode: omit it."""
        self.ensure_one()
        # no online gate here: going online only gates *feeding* new SNs at
        # start operations -- boards already fed keep flowing (and reporting
        # keeps running) after the order goes offline
        ops = self.x_mes_route_id.operation_ids
        return ops._reachable_operations(self, serial_identity)

    # ------------------------------------------------------------------
    # station entry by work center (the field-facing interface)
    # ------------------------------------------------------------------
    def _station_successors(self, route_operation):
        """Direct successors of a route operation on this order's route.

        Used by the one-scan pass kernel: after an operation completes a
        board with OK, the board is auto-parked at the next station when
        exactly one successor exists (a fork cannot auto-route -- the
        branch station's own scan picks the board up)."""
        self.ensure_one()
        return self.x_mes_route_id.operation_ids.filtered(
            lambda r: route_operation in r.blocked_by_ids)

    def _find_live_order_for_workcenter(self, workcenter):
        """The online station-mode MES order running through this work center
        (the one live order whose route carries the work center's operation)."""
        if not workcenter or not workcenter.x_operation_id:
            return self.env['sn.wsd.mes.order']
        orders = self.search([
            ('state', 'not in', ('cancelled', 'done')),
            ('x_online_date', '!=', False),
            ('x_manage_mode', '=', 'station'),
        ]).filtered(lambda o: (
            not workcenter.x_production_line_id
            or o.production_line_id == workcenter.x_production_line_id))
        for order in orders:
            if order.x_mes_route_id.operation_ids.filtered(
                    lambda r: r.operation_id == workcenter.x_operation_id):
                return order
        return self.env['sn.wsd.mes.order']

    def serial_current_route_operations(self, serial_ids=None):
        """{serial_identity_id: latest history row on this order}.

        Strict one-scan-per-station keeps no parking rows around: a board's
        position is simply the operation of its last pass record (an
        in-progress row while an NG decision is still pending)."""
        self.ensure_one()
        History = self.env['sn.wsd.serial.operation.history']
        domain = [('mes_order_id', '=', self.id)]
        if serial_ids:
            domain.append(('serial_identity_id', 'in', list(serial_ids)))
        groups = History._read_group(
            domain, groupby=['serial_identity_id'], aggregates=['id:max'])
        latest = History.browse([group[1] for group in groups])
        return {row.serial_identity_id.id: row for row in latest}

    def _pass_scan_blocked(self, serial_identity, route_operation):
        """Hook: a user-facing reason to refuse this station scan before it
        is recorded (quality holds). Extended by sn_wsd_quality (first-article
        gate); the base order never blocks."""
        return False

    def pass_one_station(self, serial, workcenter, result='ok',
                         ng_defect=False, operator_code=False,
                         scrap_reason=False, equipment_code=False):
        """One scan = one station pass on the scanned work center.

        The board enters and leaves the operation the work center runs, in
        one transaction: the scanned station records its own verdict, nothing
        is parked at the successor and nothing is pulled from an earlier
        station. A board still in progress elsewhere is refused (strict
        one-scan-per-station: an operation can never be completed without
        being scanned). All existing gates ride on enter_station /
        leave_station, unchanged.

        ``equipment_code`` is an extension hook consumed by sn_wsd_device
        (device-pass-gate): when a caller carries an equipment code -- today
        only the device API does -- the device gate validates it (ledger
        existence, status, spot-check/maintenance due). Channels that
        report no code skip the gate entirely; the base kernel ignores it.

        Returns True when the SN left through an end operation with OK."""
        self.ensure_one()
        route_operation = self._resolve_route_operation(workcenter)
        serial_identity = self._resolve_serial_identity(
            serial, at_start=route_operation.x_allow_entry)
        Wip = self.env['sn.wsd.serial.wip']
        wip = Wip.search([
            ('serial_identity_id', '=', serial_identity.id)], limit=1)
        if wip and (wip.mes_order_id != self
                    or wip.route_operation_id != route_operation):
            raise ValidationError(_(
                'SN %(sn)s is in progress at operation %(op)s of order '
                '%(order)s; it must leave that station first.',
                sn=serial_identity.name,
                op=wip.route_operation_id.display_label,
                order=wip.mes_order_id.name))
        if not wip:
            blocked = self._pass_scan_blocked(serial_identity, route_operation)
            if blocked:
                raise ValidationError(blocked)
            self.scan_enter(serial_identity, workcenter)
        return self.leave_station(
            serial_identity, result, scrap_reason=scrap_reason,
            ng_defect=ng_defect, operator_code=operator_code,
            workcenter=workcenter)

    def _resolve_route_operation(self, workcenter):
        """Map a work center onto the private-route row of this order.

        Chain: workcenter.x_operation_id -> the unique route row carrying
        that standard operation. Workshop must match the order's line."""
        self.ensure_one()
        if not workcenter or not workcenter.active:
            raise ValidationError(_(
                'Work center %(wc)s is disabled.',
                wc=workcenter.display_name if workcenter else '-'))
        operation = workcenter.x_operation_id
        if not operation:
            raise ValidationError(_(
                'Work center %(wc)s is not linked to a standard operation.',
                wc=workcenter.display_name))
        workshop = self.production_line_id.workshop_id
        if workcenter.x_workshop_id != workshop:
            raise ValidationError(_(
                'Work center %(wc)s belongs to workshop %(wc_shop)s, but MES '
                'order %(order)s runs in workshop %(order_shop)s.',
                wc=workcenter.display_name,
                wc_shop=workcenter.x_workshop_id.display_name or '-',
                order=self.name, order_shop=workshop.display_name or '-'))
        route_op = self.x_mes_route_id.operation_ids.filtered(
            lambda op: op.operation_id == operation)
        if not route_op:
            raise ValidationError(_(
                'Operation %(op)s (work center %(wc)s) is not part of the '
                'process route of MES order %(order)s.',
                op=operation.display_name, wc=workcenter.display_name,
                order=self.name))
        return route_op

    def _resolve_serial_identity(self, sn, at_start):
        """SN by name: auto-registered at start operations, must exist later."""
        Serial = self.env['sn.wsd.serial.identity']
        if isinstance(sn, models.BaseModel):
            return sn
        sn_name = (sn or '').strip()
        if not sn_name:
            raise ValidationError(_('Physical SN is required.'))
        if at_start:
            return Serial.sudo().get_or_create(
                sn_name, self.company_id, origin_type='manual')
        serial = Serial.search([
            ('name', '=', sn_name),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not serial:
            raise ValidationError(_(
                'SN %(sn)s is unknown; SNs register themselves when they '
                'enter a start operation.', sn=sn_name))
        return serial

    def scan_enter(self, sn, workcenter):
        """Field-facing station entry: SN + work center.

        The start operation additionally requires the work center to sit on
        the order's own production line. Writes run as sudo so shop-floor
        operators only need read access."""
        self.ensure_one()
        route_operation = self._resolve_route_operation(workcenter)
        if route_operation.x_allow_entry \
                and workcenter.x_production_line_id != self.production_line_id:
            raise ValidationError(_(
                'The work center of a start operation must sit on the '
                'production line of the MES order: %(wc)s is on %(wc_line)s, '
                'order %(order)s runs on %(order_line)s.',
                wc=workcenter.display_name,
                wc_line=workcenter.x_production_line_id.display_name or '-',
                order=self.name,
                order_line=self.production_line_id.display_name or '-'))
        serial = self._resolve_serial_identity(
            sn, at_start=route_operation.x_allow_entry)
        self.enter_station(serial, route_operation, workcenter=workcenter)
        return serial

    def enter_station(self, serial_identity, route_operation, workcenter=False):
        """Station mode: an SN enters an operation (its first station must be
        a start operation; later stations follow OR-reachability). The WIP
        row is written together with an in_progress history row -- the pass
        ledger is visible from the scan itself (pass-history-on-enter)."""
        self.ensure_one()
        # SN format gate (user rule 2026-11-09): a standard SN is 12 digits
        # whose head digit is 1 or 2. Every channel funnels its entry scans
        # through here (terminal / PDA / device API / batch pass), so the
        # gate rejects a wrong barcode scanned as SN once for all of them.
        # Nameplate scans resolve to their machine SN before the kernel on
        # the device API, so the nameplate code itself never reaches this.
        if not STANDARD_SN_RE.match(serial_identity.name or ''):
            raise ValidationError(_(
                'SN %s is not in the standard format: 12 digits starting '
                'with 1 or 2.', serial_identity.name))
        if self.x_manage_mode != 'station':
            raise ValidationError(_(
                'MES order %(name)s is managed by operation reporting; SN '
                'station tracking is not available.', name=self.name))
        if route_operation.x_allow_entry and not self.x_online_date:
            # feeding a new SN into a start operation requires the order to
            # be online; boards already in flow keep moving between stations
            raise ValidationError(_(
                'MES order %(name)s is offline: new SNs cannot be fed in. '
                'Boards already in progress keep flowing until they leave '
                'the end operation.', name=self.name))
        Wip = self.env['sn.wsd.serial.wip']
        current = Wip.search([('serial_identity_id', '=', serial_identity.id)], limit=1)
        if current:
            raise ValidationError(_(
                'SN %(sn)s is in progress at operation %(op)s of order '
                '%(order)s; it must leave that station first.',
                sn=serial_identity.name,
                op=current.route_operation_id.display_label,
                order=current.mes_order_id.name))
        History = self.env['sn.wsd.serial.operation.history']
        walked = History.search([
            ('serial_identity_id', '=', serial_identity.id),
            ('mes_order_id', '=', self.id),
        ])
        finished = walked.filtered(
            lambda h: h.result == 'ok' and h.route_operation_id.x_allow_exit)
        if finished:
            raise ValidationError(_(
                'SN %(sn)s already left MES order %(order)s through end '
                'operation %(op)s; it cannot be fed into this order again.',
                sn=serial_identity.name, order=self.name,
                op=finished[0].route_operation_id.display_label))
        scrapped = walked.filtered(lambda h: h.result == 'scrap')
        if scrapped:
            raise ValidationError(_(
                'SN %(sn)s was scrapped at operation %(op)s of MES order '
                '%(order)s; it cannot be fed into this order again.',
                sn=serial_identity.name, order=self.name,
                op=scrapped[0].route_operation_id.display_label))
        # an SN stays bound to the order it was first fed into until it
        # leaves that order through an end operation (产出解绑)
        other_histories = History.search([
            ('serial_identity_id', '=', serial_identity.id),
        ]).filtered(lambda h: h.mes_order_id != self)
        for bound_order in other_histories.mapped('mes_order_id'):
            left_through_exit = History.search([
                ('serial_identity_id', '=', serial_identity.id),
                ('mes_order_id', '=', bound_order.id),
                ('result', '=', 'ok'),
            ]).filtered(lambda h: h.route_operation_id.x_allow_exit)
            if not left_through_exit:
                raise ValidationError(_(
                    'SN %(sn)s is still bound to MES order %(order)s; it '
                    'must leave that order through its end operation before '
                    'being fed into another one.',
                    sn=serial_identity.name, order=bound_order.name))
        # 过站次数上限：OK 与 NG 各占一次（测试工序复测口径）；截断点由
        # sn_wsd_repair 注入（最新已关维修单的关单时间，之前的行不计=清零
        # 重满）。尾站（结束/产出工序）固定一次，优先于工序配置。在制行
        # （in_progress）out_date 为空，不计次数也不参与截断比较。
        cutoff = self.env.context.get('sn_wsd_pass_cutoff')
        passes = walked.filtered(
            lambda h: h.route_operation_id == route_operation
            and h.result in ('ok', 'ng')
            and (not cutoff or (h.out_date and h.out_date > cutoff)))
        cap = 1 if route_operation.x_allow_exit \
            else route_operation.operation_id.x_max_test_count
        # 回流凭证（oqc-ng-disposition）豁免次数上限：OQC 拨回重走的板
        # 重进各工序（含复检的质检工序）不算复测占用——凭证在板重新
        # 通过质检工序时关闭（sn_wsd_quality 关闭），豁免随之失效
        if len(passes) >= cap and not serial_identity.x_rework_inspection_id:
            raise ValidationError(_(
                'SN %(sn)s reached the pass limit (%(limit)s) of operation '
                '%(op)s; send it to repair.',
                sn=serial_identity.name, limit=cap,
                op=route_operation.display_label))
        if not walked and not route_operation.x_allow_entry:
            raise ValidationError(_(
                'SN %(sn)s has not entered MES order %(order)s yet; it must '
                'be fed in from a start operation (%(op)s is not one).',
                sn=serial_identity.name, order=self.name,
                op=route_operation.display_label))
        if not walked:
            # 投入台数上限：按 SN 去重的累计投入（历史行口径，报废占额，
            # 与报工配额同口径）不得超过排产数量。拦的只是"下一台新板"，
            # 已投入板的复测/维修回流（walked 非空）不受影响。
            fed_count = len(self.sn_history_ids.mapped('serial_identity_id'))
            if fed_count + 1 > self.planned_qty + 0.0001:
                raise ValidationError(_(
                    'Feeding SN %(sn)s would exceed the scheduled quantity '
                    'of MES order %(order)s: %(fed)s SNs have already been '
                    'fed in, the plan is %(planned)s.',
                    sn=serial_identity.name, order=self.name,
                    fed=fed_count, planned=self.planned_qty))
        # 维修回流目标（关单授权的进站种子）跳过可达性；其余按
        # "前驱在截断点后有 OK" 推进（无维修时截断点为空=全部历史）。
        seed_ids = self.env.context.get('sn_wsd_repair_seed_ids', [])
        if route_operation.id not in seed_ids:
            reachable = self.get_reachable_operations(serial_identity)
            if route_operation not in reachable:
                raise ValidationError(_(
                    'Operation %(op)s is not reachable for SN %(sn)s: none of its '
                    'predecessors %(preds)s is completed yet.',
                    op=route_operation.display_label, sn=serial_identity.name,
                    preds=', '.join(route_operation.blocked_by_ids.mapped('display_label')) or '-'))
        # 台账立行（pass-history-on-enter）：进站即写 in_progress 历史行，
        # 与 WIP 行同事务同生灭；出站（下一站接板或本站判定）回填该行。
        now = fields.Datetime.now()
        enter_vals = {
            'serial_identity_id': serial_identity.id,
            'mes_order_id': self.id,
            'route_operation_id': route_operation.id,
            'workcenter_id': workcenter.id if workcenter else False,
        }
        Wip.sudo().create(dict(enter_vals, in_date=now))
        self.env['sn.wsd.serial.operation.history'].sudo().create(
            dict(enter_vals, result='in_progress', in_date=now))

    def leave_station(self, serial_identity, result, scrap_reason=False,
                      ng_defect=False, operator_code=False, workcenter=False):
        """Station mode: an SN leaves its current station. The verdict is
        backfilled onto the in_progress history row born at its entry scan
        (no new row is created here).

        result: 'ok' counts as completed and unlocks the successors; 'ng'
        does not, but the SN may re-enter the operation until its retry
        limit (a defect code rides along via ng_defect and is stamped on
        the history row by sn_wsd_quality, which owns the comodel);
        'scrap' is terminal: the board is gone, its components are scrapped
        from the line side through a native scrap order and the SN is
        sealed for this order. Returns True when the SN left through an
        end operation with OK -- its flow on this order is finished.

        workcenter: the physical work center that actually processed the
        board at this station (device channels know it from the report).
        Stamped onto the backfilled row so the ledger records the real
        machine, superseding the auto-park placeholder written at entry
        (which is empty whenever the route operation carries no work
        center)."""
        self.ensure_one()
        if result not in ('ok', 'ng', 'scrap'):
            raise ValidationError(_(
                "Leave result must be 'ok', 'ng' or 'scrap'."))
        Wip = self.env['sn.wsd.serial.wip']
        wip = Wip.search([
            ('serial_identity_id', '=', serial_identity.id),
            ('mes_order_id', '=', self.id),
        ], limit=1)
        if not wip:
            raise ValidationError(_(
                'SN %(sn)s is not in progress on MES order %(order)s.',
                sn=serial_identity.name, order=self.name))
        route_operation = wip.route_operation_id
        if result == 'scrap':
            if not scrap_reason:
                raise ValidationError(_('Select a scrap reason.'))
            self._mes_scrap_components(route_operation, 1.0, scrap_reason)
        if not operator_code:
            employee = self.env.user.employee_id
            operator_code = (
                employee.barcode
                or (employee.user_id.login if employee.user_id else False))
        # 回填进站时立的 in_progress 行（pass-history-on-enter）：出站不是
        # 新建行，而是给既有行落判定。正常流程 enter 必立行，找不到即数据
        # 不一致——直接报错，不留自愈路径。
        History = self.env['sn.wsd.serial.operation.history'].sudo()
        pending = History.search([
            ('serial_identity_id', '=', serial_identity.id),
            ('mes_order_id', '=', self.id),
            ('result', '=', 'in_progress'),
        ], limit=1)
        if not pending:
            raise ValidationError(_(
                'SN %(sn)s has no in-progress pass row on MES order '
                '%(order)s; its station entry record is missing.',
                sn=serial_identity.name, order=self.name))
        pending.write(self._prepare_leave_history_vals(
            serial_identity, route_operation, wip, result,
            scrap_reason=scrap_reason, ng_defect=ng_defect,
            operator_code=operator_code, workcenter=workcenter))
        wip.sudo().unlink()
        # 一扫内核共用出口：T 面单全部流完时自动完结（含 T 面倒冲）
        self._mes_maybe_auto_close()
        return bool(result == 'ok' and route_operation.x_allow_exit)

    def _prepare_leave_history_vals(self, serial_identity, route_operation,
                                    wip, result, scrap_reason=False,
                                    ng_defect=False, operator_code=False,
                                    workcenter=False):
        """Vals backfilled onto the in-progress history row when the SN
        leaves the station (verdict, leave timestamp, operator). Extended
        by sn_wsd_quality to stamp the NG defect code (the comodel lives
        there)."""
        vals = {
            'result': result,
            'out_date': fields.Datetime.now(),
            'operator_code': operator_code or False,
        }
        if workcenter:
            vals['workcenter_id'] = workcenter.id
        return vals

    def action_clear_station_pass(self, serial_identity):
        """Clear all station-pass traces of an SN on this order (清除过站).

        Deletes every history row and the WIP row of ``serial_identity`` on
        this order, putting the SN back to "never fed in" (input/output
        counters are stored computes on those rows and recompute by
        themselves). Deliberately touches nothing else: FAI samples, SMT
        points, key-material counts, quality documents and repair gates
        stay as they are. Managers only; one audit row lands in
        ``sn.wsd.clear.pass.log`` (who/when/what). Returns the number of
        deleted history rows."""
        self.ensure_one()
        if isinstance(serial_identity, int):
            serial_identity = self.env['sn.wsd.serial.identity'].browse(
                serial_identity)
        if not self.env.user.has_group('mrp.group_mrp_manager'):
            raise ValidationError(_(
                'Only manufacturing managers can clear station passes.'))
        History = self.env['sn.wsd.serial.operation.history']
        Wip = self.env['sn.wsd.serial.wip']
        history = History.search([
            ('serial_identity_id', '=', serial_identity.id),
            ('mes_order_id', '=', self.id),
        ])
        wip = Wip.search([
            ('serial_identity_id', '=', serial_identity.id),
            ('mes_order_id', '=', self.id),
        ])
        if not history and not wip:
            raise ValidationError(_(
                'SN %(sn)s has no station-pass records on MES order '
                '%(order)s.', sn=serial_identity.name, order=self.name))
        cleared_count = len(history)
        history.sudo().unlink()
        wip.sudo().unlink()
        self.env['sn.wsd.clear.pass.log'].sudo().create({
            'mes_order_id': self.id,
            'serial_identity_id': serial_identity.id,
            'cleared_history_count': cleared_count,
            'cleared_wip': bool(wip),
            'company_id': self.company_id.id,
        })
        return cleared_count

    def report_operation_qty(self, route_operation, qty_ok, qty_ng=0.0,
                              qty_scrap=0.0, scrap_reason=False,
                              participant_vals=None, team_id=False):
        """Report mode: report one batch of an operation.

        报工即开工（report-offline，2026-09-01 用户规则）：报工不要求
        在线/上线；首笔报工把单据转入生产中（领料不可跳过，与上线硬闸
        同口径）。顺序锁为级联制：本工序累计（OK+报废）+ 本批（OK+报废）
        不得超过前置工序累计（OK+报废），多前置（OR-join）取最大；首工序
        只受配额约束。

        Quota rule: this batch (OK + NG + scrap) must fit into the plan
        remainder -- planned minus accumulated OK and scrap. NG is a pure
        statistic (reworked boards come back as a later OK report); scrap
        consumes the quota and generates native scrap orders per BOM
        component from the line side.

        Optional allocation arguments (report-daily-workbench): when
        participant_vals (a list of dicts with employee_id /
        performance_ratio / sequence) and/or team_id are passed, they are
        handed to the report-row hook _apply_report_allocation. The core
        model knows nothing about allocation -- the hook is a no-op here
        and sn_wsd_piece_rate implements it. Legacy callers (shop-floor
        terminal, scrap, repair) keep calling without them.

        Returns the newly created operation report row (report-daily-workbench;
        previously returned None)."""
        self.ensure_one()
        if self.x_manage_mode != 'report':
            raise ValidationError(_(
                'MES order %(name)s is managed by SN station tracking; '
                'operation reporting is not available.', name=self.name))
        if qty_ok < 0 or qty_ng < 0 or qty_scrap < 0:
            raise ValidationError(_('Reported quantities cannot be negative.'))
        batch = qty_ok + qty_ng + qty_scrap
        if batch <= 0:
            raise ValidationError(_('Report at least one positive quantity.'))
        if route_operation.mes_route_id != self.x_mes_route_id:
            raise ValidationError(_(
                'Operation %(op)s does not belong to the route of MES order '
                '%(order)s.', op=route_operation.display_label, order=self.name))
        Report = self.env['sn.wsd.mes.operation.report']
        accumulated = sum(
            Report.search([
                ('mes_order_id', '=', self.id),
                ('route_operation_id', '=', route_operation.id),
            ]).mapped(lambda r: r.qty_ok + r.qty_scrap))
        remaining = self.planned_qty - accumulated
        if batch > remaining + 0.0001:
            raise ValidationError(_(
                'Report exceeds the plan remainder: this batch of %(batch)s '
                'would exceed the remaining %(remaining)s of %(planned)s '
                '(NG does not consume quota; scrap and OK do).',
                batch=batch, remaining=max(remaining, 0.0),
                planned=self.planned_qty))
        predecessors = route_operation.blocked_by_ids
        if predecessors:
            def _effective(op):
                reports = op.report_ids
                return sum(reports.mapped(
                    lambda r: r.qty_ok + r.qty_scrap)) if reports else 0.0
            upstream_cap = max(_effective(p) for p in predecessors)
            if accumulated + qty_ok + qty_scrap > upstream_cap + 0.0001:
                raise ValidationError(_(
                    'Operation %(op)s: this report would exceed the '
                    'accumulated quantity of its predecessors (%(cap)s).',
                    op=route_operation.display_label, cap=upstream_cap))
        if self.state in ('released', 'picked'):
            # 首笔报工即开工；领料不可跳过（存在任何未取消领料单即算
            # "领过"，宽松口径防误拦——与 action_online 硬闸一致；
            # 纯线边划归按划归台数同样放行）
            if not self.picking_ids.filtered(lambda p: p.state != 'cancel') \
                    and not self.x_line_side_claim_qty:
                raise ValidationError(_(
                    'MES order %(name)s has no material requisition yet; '
                    'issue material before reporting.', name=self.name))
            self.state = 'in_progress'
        if qty_scrap > 0:
            if not scrap_reason:
                raise ValidationError(_('Select a scrap reason.'))
            self._mes_scrap_components(route_operation, qty_scrap, scrap_reason)
        report = Report.sudo().create({
            'mes_order_id': self.id,
            'route_operation_id': route_operation.id,
            'qty_ok': qty_ok,
            'qty_ng': qty_ng,
            'qty_scrap': qty_scrap,
        })
        if participant_vals or team_id:
            # optional allocation landing (report-daily-workbench): the
            # hook is defined on the report model and stays a no-op until
            # sn_wsd_piece_rate overrides it (participants + team)
            report._apply_report_allocation(participant_vals, team_id)
        return report

    def _mes_scrap_components(self, route_operation, qty_scrap, scrap_reason=False):
        """Scrap the BOM components of qty_scrap boards from the line side
        through native scrap orders (stock.scrap), validated immediately.

        Lot-tracked components are scrapped from the reels this order
        actually scanned online (consumption flows, each lot taking its
        net-flow share) -- never without a lot, which would drive a
        lot-tracked line-side quant negative. Untracked components (screws,
        standard parts) fall back to the BoM ratio; a tracked component
        without consumption flows is a hard stop, mirroring the completion
        backflush."""
        self.ensure_one()
        bom = self.production_id.bom_id
        if not bom or not bom.product_qty:
            raise ValidationError(_(
                'The manufacturing order of MES order %(order)s has no BoM; '
                'scrap cannot be reported without one.', order=self.name))
        line_side = self.production_line_id.workshop_id.component_location_id
        if not line_side:
            raise ValidationError(_(
                'Workshop %(ws)s has no line-side location configured; '
                'cannot scrap components of order %(order)s.',
                ws=self.production_line_id.workshop_id.display_name,
                order=self.name))
        Scrap = self.env['stock.scrap']

        def scrap_vals(product, lot, scrap_qty):
            vals = {
                'product_id': product.id,
                'product_uom_id': product.uom_id.id,
                'scrap_qty': scrap_qty,
                'location_id': line_side.id,
                'origin': self.name,
                'name': _('Operation scrap: %(op)s (%(reason)s)',
                          op=route_operation.display_label,
                          reason=scrap_reason.display_name),
                'x_scrap_reason_id': scrap_reason.id if scrap_reason else False,
                'company_id': self.company_id.id,
            }
            if lot:
                vals['lot_id'] = lot.id
            return vals

        # flow lots per product: the reels this order scanned online
        lots_by_product = {}
        for lot, net_qty in self._mes_flow_net_by_lot().items():
            if net_qty > 0.0001:
                lots_by_product.setdefault(lot.product_id.id, []).append((lot, net_qty))
        covered = set(lots_by_product)
        # 被替代主料 → 实际在机替代料的流水（报废落在替代料卷上）；
        # 覆盖判定走替代料规则（全局或命中本单）
        substitute_flows = {}
        if covered:
            flowed = self.env['product.product'].browse(covered)
            rules = self.env['sn.wsd.substitute.rule'].search([
                ('company_id', '=', self.company_id.id),
                ('substitute_product_id', 'in', flowed.ids),
                '|', ('scope', '=', 'all'), ('mes_order_ids', 'in', self.id),
            ])
            for rule in rules:
                substitute_flows.setdefault(
                    rule.original_product_id.id,
                    (rule.substitute_product_id,
                     lots_by_product[rule.substitute_product_id.id]),
                )
                covered.add(rule.original_product_id.id)

        # 份额源 = MO 组件（与领料/倒冲同源）；量按整张 MO 展开 × 报废比例
        mo_qty = self.production_id.product_qty or 0.0
        per_board = (qty_scrap / mo_qty) if mo_qty else 0.0
        scrap_side_moves = self.production_id.move_raw_ids.filtered(
            lambda m: m.state not in ('done', 'cancel'))
        if self.x_side:
            scrap_side_moves = scrap_side_moves.filtered(
                lambda m: not m.bom_line_id
                or m.bom_line_id.x_board_side == self.x_side)
        # 在制占用账本（line-side-mo-reservation）无需在此显式减留：
        # 报废过账把量取走后，原生 _free_reservation 会把越线自由量的
        # 预留自动下折，MO 预留随报废自减
        for line in scrap_side_moves:
            need = line.product_uom_qty * per_board
            if need <= 0.0001:
                continue
            if line.product_id.id in covered:
                if line.product_id.id in lots_by_product:
                    scrap_product, lot_qtys = (
                        line.product_id, lots_by_product[line.product_id.id])
                else:
                    # 被替代行：本单实际未耗（用的是替代料），报废落在
                    # 在机替代料的卷上，不重复报废主料
                    scrap_product, lot_qtys = substitute_flows[line.product_id.id]
                total_net = sum(net for _, net in lot_qtys)
                for lot, net_qty in lot_qtys:
                    scrap_qty = need * net_qty / total_net
                    if scrap_qty <= 0.0001:
                        continue
                    Scrap.sudo().create(
                        scrap_vals(scrap_product, lot, scrap_qty)
                    ).do_scrap()
                continue
            if line.product_id.tracking != 'none':
                raise ValidationError(_(
                    'Component %(product)s of MES order %(order)s is lot/'
                    'serial tracked but has no consumption flows: load the '
                    'material and pass the stations first, or review the BOM.',
                    product=line.product_id.display_name, order=self.name))
            Scrap.sudo().create(
                scrap_vals(line.product_id, False, need)
            ).do_scrap()

    # ------------------------------------------------------------------
    # state transitions
    # ------------------------------------------------------------------
    # external trace tables (EIP capture, exceptions, piece settlement,
    # consumables) live in modules that depend on this one, so they are
    # probed defensively: only the installed ones are checked
    _TRACE_MODELS = (
        'sn.wsd.batch.pass.log',
        'sn.wsd.clear.pass.log',
        'sn.wsd.eip.pass.record',
        'sn.wsd.eip.work.order',
        'sn.wsd.exception.ticket',
        'sn.wsd.piece.settlement',
        'sn.consumable.record',
    )

    def unlink(self):
        """Delete only untouched (无痕迹) orders.

        An order may be physically deleted only while it never left the
        ``released`` state: never went online, no stock document, no SN
        history / WIP / report row, nothing produced, and no row in any
        external trace table. Everything else stays on the books and is
        revoked via ``action_cancel`` instead -- MES traceability is not
        deletable.
        """
        blocked = self.filtered(lambda o: (
            o.state != 'released'
            or o.x_online_date
            or o.x_online_log_ids
            or o.picking_ids
            or o.sn_history_ids
            or o.sn_wip_ids
            or o.sn_report_ids
            or o.produced_qty
        ))
        for model_name in self._TRACE_MODELS:
            if model_name not in self.env:
                continue
            traced = self.env[model_name].search_count(
                [('mes_order_id', 'in', self.ids)])
            if traced:
                # narrow down to the exact orders carrying external rows
                blocked |= self.browse(
                    self.env[model_name].search(
                        [('mes_order_id', 'in', self.ids)]).mes_order_id.ids)
        if blocked:
            raise UserError(_(
                'MES order(s) %(orders)s cannot be deleted: only released '
                'orders with no online log, stock document, station pass, '
                'report or external trace can be deleted. Revoke them '
                'instead.', orders=', '.join(blocked.mapped('name'))))
        return super().unlink()

    def action_cancel(self):
        """Revoke (撤排) -- 架构设计 3.2:

        1. only ``released`` orders can be cancelled;
        2. any done (already issued) picking forbids cancellation -- unless
           the ``mes_force_cancel`` context is set (MO force close), where
           issued batches stay on the books and the order is revoked anyway;
        3. pickings that were generated but not issued are cancelled along
           with the order, so the warehouse can no longer issue them;
        4. the MO scheduling figures fall back automatically (F1 compute).
        """
        force = self.env.context.get('mes_force_cancel')
        blocked = self.filtered(lambda o: o.state != 'released')
        if blocked:
            raise ValidationError(_(
                'Only Released MES orders can be cancelled. Blocked: %s',
                ', '.join(blocked.mapped('name')),
            ))
        issued = self.picking_ids.filtered(lambda p: p.state == 'done')
        if issued and not force:
            raise ValidationError(_(
                'Material has already been issued for MES order(s) %(orders)s '
                '(%(pickings)s); cancellation is forbidden.',
                orders=', '.join(issued.mapped('x_mes_order_id.name')),
                pickings=', '.join(issued.mapped('display_name')),
            ))
        open_pickings = self.picking_ids.filtered(
            lambda p: p.state not in ('done', 'cancel'))
        if open_pickings:
            open_pickings.action_cancel()
        self.write({'state': 'cancelled'})

    def _update_pick_state(self):
        """Single point for the released -> picked transition (架构设计 3.3).

        ``picked`` means: the accumulated picked quantity reaches the order
        quantity AND every non-cancelled picking is done. Kept in one method
        on purpose -- if the business rule changes, only this changes.
        Defensive: never touches orders that are not still ``released`` (e.g.
        a cancelled order with a leftover done picking).
        """
        for order in self:
            if order.state != 'released':
                continue
            pickings = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            if pickings and all(p.state == 'done' for p in pickings) \
                    and order.picked_qty + 0.0001 >= order.planned_qty:
                order.state = 'picked'

    def _on_done(self):
        """Close the MO once fully scheduled and every MES order is done (架构设计 3.5).

        The MES documents (requisitions, backflush moves, completion
        receipts) supersede the MO's own moves, so those are cancelled and
        the MO is marked done instead of running the native completion."""
        for order in self:
            mo = order.production_id
            all_orders = mo.sudo().x_mes_order_ids
            # 释放口径（line-side-material-claim）：同 MO 下全部制令单都已
            # 结束（完成或取消）且计划量已排满（单面满量 / 双面 T+B 均满量）
            # 才关结 MO 并释放剩余占用。部分排产仍有余量待排时不得提前关结。
            if not (all_orders and all(
                    o.state in ('done', 'cancelled')
                    for o in all_orders)):
                continue
            active_orders = all_orders.filtered(lambda o: o.state != 'cancelled')
            target_qty = (mo.product_qty or 0.0) - 0.0001
            if mo.x_board_side == 'double':
                top_qty = sum(active_orders.filtered(
                    lambda o: o.x_side == 'top').mapped('planned_qty'))
                bottom_qty = sum(active_orders.filtered(
                    lambda o: o.x_side == 'bottom').mapped('planned_qty'))
                if top_qty < target_qty or bottom_qty < target_qty:
                    continue
            else:
                if sum(active_orders.mapped('planned_qty')) < target_qty:
                    continue
            (mo.move_raw_ids | mo.move_finished_ids).filtered(
                lambda m: m.state not in ('done', 'cancel'))._action_cancel()
            mo.write({'state': 'done'})

    # ------------------------------------------------------------------
    # line-side MO-level reservation (line-side-mo-reservation): 在制有主、
    # 完工无主。领料/补料单验证后把 MO 组件剩余需求从线边做原生预留（记名
    # 到 MO 级组件 move）；倒冲/报废/退料按扣减量维护预留账；MO 完工
    # _on_done cancel 组件 move 时原生自动解留，剩卷免费回流共享池。
    # ------------------------------------------------------------------

    def _mes_line_side_location(self):
        """本制令单消费的车间线边库位。"""
        self.ensure_one()
        return self.production_line_id.workshop_id.component_location_id

    def _mes_mo_line_side_move_lines(self):
        """本单 MO 组件 move 在线边（未过账）的预留行——MO 级在制占用的账本。"""
        self.ensure_one()
        line_side = self._mes_line_side_location()
        if not line_side:
            return self.env['stock.move.line']
        return self.production_id.move_raw_ids.move_line_ids.filtered(
            lambda ml: ml.location_id == line_side
            and ml.state != 'done' and not ml.picked)

    def _mes_assign_mo_line_side(self):
        """领料/补料单验证后调用：把 MO 组件的剩余需求从线边（child_of）
        做原生预留。只在 child_of 线边找量——主库自由量永不锁给 MO；
        跨 MO 抢料被 quant reserved_quantity 挡住，同 MO 兄弟制令单共享
        同一份 MO 级预留。幂等：已预留部分（move.quantity）先行扣除。

        MES 流程的 MO 组件 move 全程是 draft 需求壳（_on_done 直接
        cancel/写 done，不走原生 confirm）——draft 一并纳入；预留成功
        后 _recompute_state 按原生语义转 assigned/partially_available。

        首次纳入时把 move 源库位收敛到线边（幂等；生产形态下
        _apply_workshop_manufacturing_locations 本就把 MO 源设为线边）：
        之后一切原生联动（_trigger_assign 等）只会在 child_of 线边找
        量，主库自由量在任何路径下都不会锁给 MO。"""
        for order in self:
            production = order.production_id
            line_side = order._mes_line_side_location()
            if not line_side or not production \
                    or production.state in ('done', 'cancel'):
                continue
            moves = production.move_raw_ids.filtered(
                lambda m: m.state in (
                    'draft', 'confirmed', 'waiting', 'partially_available'))
            unscoped = moves.filtered(
                lambda m: not m.location_id._child_of(line_side))
            if unscoped:
                unscoped.write({'location_id': line_side.id})
            for move in moves:
                missing_uom = move.product_uom_qty - move.quantity
                if move.product_uom.round(missing_uom) <= 0:
                    continue
                # need 换算产品基本单位（与原生 _action_assign 同口径）
                need = move.product_uom._compute_quantity(
                    missing_uom, move.product_id.uom_id)
                if move.product_id.uom_id.round(need) <= 0:
                    continue
                move._update_reserved_quantity(need, line_side, strict=False)
            if moves:
                moves._recompute_state()

    def _mes_release_line_side_reservation(self, product, lot, quantity):
        """倒冲/报废/退料后调用：按扣减量释放 MO 在线边对 product/lot
        的预留（quantity 为产品基本单位），保持 reserved ≤ quantity、
        自由量不为负。先释放大批行，零量行删除保持账面干净。"""
        self.ensure_one()
        if quantity <= 0.0001:
            return
        remaining = quantity
        candidates = self._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == product
            and (ml.lot_id == lot if lot else not ml.lot_id))
        for ml in candidates.sorted(lambda l: l.quantity_product_uom, reverse=True):
            if remaining <= 0.0001:
                break
            take = min(ml.quantity_product_uom, remaining)
            left = ml.quantity_product_uom - take
            if left <= 0.0001:
                ml.unlink()
            else:
                ml.quantity = ml.product_uom_id._compute_quantity(
                    left, ml.product_uom_id)
            remaining -= take

    def _mes_own_line_side_reserved(self, product, lot=False):
        """本 MO 在线边对 product[/lot] 的预留量（产品基本单位）——完工
        硬校验「自由量 + 本单预留」口径的本单部分。不指定 lot 时统计
        该产品的全部预留行（含批次料各批次）。"""
        self.ensure_one()
        lines = self._mes_mo_line_side_move_lines().filtered(
            lambda ml: ml.product_id == product
            and (not lot or ml.lot_id == lot))
        return sum(lines.mapped('quantity_product_uom'))

    def _mes_own_line_side_reserved_by_lot(self, product):
        """同上，按批次聚合（无批次聚合到键 0）——BOM 兜底分配用。"""
        self.ensure_one()
        result = {}
        for ml in self._mes_mo_line_side_move_lines().filtered(
                lambda ml: ml.product_id == product):
            key = ml.lot_id.id or 0
            result[key] = result.get(key, 0.0) + ml.quantity_product_uom
        return result

    # ------------------------------------------------------------------
    # completion (完工入库): backflush + receipt + state/MO closure
    # ------------------------------------------------------------------
    def _mes_production_location(self):
        """Virtual production location used as the source of receipts and
        the destination of backflush consumption."""
        self.ensure_one()
        mo = self.production_id
        if mo.move_raw_ids:
            return mo.move_raw_ids[:1].location_dest_id
        return self.env['stock.location'].search([
            ('usage', '=', 'production'),
            ('company_id', 'in', [self.company_id.id, False]),
        ], limit=1)

    def _mes_flow_net_by_lot(self):
        """消耗流水净值钩子（按卷）：SMT 扣点与整机关键物料 usage_times
        流水在 sn_wsd_smt 覆写本方法；未装该模块时无流水，完工倒冲退回
        纯 BOM 口径。"""
        self.ensure_one()
        return {}

    def _mes_reel_end_plan(self, lot, flow_qty):
        """卷终归零钩子（reel-end-confirm）：基座恒等返回（无卷终语义，
        消耗=流水量、无损耗、硬校验照常）。sn_wsd_smt 覆写——卷已确认
        用尽时返回 {'total': 线边账面余量, 'loss': 账面−流水差额,
        'active': True}，倒冲一次扣到归零并跳过可用性硬校验。"""
        self.ensure_one()
        return {'total': flow_qty, 'loss': 0.0, 'active': False}

    def _mes_backflush(self, qty, flow_ratio=False, move_label=None):
        """Consume materials x qty from the line side (no document,
        manufacturing-consumption style). Fails hard on line-side
        shortage -- the whole completion rolls back.

        有消耗流水的组件按 卷×净值×本次完工比例 带批次扣减——扣的是
        上线扫描的那个物料SN（含 BOM 没有的替代料/关键物料）；被流水
        产品替代的 BOM 行不再重复扣；其余组件（含批次追踪料）按 BOM×
        比例兜底倒扣，批次由系统按拣料策略分配（默认 FEFO）并打
        "BOM fallback"标（backflush-tracked-bom-fallback），扣错批次的
        差异由盘点兜底。

        ``flow_ratio``：流水缩放比例，默认 本次数量÷产出数量（完工入
        库口径）。T 面单完结（不入库）传 (过点板数−报废板数)÷过点板数
        ——报废板的份额已由报废单扣过，不再重复扣。"""
        self.ensure_one()
        bom = self.production_id.bom_id
        if not bom or not bom.product_qty:
            raise ValidationError(_(
                'The manufacturing order of MES order %(order)s has no BoM; '
                'products cannot be completed without one.',
                order=self.name))
        line_side = self.production_line_id.workshop_id.component_location_id
        if not line_side:
            raise ValidationError(_(
                'Workshop %(ws)s has no line-side location configured; '
                'cannot backflush components of order %(order)s.',
                ws=self.production_line_id.workshop_id.display_name,
                order=self.name))
        production_loc = self._mes_production_location()
        StockMove = self.env['stock.move']
        moves = StockMove

        def line_side_available(product, lot=False):
            # 完工口径（line-side-material-claim）：可用 = 本单名下的占用。
            # 线边未被任何单占用的空闲量**不算**本单可用量——否则又回到
            # 「没领过也能扣」：公共池的料会被先完工的单悄悄花掉，领了料
            # 的那张单反而缺料。读取口径与 allocate_line_side_lots 同源，
            # 两处不同源会出现「校验够、分配不够」。
            return self._mes_own_line_side_reserved(product, lot)

        def ensure_available(product, need, lot=False):
            """线边可用性硬校验（docstring 承诺的 fails hard）：任何组件
            线边不够扣，整个完工回滚——半成品/上游料未入库未领料时，
            下游单不允许静默扣成负库存。"""
            available = line_side_available(product, lot=lot)
            if available + 0.0001 < need:
                raise ValidationError(_(
                    'Line-side stock of %(product)s%(lot)s is insufficient to '
                    'complete MES order %(order)s: need %(need)s, available '
                    '%(available)s. Issue the material first (领料) or '
                    'validate the upstream receipt (半成品入库).',
                    product=product.display_name,
                    lot=' [%s]' % lot.name if lot else '',
                    order=self.name, need=need, available=available))

        def allocate_line_side_lots(product, need):
            """BOM 兜底的线边批次分配（backflush-tracked-bom-fallback）：
            批次按线边库位拣料策略排序（默认 FEFO：removal_date → lot id
            稳定序；fifo/lifo 按到位时间），逐批凑足需扣量；散料返回单段
            无批次。读取口径与 line_side_available 同源（line-side-material-claim：
            **只分配本单名下的预留**，线边空闲量不参与——先领料/划归再扣，
            否则会把别人领来的料兜底花掉），两处不同源会出现
            「校验够、分配不够」。"""
            if product.tracking == 'none':
                return [(self.env['stock.lot'], need)]
            own_by_lot = self._mes_own_line_side_reserved_by_lot(product)
            quants = self.env['stock.quant'].search([
                ('product_id', '=', product.id),
                ('location_id', '=', line_side.id),
                ('quantity', '>', 0),
                ('lot_id', '!=', False),
            ])
            strategy = (line_side.removal_strategy_id.method
                        if line_side.removal_strategy_id else 'fefo')

            def _key(quant):
                anchor = (quant.lot_id.removal_date if strategy == 'fefo'
                          else quant.in_date) or datetime.max
                return (anchor, quant.lot_id.id, quant.id)

            ordered = quants.sorted(_key, reverse=strategy == 'lifo')
            allocations, remaining = [], need
            for quant in ordered:
                if remaining <= 0.0001:
                    break
                own = own_by_lot.get(quant.lot_id.id or 0, 0.0)
                take = min(own, remaining)
                if take <= 0.0001:
                    continue
                allocations.append((quant.lot_id, take))
                remaining -= take
            if remaining > 0.0001:
                # 正常不可达：ensure_available（产品维度）已在前放行，差额
                # 只可能来自批次追踪产品却存在无批次正量 quant 的脏数据
                raise ValidationError(_(
                    'Line-side lots of %(product)s cannot cover the BOM '
                    'fallback need %(need)s of MES order %(order)s '
                    '(%(remaining)s unallocated).',
                    product=product.display_name, need=need,
                    order=self.name, remaining=remaining))
            return allocations

        net_by_lot = self._mes_flow_net_by_lot()
        flow_product_ids = set()
        if net_by_lot:
            if flow_ratio is False:
                output_qty = self.x_output_qty or 0.0
                if output_qty <= 0:
                    raise ValidationError(_(
                        'MES order %(order)s has consumption flows but no output '
                        'quantity; cannot scale the backflush to %(qty)s units.',
                        order=self.name, qty=qty))
                flow_ratio = qty / output_qty
            reel_loss_marker = _('Reel end loss')
            for lot, net_qty in net_by_lot.items():
                consume_qty = net_qty * flow_ratio
                # 卷终归零钩子（reel-end-confirm）：默认恒等返回；sn_wsd_smt
                # 覆写——卷已确认用尽时一次扣到线边账面余量（流水部分 +
                # 卷终损耗差额），且可用性硬校验不适用（人为确认已尽，
                # 允许吃到他单在同卷的预留，原生下折连坐清零）
                plan = self._mes_reel_end_plan(lot, consume_qty)
                total_qty, loss_qty = plan['total'], plan['loss']
                if total_qty <= 0.0001:
                    continue
                if not plan['active']:
                    ensure_available(lot.product_id, consume_qty, lot=lot)
                flow_product_ids.add(lot.product_id.id)
                # 挂回 MO 组件：消耗数量/批次在 MO 组件行可见；BOM 内料带
                # bom_line 聚到原行，BOM 外替代料自成新行（替代消耗可追溯）
                flow_qty = total_qty - loss_qty
                base_label = move_label or _('MES completion %(order)s', order=self.name)
                if flow_qty > 0.0001:
                    moves |= StockMove.create({
                        'description_picking_manual': base_label,
                        'product_id': lot.product_id.id,
                        'product_uom': lot.product_id.uom_id.id,
                        'product_uom_qty': flow_qty,
                        'picked': True,
                        'location_id': line_side.id,
                        'location_dest_id': production_loc.id,
                        'company_id': self.company_id.id,
                        'origin': self.name,
                        'raw_material_production_id': self.production_id.id,
                        'bom_line_id': bom._find_bom_line_by_product(lot.product_id).id,
                        'move_line_ids': [(0, 0, {
                            'product_id': lot.product_id.id,
                            'product_uom_id': lot.product_id.uom_id.id,
                            'quantity': flow_qty,
                            'lot_id': lot.id,
                            'lot_name': lot.name,
                            'location_id': line_side.id,
                            'location_dest_id': production_loc.id,
                            'company_id': self.company_id.id,
                            'picked': True,
                        })],
                    })
                if loss_qty > 0.0001:
                    # 卷终损耗（差额=账面−流水）：记本单消耗、打标可统计
                    moves |= StockMove.create({
                        'description_picking_manual': '%s - %s' % (
                            base_label, reel_loss_marker),
                        'product_id': lot.product_id.id,
                        'product_uom': lot.product_id.uom_id.id,
                        'product_uom_qty': loss_qty,
                        'picked': True,
                        'location_id': line_side.id,
                        'location_dest_id': production_loc.id,
                        'company_id': self.company_id.id,
                        'origin': self.name,
                        'raw_material_production_id': self.production_id.id,
                        'bom_line_id': bom._find_bom_line_by_product(lot.product_id).id,
                        'move_line_ids': [(0, 0, {
                            'product_id': lot.product_id.id,
                            'product_uom_id': lot.product_id.uom_id.id,
                            'quantity': loss_qty,
                            'lot_id': lot.id,
                            'lot_name': lot.name,
                            'location_id': line_side.id,
                            'location_dest_id': production_loc.id,
                            'company_id': self.company_id.id,
                            'picked': True,
                        })],
                    })
            # 被流水产品替代的 BOM 产品不再按 BOM 扣（已被替代上线）——
            # 覆盖判定走替代料规则（全局或命中本单）
            if flow_product_ids:
                flowed = self.env['product.product'].browse(flow_product_ids)
                origins = self.env['sn.wsd.substitute.rule']._get_origin_products(
                    self.company_id, flowed, mes_order=self)
                flow_product_ids |= set(origins.ids)

        # 兜底需求源 = MO 组件（move_raw_ids）：用户在 MO 上增删组件直接
        # 反映到完工倒扣（与领料同源）；量按整张 MO 展开 × 完工比例
        mo_qty = self.production_id.product_qty or 0.0
        mo_ratio = (qty / mo_qty) if mo_qty else 0.0
        backflush_moves = self.production_id.move_raw_ids.filtered(
            lambda m: m.state not in ('done', 'cancel'))
        if self.x_side:
            backflush_moves = backflush_moves.filtered(
                lambda m: not m.bom_line_id
                or m.bom_line_id.x_board_side == self.x_side)
        fallback_marker = _('BOM fallback (no consumption flow)')
        for line in backflush_moves:
            if line.product_id.id in flow_product_ids:
                continue
            consume_qty = line.product_uom_qty * mo_ratio
            if consume_qty <= 0.0001:
                continue
            # BOM 兜底（backflush-tracked-bom-fallback）：无流水组件一律按
            # BOM 行量 × 完工比例倒扣——不再对批次追踪组件硬拦（料站表
            # 覆盖不全是常态）。批次料的批次由系统按拣料策略分配（默认
            # FEFO），扣错批次的差异由盘点兜底；兜底 move 打标，移动流水
            # 上与流水回填扣可区分（审计兜底比例）。
            ensure_available(line.product_id, consume_qty)
            move_vals = {
                'description_picking_manual': '%s - %s' % (
                    move_label or _('MES completion %(order)s', order=self.name),
                    fallback_marker),
                'product_id': line.product_id.id,
                'product_uom': line.product_uom.id,
                'product_uom_qty': consume_qty,
                'picked': True,
                'location_id': line_side.id,
                'location_dest_id': production_loc.id,
                'company_id': self.company_id.id,
                'origin': self.name,
                # 挂回 MO 组件（已消耗数量/批次可见），带源 bom_line 聚行
                'raw_material_production_id': self.production_id.id,
                'bom_line_id': line.bom_line_id.id,
            }
            if line.product_id.tracking == 'none':
                # 散料：无批次单行（现状）
                move_vals['quantity'] = consume_qty
            else:
                lot_allocations = allocate_line_side_lots(
                    line.product_id, consume_qty)
                move_vals['move_line_ids'] = [(0, 0, {
                    'product_id': line.product_id.id,
                    'product_uom_id': line.product_id.uom_id.id,
                    'quantity': take,
                    'lot_id': lot.id,
                    'lot_name': lot.name,
                    'location_id': line_side.id,
                    'location_dest_id': production_loc.id,
                    'company_id': self.company_id.id,
                    'picked': True,
                }) for lot, take in lot_allocations]
            moves |= StockMove.create(move_vals)
        if moves:
            moves._action_done()
        # 在制占用账本（line-side-mo-reservation）无需在此显式减留：
        # 消耗过账把量取走后，原生 _free_reservation 会把越线自由量的
        # 预留自动下折（reserved ≤ quantity 恒成立），MO 预留随消耗自减
        return moves


    def _mes_receipt_picking_type(self, warehouse):
        """Dedicated per-warehouse completion receipt operation type,
        created on first use (same pattern as material issue)."""
        self.ensure_one()
        if warehouse.picking_type_receipt_id:
            return warehouse.picking_type_receipt_id
        seq = self.env['ir.sequence'].sudo().create({
            'name': _('Finished Goods Receipt') + ': ' + warehouse.name,
            'code': 'sn.wsd.mes.picking.receipt',
            'prefix': (warehouse.code or 'WH') + '/FR/',
            'padding': 4,
            'company_id': warehouse.company_id.id,
        })
        picking_type = self.env['stock.picking.type'].create({
            'name': _('Finished Goods Receipt'),
            'code': 'internal',
            'sequence_code': 'sn.wsd.mes.picking.receipt',
            'sequence_id': seq.id,
            'warehouse_id': warehouse.id,
            'company_id': warehouse.company_id.id,
        })
        warehouse.picking_type_receipt_id = picking_type.id
        return picking_type

    def _mes_return_picking_type(self, warehouse):
        """Dedicated per-warehouse material return operation type
        (WH/MR)，created on first use (same pattern as material issue).
        退料与领料分型：仓库按作业类型区分单据与报表。"""
        self.ensure_one()
        if warehouse.picking_type_return_id:
            return warehouse.picking_type_return_id
        seq = self.env['ir.sequence'].sudo().create({
            'name': _('Material Return') + ': ' + warehouse.name,
            'code': 'sn.wsd.mes.picking.return',
            'prefix': (warehouse.code or 'WH') + '/MR/',
            'padding': 4,
            'company_id': warehouse.company_id.id,
        })
        picking_type = self.env['stock.picking.type'].create({
            'name': _('Material Return'),
            'code': 'internal',
            'sequence_code': 'sn.wsd.mes.picking.return',
            'sequence_id': seq.id,
            'warehouse_id': warehouse.id,
            'company_id': warehouse.company_id.id,
        })
        # 类型名是可翻译字段：懒创建只落创建者语言，这里按 po 给
        # zh_CN 也写一份，避免中文界面看到英文类型名（源码仍全英文）
        zh_name = self.with_context(lang='zh_CN').env._('Material Return')
        if zh_name != 'Material Return':
            picking_type.with_context(lang='zh_CN').name = zh_name
        warehouse.picking_type_return_id = picking_type.id
        return picking_type

    def _mes_over_pick_picking_type(self, warehouse):
        """Dedicated per-warehouse over-pick operation type (WH/OP)，
        created on first use. 超领（补料）与账内领料分型。"""
        self.ensure_one()
        if warehouse.picking_type_over_pick_id:
            return warehouse.picking_type_over_pick_id
        seq = self.env['ir.sequence'].sudo().create({
            'name': _('Material Over-pick') + ': ' + warehouse.name,
            'code': 'sn.wsd.mes.picking.over',
            'prefix': (warehouse.code or 'WH') + '/OP/',
            'padding': 4,
            'company_id': warehouse.company_id.id,
        })
        picking_type = self.env['stock.picking.type'].create({
            'name': _('Material Over-pick'),
            'code': 'internal',
            'sequence_code': 'sn.wsd.mes.picking.over',
            'sequence_id': seq.id,
            'warehouse_id': warehouse.id,
            'company_id': warehouse.company_id.id,
        })
        # 类型名是可翻译字段：懒创建只落创建者语言，这里按 po 给
        # zh_CN 也写一份，避免中文界面看到英文类型名（源码仍全英文）
        zh_name = self.with_context(lang='zh_CN').env._('Material Over-pick')
        if zh_name != 'Material Over-pick':
            picking_type.with_context(lang='zh_CN').name = zh_name
        warehouse.picking_type_over_pick_id = picking_type.id
        return picking_type

    def _mes_create_receipt(self, qty, destination, workshop=False):
        """One completion receipt: production -> finished-goods stock
        (waiting for warehouse validation) or -> workshop line side
        (auto-validated). 成品 tracking='lot' 时（finished-goods-material-sn）：
        成品库路径默认收货行不带码，等收货单「打印物料标签」建码挂行（无码
        验证由原生缺批次约束拦截）；线边直验在过账前按批级码规则自动生成
        挂行。建码只在上述两条路径发生，工单弹窗不再建单即建码
        （2026-12-02 移除 with_lot：嵌套 move line 建行丢 picking_id）。"""
        self.ensure_one()
        mo = self.production_id
        warehouse = mo.picking_type_id.warehouse_id
        if not warehouse:
            raise ValidationError(_(
                'The manufacturing order of %(order)s has no warehouse; '
                'cannot create the completion receipt.', order=self.name))
        if destination == 'lineside':
            if not workshop or not workshop.component_location_id:
                raise ValidationError(_(
                    'Select a workshop with a configured line-side location '
                    'for a line-side completion.'))
            if workshop.component_location_id.warehouse_id != warehouse:
                raise ValidationError(_(
                    'Workshop %(ws)s does not belong to the warehouse of MES '
                    'order %(order)s.', ws=workshop.display_name,
                    order=self.name))
            dest = workshop.component_location_id
        else:
            dest = mo.location_dest_id
        src = self._mes_production_location()
        picking_type = self._mes_receipt_picking_type(warehouse)
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': self.name,
            'location_id': src.id,
            'location_dest_id': dest.id,
            'company_id': self.company_id.id,
            'x_mes_order_id': self.id,
            'x_mes_order_qty': qty,
        })
        # 线边直验：原生约束要求过账前 lot 就位——批级物料SN在此生成挂行；
        # 成品库路径不生成（行不带码，等收货单「打印物料标签」挂码）
        lot = (self._mes_finished_material_lot(qty, picking)
               if destination == 'lineside'
               else self.env['stock.lot'])
        move_vals = {
            'description_picking_manual': _('MES completion %(order)s', order=self.name),
            'product_id': mo.product_id.id,
            'product_uom': mo.product_uom_id.id,
            'product_uom_qty': qty,
            'picking_id': picking.id,
            'location_id': src.id,
            'location_dest_id': dest.id,
            'company_id': self.company_id.id,
        }
        if lot:
            # 批次挂到收货行（quantity 由行汇总），过账即带码
            move_vals['move_line_ids'] = [(0, 0, {
                # picking_id 必须显式写：Odoo 19 的 stock.move.line.picking_id
                # 是普通字段，嵌套建行只回填 move_id，picking.move_line_ids
                # （One2many on picking_id）会取不到行，PDA 单据标签打印整单无 SN
                'picking_id': picking.id,
                'product_id': mo.product_id.id,
                'product_uom_id': mo.product_uom_id.id,
                'quantity': qty,
                'lot_id': lot.id,
                'lot_name': lot.name,
                'location_id': src.id,
                'location_dest_id': dest.id,
                'company_id': self.company_id.id,
                'picked': True,
                **self._mes_finished_line_lot_vals(lot),
            })]
        elif mo.product_id.tracking != 'lot':
            # 散装成品：显式 picked move line 给足处理数量——只写 move 层
            # quantity 会在确认后因无行被重置，收货单因生产位无成品库存
            # 被可用性拦死（"缺少产品"）。picked 行与批次成品路径同口径，
            # 验证不过可用性（生产位允许负库存，倒冲组件已落该位对冲）
            move_vals['move_line_ids'] = [(0, 0, {
                'picking_id': picking.id,
                'product_id': mo.product_id.id,
                'product_uom_id': mo.product_uom_id.id,
                'quantity': qty,
                'location_id': src.id,
                'location_dest_id': dest.id,
                'company_id': self.company_id.id,
                'picked': True,
            })]
        # tracking='lot' 且成品库路径：仅需求量（不带数量/行）——验证依赖
        # 系统默认约束（无处理数量拦截），标签向导挂码行后方可过账
        self.env['stock.move'].create(move_vals)
        picking.action_confirm()
        if destination == 'lineside':
            picking.button_validate()
        elif mo.product_id.tracking == 'lot':
            # 确认即预留会在生产位留下无码预留行（可绕过原生约束直接过账）
            # ——解除预留，让「无处理数量」成为默认闸，等收货单「打印物料
            # 标签」挂码行
            picking.do_unreserve()
        return picking

    def _mes_finished_material_lot(self, qty, picking):
        """批级物料SN hook（finished-goods-material-sn）：基础实现不生成
        （成品裸数量过账）；sn_wsd_stock 扩展按
        ``料号$公司码$批次段$数量$序号`` 生成 lot 并挂批次属性（批次段=
        MO 合同号空则当天日期，序数复用来料全局序列）。"""
        return self.env['stock.lot']

    def _mes_finished_line_lot_vals(self, lot):
        """成品收货行的批次扩展 vals hook：基础实现为空；sn_wsd_stock
        扩展注入 supplier_batch_no（批次段，与来料收货行同口径）。"""
        return {}

    def _mes_meter_lot(self, sn, product, picking):
        """台级物料SN hook（finished-goods-material-sn）：码=表 SN、数量
        恒 1。基础实现 search-or-create 裸 lot；sn_wsd_stock 扩展补充批次
        属性与来源收货单回链。"""
        self.ensure_one()
        lot = self.env['stock.lot'].search([
            ('name', '=', sn),
            ('product_id', '=', product.id),
            ('company_id', 'in', [self.company_id.id, False]),
        ], limit=1)
        if not lot:
            lot = self.env['stock.lot'].create({
                'name': sn,
                'product_id': product.id,
                'company_id': self.company_id.id,
            })
        return lot

    def _mes_create_pallet_receipt(self, qty, cartons, origin_pallets=False):
        """Pallet receipt with per-carton move lines: production ->
        finished stock, each carton ends up as its own package at the
        destination location."""
        self.ensure_one()
        mo = self.production_id
        warehouse = mo.picking_type_id.warehouse_id
        if not warehouse:
            raise ValidationError(_(
                'The manufacturing order of %(order)s has no warehouse; '
                'cannot create the completion receipt.', order=self.name))
        src = self._mes_production_location()
        dest = mo.location_dest_id
        picking_type = self._mes_receipt_picking_type(warehouse)
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': self.name if not origin_pallets else '%s (%s)' % (self.name, origin_pallets),
            'location_id': src.id,
            'location_dest_id': dest.id,
            'company_id': self.company_id.id,
            'x_mes_order_id': self.id,
            'x_mes_order_qty': qty,
        })
        # 不设 quantity/picked —— 设了会触发 _set_quantity inverse 自动创建
        # move line 并传播 description_picking_manual（line 上无此字段），改为
        # 下方手动创建带箱结构的 move line 并回写数量
        move = self.env['stock.move'].create({
            'product_id': mo.product_id.id,
            'product_uom': mo.product_uom_id.id,
            'product_uom_qty': qty,
            'picking_id': picking.id,
            'location_id': src.id,
            'location_dest_id': dest.id,
            'company_id': self.company_id.id,
        })
        # 每箱一条 move line（本系统包装体系为自建 stock.package，
        # 与库存原生 package 无关联，箱号记入 picking 的 origin 注记）；
        # lot 追踪成品升级为一台一行一lot（finished-goods-material-sn）：
        # 码=表 SN（包装记录登记），数量恒 1，仓库验证零扫码
        for carton in cartons:
            if mo.product_id.tracking == 'lot':
                for record in carton.x_meter_pack_record_ids:
                    sn = (record.serial_identity_id.name or '').strip()
                    if not sn:
                        raise ValidationError(_(
                            'Pack record %(record)s has no meter SN; cannot '
                            'build its material SN lot.',
                            record=record.display_name))
                    lot = self._mes_meter_lot(sn, mo.product_id, picking)
                    self.env['stock.move.line'].create({
                        'move_id': move.id,
                        'picking_id': picking.id,
                        'product_id': mo.product_id.id,
                        'product_uom_id': mo.product_uom_id.id,
                        'quantity': 1,
                        'quantity_product_uom': 1,
                        'lot_id': lot.id,
                        'lot_name': lot.name,
                        'location_id': src.id,
                        'location_dest_id': dest.id,
                        'company_id': self.company_id.id,
                        **self._mes_finished_line_lot_vals(lot),
                    })
                continue
            meters = len(carton.x_meter_pack_record_ids)
            if not meters:
                continue
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'picking_id': picking.id,
                'product_id': mo.product_id.id,
                'product_uom_id': mo.product_uom_id.id,
                'quantity': meters,
                'quantity_product_uom': meters,
                'location_id': src.id,
                'location_dest_id': dest.id,
                'company_id': self.company_id.id,
            })
        # quantity 是 computed-stored（Σ move lines），不手写——写它会触发
        # _set_quantity inverse 再创建 move line 并传播 description_picking_manual
        picking.action_confirm()
        return picking

    def action_close(self, auto=False):
        """Close a dual-sided non-final MES order (T-side): backflush this
        order's own components, then mark done without any stock receipt.
        The physical boards stay on the line and continue on the paired
        B-side order.

        扣料优先级与完工入库同源（_mes_backflush）：有消耗流水的按流
        水净值扣（料站表扣点 + 关键物料），没上的按 BOM 本面行兜底。"""
        for order in self:
            if order.state == 'done':
                raise ValidationError(_(
                    'MES order %(name)s is already done.', name=order.name))
            if order.state == 'cancelled':
                raise ValidationError(_(
                    'MES order %(name)s is cancelled.', name=order.name))
            if not order.x_is_dual_side_non_final:
                raise ValidationError(_(
                    'MES order %(name)s is not a dual-sided non-final (T-side) '
                    'order; use Complete Receipt instead.', name=order.name))
            moves = order._mes_close_backflush()
            order.write({
                'state': 'done',
                'x_done_qty': order.x_output_qty,
                'x_done_date': fields.Datetime.now(),
            })
            order._on_done()
            order.message_post(body=_(
                'Closed without receipt%(auto)s: %(boards)s board(s) finished '
                'the T-side route; %(moves)s component move(s) backflushed '
                'from the line side.',
                auto=_(' (automatic)') if auto else '',
                boards=order.x_output_qty or 0.0,
                moves=len(moves)))
        return True

    def _mes_close_backflush(self):
        """T 面单完结时的自身倒冲：份额 = (过点板数 − 本单报废板数)。

        过点板数 = 有消耗流水的板（贴片扣点/关键物料都算）；报废板的
        份额已由报废单扣过，从比例里剔除；完全没有流水的单退回
        BOM×产出 散料口径。"""
        self.ensure_one()
        passed_ids = set()
        if 'sn.smt.material.consumption' in self.env:
            passed_ids = set(self.env['sn.smt.material.consumption'].search([
                ('mes_order_id', '=', self.id),
                ('product_qty', '>', 0),
            ]).mapped('serial_identity_id').ids)
        scrapped_ids = set(self.sn_history_ids.filtered(
            lambda h: h.result == 'scrap').mapped('serial_identity_id').ids)
        billable = len(passed_ids - scrapped_ids)
        if billable <= 0:
            # 无流水的纯散料单：按产出板数走 BOM 兜底
            billable = int(self.x_output_qty or 0)
        if billable <= 0:
            return self.env['stock.move']
        ratio = (len(passed_ids) - len(passed_ids & scrapped_ids)) / len(passed_ids) \
            if passed_ids else False
        return self._mes_backflush(
            billable, flow_ratio=ratio,
            move_label=_('MES close without receipt %(order)s', order=self.name))

    def _mes_maybe_auto_close(self):
        """自动关结（架构约定：T 面全部流完 → 单据自动完结，少一步人工）。

        触发条件（过站内核 leave_station 每次调用后判定）：
        1. 双面产品的 T 面单，且仍处于生产中；
        2. 产出 OK 数 + 本单报废数 ≥ 排产数量（没投满不自动关，按钮兜底）；
        3. 线上无在制 WIP（有板在修/未流出则等）。
        满足即走 action_close（含 T 面倒冲）。"""
        for order in self:
            if not order.x_is_dual_side_non_final or order.state != 'in_progress':
                continue
            if order.sn_wip_ids:
                continue
            scrapped = len(set(order.sn_history_ids.filtered(
                lambda h: h.result == 'scrap').mapped('serial_identity_id').ids))
            planned = order.planned_qty or 0.0
            if planned <= 0:
                continue
            if (order.x_output_qty or 0.0) + scrapped + 0.0001 < planned:
                continue
            order.action_close(auto=True)

    def action_complete(self, qty, destination='stock', workshop=False):
        """Complete (完工入库) -- the single execution entry used by both
        the form wizard and the shop-floor terminal.

        1. backflush components from the line side (fails on shortage)
        2. create the completion receipt (auto-validated for line side)
        3. accumulate the done quantity; close the order and the MO when
           the output quantity is fully received

        成品物料SN（finished-goods-material-sn）：tracking='lot' 时批级码由
        sn_wsd_stock 扩展生成——线边直验过账前自动挂行；成品库路径建单不带
        码、等收货单「打印物料标签」挂码后过账。该按钮是建码的唯一入口
        （2026-12-02：删掉完工弹窗「完成后打印物料标签」的建单即建码路径，
        那条路径用 move 嵌套行建行、拿不到 picking_id，PDA 单据标签打印
        按 picking.move_line_ids 取行，整单 SN 全丢）。"""
        self.ensure_one()
        # 产出不要求在线（与 action_offline 语义一致）：下线只是停止投入
        # 新 SN，在制产出与完工入库照常进行；只要求单据处于生产中
        if self.state != 'in_progress':
            raise ValidationError(_(
                'MES order %(name)s must be in progress to '
                'complete products.', name=self.name))
        if qty <= 0:
            raise ValidationError(_('The completion quantity must be positive.'))
        self._mes_backflush(qty)
        picking = self._mes_create_receipt(
            qty, destination, workshop=workshop)
        self.write({
            'x_done_qty': self.x_done_qty + qty,
            'x_done_date': fields.Datetime.now(),
        })
        if self.x_done_qty + 0.0001 >= self.x_output_qty:
            self.state = 'done'
            self._on_done()
        return picking

    def action_open_done_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Complete Products'),
            'res_model': 'sn.wsd.mes.done.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_mes_order_id': self.id},
        }

    # ------------------------------------------------------------------
    # line-side-material-claim: 领料先吃本车间线边空闲量，差额才从仓库领
    # ------------------------------------------------------------------

    def _mes_line_side_free_by_lot(self, product, location):
        """本车间线边该产品的空闲量（按批次），空闲 = 数量 − 已预留。

        线边库位与 WH/Stock 平级，因此只用 ``location_id =`` 精确匹配，
        不做 child_of（避免把仓库量算进来）。返回 [(lot, free)]，
        无批次组件的 lot 为空记录。
        """
        groups = self.env['stock.quant']._read_group(
            [
                ('product_id', '=', product.id),
                ('location_id', '=', location.id),
                ('quantity', '>', 0),
            ],
            groupby=['lot_id'],
            aggregates=['quantity:sum', 'reserved_quantity:sum'],
        )
        rows = []
        for lot, quantity, reserved in groups:
            free = (quantity or 0.0) - (reserved or 0.0)
            if free > 0.0001:
                rows.append((lot, free))
        rows.sort(key=lambda row: (
            row[0].removal_date or fields.Date.today(), row[0].id))
        return rows

    def _mes_warehouse_available(self, product, location):
        """源库位的可用量，**排除车间线边**（线边可能挂在库存库位下）。

        线边库位在线上通常与 WH/Stock 平级，此时 child_of 本来就算不到它；
        但历史配置里仍有车间把线边挂在 WH/Stock 之下，原生 child_of 会把
        线边余量算成“仓库可用量”，导致：领料单直接从线边捡料、验证前重算
        划归时也判不出缺口。这里按库位逐条累加，跳过线边本身及其子库位。
        """
        line_sides = self.env['sn.mrp.workshop'].search([]).mapped(
            'component_location_id') | self.env['sn.mrp.workshop'].search(
                []).mapped('finished_product_location_id')
        line_sides = line_sides.filtered(lambda loc: loc)
        groups = self.env['stock.quant']._read_group(
            [
                ('product_id', '=', product.id),
                ('location_id', 'child_of', location.id),
                ('quantity', '>', 0),
            ],
            groupby=['location_id'],
            aggregates=['quantity:sum', 'reserved_quantity:sum'],
        )
        available = 0.0
        for loc, quantity, reserved in groups:
            if any(loc == line_side
                   or loc.parent_path.startswith(line_side.parent_path)
                   for line_side in line_sides):
                continue
            available += (quantity or 0.0) - (reserved or 0.0)
        return available

    def _mes_claim_plan(self, product, location, need_base, allocated, out):
        """把 ``need_base``（产品基本单位）尽量从线边空闲量分配出去。

        已分配量记在 ``allocated[(product_id, lot_id)]``，同一次领料里多个
        组件共用一份空闲量时不会重复取。命中的部分追加到 ``out``：
        ``(product, uom, lot, qty, location)``。返回实际分配到的量。
        """
        remaining = need_base
        for lot, free in self._mes_line_side_free_by_lot(product, location):
            if remaining <= 0.0001:
                break
            key = (product.id, lot.id or 0)
            free_left = free - allocated.get(key, 0.0)
            if free_left <= 0.0001:
                continue
            take = min(free_left, remaining)
            allocated[key] = allocated.get(key, 0.0) + take
            out.append((product, product.uom_id, lot, take, location))
            remaining -= take
        return need_base - remaining

    def _mes_reserve_line_side(self, product, lot, qty, location):
        """把线边某批次的 ``qty`` 记到本单名下（占用）。

        在 MO 组件需求壳上建未过账 move line：原生据此占住
        ``quant.reserved_quantity``，他单的空闲量随之减少。
        """
        self.ensure_one()
        if qty <= 0.0001:
            return
        lot = lot or self.env['stock.lot']
        production = self.production_id
        if not production or production.state in ('done', 'cancel'):
            return
        moves = production.move_raw_ids.filtered(
            lambda m: m.product_id == product
            and m.state not in ('done', 'cancel'))
        if not moves:
            return
        move = moves[0]
        existing = move.move_line_ids.filtered(
            lambda l: l.state != 'done'
            and l.location_id == location
            and l.lot_id == lot)
        if existing:
            existing[:1].quantity = existing[:1].quantity + qty
        else:
            self.env['stock.move.line'].create({
                'move_id': move.id,
                'product_id': product.id,
                'product_uom_id': product.uom_id.id,
                'quantity': qty,
                'lot_id': lot.id if lot else False,
                'location_id': location.id,
                'location_dest_id': move.location_dest_id.id,
                'company_id': self.company_id.id,
                'picked': False,
            })
        move._recompute_state()

    def _mes_apply_claims(self, claims):
        """纯划归路径：不生成领料单，直接按批次占用并留痕。"""
        for product, _uom, lot, qty, location in claims:
            self._mes_reserve_line_side(product, lot, qty, location)
            self.message_post(body=_(
                'Line-side claim: %(qty)s %(product)s [%(lot)s] taken from '
                '%(location)s with no requisition.',
                qty=qty, product=product.display_name,
                lot=lot.name or '-', location=location.display_name))

    def _mes_assign_from_lines(self, picking):
        """按这张单实际落线边的每一条库存行的批次和数量占住（记名）。

        与 ``_mes_assign_mo_line_side`` 的区别：后者按「本单还缺多少」从
        线边自由量里抓量，超发部分丢弃；这里按行上的真实数量记名，整卷
        多出来的部分同样归本单（完工释放时才回流）。
        """
        self.ensure_one()
        line_side = self._mes_line_side_location()
        if not line_side:
            return
        for move_line in picking.move_line_ids.filtered(
                lambda l: l.state == 'done'
                and l.quantity > 0.0001
                and l.location_dest_id == line_side):
            self._mes_reserve_line_side(
                move_line.product_id, move_line.lot_id,
                move_line.quantity_product_uom, line_side)

    # ------------------------------------------------------------------
    # F5: material picking (领料) -- warehouse -> workshop line-side staging.
    # Route X: a plain internal transfer; procurement was handled at MO level
    # (F4), this only physically moves the prepared material to the line side.
    # ------------------------------------------------------------------
    def action_open_pick_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Pick Material'),
            'res_model': 'sn.wsd.mes.pick.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_mes_order_id': self.id},
        }

    def _mes_line_side_preview(self, qty_this):
        """领料向导预览：逐组件给出 需求 / 线边可划归 / 需仓库领。

        与 ``action_generate_picking`` 用同一套分配逻辑
        （``_mes_claim_plan``），只是不落库，保证「预览看到多少就是生成多少」。
        """
        self.ensure_one()
        production = self.production_id
        line_side = self._mes_line_side_location()
        if not production or not line_side or qty_this <= 0:
            return []
        mo_qty = production.product_qty or 0.0
        batch_ratio = (qty_this / mo_qty) if mo_qty else 0.0
        total_ratio = (self.planned_qty / mo_qty) if mo_qty else 0.0
        open_pickings = self.picking_ids.filtered(lambda p: p.state != 'cancel')
        moves = production.move_raw_ids.filtered(
            lambda m: m.state not in ('done', 'cancel'))
        if self.x_side:
            moves = moves.filtered(
                lambda m: not m.bom_line_id
                or m.bom_line_id.x_board_side == self.x_side)
        moves = moves.filtered(
            lambda m: not m.bom_line_id or not m.bom_line_id.x_advance_issue)
        rows = []
        allocated = {}
        for move in moves:
            batch_qty = move.product_uom_qty * batch_ratio
            already = self._mes_issued_qty(move.product_id, open_pickings)
            remaining_total = move.product_uom_qty * total_ratio - already
            qty = min(batch_qty, remaining_total)
            if qty <= 0.0001:
                continue
            need_base = move.product_uom._compute_quantity(
                qty, move.product_id.uom_id)
            plan = []
            taken = self._mes_claim_plan(
                move.product_id, line_side, need_base, allocated, plan)
            rows.append((
                move.product_id.display_name, need_base, taken,
                need_base - taken))
        return rows

    def action_generate_picking(self, qty_this=None, use_line_side=True):
        """Generate one internal picking for ``qty_this`` finished units.

        ``qty_this`` is the batch quantity of this issue (架构设计 3.3); it
        defaults to whatever remains of the order quantity. The accumulated
        covered quantity (未作废领料单净台数 + 划归台数, 2026-12-01 口径)
        may never exceed the order quantity — supplements (账外补料) go
        through ``action_generate_over_picking`` instead.
        """
        StockMove = self.env['stock.move']
        StockPicking = self.env['stock.picking']
        PickingType = self.env['stock.picking.type']
        pickings = self.env['stock.picking']
        for order in self.filtered(
                lambda o: o.state in ('released', 'picked', 'in_progress')):
            # 封顶按「已覆盖台数」：未作废领料单（含未验证）也占额度
            # （2026-12-01 口径变更），防止同单并存多张草稿单超排产
            covered = order._mes_covered_qty()
            if qty_this is None:
                qty_this = order.planned_qty - covered
            if qty_this <= 0.0001:
                raise UserError(_(
                    'Nothing left to pick on MES order %(order)s.', order=order.name))
            if qty_this + covered > order.planned_qty + 0.0001:
                raise UserError(_(
                    'Over-picking: %(qty)s units would exceed the %(planned)s units '
                    'of %(order)s (already covered: %(picked)s).',
                    qty=qty_this, planned=order.planned_qty,
                    order=order.name, picked=covered))
            production = order.production_id
            bom = production.bom_id
            if not bom:
                raise UserError(_('No BOM on the manufacturing order; cannot generate the requisition.'))
            line_side = order.production_line_id.workshop_id.component_location_id
            if not line_side:
                raise UserError(_(
                    'Workshop %(workshop)s has no component (line-side) location configured; '
                    'set it before generating the requisition.',
                    workshop=order.production_line_id.workshop_id.display_name,
                ))
            # Route X: the requisition always ships from the warehouse main
            # stock to the line-side location. The MO itself consumes FROM
            # the line-side location, so the two flows never overlap.
            warehouse = production.picking_type_id.warehouse_id
            if not warehouse:
                raise UserError(_(
                    'The manufacturing order of %(order)s has no warehouse; '
                    'cannot generate the requisition.', order=order.name))
            src = warehouse.lot_stock_id
            if not src or src == line_side:
                raise UserError(_(
                    'The workshop line-side location must differ from the '
                    'warehouse stock location.'
                ))
            # dedicated operation types per warehouse: never guess from
            # code='internal' (Quality Control shares that code and used to
            # get picked by accident). Supplements carry their own WH/OP type
            # so the warehouse can tell issues and supplements apart.
            picking_type = warehouse.picking_type_issue_id
            if not picking_type:
                seq = self.env['ir.sequence'].sudo().create({
                    'name': _('Material Issue') + ': ' + warehouse.name,
                    'code': 'sn.wsd.mes.picking.issue',
                    'prefix': (warehouse.code or 'WH') + '/MI/',
                    'padding': 4,
                    'company_id': warehouse.company_id.id,
                })
                picking_type = PickingType.create({
                    'name': _('Material Issue'),
                    'code': 'internal',
                    'sequence_code': 'sn.wsd.mes.picking.issue',
                    'sequence_id': seq.id,
                    'warehouse_id': warehouse.id,
                    'company_id': warehouse.company_id.id,
                    'default_location_src_id': src.id,
                    'default_location_dest_id': line_side.id,
                })
                warehouse.picking_type_issue_id = picking_type.id
            # 需求源 = MO 组件（move_raw_ids）：用户在 MO 上增删组件直接
            # 反映到领料（加替代料行=替代料领料出口、删组件=不再领）；
            # move 的量按整张 MO 展开成台数份额。预发行标志经 bom_line。
            mo_moves = order.production_id.move_raw_ids.filtered(
                lambda m: m.state not in ('done', 'cancel'))
            if order.x_side:
                mo_moves = mo_moves.filtered(
                    lambda m: not m.bom_line_id
                    or m.bom_line_id.x_board_side == order.x_side)
            mo_moves = mo_moves.filtered(
                lambda m: not m.bom_line_id or not m.bom_line_id.x_advance_issue)
            mo_qty = order.production_id.product_qty or 0.0
            batch_ratio = (qty_this / mo_qty) if mo_qty else 0.0
            total_ratio = (order.planned_qty / mo_qty) if mo_qty else 0.0
            open_pickings = order.picking_ids.filtered(lambda p: p.state != 'cancel')
            # 覆盖即止预检：领满份额后（already ≥ 组件份额，批次料物理上
            # 也常被整卷带走），后续领料的组件全部被 already 封顶跳过——
            # 此时不建空领料单
            def _issue_qty_for(move):
                batch_qty = move.product_uom_qty * batch_ratio
                already = order._mes_issued_qty(move.product_id, open_pickings)
                remaining_total = move.product_uom_qty * total_ratio - already
                return min(batch_qty, remaining_total)
            if all(
                _issue_qty_for(move) <= 0.0001
                for move in mo_moves
            ):
                raise UserError(_(
                    'All components of MES order %(order)s are already covered '
                    'by issued reels; nothing to pick.', order=order.name))
            # line-side-material-claim: 先算本车间线边空闲量能覆盖多少，
            # 能覆盖的部分划归（不动库存），差额才生成仓库领入行；全部
            # 能覆盖时不生成领料单（仓管无作业），划归台数记在制令单上
            claim_plan = []
            lead_plan = []
            allocated = {}
            for move in mo_moves:
                qty = _issue_qty_for(move)
                if qty <= 0.0001:
                    continue
                need_base = move.product_uom._compute_quantity(
                    qty, move.product_id.uom_id)
                taken = 0.0
                if use_line_side:
                    taken = order._mes_claim_plan(
                        move.product_id, line_side, need_base, allocated,
                        claim_plan)
                lead_base = need_base - taken
                if lead_base > 0.0001:
                    lead_plan.append(
                        (move, move.product_id.uom_id._compute_quantity(
                            lead_base, move.product_uom)))
            if not lead_plan:
                if not claim_plan:
                    raise UserError(_(
                        'All components of MES order %(order)s are already '
                        'covered by issued reels; nothing to pick.',
                        order=order.name))
                order._mes_apply_claims(claim_plan)
                order.x_line_side_claim_qty = (
                    order.x_line_side_claim_qty or 0.0) + qty_this
                continue
            picking = StockPicking.create({
                'picking_type_id': picking_type.id,
                'origin': order.name,
                'location_id': src.id,
                'location_dest_id': line_side.id,
                'company_id': order.company_id.id,
                'x_mes_order_id': order.id,
                'x_mes_order_qty': qty_this,
            })
            ClaimLine = self.env['sn.wsd.mes.pick.claim.line']
            for product, uom, lot, qty, location in claim_plan:
                ClaimLine.create({
                    'picking_id': picking.id,
                    'mes_order_id': order.id,
                    'product_id': product.id,
                    'product_uom_id': uom.id,
                    'lot_id': lot.id or False,
                    'quantity': qty,
                    'location_id': location.id,
                    'company_id': order.company_id.id,
                })
            for move, qty in lead_plan:
                move_vals = {
                    'product_id': move.product_id.id,
                    'product_uom': move.product_uom.id,
                    'product_uom_qty': qty,
                    'picking_id': picking.id,
                    'location_id': src.id,
                    'location_dest_id': line_side.id,
                    'company_id': order.company_id.id,
                }
                # Exact BOM demand (picking-bom-exact-demand): demand equals
                # the BOM share, no lot pre-picked. After action_confirm the
                # native reservation attaches lots by removal strategy; the
                # scan hook then raises reel material lines to the current
                # lot balance at the source location (over-issue is allowed,
                # the validation posts the line quantity). Non-reel
                # materials keep the reserved demand quantity.
                StockMove.create(move_vals)
            picking.action_confirm()
            pickings |= picking
        return pickings

    def action_generate_over_picking(self, line_vals, reason=False):
        """账外补料（挑料口径，2026-09-12 定稿，取代按台数整份超领）：
        只为显式指定的组件各发指定数量，生成一张 WH/OP 补料单。

        - ``line_vals``：[{'product_id': id, 'qty': float}, ...]，只放要补
          的料；BOM 外的料硬拦
        - 原因必填（Text，落单据 x_over_reason）
        - 台数概念不适用：单头 x_mes_order_qty 记 0；不计净领（picked_qty）、
          不占排产额度、不扩产出配额
        - 物理口径照常：补料的量计入 BOM 行累计（挤占账内领料额度）、
          落线边可供倒冲
        """
        self.ensure_one()
        reason = (reason or '').strip()
        if not reason:
            raise UserError(_('A supplement reason is required.'))
        if not line_vals:
            raise UserError(_('Select at least one component to supplement.'))
        Product = self.env['product.product']
        lines = [(Product.browse(int(vals['product_id'])), float(vals['qty']))
                 for vals in line_vals]
        if any(qty <= 0.0001 for _product, qty in lines):
            raise UserError(_('Every supplement quantity must be positive.'))
        order = self
        if order.state not in ('released', 'picked', 'in_progress'):
            raise UserError(_(
                'Only active MES orders (released, picked or in progress) '
                'can supplement material (current: %s).', order.state))
        production = order.production_id
        bom = production.bom_id
        if not bom:
            raise UserError(_(
                'No BOM on the manufacturing order; cannot generate '
                'the supplement.'))
        # 补料范围 = MO 组件（与领料同源）：MO 上加的行（如替代料）可补
        side_products = production.move_raw_ids.filtered(
            lambda m: m.state not in ('done', 'cancel')).mapped('product_id')
        if order.x_side:
            side_products = production.move_raw_ids.filtered(
                lambda m: m.state not in ('done', 'cancel')
                and (not m.bom_line_id
                     or m.bom_line_id.x_board_side == order.x_side)
            ).mapped('product_id')
        for product, _qty in lines:
            if product not in side_products:
                raise UserError(_(
                    'Component %(product)s is not part of the BoM of MES '
                    'order %(order)s; supplements stay within its BoM.',
                    product=product.display_name, order=order.name))
        line_side = order.production_line_id.workshop_id.component_location_id
        if not line_side:
            raise UserError(_(
                'Workshop %(workshop)s has no component (line-side) location '
                'configured; set it before generating the supplement.',
                workshop=order.production_line_id.workshop_id.display_name))
        warehouse = production.picking_type_id.warehouse_id
        src = warehouse.lot_stock_id if warehouse else False
        if not warehouse or not src or src == line_side:
            raise UserError(_(
                'The warehouse stock location of MES order %(order)s is '
                'missing or equals the line-side location.', order=order.name))
        picking_type = order._mes_over_pick_picking_type(warehouse)
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': order.name,
            'location_id': src.id,
            'location_dest_id': line_side.id,
            'company_id': order.company_id.id,
            'x_mes_order_id': order.id,
            'x_mes_order_qty': 0.0,
            'x_is_over_pick': True,
            'x_over_reason': reason,
        })
        for product, qty in lines:
            self.env['stock.move'].create({
                'product_id': product.id,
                'product_uom': product.uom_id.id,
                'product_uom_qty': qty,
                'picking_id': picking.id,
                'location_id': src.id,
                'location_dest_id': line_side.id,
                'company_id': order.company_id.id,
            })
        picking.action_confirm()
        return picking

    def _mes_issued_qty(self, product, pickings):
        """BOM 行累计已发量（物理口径，open+done 单据均计）。退货单
        （负台数）按负方向参与——退料回补额度，而不是被当作又一次发放
        （mes-picking-lifecycle R2）。"""
        self.ensure_one()
        issued = 0.0
        for picking in pickings:
            sign = -1.0 if picking.x_mes_order_qty < 0 else 1.0
            for move in picking.move_ids.filtered(lambda m: m.product_id == product):
                issued += sign * move.product_uom_qty
            # 线边划归同样挤占 BOM 行累计额度（物理口径）：划归的量已经
            # 落在本车间线边归本单使用，不能因"没有仓库领入行"就允许再领
            # （line-side-material-claim）
            for claim in picking.x_claim_line_ids.filtered(
                    lambda l: l.product_id == product):
                issued += sign * claim.quantity
        return issued

    def action_open_return_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Return Material'),
            'res_model': 'sn.wsd.mes.return.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_mes_order_id': self.id},
        }

    def action_generate_return(self, qty=None):
        """生成一张反向领料单：按 ``qty`` 台的 BOM 份额把组件从线边退回
        仓库主库位。单据 ``x_mes_order_qty`` 记负数（净额账本约定）。

        Reel materials (product category flagged as reel material) return as
        whole reels by FEFO, one reel per line. Every other material,
        including lot-tracked materials that are not reel materials, returns
        its actual quantity capped by what the line side holds."""
        StockMove = self.env['stock.move']
        StockPicking = self.env['stock.picking']
        StockQuant = self.env['stock.quant']
        for order in self:
            if qty is None:
                qty = order.picked_qty
            if qty <= 0.0001:
                raise UserError(_(
                    'Nothing picked to return on MES order %(order)s.',
                    order=order.name))
            if qty > order.picked_qty + 0.0001:
                raise UserError(_(
                    'Over-return: %(qty)s units exceed the %(net)s net picked '
                    'units of %(order)s.',
                    qty=qty, net=order.picked_qty, order=order.name))
            production = order.production_id
            bom = production.bom_id
            if not bom:
                raise UserError(_(
                    'No BOM on the manufacturing order; cannot generate '
                    'the return.'))
            line_side = order.production_line_id.workshop_id.component_location_id
            if not line_side:
                raise UserError(_(
                    'Workshop %(workshop)s has no component (line-side) '
                    'location configured; set it before generating the return.',
                    workshop=order.production_line_id.workshop_id.display_name,
                ))
            warehouse = production.picking_type_id.warehouse_id
            if not warehouse or not warehouse.lot_stock_id:
                raise UserError(_(
                    'The manufacturing order of %(order)s has no warehouse; '
                    'cannot generate the return.', order=order.name))
            dest = warehouse.lot_stock_id
            picking_type = order._mes_return_picking_type(warehouse)
            # 退料源 = MO 组件（与领料同源）：MO 增删组件同步反映
            mo_qty = production.product_qty or 0.0
            batch_ratio = (qty / mo_qty) if mo_qty else 0.0
            return_moves = production.move_raw_ids.filtered(
                lambda m: m.state not in ('done', 'cancel')
                and (not m.bom_line_id or not m.bom_line_id.x_advance_issue))
            picking = StockPicking.create({
                'picking_type_id': picking_type.id,
                'origin': order.name,
                'location_id': line_side.id,
                'location_dest_id': dest.id,
                'company_id': order.company_id.id,
                'x_mes_order_id': order.id,
                'x_mes_order_qty': -qty,
            })
            created_any = False
            for line in return_moves:
                qty_line = line.product_uom_qty * batch_ratio
                if qty_line <= 0.0001:
                    continue
                move_vals = {
                    'product_id': line.product_id.id,
                    'product_uom': line.product_uom.id,
                    'product_uom_qty': qty_line,
                    'picking_id': picking.id,
                    'location_id': line_side.id,
                    'location_dest_id': dest.id,
                    'company_id': order.company_id.id,
                }
                if line.product_id.tracking == 'lot' \
                        and line.product_id._is_reel_material():
                    # Whole-reel return, reel materials only: line-side lots
                    # are taken FEFO until the share is covered, one reel per
                    # line; a lot already consumed returns nothing.
                    need_base = line.product_uom._compute_quantity(
                        qty_line, line.product_id.uom_id)
                    reels = order._mes_issue_reel_lines(
                        line.product_id, line_side, need_base)
                    if not reels:
                        continue
                    # 退料解留（line-side-mo-reservation）：退回量先从 MO
                    # 线边预留释放，退料单自身的 move line 随即占用该量
                    # （直接建行即占用）；解留在建行之前，避免把 quant
                    # 预留顶过 quantity
                    for ret_lot, reel_qty in reels:
                        order._mes_release_line_side_reservation(
                            line.product_id, ret_lot, reel_qty)
                    move_vals['product_uom_qty'] = line.product_id.uom_id._compute_quantity(
                        sum(reel_qty for _lot, reel_qty in reels),
                        line.product_uom)
                    move_vals['move_line_ids'] = [(0, 0, {
                        'picking_id': picking.id,
                        'product_id': line.product_id.id,
                        'product_uom_id': line.product_id.uom_id.id,
                        'quantity': reel_qty,
                        'lot_id': lot.id,
                        'lot_name': lot.name,
                        'location_id': line_side.id,
                        'location_dest_id': dest.id,
                        'company_id': order.company_id.id,
                    }) for lot, reel_qty in reels]
                else:
                    # Everything else (loose material and lot-tracked
                    # materials that are not reel materials) returns its
                    # actual quantity, capped by what the line side holds
                    # (what backflush already consumed cannot come back).
                    groups = StockQuant._read_group(
                        [('product_id', '=', line.product_id.id),
                         ('location_id', '=', line_side.id)],
                        groupby=[], aggregates=['quantity:sum'],
                    )
                    available_base = (groups[0][0] or 0.0) if groups else 0.0
                    available = line.product_id.uom_id._compute_quantity(
                        available_base, line.product_uom)
                    qty_line = min(qty_line, available)
                    if qty_line <= 0.0001:
                        continue
                    # 散料同理：先解留再建 move，confirm 时的原生预留
                    # 只在解留后的自由量上找料
                    order._mes_release_line_side_reservation(
                        line.product_id, self.env['stock.lot'],
                        line.product_uom._compute_quantity(
                            qty_line, line.product_id.uom_id))
                    move_vals['product_uom_qty'] = qty_line
                StockMove.create(move_vals)
                created_any = True
            if not created_any:
                picking.action_cancel()
                raise UserError(_(
                    'No component of MES order %(order)s is left on the line '
                    'side to return.', order=order.name))
            picking.action_confirm()
        return True

    def _mes_issue_reel_lines(self, product, src, need_qty):
        """整卷退料的挑卷（picking-bom-exact-demand 后仅退料使用；领料侧
        批次由原生预留挂批）：按 FEFO（先到期，再先进）取 ``src`` 库位在库
        批次的**当前余量**，累计覆盖 ``need_qty``（产品基本单位）即止。
        在途互斥（mes-picking-lifecycle R4）：同制令单未验证退料单已挑
        走的批次量先从在库量中扣减，避免两张在途单挑中同一卷。
        返回 [(lot, qty)]；无可发批次时返回空（该行不退）。"""
        self.ensure_one()
        need = product.uom_id.round(need_qty or 0.0)
        if need <= 0:
            return []
        groups = self.env['stock.quant']._read_group(
            [
                ('product_id', '=', product.id),
                ('location_id', '=', src.id),
                ('lot_id', '!=', False),
                ('quantity', '>', 0),
            ],
            groupby=['lot_id'],
            aggregates=['quantity:sum'],
        )
        by_lot = {lot: (total or 0.0) for lot, total in groups}
        # 同单在途占用：未验证退料单上挂在 src（线边）的批次行；领料侧
        # 在途行挂在仓库，location 不同，天然不参与
        open_pickings = self.picking_ids.filtered(
            lambda p: p.state not in ('done', 'cancel'))
        for picking in open_pickings:
            for line in picking.move_line_ids.filtered(
                    lambda l: l.product_id == product
                    and l.lot_id and l.location_id == src):
                if line.lot_id.id in {lot.id for lot in by_lot}:
                    by_lot[line.lot_id] -= line.quantity
        lines = []
        covered = 0.0
        # 在制占用（line-side-mo-reservation）：优先退本单 MO 占用的卷，
        # 再按 FEFO 退自由卷——退回量与解留量同批对上
        own_lots = {
            lot.id for lot in self._mes_mo_line_side_move_lines().filtered(
                lambda ml: ml.product_id == product and ml.lot_id)}

        def _own_first(lot):
            return 0 if lot.id in own_lots else 1

        for lot in sorted(by_lot, key=lambda l: (
                _own_first(l), l.removal_date or '9999-12-31', l.id)):
            available = by_lot[lot]
            if available <= 0:
                continue
            lines.append((lot, available))
            covered += available
            if covered + 0.0001 >= need:
                break
        return lines

    def action_open_pickings(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Material Pickings'),
            'res_model': 'stock.picking',
            'view_mode': 'list,form',
            'domain': [('x_mes_order_id', '=', self.id)],
            'context': {'default_x_mes_order_id': self.id},
        }

    def action_open_paired_order(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'sn.wsd.mes.order',
            'res_id': self.x_paired_order_id.id,
            'view_mode': 'form',
        }

    def action_open_sn_ledger(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('SN Operation History'),
            'res_model': 'sn.wsd.serial.operation.history',
            'view_mode': 'list',
            'domain': [('mes_order_id', '=', self.id)],
            'context': {'search_default_g_serial': 1},
        }

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for order in self:
            order.picking_count = len(order.picking_ids)

    def _sn_sequence(self):
        """SN numbering sequence of this order's product (the product-level
        shared sequence; the prefix stays empty until drawing numbers are
        configured, test phase)."""
        self.ensure_one()
        return self.production_id._sn_product_sequence()

    def generate_sn(self):
        """Reserve the next SN identity for this order (device calls the
        next-sn endpoint; the order form button generates in batch)."""
        self.ensure_one()
        return self.env['sn.wsd.serial.identity'].generate_for_production(
            self.production_id, origin_type='manual')

    def action_generate_sns(self, quantity=1):
        self.ensure_one()
        identities = self.env['sn.wsd.serial.identity']
        for _index in range(int(quantity)):
            identities |= self.generate_sn()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Generated SNs'),
            'res_model': 'sn.wsd.serial.identity',
            'view_mode': 'list',
            'domain': [('id', 'in', identities.ids)],
        }

class StockMoveMesOrderShell(models.Model):
    """MES 制令单的 MO 组件需求壳（line-side-mo-reservation）。

    原生 `_action_assign` 按移出策略在 ``child_of move.location_id`` 全院
    FIFO 找料，`_trigger_assign` 等联动会在任意仓库过账后触发它——后到
    单据刚送达线边的料会被先到的 MO 抢先占走。MES 需求壳的唯一建留者
    是 ``sn.wsd.mes.order._mes_assign_mo_line_side``（领料/补料验证后、
    按送达顺序记名到 MO），这里对原生 assign 整体跳过。
    """
    _inherit = 'stock.move'

    def _action_assign(self, force_qty=False):
        shells = self.filtered(lambda m: (
            not m.picking_id
            and m.raw_material_production_id.x_mes_order_ids
            and m.state not in ('done', 'cancel')))
        super(StockMoveMesOrderShell, self - shells)._action_assign(
            force_qty=force_qty)


class StockPickingMesOrder(models.Model):
    """Link a material picking back to its MES order (F5).

    ``x_mes_order_qty`` carries the finished-unit quantity this picking
    covers; validating a picking advances the linked MES order through the
    single transition point ``_update_pick_state`` (PRD I4).
    """
    _inherit = 'stock.picking'

    x_mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='MES Order',
        ondelete='set null', index=True, check_company=True, copy=False,
    )
    x_mes_order_qty = fields.Float(
        string='MES Order Units', copy=False,
        help='Finished-unit quantity this picking covers; used to '
             'accumulate the MES order picked quantity.',
    )
    x_is_over_pick = fields.Boolean(
        string='Over-pick', copy=False,
        help='This picking issues material beyond the planned quantity.',
    )
    x_over_reason = fields.Text(
        string='Over-pick Reason', copy=False,
    )
    x_claim_line_ids = fields.One2many(
        'sn.wsd.mes.pick.claim.line', 'picking_id',
        string='Line-side Claims', copy=False,
        help='Quantities taken from free line-side stock instead of the '
             'warehouse. They do not move any stock: validating the picking '
             'assigns them to the MES order.',
    )

    def action_open_mes_order(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('MES Order'),
            'res_model': 'sn.wsd.mes.order',
            'view_mode': 'form',
            'res_id': self.x_mes_order_id.id,
        }

    def _mes_reclaim_shortage(self):
        """Move the warehouse shortfall of a requisition onto line-side claims.

        A requisition is a snapshot of the moment it was created: the upstream
        order often finishes its receipt a few minutes later, so the picking was
        built with a "take it from the warehouse" line while the material is now
        sitting in the free line-side stock. Validating such a picking can only
        fail with a shortage, and the shop floor ends up pushing the material
        back into stock to feed it (pick-validate-reclaim).

        Before validation, recompute the split: only the quantity the source
        location really cannot cover is converted into a line-side claim (no
        stock moves, only ownership). The warehouse line shrinks accordingly.
        When the whole picking ends up claimed, it is cancelled and its units
        are booked as claimed units, exactly like the pure-claim path of
        ``action_generate_picking``.

        :return: recordset of pickings cancelled because they became claim-only.
        """
        cancelled = self.browse()
        ClaimLine = self.env['sn.wsd.mes.pick.claim.line']
        for picking in self.filtered(lambda p: p.state not in ('done', 'cancel')):
            order = picking.x_mes_order_id
            warehouse = picking.picking_type_id.warehouse_id
            if not order or not warehouse or order.state in ('done', 'cancelled'):
                continue
            if picking.picking_type_id != warehouse.picking_type_issue_id:
                continue
            line_side = order._mes_line_side_location()
            if not line_side:
                continue
            mo_moves = order.production_id.move_raw_ids.filtered(
                lambda m: m.state not in ('done', 'cancel'))
            # Claims already on this picking hold their share of the free
            # line-side stock, so a retried validation never claims twice.
            allocated = {
                (line.product_id.id, line.lot_id.id or 0): line.quantity
                for line in picking.x_claim_line_ids}
            claims = []
            for move in picking.move_ids.filtered(
                    lambda m: m.state not in ('done', 'cancel')):
                # A line already scanned/picked by hand is a human decision.
                if move.picked:
                    continue
                if not mo_moves.filtered(
                        lambda m: m.product_id == move.product_id):
                    continue
                rounding = move.product_uom.rounding
                missing = move.product_uom_qty - move.quantity
                if float_compare(missing, 0.0, precision_rounding=rounding) <= 0:
                    continue
                missing_base = move.product_uom._compute_quantity(
                    missing, move.product_id.uom_id)
                available = order._mes_warehouse_available(
                    move.product_id, move.location_id)
                short_base = missing_base - available
                if short_base <= 0.0001:
                    continue
                plan = []
                taken = order._mes_claim_plan(
                    move.product_id, line_side, short_base, allocated, plan)
                if taken <= 0.0001:
                    continue
                claims.extend(plan)
                taken_uom = move.product_id.uom_id._compute_quantity(
                    taken, move.product_uom)
                move.product_uom_qty = max(
                    move.quantity, move.product_uom_qty - taken_uom)
                if (float_compare(move.product_uom_qty, 0.0,
                                  precision_rounding=rounding) <= 0
                        and float_compare(move.quantity, 0.0,
                                          precision_rounding=rounding) <= 0):
                    move._do_unreserve()
                    move.unlink()
            if claims:
                lines = ClaimLine.create([{
                    'picking_id': picking.id,
                    'mes_order_id': order.id,
                    'product_id': product.id,
                    'product_uom_id': uom.id,
                    'lot_id': lot.id or False,
                    'quantity': qty,
                    'location_id': location.id,
                    'company_id': order.company_id.id,
                } for product, uom, lot, qty, location in claims])
                order.message_post(body=_(
                    'Requisition %(picking)s could not be covered by the '
                    'warehouse: the shortfall was claimed from the free '
                    'line-side stock of %(location)s at validation time.',
                    picking=picking.display_name,
                    location=line_side.display_name))
            # The warehouse may have received the goods while the picking was
            # waiting: re-run availability so the remaining lines can ship.
            leftover = picking.move_ids.filtered(
                lambda m: m.state not in ('done', 'cancel') and not m.picked)
            if leftover:
                leftover._action_assign()
            if not picking.move_ids:
                # Become a pure claim, exactly like action_generate_picking:
                # cancel the empty picking, book the units as claimed units and
                # reserve the claim now (the done hook will not run on it).
                units = picking.x_mes_order_qty or 0.0
                if units:
                    order.x_line_side_claim_qty = (
                        order.x_line_side_claim_qty or 0.0) + units
                picking.x_claim_line_ids._mes_claim_reserve()
                picking.action_cancel()
                cancelled |= picking
        return cancelled

    def button_validate(self):
        # pick-validate-reclaim: a requisition built before the upstream receipt
        # reached the line side would fail on a shortage the warehouse cannot
        # cover. Re-split it against the current line-side free stock first.
        reclaimed = self._mes_reclaim_shortage()
        targets = self - reclaimed
        res = super(StockPickingMesOrder, targets).button_validate() \
            if targets else True
        # single-point released -> picked transition; _update_pick_state
        # itself skips orders that are no longer released (cancelled etc.)
        self.mapped('x_mes_order_id')._update_pick_state()
        # 领料/补料过账后的在制占用（line-side-material-claim）：
        # 1) 先执行划归明细——按批次把线边空闲量记到本单名下（料不动）；
        # 2) 再按本次**实际领入量**记名（含整卷带量超发），不再按需求缺口
        #    占量，否则超发余量会无主、被别的单扣走。
        # 作业类型只认仓库专设的领料/补料类型（不能按 code='internal'
        # 盲搜——质量控制类型同为 internal）。退料（WH/MR）不在此列。
        for picking in self.filtered(lambda p: p.state == 'done'):
            order = picking.x_mes_order_id
            warehouse = picking.picking_type_id.warehouse_id
            if not order or not warehouse:
                continue
            if picking.picking_type_id not in (
                    warehouse.picking_type_issue_id
                    | warehouse.picking_type_over_pick_id):
                continue
            picking.x_claim_line_ids._mes_claim_reserve()
            order._mes_assign_from_lines(picking)
        return res


class MrpBomLineMesAdvanceIssue(models.Model):
    """Pre-issue flag on BOM lines (架构设计 2.4).

    Materials flagged here (solder paste and the like) are issued to the
    line side ahead of time and are excluded from MES-order pickings (PRD
    F5 R1 / D8). Flagging is done on the BOM itself; no management view.
    """
    _inherit = 'mrp.bom.line'

    x_advance_issue = fields.Boolean(
        string='Advance Issue',
        help='Pre-issued to the line side; excluded from MES order pickings.',
    )


class StockWarehouseMesIssue(models.Model):
    """Dedicated per-warehouse "Material Issue" operation type for MES
    requisitions (领料单)."""
    _inherit = 'stock.warehouse'

    picking_type_issue_id = fields.Many2one(
        'stock.picking.type', string='Material Issue Operation',
        copy=False,
        help='Internal operation type used by MES-order material requisitions; '
             'created on first use.',
    )
    picking_type_return_id = fields.Many2one(
        'stock.picking.type', string='Material Return Operation',
        copy=False,
        help='Internal operation type used by MES-order material returns; '
             'created on first use.',
    )
    picking_type_over_pick_id = fields.Many2one(
        'stock.picking.type', string='Material Over-pick Operation',
        copy=False,
        help='Internal operation type used by MES-order over-picks (beyond '
             'the plan); created on first use.',
    )
    picking_type_receipt_id = fields.Many2one(
        'stock.picking.type', string='Finished Goods Receipt Operation',
        copy=False,
        help='Internal operation type used by MES-order completion receipts; '
             'created on first use.',
    )


class MesOrderOnlineLog(models.Model):
    """Who put a MES order online / offline, and when (上下线日志)."""

    _name = 'sn.wsd.mes.order.log'
    _description = 'MES Order Online Log'
    _order = 'date desc, id desc'

    mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', required=True, ondelete='cascade', index=True,
        check_company=True,
    )
    action = fields.Selection(
        [('online', 'Go Online'), ('offline', 'Go Offline')],
        string='Action', required=True, index=True,
    )
    user_id = fields.Many2one(
        'res.users', string='User', default=lambda self: self.env.user,
        required=True, index=True,
    )
    date = fields.Datetime(string='Date', default=fields.Datetime.now,
                           required=True, index=True)
    company_id = fields.Many2one(
        'res.company', related='mes_order_id.company_id', store=True,
    )
