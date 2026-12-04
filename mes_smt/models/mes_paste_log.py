# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class MesPasteLog(models.Model):
    _name = 'mes.paste.log'
    _description = 'MES Solder Paste Lifecycle Log'
    _order = 'timestamp desc, id desc'
    _check_company_auto = True

    lot_id = fields.Many2one(
        'stock.lot',
        string='Solder Paste Lot',
        required=True,
        ondelete='cascade',
        index=True,
    )
    action = fields.Selection(
        [
            ('thaw_start', 'Thaw Start'),
            ('mix_start', 'Mix Start'),
            ('mix_end', 'Mix Complete'),
            ('open_use', 'Open & Load'),
            ('replenish', 'Replenish'),
            ('return_fridge', 'Return to Fridge'),
            ('exhaust', 'Exhausted / Unload'),
            ('scrap', 'Scrap'),
        ],
        string='Action',
        required=True,
        index=True,
    )
    mo_id = fields.Many2one('mrp.production', string='Manufacturing Order', check_company=True)
    workcenter_id = fields.Many2one('mrp.workcenter', string='Work Center', check_company=True)
    operator_id = fields.Many2one(
        'res.users',
        string='Operator',
        default=lambda self: self.env.user,
    )
    temperature = fields.Float(string='Ambient Temp (C)')
    timestamp = fields.Datetime(
        string='Timestamp',
        default=fields.Datetime.now,
        required=True,
        index=True,
    )
    note = fields.Char(string='Note')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    # =========================================================================
    # Shopfloor PDA (Solder Paste App) RPC API
    # =========================================================================

    @api.model
    def _serialize_paste_lot(self, lot, now):
        """Serialize one solder paste lot with real-time countdowns for the PDA."""
        thaw_elapsed_min = 0.0
        thaw_remaining_min = 0.0
        mix_remaining_min = 0.0
        open_remaining_min = 0.0
        is_expired = False

        if lot.paste_state == 'thawing' and lot.thaw_start_at:
            thaw_elapsed_min = (now - lot.thaw_start_at).total_seconds() / 60.0
            thaw_remaining_min = max(lot.min_thaw_hours * 60.0 - thaw_elapsed_min, 0.0)
            if lot.max_thaw_hours > 0 and thaw_elapsed_min > lot.max_thaw_hours * 60.0:
                is_expired = True
        elif lot.paste_state == 'mixing' and lot.mix_start_at and not lot.mix_end_at:
            mix_elapsed = (now - lot.mix_start_at).total_seconds() / 60.0
            mix_remaining_min = max(lot.min_mix_minutes - mix_elapsed, 0.0)
        elif lot.paste_state == 'in_use' and lot.open_expire_at:
            open_remaining_min = (lot.open_expire_at - now).total_seconds() / 60.0
            if open_remaining_min <= 0:
                is_expired = True
                open_remaining_min = 0.0

        return {
            'id': lot.id,
            'name': lot.name,
            'product_name': lot.product_id.display_name,
            'paste_state': lot.paste_state,
            'thaw_count': lot.thaw_count,
            'max_thaw_count': lot.max_thaw_count,
            'min_thaw_hours': lot.min_thaw_hours,
            'max_thaw_hours': lot.max_thaw_hours,
            'min_mix_minutes': lot.min_mix_minutes,
            'max_open_hours': lot.max_open_hours,
            'mix_done': bool(lot.mix_end_at),
            'thaw_elapsed_min': round(thaw_elapsed_min, 1),
            'thaw_remaining_min': round(thaw_remaining_min, 1),
            'mix_remaining_min': round(mix_remaining_min, 1),
            'open_remaining_min': round(open_remaining_min, 1),
            'is_expired': is_expired,
        }

    @api.model
    def pda_get_paste_context(self):
        """Return active MOs, stations, and solder paste lots with real-time countdowns for PDA."""
        now = fields.Datetime.now()
        mos = self.env['mrp.production'].search(
            [('state', 'not in', ('done', 'cancel'))],
            order='id desc',
            limit=80,
        )
        wcs = self.env['mrp.workcenter'].search(
            [('wc_type', 'in', ('station', 'line'))],
            order='sequence, id',
        )
        paste_lots = self.env['stock.lot'].search(
            [('is_solder_paste', '=', True), ('paste_state', 'not in', ('exhausted', 'scrapped'))],
            order='write_date desc, id desc',
            limit=80,
        )
        return {
            'mos': [
                {'id': m.id, 'name': m.name, 'product_name': m.product_id.display_name}
                for m in mos
            ],
            'workcenters': [
                {'id': w.id, 'name': w.name, 'station_code': w.station_code or '', 'current_mo_id': w.current_mo_id.id or 0}
                for w in wcs
            ],
            'paste_lots': [self._serialize_paste_lot(l, now) for l in paste_lots],
        }

    @api.model
    def pda_execute_paste_action(self, lot_ref, action, mo_ref=False, workcenter_ref=False, temperature=False, note=False):
        """Execute solder paste lifecycle action from PDA with full poka-yoke."""
        lot_model = self.env['stock.lot']
        if isinstance(lot_ref, int) and lot_ref > 0:
            lot = lot_model.browse(lot_ref).exists()
        else:
            token = (str(lot_ref or '')).strip()
            lot = lot_model.search([('name', '=ilike', token)], limit=1) if token else lot_model.browse()
        if not lot:
            raise UserError(_('Solder paste lot "%s" not found.', lot_ref))
        if not lot.is_solder_paste:
            raise UserError(_('Lot "%s" is not configured as solder paste.', lot.name))

        now = fields.Datetime.now()
        temp = float(temperature or 0.0)
        if action == 'thaw_start':
            lot.action_paste_start_thaw(temperature=temp, now=now)
        elif action == 'mix_start':
            lot.action_paste_start_mix(temperature=temp, now=now)
        elif action == 'mix_end':
            lot.action_paste_finish_mix(temperature=temp, now=now)
        elif action == 'open_use':
            mo = self.env['mrp.production'].browse(int(mo_ref)).exists() if mo_ref else self.env['mrp.production']
            wc = self.env['mrp.workcenter'].browse(int(workcenter_ref)).exists() if workcenter_ref else self.env['mrp.workcenter']
            if not mo or not wc:
                raise UserError(_('Manufacturing Order and Work Center are required to open and load solder paste.'))
            lot.action_paste_open_use(mo=mo, workcenter=wc, temperature=temp, now=now)
        elif action == 'return_fridge':
            lot.action_paste_return_fridge(temperature=temp, now=now)
        elif action == 'scrap':
            lot.write({'paste_state': 'scrapped'})
            lot._unload_active_paste_feeds(now=now)
            lot._log_paste_action('scrap', temperature=temp, note=note or _('Scrapped from PDA'), now=now)
        else:
            raise UserError(_('Unsupported solder paste action: %s', action))

        return self._serialize_paste_lot(lot, now)
