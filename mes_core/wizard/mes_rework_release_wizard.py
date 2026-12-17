# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MesReworkReleaseWizard(models.TransientModel):
    """Two-step quality launchpad: circle the units of an order that passed
    the defect trigger station, preview them, then send the whole batch back
    to an upstream return node to re-run the affected stations."""
    _name = 'mes.rework.release.wizard'
    _description = 'Rework Release Wizard'

    state = fields.Selection(
        [('choose', 'Choose Scope'), ('confirm', 'Confirm Release')],
        string='Step',
        default='choose',
        required=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
    )
    route_id = fields.Many2one(
        'mes.route',
        string='MES Route',
        related='mo_id.mes_route_id',
        readonly=True,
        help='Route of the selected order: the trigger and return node '
             'dropdowns only offer the nodes of this route.',
    )
    trigger_node_id = fields.Many2one(
        'mes.route.node',
        string='Defect Trigger Node',
        required=True,
        domain="[('route_id', '=', route_id)]",
        help='Station where the defect was detected; only units with a PASS '
             'log at this station are circled.',
    )
    return_node_id = fields.Many2one(
        'mes.route.node',
        string='Rework Return Node',
        required=True,
        domain="[('route_id', '=', route_id)]",
        help='Upstream station the circled units are sent back to, to re-run '
             'the affected stations.',
    )
    defect_code_id = fields.Many2one('mes.defect.code', string='Defect Code')
    root_cause = fields.Text(string='Root Cause Analysis')
    pass_from = fields.Datetime(
        string='Pass Window From',
        help='Optional lower bound on the trigger-station pass time.',
    )
    pass_to = fields.Datetime(
        string='Pass Window To',
        help='Optional upper bound on the trigger-station pass time.',
    )
    line_ids = fields.One2many('mes.rework.release.line', 'wizard_id', string='Preview Lines')
    line_count = fields.Integer(string='Circled Units', compute='_compute_line_count')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get('active_ids') or []
        if active_ids and self.env.context.get('active_model') == 'mrp.production':
            res['mo_id'] = active_ids[0]
        return res

    @api.depends('line_ids')
    def _compute_line_count(self):
        for wiz in self:
            wiz.line_count = len(wiz.line_ids)

    @api.constrains('mo_id', 'trigger_node_id', 'return_node_id')
    def _check_nodes_belong_to_mo_route(self):
        """One product, one route: both the trigger and the return node must
        sit on the route of the selected order, and the return node must lie
        upstream of (or at) the trigger so the re-run walks the defect
        station again (guards API calls and imports that bypass the form's
        filtered dropdowns)."""
        for wiz in self:
            route = wiz.mo_id.mes_route_id
            if not route:
                raise ValidationError(_(
                    'Manufacturing Order %s has no MES Route; assign one before releasing rework.',
                    wiz.mo_id.display_name,
                ))
            for node in wiz.trigger_node_id | wiz.return_node_id:
                if node.route_id != route:
                    raise ValidationError(_(
                        'Node %(node)s does not belong to route %(route)s of order %(mo)s.',
                        node=node.display_name,
                        route=route.display_name,
                        mo=wiz.mo_id.display_name,
                    ))
            if (
                wiz.trigger_node_id
                and wiz.return_node_id
                and wiz.return_node_id != wiz.trigger_node_id
                and wiz.return_node_id not in wiz._trigger_upstream_nodes()
            ):
                raise ValidationError(_(
                    'Return node %(ret)s is not upstream of trigger node %(trigger)s: '
                    'the re-run would skip the defect station.',
                    ret=wiz.return_node_id.display_name,
                    trigger=wiz.trigger_node_id.display_name,
                ))

    def _trigger_upstream_nodes(self):
        """Every node the trigger can be re-run from: all nodes reachable from
        the trigger by walking the route's 'pass' edges backwards."""
        self.ensure_one()
        parents = {}
        for edge in self.mo_id.mes_route_id.edge_ids.filtered(
            lambda e: e.condition_type == 'pass'
        ):
            parents.setdefault(edge.to_node_id.id, []).append(edge.from_node_id)
        upstream = self.env['mes.route.node'].browse()
        queue = [self.trigger_node_id]
        seen = set()
        while queue:
            for node in parents.get(queue.pop().id, []):
                if node.id not in seen:
                    seen.add(node.id)
                    upstream |= node
                    queue.append(node)
        return upstream

    def _circled_units_domain(self):
        """Domain of the units eligible for the circle: units of the order
        still on the line (in_progress) with a PASS log at the trigger node
        within the optional time window.

        Finished (done) units live in the warehouse: they come back through a
        separate rework order the planner opens after issuing them from stock,
        so they are never circled here. Units already sent back by a rework
        release (or waiting on a repair return / inline retest) carry a return
        node and are never circled twice. ng / in_repair / scrapped / hold
        units stay in their own closed loops
        and are never circled; panel carriers and sub-boards (which only flow
        with their panel), and units already claimed by a downstream order,
        received in ERP, packed or nameplate-bound have left this line for
        other closed loops as well."""
        self.ensure_one()
        pass_domain = [
            ('node_id', '=', self.trigger_node_id.id),
            ('result', '=', 'pass'),
        ]
        if self.pass_from:
            pass_domain.append(('pass_time', '>=', self.pass_from))
        if self.pass_to:
            pass_domain.append(('pass_time', '<=', self.pass_to))
        return [
            ('mo_id', '=', self.mo_id.id),
            ('state', '=', 'in_progress'),
            ('return_node_id', '=', False),
            ('pass_log_ids', 'any', pass_domain),
            ('unit_type', '!=', 'panel'),
            ('parent_id', '=', False),
            ('downstream_unit_ids', '=', False),
            ('synced_to_erp', '=', False),
            ('external_sn', '=', False),
            ('package_id', '=', False),
        ]

    def _search_circled_units(self):
        """Search the units matching the circle criteria, in SN order.

        A unit whose latest PASS log at the trigger station is itself a
        rework pass already re-ran that station in a rework round: its older
        normal pass is stale evidence and must not circle it again."""
        self.ensure_one()
        units = self.env['mes.unit'].search(self._circled_units_domain(), order='sn, id')
        if not units:
            return units
        groups = self.env['mes.pass.log']._read_group(
            [
                ('unit_id', 'in', units.ids),
                ('node_id', '=', self.trigger_node_id.id),
                ('result', '=', 'pass'),
            ],
            groupby=['unit_id'],
            aggregates=['id:max'],
        )
        latest_logs = self.env['mes.pass.log'].browse([log_id for _unit, log_id in groups])
        re_run_units = latest_logs.filtered('is_rework').mapped('unit_id')
        return units - re_run_units

    def _read_last_trigger_pass(self, units):
        """Map unit -> latest PASS time at the trigger node (ignores the
        time window: the column shows the station's own last pass)."""
        self.ensure_one()
        last_pass = {}
        if units:
            groups = self.env['mes.pass.log']._read_group(
                [
                    ('unit_id', 'in', units.ids),
                    ('node_id', '=', self.trigger_node_id.id),
                    ('result', '=', 'pass'),
                ],
                groupby=['unit_id'],
                aggregates=['pass_time:max'],
            )
            for unit, max_time in groups:
                last_pass[unit.id] = max_time
        return last_pass

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window',
            'name': _('Rework Release'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def action_preview(self):
        self.ensure_one()
        if not self.trigger_node_id or not self.return_node_id:
            raise UserError(_('Select both the defect trigger node and the rework return node.'))
        units = self._search_circled_units()
        last_pass = self._read_last_trigger_pass(units)
        lines = [fields.Command.clear()]
        lines.extend(fields.Command.create({
            'unit_id': unit.id,
            'trigger_pass_time': last_pass.get(unit.id),
        }) for unit in units)
        self.write({'line_ids': lines, 'state': 'confirm'})
        return self._reopen()

    def action_back(self):
        self.ensure_one()
        self.write({'state': 'choose', 'line_ids': [fields.Command.clear()]})
        return self._reopen()

    def _build_release_body(self, count):
        self.ensure_one()
        window = '%s - %s' % (
            fields.Datetime.to_string(self.pass_from) if self.pass_from else _('any'),
            fields.Datetime.to_string(self.pass_to) if self.pass_to else _('any'),
        )
        return _(
            'Rework release: %(count)s on-line unit(s) of %(mo)s with a '
            'PASS log at %(trigger)s (window %(window)s) sent back to re-run from %(return_node)s.',
            count=count,
            mo=self.mo_id.display_name,
            trigger=self.trigger_node_id.display_name,
            window=window,
            return_node=self.return_node_id.display_name,
        )

    def action_release(self):
        self.ensure_one()
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES managers can release a rework batch.'))
        if self.mo_id.state in ('done', 'cancel'):
            raise UserError(_(
                'Manufacturing Order %s is closed; rework cannot be released on it.',
                self.mo_id.display_name,
            ))
        units = self.line_ids.mapped('unit_id')
        if not units:
            raise UserError(_('Preview is empty: no unit matches the circle criteria.'))
        # The preview lines are a snapshot: re-run the circle criteria on the
        # units at release time, so a unit that entered a closed loop (ng /
        # in_repair / scrapped / hold), was claimed, synced, packed or bound
        # to a panel between the two clicks is refused instead of silently
        # resurrected. This also rejects units injected into the lines from
        # another order (RPC-built wizards).
        still_eligible = self.env['mes.unit'].search(
            self._circled_units_domain() + [('id', 'in', units.ids)])
        stale = (units - still_eligible).sorted('sn')
        if stale:
            raise UserError(_(
                'The preview is stale: unit(s) %(units)s no longer match the circle '
                'criteria (state, panel, claim, ERP sync, packing, nameplate binding '
                'or a rework return changed since the preview). Preview again to refresh the circle.',
                units=', '.join(f'{u.sn} ({u.state})' for u in stale),
            ))
        # Same rework budget as the single-SN repair loop: a unit that already
        # reached the maximum rework count must go to scrap review, not back
        # to the line; each release counts as one repair cycle per unit.
        max_rework = self.trigger_node_id.max_rework_count
        over_limit = units.filtered(
            lambda u: max_rework and u.repair_count + 1 >= max_rework).sorted('sn')
        if over_limit:
            raise UserError(_(
                'Unit(s) %(sns)s reached the maximum rework limit (%(limit)s) of '
                '%(node)s. They cannot return to the line and must be scrapped.',
                sns=', '.join(over_limit.mapped('sn')),
                limit=max_rework,
                node=self.trigger_node_id.display_name,
            ))
        now = fields.Datetime.now()
        # Send the whole circle back to the return node in one write; the
        # line guards take over from there.
        units.write({
            'state': 'in_progress',
            'return_node_id': self.return_node_id.id,
            'allowed_next_node_ids': [fields.Command.set([self.return_node_id.id])],
        })
        for unit in units:
            unit.write({'repair_count': unit.repair_count + 1})
        released_qty = float(sum(units.mapped('qty')))
        repair = self.env['mes.repair.order'].create({
            'repair_mode': 'batch',
            'mo_id': self.mo_id.id,
            'product_id': self.mo_id.product_id.id,
            'trigger_node_id': self.trigger_node_id.id,
            'return_node_id': self.return_node_id.id,
            'defect_code_id': self.defect_code_id.id,
            'root_cause': self.root_cause,
            # quantities, not carrier count: lot flow cards carry qty > 1
            'qty_ng': released_qty,
            'released_unit_ids': [fields.Command.set(units.ids)],
            'company_id': self.mo_id.company_id.id,
        })
        # Close the voucher directly: the units above already went back to
        # the line, action_complete_repair's single/batch checks do not apply.
        repair.write({
            'state': 'done',
            'started_at': now,
            'completed_at': now,
            'qty_repaired': released_qty,
        })
        body = self._build_release_body(len(units))
        repair.message_post(body=body)
        self.mo_id.message_post(body=body)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Rework Released'),
                'message': _(
                    '%(count)s unit(s) sent back to re-run from %(node)s. Voucher: %(repair)s.',
                    count=len(units),
                    node=self.return_node_id.display_name,
                    repair=repair.display_name,
                ),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }


class MesReworkReleaseLine(models.TransientModel):
    _name = 'mes.rework.release.line'
    _description = 'Rework Release Preview Line'

    wizard_id = fields.Many2one(
        'mes.rework.release.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade',
        index=True,
    )
    unit_id = fields.Many2one(
        'mes.unit',
        string='Unit',
        required=True,
        ondelete='cascade',
        readonly=True,
    )
    sn = fields.Char(related='unit_id.sn', string='SN', readonly=True)
    current_node_id = fields.Many2one(
        related='unit_id.current_node_id',
        string='Current Node',
        readonly=True,
    )
    state = fields.Selection(related='unit_id.state', string='Status', readonly=True)
    trigger_pass_time = fields.Datetime(
        string='Last Trigger-Node Pass',
        readonly=True,
        help='Latest PASS time of the unit at the defect trigger node.',
    )
