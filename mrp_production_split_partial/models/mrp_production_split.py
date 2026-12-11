# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo import Command


class MrpProductionSplit(models.TransientModel):
    _inherit = 'mrp.production.split'

    allow_partial = fields.Boolean(
        "Allow Partial Split", default=True,
        help="If enabled, the total of the split details may be smaller than the "
             "quantity to produce. The remaining quantity is automatically kept "
             "on a new backorder manufacturing order.")

    @api.depends('allow_partial', 'num_splits', 'production_id')
    def _compute_details(self):
        for rec in self:
            if rec.allow_partial:
                # Partial mode: start from a single editable line instead of
                # pre-filling num_splits equally-split lines.
                commands = [Command.clear()]
                if rec.production_id:
                    qty = rec.product_qty
                    if rec.product_uom_id.compare(rec.max_batch_size, 0) > 0:
                        qty = min(rec.max_batch_size, rec.product_qty)
                    commands.append(Command.create({
                        'quantity': qty,
                        'user_id': rec.production_id.user_id.id,
                        'date': rec.production_id.date_start,
                    }))
                rec.production_detailed_vals_ids = commands
                continue
            super(MrpProductionSplit, rec)._compute_details()

    @api.depends('allow_partial', 'production_detailed_vals_ids')
    def _compute_valid_details(self):
        for wizard in self:
            wizard.valid_details = False
            if not wizard.production_detailed_vals_ids:
                continue
            total = sum(wizard.production_detailed_vals_ids.mapped('quantity'))
            if wizard.product_uom_id.compare(total, 0) <= 0:
                continue
            if wizard.allow_partial:
                wizard.valid_details = wizard.product_uom_id.compare(
                    total, wizard.product_qty) <= 0
            else:
                wizard.valid_details = wizard.product_uom_id.compare(
                    total, wizard.product_qty) == 0

    def action_split(self):
        if self.allow_partial:
            # Keep the original MO's name and the remaining quantity: pass
            # [remaining, split_1, split_2, ...] so the first amount (left on
            # the original MO) is the remaining quantity and the details go
            # to the newly created backorders.
            total = sum(self.production_detailed_vals_ids.mapped('quantity'))
            remaining = self.product_qty - total
            if self.product_uom_id.compare(remaining, 0) > 0:
                wizard = self.with_context(split_keep_original=True)
                amounts = [remaining] + [d.quantity for d in self.production_detailed_vals_ids]
                productions = wizard.production_id._split_productions(
                    {wizard.production_id: amounts})
                # productions = [original, split_1, split_2, ...]
                for production, detail in zip(productions[1:], self.production_detailed_vals_ids):
                    production.user_id = detail.user_id
                    production.date_start = detail.date
                if self.production_split_multi_id:
                    saved_id = self.production_split_multi_id.id
                    self.production_split_multi_id.production_ids = [Command.unlink(self.id)]
                    action = self.env['ir.actions.actions']._for_xml_id(
                        'mrp.action_mrp_production_split_multi')
                    action['res_id'] = saved_id
                    return action
                return True
        return super().action_split()
