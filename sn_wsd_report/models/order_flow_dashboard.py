# -*- coding: utf-8 -*-
from odoo import api, fields, models, _

# 看板为厂内中文大屏，标签直接固定中文（与本模块其它大屏一致）
NODE_LABELS = [
    ('sale', '销售接单'),
    ('material', '物料齐套'),
    ('production', '生产开工'),
    ('stations', '工序过站'),
    ('test', '质量检测'),
    ('receipt', '完工入库'),
    ('delivery', '销售发货'),
]

SALE_STATE_LABELS = {
    'draft': '报价单',
    'sent': '报价已发送',
    'sale': '销售订单',
    'done': '已锁定',
    'cancel': '已取消',
}

MO_STATE_LABELS = {
    'draft': '草稿',
    'confirmed': '已确认',
    'progress': '生产中',
    'to_close': '待关闭',
    'done': '已完工',
    'cancel': '已取消',
}

PICKING_STATE_LABELS = {
    'draft': '草稿',
    'waiting': '等待',
    'confirmed': '待处理',
    'assigned': '已就绪',
    'done': '已完成',
    'cancel': '已取消',
}

# 精简 MES 内核直接复用原生 mrp.production 展示，不再有独立制令单层；
# 这里保留节点上的工单状态标签（MO 状态口径）。
MES_STATE_LABELS = MO_STATE_LABELS

RESULT_LABELS = {
    'pass': '通过',
    'fail': '不良',
    'hold': '挂起',
}

# 在制单元状态（mes.unit.state）
WIP_UNIT_STATES = ('in_progress', 'ng', 'in_repair')


