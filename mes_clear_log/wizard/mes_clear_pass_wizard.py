# Part of Odoo. See LICENSE file for full copyright and licensing details.

import json
import re

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html_escape

_SN_SPLIT_RE = re.compile(r'[\s,;]+')


class MesClearPassWizard(models.TransientModel):
    """Two-step back-office wizard: pick SNs / units, preview what will be
    deleted and why some SNs are blocked, then confirm the clear."""
    _name = 'mes.clear.pass.wizard'
    _description = 'Clear Station Pass Records Wizard'

    state = fields.Selection(
        [('choose', 'Choose Targets'), ('confirm', 'Confirm Clear')],
        string='Step',
        default='choose',
        required=True,
    )
    sn_text = fields.Text(
        string='Serial Numbers',
        help='One SN per line; commas, semicolons and spaces also separate SNs.',
    )
    unit_ids = fields.Many2many(
        'mes.unit',
        string='Selected Units',
        help='Units carried over from the list/form binding action.',
    )
    preview_data = fields.Text(string='Preview Data', readonly=True)
    preview_html = fields.Html(
        string='Preview',
        compute='_compute_preview_html',
        sanitize=False,
        readonly=True,
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get('active_ids') or []
        if active_ids and self.env.context.get('active_model') == 'mes.unit':
            res['unit_ids'] = [fields.Command.set(active_ids)]
        return res

    @api.depends('preview_data')
    def _compute_preview_html(self):
        for wiz in self:
            rows = json.loads(wiz.preview_data or '[]')
            if not rows:
                wiz.preview_html = False
                continue
            parts = [
                '<table class="table table-sm mb-0">',
                '<thead><tr><th>%s</th><th>%s</th><th>%s</th>'
                '<th class="text-end">%s</th><th class="text-end">%s</th>'
                '<th class="text-end">%s</th><th>%s</th></tr></thead>' % (
                    _('SN'), _('State'), _('MO'),
                    _('Repair'), _('Test'), _('Pass Logs'), _('Result'),
                ),
                '<tbody>',
            ]
            for row in rows:
                counts = row.get('counts') or {}
                if not row.get('found'):
                    outcome = '<span class="text-danger fw-bold">%s</span>' % _('Not found')
                elif row.get('blocked_reason'):
                    outcome = '<span class="text-danger fw-bold">%s</span>' % html_escape(row['blocked_reason'])
                else:
                    outcome = '<span class="text-success fw-bold">%s</span>' % _('Ready to clear')
                parts.append(
                    '<tr><td class="fw-semibold">%s</td><td>%s</td><td>%s</td>'
                    '<td class="text-end">%s</td><td class="text-end">%s</td>'
                    '<td class="text-end">%s</td><td>%s</td></tr>' % (
                        html_escape(str(row.get('sn') or '')),
                        html_escape(str(row.get('state') or '')),
                        html_escape(str(row.get('mo_name') or '')),
                        counts.get('repair', 0),
                        counts.get('test_record', 0),
                        counts.get('pass_log', 0),
                        outcome,
                    )
                )
            parts.extend(['</tbody>', '</table>'])
            wiz.preview_html = Markup(''.join(parts))

    def _parse_sn_list(self):
        sn_list = []
        for sn in _SN_SPLIT_RE.split(self.sn_text or ''):
            sn = sn.strip()
            if sn and sn not in sn_list:
                sn_list.append(sn)
        return sn_list

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window',
            'name': _('Clear Pass Records'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def action_preview(self):
        self.ensure_one()
        rows, seen = [], set()
        for unit in self.unit_ids:
            if unit.sn not in seen:
                rows.append(self.env['mes.unit'].pda_preview_clear(unit.sn))
                seen.add(unit.sn)
        for sn in self._parse_sn_list():
            if sn not in seen:
                rows.append(self.env['mes.unit'].pda_preview_clear(sn))
                seen.add(sn)
        if not rows:
            raise UserError(_('Enter at least one serial number or select units to clear.'))
        self.write({'preview_data': json.dumps(rows), 'state': 'confirm'})
        return self._reopen()

    def action_back(self):
        self.ensure_one()
        self.write({'state': 'choose', 'preview_data': False})
        return self._reopen()

    def action_confirm(self):
        self.ensure_one()
        rows = json.loads(self.preview_data or '[]')
        unit_ids = list(dict.fromkeys(
            row['unit_id'] for row in rows
            if row.get('found') and not row.get('blocked_reason') and row.get('unit_id')
        ))
        if not unit_ids:
            raise UserError(_('No serial number in the preview can be cleared.'))
        result = self.env['mes.unit'].browse(unit_ids).action_clear_pass_records()
        cleared = result.get('cleared', [])
        skipped = result.get('skipped', [])
        message = _(
            'Cleared %(count)s SN: %(sns)s.',
            count=len(cleared),
            sns=', '.join(cleared),
        )
        if skipped:
            message += '\n' + _(
                'Skipped %(count)s: %(detail)s',
                count=len(skipped),
                detail='; '.join('%(sn)s (%(reason)s)' % row for row in skipped),
            )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Pass Records Cleared'),
                'message': message,
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
