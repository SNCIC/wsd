# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MaintenanceRequest(models.Model):
    _inherit = 'maintenance.request'

    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        related='equipment_id.workcenter_id',
        store=True,
        readonly=False,
        check_company=True,
        index='btree_not_null',
    )
    equipment_model = fields.Char(
        string='Model / Specification',
        related='equipment_id.model',
        store=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Affected MO',
        check_company=True,
        index='btree_not_null',
    )
    pm_plan_id = fields.Many2one(
        'eam.pm.plan',
        string='PM Plan',
        check_company=True,
        index='btree_not_null',
    )
    pm_item_ids = fields.One2many(
        'eam.pm.line',
        'request_id',
        string='PM Items',
    )
    pm_items_all_qualified = fields.Boolean(
        string='All PM Items Qualified',
        compute='_compute_pm_items_all_qualified',
    )
    downtime_log_id = fields.Many2one(
        'mes.downtime.log',
        string='OEE Downtime Log',
        readonly=True,
        index='btree_not_null',
    )
    auto_create_downtime = fields.Boolean(
        string='Auto Log OEE Downtime',
        default=True,
        help='Automatically open a mes.downtime.log when a corrective breakdown request is created.',
    )
    repair_start_time = fields.Datetime(
        string='Repair Start Time',
        default=fields.Datetime.now,
    )
    repair_end_time = fields.Datetime(string='Repair End Time')
    mttr_minutes = fields.Float(
        string='Repair Duration (min)',
        compute='_compute_mttr_minutes',
        store=True,
    )
    spare_part_ids = fields.One2many(
        'eam.spare.part.line',
        'request_id',
        string='Spare Parts',
    )
    spare_picking_ids = fields.One2many(
        'stock.picking',
        'eam_request_id',
        string='Spare Part Transfers',
    )
    spare_picking_count = fields.Integer(
        string='Spare Transfers Count',
        compute='_compute_spare_picking_count',
    )
    @api.depends('pm_item_ids', 'pm_item_ids.qualified')
    def _compute_pm_items_all_qualified(self):
        for req in self:
            req.pm_items_all_qualified = all(req.pm_item_ids.mapped('qualified'))

    @api.depends('repair_start_time', 'repair_end_time', 'downtime_log_id.duration_min')
    def _compute_mttr_minutes(self):
        for req in self:
            if req.downtime_log_id and req.downtime_log_id.duration_min > 0:
                req.mttr_minutes = req.downtime_log_id.duration_min
            elif req.repair_start_time and req.repair_end_time and req.repair_end_time > req.repair_start_time:
                req.mttr_minutes = (req.repair_end_time - req.repair_start_time).total_seconds() / 60.0
            else:
                req.mttr_minutes = 0.0

    def _compute_spare_picking_count(self):
        data = self.env['stock.picking']._read_group(
            [('eam_request_id', 'in', self.ids)], ['eam_request_id'], ['__count']
        )
        mapped = {req.id: count for req, count in data}
        for req in self:
            req.spare_picking_count = mapped.get(req.id, 0)

    @api.model_create_multi
    def create(self, vals_list):
        requests = super().create(vals_list)
        now = fields.Datetime.now()
        for req in requests:
            if req.state in ('done', 'cancelled') or not req.equipment_id:
                continue
            if req.maintenance_type == 'corrective':
                if req.equipment_id.eam_state not in ('scrapped', 'cal_expired'):
                    req.equipment_id.eam_state = 'repair'
                wc = req.workcenter_id or req.equipment_id.workcenter_id
                if req.auto_create_downtime and wc and not req.downtime_log_id:
                    start_dt = req.repair_start_time or now
                    downtime = self.env['mes.downtime.log'].create({
                        'workcenter_id': wc.id,
                        'mo_id': req.mo_id.id or wc.current_mo_id.id or False,
                        'reason_code': 'equipment_fault',
                        'start_time': start_dt,
                        'note': req.name,
                        'company_id': req.company_id.id,
                    })
                    req.downtime_log_id = downtime.id
        return requests

    def write(self, vals):
        # Completing a request (state 'done') requires every mandatory PM item
        # to be ticked qualified first.
        if vals.get('state') == 'done':
            for req in self:
                for line in req.pm_item_ids:
                    if line.is_mandatory and not line.qualified:
                        raise UserError(_(
                            'Mandatory PM item "%(item)s" on %(req)s is not qualified yet.',
                            item=line.name,
                            req=req.name,
                        ))
        res = super().write(vals)
        # Since 20.0 request closure is the native 'state' field: 'cancelled'
        # cancels the request, 'done' completes it.
        if vals.get('state') == 'cancelled':
            self._handle_maintenance_closed(is_done=False)
        elif vals.get('state') == 'done':
            self._handle_maintenance_closed(is_done=True)
        return res

    def _handle_maintenance_closed(self, is_done=True):
        now = fields.Datetime.now()
        for req in self:
            end_dt = req.repair_end_time or now
            if not req.repair_end_time:
                super(MaintenanceRequest, req).write({'repair_end_time': end_dt})
            if req.downtime_log_id and not req.downtime_log_id.end_time:
                if end_dt < req.downtime_log_id.start_time:
                    end_dt = req.downtime_log_id.start_time
                req.downtime_log_id.end_time = end_dt
            if is_done and req.pm_plan_id:
                req.pm_plan_id._on_pm_request_done(req)
            eq = req.equipment_id
            if eq and eq.eam_state in ('repair', 'pm'):
                other_open = eq.maintenance_ids.filtered(
                    lambda r: r.id != req.id and r.state not in ('done', 'cancelled')
                )
                if not other_open:
                    eq.eam_state = 'idle'

    def action_start_pm(self):
        """Mark equipment as under PM while preventive maintenance is being performed."""
        for req in self:
            if req.equipment_id and req.equipment_id.eam_state not in ('scrapped', 'cal_expired', 'repair'):
                req.equipment_id.eam_state = 'pm'

    def action_complete_maintenance(self, end_time=False):
        """Complete maintenance request, close linked OEE downtime log, and update PM/equipment state."""
        now = end_time or fields.Datetime.now()
        # 19 moved the request to the first done stage ("Repaired"); 20.0
        # completes through state='done' and stages no longer carry a done
        # flag, so keep the kanban column in step with the standard
        # "Repaired" stage when it exists and applies to the team.
        repaired_stage = self.env.ref('maintenance.stage_3', raise_if_not_found=False)
        for req in self:
            if req.state in ('done', 'cancelled'):
                continue
            vals = {'repair_end_time': now, 'state': 'done'}
            if repaired_stage and (
                not repaired_stage.maintenance_team_ids
                or req.maintenance_team_id in repaired_stage.maintenance_team_ids
            ):
                vals['stage_id'] = repaired_stage.id
            # The write() hook above closes the downtime log and rolls PM
            # plans forward.
            req.write(vals)

    def action_issue_spare_parts(self):
        """Create and validate a stock transfer to issue unissued spare part lines."""
        created_pickings = self.env['stock.picking']
        for req in self:
            pending_lines = req.spare_part_ids.filtered(lambda l: l.state == 'draft')
            if not pending_lines:
                raise UserError(_('No pending spare parts to issue on request %s.', req.name))
            warehouse = self.env['stock.warehouse'].search([
                ('company_id', '=', req.company_id.id),
            ], limit=1)
            if not warehouse:
                raise UserError(_('No warehouse configured for company %s.', req.company_id.name))
            default_src = warehouse.lot_stock_id
            dest_loc = self.env['stock.location'].search([
                ('usage', '=', 'production'),
                ('company_id', 'in', [req.company_id.id, False]),
            ], limit=1)
            if not dest_loc:
                dest_loc = self.env.ref('stock.stock_location_customers')
            picking_type = warehouse.int_type_id or warehouse.out_type_id

            # Group by source location so each transfer has a consistent source
            lines_by_src = {}
            for line in pending_lines:
                src = line.location_src_id or default_src
                lines_by_src.setdefault(src, self.env['eam.spare.part.line'])
                lines_by_src[src] |= line

            for src_loc, lines in lines_by_src.items():
                move_vals = []
                for line in lines:
                    move_vals.append(fields.Command.create({
                        'product_id': line.product_id.id,
                        'product_uom_qty': line.qty,
                        'location_id': src_loc.id,
                        'location_dest_id': dest_loc.id,
                        'company_id': req.company_id.id,
                    }))
                picking = self.env['stock.picking'].create({
                    'picking_type_id': picking_type.id,
                    'location_id': src_loc.id,
                    'location_dest_id': dest_loc.id,
                    'origin': req.name,
                    'eam_request_id': req.id,
                    'company_id': req.company_id.id,
                    'move_ids': move_vals,
                })
                picking.action_confirm()
                for move, line in zip(picking.move_ids, lines):
                    move.quantity = line.qty
                    move.picked = True
                    if line.lot_id and move.move_line_ids:
                        move.move_line_ids[:1].lot_id = line.lot_id.id
                picking.with_context(skip_backorder=True).button_validate()
                lines.write({'picking_id': picking.id, 'state': 'issued'})
                created_pickings |= picking
        return created_pickings

    def action_open_spare_pickings(self):
        self.ensure_one()
        return {
            'name': _('Spare Part Transfers'),
            'type': 'ir.actions.act_window',
            'res_model': 'stock.picking',
            'view_mode': 'list,form',
            'domain': [('eam_request_id', '=', self.id)],
        }


class EamPmLine(models.Model):
    _name = 'eam.pm.line'
    _description = 'EAM PM Line'
    _order = 'sequence, id'

    request_id = fields.Many2one(
        'maintenance.request',
        string='Maintenance Request',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10)
    name = fields.Char(string='PM Item', required=True)
    check_method = fields.Char(string='Check Method')
    standard_desc = fields.Char(string='Standard / Criteria')
    is_mandatory = fields.Boolean(string='Mandatory', default=True)
    qualified = fields.Boolean(
        string='Qualified',
        default=False,
        help='Check this box to judge the item as qualified.',
    )
    note = fields.Char(string='Note')
