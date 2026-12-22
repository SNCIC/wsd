# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models
from odoo.tools.sql import drop_view_if_exists

WAGE_REPORT_WHERE = "r.state = 'confirmed'"


class MesWageReport(models.Model):
    """Piece-rate wage report over confirmed work reports.

    SQL view (no table): one row per operator line of a confirmed report,
    joined with the report header (team / node / work center / shift /
    type), the manufacturing order (product) and the employee. Draft and
    cancelled reports are excluded; wage corrections made through the wage
    fix wizard write the underlying lines and are therefore reflected
    immediately."""

    _name = 'mes.wage.report'
    _description = 'MES Piece Wage Report'
    _auto = False
    _rec_name = 'report_name'
    _order = 'date desc, employee_id, id desc'

    report_id = fields.Many2one('mes.work.report', string='Work Report', readonly=True)
    report_name = fields.Char(string='Report Reference', readonly=True)
    date = fields.Date(string='Date', readonly=True)
    year = fields.Integer(string='Year', readonly=True)
    month = fields.Integer(string='Month', readonly=True)
    period = fields.Char(string='Wage Period', readonly=True, help='Year-month of the wage line (e.g. 202612), the Kingdee wage-summary document date.')
    company_id = fields.Many2one('res.company', string='Company', readonly=True)
    wage_type = fields.Selection(
        [
            ('piece', 'Piece Rate'),
            ('hourly', 'Hourly'),
        ],
        string='Wage Type', readonly=True)
    employee_id = fields.Many2one('hr.employee', string='Employee', readonly=True)
    employee_barcode = fields.Char(string='Employee Badge', readonly=True)
    team_id = fields.Many2one('mes.team', string='Production Team', readonly=True)
    node_id = fields.Many2one('mes.route.node', string='Process Node', readonly=True)
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', readonly=True)
    workshop_id = fields.Many2one('stock.picking.type', string='Workshop', readonly=True)
    workshop_name = fields.Char(
        string='Production Workshop', readonly=True,
        help='Plain name of the workshop (the MO operation type), without the '
             'warehouse prefix Odoo puts in picking-type display names.')
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', readonly=True)
    mo_name = fields.Char(string='MO Reference', readonly=True)
    product_id = fields.Many2one('product.product', string='Product', readonly=True)
    report_type = fields.Selection(
        [
            ('normal', 'Normal'),
            ('rework', 'Rework'),
            ('adjustment', 'Wage Adjustment'),
        ],
        readonly=True)
    shift = fields.Selection(
        [('day', 'Day Shift'), ('night', 'Night Shift'), ('mid', 'Mid Shift')],
        readonly=True)
    state = fields.Selection(
        [('draft', 'Draft'), ('confirmed', 'Confirmed'), ('cancelled', 'Cancelled')],
        readonly=True)
    synced_to_erp = fields.Boolean(string='Synced to ERP', readonly=True)
    piece_qty = fields.Float(string='Piece Qty', readonly=True, digits='Product Unit')
    piece_unit_price = fields.Float(string='Unit Price', readonly=True, digits='Product Price')
    piece_rate_factor = fields.Float(string='Piece Rate Factor', readonly=True, digits=(16, 3))
    work_hours = fields.Float(string='Work Hours', readonly=True, digits=(16, 4))
    piece_amount = fields.Float(string='Piece Amount', readonly=True, digits='Product Price')

    def init(self):
        # 表创建顺序在同一批初始化中不保证：显式先建调整表再建视图
        # （同 sn_wsd_stock_report 的做法）
        self.env['mes.wage.adjustment']._auto_init()
        self.env['mes.wage.adjustment.line']._auto_init()
        drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT
                    l.id                                   AS id,
                    l.report_id                            AS report_id,
                    r.name                                 AS report_name,
                    (r.start_time AT TIME ZONE 'UTC')::date AS date,
                    EXTRACT(YEAR FROM r.start_time AT TIME ZONE 'UTC')  AS year,
                    EXTRACT(MONTH FROM r.start_time AT TIME ZONE 'UTC') AS month,
                    to_char((r.start_time AT TIME ZONE 'UTC')::date, 'YYYYMM') AS period,
                    r.company_id                           AS company_id,
                    l.wage_type                            AS wage_type,
                    l.employee_id                          AS employee_id,
                    e.barcode                              AS employee_barcode,
                    r.team_id                              AS team_id,
                    r.node_id                              AS node_id,
                    r.workcenter_id                        AS workcenter_id,
                    r.workshop_id                          AS workshop_id,
                    coalesce(pt.name->>'zh_CN', pt.name->>'en_US') AS workshop_name,
                    r.mo_id                                AS mo_id,
                    mo.name                                AS mo_name,
                    mo.product_id                          AS product_id,
                    r.report_type                          AS report_type,
                    r.shift                                AS shift,
                    r.state                                AS state,
                    r.synced_to_erp                        AS synced_to_erp,
                    l.piece_qty                            AS piece_qty,
                    l.piece_unit_price                     AS piece_unit_price,
                    l.piece_rate_factor                    AS piece_rate_factor,
                    l.work_hours                           AS work_hours,
                    l.piece_amount                         AS piece_amount
                FROM mes_work_report_line l
                JOIN mes_work_report r ON r.id = l.report_id
                LEFT JOIN hr_employee e ON e.id = l.employee_id
                LEFT JOIN mrp_production mo ON mo.id = r.mo_id
                LEFT JOIN stock_picking_type pt ON pt.id = r.workshop_id
                WHERE {WAGE_REPORT_WHERE}
                UNION ALL
                SELECT
                    -al.id                                 AS id,
                    NULL::int4                             AS report_id,
                    a.name                                 AS report_name,
                    a.date                                 AS date,
                    EXTRACT(YEAR FROM a.date)              AS year,
                    EXTRACT(MONTH FROM a.date)             AS month,
                    to_char(a.date, 'YYYYMM')              AS period,
                    a.company_id                           AS company_id,
                    NULL::varchar                          AS wage_type,
                    al.employee_id                         AS employee_id,
                    e.barcode                              AS employee_barcode,
                    NULL::int4                             AS team_id,
                    NULL::int4                             AS node_id,
                    NULL::int4                             AS workcenter_id,
                    NULL::int4                             AS workshop_id,
                    NULL::varchar                          AS workshop_name,
                    NULL::int4                             AS mo_id,
                    NULL::varchar                          AS mo_name,
                    NULL::int4                             AS product_id,
                    'adjustment'                           AS report_type,
                    NULL::varchar                          AS shift,
                    a.state                                AS state,
                    False                                  AS synced_to_erp,
                    0.0                                    AS piece_qty,
                    0.0                                    AS piece_unit_price,
                    0.0                                    AS piece_rate_factor,
                    0.0                                    AS work_hours,
                    al.amount                              AS piece_amount
                FROM mes_wage_adjustment_line al
                JOIN mes_wage_adjustment a ON a.id = al.adjustment_id
                LEFT JOIN hr_employee e ON e.id = al.employee_id
                WHERE a.state = 'confirmed'
            )
        """)
