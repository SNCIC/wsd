import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SnLabelPrintLog(models.Model):
    """Audit trail: one line per printed record, whatever the channel
    (PC ZPL download or PDA CPCL fetch, design decision: print audit).

    Print channels write it server-side with sudo so regular users can
    print without write access on the audit model; they only read it.

    2026-12-01 无码补打落地：每行补齐「记录标识快照 / 首打还是补打 /
    打印通道」，让打印日志从 res_model+res_id 的裸审计变成现场可读的
    补打入册（列表直接认得是哪盘料），并提供按最新数据一键补打。
    """

    _name = 'sn.label.print.log'
    _description = 'Label Print Log'
    _order = 'id desc'
    _rec_name = 'template_id'

    template_id = fields.Many2one(
        'sn.label.template', string='Template', required=True, index=True)
    res_model = fields.Char(string='Record Model', required=True, index=True)
    res_id = fields.Integer(string='Record ID', required=True)
    res_display_name = fields.Char(
        string='Record Reference',
        help='Human-readable snapshot of the printed record (e.g. the '
             'material SN), taken when the line is written so the log stays '
             'readable even after the record is gone.')
    print_type = fields.Selection(
        selection=[
            ('initial', 'Initial Print'),
            ('reprint', 'Reprint'),
        ],
        string='Print Type', default='initial', index=True,
        help='Initial Print for the first line ever written about a record '
             '(whatever the channel); every later line is a Reprint.')
    channel = fields.Selection(
        selection=[
            ('pc', 'PC (ZPL)'),
            ('pda', 'PDA (CPCL)'),
        ],
        string='Channel', default='pc', index=True,
        help='Print channel that produced this line.')
    copies = fields.Integer(string='Copies', default=1)
    user_id = fields.Many2one(
        'res.users', string='Printed By', index=True, readonly=True,
        default=lambda self: self.env.user)
    company_id = fields.Many2one(
        'res.company', string='Company',
        default=lambda self: self.env.company)

    @api.model_create_multi
    def create(self, vals_list):
        """Complete every audit line before insert.

        - print_type: derived once, centrally, so every writer (PC wizard,
          PDA service, incoming material report) gets the same first-print
          vs reprint classification without each passing it explicitly;
        - res_display_name: snapshot for readability; a failure must never
          block the print itself, hence the guarded read.
        """
        for vals in vals_list:
            if not vals.get('print_type'):
                vals['print_type'] = (
                    'reprint' if self.search_count([
                        ('res_model', '=', vals.get('res_model')),
                        ('res_id', '=', vals.get('res_id')),
                    ]) else 'initial')
            if not vals.get('res_display_name'):
                vals['res_display_name'] = self._snapshot_display_name(
                    vals.get('res_model'), vals.get('res_id'))
        return super().create(vals_list)

    @api.model
    def _snapshot_display_name(self, res_model, res_id):
        """Readable record reference for the audit list (best effort)."""
        model = self.env.get(res_model or '')
        if model is None or not res_id:
            return False
        record = model.browse(res_id).exists()
        if not record:
            return False
        try:
            return record.sudo().display_name
        except Exception:
            # 审计快照不阻塞打印：display_name 计算失败时留空
            return False

    def action_reprint(self):
        """Reprint the logged record with its current data.

        Re-runs the PC wizard channel: the template renders against the
        live record (current on-hand quantity, current locations), the ZPL
        downloads, and a fresh audit line is written.
        """
        if len(self) != 1:
            raise UserError(_('Select exactly one print log to reprint.'))
        wizard = self.env['sn.label.print.wizard'].create({
            'res_model': self.res_model,
            'res_ids': json.dumps([self.res_id]),
            'template_id': self.template_id.id,
            'copies': 1,
        })
        return wizard.action_print()
