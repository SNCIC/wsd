# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockMove(models.Model):
    _inherit = 'stock.move'

    sn_iqc_inspect_qty = fields.Integer(
        string='Qty to Inspect',
        compute='_compute_sn_iqc_inspect_qty',
        help='Sample size the incoming inspection requires for this material.',
    )

    @api.depends('picking_id.qms_inspection_ids',
                 'picking_id.qms_inspection_ids.sample_qty', 'product_id')
    def _compute_sn_iqc_inspect_qty(self):
        for move in self:
            inspections = move.picking_id.qms_inspection_ids.filtered(
                lambda inspection: inspection.stage == 'iqc'
                and inspection.product_id == move.product_id)
            move.sn_iqc_inspect_qty = max(
                inspections.mapped('sample_qty') or [0])

    def action_create_iqc_inspection(self):
        self.ensure_one()
        picking = self.picking_id
        if not picking._sn_iqc_is_control_picking():
            return False
        if not picking._sn_iqc_spec_for_product(self.product_id):
            raise UserError(_(
                'No effective incoming inspection spec matches %s.',
                self.product_id.display_name,
            ))
        picking.action_create_iqc_inspection()
        inspection = picking.qms_inspection_ids.filtered(
            lambda record: record.stage == 'iqc'
            and record.product_id == self.product_id)[:1]
        return inspection.action_open_form() if inspection else False


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    sn_iqc_inspect_qty = fields.Integer(
        string='Qty to Inspect',
        compute='_compute_sn_iqc_inspect_qty',
        help='Sample size the incoming inspection requires for this material.',
    )

    @api.depends('picking_id.qms_inspection_ids',
                 'picking_id.qms_inspection_ids.sample_qty', 'product_id')
    def _compute_sn_iqc_inspect_qty(self):
        for line in self:
            inspections = line.picking_id.qms_inspection_ids.filtered(
                lambda inspection: inspection.stage == 'iqc'
                and inspection.product_id == line.product_id)
            line.sn_iqc_inspect_qty = max(
                inspections.mapped('sample_qty') or [0])

    def action_create_iqc_inspection(self):
        self.ensure_one()
        return self.move_id.action_create_iqc_inspection()
