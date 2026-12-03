# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Server-side helpers of the QMS print reports.

The QWeb templates of ``report/qms_inspection_reports.xml`` stay
declarative: the stage-adaptive title of an inspection sheet, the standard
a numeric check item is judged against, the value an inspector measured on
it, and the incoming-inspection waiver of a receipt material are decided
here, next to the data they read.
"""

from odoo import _, models


def _format_quantity(value):
    """Print a figure without the trailing zeros of its float storage."""
    return '%.10g' % (value or 0.0)


class QmsInspection(models.Model):
    _inherit = 'qms.inspection'

    def _qms_get_report_title(self):
        """Sheet title of the quality inspection report, per inspection stage."""
        self.ensure_one()
        titles = {
            'iqc': _('Incoming Quality Inspection Report (IQC)'),
            'fai': _('First Article Inspection Report (FAI)'),
            'ipqc': _('In-Process Quality Inspection Report (IPQC)'),
            'fqc': _('Final Quality Inspection Report (FQC)'),
            'oqc': _('Outgoing Quality Inspection Report (OQC)'),
        }
        return titles.get(self.stage, _('Quality Inspection Report'))


class QmsInspectionLine(models.Model):
    _inherit = 'qms.inspection.line'

    def _qms_get_report_requirement(self):
        """Standard the check item is judged against, as it reads on the sheet."""
        self.ensure_one()
        if self.input_type == 'numeric':
            if self.lower_limit == self.upper_limit:
                return _('Record measured value (no tolerance)')
            text = _(
                '%(low)s ~ %(high)s',
                low=_format_quantity(self.lower_limit),
                high=_format_quantity(self.upper_limit),
            )
            if self.uom:
                text = _('%(range)s %(uom)s', range=text, uom=self.uom.strip())
            return text
        if self.input_type == 'pass_fail':
            return _('Pass / Fail')
        if self.input_type == 'selection' and self.selection_options:
            return _('Allowed: %s', self.selection_options)
        if self.input_type == 'text':
            return _('Record as text')
        if self.input_type == 'photo':
            return _('Photo / attachment evidence')
        return ''

    def _qms_get_report_measured(self):
        """What the inspector entered on the check item, as it reads on the sheet."""
        self.ensure_one()
        if self.input_type == 'pass_fail':
            return (self.pass_fail_val or '').upper()
        if self.input_type == 'numeric':
            text = (self.measured_values or '').strip()
            values = self._parse_numeric_values(strict=False)
            if len(values) > 1:
                text = _(
                    '%(values)s (avg %(avg)s)',
                    values=text or '-',
                    avg=_format_quantity(self.measured_avg),
                )
            return text
        if self.input_type == 'text':
            return (self.measured_text or '').strip()
        if self.input_type == 'selection':
            return (self.measured_selection or '').strip()
        if self.input_type == 'photo':
            if self.photo or self.attachment_ids:
                return _('Evidence attached')
            return ''
        return ''


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _qms_is_move_inspection_waived(self, move):
        """Whether a receipt material is exempt from incoming inspection.

        Only incoming transfers feed IQC. On such a transfer, a material is
        waived when no inspection was requested for the receipt and no
        active incoming SIP matches its product: there is then no check
        list to run.
        """
        self.ensure_one()
        if self.picking_type_code != 'incoming':
            return True
        if self.qms_iqc_required:
            return False
        spec = self.env['qms.spec']._match_spec(
            stage='iqc',
            product=move.product_id,
            partner=self.partner_id,
            company=self.company_id,
        )
        return not spec

    def _qms_get_inspection_request_lines(self):
        """Rows of the incoming inspection request, one per receipt material."""
        self.ensure_one()
        moves = self.move_ids.filtered(
            lambda move: move.state != 'cancel' and move.product_id
        ).sorted(lambda move: (move.sequence, move.id))
        rows = []
        for index, move in enumerate(moves, start=1):
            product = move.product_id
            lot_names = []
            for operation_line in move.move_line_ids:
                lot_name = operation_line.lot_id.name
                if lot_name and lot_name not in lot_names:
                    lot_names.append(lot_name)
            rows.append({
                'sequence': index,
                'product_code': product.default_code or '',
                'product_name': product.name or '',
                'product_spec': product.material_specification or '',
                'quantity': _format_quantity(move.product_uom_qty),
                'uom': move.product_uom.name or '',
                'lot_name': ', '.join(lot_names),
                'waived': self._qms_is_move_inspection_waived(move),
            })
        return rows

    def _qms_is_inspection_request_waived(self, lines=None):
        """Whether every material of the inspection request is waived."""
        self.ensure_one()
        if lines is None:
            lines = self._qms_get_inspection_request_lines()
        return bool(lines) and all(row['waived'] for row in lines)
