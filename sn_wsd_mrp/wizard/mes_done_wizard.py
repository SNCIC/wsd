# -*- coding: utf-8 -*-
"""Completion wizard (完工入库向导) for MES orders."""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class MesDoneWizard(models.TransientModel):
    _name = 'sn.wsd.mes.done.wizard'
    _description = 'MES Order Completion Wizard'

    mes_order_id = fields.Many2one(
        'sn.wsd.mes.order', string='制令单', required=True, readonly=True,
    )
    output_qty = fields.Float(
        string='产出数量', related='mes_order_id.x_output_qty', readonly=True,
    )
    done_qty = fields.Float(
        string='已完工数量', related='mes_order_id.x_done_qty', readonly=True,
    )
    remaining_qty = fields.Float(
        string='Remaining Quantity', compute='_compute_remaining_qty',
        help='Output quantity minus done quantity: how many units still '
             'need to be received to close the order.',
    )
    qty = fields.Float(string='本次完工数量', required=True)
    destination = fields.Selection(
        [('stock', '成品库（待仓库验证）'),
         ('lineside', '车间线边仓（直接验证）')],
        string='入库去向', required=True, default='stock',
    )
    workshop_id = fields.Many2one(
        'sn.mrp.workshop', string='入库车间',
        domain="[('component_location_id', '!=', False)]",
        help='Line-side workshop for the receipt destination. Only workshops '
             'of the order warehouse are offered.',
    )
    print_labels = fields.Boolean(
        string='完成后打印物料标签', default=True,
        help='Generate the material SN batches when the receipt is created and '
             'print the labels right away, so the operator does not have to '
             'open the receipt and print from there. Printing failures never '
             'block the completion.',
    )
    available_workshop_ids = fields.Many2many(
        'sn.mrp.workshop', string='可选车间', compute='_compute_available_workshops',
    )

    def _order_warehouse(self):
        self.ensure_one()
        return self.mes_order_id.production_id.picking_type_id.warehouse_id

    @api.depends('output_qty', 'done_qty')
    def _compute_remaining_qty(self):
        for wizard in self:
            wizard.remaining_qty = wizard.output_qty - wizard.done_qty

    @api.depends('mes_order_id')
    def _compute_available_workshops(self):
        Workshop = self.env['sn.mrp.workshop']
        for wizard in self:
            warehouse = wizard._order_warehouse()
            workshops = Workshop.search([
                ('component_location_id', '!=', False),
                ('company_id', '=', wizard.mes_order_id.company_id.id),
            ]).filtered(
                lambda ws: ws.component_location_id.warehouse_id == warehouse)
            wizard.available_workshop_ids = workshops

    @api.onchange('destination')
    def _onchange_destination(self):
        if self.destination != 'lineside' and self.workshop_id:
            self.workshop_id = False

    @api.constrains('qty', 'destination', 'workshop_id')
    def _check(self):
        for wizard in self:
            if wizard.qty <= 0:
                raise ValidationError(_('The completion quantity must be positive.'))
            if wizard.destination == 'lineside' and not wizard.workshop_id:
                raise ValidationError(_(
                    'Select a workshop for a line-side completion.'))

    def action_confirm(self):
        picking = self.env['stock.picking']
        for wizard in self:
            picking = wizard.mes_order_id.action_complete(
                wizard.qty, wizard.destination, workshop=wizard.workshop_id,
                print_labels=wizard.print_labels) or picking
        # 勾了「完成后打印物料标签」：建单时码已生成，直接下发打印，
        # 操作者不必再进收货单。打印是外部设备动作——失败只提示、不回滚
        # 已完成的完工入库（否则打印机离线会把生产堵死）。
        if self.print_labels and picking:
            try:
                return picking.action_print_finished_material_labels()
            except Exception:  # noqa: BLE001 - printing must not block
                _logger.exception(
                    'Material label printing failed for receipt %s',
                    picking.name)
                return {
                    'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'type': 'warning',
                        'title': _('Labels Not Printed'),
                        'message': _(
                            'Completion succeeded but the labels could not be '
                            'printed. Open receipt %(picking)s and use '
                            '"Print Material Labels" to retry.',
                            picking=picking.name),
                        'next': {'type': 'ir.actions.act_window_close'},
                    },
                }
        return {'type': 'ir.actions.act_window_close'}
