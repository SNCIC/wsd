# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ResPartner(models.Model):
    _inherit = 'res.partner'

    mes_subcon_enabled = fields.Boolean(
        string='MES Subcontract Reel Tracking',
        default=False,
        help='Opt-in: automatically track issued reels/lots in MES Subcontractor Reel Ledger.',
    )
    mes_subcon_iqc_required = fields.Boolean(
        string='Require Subcontract Receipt IQC',
        default=False,
        help='Opt-in: automatically trigger IQC inspection and block putaway on subcontract receipts.',
    )
    mes_subcon_loss_rate = fields.Float(
        string='Contract Allowed Loss Rate (%)',
        default=0.3,
        help='Default allowed material loss rate (%) for subcontracting BOM backflush.',
    )
    mes_subcon_auto_backflush = fields.Boolean(
        string='Auto-Prepare Backflush on IQC Pass',
        default=False,
        help='Opt-in: automatically create and calculate a loss backflush order when subcontract receipt IQC passes.',
    )
    mes_subcon_reel_count = fields.Integer(
        string='Subcon Reels',
        compute='_compute_mes_subcon_reel_count',
    )

    def _compute_mes_subcon_reel_count(self):
        counts = self.env['mes.subcon.reel']._read_group(
            [('partner_id', 'in', self.ids)],
            ['partner_id'],
            ['__count'],
        )
        mapped = {partner.id: count for partner, count in counts}
        for partner in self:
            partner.mes_subcon_reel_count = mapped.get(partner.id, 0)

    def action_create_subcon_location(self):
        """Create a dedicated virtual subcontracting stock location for this subcontractor."""
        self.ensure_one()
        company = self.company_id or self.env.company
        if self.with_company(company).property_stock_subcontractor:
            return self.with_company(company).property_stock_subcontractor
        parent_loc = company.subcontracting_location_id
        if not parent_loc:
            raise UserError(_('Company %s has no subcontracting root location configured.', company.name))
        loc = self.env['stock.location'].create({
            'name': self.name,
            'usage': 'internal',
            'location_id': parent_loc.id,
            'company_id': company.id,
        })
        self.with_company(company).property_stock_subcontractor = loc.id
        return loc

    def action_view_subcon_reels(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Subcontractor Reels - %s', self.name),
            'res_model': 'mes.subcon.reel',
            'view_mode': 'list,form',
            'domain': [('partner_id', '=', self.id)],
            'context': {'default_partner_id': self.id},
        }


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    mes_subcon_loss_rate = fields.Float(
        string='Allowed Loss Rate (%)',
        default=0.3,
        help='Standard allowed material loss rate (%) for subcontracting BOM backflush.',
    )
    mes_subcon_iqc_required = fields.Boolean(
        string='Require Subcontract Receipt IQC',
        default=False,
        help='Opt-in: require IQC inspection on subcontract receipts using this BOM.',
    )


