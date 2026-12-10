# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, models
from odoo.exceptions import UserError


class MesUnit(models.Model):
    _inherit = 'mes.unit'

    # ------------------------------------------------------------------
    # Guards (shared by the clearing kernel and the PDA/wizard preview)
    # ------------------------------------------------------------------

    def _get_clear_pass_block_reason(self):
        """Return False when the unit's execution trace may be cleared,
        otherwise a short English reason shown in preview rows / errors."""
        self.ensure_one()
        if not self.mo_id or self.mo_id.state in ('done', 'cancel'):
            return _('No active manufacturing order (missing or done/cancelled).')
        if self.synced_to_erp:
            return _('Already synced to ERP.')
        if self.pass_log_ids.filtered('reported'):
            return _('Already reported on a work report.')
        if self.is_frozen or self.state == 'hold':
            return _('Frozen or on quality hold; unfreeze / release it first.')
        return False

    # ------------------------------------------------------------------
    # Clearing kernel
    # ------------------------------------------------------------------

    def action_clear_pass_records(self):
        """Wipe the shopfloor execution trace of these units and unlock their
        MO-override route nodes for parameter changes and re-testing.

        Deletes the units' repair orders, test records (their test items
        cascade along) and pass logs, then resets the unit back to ``new`` at
        no node. One ``mes.clear.log`` audit row is appended per cleared unit.

        Units failing a guard are skipped (reported in the result dict); when
        every unit is blocked the whole call raises (and rolls back).
        """
        if not self.env.user.has_group('mes_core.mes_core_group_manager'):
            raise UserError(_('Only MES Managers / Engineers are allowed to clear pass records.'))

        cleared, skipped = [], []
        blocked_units = self.env['mes.unit']
        for unit in self:
            reason = unit._get_clear_pass_block_reason()
            if reason:
                skipped.append({'sn': unit.sn, 'reason': reason})
                blocked_units |= unit
        to_clear = (self - blocked_units)
        if not to_clear:
            raise UserError(_(
                'No serial number can be cleared:\n%(details)s',
                details='\n'.join('- %(sn)s: %(reason)s' % row for row in skipped),
            ))

        # Snapshot the per-unit counts before deletion for the audit log.
        counts = {
            unit.id: (
                len(unit.repair_order_ids),
                len(unit.test_record_ids),
                len(unit.pass_log_ids),
            )
            for unit in to_clear
        }

        units = to_clear.sudo()
        # 1. repair orders first: their trigger/return node ids are one of the
        #    seven data sources keeping MO-override route nodes locked.
        self.env['mes.repair.order'].sudo().search([('unit_id', 'in', units.ids)]).unlink()
        # 2. test records before pass logs: mes.test.record.pass_log_id is
        #    ondelete='set null', so deleting pass logs alone would leave the
        #    test records (and the lock) behind. mes.test.item rows cascade
        #    with their record (test_record_id ondelete='cascade').
        self.env['mes.test.record'].sudo().search([('unit_id', 'in', units.ids)]).unlink()
        # 3. append-only pass logs.
        self.env['mes.pass.log'].sudo().search([('unit_id', 'in', units.ids)]).unlink()
        # 4. reset the unit itself; repair_count is deliberately kept.
        units.write({
            'state': 'new',
            'current_node_id': False,
            'return_node_id': False,
        })

        # mes.route.node.is_locked is a non-stored compute fed by SQL
        # aggregates (_get_executed_node_ids_by_mo): drop the cached values so
        # freshly unlocked nodes read as unlocked within this same
        # transaction / request.
        self.env['mes.route.node'].invalidate_model(['is_locked'])

        ClearLog = self.env['mes.clear.log'].sudo()
        for unit in to_clear:
            repair_n, test_n, pass_n = counts[unit.id]
            ClearLog.create({
                'user_id': self.env.user.id,
                'mo_id': unit.mo_id.id,
                'unit_count': 1,
                'repair_order_count': repair_n,
                'test_record_count': test_n,
                'pass_log_count': pass_n,
                'sn_snapshot': unit.sn,
                'company_id': unit.company_id.id,
            })
            cleared.append(unit.sn)

        return {'cleared': cleared, 'skipped': skipped}

    # ------------------------------------------------------------------
    # Preview (PDA / wizard dry-run, no write)
    # ------------------------------------------------------------------

    @api.model
    def pda_preview_clear(self, sn):
        """Read-only preview of what action_clear_pass_records would remove
        for a single scanned SN, and why it may be blocked."""
        clean = (sn or '').strip()
        unit = self._find_unit_by_barcode(clean)
        if not unit:
            return {
                'found': False,
                'sn': clean,
                'unit_id': False,
                'state': False,
                'mo_name': False,
                'mo_state': False,
                'counts': {'repair': 0, 'test_record': 0, 'pass_log': 0},
                'blocked_reason': _('Serial number %s does not exist.', clean),
            }
        return {
            'found': True,
            'sn': unit.sn,
            'unit_id': unit.id,
            'state': unit.state,
            'mo_name': unit.mo_id.name,
            'mo_state': unit.mo_id.state,
            'counts': {
                'repair': len(unit.repair_order_ids),
                'test_record': len(unit.test_record_ids),
                'pass_log': len(unit.pass_log_ids),
            },
            'blocked_reason': unit._get_clear_pass_block_reason(),
        }
