# Part of Odoo. See LICENSE file for full copyright and licensing details.

from collections import OrderedDict

from odoo import models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _mes_merge_store_pickings(self):
        """Merge MES finished-goods receipts into one transfer per operation group.

        Pickings are only merged when they share the operation type, source and
        destination locations, company and workshop: receipts of different
        workshops never land on one transfer. Pickings carrying a done move are
        left untouched so the merge never hides a posted operation.
        """
        merged = self.env['stock.picking']
        groups = OrderedDict()
        for picking in self:
            workshop_id = (
                picking.sn_workshop_id.id
                if 'sn_workshop_id' in picking._fields else False
            )
            key = (
                picking.picking_type_id.id,
                picking.location_id.id,
                picking.location_dest_id.id,
                picking.company_id.id,
                workshop_id,
            )
            groups.setdefault(key, self.env['stock.picking'])
            groups[key] |= picking
        for group in groups.values():
            target = group[0]
            others = group - target
            if not others:
                merged |= target
                continue
            if any(other.move_ids.filtered(lambda move: move.state == 'done') for other in others):
                merged |= group
                continue
            origins = [origin.strip() for origin in (target.origin or '').split(',') if origin.strip()]
            for picking in others:
                picking.move_ids.write({'picking_id': target.id})
                picking.move_line_ids.write({'picking_id': target.id})
                for origin in (picking.origin or '').split(','):
                    origin = origin.strip()
                    if origin and origin not in origins:
                        origins.append(origin)
            target.origin = ', '.join(origins)
            others.unlink()
            merged |= target
        return merged
