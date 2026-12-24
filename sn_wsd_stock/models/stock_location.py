from odoo import api, fields, models, _
from odoo.exceptions import UserError

# Names of the inventory adjustment location, in the languages the databases
# may carry: the location is created by Odoo without a XML id and is translated
# when the database itself is translated.
INVENTORY_ADJUSTMENT_NAMES = (
    'Inventory adjustment',
    '库存调整',
)


class StockLocation(models.Model):
    _inherit = 'stock.location'

    sn_line_side = fields.Boolean(
        string='Line-side Store',
        help='Internal location that feeds a production line. Its stock shows on '
             'the line-side board, and its hold area keeps the material the shop '
             'floor must not use.',
    )
    sn_line_side_pending_id = fields.Many2one(
        'stock.location',
        string='Hold Area',
        copy=False,
        check_company=True,
        readonly=True,
        help='Sibling location of the store where the material on hold is kept.',
    )
    sn_line_side_store_id = fields.Many2one(
        'stock.location',
        string='Source Store',
        copy=False,
        check_company=True,
        readonly=True,
        help='Store this hold area belongs to.',
    )

    sn_print_warehouse_id = fields.Many2one(
        'stock.location',
        string='Owning Warehouse',
        check_company=True,
        domain="[('usage', 'in', ('internal', 'view'))]",
        help='Warehouse printed for this location and its sub-locations on the '
             'documents, such as the inspection request and the goods receipt. '
             'Left empty, the first parent that has one applies, then the '
             'Odoo warehouse of the location.',
    )

    def _sn_print_warehouse_name(self):
        """Name of the warehouse a document prints for this location: the
        owning warehouse of the location or of its nearest parent that has
        one, else the Odoo warehouse of the location."""
        self.ensure_one()
        location = self
        while location:
            if location.sn_print_warehouse_id:
                return location.sn_print_warehouse_id.name or ''
            location = location.location_id
        return self.warehouse_id.name or self.name or ''

    def _ensure_line_side_hold_area(self):
        """Create (or find) the hold area of a line-side store and link both."""
        self.ensure_one()
        if self.sn_line_side_pending_id:
            return self.sn_line_side_pending_id
        if not self.location_id:
            raise UserError(_(
                'Give the line-side store a parent location before marking it '
                'as a store.'))
        company = self.company_id or self.env.company
        name = '%s (Pending)' % self.name
        pending = self.search([
            ('name', '=', name),
            ('location_id', '=', self.location_id.id),
            ('company_id', '=', company.id),
            ('usage', '=', 'internal'),
        ], limit=1)
        if not pending:
            pending = self.create({
                'name': name,
                'location_id': self.location_id.id,
                'usage': 'internal',
                'company_id': company.id,
            })
        pending.sn_line_side_store_id = self
        self.write({
            'sn_line_side': True,
            'sn_line_side_pending_id': pending.id,
        })
        return pending

    def write(self, vals):
        res = super().write(vals)
        if vals.get('sn_line_side') and 'sn_line_side_pending_id' not in vals:
            for location in self:
                if not location.sn_line_side_pending_id:
                    location._ensure_line_side_hold_area()
        return res

    @api.model
    def _sn_get_inventory_adjustment_location(self, company=None):
        """Return the inventory adjustment location of a company.

        Odoo creates that location without a XML id, and the other locations
        with an ``inventory`` usage (the scrap location, the virtual locations
        of the other operations) sort before it on ``complete_name``: looking
        the location up on the usage alone returns the wrong one. The location
        is therefore read from the default stock location of the products
        first, then matched on its name, and only falls back on the usage.
        """
        company = company or self.env.company
        domain = [
            ('usage', '=', 'inventory'),
            ('company_id', 'in', [company.id, False]),
        ]
        default_location_id = self.env['ir.default']._get(
            'product.template', 'property_stock_inventory',
            company_id=company.id)
        if default_location_id:
            location = self.browse(default_location_id).exists()
            if location and location.usage == 'inventory':
                return location
        location = self.search(
            domain + [('name', 'in', list(INVENTORY_ADJUSTMENT_NAMES))],
            limit=1)
        return location or self.search(domain, limit=1)

    def _sn_is_other_operation_location(self):
        """Whether the location is the virtual location of an other operation."""
        self.ensure_one()
        return bool(self.env['sn.wsd.stock.other.operation.type'].sudo()
                    .with_context(active_test=False)
                    .search_count([('location_id', '=', self.id)], limit=1))