class MrpBomLine(models.Model):
    _inherit = 'mrp.bom.line'

    mes_subcon_loss_rate = fields.Float(
        string='Component Loss Rate (%)',
        default=0.0,
        help='Component-specific allowed loss rate (%). Leave 0 to inherit from BOM or subcontractor.',
    )


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    mes_is_subcon_receipt = fields.Boolean(
        string='MES Subcontract Receipt',
        default=False,
        help='Marks an incoming transfer as a subcontracting receipt for MES IQC and backflush.',
    )
    mes_subcon_iqc_triggered = fields.Boolean(
        string='Subcon IQC Triggered',
        default=False,
        copy=False,
    )
    mes_subcon_reel_ids = fields.One2many(
        'mes.subcon.reel',
        'picking_id',
        string='Subcon Reel Entries',
    )
    mes_subcon_backflush_ids = fields.One2many(
        'mes.subcon.backflush',
        'picking_id',
        string='Subcon Backflushes',
    )

    def _is_mes_subcon_receipt(self):
        self.ensure_one()
        return self.picking_type_code == 'incoming' and (
            self._is_subcontract() or self.mes_is_subcon_receipt
        )

    def _needs_mes_subcon_iqc(self):
        self.ensure_one()
        if not self._is_mes_subcon_receipt():
            return False
        if self.partner_id and self.partner_id.mes_subcon_iqc_required:
            return True
        for move in self.move_ids:
            if not move.product_id:
                continue
            bom = self.env['mrp.bom']._bom_subcontract_find(
                move.product_id,
                company_id=self.company_id.id,
                subcontractor=self.partner_id,
            )
            if bom and bom.mes_subcon_iqc_required:
                return True
        return False

    def action_trigger_subcon_iqc(self):
        """Trigger mes_qms IQC inspection(s) for a subcontract receipt and enforce putaway gate."""
        created = self.env['qms.inspection']
        for picking in self:
            if picking.mes_subcon_iqc_triggered and picking.qms_inspection_ids.filtered(lambda i: i.stage == 'iqc'):
                continue
            insp = picking.action_create_iqc_inspection()
            if insp:
                picking.mes_subcon_iqc_triggered = True
                created |= insp
        return created

    def action_confirm(self):
        res = super().action_confirm()
        for picking in self:
            if picking._needs_mes_subcon_iqc() and not picking.mes_subcon_iqc_triggered:
                picking.action_trigger_subcon_iqc()
        return res

    def button_validate(self):
        for picking in self:
            if picking._needs_mes_subcon_iqc() and picking.qms_iqc_state != 'passed':
                raise UserError(_(
                    'Subcontract receipt %(pick)s is blocked by IQC gate (status: %(state)s). '
                    'Complete IQC inspection before putaway.',
                    pick=picking.name,
                    state=picking.qms_iqc_state,
                ))
        return super().button_validate()

    def _action_done(self):
        res = super()._action_done()
        for picking in self:
            if (
                picking.picking_type_code == 'internal'
                and picking.location_dest_id.is_subcontract()
                and picking.partner_id
                and picking.partner_id.mes_subcon_enabled
            ):
                picking.action_record_subcon_reels()
        return res

    def action_record_subcon_reels(self):
        """Record issued reels/lots into mes.subcon.reel from a subcontractor resupply transfer."""
        created = self.env['mes.subcon.reel']
        for picking in self:
            if picking.mes_subcon_reel_ids:
                continue
            partner = picking.partner_id
            if not partner:
                partner = picking.location_dest_id.subcontractor_ids[:1]
            if not partner:
                continue
            source_po = self.env['purchase.order']
            if hasattr(picking, '_get_subcontracting_source_purchase'):
                source_po = picking._get_subcontracting_source_purchase()[:1]

            vals_list = []
            if picking.move_line_ids:
                for ml in picking.move_line_ids:
                    qty = ml.quantity or ml.move_id.product_uom_qty
                    if qty <= 0 or not ml.product_id:
                        continue
                    vals_list.append({
                        'partner_id': partner.id,
                        'location_id': ml.location_dest_id.id,
                        'purchase_id': source_po.id if source_po else False,
                        'picking_id': picking.id,
                        'product_id': ml.product_id.id,
                        'lot_id': ml.lot_id.id if ml.lot_id else False,
                        'reel_code': ml.lot_id.name if ml.lot_id else f'{picking.name}-{ml.product_id.default_code or ml.product_id.id}',
                        'qty_issued': qty,
                        'unit_price': ml.product_id.standard_price,
                        'company_id': picking.company_id.id,
                    })
            else:
                for move in picking.move_ids:
                    qty = move.quantity or move.product_uom_qty
                    if qty <= 0 or not move.product_id:
                        continue
                    vals_list.append({
                        'partner_id': partner.id,
                        'location_id': move.location_dest_id.id,
                        'purchase_id': source_po.id if source_po else False,
                        'picking_id': picking.id,
                        'product_id': move.product_id.id,
                        'reel_code': f'{picking.name}-{move.product_id.default_code or move.product_id.id}',
                        'qty_issued': qty,
                        'unit_price': move.product_id.standard_price,
                        'company_id': picking.company_id.id,
                    })
            if vals_list:
                created |= self.env['mes.subcon.reel'].create(vals_list)
        return created

    def action_create_subcon_backflush(self):
        """Create and calculate subcontract loss backflush order(s) for incoming subcontract moves."""
        created = self.env['mes.subcon.backflush']
        for picking in self:
            if not picking.partner_id:
                raise UserError(_('Subcontractor partner is required on transfer %s.', picking.name))
            for move in picking.move_ids:
                if not move.product_id:
                    continue
                bom = self.env['mrp.bom']._bom_subcontract_find(
                    move.product_id,
                    company_id=picking.company_id.id,
                    subcontractor=picking.partner_id,
                )
                if not bom:
                    continue
                qty = move.quantity or move.product_uom_qty or 1.0
                po = move.purchase_line_id.order_id if hasattr(move, 'purchase_line_id') and move.purchase_line_id else False
                bf = self.env['mes.subcon.backflush'].create({
                    'partner_id': picking.partner_id.id,
                    'picking_id': picking.id,
                    'purchase_id': po.id if po else False,
                    'product_id': move.product_id.id,
                    'bom_id': bom.id,
                    'received_qty': qty,
                    'good_qty': qty,
                    'company_id': picking.company_id.id,
                })
                bf.action_compute_lines()
                created |= bf
        return created


class QmsInspection(models.Model):
    _inherit = 'qms.inspection'

    def _on_inspection_completed(self):
        res = super()._on_inspection_completed()
        if (
            self.stage == 'iqc'
            and self.result == 'pass'
            and self.picking_id
            and self.picking_id._is_mes_subcon_receipt()
            and self.picking_id.partner_id.mes_subcon_auto_backflush
            and not self.picking_id.mes_subcon_backflush_ids
        ):
            self.picking_id.action_create_subcon_backflush()
        return res
