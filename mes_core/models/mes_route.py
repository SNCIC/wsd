# Part of Odoo. See LICENSE file for full copyright and licensing details.

from collections import deque
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


_POSITION_ONLY_FIELDS = frozenset({'pos_x', 'pos_y'})
_NODE_ROUTING_FIELDS = frozenset({'node_type', 'track_mode', 'sequence', 'gate_policy'})
# Fields that define which operation a node is: frozen once the node has shopfloor execution records.
_NODE_IDENTITY_FIELDS = frozenset({'template_id', 'code', 'name', 'node_type'})


class MesRoute(models.Model):
    _name = 'mes.route'
    _description = 'MES Manufacturing Route (DAG)'
    _inherit = ['mail.thread']
    _order = 'code, version desc, id desc'
    _rec_names_search = ['name', 'code']
    _check_company_auto = True

    _rec_names_search = ['code', 'name']

    _code_version_company_uniq = models.Constraint(
        'unique (code, version, company_id)',
        'Route code and version must be unique per company.',
    )

    @api.model
    def name_search(self, name='', args=None, operator='ilike', limit=100):
        """Rank product-matched routes first when the caller passes the product
        in the context (used by the MO route dropdown so dedicated routes sort
        above generic ones)."""
        product_id = self.env.context.get('mes_rank_product_id')
        if not product_id:
            return super().name_search(name, args, operator, limit=limit)
        results = super().name_search(name, args, operator, limit=None)
        matched_ids = set(
            self.search(
                [('id', 'in', [res[0] for res in results]), ('product_ids', 'in', [product_id])]
            ).ids
        )
        ranked = sorted(results, key=lambda res: res[0] not in matched_ids)
        return ranked[:limit] if limit else ranked

    @api.depends('code', 'name')
    def _compute_display_name(self):
        """Show the route as "[code] name" wherever it is referenced (product
        default route, MO route dropdown, tags), the way products show
        "[internal reference] name"."""
        for route in self:
            route.display_name = '[%s] %s' % (route.code, route.name) if route.code else route.name

    name = fields.Char(string='Route Name', required=True, tracking=True)
    code = fields.Char(string='Route Code', required=True, index=True, tracking=True)
    version = fields.Char(string='Version', default='1.0', required=True, tracking=True)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('active', 'Active'),
            ('obsolete', 'Obsolete'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
    )
    default_track_mode = fields.Selection(
        [
            ('sn_pass', 'SN Pass Tracking'),
            ('lot_pass', 'Lot / Flow Card Pass'),
            ('batch_report', 'Batch Quantity Report'),
        ],
        string='Default Tracking Mode',
        default='sn_pass',
        required=True,
    )
    date_start = fields.Date(
        string='Effective Date',
        default=fields.Date.context_today,
        help='First day this route version is in force. An ERP keeps the same window '
             'on the route it holds (Kingdee: FEFFECTDATE).',
    )
    date_end = fields.Date(
        string='Expiration Date',
        help='Last day this route version is in force. Empty keeps it open ended, '
             'which an ERP writes as its own open date (Kingdee: 9999-12-31).',
    )
    product_ids = fields.Many2many(
        'product.product',
        'mes_route_product_rel',
        'route_id',
        'product_id',
        string='Applicable Products',
        check_company=True,
    )
    product_record_ids = fields.One2many(
        'mes.route.product.record',
        'route_id',
        string='Drawing Number Records',
        help='Append-only history of the products (drawing numbers) this route '
             'was ever bound to. Removing a binding stamps the record as '
             'unbound instead of deleting it.',
    )
    node_ids = fields.One2many('mes.route.node', 'route_id', string='Process Nodes', copy=True)
    edge_ids = fields.One2many('mes.route.edge', 'route_id', string='Directed Edges', copy=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )
    is_mo_override = fields.Boolean(
        string='MO Specific Override',
        default=False,
        readonly=True,
        index=True,
        copy=False,
        help='True when this route is a private Copy-on-Write fork dedicated to a single Manufacturing Order.',
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        readonly=True,
        index='btree_not_null',
        ondelete='cascade',
        copy=False,
        check_company=True,
        help='Manufacturing Order that exclusively owns this override route.',
    )
    source_route_id = fields.Many2one(
        'mes.route',
        string='Source Route',
        readonly=True,
        index='btree_not_null',
        ondelete='set null',
        copy=False,
        help='Original standard route from which this version or MO override was cloned.',
    )
    is_structure_locked = fields.Boolean(
        string='Structure Locked',
        compute='_compute_is_structure_locked',
        help='True when the entire route structure cannot be edited directly.',
    )
    note = fields.Text(string='Description')

    def _get_referenced_route_ids(self):
        """Return set of route IDs currently referenced by any MO or MES unit."""
        if not self.ids:
            return set()
        mo_groups = self.env['mrp.production'].sudo()._read_group(
            [('mes_route_id', 'in', self.ids)],
            ['mes_route_id'],
        )
        referenced = {route.id for (route,) in mo_groups if route}
        remaining = [rid for rid in self.ids if rid not in referenced]
        if remaining:
            unit_groups = self.env['mes.unit'].sudo()._read_group(
                [('route_id', 'in', remaining)],
                ['route_id'],
            )
            referenced.update(route.id for (route,) in unit_groups if route)
        return referenced

    @api.depends('state', 'is_mo_override', 'mo_id.state')
    def _compute_is_structure_locked(self):
        standard_draft = self.filtered(lambda r: not r.is_mo_override and r.state == 'draft')
        referenced_ids = standard_draft._get_referenced_route_ids() if standard_draft else set()
        for route in self:
            if route.is_mo_override:
                route.is_structure_locked = bool(route.mo_id and route.mo_id.state in ('done', 'cancel'))
            elif route.state != 'draft':
                route.is_structure_locked = True
            else:
                route.is_structure_locked = route.id in referenced_ids

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for route in self:
            if route.date_start and route.date_end and route.date_end < route.date_start:
                raise ValidationError(_(
                    'The expiration date of %s cannot be before its effective date.',
                    route.display_name))

    def _get_next_version(self):
        """Compute next unique version string for this route code within the same company."""
        self.ensure_one()
        existing = set(self.sudo().search([
            ('code', '=', self.code),
            ('company_id', '=', self.company_id.id),
        ]).mapped('version'))
        match = re.match(r'^(\d+)(?:\.(\d+))?$', (self.version or '').strip())
        if match:
            major = int(match.group(1))
            has_minor = match.group(2) is not None
            while True:
                major += 1
                candidate = f'{major}.0' if has_minor else str(major)
                if candidate not in existing:
                    return candidate
        idx = 2
        while True:
            candidate = f'{self.version or "1.0"}-v{idx}'
            if candidate not in existing:
                return candidate
            idx += 1

    def _get_next_code(self):
        """Next available route code for copy/new: bump the trailing number within
        the same code prefix, keeping zero padding (GXLX001 -> GXLX002). Codes
        without a trailing number get one appended (ABC -> ABC1)."""
        self.ensure_one()
        code = (self.code or '').strip()
        match = re.search(r'^(.*?)(\d+)$', code)
        prefix, width = (match.group(1), len(match.group(2))) if match else (code, 0)
        return self._next_code_for_prefix(prefix, width, self.company_id)

    @api.model
    def _next_code_for_prefix(self, prefix, width, company):
        prefix = prefix or ''
        codes = self.sudo().search([
            ('code', '=like', prefix + '%'),
            ('company_id', '=', company.id if company else False),
        ]).mapped('code')
        pattern = re.compile(r'^%s(\d+)$' % re.escape(prefix))
        max_num = 0
        for existing in codes:
            match = pattern.match((existing or '').strip())
            if match:
                max_num = max(max_num, int(match.group(1)))
        candidate = str(max_num + 1)
        if width:
            candidate = candidate.zfill(width)
        return prefix + candidate

    @api.model
    def _next_default_code(self, company):
        """Auto code for manually created routes: follow the code prefix that
        currently holds the highest trailing number in the company."""
        codes = self.sudo().search([
            ('company_id', '=', company.id if company else False),
        ]).mapped('code')
        best = None  # (number, prefix, width)
        for existing in codes:
            match = re.search(r'^(.*?)(\d+)$', (existing or '').strip())
            if match:
                num = int(match.group(2))
                if best is None or num > best[0]:
                    best = (num, match.group(1), len(match.group(2)))
        if best is None:
            return 'ROUTE1'
        return self._next_code_for_prefix(best[1], best[2], company)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('is_mo_override'):
                vals['product_ids'] = [fields.Command.clear()]
            if not (vals.get('code') or '').strip():
                company = (
                    self.env['res.company'].browse(vals['company_id'])
                    if vals.get('company_id') else self.env.company
                )
                vals['code'] = self._next_default_code(company)
        routes = super().create(vals_list)
        routes._sync_product_records()
        return routes

    @api.model
    def _is_binding_removal_only(self, commands):
        """Whether many2many commands only remove existing links."""
        if not isinstance(commands, (list, tuple)):
            return True
        for command in commands:
            if not isinstance(command, (list, tuple)) or not command:
                continue
            if command[0] in (fields.Command.LINK, fields.Command.CREATE):
                return False
            if command[0] == fields.Command.SET and command[2]:
                return False
        return True

    def _clone_route_structure(self, route_vals=None):
        """Deep-clone this route, all its nodes (with source_node_id), and remapped DAG edges.

        Product-level bindings (``product_ids``) are never cloned: an MO
        override or a new version lives by its own lifecycle, and copying the
        source bindings would pollute every product's applicable route list.
        """
        self.ensure_one()
        vals = {
            'name': self.name,
            'code': self.code,
            'version': self.version,
            'state': 'draft',
            'default_track_mode': self.default_track_mode,
            'company_id': self.company_id.id,
            'is_mo_override': False,
            'mo_id': False,
            'source_route_id': self.id,
            'note': self.note,
        }
        if route_vals:
            vals.update(route_vals)
        vals['product_ids'] = [fields.Command.clear()]
        new_route = self.with_context(mes_skip_route_lock=True, mes_skip_wip_sync=True).create(vals)
        node_map = {}
        for node in self.node_ids.sorted(lambda n: (n.sequence, n.id)):
            new_node = node.with_context(mes_skip_route_lock=True, mes_skip_wip_sync=True).copy({
                'route_id': new_route.id,
                'source_node_id': node.id,
                'piece_unit_price': node.piece_unit_price,
            })
            node_map[node.id] = new_node
        for edge in self.edge_ids.sorted(lambda e: (e.priority, e.id)):
            from_new = node_map.get(edge.from_node_id.id)
            to_new = node_map.get(edge.to_node_id.id)
            if from_new and to_new:
                edge.with_context(mes_skip_route_lock=True, mes_skip_wip_sync=True).copy({
                    'route_id': new_route.id,
                    'from_node_id': from_new.id,
                    'to_node_id': to_new.id,
                })
        return new_route, node_map

    def copy(self, default=None):
        default = dict(default or {})
        new_routes = self.env['mes.route']
        for route in self:
            vals = dict(default)
            vals.setdefault('code', route._get_next_code())
            vals.setdefault('version', '1.0')
            vals.setdefault('state', 'draft')
            vals.setdefault('is_mo_override', False)
            vals.setdefault('mo_id', False)
            vals.setdefault('source_route_id', route.id)
            cloned, _node_map = route._clone_route_structure(vals)
            new_routes |= cloned
        return new_routes

    def action_create_new_version(self):
        """Create a new draft version of a standard route without affecting existing MOs."""
        self.ensure_one()
        if self.is_mo_override:
            raise UserError(_('Cannot create a standard version from an MO-specific override route.'))
        new_version = self._get_next_version()
        new_route, _node_map = self._clone_route_structure({
            'version': new_version,
            'state': 'draft',
            'is_mo_override': False,
            'mo_id': False,
            'source_route_id': self.id,
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _('MES Route v%s', new_version),
            'res_model': 'mes.route',
            'res_id': new_route.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_duplicate_route(self):
        """Duplicate this route with an auto-incremented code and open the copy."""
        self.ensure_one()
        if self.is_mo_override:
            raise UserError(_('Cannot duplicate an MO-specific override route.'))
        new_route = self.copy()
        return {
            'type': 'ir.actions.act_window',
            'name': _('MES Route'),
            'res_model': 'mes.route',
            'res_id': new_route.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'current',
        }

    def _sync_mo_wip_routing(self):
        """Automatically recompute allowed_next_node_ids for new/in_progress units on MO override routes."""
        if self.env.context.get('mes_skip_wip_sync'):
            return
        for route in self.filtered(lambda r: r.is_mo_override and r.mo_id and r.mo_id.state not in ('done', 'cancel')):
            start_nodes = route._get_start_nodes()
            units = self.env['mes.unit'].search([
                ('mo_id', '=', route.mo_id.id),
                ('state', 'in', ('new', 'in_progress')),
            ])
            for unit in units:
                if unit.state == 'new' or not unit.current_node_id:
                    target_nodes = start_nodes
                elif unit.unit_type == 'panel':
                    continue
                else:
                    target_nodes = unit.current_node_id._resolve_next_sn_nodes(condition='pass', unit=unit)
                unit.write({'allowed_next_node_ids': [fields.Command.set(target_nodes.ids)]})

    def write(self, vals):
        if 'product_ids' in vals and any(route.is_mo_override for route in self):
            if not self._is_binding_removal_only(vals['product_ids']):
                raise UserError(_(
                    'MO-specific override routes cannot be bound to products.'))
        removed_by_route = {}
        if 'product_ids' in vals:
            for route in self:
                removed_by_route[route.id] = set(route.product_ids.ids)
        res = super().write(vals)
        if 'node_ids' in vals:
            self._sync_linear_pass_edges()
        if 'product_ids' in vals:
            for route in self:
                old_ids = removed_by_route.get(route.id, set())
                new_ids = set(route.product_ids.ids)
                removed_ids = old_ids - new_ids
                if removed_ids:
                    affected_products = self.env['product.product'].search([
                        ('id', 'in', list(removed_ids)),
                        ('mes_default_route_id', '=', route.id),
                    ])
                    if affected_products:
                        affected_products.write({'mes_default_route_id': False})
            self._sync_product_records()
        return res

    def _is_linear_pass_topology(self, nodes):
        """Return whether existing edges form unbranched PASS chains only."""
        edges = self.edge_ids
        if edges.filtered(
            lambda edge: edge.condition_type != 'pass'
            or edge.sample_rate
            or edge.is_dynamic_return
        ):
            return False
        incoming = {}
        outgoing = {}
        for edge in edges:
            from_id = edge.from_node_id.id
            to_id = edge.to_node_id.id
            if from_id in outgoing or to_id in incoming:
                return False
            outgoing[from_id] = to_id
            incoming[to_id] = from_id
        node_ids = set(nodes.ids)
        if any(
            node_id not in node_ids
            for node_id in set(outgoing) | set(incoming)
        ):
            return False
        for start_id in outgoing:
            seen = set()
            current_id = start_id
            while current_id in outgoing:
                if current_id in seen:
                    return False
                seen.add(current_id)
                current_id = outgoing[current_id]
        return True

    def _sync_linear_pass_edges(self):
        """Keep the DAG PASS chain aligned with the node list order.

        The route form reorders nodes through ``sequence`` (the handle widget),
        while shopfloor execution follows the DAG edges. For simple linear draft
        routes, rebuild or repair the PASS chain from the sequence order so
        dragging a row, adding a node inline or removing one keeps both views
        in sync. Branched or conditional DAGs are left to the visual designer.
        """
        if (
            self.env.context.get('sn_kingdee_syncing')
            or self.env.context.get('mes_skip_route_lock')
            or self.env.context.get('mes_skip_route_edge_sync')
        ):
            return False
        Edge = self.env['mes.route.edge']
        changed = False
        for route in self.filtered(
            lambda r: r.state == 'draft'
            and not r.is_mo_override
            and not r.is_structure_locked
        ):
            nodes = route.node_ids.sorted(lambda node: (node.sequence, node.id))
            if len(nodes) < 2 or not route._is_linear_pass_topology(nodes):
                continue
            expected = list(zip(nodes, nodes[1:]))
            edges = route.edge_ids
            expected_keys = {(from_node.id, to_node.id) for from_node, to_node in expected}
            current_keys = {
                (edge.from_node_id.id, edge.to_node_id.id) for edge in edges
            }
            if expected_keys == current_keys and all(
                edge.condition_type == 'pass'
                and edge.priority == 10
                and not edge.sample_rate
                and not edge.is_dynamic_return
                for edge in edges
            ):
                continue
            edge_by_from = {}
            for edge in edges.sorted('id'):
                edge_by_from.setdefault(edge.from_node_id.id, edge)
            used = set()
            for from_node, to_node in expected:
                edge = edge_by_from.get(from_node.id)
                if edge and edge.id not in used:
                    used.add(edge.id)
                    vals = {}
                    if edge.to_node_id.id != to_node.id:
                        vals['to_node_id'] = to_node.id
                    if edge.priority != 10:
                        vals['priority'] = 10
                    if vals:
                        edge.write(vals)
                        changed = True
                else:
                    Edge.create({
                        'route_id': route.id,
                        'from_node_id': from_node.id,
                        'to_node_id': to_node.id,
                        'condition_type': 'pass',
                        'priority': 10,
                    })
                    changed = True
            leftover = edges.filtered(lambda edge: edge.id not in used)
            if leftover:
                leftover.unlink()
                changed = True
        return changed

    def _sync_product_records(self):
        """Mirror the live ``product_ids`` binding into the append-only record table.

        Every binding path funnels into the many2many, so this one sync covers
        them all: route-side ``product_ids`` edits (this model's create/write,
        version clones, activation migrations, the Kingdee import) and
        product-side edits (``mes_default_route_id`` goes through
        ``_sync_default_route_to_applicable``'s route write; ``mes_route_ids``
        tags call this directly because many2many commands written on the
        product never reach ``mes.route.write``). A product added to the route
        gets a record — or its existing record re-armed with a refreshed
        snapshot — and a product removed from the route only gets
        ``unbound_on`` stamped: rows are never deleted here.
        """
        if not self:
            return
        Record = self.env['mes.route.product.record']
        records = Record.search([('route_id', 'in', self.ids)])
        by_route = {}
        for record in records:
            by_route.setdefault(record.route_id.id, {})[record.product_id.id] = record
        now = fields.Datetime.now()
        for route in self:
            by_product = by_route.get(route.id, {})
            current_ids = set(route.product_ids.ids)
            for product in route.product_ids:
                snapshot = {
                    'product_code': product.default_code or '',
                    'product_name': product.name or '',
                    'material_specification': product.material_specification or '',
                }
                record = by_product.get(product.id)
                if record:
                    if record.unbound_on or any(
                        record[name] != value for name, value in snapshot.items()
                    ):
                        record.write({**snapshot, 'unbound_on': False})
                else:
                    Record.create({
                        'route_id': route.id,
                        'product_id': product.id,
                        'company_id': route.company_id.id,
                        **snapshot,
                    })
            for product_id, record in by_product.items():
                if product_id and product_id not in current_ids and not record.unbound_on:
                    record.write({'unbound_on': now})

    def action_activate(self):
        for route in self:
            if not route.node_ids:
                raise UserError(_('Route %s must have at least one process node before activation.', route.name))
            if not route._get_start_nodes():
                raise UserError(_('Route %s must have at least one start node.', route.name))
        self.write({'state': 'active'})
        # Smooth version switch for standard routes: obsolete older active versions & migrate product defaults
        for route in self.filtered(lambda r: not r.is_mo_override):
            old_active_routes = self.search([
                ('id', '!=', route.id),
                ('code', '=', route.code),
                ('company_id', '=', route.company_id.id),
                ('is_mo_override', '=', False),
                ('state', '=', 'active'),
            ])
            if old_active_routes:
                old_active_routes.write({'state': 'obsolete'})
            candidate_old_routes = old_active_routes
            if route.source_route_id and not route.source_route_id.is_mo_override:
                candidate_old_routes |= route.source_route_id
            if candidate_old_routes:
                default_products = self.env['product.product'].search([
                    ('mes_default_route_id', 'in', candidate_old_routes.ids),
                ])
                # Carry the applicable-product bindings of the old version to
                # the new active version, then release the old version so the
                # product only lists the live version (records keep history).
                products_to_migrate = default_products | candidate_old_routes.mapped('product_ids')
                if default_products:
                    default_products.write({'mes_default_route_id': route.id})
                missing_products = products_to_migrate - route.product_ids
                if missing_products:
                    route.with_context(mes_skip_route_lock=True).write({
                        'product_ids': [fields.Command.link(pid) for pid in missing_products.ids],
                    })
                for old_route in candidate_old_routes:
                    shared_products = old_route.product_ids & products_to_migrate
                    if shared_products:
                        old_route.with_context(mes_skip_route_lock=True).write({
                            'product_ids': [
                                fields.Command.unlink(pid) for pid in shared_products.ids
                            ],
                        })

    def action_set_obsolete(self):
        """Retire the routes, one form or a whole selection of the list.

        A route already obsolete is left as it is, so a selection that mixes
        states can be retired in one go.
        """
        for route in self:
            if route.is_mo_override:
                raise UserError(_('MO-specific override route %s cannot be marked obsolete.', route.display_name))
        routes = self.filtered(lambda route: route.state != 'obsolete')
        if routes:
            routes.write({'state': 'obsolete'})

    def action_restore_active(self):
        """Bring an obsolete route back into use, straight to active.

        A route retired by mistake goes back to the state it had: it does not
        pass through draft, which would unlock its structure. Only one version
        of a code is active at a time, so a route whose code already has another
        active version is refused: that version has to be retired first.
        """
        for route in self:
            if route.is_mo_override:
                raise UserError(_('MO-specific override route %s cannot be restored.', route.display_name))
            if route.state != 'obsolete':
                raise UserError(_('Route %s is not obsolete.', route.display_name))
            other = self.search([
                ('id', 'not in', self.ids),
                ('code', '=', route.code),
                ('company_id', '=', route.company_id.id),
                ('is_mo_override', '=', False),
                ('state', '=', 'active'),
            ], limit=1)
            if other:
                raise UserError(_(
                    'Route %(route)s cannot be restored: version %(version)s of the '
                    'same code is active. Mark it obsolete first.',
                    route=route.display_name, version=other.version,
                ))
        codes = self.mapped(lambda route: (route.code, route.company_id.id))
        if len(codes) != len(set(codes)):
            raise UserError(_('Select one version per route code to restore.'))
        return self.action_activate()

    def action_set_draft(self):
        referenced_ids = self._get_referenced_route_ids()
        for route in self:
            if route.is_mo_override:
                raise UserError(_('MO-specific override route %s cannot be reset to draft.', route.display_name))
            if route.id in referenced_ids:
                raise UserError(_(
                    'Route %(route)s is already referenced by manufacturing orders or units and cannot be reset to draft. '
                    'Please use "New Version" instead.',
                    route=route.display_name,
                ))
        self.write({'state': 'draft'})

    def action_open_dag_designer(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'name': _('DAG Route Designer: %s', self.name),
            'tag': 'mes_core_route_designer',
            'params': {'route_id': self.id},
            'context': {'default_route_id': self.id},
        }

    def get_dag_graph_data(self):
        """Return full graph payload for the OWL visual drag-and-drop DAG designer."""
        self.ensure_one()
        nodes = self.node_ids.sorted(lambda n: (n.sequence, n.id))
        # Auto-assign clean default layout coordinates for unpositioned nodes
        if nodes and all(n.pos_x == 0 and n.pos_y == 0 for n in nodes):
            self._auto_layout_nodes()
        workcenters = self.env['mrp.workcenter'].search_read(
            [], ['id', 'name', 'station_code', 'wc_type'], order='sequence, id'
        )
        templates = self.env['mes.operation.template'].search_read(
            [('active', '=', True)],
            ['id', 'code', 'name', 'category', 'node_type', 'track_mode', 'gate_policy', 'is_panel_split', 'min_stay_minutes', 'max_rework_count'],
            order='category, sequence, code, id',
        )
        usage_groups = self.env['mes.route.node'].sudo()._read_group(
            [('template_id', '!=', False)],
            ['template_id'],
            ['__count'],
        )
        usage_map = {tpl.id: count for tpl, count in usage_groups if tpl}
        for tpl in templates:
            tpl['usage_count'] = usage_map.get(tpl['id'], 0)
        return {
            'route': {
                'id': self.id,
                'name': self.name,
                'code': self.code,
                'version': self.version,
                'state': self.state,
                'default_track_mode': self.default_track_mode,
                'is_mo_override': self.is_mo_override,
                'mo_id': self.mo_id.id if self.mo_id else False,
                'mo_name': self.mo_id.name if self.mo_id else '',
                'is_structure_locked': self.is_structure_locked,
            },
            'nodes': [
                {
                    'id': n.id,
                    'code': n.code,
                    'name': n.name,
                    'sequence': n.sequence,
                    'node_type': n.node_type,
                    'track_mode': n.track_mode,
                    'report_mode': n.report_mode,
                    'gate_policy': n.gate_policy,
                    'workcenter_ids': n.workcenter_ids.ids,
                    'is_panel_split': n.is_panel_split,
                    'min_stay_minutes': n.min_stay_minutes,
                    'max_rework_count': n.max_rework_count,
                    'inline_retest_limit': n.inline_retest_limit,
                    'piece_unit_price': n.piece_unit_price,
                    'pos_x': n.pos_x,
                    'pos_y': n.pos_y,
                    'is_locked': n.is_locked,
                    'is_exec_locked': bool(
                        n.is_locked and self.is_mo_override and not self.is_structure_locked
                    ),
                }
                for n in nodes
            ],
            'edges': [
                {
                    'id': e.id,
                    'from_node_id': e.from_node_id.id,
                    'to_node_id': e.to_node_id.id,
                    'condition_type': e.condition_type,
                    'sample_rate': e.sample_rate,
                    'is_dynamic_return': e.is_dynamic_return,
                    'priority': e.priority,
                    'is_locked': e.is_locked,
                }
                for e in self.edge_ids.sorted(lambda e: (e.priority, e.id))
            ],
            'workcenters': workcenters,
            'operation_templates': templates,
        }

    def _auto_layout_nodes(self):
        """Compute clean left-to-right layered positions using BFS from start nodes."""
        self.ensure_one()
        nodes = self.node_ids.sorted(lambda n: (n.sequence, n.id))
        if not nodes:
            return
        start_nodes = self._get_start_nodes()
        levels = {}
        queue = deque([(n.id, 0) for n in start_nodes])
        for n in start_nodes:
            levels[n.id] = 0
        outgoing = {}
        for edge in self.edge_ids.sorted(lambda e: (e.priority, e.id)):
            outgoing.setdefault(edge.from_node_id.id, []).append(edge)
        while queue:
            nid, lvl = queue.popleft()
            for edge in outgoing.get(nid, []):
                if edge.is_dynamic_return:
                    continue
                tid = edge.to_node_id.id
                if tid not in levels:
                    levels[tid] = lvl + 1
                    queue.append((tid, lvl + 1))
        max_lvl = max(levels.values(), default=0)
        for n in nodes:
            if n.id not in levels:
                max_lvl += 1
                levels[n.id] = max_lvl
        by_level = {}
        for n in nodes:
            by_level.setdefault(levels[n.id], []).append(n)
        for lvl, lvl_nodes in by_level.items():
            for row_idx, node in enumerate(lvl_nodes):
                node.write({
                    'pos_x': 60.0 + lvl * 280.0,
                    'pos_y': 80.0 + row_idx * 150.0,
                })

    def action_auto_layout_dag(self):
        self.ensure_one()
        self._auto_layout_nodes()
        return self.get_dag_graph_data()

    def save_dag_positions(self, positions):
        """Batch persist dragged node coordinates: {str(node_id): {'pos_x': x, 'pos_y': y}}."""
        self.ensure_one()
        node_map = {n.id: n for n in self.node_ids}
        for nid_str, pos in (positions or {}).items():
            node = node_map.get(int(nid_str))
            if node and isinstance(pos, dict):
                node.write({
                    'pos_x': float(pos.get('pos_x', node.pos_x)),
                    'pos_y': float(pos.get('pos_y', node.pos_y)),
                })
        return True

    def create_dag_node(self, vals):
        self.ensure_one()
        vals = vals or {}
        template_id = vals.get('template_id')
        if not template_id:
            #. odoo-python
            raise UserError(_(
                'Pick an operation template from the library — free-typed '
                'nodes cannot be run by any station.'))
        tpl = self.env['mes.operation.template'].browse(
            int(template_id)).exists()
        if not tpl:
            #. odoo-python
            raise UserError(_('Operation template not found.'))
        # identity (code / name / node_type / track mode...) comes from the
        # template only; the client may position and price the node.
        clean = tpl._prepare_route_node_vals(self)
        allowed = {
            'is_panel_split', 'min_stay_minutes', 'max_rework_count',
            'inline_retest_limit', 'piece_unit_price', 'pos_x', 'pos_y',
            'sequence',
        }
        for k, v in vals.items():
            if k in allowed:
                clean[k] = v
        clean['route_id'] = self.id
        if 'sequence' not in clean:
            clean['sequence'] = (max(self.node_ids.mapped('sequence'), default=0) + 10)
        node = self.env['mes.route.node'].create(clean)
        return {'node_id': node.id, 'graph': self.get_dag_graph_data()}

    def update_dag_node(self, node_id, vals):
        self.ensure_one()
        node = self.node_ids.filtered(lambda n: n.id == int(node_id))
        if not node:
            raise UserError(_('Node not found in this route.'))
        # code / name stay frozen to the template identity; the node work
        # center list is Kingdee-only and is not edited from the designer.
        allowed = {
            'node_type', 'track_mode', 'gate_policy',
            'is_panel_split', 'min_stay_minutes', 'max_rework_count',
            'inline_retest_limit',
            'piece_unit_price', 'pos_x', 'pos_y', 'sequence',
        }
        clean = {k: v for k, v in (vals or {}).items() if k in allowed}
        if clean:
            node.write(clean)
        return self.get_dag_graph_data()

    def delete_dag_node(self, node_id):
        self.ensure_one()
        node = self.node_ids.filtered(lambda n: n.id == int(node_id))
        if node:
            node.unlink()
        return self.get_dag_graph_data()

    def create_dag_edge(self, vals):
        self.ensure_one()
        clean = {
            'route_id': self.id,
            'from_node_id': int(vals['from_node_id']),
            'to_node_id': int(vals['to_node_id']),
            'condition_type': vals.get('condition_type', 'pass'),
            'sample_rate': int(vals.get('sample_rate', 0) or 0),
            'is_dynamic_return': bool(vals.get('is_dynamic_return', False)),
            'priority': int(vals.get('priority', 10) or 10),
        }
        edge = self.env['mes.route.edge'].create(clean)
        return {'edge_id': edge.id, 'graph': self.get_dag_graph_data()}

    def create_dag_node_and_edge(self, from_node_id, node_vals, edge_vals=None):
        """Atomically create a downstream node (from template or ad-hoc) and connect an edge to it."""
        self.ensure_one()
        from_node = self.node_ids.filtered(lambda n: n.id == int(from_node_id))
        if not from_node:
            raise UserError(_('Source node not found in this route.'))
        node_res = self.create_dag_node(node_vals or {})
        new_node_id = node_res['node_id']
        e_vals = dict(edge_vals or {})
        e_vals['from_node_id'] = from_node.id
        e_vals['to_node_id'] = new_node_id
        edge_res = self.create_dag_edge(e_vals)
        return {
            'node_id': new_node_id,
            'edge_id': edge_res['edge_id'],
            'graph': edge_res['graph'],
        }

    def update_dag_edge(self, edge_id, vals):
        self.ensure_one()
        edge = self.edge_ids.filtered(lambda e: e.id == int(edge_id))
        if not edge:
            raise UserError(_('Edge not found in this route.'))
        allowed = {'condition_type', 'sample_rate', 'is_dynamic_return', 'priority'}
        clean = {k: v for k, v in (vals or {}).items() if k in allowed}
        if clean:
            edge.write(clean)
        return self.get_dag_graph_data()

    def delete_dag_edge(self, edge_id):
        self.ensure_one()
        edge = self.edge_ids.filtered(lambda e: e.id == int(edge_id))
        if edge:
            edge.unlink()
        return self.get_dag_graph_data()

    def _get_start_nodes(self):
        self.ensure_one()
        start_nodes = self.node_ids.filtered(lambda n: n.node_type == 'start')
        if not start_nodes and self.node_ids:
            start_nodes = self.node_ids.sorted(lambda n: (n.sequence, n.id))[:1]
        return start_nodes

    def _get_terminal_nodes(self):
        """Return terminal process nodes (no outgoing 'pass' edge), excluding isolated repair nodes."""
        self.ensure_one()
        if not self.node_ids:
            return self.env['mes.route.node']
        pass_from_ids = set(
            self.edge_ids.filtered(lambda e: e.condition_type == 'pass').mapped('from_node_id').ids
        )
        non_repair_terminals = self.node_ids.filtered(
            lambda n: n.id not in pass_from_ids and n.node_type != 'repair'
        )
        if not non_repair_terminals:
            return self.env['mes.route.node']
        start_nodes = self._get_start_nodes()
        reachable_ids = set(start_nodes.ids)
        queue = deque(start_nodes)
        while queue:
            curr = queue.popleft()
            for edge in curr.outgoing_edge_ids.filtered(lambda e: not e.is_dynamic_return):
                nxt = edge.to_node_id
                if nxt.id not in reachable_ids and nxt.node_type != 'repair':
                    reachable_ids.add(nxt.id)
                    queue.append(nxt)
        reachable_terminals = non_repair_terminals.filtered(lambda n: n.id in reachable_ids)
        return reachable_terminals or non_repair_terminals


class MesRouteNode(models.Model):
    _name = 'mes.route.node'
    _description = 'MES Route Process Node'
    _order = 'sequence, id'

    _route_code_uniq = models.Constraint(
        'unique (route_id, code)',
        'Node code must be unique within a route.',
    )

    @api.constrains('template_id', 'route_id')
    def _check_template_id(self):
        """Nodes come from the operation-template library only: station pass
        rights and report attribution resolve through ``template_id``, so a
        template-less node could be run by no station at all. Module install
        and the legacy migration tool opt out via context keys. ``route_id``
        is listed so creation without a template (template_id absent from
        vals) still trips the check."""
        if (self.env.context.get('install_mode')
                or self.env.context.get('mes_skip_template_check')):
            return
        for node in self:
            if not node.template_id:
                #. odoo-python
                raise ValidationError(_(
                    'Node %s: pick an operation template — free-typed nodes '
                    'cannot be run by any station.', node.code or node.name))

    @api.model
    def _prepare_template_identity(self, vals_list):
        """Derive node identity (code / name / node type...) from the
        operation template when the client does not send it: the route form
        shows those fields readonly, and the web client drops onchange
        values of readonly fields on save, so the server fills them in."""
        Template = self.env['mes.operation.template']
        for vals in vals_list:
            tpl = Template.browse(vals.get('template_id')) if vals.get(
                'template_id') else Template
            if not tpl:
                continue
            if not vals.get('code'):
                route = self.env['mes.route'].browse(vals.get('route_id'))
                existing = set(route.node_ids.mapped('code'))
                code = tpl.code
                idx = 2
                while code in existing:
                    code = f'{tpl.code}-{idx}'
                    idx += 1
                vals['code'] = code
            vals.setdefault('name', tpl.name)
            vals.setdefault('node_type', tpl.node_type)
            vals.setdefault('track_mode', tpl.track_mode)
            vals.setdefault('gate_policy', tpl.gate_policy)
            vals.setdefault('is_panel_split', tpl.is_panel_split)
            vals.setdefault('min_stay_minutes', tpl.min_stay_minutes)
            vals.setdefault('max_rework_count', tpl.max_rework_count)

    route_id = fields.Many2one(
        'mes.route',
        string='Route',
        required=True,
        ondelete='cascade',
        index=True,
    )

    # Header information of the route carried on every node line, so the route
    # detail list can browse every node flat, sort, search and group on the
    # route columns, and hide the repeated header cells per route.
    route_code = fields.Char(
        string='Route Code',
        related='route_id.code',
        store=True,
        index=True,
        readonly=True,
    )
    route_name = fields.Char(
        string='Route Name',
        related='route_id.name',
        store=True,
        index=True,
        readonly=True,
    )
    route_version = fields.Char(
        string='Version',
        related='route_id.version',
        store=True,
        readonly=True,
    )
    route_state = fields.Selection(
        related='route_id.state',
        store=True,
        index=True,
        readonly=True,
    )
    route_track_mode = fields.Selection(
        string='Default Tracking Mode',
        related='route_id.default_track_mode',
        store=True,
        readonly=True,
    )
    route_date_start = fields.Date(
        string='Effective Date',
        related='route_id.date_start',
        store=True,
        readonly=True,
    )
    route_date_end = fields.Date(
        string='Expiration Date',
        related='route_id.date_end',
        store=True,
        readonly=True,
    )
    product_ids = fields.Many2many(
        related='route_id.product_ids',
        string='Applicable Products',
        readonly=True,
    )
    material_code = fields.Char(
        string='Material Code',
        compute='_compute_material_info',
        search='_search_material_code',
    )
    material_name = fields.Char(
        string='Material Name',
        compute='_compute_material_info',
        search='_search_material_name',
    )
    material_specification = fields.Char(
        string='Material Specification',
        compute='_compute_material_info',
        search='_search_material_specification',
    )
    route_is_mo_override = fields.Boolean(
        string='MO Specific Override',
        related='route_id.is_mo_override',
        store=True,
        index=True,
        readonly=True,
    )
    route_mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        related='route_id.mo_id',
        store=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='route_id.company_id',
        store=True,
        index=True,
        readonly=True,
    )
    sequence = fields.Integer(string='Sequence', default=10, required=True)
    template_id = fields.Many2one(
        'mes.operation.template',
        string='Operation Template',
        ondelete='restrict',
        index=True,
        help='Standard operation template this node runs. Station pass rights '
             'and report work centers resolve through this link; the node '
             'work center list below is Kingdee accounting data only.',
    )
    code = fields.Char(string='Node Code', required=True)
    name = fields.Char(string='Node Name', required=True)
    node_type = fields.Selection(
        [
            ('start', 'Start'),
            ('normal', 'Normal Operation'),
            ('inspect', 'Inspection / Test'),
            ('repair', 'Repair'),
            ('sample', 'Sampling'),
            ('pack', 'Packing'),
        ],
        string='Node Type',
        default='normal',
        required=True,
    )
    track_mode = fields.Selection(
        [
            ('sn_pass', 'SN Pass Tracking'),
            ('lot_pass', 'Lot / Flow Card Pass'),
            ('batch_report', 'Batch Quantity Report'),
        ],
        string='Tracking Mode',
        compute='_compute_track_mode',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
    )
    report_mode = fields.Selection(
        [
            ('auto_from_pass', 'Auto Summary from Pass Logs'),
            ('manual_batch', 'Manual Batch Report'),
        ],
        string='Work Report Mode',
        compute='_compute_report_mode',
        store=True,
        precompute=True,
        readonly=False,
        required=True,
    )
    gate_policy = fields.Selection(
        [
            ('quota_check', 'Quota Waterline Check'),
            ('no_block', 'No Block (Verify on MO Close)'),
        ],
        string='Batch Gate Policy',
        default='quota_check',
        required=True,
        help='Applies when track_mode is batch_report between SN pass nodes.',
    )
    workcenter_ids = fields.Many2many(
        'mrp.workcenter',
        'mes_route_node_workcenter_rel',
        'node_id',
        'workcenter_id',
        string='Kingdee Work Centers',
        help='Internal Kingdee mirror only: written by the account sync as '
             'bookkeeping of the account-side planning. Hidden from views and '
             'never read — pushes take the account\'s own planning or the '
             'Kingdee work center number of the operation template, business '
             'resolves from the operation template configured on each work '
             'center.',
    )
    is_panel_split = fields.Boolean(
        string='Panel Split Station',
        help='If checked, passing a panel at this node splits it so child PCBAs continue individually.',
    )
    min_stay_minutes = fields.Integer(
        string='Minimum Stay (Minutes)',
        default=0,
        help='Minimum dwell time required (e.g. aging chamber check-in to check-out).',
    )
    max_rework_count = fields.Integer(
        string='Max Rework Count',
        default=3,
        help='Maximum repair/rework cycles allowed before mandatory scrap review.',
    )
    inline_retest_limit = fields.Integer(
        string='Inline Retest Limit',
        default=0,
        help='Maximum same-node re-tests allowed per unit (0 = disabled). Covers both a FAIL '
             're-scan after a misjudged FAIL and a PASS confirmation retest (whole-group retest '
             'until every unit passes). A FAIL beyond the limit blocks the unit as NG with a '
             'repair order; a PASS retest beyond the limit is rejected.',
    )
    piece_unit_price = fields.Float(
        string='Piece Unit Price',
        digits='Product Price',
        default=0.0,
        help='Piece-rate unit price paid per qualified piece completed at this node '
             '(brought into work report lines for piece-rate payroll).',
    )
    pos_x = fields.Float(string='Canvas X', default=0.0)
    pos_y = fields.Float(string='Canvas Y', default=0.0)
    source_node_id = fields.Many2one(
        'mes.route.node',
        string='Source Node',
        readonly=True,
        ondelete='set null',
        copy=False,
        help='Original node from which this node was cloned during versioning or MO override.',
    )
    is_locked = fields.Boolean(
        string='Locked',
        compute='_compute_is_locked',
        help='Locked when the standard route is active/referenced, or when this MO node already has shopfloor execution records.',
    )
    outgoing_edge_ids = fields.One2many('mes.route.edge', 'from_node_id', string='Outgoing Edges')
    incoming_edge_ids = fields.One2many('mes.route.edge', 'to_node_id', string='Incoming Edges')
    node_rate_ids = fields.One2many(
        'mes.node.rate',
        'node_id',
        string='Piece Rate Versions',
        readonly=True,
        help='History of the piece unit price of this node, one version per '
             'effective period.',
    )

    @api.depends(
        'route_id.product_ids.default_code',
        'route_id.product_ids.name',
        'route_id.product_ids.material_specification',
    )
    def _compute_material_info(self):
        for node in self:
            products = node.route_id.product_ids
            if len(products) == 1:
                product = products[0]
                node.material_code = product.default_code or ''
                node.material_name = product.name or ''
                node.material_specification = (
                    getattr(product, 'material_specification', '') or '')
            else:
                node.material_code = False
                node.material_name = False
                node.material_specification = False

    @api.model
    def _search_material_code(self, operator, value):
        return [('route_id.product_ids.default_code', operator, value)]

    @api.model
    def _search_material_name(self, operator, value):
        return [('route_id.product_ids.name', operator, value)]

    @api.model
    def _search_material_specification(self, operator, value):
        return [('route_id.product_ids.material_specification', operator, value)]

    @api.model
    def _get_executed_node_ids_by_mo(self, mo_ids):
        """Return {mo_id: set(node_id)} for nodes with any shopfloor execution/WIP records on those MOs."""
        result = {}
        if not mo_ids:
            return result

        def _collect(model_name, domain, node_field):
            groups = self.env[model_name].sudo()._read_group(domain, ['mo_id', node_field])
            for mo, node in groups:
                if mo and node:
                    result.setdefault(mo.id, set()).add(node.id)

        _collect('mes.pass.log', [('mo_id', 'in', mo_ids)], 'node_id')
        _collect('mes.work.report', [('mo_id', 'in', mo_ids), ('state', '!=', 'cancelled')], 'node_id')
        _collect('mes.test.record', [('mo_id', 'in', mo_ids)], 'node_id')
        _collect('mes.unit', [('mo_id', 'in', mo_ids), ('current_node_id', '!=', False)], 'current_node_id')
        _collect('mes.unit', [('mo_id', 'in', mo_ids), ('return_node_id', '!=', False)], 'return_node_id')
        _collect('mes.repair.order', [('mo_id', 'in', mo_ids), ('trigger_node_id', '!=', False)], 'trigger_node_id')
        _collect('mes.repair.order', [('mo_id', 'in', mo_ids), ('return_node_id', '!=', False)], 'return_node_id')
        return result

    @api.depends('route_id.is_structure_locked', 'route_id.is_mo_override', 'route_id.mo_id')
    def _compute_is_locked(self):
        mo_nodes = self.filtered(
            lambda n: n.route_id.is_mo_override and n.route_id.mo_id and not n.route_id.is_structure_locked
        )
        executed_by_mo = self._get_executed_node_ids_by_mo(mo_nodes.mapped('route_id.mo_id').ids) if mo_nodes else {}
        for node in self:
            route = node.route_id
            if not route:
                node.is_locked = False
            elif route.is_structure_locked:
                node.is_locked = True
            elif route.is_mo_override and route.mo_id:
                node.is_locked = node.id in executed_by_mo.get(route.mo_id.id, set())
            else:
                node.is_locked = False

    def _check_not_locked(self, action_label):
        locked_nodes = self.filtered('is_locked')
        if not locked_nodes:
            return
        node = locked_nodes[0]
        if node.route_id.is_mo_override:
            if node.route_id.is_structure_locked:
                raise UserError(_(
                    'Cannot %(action)s node %(node)s because Manufacturing Order %(mo)s is already closed/cancelled.',
                    action=action_label,
                    node=node.display_name,
                    mo=node.route_id.mo_id.name,
                ))
            raise UserError(_(
                'Cannot %(action)s node %(node)s because it already has pass logs, work reports, repair orders, '
                'or active units on Manufacturing Order %(mo)s.',
                action=action_label,
                node=node.display_name,
                mo=node.route_id.mo_id.name,
            ))
        raise UserError(_(
            'Cannot %(action)s node %(node)s because standard route %(route)s is locked. '
            'Please create a new version instead.',
            action=action_label,
            node=node.display_name,
            route=node.route_id.display_name,
        ))

    def _get_execution_locked(self):
        """Nodes locked purely by shopfloor execution on their MO (route structure still editable).

        Such nodes keep their operation identity and cannot be deleted, but all
        other configuration items (piece rate, gate policy, track mode, work
        centers, ...) stay editable.
        """
        return self.filtered(
            lambda n: n.is_locked and n.route_id.is_mo_override and not n.route_id.is_structure_locked
        )

    @api.model
    def _unique_node_code(self, code, used_codes):
        """Return a code that is not in ``used_codes``, suffixed like the designer does."""
        if not code or code not in used_codes:
            return code
        idx = 2
        while f'{code}-{idx}' in used_codes:
            idx += 1
        return f'{code}-{idx}'

    @api.model_create_multi
    def create(self, vals_list):
        self._prepare_template_identity(vals_list)
        if not (self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')):
            route_ids = {vals['route_id'] for vals in vals_list if vals.get('route_id')}
            locked_routes = self.env['mes.route'].browse(list(route_ids)).filtered('is_structure_locked')
            if locked_routes:
                route = locked_routes[0]
                raise UserError(_(
                    'Cannot add process nodes to locked route %s. Create a new version or customize an MO route instead.',
                    route.display_name,
                ))
        route_ids = {
            vals['route_id'] for vals in vals_list
            if vals.get('route_id') and vals.get('code')
        }
        if route_ids:
            used_by_route = {
                route_id: set(
                    self.sudo().search([('route_id', '=', route_id)]).mapped('code')
                )
                for route_id in route_ids
            }
            for index, vals in enumerate(vals_list):
                route_id = vals.get('route_id')
                code = vals.get('code')
                if not route_id or not code:
                    continue
                used = used_by_route.setdefault(route_id, set())
                unique_code = self._unique_node_code(code, used)
                if unique_code != code:
                    vals_list[index] = dict(vals, code=unique_code)
                used.add(unique_code)
        nodes = super().create(vals_list)
        nodes._init_rate_versions()
        nodes.mapped('route_id')._sync_mo_wip_routing()
        return nodes

    def write(self, vals):
        skip_lock = self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')
        if not skip_lock and not (set(vals.keys()) <= _POSITION_ONLY_FIELDS):
            locked_nodes = self.filtered('is_locked')
            if locked_nodes:
                exec_locked = locked_nodes._get_execution_locked()
                hard_locked = locked_nodes - exec_locked
                if hard_locked:
                    hard_locked._check_not_locked(_('modify'))
                if exec_locked:
                    identity_changed = exec_locked.filtered(
                        lambda n: any(n[f] != vals[f] for f in _NODE_IDENTITY_FIELDS if f in vals)
                    )
                    if identity_changed:
                        node = identity_changed[0]
                        raise UserError(_(
                            'Cannot change the operation of node %(node)s because it already has pass logs, work '
                            'reports, repair orders, or active units on Manufacturing Order %(mo)s. The node cannot '
                            'be deleted and its operation cannot be changed, but other configuration items '
                            '(piece rate, track mode, gate policy, work centers, ...) remain editable.',
                            node=node.display_name,
                            mo=node.route_id.mo_id.name,
                        ))
        if vals.get('code') and len(self) == 1:
            route_id = vals.get('route_id') or (self.route_id.id if self.route_id else False)
            if route_id:
                used_codes = set(self.sudo().search([
                    ('route_id', '=', route_id),
                    ('id', '!=', self.id),
                ]).mapped('code'))
                unique_code = self._unique_node_code(vals['code'], used_codes)
                if unique_code != vals['code']:
                    vals = dict(vals, code=unique_code)
        res = super().write(vals)
        if 'piece_unit_price' in vals:
            self._sync_rate_version()
        if set(vals.keys()) & _NODE_ROUTING_FIELDS:
            self.mapped('route_id')._sync_mo_wip_routing()
        return res

    def _init_rate_versions(self):
        """Seed the piece-rate history of a new node with its current price."""
        Rate = self.env['mes.node.rate'].sudo()
        for node in self:
            if not node.piece_unit_price:
                continue
            if Rate.search_count([('node_id', '=', node.id)]):
                continue
            Rate._ensure_version(node, node.piece_unit_price)

    def _sync_rate_version(self):
        """Record a price written on the node as a new rate version.

        The route designer, the account import and the inline list all write
        ``piece_unit_price``: every change opens (or reuses) the version of the
        day, so the history follows the price without a second entry point.
        """
        if self.env.context.get('mes_skip_rate_version'):
            return
        Rate = self.env['mes.node.rate'].sudo()
        for node in self:
            Rate._ensure_version(node, node.piece_unit_price or 0.0)

    def unlink(self):
        if not (self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')):
            self._check_not_locked(_('delete'))
        routes = self.mapped('route_id')
        res = super().unlink()
        routes._sync_mo_wip_routing()
        return res

    def _business_workcenter_ids(self):
        """Work centers allowed to run this node's operation: the operation
        template's station list — the same relation the work center form
        edits (``operation_template_ids``). The node-level ``workcenter_ids``
        is Kingdee accounting data only and never feeds business logic."""
        self.ensure_one()
        if self.template_id:
            return self.template_id.workcenter_ids
        return self.env['mrp.workcenter']

    @api.onchange('template_id')
    def _onchange_template_id(self):
        if not self.template_id:
            return
        tpl = self.template_id
        route = self.route_id
        if not route or not isinstance(route.id, int):
            route = self._origin.route_id if self._origin else self.env['mes.route']
        self.code = tpl._prepare_route_node_code(route, exclude_node=self) if route else tpl.code
        self.name = tpl.name
        self.node_type = tpl.node_type
        self.track_mode = tpl.track_mode
        self.gate_policy = tpl.gate_policy
        self.is_panel_split = tpl.is_panel_split
        self.min_stay_minutes = tpl.min_stay_minutes
        self.max_rework_count = tpl.max_rework_count

    @api.depends('route_id.default_track_mode')
    def _compute_track_mode(self):
        for node in self:
            if not node.track_mode:
                node.track_mode = node.route_id.default_track_mode or 'sn_pass'

    @api.depends('track_mode')
    def _compute_report_mode(self):
        for node in self:
            node.report_mode = 'manual_batch' if node.track_mode == 'batch_report' else 'auto_from_pass'

    def _resolve_next_sn_nodes(self, condition='pass', unit=None):
        """Evaluate outgoing edges from this node and penetrate any intermediate batch_report nodes."""
        self.ensure_one()
        edges = self.outgoing_edge_ids.sorted(lambda e: (e.priority, e.id))
        matched_targets = self.env['mes.route.node']

        if condition == 'pass':
            sample_edges = edges.filtered(lambda e: e.condition_type == 'sample')
            for edge in sample_edges:
                if edge._should_trigger_sample(unit):
                    matched_targets |= edge.to_node_id
                    break
            if not matched_targets:
                pass_edges = edges.filtered(lambda e: e.condition_type == 'pass')
                matched_targets |= pass_edges.mapped('to_node_id')
        elif condition == 'fail':
            if unit and self.max_rework_count and unit.repair_count >= self.max_rework_count:
                limit_edges = edges.filtered(lambda e: e.condition_type == 'rework_limit')
                if limit_edges:
                    matched_targets |= limit_edges.mapped('to_node_id')
            if not matched_targets:
                fail_edges = edges.filtered(lambda e: e.condition_type == 'fail')
                matched_targets |= fail_edges.mapped('to_node_id')
        elif condition == 'rework_limit':
            limit_edges = edges.filtered(lambda e: e.condition_type == 'rework_limit')
            matched_targets |= limit_edges.mapped('to_node_id')

        # Penetrate batch_report nodes along pass edges to find downstream sn_pass nodes
        resolved = self.env['mes.route.node']
        visited = set()
        queue = deque(matched_targets)
        while queue:
            target = queue.popleft()
            if target.id in visited:
                continue
            visited.add(target.id)
            if target.track_mode == 'batch_report':
                next_edges = target.outgoing_edge_ids.filtered(
                    lambda e: e.condition_type == 'pass'
                ).sorted(lambda e: (e.priority, e.id))
                for edge in next_edges:
                    queue.append(edge.to_node_id)
            else:
                resolved |= target
        return resolved

    def _get_upstream_batch_gate_nodes(self):
        """Find upstream batch_report nodes with quota_check policy directly preceding this sn_pass / lot_pass node."""
        self.ensure_one()
        gates = self.env['mes.route.node']
        visited = set()
        queue = deque(
            self.incoming_edge_ids.filtered(lambda e: e.condition_type == 'pass').mapped('from_node_id')
        )
        while queue:
            src = queue.popleft()
            if src.id in visited:
                continue
            visited.add(src.id)
            if src.track_mode == 'batch_report':
                if src.gate_policy == 'quota_check':
                    gates |= src
                for edge in src.incoming_edge_ids.filtered(lambda e: e.condition_type == 'pass'):
                    queue.append(edge.from_node_id)
        return gates

    def _get_confirmed_good_qty(self, mo):
        """Total confirmed good quantity (normal + rework) reported on this node for an MO."""
        self.ensure_one()
        reports = self.env['mes.work.report'].search([
            ('mo_id', '=', mo.id),
            ('node_id', '=', self.id),
            ('state', '=', 'confirmed'),
        ])
        return sum(reports.mapped('qty_good'))

    def _check_upstream_batch_gates(self, mo, incoming_qty=1, unit=False, is_rework=False):
        """Enforce quota_check waterline on upstream batch_report nodes before allowing SN or Lot pass here."""
        self.ensure_one()
        if not mo or self.track_mode not in ('sn_pass', 'lot_pass'):
            return
        gate_nodes = self._get_upstream_batch_gate_nodes()
        if not gate_nodes:
            return
        # Deduplicate passed good qty per non-panel unit on this MO and node so rework
        # re-passes of an already-passed unit neither trigger false blocks nor inflate
        # already_passed for subsequent units.
        passed_logs = self.env['mes.pass.log'].search([
            ('mo_id', '=', mo.id),
            ('node_id', '=', self.id),
            ('result', '=', 'pass'),
            ('unit_id.unit_type', '!=', 'panel'),
        ])
        passed_by_unit = {}
        for log in passed_logs:
            log_qty = log.qty_good if log.qty_good > 0 else 1.0
            uid = log.unit_id.id
            if log_qty > passed_by_unit.get(uid, 0.0):
                passed_by_unit[uid] = log_qty
        already_passed = sum(passed_by_unit.values())
        effective_incoming = incoming_qty
        if unit:
            unit_prev = passed_by_unit.get(unit.id, 0.0)
            if unit_prev > 0:
                effective_incoming = max(0.0, incoming_qty - unit_prev)
        elif is_rework:
            return
        if effective_incoming <= 0:
            return
        needed_qty = already_passed + effective_incoming
        for gate in gate_nodes:
            reported_good = gate._get_confirmed_good_qty(mo)
            if reported_good < needed_qty:
                raise UserError(_(
                    'Waterline gate blocked at %(node)s: upstream batch node %(gate)s has only '
                    '%(reported)s confirmed good qty, but %(needed)s units would pass %(node)s.',
                    node=self.name,
                    gate=gate.name,
                    reported=reported_good,
                    needed=needed_qty,
                ))

    def action_open_route(self):
        """Open the route the node belongs to, for the route detail list."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'mes.route',
            'res_id': self.route_id.id,
            'view_mode': 'form',
        }

    def action_duplicate_route(self):
        """Duplicate the route this node belongs to, for the route detail list."""
        self.ensure_one()
        return self.route_id.action_duplicate_route()


class MesRouteEdge(models.Model):
    _name = 'mes.route.edge'
    _description = 'MES Route Directed Edge'
    _order = 'priority, id'

    route_id = fields.Many2one(
        'mes.route',
        string='Route',
        required=True,
        ondelete='cascade',
        index=True,
    )
    from_node_id = fields.Many2one(
        'mes.route.node',
        string='From Node',
        required=True,
        ondelete='cascade',
        domain="[('route_id', '=', route_id)]",
    )
    to_node_id = fields.Many2one(
        'mes.route.node',
        string='To Node',
        required=True,
        ondelete='cascade',
        domain="[('route_id', '=', route_id)]",
    )
    condition_type = fields.Selection(
        [
            ('pass', 'PASS'),
            ('fail', 'NG / FAIL'),
            ('sample', 'Sampling'),
            ('rework_limit', 'Rework Limit Exceeded'),
        ],
        string='Condition',
        default='pass',
        required=True,
    )
    sample_rate = fields.Integer(
        string='Sample Interval (1 in N)',
        default=0,
        help='For Sampling edges: route 1 out of every N passed units to this branch.',
    )
    is_dynamic_return = fields.Boolean(
        string='Dynamic Return to Trigger Node',
        help='When leaving a repair node, dynamically return to the test node that triggered NG.',
    )
    priority = fields.Integer(string='Priority', default=10, required=True)
    is_locked = fields.Boolean(
        string='Locked',
        compute='_compute_is_locked',
        help='Locked when the standard route is locked, or on an MO override route when the target node already has execution history.',
    )

    @api.depends('route_id.is_structure_locked', 'route_id.is_mo_override', 'to_node_id.is_locked')
    def _compute_is_locked(self):
        for edge in self:
            route = edge.route_id
            if not route:
                edge.is_locked = False
            elif route.is_structure_locked:
                edge.is_locked = True
            elif route.is_mo_override:
                edge.is_locked = bool(edge.to_node_id.is_locked)
            else:
                edge.is_locked = False

    def _check_not_locked(self, action_label):
        locked_edges = self.filtered('is_locked')
        if not locked_edges:
            return
        edge = locked_edges[0]
        if edge.route_id.is_mo_override:
            if edge.route_id.is_structure_locked:
                raise UserError(_(
                    'Cannot %(action)s edge because Manufacturing Order %(mo)s is already closed/cancelled.',
                    action=action_label,
                    mo=edge.route_id.mo_id.name,
                ))
            raise UserError(_(
                'Cannot %(action)s edge into node %(node)s because %(node)s already has execution records on MO %(mo)s.',
                action=action_label,
                node=edge.to_node_id.display_name,
                mo=edge.route_id.mo_id.name,
            ))
        raise UserError(_(
            'Cannot %(action)s edge because standard route %(route)s is locked. Please create a new version instead.',
            action=action_label,
            route=edge.route_id.display_name,
        ))

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')):
            route_ids = {vals['route_id'] for vals in vals_list if vals.get('route_id')}
            routes_by_id = {r.id: r for r in self.env['mes.route'].browse(list(route_ids))}
            to_node_ids = {vals['to_node_id'] for vals in vals_list if vals.get('to_node_id')}
            nodes_by_id = {n.id: n for n in self.env['mes.route.node'].browse(list(to_node_ids))}
            for vals in vals_list:
                route = routes_by_id.get(vals.get('route_id'))
                if route and route.is_structure_locked:
                    raise UserError(_(
                        'Cannot add edges to locked route %s. Create a new version or customize an MO route instead.',
                        route.display_name,
                    ))
                if route and route.is_mo_override and vals.get('condition_type', 'pass') == 'pass':
                    to_node = nodes_by_id.get(vals.get('to_node_id'))
                    if to_node and to_node.is_locked:
                        raise UserError(_(
                            'Cannot add a PASS edge targeting already-executed node %(node)s on MO %(mo)s.',
                            node=to_node.display_name,
                            mo=route.mo_id.name,
                        ))
        edges = super().create(vals_list)
        edges.mapped('route_id')._sync_mo_wip_routing()
        return edges

    def write(self, vals):
        if not (self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')):
            self._check_not_locked(_('modify'))
            if 'to_node_id' in vals and vals['to_node_id']:
                new_to_node = self.env['mes.route.node'].browse(vals['to_node_id'])
                for edge in self:
                    cond = vals.get('condition_type', edge.condition_type)
                    if edge.route_id.is_mo_override and cond == 'pass' and new_to_node.is_locked:
                        raise UserError(_(
                            'Cannot redirect a PASS edge to already-executed node %(node)s on MO %(mo)s.',
                            node=new_to_node.display_name,
                            mo=edge.route_id.mo_id.name,
                        ))
        res = super().write(vals)
        self.mapped('route_id')._sync_mo_wip_routing()
        return res

    def unlink(self):
        if not (self.env.context.get('mes_skip_route_lock') or self.env.context.get('install_mode')):
            self._check_not_locked(_('delete'))
        routes = self.mapped('route_id')
        res = super().unlink()
        routes._sync_mo_wip_routing()
        return res

    @api.constrains('from_node_id', 'to_node_id', 'route_id')
    def _check_nodes_same_route(self):
        for edge in self:
            if edge.from_node_id.route_id != edge.route_id or edge.to_node_id.route_id != edge.route_id:
                raise ValidationError(_('Edge endpoints must belong to the same MES route.'))
            if edge.from_node_id == edge.to_node_id:
                raise ValidationError(_('Edge cannot connect a node to itself.'))

    def _should_trigger_sample(self, unit):
        self.ensure_one()
        if self.condition_type != 'sample' or self.sample_rate <= 0 or not unit:
            return False
        passed_count = self.env['mes.pass.log'].search_count([
            ('mo_id', '=', unit.mo_id.id),
            ('node_id', '=', self.from_node_id.id),
            ('result', '=', 'pass'),
            ('unit_id.unit_type', '!=', 'panel'),
        ])
        return passed_count > 0 and (passed_count % self.sample_rate == 0)
