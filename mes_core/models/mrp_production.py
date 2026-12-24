# Part of Odoo. See LICENSE file for full copyright and licensing details.

import math
from collections import Counter

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    # Planned start is a planner decision: no automatic "now" default when a
    # new order is opened, and drafts created by procurement/planning may stay
    # blank until the planner fills it. The form view keeps it required.
    date_start = fields.Datetime(default=None, required=False)

    mes_order_type = fields.Selection(
        selection=[
            ('production', 'Production Order'),
            ('stock', 'Stock Production Order'),
            ('rework', 'Rework Order'),
        ],
        string='Production Order Type',
        default='production',
        required=True,
        index=True,
        help='Classifies the Manufacturing Order as a normal production order, a make-to-stock '
             'replenishment order or a rework order.',
    )

    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )

    mes_confirmed_by_id = fields.Many2one(
        'res.users',
        string='Confirmed By',
        copy=False,
        readonly=True,
        help='User who confirmed the manufacturing order.',
    )

    mes_applicable_route_ids = fields.Many2many(
        'mes.route',
        compute='_compute_mes_applicable_route_ids',
        string='Applicable MES Routes',
    )
    mes_route_id = fields.Many2one(
        'mes.route',
        string='MES Route',
        domain="[('id', 'in', mes_applicable_route_ids)]",
        check_company=True,
        help='DAG manufacturing route driving shopfloor execution for this MO.',
    )
    mes_route_is_override = fields.Boolean(
        related='mes_route_id.is_mo_override',
        string='Using MO Override Route',
        readonly=True,
    )
    mes_removed_bom_line_ids = fields.Many2many(
        'mrp.bom.line',
        'mes_mrp_production_removed_bom_line_rel',
        'production_id',
        'bom_line_id',
        string='Removed BOM Components',
        copy=False,
        help='Components the planner deleted from this draft order. The component '
             'list recompute skips them until the bill of materials changes.',
    )
    mes_unit_ids = fields.One2many(
        'mes.unit',
        'mo_id',
        string='MES Units',
    )
    mes_unit_count = fields.Integer(
        string='MES Unit Count',
        compute='_compute_mes_counts',
    )
    mes_done_unit_count = fields.Integer(
        string='MES Done Units',
        compute='_compute_mes_counts',
    )
    mes_scrapped_unit_count = fields.Integer(
        string='MES Scrapped Units',
        compute='_compute_mes_counts',
    )
    mes_output_qty = fields.Float(
        string='MES Output Quantity',
        compute='_compute_mes_counts',
        digits='Product Unit',
        help='Finished output of the order: quantities of done MES units (passed '
             'output; scrapped, in-flight and panel units excluded) plus the '
             'throughput of the batch-report chain (smallest confirmed good qty '
             'along each reported chain, terminal nodes included). Reports on '
             'sn_pass / lot_pass nodes are pass-log aggregates and are already '
             'covered by the done units, so they never enter the chain part.',
    )
    mes_planned_date_finished = fields.Datetime(
        string='Planned Finish',
        copy=False,
        tracking=True,
        help='Manually maintained planned finish datetime. Native date_finished only shifts '
             'date_start by the BOM manufacturing lead time (quantity-blind) and becomes the '
             'actual finish once the MO is done, so it cannot serve as the planned finish.',
    )
    mes_issued_sets_qty = fields.Float(
        string='Issued Material Sets',
        compute='_compute_mes_issued_sets_qty',
        digits='Product Unit',
        help='Product sets the raw materials actually issued to the shop floor can '
             'build: per component, the quantity already positioned for it (done '
             'supply picking moves plus the share locked from the lineside '
             "location's own stock under an mts_else_mto split rule) divided by "
             'the per-unit demand; the smallest component wins. Stays 0 until the '
             'warehouse validates a component picking or the component is '
             'reserved from lineside stock (two/three-step manufacturing). '
             'Pure quantity ratio, no unit conversion.',
    )
    mes_has_pending_supply_pickings = fields.Boolean(
        string='Has Pending Supply Pickings',
        compute='_compute_mes_has_pending_supply_pickings',
        help='True when at least one unfinished Pick Components transfer is '
             'attached to this order (two/three-step manufacturing). Drives '
             'the visibility of the Sync Pick Components button.',
    )
    mes_pick_components_deferred = fields.Boolean(
        string='Pick Components Deferred',
        copy=True,
        help='Set at confirmation: the component supply (Pick Components) '
             'transfer is not created automatically. It is created on demand '
             'with the Pick Components button, which runs the native '
             'component procurement for the currently uncovered demand.',
    )
    mes_sn_mode = fields.Selection(
        selection=[
            ('dynamic', 'Dynamic Claim / Auto Bind'),
            ('pre_assigned', 'Pre-Assigned SNs'),
        ],
        string='MES SN Mode',
        default='dynamic',
        required=True,
        index=True,
        copy=False,
        help='How this order accepts serial numbers at its first station.\n'
             '"Pre-Assigned SNs" (set automatically when MES units are generated or '
             'SNs reserved for the order, e.g. laser printing) strictly rejects any '
             'scan whose SN is not already one of the order\'s units.\n'
             '"Dynamic Claim / Auto Bind" lets an unknown SN register itself on the '
             'order and lets a done unit from a previous (SMT) order be claimed '
             'under the same SN (one code through both orders).',
    )
    mes_source_mo_ids = fields.Many2many(
        'mrp.production',
        'mrp_production_mes_source_rel',
        'mo_id',
        'source_mo_id',
        string='Source Manufacturing Orders',
        check_company=True,
        help='Optional restriction of the upstream (SMT) orders whose done units '
             'may be claimed by this order at its first station. Several DIP '
             'orders may share the same SMT source (1 SMT -> N DIP); the final '
             'ownership is decided by which order claims the board first. Leave '
             'empty to accept any done source order.',
    )
    mes_check_issued_lot = fields.Boolean(
        string='Check Issued Lot on Claim',
        default=False,
        help='When claiming a done unit from a source order, verify that its ERP '
             'lot is among the lots issued to this order (multi-lot issuance '
             'supported) and that the number of units already claimed from that '
             'lot stays within the issued quantity (prevents cross-lot mixing '
             'and single-lot over-claiming).',
    )

    @api.depends('product_id', 'company_id')
    def _compute_mes_applicable_route_ids(self):
        route_model = self.env['mes.route']
        for mo in self:
            base_domain = [
                ('state', '=', 'active'),
                ('is_mo_override', '=', False),
            ]
            if mo.company_id:
                base_domain.append(('company_id', 'in', [mo.company_id.id, False]))
            generic_routes = route_model.search(base_domain)
            if mo.product_id:
                # Product-matched routes stay selectable alongside generic ones;
                # they are ranked first in the dropdown (see mes.route name_search).
                product_routes = generic_routes.filtered(
                    lambda r: mo.product_id in r.product_ids
                )
                mo.mes_applicable_route_ids = product_routes + (generic_routes - product_routes)
            else:
                mo.mes_applicable_route_ids = generic_routes

    @api.model
    def _get_default_mes_route(self, product, company=None):
        """Resolve default active standard MES route for a product."""
        if not product:
            return self.env['mes.route']
        comp = company or self.env.company
        default_route = product.mes_default_route_id
        if (
            default_route
            and default_route.state == 'active'
            and not default_route.is_mo_override
            and (not default_route.company_id or default_route.company_id == comp)
        ):
            return default_route
        domain = [
            ('state', '=', 'active'),
            ('is_mo_override', '=', False),
            ('product_ids', 'in', [product.id]),
        ]
        if comp:
            domain.append(('company_id', 'in', [comp.id, False]))
        applicable = self.env['mes.route'].search(domain, limit=2)
        if len(applicable) == 1:
            return applicable
        return self.env['mes.route']

    @api.onchange('product_id')
    def _onchange_product_id_mes_route(self):
        for mo in self:
            if not mo.product_id:
                continue
            default_route = mo._get_default_mes_route(mo.product_id, mo.company_id)
            if default_route:
                mo.mes_route_id = default_route
            elif mo.mes_route_id and mo.mes_route_id not in mo.mes_applicable_route_ids:
                mo.mes_route_id = False

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('picking_type_id') and vals.get('bom_id'):
                # An order works on the workshop of its bill of materials. Odoo
                # would otherwise fill the company default operation type before
                # the precompute runs, and the bill's type would never apply.
                bom_picking_type = self.env['mrp.bom'].sudo().browse(
                    vals['bom_id']).picking_type_id
                if bom_picking_type:
                    vals['picking_type_id'] = bom_picking_type.id
            if not vals.get('mes_route_id') and vals.get('product_id'):
                product = self.env['product.product'].browse(vals['product_id'])
                company = (
                    self.env['res.company'].browse(vals['company_id'])
                    if vals.get('company_id') else self.env.company
                )
                default_route = self._get_default_mes_route(product, company)
                if default_route:
                    vals['mes_route_id'] = default_route.id
        return super().create(vals_list)

    def _get_move_raw_values(self, product, product_uom_qty, product_uom,
                             operation_id=False, bom_line=False):
        """Keep component moves creatable while the planned start is blank.

        Native raw moves copy the MO planned start as their scheduled date,
        but ``stock.move.date`` is required and defaults to now. When the
        planner has not filled the planned start yet, let the move keep its
        own default; saving date_start later updates the raw moves through
        the native write propagation.
        """
        vals = super()._get_move_raw_values(
            product, product_uom_qty, product_uom,
            operation_id=operation_id, bom_line=bom_line)
        if not self.date_start:
            vals.pop('date', None)
            vals.pop('date_deadline', None)
        return vals

    def _mes_check_planned_start(self):
        """Block confirmation/planning until every order has a planned start."""
        missing = self.filtered(lambda mo: not mo.date_start)
        if missing:
            raise UserError(_(
                'Please fill in the Planned Start before confirming or planning manufacturing order(s): %s.',
                ', '.join(missing.mapped('display_name')),
            ))

    @api.depends(
        'product_qty',
        'move_raw_ids.product_uom_qty',
        'move_raw_ids.quantity',
        'move_raw_ids.mes_lineside_qty',
        'move_raw_ids.move_orig_ids.state',
        'move_raw_ids.move_orig_ids.quantity',
    )
    def _compute_mes_issued_sets_qty(self):
        """Sets of finished products the issued components can build (short-board).

        Per component (demand and supply aggregated over all its moves, so a
        component carried by several moves is counted once): the quantity
        positioned for the shop floor divided by the per-unit demand gives the
        sets that component supports; the smallest value over all components
        wins. Positioned quantity = done supply picking moves (``move_orig_ids``
        in standard two/three-step, resolved through the production group when
        the split rule ``mts_else_mto`` leaves them unlinked) plus the lineside
        share locked from the location's own stock (``mes_lineside_qty``). A
        component with neither counts as 0 issued.
        Pure quantity ratio: demand and supply moves are assumed to share the
        product's unit (the account works in pieces), no UoM conversion.

        Batch implementation: the upstream supply moves of *all* raw moves of
        *all* orders in ``self`` are resolved with one
        ``stock.move._mes_warehouse_supply_map()`` call (one group-level
        search instead of one search per component line), then aggregated in
        memory per (order, product). This keeps MO list views fast even with
        thousands of component lines in the page.
        """
        all_moves = self.move_raw_ids
        supply_map = all_moves._mes_warehouse_supply_map()
        mo_of_move = {move.id: move.raw_material_production_id.id for move in all_moves}
        # done supply moves, deduplicated per (mo, supply) exactly like the
        # per-MO recordset union of the previous implementation did
        pairs = {(mo_of_move[move.id], supply.id)
                 for move in all_moves for supply in supply_map[move.id]}
        done_qty_by_supply = {}
        if pairs:
            for d in self.env['stock.move'].browse(
                    {sid for _, sid in pairs}).read(
                    ['state', 'quantity', 'product_id'], load=False):
                done_qty_by_supply[d['id']] = d
        done_by_mo_product = {}
        for mo_id, sid in pairs:
            d = done_qty_by_supply.get(sid)
            if not d or d['state'] != 'done':
                continue
            key = (mo_id, d['product_id'])
            done_by_mo_product[key] = done_by_mo_product.get(key, 0.0) + (d['quantity'] or 0.0)
        for mo in self:
            demand_by_product = {}
            lineside_by_product = {}
            for move in mo.move_raw_ids:
                demand = move.product_uom_qty or 0.0
                if demand <= 0.0:
                    continue
                product_id = move.product_id.id
                demand_by_product[product_id] = demand_by_product.get(product_id, 0.0) + demand
                lineside_by_product[product_id] = (
                    lineside_by_product.get(product_id, 0.0) + move.mes_lineside_qty
                )
            sets = None
            for product_id, demand in demand_by_product.items():
                issued = lineside_by_product[product_id] + done_by_mo_product.get(
                    (mo.id, product_id), 0.0)
                # epsilon floors float noise (e.g. 499.9999999 -> 500), never a real set
                component_sets = math.floor(issued / demand * (mo.product_qty or 0.0) + 1e-6)
                sets = component_sets if sets is None else min(sets, component_sets)
            mo.mes_issued_sets_qty = sets if sets is not None else 0.0

    def _get_mes_issued_lot_qty_map(self, product):
        """Per-ERP-lot quantity of ``product`` issued to this order: ``{lot_id: qty}``.

        Multi-lot issuance is the norm for a DIP order consuming several SMT
        batches. For every raw-material move matching ``product`` the done move
        lines of its upstream supply moves (the two/three-step Pick Components
        picking) are summed per lot; a move without upstream supply falls back
        to its own move lines (one-step manufacturing). Mirrors the supply
        resolution of ``_compute_mes_issued_sets_qty``.
        """
        self.ensure_one()
        lot_qty = {}
        for move in self.move_raw_ids.filtered(lambda m: m.product_id == product):
            supply_moves = move.move_orig_ids.filtered(lambda m: m.state == 'done')
            lines = supply_moves.mapped('move_line_ids') if supply_moves else move.move_line_ids
            for line in lines:
                if line.lot_id:
                    lot_qty[line.lot_id.id] = lot_qty.get(line.lot_id.id, 0.0) + (line.quantity or 0.0)
        return lot_qty

    def _compute_mes_counts(self):
        unit_model = self.env['mes.unit']
        counts = unit_model._read_group(
            [('mo_id', 'in', self.ids), ('unit_type', '!=', 'panel')],
            ['mo_id', 'state'],
            ['__count', 'qty:sum'],
        )
        totals = {}
        dones = {}
        scraps = {}
        outputs = {}
        for mo, state, count, qty_sum in counts:
            totals[mo.id] = totals.get(mo.id, 0) + count
            if state == 'done':
                dones[mo.id] = dones.get(mo.id, 0) + count
                outputs[mo.id] = outputs.get(mo.id, 0.0) + (qty_sum or 0.0)
            elif state == 'scrapped':
                scraps[mo.id] = scraps.get(mo.id, 0) + count
        for mo in self:
            mo.mes_unit_count = totals.get(mo.id, 0)
            mo.mes_done_unit_count = dones.get(mo.id, 0)
            mo.mes_scrapped_unit_count = scraps.get(mo.id, 0)
            mo.mes_output_qty = outputs.get(mo.id, 0.0) + mo._mes_get_batch_report_output_qty()

    def _mes_upstream_batch_nodes(self, node, terminal=True):
        """Batch nodes reported upstream of ``node`` on 'pass' edges.

        The walk starts at ``node`` and climbs 'pass' edges upstream; a
        node without confirmed reports does not cap the chain (its output
        is simply unknown yet) and stops the walk there. When ``terminal``
        is false the start node itself is excluded from the result.
        """
        # Build the full upstream adjacency: a node may merge several parents.
        upstream_map = {}
        for edge in node.route_id.edge_ids:
            if edge.condition_type == 'pass':
                upstream_map.setdefault(edge.to_node_id.id, []).append(
                    edge.from_node_id)
        reported_nodes = set()
        for report in self.env['mes.work.report'].search([
            ('mo_id', '=', self.id),
            ('node_id', 'in', node.route_id.node_ids.ids),
            ('state', '=', 'confirmed'),
        ]):
            reported_nodes.add(report.node_id.id)
        upstream = set()
        seen = {node.id}
        queue = [node]
        while queue:
            current = queue.pop()
            if current.id in reported_nodes:
                upstream.add(current.id)
                for parent in upstream_map.get(current.id, []):
                    if parent.id not in seen:
                        seen.add(parent.id)
                        queue.append(parent)
        result = node.browse(upstream)
        if not terminal:
            result = result - node
        return result

    def _mes_get_batch_report_output_qty(self):
        """Finished output reported through the batch-report chain of this MO.

        For each terminal ``batch_report`` node the chain throughput is the
        smallest confirmed ``qty_good`` along the reported chain (terminal
        included): an early operation reporting fewer units than a later one
        caps the finished output (good units that cannot have passed every
        reported operation). The largest terminal chain wins. Reports on
        sn_pass / lot_pass nodes are pass-log aggregates and are excluded:
        their output is already counted through the done MES units.
        """
        self.ensure_one()
        if not self.mes_route_id:
            return 0.0
        batch_nodes = self.mes_route_id.node_ids.filtered(
            lambda n: n.track_mode == 'batch_report')
        if not batch_nodes:
            return 0.0
        terminal_batch_nodes = batch_nodes.filtered(
            lambda n: n in self.mes_route_id._get_terminal_nodes())
        if not terminal_batch_nodes:
            return 0.0
        reports = self.env['mes.work.report'].search([
            ('mo_id', '=', self.id),
            ('node_id', 'in', batch_nodes.ids),
            ('state', '=', 'confirmed'),
        ])
        if not reports:
            return 0.0
        good_by_node = {}
        for report in reports:
            good_by_node[report.node_id.id] = (
                good_by_node.get(report.node_id.id, 0.0) + report.qty_good
            )
        # Cap the finished qty by every reported node of the chain and
        # by each terminal node (an unreported terminal blocks output).
        caps = []
        for node in terminal_batch_nodes:
            cap = good_by_node.get(node.id, 0.0)
            for up in self._mes_upstream_batch_nodes(node, terminal=False):
                cap = min(cap, good_by_node.get(up.id, 0.0))
            caps.append(cap)
        return max(caps) if caps else 0.0

    def _compute_move_raw_ids(self):
        """Rebuild the components without the BOM lines the planner deleted.

        ``mrp`` keeps a draft order's components as a stored computed field:
        every dependency change (quantity, bill of materials, source
        location...) re-explodes the bill and recreates each missing BOM
        line. A component deleted on a draft order therefore came back on
        the next write - typically the save triggered by clicking Confirm.
        Lines remembered in ``mes_removed_bom_line_ids`` are filtered out of
        the recompute so the deletion sticks until the bill changes.
        """
        return super(
            MrpProduction,
            self.with_context(mes_filter_removed_bom_lines=True),
        )._compute_move_raw_ids()

    def _get_moves_raw_values(self):
        """Component values of the bill, minus the lines deleted on this order."""
        values = super()._get_moves_raw_values()
        if not self.env.context.get('mes_filter_removed_bom_lines'):
            return values
        removed_bom_line_ids = set(self.mes_removed_bom_line_ids.ids)
        if not removed_bom_line_ids:
            return values
        return [
            values_ for values_ in values
            if values_['bom_line_id'] not in removed_bom_line_ids
        ]

    def _mes_track_removed_bom_lines(self, commands):
        """Remember the BOM lines deleted through a component write.

        The web client deletes a component row with a delete command on
        ``move_raw_ids``; the line has to be recorded before the moves are
        gone, otherwise the next recompute sees it as missing and recreates
        it. Writes issued by the component recompute itself are ignored
        (they carry ``mes_filter_removed_bom_lines``).
        """
        if self.env.context.get('mes_filter_removed_bom_lines'):
            return
        draft_mos = self.filtered(lambda mo: mo.state == 'draft')
        if not draft_mos:
            return
        deleted_move_ids = set()
        kept_move_ids = None
        for command in commands:
            if command[0] in (Command.DELETE, Command.UNLINK):
                # Unsaved inline rows delete with virtual ids ("virtual_42"):
                # no database record to look up, no BOM line to remember.
                if isinstance(command[1], int):
                    deleted_move_ids.add(command[1])
            elif command[0] == Command.SET:
                kept_move_ids = set(command[2] or ())
            elif command[0] == Command.CLEAR:
                kept_move_ids = set()
        if kept_move_ids is not None:
            deleted_move_ids.update(
                move.id for move in draft_mos.move_raw_ids
                if move.id not in kept_move_ids
            )
        if not deleted_move_ids:
            return
        deleted_moves = self.env['stock.move'].browse(
            list(deleted_move_ids)).exists()
        for production in draft_mos:
            bom_lines = deleted_moves.filtered(
                lambda move: move.raw_material_production_id == production
            ).bom_line_id
            if bom_lines:
                production.mes_removed_bom_line_ids = [
                    Command.link(bom_line.id) for bom_line in bom_lines
                ]

    def write(self, vals):
        if 'bom_id' in vals:
            # A new bill re-explodes the components from scratch.
            vals = dict(vals, mes_removed_bom_line_ids=[Command.clear()])
        elif 'move_raw_ids' in vals:
            self._mes_track_removed_bom_lines(vals['move_raw_ids'])
        if 'mes_route_id' in vals and not self.env.context.get('mes_allow_route_fork'):
            new_route_id = vals['mes_route_id']
            for mo in self:
                if mo.mes_route_id.id == new_route_id:
                    continue
                has_exec = bool(
                    self.env['mes.unit'].search_count([('mo_id', '=', mo.id)])
                    or self.env['mes.pass.log'].search_count([('mo_id', '=', mo.id)])
                    or self.env['mes.work.report'].search_count([('mo_id', '=', mo.id)])
                )
                if has_exec:
                    raise UserError(_(
                        'Manufacturing Order %s already has MES units or execution records. '
                        'Use "Customize MO Route" to safely adjust this order\'s route.',
                        mo.name,
                    ))
        return super().write(vals)

    @api.depends('state')
    def _compute_picking_ids(self):
        """Show only the transfers that actually carry this order's moves.

        The core gathers the pickings of the whole production group, so
        after a split every sibling shows the group's shared component
        transfer (and each other's) behind its smart button: an order that
        picked once displays its siblings' pickings as its own. Keep a
        picking only when one of its moves belongs to this order: its
        components (raw_material_production_id, or mes_supply_production_id
        on the unlinked mts_else_mto supply moves), its finished moves, or
        a push move fed by its finished moves (move_orig_ids).
        """
        super()._compute_picking_ids()
        if not self:
            return
        moves = self.env['stock.move'].search([
            '|', '|', '|',
            ('production_id', 'in', self.ids),
            ('raw_material_production_id', 'in', self.ids),
            ('mes_supply_production_id', 'in', self.ids),
            ('move_orig_ids.production_id', 'in', self.ids),
        ])
        picking_by_mo = {}
        for move in moves:
            mos = set()
            if move.production_id and move.production_id in self:
                mos.add(move.production_id.id)
            if move.raw_material_production_id and move.raw_material_production_id in self:
                mos.add(move.raw_material_production_id.id)
            if move.mes_supply_production_id and move.mes_supply_production_id in self:
                mos.add(move.mes_supply_production_id.id)
            for origin in move.move_orig_ids.production_id:
                if origin in self:
                    mos.add(origin.id)
            for mo_id in mos:
                picking_by_mo.setdefault(mo_id, self.env['stock.picking'])
                if move.picking_id:
                    picking_by_mo[mo_id] |= move.picking_id
        for order in self:
            order.picking_ids = picking_by_mo.get(order.id, self.env['stock.picking'])
            order.delivery_count = len(order.picking_ids)

    def action_confirm(self):
        """Confirm the order without creating the Pick Components transfer.

        Native confirmation runs the component procurement synchronously
        (the ``Pre-Production -> Production`` rule is ``mts_else_mto`` on
        two/three-step manufacturing), which creates the warehouse supply
        transfer right away. Instead, flag the order as deferred:
        ``stock.rule.run`` drops its component procurements (mes_core
        override) and the Pick Components button re-runs them on demand.
        """
        draft_orders = self.filtered(lambda mo: mo.state == 'draft')
        draft_orders._mes_check_planned_start()
        draft_orders.mes_pick_components_deferred = True
        result = super().action_confirm()
        confirmed = draft_orders.filtered(
            lambda mo: mo.state == 'confirmed' and not mo.mes_confirmed_by_id)
        if confirmed:
            confirmed.write({'mes_confirmed_by_id': self.env.user.id})
        return result

    def _plan_workorders(self, replan=False):
        """Plan workorders while keeping the manually entered planned start."""
        self.ensure_one()
        self._mes_check_planned_start()
        if not self.workorder_ids:
            self.is_planned = True
            return
        self._link_workorders_and_moves()
        final_workorders = self.workorder_ids.filtered(
            lambda wo: not wo.needed_by_workorder_ids)
        for workorder in final_workorders:
            workorder._plan_workorder(replan)
        workorders = self.workorder_ids.filtered(
            lambda w: w.state not in ['done', 'cancel'])
        if not workorders:
            return
        self.with_context(force_date=True).write({
            'date_finished': max(
                (workorder.leave_id.date_to for workorder in workorders
                 if workorder.leave_id),
                default=None),
        })

    def action_plan_with_components_availability(self):
        """Plan from component availability without touching planned start."""
        orders = self.filtered(lambda p: p.state in ('draft', 'confirmed'))
        orders._mes_check_planned_start()
        for production in orders:
            if production.state == 'draft':
                production.action_confirm()
        orders.filtered(lambda p: p.state == 'confirmed').button_plan()

    def action_cancel(self):
        """Cancel the order, then release its unused pre-assigned SN resources."""
        res = super().action_cancel()
        self._mes_cleanup_cancelled_units()
        return res

    def action_cleanup_mes_units(self):
        """Manually run the cancellation cleanup of MES units on cancelled orders.

        Same pipeline as the automatic ``action_cancel`` hook, exposed as a
        public entry point for orders cancelled before that hook existed (or
        for re-running after a partial cleanup).
        """
        self._mes_cleanup_cancelled_units()
        return True

    def _mes_cleanup_cancelled_units(self):
        """Delete this order's MES units that carry no execution trace.

        Pre-assigned SNs that never passed a station are pure plan data:
        left behind after cancellation they block re-generating the same SN
        range on a future order (per-order uniqueness conflicts) and surface
        as ghost in-flight records in global barcode lookups. Units that
        executed, were bound or synced stay for traceability. SN pool codes
        assigned to the order but never bound are released back to available.
        """
        for mo in self:
            if mo.state != 'cancel':
                continue
            units = self.env['mes.unit'].search([('mo_id', '=', mo.id)])
            deletable = kept = self.env['mes.unit']
            if units:
                deletable, kept = mo._mes_split_deletable_units(units)
            notes = []
            if deletable:
                removed_count = len(deletable)
                sn_list = sorted(deletable.mapped('sn'))
                sample = (
                    f'{sn_list[0]} … {sn_list[-1]}'
                    if len(sn_list) > 2 else ', '.join(sn_list)
                )
                deletable.unlink()
                notes.append(_(
                    'Removed %(count)s unused pre-assigned MES unit(s): %(sample)s.',
                    count=removed_count,
                    sample=sample,
                ))
            if kept:
                notes.append(_(
                    'Kept %(count)s MES unit(s) with execution history or bindings '
                    '(%(detail)s) for traceability.',
                    count=len(kept),
                    detail=self._mes_unit_state_summary(kept),
                ))
            if 'mes.sn.pool.line' in self.env:
                assigned = self.env['mes.sn.pool.line'].search([
                    ('mo_id', '=', mo.id),
                    ('state', '=', 'assigned'),
                ])
                if assigned:
                    assigned.write({
                        'state': 'available',
                        'assigned_by': False,
                        'assigned_at': False,
                        'mo_id': False,
                    })
                    notes.append(_(
                        'Released %(count)s SN pool code(s) assigned to this order back to available.',
                        count=len(assigned),
                    ))
            if mo.mes_sn_mode == 'pre_assigned' and not self.env['mes.unit'].search_count(
                    [('mo_id', '=', mo.id)]):
                mo.mes_sn_mode = 'dynamic'
                notes.append(_('SN mode reset to "Dynamic Claim / Auto Bind".'))
            if notes:
                mo.message_post(body='<br/>'.join(notes), subtype_xmlid='mail.mt_note')

    def _mes_split_deletable_units(self, units):
        """Split ``units`` into (deletable, kept) for cancellation cleanup.

        A unit is deletable when it never left the 'new' state and carries no
        execution trace (``mes.unit._mes_has_execution_trace``). Panel
        hierarchies stay consistent in both directions: a panel goes only when
        all of its boards go (``parent_id`` is ON DELETE RESTRICT, and a kept
        panel must not lose its boards), and a board goes only when its panel
        goes (a board removed from under a kept panel would corrupt its
        archive). The loop shrinks the candidate set until fixed point.
        """
        self.ensure_one()
        candidates = units.filtered(
            lambda u: u.state == 'new' and not u._mes_has_execution_trace()
        )
        while candidates:
            candidate_ids = set(candidates.ids)
            blocked = candidates.filtered(
                lambda u: (u.parent_id and u.parent_id.id not in candidate_ids)
                or any(child.id not in candidate_ids for child in u.child_ids)
            )
            if not blocked:
                break
            candidates -= blocked
        return candidates, units - candidates

    @staticmethod
    def _mes_unit_state_summary(units):
        counts = Counter(units.mapped('state'))
        return ', '.join(f'{state}={count}' for state, count in sorted(counts.items()))

    def unlink(self):
        """Let orders that only pre-generated units be deleted cleanly.

        ``mes.unit.mo_id`` is ON DELETE RESTRICT: without this hook, deleting a
        draft order that generated SNs dies on a raw foreign-key error. Unused
        units are removed first; anything with an execution trace keeps the
        restrict semantics but raises a readable error pointing at cancel.
        """
        for mo in self:
            units = self.env['mes.unit'].search([('mo_id', '=', mo.id)])
            if not units:
                continue
            deletable, kept = mo._mes_split_deletable_units(units)
            deletable.unlink()
            if kept:
                raise UserError(_(
                    'Manufacturing Order %(mo)s still has %(count)s MES unit(s) with '
                    'execution history or bindings (%(detail)s). Cancel the order '
                    'instead of deleting it: cancelled orders keep those units '
                    'for traceability.',
                    mo=mo.name,
                    count=len(kept),
                    detail=self._mes_unit_state_summary(kept),
                ))
        return super().unlink()

    def _remap_mo_records_to_cloned_nodes(self, new_route, node_map):
        """Migrate this MO's existing MES units, logs, reports, repairs, and tests to the cloned route nodes."""
        self.ensure_one()
        id_map = {old_id: new_node.id for old_id, new_node in node_map.items()}
        if not id_map:
            return

        units = self.env['mes.unit'].search([('mo_id', '=', self.id)])
        for unit in units:
            u_vals = {'route_id': new_route.id}
            if unit.current_node_id and unit.current_node_id.id in id_map:
                u_vals['current_node_id'] = id_map[unit.current_node_id.id]
            if unit.return_node_id and unit.return_node_id.id in id_map:
                u_vals['return_node_id'] = id_map[unit.return_node_id.id]
            if unit.allowed_next_node_ids:
                mapped_next = [id_map.get(n.id, n.id) for n in unit.allowed_next_node_ids]
                u_vals['allowed_next_node_ids'] = [fields.Command.set(mapped_next)]
            unit.write(u_vals)

        for model_name, field_names in (
            ('mes.pass.log', ('node_id',)),
            ('mes.work.report', ('node_id',)),
            ('mes.test.record', ('node_id',)),
            ('mes.repair.order', ('trigger_node_id', 'return_node_id')),
            ('qms.inspection', ('node_id',)),
            ('qms.andon', ('node_id',)),
            ('pmc.schedule.slot', ('node_id',)),
        ):
            if model_name not in self.env:
                continue
            model = self.env[model_name]
            if 'mo_id' not in model._fields:
                continue
            records = model.search([('mo_id', '=', self.id)])
            for rec in records:
                r_vals = {}
                for fname in field_names:
                    if fname in model._fields and rec[fname] and rec[fname].id in id_map:
                        r_vals[fname] = id_map[rec[fname].id]
                if r_vals:
                    rec.write(r_vals)

    def action_customize_mes_route(self):
        """Copy-on-Write: fork the standard MES route into an MO-specific override route and open DAG designer."""
        self.ensure_one()
        if not self.mes_route_id:
            raise UserError(_('Please assign an active MES Route first.'))
        if self.state in ('done', 'cancel'):
            raise UserError(_('Cannot customize the MES route of a completed or cancelled Manufacturing Order.'))

        if self.mes_route_id.is_mo_override and self.mes_route_id.mo_id == self:
            return self.mes_route_id.action_open_dag_designer()

        src_route = self.mes_route_id
        if src_route.is_mo_override:
            standard = self.product_id.mes_default_route_id
            if not (
                standard
                and not standard.is_mo_override
                and standard.state == 'active'
                and (not standard.company_id or standard.company_id == self.company_id)
            ):
                standard = src_route
                while standard.is_mo_override and standard.source_route_id:
                    standard = standard.source_route_id
            if not standard or standard.is_mo_override:
                raise UserError(_(
                    'Cannot derive an MO-specific route from another MO-specific override route.'))
            src_route = standard
        base_code = f'{src_route.code}-MO-{self.id}'
        code = base_code
        suffix = 2
        while self.env['mes.route'].sudo().search_count([
            ('code', '=', code),
            ('version', '=', src_route.version),
            ('company_id', '=', self.company_id.id),
        ]):
            code = f'{base_code}-{suffix}'
            suffix += 1

        new_route, node_map = src_route._clone_route_structure({
            'name': f'{src_route.name} [{self.name}]',
            'code': code,
            'version': src_route.version,
            'state': 'active',
            'company_id': self.company_id.id,
            'is_mo_override': True,
            'mo_id': self.id,
            'source_route_id': src_route.id,
            'date_start': src_route.date_start,
            'date_end': src_route.date_end,
        })
        self._remap_mo_records_to_cloned_nodes(new_route, node_map)
        self.with_context(mes_allow_route_fork=True).write({'mes_route_id': new_route.id})
        self.message_post(body=_(
            'Created MO-specific MES route override <b>%(new_route)s</b> from standard route <b>%(src_route)s</b>.',
            new_route=new_route.display_name,
            src_route=src_route.display_name,
        ))
        return new_route.action_open_dag_designer()

    def action_open_generate_mes_units_wizard(self):
        """Open wizard to generate MES units with custom quantity, spare SNs, or lot flow cards."""
        self.ensure_one()
        if not self.mes_route_id:
            raise UserError(_('Please assign an active MES Route before generating units.'))
        default_unit_type = 'lot' if self.mes_route_id.default_track_mode == 'lot_pass' else 'pcba'
        default_sn_mode = 'auto' if default_unit_type == 'lot' else 'range'
        remaining = max(self.product_qty - self.mes_unit_count, 0.0)
        default_qty = remaining if remaining > 0 else self.product_qty
        return {
            'type': 'ir.actions.act_window',
            'name': _('Generate MES Units'),
            'res_model': 'mes.generate.units.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_mo_id': self.id,
                'default_unit_type': default_unit_type,
                'default_sn_mode': default_sn_mode,
                'default_qty': default_qty or 1.0,
            },
        }

    def action_generate_mes_units(self, unit_type='pcba', prefix=None, qty=None, lot_size=None,
                                  sn_start=None, sn_end=None, sn_padding=5):
        """Generate MES units (PCBA, FG, or Lot / Flow Cards) for this manufacturing order.

        When ``sn_start``/``sn_end`` are given (accepted as strings so complete
        SNs like 126120000001 fit), serial numbers follow that explicit numeric
        range instead of continuing the auto sequence; the generated count
        (end - start + 1) is fully independent of the order quantity (e.g. a
        1-30000 range on a 20 pcs order is valid).

        With a prefix the SN is the prefix glued to the zero-padded number with
        no separator (``PREFIX00001``); with the prefix left empty the numbers
        ARE the complete SNs (``126120000001``..``126120000012``), rendered at
        the width of the start number (leading zeros kept).
        """
        self.ensure_one()
        if not self.mes_route_id:
            raise UserError(_('Please assign an active MES Route before generating units.'))
        start_nodes = self.mes_route_id._get_start_nodes()
        if not start_nodes:
            raise UserError(_('MES Route %s has no start node configured.', self.mes_route_id.display_name))
        # pre-generating units hands out concrete SNs of this order: from now on
        # only those SNs may pass it (a dynamic order must NOT flip merely because
        # a first dynamic scan created a unit, hence the explicit flag)
        self.mes_sn_mode = 'pre_assigned'

        if sn_start is not None or sn_end is not None:
            if sn_start is None or sn_end is None:
                raise UserError(_('Both start and end numbers are required for SN range generation.'))
            start_clean = str(sn_start).strip()
            end_clean = str(sn_end).strip()
            if not start_clean.isdigit() or not end_clean.isdigit():
                raise UserError(_('Start and end numbers must contain digits only.'))
            if len(start_clean) > 18 or len(end_clean) > 18:
                raise UserError(_('SN numbers cannot exceed 18 digits.'))
            sn_prefix = (prefix or '').strip()
            return self._generate_mes_units_by_range(
                unit_type=unit_type,
                sn_prefix=sn_prefix or False,
                sn_start=int(start_clean),
                sn_end=int(end_clean),
                sn_padding=len(start_clean) if not sn_prefix
                else (int(sn_padding) if sn_padding is not None else 5),
                start_nodes=start_nodes,
            )

        sn_prefix = (prefix or '').strip() or f"{self.name.replace('/', '-')}-{unit_type.upper()}"

        target_qty = float(qty if qty is not None else self.product_qty)
        if target_qty <= 0:
            raise UserError(_('Quantity to generate must be positive.'))

        existing_count = self.env['mes.unit'].search_count([
            ('mo_id', '=', self.id),
            ('unit_type', '=', unit_type),
        ])
        vals_list = []
        if unit_type == 'lot':
            batch_size = float(lot_size) if lot_size and float(lot_size) > 0 else target_qty
            remaining = target_qty
            idx = 1
            while remaining > 1e-9:
                card_qty = min(batch_size, remaining)
                seq_no = existing_count + idx
                vals_list.append({
                    'sn': f"{sn_prefix}{seq_no:05d}",
                    'unit_type': 'lot',
                    'qty': card_qty,
                    'initial_qty': card_qty,
                    'mo_id': self.id,
                    'product_id': self.product_id.id,
                    'route_id': self.mes_route_id.id,
                    'company_id': self.company_id.id,
                    'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
                })
                remaining -= card_qty
                idx += 1
        else:
            count = int(target_qty)
            if count <= 0:
                raise UserError(_('Quantity to generate must be at least 1 for serialized units.'))
            for idx in range(1, count + 1):
                seq_no = existing_count + idx
                vals_list.append({
                    'sn': f"{sn_prefix}{seq_no:05d}",
                    'unit_type': unit_type,
                    'qty': 1.0,
                    'initial_qty': 1.0,
                    'mo_id': self.id,
                    'product_id': self.product_id.id,
                    'route_id': self.mes_route_id.id,
                    'company_id': self.company_id.id,
                    'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
                })
        return self.env['mes.unit'].create(vals_list)

    def _generate_mes_units_by_range(self, unit_type, sn_prefix, sn_start, sn_end, sn_padding, start_nodes):
        """Generate single units whose SNs cover the explicit ``sn_start``..``sn_end``
        range (inclusive).

        With a prefix the SN is the prefix glued to the zero-padded number with no
        separator (``PREFIX00001``); without one the SN is the zero-padded number
        itself (``126120000001``, leading zeros kept at the caller's width).
        The count is intentionally independent of the MO quantity;
        large ranges (20k-30k+) are routed to a single-statement bulk insert."""
        self.ensure_one()
        if unit_type not in ('pcba', 'fg'):
            raise UserError(_(
                'SN number ranges are only supported for single-unit types '
                '(PCBA / Finished Goods), not Lot / Flow Cards.'
            ))
        # explicit SN range = pre-assigned SNs (same flip as the wizard path,
        # repeated here so direct callers of the range API stay consistent)
        self.mes_sn_mode = 'pre_assigned'
        if sn_start < 1:
            raise UserError(_('Start number must be at least 1.'))
        if sn_end < sn_start:
            raise UserError(_('End number cannot be lower than start number.'))
        if sn_prefix:
            if not 1 <= sn_padding <= 10:
                raise UserError(_('SN number padding must be between 1 and 10 digits.'))
            if sn_end > 10 ** sn_padding - 1:
                raise UserError(_(
                    'End number %(end)s does not fit in %(padding)s digit(s): '
                    'the largest representable number is %(max)s. '
                    'Increase the SN number padding.',
                    end=sn_end,
                    padding=sn_padding,
                    max=10 ** sn_padding - 1,
                ))

        conflicts = self.env['mes.unit']._find_sn_range_conflicts(sn_prefix, sn_start, sn_end)
        if conflicts:
            raise UserError(_(
                'The following SNs already exist: %s. '
                'Choose another range or prefix.',
                ', '.join(conflicts[:10]) + ('…' if len(conflicts) > 10 else ''),
            ))

        count = sn_end - sn_start + 1
        if count >= self.env['mes.unit'].BULK_CREATE_THRESHOLD:
            return self.env['mes.unit']._create_units_by_range(
                sn_prefix=sn_prefix,
                sn_start=sn_start,
                sn_end=sn_end,
                padding=sn_padding,
                unit_type=unit_type,
                mo=self,
                start_node_ids=start_nodes.ids,
            )

        prefix_str = sn_prefix or ''
        vals_list = [
            {
                'sn': f"{prefix_str}{num:0{sn_padding}d}",
                'unit_type': unit_type,
                'qty': 1.0,
                'initial_qty': 1.0,
                'mo_id': self.id,
                'product_id': self.product_id.id,
                'route_id': self.mes_route_id.id,
                'company_id': self.company_id.id,
                'allowed_next_node_ids': [fields.Command.set(start_nodes.ids)],
            }
            for num in range(sn_start, sn_end + 1)
        ]
        return self.env['mes.unit'].create(vals_list)

    def action_view_mes_units(self):
        """Smart button: open the paginated MES units list for this MO.

        Replaces the embedded one2many on the form so orders carrying tens of
        thousands of units stay responsive (the action list paginates).
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('MES Units'),
            'res_model': 'mes.unit',
            'view_mode': 'list,form',
            'domain': [('mo_id', '=', self.id)],
            'context': {
                'default_mo_id': self.id,
                'default_product_id': self.product_id.id,
                'default_route_id': self.mes_route_id.id,
                'default_company_id': self.company_id.id,
            },
        }

    def _check_mes_no_block_nodes_complete(self):
        """Validate that all no_block batch_report nodes have sufficient confirmed output before MO close."""
        self.ensure_one()
        if not self.mes_route_id:
            return
        no_block_nodes = self.mes_route_id.node_ids.filtered(
            lambda n: n.track_mode == 'batch_report' and n.gate_policy == 'no_block'
        )
        if not no_block_nodes:
            return
        done_qty = self.mes_output_qty
        if not done_qty:
            return
        for node in no_block_nodes:
            reported_good = node._get_confirmed_good_qty(self)
            if reported_good < done_qty:
                raise UserError(_(
                    'Batch report node %(node)s (no_block) only has %(reported)s confirmed good qty, '
                    'which is less than %(done)s completed units on MO %(mo)s.',
                    node=node.name,
                    reported=reported_good,
                    done=done_qty,
                    mo=self.name,
                ))

    def action_open_work_report(self):
        """Open the MES Shopfloor Work Report view pre-filled for this Manufacturing Order."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('mes_core.mes_work_report_action')
        ctx = dict(self.env.context, default_mo_id=self.id)
        if self.mes_route_id:
            batch_nodes = self.mes_route_id.node_ids.filtered(lambda n: n.track_mode == 'batch_report')
            if len(batch_nodes) == 1:
                ctx['default_node_id'] = batch_nodes.id
        action['domain'] = [('mo_id', '=', self.id)]
        action['context'] = ctx
        return action

    def _get_mes_pending_store_pickings(self):
        """Return pending downstream Store Finished Product pickings (3-step manufacturing)."""
        self.ensure_one()
        dest_pickings = self.move_finished_ids.mapped('move_dest_ids.picking_id').filtered(
            lambda p: p.state not in ('done', 'cancel')
        )
        return dest_pickings

    # ------------------------------------------------------------------
    # Pick Components on demand (deferred component supply)
    # ------------------------------------------------------------------

    def action_pick_components(self):
        """Create the Pick Components transfer of this order on demand.

        Counterpart of the deferred confirmation: runs the native component
        procurement (``stock.move._run_procurement`` from mrp) on every
        active component move. That procurement (re)assigns the moves,
        reserving what the lineside location still owns, then triggers the
        warehouse supply rule for the uncovered gap, which creates (or
        grows) the Pick Components transfer. Quantities already reserved
        at confirmation time are passed as the old demand so the transfer
        only covers the true shortage, preserving the native
        ``mts_else_mto`` split semantics.

        When an unfinished transfer already exists, no new demand is
        triggered: the existing one is opened instead.
        """
        self.ensure_one()
        if self.state not in ('confirmed', 'progress'):
            raise UserError(_(
                'Pick Components is only possible on a confirmed or in '
                'progress manufacturing order.'))
        pending = self._mes_pending_supply_pickings()
        if pending:
            return self._mes_open_supply_pickings(pending)
        self.mes_pick_components_deferred = False
        moves = self.move_raw_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
        moves._adjust_procure_method()
        # Reserved quantities count as already covered from lineside stock under
        # mts_else_mto: pass them as the old demand so only the uncovered gap is
        # replenished. Clamp at the demand to avoid negative procurement qty.
        # Under pure MTO (make_to_order), NEVER deduct or consume leftover stock
        # sitting in Pre-Production: release any stray reservation on unlinked
        # MTO moves and pass 0.0 so the full demand triggers a warehouse picking.
        reserved_qties = {}
        for move in moves:
            is_mto = (
                move.rule_id.procure_method == 'make_to_order'
                or move.procure_method == 'make_to_order'
            )
            if is_mto:
                if move.quantity > 0 and not move.move_orig_ids.filtered(
                    lambda m: m.state != 'cancel'
                ):
                    move._do_unreserve()
                reserved_qties[move.id] = 0.0
            else:
                reserved_qties[move.id] = min(move.quantity, move.product_uom_qty)
        moves._run_procurement(reserved_qties)
        self.invalidate_recordset()
        created = self._mes_pending_supply_pickings()
        if not created:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Pick Components'),
                    'message': _(
                        'Component demand is fully covered by lineside '
                        'stock, no transfer to create.'),
                    'type': 'info',
                },
            }
        return self._mes_open_supply_pickings(created)

    def _mes_open_supply_pickings(self, pickings):
        """Action opening the given Pick Components transfers."""
        action = {
            'type': 'ir.actions.act_window',
            'res_model': 'stock.picking',
            'name': _('Pick Components'),
        }
        if len(pickings) > 1:
            action.update({
                'view_mode': 'list,form',
                'domain': [('id', 'in', pickings.ids)],
            })
        else:
            action.update({
                'view_mode': 'form',
                'res_id': pickings.id,
            })
        return action

    # ------------------------------------------------------------------
    # Sync Pick Components (reconcile pickings with current components)
    # ------------------------------------------------------------------

    def _compute_mes_has_pending_supply_pickings(self):
        for mo in self:
            mo.mes_has_pending_supply_pickings = bool(mo._mes_pending_supply_pickings())

    def _mes_pending_supply_pickings(self):
        """Unfinished Pick Components pickings attached to this order.

        ``picking_ids`` also contains Store Finished Product pickings
        (three-step) and follows the production group, so filter on the
        warehouse's pbm operation type. Pickings are created per order
        (supply moves carry ``mes_supply_production_id``, see
        ``stock_move._prepare_procurement_values``): only the pickings of
        *this* order are pending for it, sibling orders of the same
        production group have their own. Pickings of legacy moves without
        the field (created before the split-per-order change) fall back to
        the group-wide behaviour. Only unfinished pickings matter: done
        ones are history, cancelled ones already dropped their demand.
        """
        self.ensure_one()
        pickings = self.picking_ids.filtered(lambda p: (
            p.state not in ('done', 'cancel')
            and p.picking_type_id == self.warehouse_id.pbm_type_id
        ))
        if pickings:
            grouped = pickings.filtered(
                lambda p: all(not m.mes_supply_production_id
                              for m in p.move_ids))
            own = self.env['stock.picking'].search([
                ('id', 'in', pickings.ids),
                ('move_ids.mes_supply_production_id', '=', self.id),
            ])
            return grouped | own
        return pickings

    def action_sync_pick_components(self):
        """Reconcile unfinished Pick Components pickings with current components.

        Editing a component quantity on a confirmed order already
        propagates natively (``mrp``'s ``stock.move.write`` reruns
        procurement on the demand delta, trimming or growing the picking
        moves, ``mts_else_mto`` included). DELETING a component bypasses
        that path entirely (the unlink runs no procurement), so the picking
        lines of a removed component stay alive and the warehouse keeps
        preparing goods nobody needs. This manual action realigns every
        unfinished line of the order's Pick Components pickings with the
        still-valid component demand:

        * no valid downstream demand  -> unreserve + cancel the line
          (whole pickings flip to cancelled once all their lines are);
        * demand below the line demand -> unreserve + shrink + re-assign
          (safety net for drifted states the native propagation never
          sees, e.g. quantities edited under ``no_procurement``);
        * demand at or above the line demand -> left untouched.

        A line already picked (barcode flag) is never cancelled nor
        shrunk below its picked quantity: the warehouse must zero it out
        or return the goods first. A line that merely holds a reservation
        never blocks: a reservation is a system-side lock, so the line is
        simply unreserved (the goods go back to available) before being
        cancelled or shrunk.
        """
        self.ensure_one()
        if self.state not in ('confirmed', 'progress'):
            raise UserError(_(
                'Sync Pick Components is only possible on a confirmed or '
                'in progress manufacturing order.'))
        cancelled_lines = []  # [(picking, move)]
        reduced_lines = []   # [(picking, move, old_qty, new_qty)]
        for picking in self._mes_pending_supply_pickings():
            for pick_move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                demand_moves = pick_move._mes_supply_demand_moves()
                new_qty = sum(
                    move.product_uom._compute_quantity(move.product_uom_qty, pick_move.product_uom)
                    for move in demand_moves
                )
                rounding = pick_move.product_uom.rounding
                if float_compare(new_qty, pick_move.product_uom_qty, precision_rounding=rounding) >= 0:
                    continue
                self._mes_check_pick_move_picked(picking, pick_move, new_qty)
                pick_move._do_unreserve()
                if float_compare(new_qty, 0.0, precision_rounding=rounding) <= 0:
                    pick_move._action_cancel()
                    cancelled_lines.append((picking, pick_move))
                else:
                    reduced_lines.append((picking, pick_move, pick_move.product_uom_qty, new_qty))
                    pick_move.product_uom_qty = new_qty
                    pick_move._action_assign()
        if cancelled_lines or reduced_lines:
            self._mes_log_pick_sync(cancelled_lines, reduced_lines)
        return self._mes_pick_sync_notification(cancelled_lines, reduced_lines)

    def _mes_check_pick_move_picked(self, picking, pick_move, target_qty):
        """Block cancelling or shrinking a line the warehouse already picked.

        ``picked`` is the barcode flag: real goods are staged against the
        line, cancelling it or shrinking it below the picked quantity
        would break stock versus reality, so the warehouse must first
        zero the line or post a return. A plain reservation (``quantity``
        on an unpicked line) never blocks: the caller unreserves it,
        releasing the reserved goods back to available stock.
        """
        if not pick_move.picked:
            return
        rounding = pick_move.product_uom.rounding
        picked_qty = pick_move.quantity or 0.0
        cancels = float_compare(target_qty, 0.0, precision_rounding=rounding) <= 0
        below_picked = float_compare(
            target_qty, picked_qty, precision_rounding=rounding) < 0
        if cancels or below_picked:
            raise UserError(_(
                'Component %(product)s on picking %(picking)s is already '
                'picked (%(quantity)s %(uom)s committed). Ask the warehouse '
                'to clear or return it before synchronizing.',
                product=pick_move.product_id.display_name,
                picking=picking.name,
                quantity=picked_qty,
                uom=pick_move.product_uom.name,
            ))

    def _mes_log_pick_sync(self, cancelled_lines, reduced_lines):
        """Post chatter notes on this order and every changed picking."""
        user_name = self.env.user.name
        details_by_picking = {}
        for picking, move in cancelled_lines:
            details_by_picking.setdefault(picking, []).append(_(
                'cancelled %(product)s (no longer required)',
                product=move.product_id.display_name))
        for picking, move, old_qty, new_qty in reduced_lines:
            details_by_picking.setdefault(picking, []).append(_(
                'reduced %(product)s: %(old)s %(uom)s -> %(new)s %(uom)s',
                product=move.product_id.display_name,
                old=old_qty,
                new=new_qty,
                uom=move.product_uom.name))
        mo_items = []
        for picking, details in details_by_picking.items():
            body = _(
                'Sync Pick Components by %(user)s on manufacturing order '
                '%(mo)s: %(details)s.',
                user=user_name, mo=self.name, details='; '.join(details))
            picking.message_post(body=body, subtype_xmlid='mail.mt_note')
            mo_items.append(f'<b>{picking.name}</b>: {"; ".join(details)}')
        self.message_post(body=_(
            'Sync Pick Components by %(user)s:<br/>%(items)s',
            user=user_name, items='<br/>'.join(mo_items)),
            subtype_xmlid='mail.mt_note')

    def _mes_pick_sync_notification(self, cancelled_lines, reduced_lines):
        title = _('Sync Pick Components')
        if not cancelled_lines and not reduced_lines:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': title,
                    'message': _(
                        "The order's pickings already match its components, "
                        'nothing to synchronize.'),
                    'type': 'warning',
                },
            }
        changed_pickings = {picking.id for picking, _move in cancelled_lines}
        changed_pickings |= {picking.id for picking, _m, _o, _n in reduced_lines}
        parts = []
        if cancelled_lines:
            parts.append(_('%(count)s line(s) cancelled', count=len(cancelled_lines)))
        if reduced_lines:
            parts.append(_('%(count)s line(s) reduced', count=len(reduced_lines)))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': title,
                'message': _(
                    'Synchronized %(picking_count)s picking(s): %(details)s.',
                    picking_count=len(changed_pickings),
                    details='; '.join(parts)),
                'type': 'success',
            },
        }

    # ------------------------------------------------------------------
    # Lineside issue export (Excel)
    # ------------------------------------------------------------------

    def _mes_lineside_issue_moves(self):
        """Component moves the lineside location contributes to.

        A component line is in when its lineside share
        (``mes_lineside_qty``) is positive: the quantity the
        ``Pre-Production -> Production`` mts_else_mto rule covered from the
        lineside location's own stock, without any warehouse picking line.
        Mixed supplies are included: the warehouse share keeps travelling
        on the Pick Components transfer, the lineside share is exactly what
        this export is meant to keep a record of.
        """
        self.ensure_one()
        return self.move_raw_ids.filtered(
            lambda m: m.state not in ('draft', 'cancel')
            and m.mes_lineside_qty > 0.0)

    def action_export_lineside_issue(self):
        """Download the lineside issue lines of this order as an Excel file."""
        self.ensure_one()
        if not self._mes_lineside_issue_moves():
            raise UserError(_(
                'No component is issued from the lineside location on this '
                'order: nothing to export.'))
        return {
            'type': 'ir.actions.act_url',
            'url': '/mes_core/lineside_issue/%s/lineside_issue.xlsx' % self.id,
            'target': 'self',
        }

    # ------------------------------------------------------------------
    # Leftover component return hook (extended by sn_wsd_stock)
    # ------------------------------------------------------------------

    def _mes_create_leftover_return_pickings(self, reports=None):
        """Return production return pickings created for leftover components.

        Base hook returning an empty recordset; inventory modules override this
        to generate draft/ready production return documents once an order
        completes with unused issued material.
        """
        return self.env['stock.picking']
