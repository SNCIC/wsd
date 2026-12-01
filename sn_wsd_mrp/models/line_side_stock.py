from odoo import api, fields, models
from odoo.tools import SQL, drop_view_if_exists


class SnWsdLineSideStock(models.Model):
    """Line-side stock of the workshops, read from a SQL view.

    One row per stock quant that sits in a workshop component (line-side)
    location. ``free_qty`` is the part of the on-hand quantity that no
    reservation holds yet, i.e. what the workshop can still pick for its
    MES orders; ``reserved_quantity`` is the part already claimed.

    A view keeps the page read-only and cheap: the join and the free-quantity
    arithmetic happen once in the database instead of on every quant read.
    """

    _name = 'sn.wsd.line.side.stock'
    _description = 'Workshop Line-side Stock'
    _rec_name = 'product_id'
    _order = 'workshop_id, product_id, lot_id'
    _auto = False

    workshop_id = fields.Many2one(
        'sn.mrp.workshop', string='Workshop', readonly=True,
    )
    location_id = fields.Many2one(
        'stock.location', string='Location', readonly=True,
    )
    product_id = fields.Many2one(
        'product.product', string='Product', readonly=True,
    )
    product_code = fields.Char(
        string='Material Code', related='product_id.default_code', readonly=True,
    )
    product_name = fields.Char(
        string='Material Name', related='product_id.name', readonly=True,
    )
    lot_id = fields.Many2one(
        'stock.lot', string='Lot/Serial Number', readonly=True,
    )
    quantity = fields.Float(string='On Hand', readonly=True)
    reserved_quantity = fields.Float(string='Reserved', readonly=True)
    free_qty = fields.Float(string='Free Quantity', readonly=True)
    company_id = fields.Many2one(
        'res.company', string='Company', readonly=True,
        default=lambda self: self.env.company,
    )

    @property
    def _table_query(self):
        return SQL("""
            SELECT q.id,
                   w.id AS workshop_id,
                   q.location_id,
                   q.product_id,
                   q.lot_id,
                   q.quantity,
                   q.reserved_quantity,
                   q.quantity - q.reserved_quantity AS free_qty,
                   q.company_id
              FROM stock_quant q
              JOIN sn_mrp_workshop w
                ON w.component_location_id = q.location_id
             WHERE q.quantity > 0
        """)

    @api.private
    def init(self) -> None:
        # ``_auto = False`` models never get a table from the ORM; create the
        # SQL view ourselves on every install/upgrade (``_table_query`` alone
        # is only used when reading, so without this the menu crashes with
        # 'relation "sn_wsd_line_side_stock" does not exist').
        drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(SQL('CREATE VIEW %s AS %s', SQL.identifier(self._table), self._table_query))
