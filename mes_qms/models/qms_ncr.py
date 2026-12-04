# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .qms_spec import QMS_STAGE_SELECTION


class QmsNcr(models.Model):
    _name = 'qms.ncr'
    _description = 'QMS Non-Conformance Report (MRB)'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    _name_uniq = models.UniqueIndex('(name)')

    name = fields.Char(
        string='NCR Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    inspection_id = fields.Many2one(
        'qms.inspection',
        string='Source Inspection',
        index='btree_not_null',
        check_company=True,
    )
    stage = fields.Selection(
        QMS_STAGE_SELECTION,
        string='Stage',
        required=True,
        index=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    partner_id = fields.Many2one('res.partner', string='Supplier / Customer')
    lot_id = fields.Many2one('stock.lot', string='Lot / Reel / Batch')
    picking_id = fields.Many2one(
        'stock.picking',
        string='Stock Transfer',
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        check_company=True,
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        check_company=True,
    )
    package_ids = fields.Many2many(
        'mes.package',
        'qms_ncr_package_rel',
        'ncr_id',
        'package_id',
        string='Affected Packages',
    )
    defect_qty = fields.Float(string='Defect Qty', default=1.0, required=True)
    disposition = fields.Selection(
        [
            ('return', 'Return to Vendor'),
            ('concession', 'Concession / Use-As-Is'),
            ('sorting', '100% Sorting / Screening'),
            ('rework', 'Rework & Re-Inspect'),
            ('scrap', 'Scrap'),
        ],
        string='MRB Disposition',
        tracking=True,
    )
    concession_tag = fields.Char(string='Concession Tag', copy=False, readonly=True)
    mrb_approver_ids = fields.Many2many(
        'res.users',
        'qms_ncr_approver_rel',
        'ncr_id',
        'user_id',
        string='MRB Approvers',
    )
    root_cause = fields.Text(string='Root Cause Analysis')
    capa_note = fields.Text(string='8D / CAPA Plan')
    capa_requested = fields.Boolean(string='8D CAPA Triggered', default=False, tracking=True)
    repair_order_id = fields.Many2one(
        'mes.repair.order',
        string='Linked Repair Order',
        readonly=True,
    )
    scrap_move_id = fields.Many2one(
        'stock.move',
        string='Linked Scrap Move',
        readonly=True,
    )
    state = fields.Selection(
        [
            ('open', 'Open'),
            ('mrb_review', 'MRB Review'),
            ('approved', 'Approved'),
            ('closed', 'Closed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='open',
        required=True,
        tracking=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('qms.ncr') or _('New')
        return super().create(vals_list)

    def action_submit_mrb(self):
        for ncr in self:
            if ncr.state != 'open':
                continue
            ncr.state = 'mrb_review'

    def action_approve_mrb(self):
        for ncr in self:
            if ncr.state not in ('open', 'mrb_review'):
                raise UserError(_('NCR %s cannot be approved in state %s.', ncr.name, ncr.state))
            if not ncr.disposition:
                raise UserError(_('Please select an MRB disposition before approving %s.', ncr.name))
            if ncr.disposition == 'concession' and len(ncr.mrb_approver_ids) < 2:
                raise UserError(_(
                    'Concession disposition on %s requires at least 2 MRB approvers (Quality + Engineering).',
                    ncr.name,
                ))
            vals = {'state': 'approved'}
            if ncr.disposition == 'concession':
                vals['concession_tag'] = f'CONC-{ncr.name}'
            ncr.write(vals)

    def action_execute_disposition(self):
        """Execute the approved MRB disposition and link downstream MES/Stock documents."""
        for ncr in self:
            if ncr.state != 'approved':
                raise UserError(_('NCR %s must be approved before executing disposition.', ncr.name))

            if ncr.disposition == 'return':
                if ncr.picking_id:
                    ncr.picking_id.qms_iqc_state = 'returned'

            elif ncr.disposition == 'concession':
                if ncr.picking_id and ncr.stage == 'iqc':
                    ncr.picking_id.qms_iqc_state = 'passed'
                if ncr.package_ids:
                    ncr.package_ids.write({
                        'qc_state': 'passed',
                        'fqc_passed': True,
                        'oqc_passed': True,
                        'concession_tag': ncr.concession_tag,
                    })
                if ncr.picking_id and ncr.stage == 'oqc':
                    ncr.picking_id.qms_oqc_state = 'passed'

            elif ncr.disposition == 'rework':
                if ncr.mo_id and not ncr.repair_order_id:
                    trigger_node = (
                        (ncr.inspection_id.node_id if ncr.inspection_id else False)
                        or (ncr.mo_id.mes_route_id._get_start_nodes()[:1] if ncr.mo_id.mes_route_id else False)
                    )
                    if trigger_node:
                        units = ncr.inspection_id.unit_ids if ncr.inspection_id else self.env['mes.unit']
                        if len(units) == 1:
                            repair_vals = {
                                'repair_mode': 'single_sn',
                                'mo_id': ncr.mo_id.id,
                                'product_id': ncr.product_id.id,
                                'unit_id': units.id,
                                'trigger_node_id': trigger_node.id,
                                'return_node_id': trigger_node.id,
                                'ncr_id': ncr.id,
                                'company_id': ncr.company_id.id,
                            }
                        else:
                            repair_vals = {
                                'repair_mode': 'batch',
                                'mo_id': ncr.mo_id.id,
                                'product_id': ncr.product_id.id,
                                'trigger_node_id': trigger_node.id,
                                'return_node_id': trigger_node.id,
                                'qty_ng': ncr.defect_qty,
                                'ncr_id': ncr.id,
                                'origin_report_id': ncr.inspection_id.report_id.id if ncr.inspection_id and ncr.inspection_id.report_id else False,
                                'company_id': ncr.company_id.id,
                            }
                        repair = self.env['mes.repair.order'].create(repair_vals)
                        ncr.repair_order_id = repair.id

            elif ncr.disposition == 'scrap':
                if not ncr.scrap_move_id:
                    warehouse = self.env['stock.warehouse'].search(
                        [('company_id', '=', ncr.company_id.id)], limit=1,
                    )
                    src_loc = warehouse.lot_stock_id if warehouse else self.env['stock.location'].search(
                        [('usage', '=', 'internal'), ('company_id', 'in', [ncr.company_id.id, False])], limit=1,
                    )
                    dest_loc = self.env['stock.location'].search(
                        [('usage', '=', 'inventory'), ('company_id', 'in', [ncr.company_id.id, False])],
                        order='id asc',
                        limit=1,
                    )
                    if src_loc and dest_loc:
                        scrap_move = self.env['stock.move'].create({
                            'product_id': ncr.product_id.id,
                            'product_uom_qty': ncr.defect_qty,
                            'product_uom': ncr.product_id.uom_id.id,
                            'location_id': src_loc.id,
                            'location_dest_id': dest_loc.id,
                            'origin': ncr.name,
                            'company_id': ncr.company_id.id,
                        })
                        ncr.scrap_move_id = scrap_move.id

            ncr.state = 'closed'

    def action_request_capa(self):
        for ncr in self:
            ncr.capa_requested = True
            ncr.message_post(body=_('8D CAPA requested for NCR %s.', ncr.name))

    def action_cancel(self):
        self.write({'state': 'cancelled'})
