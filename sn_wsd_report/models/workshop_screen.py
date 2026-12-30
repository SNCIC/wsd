import datetime

import pytz

from odoo import api, fields, models, _

# 过站流水（旧 sn.wsd.serial.operation.history 已退场，统一收敛到精简 MES
# 内核的 append-only 过站日志）
HISTORY_MODEL = 'mes.pass.log'

# 生产订单状态（原生 mrp.production.state）映射到看板展示状态：
# progress / to_close 都归入「生产中」，cancel 归入「已取消」，避免前端
# 订单行样式（orderStateClass 只识别 in_progress / done）退化。
MO_STATE_TO_SCREEN = {
    'draft': 'draft',
    'confirmed': 'confirmed',
    'progress': 'in_progress',
    'to_close': 'in_progress',
    'done': 'done',
    'cancel': 'cancelled',
}

# 看板展示状态标签
STATE_LABELS = {
    'draft': '草稿',
    'confirmed': '已确认',
    'in_progress': '生产中',
    'done': '已完工',
    'cancelled': '已取消',
}

# 销售订单状态（sale.order.state）——销售订单与制令单状态取值不同，
# 不能共用一套映射，否则大屏上会直接显示 "sale" 之类的英文原值。
SALE_STATE_LABELS = {
    'draft': '报价单',
    'sent': '报价已发送',
    'sale': '销售订单',
    'done': '已锁定',
    'cancel': '已取消',
}

RESULT_LABELS = {
    'pass': '通过',
    'fail': '不良',
}

INSPECTION_TYPE_LABELS = {
    'fai': '首件检验',
    'iqc': '来料检验',
    'ipqc': '过程检验',
    'fqc': '完工检验',
    'oqc': '出货检验',
}

INSPECTION_RESULT_LABELS = {
    'pending': '待判定',
    'pass': '合格',
    'fail': '不合格',
}


def _local_day_bounds(env, day):
    """把某个本地日期换算成 UTC 的 [起, 止) 时间区间（naive datetime）。

    过站时间（pass_time）落库是 UTC，报表按用户时区的自然日统计才不会把凌晨
    8 点前的过站算到前一天。
    """
    tz_name = env.context.get('tz') or env.user.tz or 'UTC'
    tz = pytz.timezone(tz_name)
    start_local = tz.localize(datetime.datetime.combine(day, datetime.time.min))
    end_local = start_local + datetime.timedelta(days=1)
    return (
        start_local.astimezone(pytz.utc).replace(tzinfo=None),
        end_local.astimezone(pytz.utc).replace(tzinfo=None),
    )


