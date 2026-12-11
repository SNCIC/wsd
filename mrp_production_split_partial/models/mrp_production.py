# -*- coding: utf-8 -*-
import re

from odoo import models

# Temporary sequence used during the split so the core rename of the
# original MO (e.g. to "-001") can never collide with an existing record.
# Real names are fixed right after the core split ran.
_TEMP_SEQ = 1000000


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    def _split_productions(self, amounts=False, cancel_remaining_qty=False, set_consumed_qty=False):
        """With the context flag ``split_keep_original``: the original MO keeps
        its name and holds the *remaining* quantity (amounts[0]), while the
        newly created MOs take the split quantities and are numbered with the
        next free suffixes of the original name (-005, -006, ...)."""
        if not self.env.context.get('split_keep_original'):
            return super()._split_productions(
                amounts=amounts, cancel_remaining_qty=cancel_remaining_qty,
                set_consumed_qty=set_consumed_qty)

        Production = self.env['mrp.production']
        saved_names = {p.id: p.name for p in self}
        saved_seqs = {p.id: p.backorder_sequence for p in self}

        # Give fresh originals a huge temporary sequence: the core always
        # renames the original MO to "<name>-<sequence>", and "-001" may
        # already exist from previous splits of the same group.
        for production in self:
            if production.backorder_sequence == 0:
                production.backorder_sequence = _TEMP_SEQ

        res = super()._split_productions(
            amounts=amounts, cancel_remaining_qty=cancel_remaining_qty,
            set_consumed_qty=set_consumed_qty)

        # res is ordered [orig_1, bo_1, bo_2, ..., orig_2, bo_1, ...]
        self_ids = set(self.ids)
        backorders_by_production = {}
        current = None
        for rec in res:
            if rec.id in self_ids:
                current = rec
            elif current is not None:
                backorders_by_production.setdefault(current, []).append(rec)

        regex = re.compile(r"-\d+$")
        for production, backorders in backorders_by_production.items():
            # Restore the original MO's name and sequence.
            production.name = saved_names[production.id]
            production.backorder_sequence = saved_seqs[production.id]

            base_name = regex.sub('', saved_names[production.id]) or saved_names[production.id]
            # Number the new MOs with the next free suffixes of the base name.
            next_index = 1
            for backorder in backorders:
                while Production.search_count([
                        ('name', '=', '%s-%03d' % (base_name, next_index)),
                        ('company_id', '=', backorder.company_id.id)]):
                    next_index += 1
                backorder.name = '%s-%03d' % (base_name, next_index)
                backorder.backorder_sequence = next_index
                next_index += 1
        return res
