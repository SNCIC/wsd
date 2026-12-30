# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class MesOperationTemplate(models.Model):
    _name = 'mes.operation.template'
    _description = 'MES Standard Operation Template'
    _order = 'category, sequence, code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'Operation template code must be unique per company.',
    )

    @api.constrains('workcenter_ids')
    def _check_station_single_operation(self):
        """Editing the station list from the operation side must enforce the
        one-station-one-operation rule too (the work center constraint only
        fires on work center writes)."""
        self.mapped('workcenter_ids')._check_single_operation()

    sequence = fields.Integer(string='Sequence', default=10)
    code = fields.Char(string='Operation Code', required=True, index=True)
    name = fields.Char(string='Operation Name', required=True)
    category = fields.Selection(
        [
            ('smt', 'SMT'),
            ('dip', 'DIP / Wave Solder'),
            ('assembly', 'Final Assembly'),
            ('test', 'Testing / Calibration'),
            ('molding', 'Injection Molding'),
            ('quality', 'Quality / Repair'),
            ('packing', 'Packing'),
            ('general', 'General'),
        ],
        string='Category',
        default='general',
        required=True,
        index=True,
    )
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
        default='sn_pass',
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
    )
    workcenter_ids = fields.Many2many(
        'mrp.workcenter',
        'mes_op_template_workcenter_rel',
        'template_id',
        'workcenter_id',
        string='Default Work Centers',
        check_company=True,
    )
    is_panel_split = fields.Boolean(string='Panel Split Station', default=False)
    min_stay_minutes = fields.Integer(string='Minimum Stay (Minutes)', default=0)
    max_rework_count = fields.Integer(string='Max Rework Count', default=3)
    note = fields.Text(
        string='General Work Instructions',
        help='Product-agnostic general work instructions and shopfloor rules for this operation (fallback when no product-specific ESOP is active).',
    )
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )

    def _prepare_route_node_code(self, route, exclude_node=None):
        """Return the operation code, suffixed to remain unique inside the route."""
        self.ensure_one()
        if not route:
            return self.code
        exclude_id = exclude_node._origin.id if exclude_node else False
        existing_codes = set(
            route.node_ids.filtered(lambda node: node.id != exclude_id).mapped('code')
        )
        return self.env['mes.route.node']._unique_node_code(self.code, existing_codes)

    def _prepare_route_node_vals(self, route, extra_vals=None):
        """Prepare values for creating a mes.route.node from this standard template."""
        self.ensure_one()
        code = self._prepare_route_node_code(route)
        vals = {
            'route_id': route.id,
            'template_id': self.id,
            'code': code,
            'name': self.name,
            'node_type': self.node_type,
            'track_mode': self.track_mode,
            'gate_policy': self.gate_policy,
            'is_panel_split': self.is_panel_split,
            'min_stay_minutes': self.min_stay_minutes,
            'max_rework_count': self.max_rework_count,
            # no workcenter_ids copy: the node-level list is Kingdee-only,
            # business stations resolve live from this template's list.
        }
        if extra_vals:
            vals.update(extra_vals)
        return vals

    def write(self, vals):
        old_names = {}
        if 'name' in vals and vals.get('name'):
            old_names = {template.id: template.name for template in self}
        res = super().write(vals)
        if old_names:
            new_name = vals['name']
            nodes = self.env['mes.route.node'].sudo().search([
                ('template_id', 'in', list(old_names)),
                ('route_state', '=', 'draft'),
                ('route_is_mo_override', '=', False),
            ]).filtered(
                lambda node: old_names.get(node.template_id.id) == node.name
                and not node.is_locked
            )
            if nodes:
                nodes.write({'name': new_name})
        return res
