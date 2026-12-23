# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class MesRouteProductRecord(models.Model):
    """Persisted drawing-number record of a product bound to a MES route.

    The live binding between a product and a route is the ``product_ids``
    many2many, and the drawing number shown on a route (the product's internal
    reference) is computed from it: removing the binding used to wipe the
    material off the route. This table snapshots the drawing number at bind
    time and is append-only — unbinding stamps ``unbound_on`` instead of
    deleting the row, so the route keeps its history and stays searchable by
    drawing number after the product side dropped the route.
    """

    _name = 'mes.route.product.record'
    _description = 'MES Route Drawing Number Record'
    _order = 'bound_on desc, id desc'
    _check_company_auto = True

    route_id = fields.Many2one(
        'mes.route',
        string='MES Route',
        required=True,
        index=True,
        ondelete='cascade',
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        index=True,
        ondelete='set null',
        check_company=True,
        help="The product the route was bound to. Stays NULL once the product "
             "is deleted: the snapshots below keep the record readable.",
    )
    product_code = fields.Char(
        string='Drawing Number',
        index='btree_not_null',
        help="Snapshot of the product's internal reference (the drawing "
             "number of this project) taken when the route was bound.",
    )
    product_name = fields.Char(string='Product Name')
    material_specification = fields.Char(string='Specification')
    bound_on = fields.Datetime(
        string='Bound On',
        default=fields.Datetime.now,
        required=True,
    )
    unbound_on = fields.Datetime(
        string='Unbound On',
        help="Set when the product was removed from the route's applicable "
             "products. Empty while the binding is live; never deletes the row.",
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        index=True,
    )

    _route_product_uniq = models.Constraint(
        'unique (route_id, product_id, company_id)',
        'A route keeps one drawing-number record per product.',
    )
