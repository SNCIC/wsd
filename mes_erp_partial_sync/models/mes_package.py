# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Route box/pallet scan receipt directly through mrp.production._mes_post_manual_receipt."""

from odoo import _, models
from odoo.exceptions import UserError


class MesPackage(models.Model):
    _inherit = 'mes.package'

    def action_pallet_receive_to_erp(self, auto_validate_store=False):
        """Receive all units bound to this box/pallet directly on their MO without mes.erp.sync.batch."""
        self.ensure_one()
        if self.synced_to_erp:
            raise UserError(_('Package %s has already been received into ERP.', self.code))
        units = self._get_all_units()
        if not units:
            raise UserError(_('Package %s contains no units to receive.', self.code))
        mos = units.mapped('mo_id')
        if len(mos) != 1:
            raise UserError(_(
                'Package %s units must belong to a single Manufacturing Order.',
                self.code,
            ))
        mo = mos[0]
        if self.mo_id and self.mo_id != mo:
            raise UserError(_(
                'Package %(pkg)s is assigned to %(pkg_mo)s, but its units belong to %(unit_mo)s.',
                pkg=self.code,
                pkg_mo=self.mo_id.name,
                unit_mo=mo.name,
            ))

        new_pickings = mo._mes_post_manual_receipt(
            unit_ids=units,
            package_id=self,
            auto_validate_store=auto_validate_store,
        )
        lot_names = [(u.external_sn or u.sn or '').strip() for u in units]
        pending_store = new_pickings.filtered(lambda p: p.state not in ('done', 'cancel'))
        return {
            'package_id': self.id,
            'package_code': self.code,
            'mo_id': mo.id,
            'mo_name': mo.name,
            'sync_batch_id': False,
            'lot_names': lot_names,
            'unit_count': len(units),
            'pending_store_picking_ids': pending_store.ids,
            'store_picking_ids': new_pickings.ids,
            'store_validated': not bool(pending_store),
        }
