from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare, float_is_zero


class StockPickingMeterSn(models.Model):
    """Entry button on incoming pickings: register finished-goods meter SNs.

    外购成品入库登记物料SN（unbuild-order-adaptation，2026-12-02 口径）：
    系统两种码——生产 SN（表SN，铭牌码经绑定解析）与物料SN（stock.lot），
    成品入库即表SN→物料SN 的转换点。有铭牌码的成品走本入口逐台登记
    （一台一行一 lot、码=表SN）；整批无表SN的走来料标签发一批一码。
    """

    _inherit = 'stock.picking'

    def action_open_meter_sn_register(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Register Meter SNs'),
            'res_model': 'sn.wsd.meter.sn.register',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_picking_id': self.id},
        }


class MeterSnRegister(models.TransientModel):
    """Register finished-goods meter SNs on an incoming receipt line.

    逐台扫/贴表SN → 按台拆收货行（数量恒 1、lot 名=表SN，同产品同名
    lot 复用不重建），lot 批次属性挂来源收货单与供应商——与攒托台级码
    同构（finished-goods-material-sn）。
    """

    _name = 'sn.wsd.meter.sn.register'
    _description = 'Register Finished-Goods Meter SNs'

    picking_id = fields.Many2one(
        'stock.picking', string='Receipt', required=True, readonly=True,
        check_company=True,
    )
    company_id = fields.Many2one(
        'res.company', string='Company',
        related='picking_id.company_id', store=True,
    )
    move_id = fields.Many2one(
        'stock.move', string='Operation Line', required=True,
        domain="[('picking_id', '=', picking_id),"
               " ('product_id.tracking', '=', 'lot'),"
               " ('state', 'not in', ('done', 'cancel'))]",
        check_company=True,
    )
    product_id = fields.Many2one(
        'product.product', string='Product',
        related='move_id.product_id',
    )
    sn_text = fields.Text(
        string='Meter SNs',
        required=True,
        help='One meter SN per line. Each line splits the operation into a '
             'quantity-1 line carrying the meter SN as its material SN lot.',
    )

    @api.onchange('picking_id')
    def _onchange_picking_id(self):
        moves = self.picking_id.move_ids.filtered(
            lambda m: m.product_id.tracking == 'lot'
            and m.state not in ('done', 'cancel'))
        self.move_id = moves[:1]

    def action_register(self):
        for wizard in self:
            move = wizard.move_id
            product = move.product_id
            picking = wizard.picking_id
            if product.tracking != 'lot':
                raise ValidationError(_(
                    'Product %(product)s is not lot tracked; register meter '
                    'SNs on a lot tracked product.', product=product.display_name))
            sns = [line.strip() for line in (wizard.sn_text or '').splitlines()
                   if line.strip()]
            if not sns:
                raise ValidationError(_('Enter at least one meter SN.'))
            duplicates = sorted({sn for sn in sns if sns.count(sn) > 1})
            if duplicates:
                raise ValidationError(_(
                    'Duplicate meter SN in input: %s', ', '.join(duplicates)))
            registered = sum(
                move.move_line_ids.filtered(lambda l: l.lot_id)
                .mapped('quantity'))
            remaining = move.product_uom_qty - registered
            if float_compare(remaining, len(sns),
                             precision_rounding=product.uom_id.rounding) < 0:
                raise ValidationError(_(
                    'Only %(remaining)s unit(s) left to register on '
                    '%(move)s.', remaining=remaining, move=move.display_name))

            # 把待登记台数从无码行里抠出来，再按台建带码行
            to_carve = float(len(sns))
            for line in move.move_line_ids.filtered(lambda l: not l.lot_id):
                if float_is_zero(to_carve, precision_rounding=product.uom_id.rounding):
                    break
                take = min(to_carve, line.quantity)
                if float_compare(
                        line.quantity - take, 0,
                        precision_rounding=product.uom_id.rounding) <= 0:
                    line.unlink()
                else:
                    line.quantity = line.quantity - take
                to_carve -= take

            src_line = move.move_line_ids[:1]
            for sn in sns:
                lot = self.env['stock.lot'].search([
                    ('name', '=', sn),
                    ('product_id', '=', product.id),
                    '|', ('company_id', '=', False),
                    ('company_id', '=', picking.company_id.id),
                ], limit=1)
                if not lot:
                    lot = self.env['stock.lot'].create({
                        'name': sn,
                        'product_id': product.id,
                        'company_id': picking.company_id.id,
                        'arrival_batch_no': fields.Date.context_today(
                            self).strftime('%Y%m%d'),
                        'supplier_code': picking.partner_id.ref,
                        'supplier_name': picking.partner_id.name,
                        'initial_quantity': 1,
                        'source_picking_id': picking.id,
                    })
                self.env['stock.move.line'].create({
                    'move_id': move.id,
                    'picking_id': picking.id,
                    'product_id': product.id,
                    'product_uom_id': move.product_uom.id,
                    'quantity': 1,
                    'quantity_product_uom': 1,
                    'lot_id': lot.id,
                    'lot_name': lot.name,
                    'location_id': (src_line.location_id or move.location_id).id,
                    'location_dest_id': (src_line.location_dest_id
                                         or move.location_dest_id).id,
                    'company_id': picking.company_id.id,
                })
        return {'type': 'ir.actions.client',
                'tag': 'sn_wsd_stock.refresh_current_view'}
