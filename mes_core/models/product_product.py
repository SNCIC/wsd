# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ProductProduct(models.Model):
    _inherit = 'product.product'

    # Unified material specification (规格型号), stored on the template like the
    # legacy wsd stack (sn_wsd_mrp / sn_wsd_material / sn_wsd_kingdee map it to
    # Kingdee's FSpecification) so both module sets stay interchangeable.
    material_specification = fields.Char(
        related='product_tmpl_id.material_specification',
        string='Material Specification',
        store=True,
        readonly=False,
    )

    mes_route_ids = fields.Many2many(
        'mes.route',
        'mes_route_product_rel',
        'product_id',
        'route_id',
        string='Applicable MES Routes',
        domain=[('is_mo_override', '=', False), ('state', '!=', 'draft')],
        check_company=True,
        help='Standard MES routes applicable to this product.',
    )
    mes_default_route_id = fields.Many2one(
        'mes.route',
        string='Default MES Route',
        domain=[('state', '=', 'active'), ('is_mo_override', '=', False)],
        check_company=True,
        help='Default active MES route automatically applied when creating Manufacturing Orders for this product.',
    )

    @api.model
    def _filter_applicable_route_commands(self, commands):
        """Drop product-level route links to MO overrides and draft routes."""
        Route = self.env['mes.route'].with_context(active_test=False)
        valid_domain = [
            ('is_mo_override', '=', False),
            ('state', '!=', 'draft'),
        ]
        if isinstance(commands, models.BaseModel) and commands._name == 'mes.route':
            return commands.filtered(lambda r: not r.is_mo_override and r.state != 'draft')
        if not isinstance(commands, (list, tuple)):
            return commands
        if commands and all(isinstance(item, int) for item in commands):
            valid_ids = set(Route.search([('id', 'in', list(commands))] + valid_domain).ids)
            return [rid for rid in commands if rid in valid_ids]
        linked_ids = set()
        for command in commands:
            if not isinstance(command, (list, tuple)) or not command:
                continue
            if command[0] == fields.Command.LINK and isinstance(command[1], int):
                linked_ids.add(command[1])
            elif command[0] == fields.Command.SET:
                linked_ids.update(command[2] or [])
        if not linked_ids:
            return commands
        valid_ids = set(Route.search([('id', 'in', list(linked_ids))] + valid_domain).ids)
        if linked_ids <= valid_ids:
            return commands
        filtered = []
        for command in commands:
            if not isinstance(command, (list, tuple)) or not command:
                filtered.append(command)
                continue
            if command[0] == fields.Command.LINK and isinstance(command[1], int):
                if command[1] in valid_ids:
                    filtered.append(command)
            elif command[0] == fields.Command.SET:
                ids = [rid for rid in (command[2] or []) if rid in valid_ids]
                if command[2] and not ids:
                    continue
                filtered.append((fields.Command.SET, 0, ids))
            else:
                filtered.append(command)
        return filtered

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._sync_default_route_to_applicable()
        records.mes_route_ids._sync_product_records()
        return records

    def write(self, vals):
        if 'mes_route_ids' in vals:
            vals = dict(
                vals,
                mes_route_ids=self._filter_applicable_route_commands(vals['mes_route_ids']),
            )
        if vals.get('mes_default_route_id'):
            raw_default = vals['mes_default_route_id']
            default_route = (
                raw_default if isinstance(raw_default, models.BaseModel)
                else self.env['mes.route'].browse(raw_default)
            )
            if default_route.is_mo_override:
                raise UserError(_(
                    'An MO-specific override route cannot be set as a product default route.'))
        old_routes = {}
        if 'mes_route_ids' in vals:
            for prod in self:
                old_routes[prod.id] = prod.mes_route_ids
        res = super().write(vals)
        if 'mes_default_route_id' in vals and vals['mes_default_route_id']:
            self._sync_default_route_to_applicable()
        if 'mes_route_ids' in vals:
            # Many2many commands written on the product side update the
            # relation table directly: mes.route.write never runs, so the
            # drawing-number records of the routes that gained or lost this
            # product are synced here.
            affected = self.env['mes.route']
            for prod in self:
                affected |= prod.mes_route_ids | old_routes.get(prod.id, self.env['mes.route'])
            affected._sync_product_records()
        return res

    def _sync_default_route_to_applicable(self):
        """Ensure a product's default route always includes this product in route.product_ids."""
        for prod in self.filtered('mes_default_route_id'):
            route = prod.mes_default_route_id
            if route.is_mo_override or route.state == 'draft':
                continue
            if prod not in route.product_ids:
                route.with_context(mes_skip_route_lock=True).write({
                    'product_ids': [fields.Command.link(prod.id)],
                })


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    material_specification = fields.Char(
        string='Material Specification',
        tracking=True,
        help="Unified material specification / 规格型号 (Kingdee FSpecification), "
             "shown beside the material code wherever a product is used.",
    )

    mes_default_route_id = fields.Many2one(
        'mes.route',
        string='Default MES Route',
        compute='_compute_mes_route_fields',
        inverse='_inverse_mes_default_route_id',
        domain=[('state', '=', 'active'), ('is_mo_override', '=', False)],
        check_company=True,
    )
    mes_route_ids = fields.Many2many(
        'mes.route',
        string='Applicable MES Routes',
        compute='_compute_mes_route_fields',
        inverse='_inverse_mes_route_ids',
        domain=[('is_mo_override', '=', False), ('state', '!=', 'draft')],
    )

    @api.depends('product_variant_ids.mes_default_route_id', 'product_variant_ids.mes_route_ids')
    def _compute_mes_route_fields(self):
        for tmpl in self:
            variant = tmpl.product_variant_id
            tmpl.mes_default_route_id = variant.mes_default_route_id if variant else False
            tmpl.mes_route_ids = variant.mes_route_ids if variant else self.env['mes.route']

    def _inverse_mes_default_route_id(self):
        for tmpl in self:
            if len(tmpl.product_variant_ids) == 1:
                tmpl.product_variant_ids.mes_default_route_id = tmpl.mes_default_route_id

    def _inverse_mes_route_ids(self):
        for tmpl in self:
            if len(tmpl.product_variant_ids) == 1:
                tmpl.product_variant_ids.mes_route_ids = tmpl.mes_route_ids
