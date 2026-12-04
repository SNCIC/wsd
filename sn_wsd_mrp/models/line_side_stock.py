from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import SQL, drop_view_if_exists


class SnWsdLineSideStock(models.Model):
    """Line-side stock of the workshops, read from a SQL view.

    One row per stock quant that sits in a workshop component (line-side)
    location or in its hold area. ``free_qty`` is the part of the on-hand
    quantity that no reservation holds yet, i.e. what the workshop can still
    pick for its MES orders; ``reserved_quantity`` is the part already claimed.

    A quant of the hold area is reported with the ``on_hold`` status and no
    free quantity: the MES never claims it, and the box on the row moves the
    quant between the two locations. Keeping the blocked stock in its own
    location is what makes native reservation skip it, since the reservation
    of the manufacturing order searches the component location and its
    children, never its siblings.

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
    status = fields.Selection(
        [('available', 'Available'), ('on_hold', 'On Hold')],
        string='Stock Status', readonly=True,
    )
    on_hold = fields.Boolean(
        string='On Hold',
        compute='_compute_on_hold',
        inverse='_inverse_on_hold',
        help='Tick to keep this material out of the MES: a material on hold is '
             'not claimable from the line side, so the requisition buys it from '
             'the warehouse instead.',
    )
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
                   CASE WHEN q.location_id = w.component_location_id
                        THEN q.quantity - q.reserved_quantity
                        ELSE 0
                   END AS free_qty,
                   CASE WHEN q.location_id = w.component_location_id
                        THEN 'available'
                        ELSE 'on_hold'
                   END AS status,
                   q.company_id
              FROM stock_quant q
              JOIN sn_mrp_workshop w
                ON w.component_location_id = q.location_id
                OR w.pending_location_id = q.location_id
             WHERE q.quantity > 0
        """)

    @api.depends('status')
    def _compute_on_hold(self):
        for row in self:
            row.on_hold = row.status == 'on_hold'

    def _inverse_on_hold(self):
        """Move the quant between the store and its hold area."""
        for row in self:
            target_on_hold = bool(row.on_hold)
            if target_on_hold == (row.status == 'on_hold'):
                continue
            workshop = row.workshop_id
            workshop._ensure_pending_location()
            target = workshop.pending_location_id if target_on_hold \
                else workshop.component_location_id
            if not target:
                raise UserError(_(
                    'Workshop %(workshop)s has no %(kind)s location configured.',
                    workshop=workshop.display_name,
                    kind='hold' if target_on_hold else 'line-side'))
            quant = self.env['stock.quant'].browse(row.id).exists()
            if not quant or quant.quantity <= 0:
                continue
            if quant.reserved_quantity > 0.0001:
                raise UserError(_(
                    'The material %(product)s [%(lot)s] is claimed by MES orders '
                    'of the line side; release the claims before changing its '
                    'stock status.',
                    product=quant.product_id.display_name,
                    lot=quant.lot_id.name or '-'))
            quant.move_quants(
                location_dest_id=target,
                message=_('Line-side stock marked as %(status)s',
                          status='on hold' if target_on_hold else 'available'))

    @api.private
    def init(self) -> None:
        # ``_auto = False`` models never get a table from the ORM; create the
        # SQL view ourselves on every install/upgrade (``_table_query`` alone
        # is only used when reading, so without this the menu crashes with
        # 'relation "sn_wsd_line_side_stock" does not exist').
        drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(SQL('CREATE VIEW %s AS %s', SQL.identifier(self._table), self._table_query))