class SnWsdWorkshopScreenService(models.AbstractModel):
    """车间展示大屏数据服务。

    面向车间现场挂墙大屏，按车间维度汇总：产线/工位/工单/在制/过站。
    车间/产线/工位采用精简 MES 内核的 mrp.workcenter 层级
    （wc_type: workshop → line → station），所有数据取真实业务表，
    不做演示数据填充。
    """

    _name = 'sn.wsd.workshop.screen.service'
    _description = 'Workshop Display Screen Service'

    # ---------------------------------------------------------------- helpers
    @api.model
    def _get_workshop(self, workshop_id=None):
        """车间取 mrp.workcenter（wc_type=workshop）；未建车间层级时退化为
        产线视图，避免大屏整屏空白。"""
        Workshop = self.env['mrp.workcenter']
        workshops = Workshop.search(
            [('wc_type', '=', 'workshop'), ('active', '=', True)],
            order='sequence, id')
        if not workshops:
            workshops = Workshop.search(
                [('wc_type', '=', 'line'), ('active', '=', True)],
                order='sequence, id')
        if workshop_id:
            current = workshops.filtered(lambda w: w.id == workshop_id)[:1]
            if current:
                return workshops, current
        return workshops, workshops[:1]

    @api.model
    def _workshop_lines(self, workshop):
        """车间下的产线（wc_type=line）。"""
        if not workshop:
            return self.env['mrp.workcenter']
        if workshop.wc_type == 'workshop':
            return workshop.child_ids.filtered(
                lambda w: w.active and w.wc_type == 'line')
        return workshop

    @api.model
    def _workshop_stations(self, workshop):
        """车间（含产线降级）下的工位（wc_type=station），按 sequence 排列。"""
        if not workshop:
            return self.env['mrp.workcenter']
        return self.env['mrp.workcenter'].search(
            [('id', 'child_of', workshop.id), ('wc_type', '=', 'station')],
            order='sequence, id')

    @staticmethod
    def _mo_screen_state(mo):
        return MO_STATE_TO_SCREEN.get(mo.state, mo.state or '')

    @api.model
    def _mo_line_name(self, mo):
        """生产订单所属产线：取首个工序的工位所在产线。"""
        if not mo or not mo.workorder_ids:
            return '-'
        workcenter = mo.workorder_ids[:1].workcenter_id
        if workcenter and workcenter.parent_id \
                and workcenter.parent_id.wc_type == 'line':
            return workcenter.parent_id.name or '-'
        return '-'

    @api.model
    def _empty_payload(self):
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        today = fields.Date.context_today(self)
        return {
            'workshops': [],
            'summary': {
                'refresh_time': now.strftime('%Y-%m-%d %H:%M:%S'),
                'today_date': fields.Date.to_string(today),
                'data_date': fields.Date.to_string(today),
                'workshop_name': '未配置车间',
                'line_names': '-',
            },
            'workshop': {},
            'station_flow': [],
            'sales_progress': [],
            'check_summary': {
                'total': 0, 'completed': 0, 'pending': 0, 'overdue': 0,
                'failed': 0, 'rate': 0.0, 'today_total': 0,
                'today_completed': 0, 'equipment_count': 0, 'days': 8,
            },
            'check_equipment': [],
            'defect_top': [],
            'quality_summary': {
                'inspections': 0, 'sample_qty': 0, 'defect_qty': 0,
                'pass_rate': 0.0, 'types': [],
            },
            'quality_daily': [],
            'orders': [],
            'rank': [],
            'trend': [],
            'traces': [],
            'alerts': [],
        }

    # ------------------------------------------------------------- main data
    @api.model
    def get_screen_data(self, workshop_id=None):
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        today = fields.Date.context_today(self)
        workshops, current = self._get_workshop(workshop_id)
        payload = self._empty_payload()
        payload['workshops'] = [
            {'id': w.id, 'name': w.name or '', 'code': w.code or ''}
            for w in workshops
        ]
        if not current:
            return payload

        History = self.env[HISTORY_MODEL]
        lines = self._workshop_lines(current)
        stations = self._workshop_stations(current)
        # 车间生产订单：优先取工位当前在跑的 MO，再补齐工序排到本车间
        # 工位上的 MO（原生 mrp.production，无独立制令单层）。
        if stations:
            mo_domain = [
                '|',
                ('id', 'in', stations.mapped('current_mo_id').ids),
                ('workorder_ids.workcenter_id', 'in', stations.ids),
            ]
        else:
            mo_domain = [('id', '=', 0)]
        workshop_orders = self.env['mrp.production'].search(
            mo_domain, order='id desc')
        orders = workshop_orders[:8]
        active_orders = orders.filtered(
            lambda o: o.state not in ('done', 'cancel'))

        # 过站流水按车间工位过滤（替代旧制令单维度过滤）
        domain_ws = [('workcenter_id', 'in', stations.ids)] \
            if stations else [('id', '=', 0)]

        # 数据日期：取最近一条过站记录的本地日期。现场停线/休息日打开大屏时
        # 不会满屏 0，页面顶部会显式标注“数据日期”。
        latest = History.search(domain_ws, order='pass_time desc', limit=1)
        if latest:
            data_date = fields.Datetime.context_timestamp(
                self, latest.pass_time).date()
        else:
            data_date = today

        day_start, day_end = _local_day_bounds(self.env, data_date)
        day_histories = History.search(domain_ws + [
            ('pass_time', '>=', day_start),
            ('pass_time', '<', day_end),
        ])

        day_stats = {}
        for history in day_histories:
            bucket = day_stats.setdefault(history.workcenter_id.id, {
                'ok': 0, 'ng': 0, 'scrap': 0, 'total': 0,
            })
            good = history.qty_good if history.result == 'pass' else 0.0
            ng = history.qty_ng or 0.0
            scrap = history.qty_scrap or 0.0
            total = good + ng + scrap
            if total <= 0.0:
                total = 1.0
                if history.result == 'pass':
                    good = 1.0
                else:
                    ng = 1.0
            bucket['total'] += total
            bucket['ok'] += good
            bucket['ng'] += ng
            bucket['scrap'] += scrap

        # 在制（WIP）：未完工单元停在哪个工位（按当前工序节点允许的工位归集）
        wip_stats = {}
        station_ids = set(stations.ids)
        wip_units = self.env['mes.unit'].search(
            [('mo_id', 'in', workshop_orders.ids),
             ('state', 'in', ('in_progress', 'ng', 'in_repair'))]
            if workshop_orders else [('id', '=', 0)])
        node_ids = set(wip_units.mapped('current_node_id').ids)
        node_wc = {}
        for node in (self.env['mes.route.node'].browse(node_ids) if node_ids
                     else self.env['mes.route.node']):
            wc = node._business_workcenter_ids().filtered(
                lambda w: w.id in station_ids)[:1]
            if wc:
                node_wc[node.id] = wc.id
        for unit in wip_units:
            wc_id = node_wc.get(unit.current_node_id.id)
            if wc_id:
                wip_stats[wc_id] = wip_stats.get(wc_id, 0) + 1

        # 工位流转：按产线顺序 + 工位 sequence
        max_day_ok = max((row['ok'] for row in day_stats.values()), default=0)
        station_flow = []
        for station in stations:
            stats = day_stats.get(station.id, {'ok': 0, 'ng': 0, 'scrap': 0, 'total': 0})
            wip_qty = wip_stats.get(station.id, 0)
            if stats['ng'] or stats['scrap']:
                status = 'warning'
            elif wip_qty:
                status = 'running'
            elif stats['total']:
                status = 'normal'
            else:
                status = 'idle'
            station_flow.append({
                'id': station.id,
                'code': station.station_code or station.code or station.name or '-',
                'name': station.name or '',
                'line': station.parent_id.name or '',
                'ok': stats['ok'],
                'ng': stats['ng'] + stats['scrap'],
                'total': stats['total'],
                'wip': wip_qty,
                'load_rate': round(stats['ok'] / max_day_ok * 100.0, 1) if max_day_ok else 0.0,
                'status': status,
            })

        # 近 8 天产出趋势（以数据日期为终点）
        trend_days = [
            data_date - datetime.timedelta(days=offset)
            for offset in range(7, -1, -1)
        ]
        trend_start, _dummy = _local_day_bounds(self.env, trend_days[0])
        _dummy, trend_end = _local_day_bounds(self.env, trend_days[-1])
        trend_histories = History.search(domain_ws + [
            ('pass_time', '>=', trend_start),
            ('pass_time', '<', trend_end),
        ])
        buckets = {day: {'ok': 0, 'ng': 0} for day in trend_days}
        for history in trend_histories:
            if not history.pass_time:
                continue
            day = fields.Datetime.context_timestamp(self, history.pass_time).date()
            bucket = buckets.get(day)
            if bucket is None:
                continue
            if history.result == 'pass':
                bucket['ok'] += history.qty_good or 1
            else:
                bucket['ng'] += (history.qty_ng or 0) + (history.qty_scrap or 0) or 1
        trend = [{
            'label': day.strftime('%m-%d'),
            'ok': buckets[day]['ok'],
            'ng': buckets[day]['ng'],
        } for day in trend_days]

        # ---- 订单完成进度（销售订单 → 原生生产订单 mrp.production） ----
        # MO 通过 origin 携带销售订单号；sale_mrp 桥接模块安装时再用
        # sale_line_id 直连销售订单行作为第二关联路径兜底。
        sale_orders = self.env['sale.order'].search(
            [('state', 'in', ('sale', 'done'))],
            order='date_order desc, id desc', limit=6)
        Production = self.env['mrp.production']
        has_sale_line = 'sale_line_id' in Production._fields
        sales_progress = []
        for order in sale_orders:
            order_qty = sum(order.order_line.mapped('product_uom_qty')) or 0.0
            mos = Production.search([('origin', '=', order.name)])
            if not mos and has_sale_line:
                mos = Production.search(
                    [('sale_line_id', 'in', order.order_line.ids)])
            produced = sum(mos.mapped('qty_produced') or [])
            planned = sum(mos.mapped('product_qty') or [])
            progress = round(produced / planned * 100.0, 1) if planned else 0.0
            partner = order.partner_id.display_name or '-'
            sales_progress.append({
                'name': order.name,
                'partner': partner,
                'qty': order_qty,
                'produced': produced,
                'progress': min(progress, 100.0),
                'state_label': SALE_STATE_LABELS.get(order.state, order.state or ''),
                'date': fields.Date.to_string(order.date_order.date()) if order.date_order else '',
            })

        # ---- 设备点检完成情况（近 8 天，eam.daily.check） ----
        check_tasks = self.env['eam.daily.check'].search([
            ('check_date', '>=', fields.Date.to_string(trend_days[0])),
            ('check_date', '<=', fields.Date.to_string(data_date)),
        ])
        check_completed = check_tasks.filtered(lambda t: t.state == 'passed')
        check_failed = check_tasks.filtered(lambda t: t.state == 'failed')
        check_pending = check_tasks.filtered(
            lambda t: t.state == 'draft' and t.check_date >= today)
        check_overdue = check_tasks.filtered(
            lambda t: t.state == 'draft' and t.check_date < today)
        check_total = len(check_tasks)
        check_summary = {
            'days': len(trend_days),
            'total': check_total,
            'completed': len(check_completed),
            'pending': len(check_pending),
            'overdue': len(check_overdue),
            'failed': len(check_failed),
            'rate': round(len(check_completed) / check_total * 100.0, 1) if check_total else 0.0,
            'today_total': len(check_tasks.filtered(lambda t: t.check_date == today)),
            'today_completed': len(
                check_completed.filtered(lambda t: t.check_date == today)),
            'equipment_count': self.env['maintenance.equipment'].search_count(
                [('active', '=', True), ('eam_state', '!=', 'scrapped')]),
        }

        # ---- 设备级点检明细：设备名 + 完成状态（成功 / 不成功） ----
        equipment_rows = {}
        for task in check_tasks:
            equipment = task.equipment_id
            row = equipment_rows.setdefault(equipment.id or 0, {
                'code': equipment.equipment_code or equipment.name or '-',
                'name': equipment.name or '未登记设备',
                'total': 0,
                'completed': 0,
                'passed': 0,
                'failed': 0,
                'pending': 0,
                'overdue': 0,
            })
            row['total'] += 1
            if task.state in ('passed', 'failed'):
                row['completed'] += 1
                if task.state == 'failed':
                    row['failed'] += 1
                else:
                    row['passed'] += 1
            elif task.state == 'draft' and task.check_date < today:
                row['overdue'] += 1
            else:
                row['pending'] += 1
        check_equipment = []
        for row in equipment_rows.values():
            if row['overdue']:
                status, status_label = 'overdue', '逾期未检'
            elif row['pending']:
                status, status_label = 'pending', '待执行'
            elif row['failed']:
                status, status_label = 'fail', '点检不合格'
            else:
                status, status_label = 'pass', '点检合格'
            row['status'] = status
            row['status_label'] = status_label
            row['rate'] = round(
                row['completed'] / row['total'] * 100.0, 1) if row['total'] else 0.0
            check_equipment.append(row)
        status_order = {'overdue': 0, 'fail': 1, 'pending': 2, 'pass': 3}
        check_equipment.sort(key=lambda row: (
            status_order.get(row['status'], 9), -row['total'], row['code']))

        # ---- 近 8 天 TOP5 不良（qms.inspection 质量检验不良项） ----
        defect_lines = self.env['qms.inspection.line'].search([
            ('inspection_id.state', '=', 'done'),
            ('inspection_id.inspected_at', '>=', trend_start),
            ('inspection_id.inspected_at', '<', trend_end),
            ('ng_qty', '>', 0),
        ])
        defect_agg = {}
        for line in defect_lines:
            key = line.name or line.code or '未归类'
            row = defect_agg.setdefault(key, {
                'code': line.code or '-',
                'name': line.name or '未归类',
                'qty': 0.0,
            })
            row['qty'] += line.ng_qty or 0
        defect_total = sum(row['qty'] for row in defect_agg.values())
        defect_top = sorted(
            defect_agg.values(), key=lambda row: row['qty'], reverse=True)[:5]
        max_defect = max((row['qty'] for row in defect_top), default=0)
        for row in defect_top:
            row['ratio'] = round(row['qty'] / max_defect * 100.0, 1) if max_defect else 0.0
            row['share'] = round(row['qty'] / defect_total * 100.0, 1) if defect_total else 0.0

        # ---- 近 8 天质量抽检情况（qms.inspection） ----
        inspections = self.env['qms.inspection'].search([
            ('inspected_at', '>=', trend_start),
            ('inspected_at', '<', trend_end),
            ('state', '=', 'done'),
        ])
        by_type = {}
        for inspection in inspections:
            key = inspection.stage or 'other'
            defect_qty = (inspection.cr_qty or 0) + (inspection.ma_qty or 0) \
                + (inspection.mi_qty or 0)
            row = by_type.setdefault(key, {
                'type': key,
                'label': INSPECTION_TYPE_LABELS.get(key, key),
                'count': 0,
                'sample_qty': 0.0,
                'defect_qty': 0.0,
            })
            row['count'] += 1
            row['sample_qty'] += inspection.sample_qty or inspection.total_qty or 0
            row['defect_qty'] += defect_qty
        for row in by_type.values():
            base = row['sample_qty']
            row['pass_rate'] = round(
                (base - row['defect_qty']) / base * 100.0, 1) if base else 0.0
        quality_types = sorted(
            by_type.values(), key=lambda row: row['count'], reverse=True)
        quality_sample = sum(row['sample_qty'] for row in quality_types)
        quality_defect = sum(row['defect_qty'] for row in quality_types)
        quality_summary = {
            'inspections': len(inspections),
            'sample_qty': quality_sample,
            'defect_qty': quality_defect,
            'pass_rate': round(
                (quality_sample - quality_defect) / quality_sample * 100.0, 1
            ) if quality_sample else 0.0,
            'types': quality_types,
        }

        # ---- 近 8 天每日抽检量（条形图数据源） ----
        quality_buckets = {
            day: {'sample': 0.0, 'defect': 0.0, 'count': 0} for day in trend_days
        }
        for inspection in inspections:
            if not inspection.inspected_at:
                continue
            day = fields.Datetime.context_timestamp(
                self, inspection.inspected_at).date()
            bucket = quality_buckets.get(day)
            if bucket is None:
                continue
            bucket['sample'] += inspection.sample_qty or inspection.total_qty or 0
            bucket['defect'] += (inspection.cr_qty or 0) + (inspection.ma_qty or 0) \
                + (inspection.mi_qty or 0)
            bucket['count'] += 1
        quality_daily = []
        for day in trend_days:
            bucket = quality_buckets[day]
            sample = bucket['sample']
            quality_daily.append({
                'label': day.strftime('%m-%d'),
                'sample_qty': sample,
                'defect_qty': bucket['defect'],
                'pass_qty': max(sample - bucket['defect'], 0.0),
                'count': bucket['count'],
                'pass_rate': round(
                    (sample - bucket['defect']) / sample * 100.0, 1
                ) if sample else 0.0,
            })

        # 最近过站流水
        recent = History.search(domain_ws, order='pass_time desc, id desc', limit=14)
        traces = [{
            'time': fields.Datetime.context_timestamp(
                self, history.pass_time).strftime('%m-%d %H:%M'),
            'serial': history.unit_id.sn or '-',
            'station': history.workcenter_id.code or history.workcenter_id.name or '-',
            'operation': history.node_id.display_name or '-',
            'result': RESULT_LABELS.get(history.result, history.result or ''),
            'status': 'danger' if history.result == 'fail' else 'normal',
        } for history in recent]

        # 异常清单
        abnormal = History.search(
            domain_ws + [('result', '=', 'fail')],
            order='pass_time desc, id desc', limit=8)
        alerts = [{
            'time': fields.Datetime.context_timestamp(
                self, history.pass_time).strftime('%m-%d %H:%M'),
            'serial': history.unit_id.sn or '-',
            'station': history.workcenter_id.code or history.workcenter_id.name or '-',
            'result': RESULT_LABELS.get(history.result, history.result or ''),
        } for history in abnormal]

        day_ok = sum(row['ok'] for row in day_stats.values())
        day_total = sum(row['total'] for row in day_stats.values())
        wip_total = sum(wip_stats.values())
        plan_qty = sum(order.product_qty or 0.0 for order in active_orders)
        # qty_produced 是原生 mrp.production 的已产出量（完工入库口径），
        # 完成率按排产量加权汇总。
        plan_done = sum(order.qty_produced or 0.0 for order in active_orders)
        completion = plan_done / plan_qty if plan_qty else 0.0

        rank = sorted(station_flow, key=lambda item: item['ok'], reverse=True)[:8]
        max_rank = max((item['ok'] for item in rank), default=0)
        for item in rank:
            item['ratio'] = round(item['ok'] / max_rank * 100.0, 1) if max_rank else 0.0

        payload.update({
            'summary': {
                'workshop_name': current.name or '',
                'workshop_code': current.code or '',
                'line_names': ', '.join(lines.mapped('name')) or '-',
                'line_count': len(lines),
                'station_count': len(stations),
                'order_count': len(orders),
                'active_order_count': len(active_orders),
                'day_output': day_ok,
                'day_total': day_total,
                'wip_total': wip_total,
                'pass_rate': round(day_ok / day_total * 100.0, 1) if day_total else 0.0,
                'plan_qty': plan_qty,
                'plan_done': plan_done,
                'completion_rate': round(completion, 1),
                'data_date': fields.Date.to_string(data_date),
                'today_date': fields.Date.to_string(today),
                'is_today': data_date == today,
                'refresh_time': now.strftime('%Y-%m-%d %H:%M:%S'),
            },
            'workshop': {
                'id': current.id,
                'name': current.name or '',
                'code': current.code or '',
                'lines': [{
                    'id': line.id,
                    'name': line.name or '',
                    'code': line.code or line.station_code or '',
                    'station_count': len(line.child_ids.filtered(
                        lambda w: w.wc_type == 'station')),
                } for line in lines],
            },
            'station_flow': station_flow,
            'sales_progress': sales_progress,
            'check_summary': check_summary,
            'check_equipment': check_equipment,
            'defect_top': defect_top,
            'quality_summary': quality_summary,
            'quality_daily': quality_daily,
            'orders': [{
                'name': order.name or '',
                'product': order.product_id.display_name or '-',
                'line': self._mo_line_name(order),
                'plan_qty': order.product_qty or 0.0,
                'output_qty': order.qty_produced or 0.0,
                'input_qty': order.mes_unit_count or 0.0,
                # 进度取原生产出÷排产（qty_produced 为完工入库口径）。
                'progress': round(
                    (order.qty_produced or 0.0) / order.product_qty * 100.0, 1)
                    if order.product_qty else 0.0,
                'state': self._mo_screen_state(order),
                'state_label': STATE_LABELS.get(
                    self._mo_screen_state(order), order.state or ''),
                'date_plan': fields.Date.to_string(
                    fields.Datetime.context_timestamp(
                        self, order.date_start).date())
                    if order.date_start else '',
            } for order in orders],
            'rank': rank,
            'trend': trend,
            'traces': traces,
            'alerts': alerts,
        })
        return payload

    @api.model
    def action_open_workshop_screen(self):
        client_action = self.env.ref(
            'sn_wsd_report.action_sn_wsd_workshop_screen_client',
            raise_if_not_found=False,
        )
        if client_action:
            action = client_action.read()[0]
            action['name'] = _('Workshop Display Board')
            return action
        return {
            'type': 'ir.actions.client',
            'tag': 'sn_wsd_workshop_screen_action',
            'name': _('Workshop Display Board'),
            'target': 'fullscreen',
            'path': 'sn-wsd-workshop-screen-display',
            'context': {},
        }
