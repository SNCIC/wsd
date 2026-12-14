# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class IrSequence(models.Model):
    _inherit = 'ir.sequence'

    @api.model
    def date_range_next_by_code(self, code, sequence_date=None):
        """Next number of the daily subsequence of ``code``.

        Odoo only creates *yearly* date ranges (see ``_create_date_range_seq``),
        which keeps the counter running across days. A counter restarting every
        day needs its own ``ir.sequence.date_range`` (created here on first use,
        with ``date_from = date_to = the day``), but the number itself is still
        rendered by the sequence: prefix, suffix and padding configured on the
        Sequences screen apply as usual. With the shipped prefix
        ``%(year)s%(month)s%(day)s-`` the code reads '20261214-1'.

        :return: the rendered code, or False when no sequence has ``code``.
        """
        sequence = self.sudo().search([('code', '=', code)], limit=1)
        if not sequence:
            return False
        date = fields.Date.to_date(sequence_date) if sequence_date \
            else fields.Date.context_today(self)
        DateRange = self.env['ir.sequence.date_range'].sudo()
        # A yearly range may cover the same day; it has the earlier date_from,
        # so the daily range wins this search and keeps a counter of its own.
        # Ranges whose dates were edited on the screen are reused as they are.
        seq_date = DateRange.search([
            ('sequence_id', '=', sequence.id),
            ('date_from', '<=', date),
            ('date_to', '>=', date),
        ], order='date_from desc', limit=1)
        if not seq_date:
            seq_date = DateRange.create({
                'sequence_id': sequence.id,
                'date_from': date,
                'date_to': date,
            })
        return seq_date.with_context(
            ir_sequence_date=date,
            ir_sequence_date_range=seq_date.date_from,
        )._next()
