# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class MesErpSyncBatch(models.Model):
    _name = 'mes.erp.sync.batch'
    _description = 'MES to ERP Asynchronous Summary Sync Batch'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(
        string='Batch Reference',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        index=True,
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        related='mo_id.product_id',
        store=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    sync_mode = fields.Selection(
        [
            ('partial', 'Partial Batch Progress'),
            ('complete_mo', 'Complete MO & Post Inventory'),
        ],
        string='Sync Mode',
        default='complete_mo',
        required=True,
    )
    unit_ids = fields.One2many('mes.unit', 'sync_batch_id', string='Synced Units')
    work_report_ids = fields.One2many('mes.work.report', 'sync_batch_id', string='Synced Terminal Reports')
    qty_done = fields.Float(string='Good Qty to Post', default=0.0)
    qty_scrapped = fields.Float(string='Scrapped Qty', default=0.0)
    total_machine_hours = fields.Float(string='Total Machine Hours', default=0.0)
    total_labor_hours = fields.Float(string='Total Labor Hours', default=0.0)
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('synced', 'Synced to ERP'),
            ('failed', 'Failed'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    synced_at = fields.Datetime(string='Synced At')
    error_message = fields.Text(string='Error Message')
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
                vals['name'] = self.env['ir.sequence'].next_by_code('mes.erp.sync.batch') or _('New')
        return super().create(vals_list)

    def action_collect_units(self):
        """Collect unsynced done/scrapped units or terminal batch work reports and confirmed hours for the MO."""
        for batch in self:
            if batch.state != 'draft':
                raise UserError(_('Can only collect units on a draft sync batch.'))
            unsynced_units = self.env['mes.unit'].search([
                ('mo_id', '=', batch.mo_id.id),
                ('unit_type', '!=', 'panel'),
                ('state', 'in', ('done', 'scrapped')),
                ('synced_to_erp', '=', False),
                ('sync_batch_id', '=', False),
            ])
            if unsynced_units:
                unsynced_units.write({'sync_batch_id': batch.id})

            all_units = batch.unit_ids
            done_units = all_units.filtered(lambda u: u.state == 'done')
            scrapped_units = all_units.filtered(lambda u: u.state == 'scrapped')
            qty_done = sum(u.qty or 1.0 for u in done_units)
            qty_scrapped = sum(u.qty or 1.0 for u in scrapped_units)

            has_sn_units = bool(self.env['mes.unit'].search_count([
                ('mo_id', '=', batch.mo_id.id),
                ('unit_type', '!=', 'panel'),
            ]))
            if not all_units and not has_sn_units and batch.mo_id.mes_route_id:
                terminal_nodes = batch.mo_id.mes_route_id._get_terminal_nodes()
                terminal_batch_nodes = terminal_nodes.filtered(lambda n: n.track_mode == 'batch_report')
                if terminal_batch_nodes:
                    new_reports = self.env['mes.work.report'].search([
                        ('mo_id', '=', batch.mo_id.id),
                        ('node_id', 'in', terminal_batch_nodes.ids),
                        ('state', '=', 'confirmed'),
                        ('synced_to_erp', '=', False),
                        ('sync_batch_id', '=', False),
                    ])
                    if new_reports:
                        new_reports.write({'sync_batch_id': batch.id})

            if not all_units and batch.work_report_ids:
                qty_done += sum(batch.work_report_ids.mapped('qty_good'))
                qty_scrapped += sum(batch.work_report_ids.mapped('qty_scrap'))

            reports = self.env['mes.work.report'].search([
                ('mo_id', '=', batch.mo_id.id),
                ('state', '=', 'confirmed'),
            ])
            batch.write({
                'qty_done': qty_done,
                'qty_scrapped': qty_scrapped,
                'total_machine_hours': sum(reports.mapped('machine_hours')),
                'total_labor_hours': sum(reports.mapped('labor_hours')),
            })

    def action_sync_to_erp(self):
        """Batch-post aggregated MES completion and consumption back to Odoo mrp.production."""
        for batch in self:
            if batch.state == 'synced':
                continue
            if not batch.unit_ids and not batch.work_report_ids and batch.qty_done <= 0 and batch.qty_scrapped <= 0:
                batch.action_collect_units()
            if batch.qty_done <= 0 and batch.qty_scrapped <= 0:
                raise UserError(_('Sync batch %s has no completed or scrapped units to post.', batch.name))

            mo = batch.mo_id
            if mo.state == 'cancel':
                raise UserError(_('Manufacturing Order %s is cancelled.', mo.name))
            if mo.state == 'done':
                raise UserError(_('Manufacturing Order %s is already done.', mo.name))

            if mo.state == 'draft':
                mo.action_confirm()

            # Check no_block batch nodes before completing MO
            if batch.sync_mode == 'complete_mo' or (mo.qty_producing + batch.qty_done) >= mo.product_qty:
                mo._check_mes_no_block_nodes_complete()

            if batch.qty_done > 0:
                new_producing = min(mo.product_qty, mo.qty_producing + batch.qty_done)
                mo.qty_producing = new_producing
                mo.set_qty_producing()
                # Mark raw material moves as picked so button_mark_done posts consumption cleanly
                for move in mo.move_raw_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                    if not move.picked:
                        move.picked = True
                if batch.sync_mode == 'complete_mo':
                    mo.with_context(skip_backorder=True, skip_consumption=True).button_mark_done()

            batch.unit_ids.write({'synced_to_erp': True})
            batch.work_report_ids.write({'synced_to_erp': True})
            batch.write({
                'state': 'synced',
                'synced_at': fields.Datetime.now(),
                'error_message': False,
            })

    @api.model
    def _cron_auto_sync_to_erp(self):
        """Scheduled job: auto-sync unsynced completed/scrapped MES units or terminal reports to ERP.

        Scans open MOs bound to an MES route, aggregates unsynced done/scrapped units,
        chooses sync_mode ('partial' below order qty, 'complete_mo' at/above it), and
        isolates each MO failure in a savepoint so one broken order never blocks the rest.
        """
        open_mos = self.env['mrp.production'].search([
            ('state', 'not in', ('done', 'cancel')),
            ('mes_route_id', '!=', False),
        ])
        for mo in open_mos:
            try:
                with self.env.cr.savepoint():
                    unsynced_units = self.env['mes.unit'].search([
                        ('mo_id', '=', mo.id),
                        ('unit_type', '!=', 'panel'),
                        ('state', 'in', ('done', 'scrapped')),
                        ('synced_to_erp', '=', False),
                        ('sync_batch_id', '=', False),
                    ])
                    unsynced_reports = self.env['mes.work.report']
                    if not unsynced_units:
                        has_sn_units = bool(self.env['mes.unit'].search_count([
                            ('mo_id', '=', mo.id),
                            ('unit_type', '!=', 'panel'),
                        ]))
                        if not has_sn_units and mo.mes_route_id:
                            terminal_batch_nodes = mo.mes_route_id._get_terminal_nodes().filtered(
                                lambda n: n.track_mode == 'batch_report'
                            )
                            if terminal_batch_nodes:
                                unsynced_reports = self.env['mes.work.report'].search([
                                    ('mo_id', '=', mo.id),
                                    ('node_id', 'in', terminal_batch_nodes.ids),
                                    ('state', '=', 'confirmed'),
                                    ('synced_to_erp', '=', False),
                                    ('sync_batch_id', '=', False),
                                ])
                    if not unsynced_units and not unsynced_reports:
                        continue

                    if unsynced_units:
                        all_finished_units = self.env['mes.unit'].search([
                            ('mo_id', '=', mo.id),
                            ('unit_type', '!=', 'panel'),
                            ('state', 'in', ('done', 'scrapped')),
                        ])
                        cumulative_qty = sum(u.qty or 1.0 for u in all_finished_units)
                    else:
                        terminal_batch_nodes = mo.mes_route_id._get_terminal_nodes().filtered(
                            lambda n: n.track_mode == 'batch_report'
                        )
                        all_reports = self.env['mes.work.report'].search([
                            ('mo_id', '=', mo.id),
                            ('node_id', 'in', terminal_batch_nodes.ids),
                            ('state', '=', 'confirmed'),
                        ])
                        cumulative_qty = sum(all_reports.mapped('qty_good')) + sum(all_reports.mapped('qty_scrap'))

                    sync_mode = 'complete_mo' if cumulative_qty >= mo.product_qty else 'partial'
                    batch = self.create({
                        'mo_id': mo.id,
                        'sync_mode': sync_mode,
                        'company_id': mo.company_id.id,
                    })
                    batch.action_collect_units()
                    batch.action_sync_to_erp()
            except Exception as exc:
                _logger.exception(
                    'MES auto ERP sync failed for MO %s (id=%s): %s',
                    mo.name,
                    mo.id,
                    exc,
                )
