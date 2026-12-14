# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class IrSequence(models.Model):
    _inherit = 'ir.sequence'

    @api.model
    def date_range_next_by_code(self, code, sequence_date=None):
        """Next number of the daily subsequence of ``code``, as 'YYYYMMDD-n'.

        Odoo only creates *yearly* date ranges (see ``_create_date_range_seq``),
        which keeps the counter running across days. The production batch needs
        a counter restarting every day, so the daily subsequence is created
        here on first use and its own counter is drawn. The returned code is
        the day plus that counter, e.g. '20261214-1'.
        """
        sequence = self.sudo().search([('code', '=', code)], limit=1)
        if not sequence:
            return False
        date = fields.Date.to_date(sequence_date) if sequence_date \
            else fields.Date.context_today(self)
        DateRange = self.env['ir.sequence.date_range'].sudo()
        seq_date = DateRange.search([
            ('sequence_id', '=', sequence.id),
            ('date_from', '<=', date),
            ('date_to', '>=', date),
        ], limit=1)
        if not seq_date:
            seq_date = DateRange.create({
                'sequence_id': sequence.id,
                'date_from': date,
                'date_to': date,
            })
        return f"{date.strftime('%Y%m%d')}-{seq_date._next()}"
