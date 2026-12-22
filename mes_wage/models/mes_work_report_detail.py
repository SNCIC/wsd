# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models
from odoo.tools.sql import drop_view_if_exists


class MesWorkReportDetail(models.Model):
    """Kingdee-style flat work report detail.

    SQL view (no table): one row per operator line of a work report, with the
    report header (reference / type / date / status / workshop / order /
    process node) repeated on every line -- the layout of Kingdee's
    "process report list" (工序汇报列表). Unlike mes.wage.report every state is
    included (draft / confirmed / cancelled): this is a document browsing
    view, not a payroll base.
    """

    _name = 'mes.work.report.detail'
    _description = 'MES Work Report Detail (Flat)'
    _auto = False
    _rec_name = 'name'
    _order = 'start_time desc, name desc, id'

    line_id = fields.Many2one('mes.work.report.line', string='Report Line', readonly=True)
    report_id = fields.Many2one('mes.work.report', string='Work Report', readonly=True)
    name = fields.Char(string='Report Reference', readonly=True)
    report_type = fields.Selection(
        [
            ('normal', 'Normal Production'),
            ('rework', 'Rework / Secondary Report'),
        ],
        readonly=True)
    start_time = fields.Datetime(string='Document Date', readonly=True)
    create_date = fields.Datetime(string='Creation Date', readonly=True)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status', readonly=True)
    company_id = fields.Many2one('res.company', string='Company', readonly=True)
    workshop_id = fields.Many2one('stock.picking.type', string='Workshop', readonly=True)
    workshop_name = fields.Char(
        string='Processing Workshop', readonly=True,
        help='Plain name of the workshop (the MO operation type), without the '
             'warehouse prefix Odoo puts in picking-type display names.')
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', readonly=True)
    team_id = fields.Many2one('mes.team', string='Production Team', readonly=True)
    node_id = fields.Many2one('mes.route.node', string='Process Node', readonly=True)
    node_sequence = fields.Integer(string='Process No.', readonly=True)
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', readonly=True)
    mo_name = fields.Char(string='MO Reference', readonly=True)
    material_code = fields.Char(string='Material Code', readonly=True)
    material_specification = fields.Char(string='Material Specification', readonly=True)
    location_dest_id = fields.Many2one(
        'stock.location', string='Finished Goods Location', readonly=True)
    product_uom_id = fields.Many2one('uom.uom', string='Process Unit', readonly=True)
    qty_good = fields.Float(string='Good Qty', readonly=True, digits='Product Unit')
    qty_ng = fields.Float(string='NG Qty', readonly=True, digits='Product Unit')
    qty_scrap = fields.Float(string='Scrap Qty', readonly=True, digits='Product Unit')
    employee_id = fields.Many2one('hr.employee', string='Operator', readonly=True)
    employee_barcode = fields.Char(string='Operator Badge', readonly=True)
    piece_qty = fields.Float(string='Completed Qty', readonly=True, digits='Product Unit')
    piece_unit_price = fields.Float(string='Unit Price', readonly=True, digits='Product Price')
    piece_rate_factor = fields.Float(string='Piece Rate Factor', readonly=True, digits=(16, 3))
    piece_amount = fields.Float(string='Piece Amount', readonly=True, digits='Product Price')
    shift = fields.Selection(
        [('day', 'Day Shift'), ('night', 'Night Shift'), ('mid', 'Mid Shift')],
        readonly=True)
    synced_to_erp = fields.Boolean(string='Synced to ERP', readonly=True)
    is_aggregated_from_pass = fields.Boolean(string='Aggregated from Pass Logs', readonly=True)

    def init(self):
        drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                SELECT
                    l.id                                   AS id,
                    l.id                                   AS line_id,
                    r.id                                   AS report_id,
                    r.name                                 AS name,
                    r.report_type                          AS report_type,
                    r.start_time                           AS start_time,
                    r.create_date                          AS create_date,
                    r.state                                AS state,
                    r.company_id                           AS company_id,
                    r.workshop_id                          AS workshop_id,
                    coalesce(pk.name->>'zh_CN', pk.name->>'en_US') AS workshop_name,
                    r.workcenter_id                        AS workcenter_id,
                    r.team_id                              AS team_id,
                    r.node_id                              AS node_id,
                    n.sequence                             AS node_sequence,
                    r.mo_id                                AS mo_id,
                    mo.name                                AS mo_name,
                    pt.default_code                        AS material_code,
                    pt.material_specification              AS material_specification,
                    mo.location_dest_id                    AS location_dest_id,
                    mo.product_uom_id                      AS product_uom_id,
                    r.qty_good                             AS qty_good,
                    r.qty_ng                               AS qty_ng,
                    r.qty_scrap                            AS qty_scrap,
                    l.employee_id                          AS employee_id,
                    e.barcode                              AS employee_barcode,
                    l.piece_qty                            AS piece_qty,
                    l.piece_unit_price                     AS piece_unit_price,
                    l.piece_rate_factor                    AS piece_rate_factor,
                    l.piece_amount                         AS piece_amount,
                    r.shift                                AS shift,
                    r.synced_to_erp                        AS synced_to_erp,
                    r.is_aggregated_from_pass              AS is_aggregated_from_pass
                FROM mes_work_report_line l
                JOIN mes_work_report r ON r.id = l.report_id
                LEFT JOIN hr_employee e ON e.id = l.employee_id
                LEFT JOIN mrp_production mo ON mo.id = r.mo_id
                LEFT JOIN mes_route_node n ON n.id = r.node_id
                LEFT JOIN stock_picking_type pk ON pk.id = r.workshop_id
                LEFT JOIN product_product pp ON pp.id = mo.product_id
                LEFT JOIN product_template pt ON pt.id = pp.product_tmpl_id
            )
        """)
