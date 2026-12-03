from odoo import api, fields, models, _

from .demo_data import get_mes_demo_data


class SnWsdMesDashboardService(models.AbstractModel):
    _name = 'sn.wsd.mes.dashboard.service'
    _description = 'MES Dashboard Service'

    @api.model
    def _progress_row(self, order, mo_stats):
        """按原生 mrp.production 字段汇总单张工单的进度。

        产出取 qty_produced（完工入库口径）；不良与报废取该工单过站日志
        （mes.pass.log）的 qty_ng / qty_scrap 聚合，良率按过站
        合格 /（合格 + 不良 + 报废）计算，不再在大屏里写死 0 和 100%。
        ``mo_stats`` 为 {mo_id: {'ng': x, 'scrap': y, 'good': z}} 预聚合结果。
        """
        stats = mo_stats.get(order.id, {})
        produced = order.qty_produced or 0.0
        planned = order.product_qty or 0.0
        qty_fail = stats.get('ng', 0.0)
        qty_scrap = stats.get('scrap', 0.0)
        good = stats.get('good', 0.0)
        inspected = good + qty_fail + qty_scrap
        return {
            'production_name': order.name,
            'product_qty': planned,
            'qty_output_total': produced,
            'qty_pass': produced,
            'qty_fail': qty_fail,
            'qty_scrap': qty_scrap,
            'progress_rate': round(produced / planned * 100.0, 2) if planned else 0.0,
            'pass_rate': round(good / inspected * 100.0, 2) if inspected else 100.0,
            'progress_status': 'normal' if order.state == 'done' else 'warning',
        }

    @api.model
    def _mo_pass_stats(self, mo_ids):
        """聚合工单过站数量：{mo_id: {'good', 'ng', 'scrap'}}。"""
        stats = {mo_id: {'good': 0.0, 'ng': 0.0, 'scrap': 0.0} for mo_id in mo_ids}
        if not mo_ids:
            return stats
        grouped = self.env['mes.pass.log']._read_group(
            [('mo_id', 'in', mo_ids)],
            groupby=['mo_id'],
            aggregates=['qty_good:sum', 'qty_ng:sum', 'qty_scrap:sum'],
        )
        for mo, good, ng, scrap in grouped:
            stats[mo.id] = {
                'good': good or 0.0,
                'ng': ng or 0.0,
                'scrap': scrap or 0.0,
            }
        return stats

    @api.model
    def get_big_screen_data(self):
        # 无生产订单数据时启用集中管理的占位演示数据（见 demo_data.py），
        # 存在真实数据后自动切回真实查询。
        Production = self.env['mrp.production']
        if not Production.search_count([]):
            data = get_mes_demo_data()
            data['summary']['is_demo'] = True
            return data
        today = fields.Date.context_today(self)
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        mes_orders = Production.search([], order='id desc', limit=8)
        # 过站流水（mes.pass.log 为 append-only，记录即已过站）
        histories = self.env['mes.pass.log'].search(
            [], order='pass_time desc, id desc', limit=48)
        tests = self.env['mes.test.record'].search(
            [], order='start_time desc, id desc', limit=24)
        mo_stats = self._mo_pass_stats(mes_orders.ids)

        today_histories = histories.filtered(
            lambda rec: rec.pass_time and rec.pass_time.date() == today)
        today_pass_histories = today_histories.filtered(
            lambda rec: rec.result == 'pass')
        # start_time is stored in UTC: compare its local date with context_today()
        # so tests done between 00:00 and 08:00 local time stay in today
        today_tests = tests.filtered(
            lambda rec: rec.start_time
            and fields.Datetime.context_timestamp(self, rec.start_time).date() == today)
        station_rows = {}
        for history in today_histories:
            station_code = history.workcenter_id.code or '-'
            row = station_rows.setdefault(station_code, {
                'station_code': station_code,
                'qty_in': 0.0,
                'qty_out': 0.0,
                'qty_ng': 0.0,
                'qty_scrap': 0.0,
            })
            row['qty_in'] += 1.0
            row['qty_out'] += 1.0
            if history.result == 'fail':
                row['qty_ng'] += history.qty_ng or 1.0
                row['qty_scrap'] += history.qty_scrap or 0.0

        congestion_rows = []
        abnormal_rows = []
        for row in station_rows.values():
            row['backlog_qty'] = max(row['qty_in'] - row['qty_out'], 0.0)
            row['pass_rate'] = round((row['qty_out'] - row['qty_ng'] - row['qty_scrap']) / row['qty_out'] * 100.0, 2) if row['qty_out'] else 0.0
            row['efficiency_rate'] = row['pass_rate']
            row['avg_cycle_time_sec'] = 0.0
            row['alert_level'] = (
                'danger' if row['backlog_qty'] >= 20 or row['pass_rate'] < 70.0
                else 'warning' if row['backlog_qty'] >= 5 or row['pass_rate'] < 85.0
                else 'normal'
            )
            abnormal_qty = row['qty_ng'] + row['qty_scrap']
            abnormal_rows.append({
                'station_code': row['station_code'],
                'qty_ng': row['qty_ng'],
                'qty_scrap': row['qty_scrap'],
                'abnormal_qty': abnormal_qty,
                'abnormal_rate': round(abnormal_qty / row['qty_out'] * 100.0, 2) if row['qty_out'] else 0.0,
                'qty_out': row['qty_out'],
            })
            congestion_rows.append(row)

        abnormal_rows.sort(key=lambda item: (item['abnormal_qty'], item['abnormal_rate']), reverse=True)
        congestion_rows.sort(key=lambda item: (item['backlog_qty'], -item['efficiency_rate']), reverse=True)
        open_alert_count = len([row for row in congestion_rows if row['alert_level'] != 'normal'])

        return {
            'summary': {
                'production_count': Production.search_count([]),
                'open_progress_count': len(mes_orders.filtered(lambda order: order.state not in ('done', 'cancel'))),
                'today_output_total': sum(
                    today_pass_histories.mapped('qty_good'))
                    or len(today_pass_histories),
                'today_pass_total': len(today_tests.filtered(lambda test: test.result == 'pass')),
                'today_test_count': len(today_tests),
                'today_date': fields.Date.to_string(today),
                'refresh_time': now.strftime('%Y-%m-%d %H:%M:%S'),
                'station_alert_count': open_alert_count,
            },
            'production_progress': [
                self._progress_row(order, mo_stats) for order in mes_orders
            ],
            'operation_daily': [],
            'test_pass_rates': [],
            'aging_losses': [],
            'repair_closures': [],
            'station_efficiency': [],
            'test_history': [
                {
                    'test_time': rec.start_time,
                    'serial_no': rec.unit_id.sn,
                    'test_type': rec.node_id.name,
                    'result': rec.result,
                    'station_code': rec.equipment_code,
                    'operator_code': rec.pass_log_id.operator_id.name or '',
                    'cycle_time_sec': rec.duration_sec,
                    'status': 'danger' if rec.result == 'fail' else 'normal',
                }
                for rec in tests[:12]
            ],
            'serial_trace': [
                {
                    'event_time': rec.pass_time,
                    'serial_no': rec.unit_id.sn,
                    'event_source': 'station',
                    'event_type': rec.result,
                    'station_code': rec.workcenter_id.code or '-',
                    'result': rec.result,
                    'quantity': (rec.qty_good or 0.0) + (rec.qty_ng or 0.0) + (rec.qty_scrap or 0.0) or 1.0,
                    'reference_name': rec.node_id.display_name or '-',
                    'status': 'danger' if rec.result == 'fail' else 'normal',
                }
                for rec in histories[:12]
            ],
            'top_abnormal_stations': abnormal_rows[:6],
            'station_congestion': congestion_rows[:6],
        }

    @api.model
    def action_open_big_screen(self):
        client_action = self.env.ref(
            'sn_wsd_report.action_sn_wsd_mes_big_screen_client',
            raise_if_not_found=False,
        )
        if client_action:
            action = client_action.read()[0]
            action['name'] = _('MES Big Screen')
            return action
        return {
            'type': 'ir.actions.client',
            'tag': 'sn_wsd_mes_big_screen_action',
            'name': _('MES Big Screen'),
            'target': 'fullscreen',
            'path': 'sn-wsd-mes-big-screen-display',
            'context': {},
        }
