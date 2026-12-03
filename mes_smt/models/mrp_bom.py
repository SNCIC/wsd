# Part of Odoo. See LICENSE file for full copyright and licensing details.

import re

from odoo import fields, models

_DESIGNATOR_RANGE_RE = re.compile(r'^([A-Za-z_]+)(\d+)\s*-\s*([A-Za-z_]*)(\d+)$')


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    material_specification = fields.Char(
        string='Material Specification',
        related='product_tmpl_id.material_specification',
        readonly=True,
    )

    def _find_bom_lines_by_designator(self, designator):
        """Reverse-lookup BOM lines containing a given PCB reference designator (e.g. 'C15')."""
        self.ensure_one()
        target = (designator or '').strip().upper()
        if not target:
            return self.env['mrp.bom.line']
        return self.bom_line_ids.filtered(lambda line: target in line._parse_designators())


class MrpBomLine(models.Model):
    _inherit = 'mrp.bom.line'

    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )

    mount_side = fields.Selection(
        [
            ('top', 'SMT TOP (A-Side)'),
            ('bot', 'SMT BOT (B-Side)'),
            ('dip', 'DIP / Through-Hole'),
            ('assy', 'Final Assembly'),
        ],
        string='Mount Side / Process',
        index=True,
        help='Process side where this component is mounted (split TOP/BOT into separate lines).',
    )
    designators = fields.Text(
        string='PCB Designators',
        help='Comma-separated reference designators supporting ranges, e.g. C1,C2,C5-C8,C12.',
    )
    is_key_component = fields.Boolean(
        string='Key Component (SN Trace)',
        default=False,
        help='When checked, operators must scan and bind this component at DIP or assembly stations.',
    )
    feed_mode = fields.Selection(
        [
            ('reel', 'SMT Reel'),
            ('batch', 'Batch / Bag (DIP)'),
            ('sn', 'Single Unit SN'),
        ],
        string='Feed Mode',
        default='reel',
        help='Material feeding and traceability mode at shopfloor stations.',
    )

    def _parse_designators(self):
        """Expand designators text like 'C1,C2,C5-C8,C12' into an uppercase set of tokens."""
        self.ensure_one()
        result = set()
        if not self.designators:
            return result
        for raw_token in re.split(r'[,;\s]+', self.designators.strip()):
            token = raw_token.strip().upper()
            if not token:
                continue
            match = _DESIGNATOR_RANGE_RE.match(token)
            if match:
                prefix_start, num_start_s, prefix_end, num_end_s = match.groups()
                if not prefix_end or prefix_end == prefix_start:
                    start_i = int(num_start_s)
                    end_i = int(num_end_s)
                    if start_i <= end_i and (end_i - start_i) <= 5000:
                        for i in range(start_i, end_i + 1):
                            result.add(f'{prefix_start}{i}')
                        continue
            result.add(token)
        return result
