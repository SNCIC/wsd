# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError


class MesManualReceiptWizard(models.TransientModel):
    _name = 'mes.manual.receipt.wizard'
    _description = 'Manual Finished Goods Receipt Wizard'

    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        required=True,
        readonly=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        related='mo_id.product_id',
        readonly=True,
    )
    tracking = fields.Selection(
        related='product_id.tracking',
        readonly=True,
    )
    product_uom_id = fields.Many2one(
        'uom.uom',
        related='mo_id.product_uom_id',
        readonly=True,
    )
    mo_product_qty = fields.Float(
        string='MO Planned Qty',
        related='mo_id.product_qty',
        readonly=True,
    )
    mo_qty_produced = fields.Float(
        string='ERP Produced Qty',
        related='mo_id.qty_produced',
        readonly=True,
    )
    mes_completed_qty = fields.Float(
        string='MES Completed Qty',
        compute='_compute_mes_quantities',
        readonly=True,
    )
    available_receipt_qty = fields.Float(
        string='Available to Receipt',
        compute='_compute_mes_quantities',
        readonly=True,
    )
    qty_to_receipt = fields.Float(
        string='Receipt Qty',
        compute='_compute_qty_to_receipt',
        readonly=True,
        help='Serial-tracked products receive all selected MES units; other '
             'trackings always receive the full MES unreceipted quantity.',
    )
    lot_name = fields.Char(
        string='Lot / Batch Name',
        help='Optional lot/batch code for lot-tracked products. Leave empty to auto-generate from mes.finished.lot sequence.',
    )
    package_ids = fields.Many2many(
        'mes.package',
        string='Box / Pallet (Quick Fill)',
        domain="[('mo_id', '=', mo_id), ('synced_to_erp', '=', False)]",
        help='Optional: select or scan boxes/pallets to automatically populate all bound MES units.',
    )
    unit_ids = fields.Many2many(
        'mes.unit',
        string='MES Units to Receipt',
        domain="[('mo_id', '=', mo_id), ('unit_type', '!=', 'panel'), ('state', '=', 'done'), ('synced_to_erp', '=', False)]",
    )

    @api.depends('mo_id')
    def _compute_mes_quantities(self):
        for wiz in self:
            if wiz.mo_id:
                wiz.mes_completed_qty = wiz.mo_id._mes_get_completed_good_qty()
                wiz.available_receipt_qty = wiz.mo_id._mes_get_unreceipted_qty()
            else:
                wiz.mes_completed_qty = 0.0
                wiz.available_receipt_qty = 0.0

    @api.depends('mo_id', 'unit_ids')
    def _compute_qty_to_receipt(self):
        for wiz in self:
            if not wiz.mo_id:
                wiz.qty_to_receipt = 0.0
            elif wiz.tracking == 'serial':
                wiz.qty_to_receipt = float(len(wiz.unit_ids))
            else:
                wiz.qty_to_receipt = wiz.mo_id._mes_get_unreceipted_qty()

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        mo_id = res.get('mo_id') or self.env.context.get('default_mo_id')
        if mo_id:
            mo = self.env['mrp.production'].browse(mo_id)
            if mo.exists():
                if mo.product_id.tracking == 'serial':
                    unsynced_units = self.env['mes.unit'].search([
                        ('mo_id', '=', mo.id),
                        ('unit_type', '!=', 'panel'),
                        ('state', '=', 'done'),
                        ('synced_to_erp', '=', False),
                    ])
                    res['unit_ids'] = [Command.set(unsynced_units.ids)]
        return res

    @api.onchange('package_ids')
    def _onchange_package_ids(self):
        """Recursively expand all units bound to selected boxes/pallets."""
        if not self.package_ids:
            return
        units = self.env['mes.unit']
        for pkg in self.package_ids:
            units |= pkg._get_all_units().filtered(
                lambda u: u.mo_id == self.mo_id and not u.synced_to_erp
            )
        self.unit_ids = [Command.set(units.ids)]

    def action_confirm_receipt(self):
        """Post the manual receipt on the MO and open the newly generated store picking."""
        self.ensure_one()
        mo = self.mo_id
        if self.tracking == 'serial':
            if not self.unit_ids:
                raise UserError(_('Please select at least one MES unit to receive.'))
            new_pickings = mo._mes_post_manual_receipt(
                unit_ids=self.unit_ids,
                package_id=self.package_ids if len(self.package_ids) == 1 else False,
            )
            if len(self.package_ids) > 1:
                (self.package_ids | self.package_ids.mapped('child_ids')).write({'synced_to_erp': True})
        else:
            if self.qty_to_receipt <= 0.0:
                raise UserError(_('Receipt quantity must be greater than zero.'))
            available = mo._mes_get_unreceipted_qty()
            if mo.product_uom_id.compare(self.qty_to_receipt, available) > 0:
                raise UserError(_(
                    'Receipt quantity (%(qty)s) exceeds MES available unreceipted quantity (%(avail)s).',
                    qty=self.qty_to_receipt,
                    avail=available,
                ))
            new_pickings = mo._mes_post_manual_receipt(
                qty_done=self.qty_to_receipt,
                lot_name=self.lot_name,
            )

        if len(new_pickings) == 1:
            return {
                'name': _('Finished Goods Receipt'),
                'type': 'ir.actions.act_window',
                'res_model': 'stock.picking',
                'res_id': new_pickings.id,
                'view_mode': 'form',
                'target': 'current',
            }
        if len(new_pickings) > 1:
            return {
                'name': _('Finished Goods Receipts'),
                'type': 'ir.actions.act_window',
                'res_model': 'stock.picking',
                'domain': [('id', 'in', new_pickings.ids)],
                'view_mode': 'list,form',
                'target': 'current',
            }
        return {'type': 'ir.actions.act_window_close'}