class SnWsdOrderFlowDashboardService(models.AbstractModel):
    _name = 'sn.wsd.order.flow.dashboard.service'
    _description = 'Order Full-Flow Dashboard Service'

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _dt_str(self, dt):
        if not dt:
            return ''
        local = fields.Datetime.context_timestamp(self, dt)
        return local.strftime('%Y-%m-%d %H:%M')

    def _day_str(self, dt):
        if not dt:
            return ''
        local = fields.Datetime.context_timestamp(self, dt)
        return local.strftime('%m-%d %H:%M')

    def _node(self, key, status, title, time_str, qty_text, detail=''):
        return {
            'key': key,
            'label': dict(NODE_LABELS).get(key, key),
            'status': status,  # pending / active / done
            'title': title,
            'time': time_str,
            'qty': qty_text,
            'detail': detail,
        }

    # ------------------------------------------------------------------
    # main entry
    # ------------------------------------------------------------------
    @api.model
    def get_order_flow_data(self, so_id=None):
        SaleOrder = self.env['sale.order']
        Production = self.env['mrp.production']
        today = fields.Date.context_today(self)
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())

        orders = SaleOrder.search([], order='date_order desc, id desc', limit=12)
        order = SaleOrder.browse(int(so_id)) if so_id else orders[:1]
        if not order:
            return {
                'summary': {
                    'order_count': 0,
                    'in_production': 0,
                    'done_output': 0,
                    'shipped_qty': 0,
                    'today_date': fields.Date.to_string(today),
                    'refresh_time': now.strftime('%Y-%m-%d %H:%M:%S'),
                },
                'order_options': [],
                'nodes': [],
                'stations': [],
                'tests': [],
                'traces': [],
                'order_info': {},
            }

        # ------------------------------------------------------------------
        # linked records
        # ------------------------------------------------------------------
        # 原生 MO 通过 origin 关联销售订单；sale_mrp 桥接模块安装时再用
        # sale_line_id 直连销售订单行兜底。一个销售订单可能拆多张 MO，
        # 全部取出后取首张展开流程。
        mos = Production.search([('origin', '=', order.name)])
        if not mos and 'sale_line_id' in Production._fields:
            mos = Production.search(
                [('sale_line_id', 'in', order.order_line.ids)])
        mo = mos[:1]
        # 精简 MES 内核的工艺路线挂在 MO 上（mes_route_id），工序即
        # mes.route.node（按 sequence 排列的 DAG 节点）。
        mroute = mo.mes_route_id if mo else self.env['mes.route']
        mops = mroute.node_ids.sorted('sequence') if mroute else \
            self.env['mes.route.node']

        pickings = self.env['stock.picking'].search([
            ('origin', '=', order.name), ('state', '!=', 'cancel')])
        delivery = pickings.filtered(
            lambda p: p.picking_type_id.code == 'outgoing')[:1]
        # 领料单：原生 MO 关联调拨（picking_ids，按生产组聚合）
        issue_pickings = mo.picking_ids.filtered(
            lambda p: p.state != 'cancel') if mo else \
            self.env['stock.picking']
        issue_done = issue_pickings.filtered(lambda p: p.state == 'done')
        # 完工入库：包含该 MO 成品移动的调拨（stock.move.production_id）
        receipt_domain = [
            ('move_ids.production_id', '=', mo.id),
            ('state', '!=', 'cancel'),
        ] if mo else [('id', '=', 0)]
        receipt = self.env['stock.picking'].search(
            receipt_domain, order='id desc', limit=1)

        # ------------------------------------------------------------------
        # node status
        # ------------------------------------------------------------------
        planned_qty = mo.product_qty if mo else 0.0
        # qty_produced 是原生 mrp.production 的已产出量（完工入库口径）；
        # 在制单元（mes.unit）停在 in_progress / ng / in_repair 状态即为在制。
        output_qty = mo.qty_produced if mo else 0.0
        done_qty = mo.qty_produced if mo else 0.0
        wip_qty = self.env['mes.unit'].search_count(
            [('mo_id', '=', mo.id), ('state', 'in', WIP_UNIT_STATES)]
        ) if mo else 0

        # 节点 1：销售接单
        sale_time = self._dt_str(order.date_order)
        sale_node = self._node(
            'sale', 'done' if order.state in ('sale', 'done') else 'active',
            _('%s · %s') % (order.name, order.partner_id.name or ''),
            sale_time,
            _('%s 台 / ¥%s') % (
                self._fmt_qty(sum(order.order_line.mapped('product_uom_qty'))),
                '{:,.0f}'.format(order.amount_untaxed or 0.0)),
        )

        # 节点 2：物料齐套
        if issue_pickings:
            all_done = all(p.state == 'done' for p in issue_pickings)
            last_dt = max(
                (p.date_done for p in issue_done if p.date_done), default=None)
            material_node = self._node(
                'material', 'done' if all_done else 'active',
                _('领料 %s 单') % len(issue_pickings),
                self._dt_str(last_dt) if all_done else _('发料中'),
                self._fmt_qty(self._picked_qty(issue_done)),
            )
        else:
            material_node = self._node(
                'material', 'pending', _('待领料'), '', '')

        # 节点 3：生产开工
        if mo:
            started = mo.state in ('progress', 'to_close', 'done')
            mo_time = self._dt_str(mo.date_start or mo.create_date)
            production_node = self._node(
                'production', 'done' if started else 'active',
                _('%s · %s') % (mo.name, mo.product_id.display_name or ''),
                mo_time,
                _('%s 台') % self._fmt_qty(mo.product_qty),
                MO_STATE_LABELS.get(mo.state, mo.state),
            )
        else:
            production_node = self._node(
                'production', 'pending', _('待排产'), '', '')

        # 节点 4：工序过站
        stations = self._station_rows(mo, mops, planned_qty)
        if stations:
            passed_total = sum(s['passed'] for s in stations)
            last_exit = max(
                (s['out_dt'] for s in stations if s['out_dt']), default=None)
            all_passed = output_qty and output_qty + 0.0001 >= planned_qty
            stations_node = self._node(
                'stations', 'done' if all_passed else 'active',
                _('%s 道工序 · 在制 %s') % (
                    len(stations), self._fmt_qty(wip_qty)),
                self._day_str(last_exit) if last_exit else '',
                self._fmt_qty(passed_total),
            )
        else:
            stations_node = self._node(
                'stations', 'pending', _('待上线'), '', '')

        # 节点 5：质量测试
        tests = self.env['mes.test.record'].search(
            [('mo_id', '=', mo.id)] if mo else
            [('id', '=', 0)], order='start_time desc', limit=40)
        test_total = len(tests)
        test_ok = len(tests.filtered(lambda t: t.result == 'pass'))
        test_ng = len(tests.filtered(lambda t: t.result == 'fail'))
        test_last = tests[:1]
        test_node = self._node(
            'test', 'done' if test_total and (mo and mo.state == 'done')
            else ('active' if test_total else 'pending'),
            _('直通率 %s%%') % (
                round(test_ok / test_total * 100.0, 1) if test_total else '0'),
            self._dt_str(test_last.start_time) if test_last else '',
            _('%s / %s 笔') % (self._fmt_qty(test_ok), self._fmt_qty(test_total)),
            _('NG %s') % self._fmt_qty(test_ng) if test_ng else '',
        )

        # 节点 6：完工入库
        if done_qty:
            receipt_node = self._node(
                'receipt',
                'done' if done_qty + 0.0001 >= planned_qty else 'active',
                _('完工入库 %s') % (receipt.name or ''),
                self._dt_str(
                    max((p.date_done for p in
                         self.env['stock.picking'].search(
                             receipt_domain + [('state', '=', 'done')])
                         if p.date_done),
                        default=None)),
                self._fmt_qty(done_qty),
            )
        else:
            receipt_node = self._node(
                'receipt', 'pending', _('待完工'), '', '')

        # 节点 7：销售发货
        if delivery:
            delivery_node = self._node(
                'delivery', 'done' if delivery.state == 'done' else 'active',
                _('%s · %s') % (
                    delivery.name,
                    PICKING_STATE_LABELS.get(delivery.state, delivery.state)),
                self._dt_str(delivery.date_done),
                self._fmt_qty(sum(
                    delivery.move_ids.mapped('quantity')) or 0.0),
            )
        else:
            delivery_node = self._node(
                'delivery', 'pending', _('待发货'), '', '')

        nodes = [sale_node, material_node, production_node, stations_node,
                 test_node, receipt_node, delivery_node]

        # ------------------------------------------------------------------
        # 明细：测试记录 / SN 追踪
        # ------------------------------------------------------------------
        test_rows = [{
            'time': self._dt_str(t.start_time),
            'serial_no': t.unit_id.sn or '-',
            'station': t.equipment_code or '-',
            'test_type': t.node_id.name or '-',
            'result': t.result,
            'result_label': RESULT_LABELS.get(t.result, t.result),
            'cycle_sec': round(t.duration_sec or 0.0, 1),
            'status': 'danger' if t.result == 'fail' else 'normal',
        } for t in tests[:10]]

        histories = self.env['mes.pass.log'].search(
            [('mo_id', '=', mo.id)] if mo else [('id', '=', 0)],
            order='pass_time desc, id desc', limit=14)
        trace_rows = [{
            'time': self._dt_str(h.pass_time),
            'serial_no': h.unit_id.sn or '-',
            'station': h.workcenter_id.code or '-',
            'operation': h.node_id.name or '-',
            'result': h.result,
            'result_label': RESULT_LABELS.get(h.result, h.result),
            'status': 'danger' if h.result == 'fail' else 'normal',
        } for h in histories]

        # ------------------------------------------------------------------
        # summary
        # ------------------------------------------------------------------
        shipped = 0.0
        if delivery and delivery.state == 'done':
            shipped = sum(delivery.move_ids.mapped('quantity'))
        return {
            'summary': {
                'order_count': len(orders),
                # 在产口径取原生生产订单进行中状态数
                'in_production': Production.search_count(
                    [('state', 'in', ('confirmed', 'progress'))]),
                'done_output': output_qty,
                'wip_qty': wip_qty,
                'shipped_qty': shipped,
                'today_date': fields.Date.to_string(today),
                'refresh_time': now.strftime('%Y-%m-%d %H:%M:%S'),
                'is_demo': False,
            },
            'order_options': [{
                'id': o.id,
                'name': o.name,
                'partner': o.partner_id.name or '-',
                'product': (o.order_line[:1].product_id.display_name or '-'),
                'qty': self._fmt_qty(
                    sum(o.order_line.mapped('product_uom_qty'))),
            } for o in orders],
            'current_order_id': order.id,
            'nodes': nodes,
            'stations': [self._station_public(s) for s in stations],
            'tests': test_rows,
            'traces': trace_rows,
            'order_info': {
                'name': order.name,
                # 客户优先取销售订单
                'partner': order.partner_id.name or '-',
                'product': order.order_line[:1].product_id.display_name or '-',
                'qty': self._fmt_qty(
                    sum(order.order_line.mapped('product_uom_qty'))),
                'amount': '{:,.2f}'.format(order.amount_untaxed or 0.0),
                'date_order': self._dt_str(order.date_order),
                'state': SALE_STATE_LABELS.get(order.state, order.state),
                'mo_name': mo.name if mo else '-',
                'mo_state': MO_STATE_LABELS.get(mo.state, mo.state) if mo else '-',
                # 兼容前端字段：精简内核无独立制令单，直接回填 MO 信息
                'mes_name': mo.name if mo else '-',
                'mes_state': MES_STATE_LABELS.get(mo.state, mo.state) if mo else '-',
                'line': self._mo_line_name(mo),
                'plan_date': self._dt_str(mo.date_start) if mo
                    and mo.date_start else '-',
                'planned_qty': self._fmt_qty(planned_qty),
                'output_qty': self._fmt_qty(output_qty),
                # 完成进度取产出÷排产（qty_produced 为完工入库口径）
                'progress_rate': round(
                    (mo.qty_produced or 0.0) / mo.product_qty * 100.0, 1)
                    if mo and mo.product_qty else 0.0,
            },
        }

    def _fmt_qty(self, value):
        value = value or 0.0
        return ('%d' % round(value)) if abs(value - round(value)) < 0.001 \
            else '%.1f' % value

    def _mo_line_name(self, mo):
        """生产订单所属产线：取首个工序工位所在产线。"""
        if not mo or not mo.workorder_ids:
            return '-'
        workcenter = mo.workorder_ids[:1].workcenter_id
        if workcenter and workcenter.parent_id \
                and workcenter.parent_id.wc_type == 'line':
            return workcenter.parent_id.name or '-'
        return '-'

    def _picked_qty(self, issue_done):
        """已领料数量：领料单已完成移动的数量合计。"""
        return sum(
            issue_done.move_ids.filtered(lambda m: m.state == 'done')
            .mapped('quantity')) or 0.0

    # ------------------------------------------------------------------
    # station rows
    # ------------------------------------------------------------------
    def _station_rows(self, mo, mops, planned_qty):
        rows = []
        if not mo:
            return rows
        PassLog = self.env['mes.pass.log']
        Unit = self.env['mes.unit']
        for m_op in mops:
            histories = PassLog.search([
                ('mo_id', '=', mo.id), ('node_id', '=', m_op.id)])
            wips = Unit.search_count([
                ('mo_id', '=', mo.id), ('current_node_id', '=', m_op.id),
                ('state', 'in', WIP_UNIT_STATES)])
            ok_histories = histories.filtered(lambda h: h.result == 'pass')
            passed_sns = set(ok_histories.mapped('unit_id').ids)
            ng_sns = set(histories.filtered(
                lambda h: h.result == 'fail').mapped('unit_id').ids)
            out_dts = ok_histories.mapped('pass_time')
            workcenter = m_op._business_workcenter_ids()[:1]
            rows.append({
                'op_id': m_op.id,
                'step_code': m_op.code or '-',
                'name': m_op.name or '-',
                'workcenter': (workcenter.code or workcenter.name or '-')
                    if workcenter else '-',
                'passed': len(passed_sns),
                'wip': wips,
                'ng': len(ng_sns),
                'qty_total': planned_qty,
                'pass_rate': round(len(passed_sns) / planned_qty * 100.0, 1)
                    if planned_qty else 0.0,
                'in_dt': min(histories.mapped('pass_time')) if histories
                    else None,
                'out_dt': max(out_dts) if out_dts else None,
            })
        return rows

    def _station_public(self, s):
        return {
            'step_code': s['step_code'],
            'name': s['name'],
            'workcenter': s['workcenter'],
            'passed': s['passed'],
            'wip': s['wip'],
            'ng': s['ng'],
            'qty_total': s['qty_total'],
            'pass_rate': s['pass_rate'],
            'time': self._day_str(s['out_dt']),
            'status': self._station_status(s),
        }

    def _station_status(self, s):
        if s['passed'] and not s['wip'] and \
                s['passed'] + 0.0001 >= s['qty_total']:
            return 'done'
        if s['passed'] or s['wip']:
            return 'active'
        return 'pending'

    # ------------------------------------------------------------------
    # action
    # ------------------------------------------------------------------
    @api.model
    def action_open_order_flow_screen(self):
        client_action = self.env.ref(
            'sn_wsd_report.action_sn_wsd_order_flow_screen_client',
            raise_if_not_found=False,
        )
        if client_action:
            action = client_action.read()[0]
            action['name'] = _('Order Flow Board')
            return action
        return {
            'type': 'ir.actions.client',
            'tag': 'sn_wsd_order_flow_screen_action',
            'name': _('Order Flow Board'),
            'target': 'fullscreen',
            'path': 'sn-wsd-order-flow-display',
            'context': {},
        }
