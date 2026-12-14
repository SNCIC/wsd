# Part of Odoo. See LICENSE file for full copyright and licensing details.

import random

from odoo import _, api, fields, models


class QmsInspectionLine(models.Model):
    _inherit = 'qms.inspection.line'

    sn_iqc_sample_record_mode = fields.Selection(
        [('per_lot', 'One Value per Lot'), ('per_sample', 'One Value per Sample')],
        string='Sample Record Mode',
        default='per_lot',
        required=True,
    )
    sn_iqc_nominal_value = fields.Float(string='Nominal Value', digits=(16, 4))
    sn_iqc_tolerance = fields.Float(
        string='Tolerance (±)',
        digits=(16, 4),
        help='Half width of the band auto-generated measurements scatter in, '
             'around the nominal value; a zero value uses the limits.',
    )
    sn_iqc_decimal_places = fields.Integer(string='Decimal Places', default=2)
    sn_iqc_expected_value = fields.Char(string='Expected Value')
    sn_iqc_instruction = fields.Text(string='Inspection Method / Standard')
    sn_iqc_sample_value_ids = fields.One2many(
        'sn.wsd.iqc.sample.value',
        'line_id',
        string='Sample Measurements',
    )
    sn_iqc_inspect_qty = fields.Integer(
        string='Qty to Inspect',
        compute='_compute_sn_iqc_qty',
        store=True,
    )
    sn_iqc_checked_qty = fields.Integer(
        string='Checked Qty',
        compute='_compute_sn_iqc_qty',
        store=True,
    )

    @api.depends(
        'sn_iqc_sample_record_mode',
        'inspection_id.sample_qty',
        'sn_iqc_sample_value_ids.result',
        'result',
    )
    def _compute_sn_iqc_qty(self):
        for line in self:
            if line.sn_iqc_sample_record_mode == 'per_sample':
                line.sn_iqc_inspect_qty = max(
                    len(line.sn_iqc_sample_value_ids),
                    line.inspection_id.sample_qty or 1,
                )
            else:
                line.sn_iqc_inspect_qty = 1
            line.sn_iqc_checked_qty = len(
                line.sn_iqc_sample_value_ids.filtered(
                    lambda value: value.result in ('pass', 'fail'))
            )

    def _sn_iqc_judge_value(self, value):
        """Judge one measurement against the check item."""
        self.ensure_one()
        if self.input_type == 'numeric':
            if not value.measured_at and not value.text_value:
                value.result = 'pending'
            elif (self.lower_limit == self.upper_limit
                  or self.lower_limit <= value.measured_value <= self.upper_limit):
                value.result = 'pass'
            else:
                value.result = 'fail'
        elif self.input_type == 'pass_fail':
            value.result = value.pass_fail_val or 'pending'
        elif self.input_type == 'text':
            value.result = 'pass' if (value.text_value or '').strip() else 'pending'
        elif self.input_type == 'selection':
            selected = (value.selection_value or '').strip()
            if not selected:
                value.result = 'pending'
            elif selected.upper() in ('NG', 'FAIL'):
                value.result = 'fail'
            elif self.selection_options:
                allowed = [
                    option.strip()
                    for option in self.selection_options.split(',')
                    if option.strip()
                ]
                value.result = 'pass' if selected in allowed else 'fail'
            else:
                value.result = 'pass'
        else:
            value.result = 'pass' if value.text_value or self.photo \
                or self.attachment_ids else 'pending'

    def _sn_iqc_generate_numeric_value(self):
        """A pass measurement scattered inside the item tolerance band."""
        self.ensure_one()
        lower = self.lower_limit
        upper = self.upper_limit
        if lower == upper:
            return round(self.sn_iqc_nominal_value or lower, self.sn_iqc_decimal_places or 2)
        center = self.sn_iqc_nominal_value or (lower + upper) / 2.0
        half_width = self.sn_iqc_tolerance or abs(upper - lower) / 2.0
        value = random.uniform(center - half_width, center + half_width)
        value = max(min(lower, upper), min(max(lower, upper), value))
        return round(value, self.sn_iqc_decimal_places or 2)

    def _sn_iqc_seed_value_from_line(self, value, index=0):
        """Fill an untouched measurement with the line-level entry, if any."""
        self.ensure_one()
        if self.input_type == 'pass_fail' and not value.pass_fail_val:
            if self.pass_fail_val:
                value.pass_fail_val = self.pass_fail_val
        elif self.input_type == 'selection' and not value.selection_value:
            if self.measured_selection:
                value.selection_value = self.measured_selection
        elif self.input_type == 'text' and not value.text_value:
            if self.measured_text:
                value.text_value = self.measured_text
        elif self.input_type == 'numeric' \
                and not value.measured_at and not value.text_value:
            numbers = self._parse_numeric_values(strict=False)
            if index < len(numbers):
                value.measured_value = numbers[index]
                value.measured_at = fields.Datetime.now()
        return value

    def _sn_iqc_evaluate_values(self):
        """Roll the sample measurements up on the inspection item."""
        self.ensure_one()
        values = self.sn_iqc_sample_value_ids
        for index, value in enumerate(values):
            self._sn_iqc_seed_value_from_line(value, index)
            self._sn_iqc_judge_value(value)
        results = set(values.mapped('result'))
        ng_qty = len(values.filtered(lambda value: value.result == 'fail'))
        if 'fail' in results:
            self.write({'result': 'fail', 'ng_qty': ng_qty or 1})
        elif results == {'pass'}:
            self.write({'result': 'pass', 'ng_qty': 0})
        else:
            self.write({'result': 'pending', 'ng_qty': 0})
        if self.input_type == 'numeric' and values:
            measured = [
                value.measured_value
                for value in values
                if value.measured_at or value.text_value
            ]
            self.measured_values = ', '.join(
                '%.*f' % (self.sn_iqc_decimal_places, number)
                for number in measured
            )

    def _evaluate_line(self):
        if self.sn_iqc_sample_value_ids:
            self._sn_iqc_evaluate_values()
            return
        super()._evaluate_line()

    def action_open_measure_wizard(self):
        self.ensure_one()
        self.inspection_id._sn_iqc_ensure_sample_ledger()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Inspection Measurement'),
            'res_model': 'sn.wsd.iqc.measure.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_line_id': self.id, 'active_line_id': self.id},
        }

    def _sn_iqc_get_report_requirement(self):
        self.ensure_one()
        if self.input_type != 'numeric':
            return self.sn_iqc_expected_value or self.sn_iqc_instruction or ''
        digits = self.sn_iqc_decimal_places or 2
        limits = '%s (%s ~ %s)' % (
            '%.*f' % (digits, self.sn_iqc_nominal_value),
            '%.*f' % (digits, self.lower_limit),
            '%.*f' % (digits, self.upper_limit),
        )
        return '%s %s' % (limits, self.uom) if self.uom else limits

    def _sn_iqc_get_report_test_data_rows(self, columns=7, rows=8):
        """Test data grid of the printed incoming inspection record.

        A numeric cell carries its measured value and the verdict of that
        sample, so the sheet shows both the figure and whether it passed:
        a check for a good sample, a cross for a defective one.
        """
        self.ensure_one()
        values = self.sn_iqc_sample_value_ids.sorted(
            lambda value: (value.sequence, value.id))
        cells = []
        for value in values:
            if value.measured_at or value.text_value:
                cells.append((
                    '%.*f' % (
                        self.sn_iqc_decimal_places or 2, value.measured_value),
                    value.result if value.result in ('pass', 'fail') else 'empty',
                ))
            else:
                cells.append(('', 'empty'))
        # The raw comma separated measurements of the QMS line fill the grid
        # too, so an inspection entered without the sample ledger still prints.
        if not cells and self.measured_values:
            result = self.result if self.result in ('pass', 'fail') else 'empty'
            cells = [
                (part.strip(), result)
                for part in self.measured_values.replace(';', ',').split(',')
                if part.strip()
            ]
        while len(cells) < columns * rows:
            cells.append(('', 'empty'))
        return [
            cells[index:index + columns]
            for index in range(0, columns * rows, columns)
        ]

    def _sn_iqc_get_report_mark_cells(self):
        self.ensure_one()
        values = self.sn_iqc_sample_value_ids.sorted(
            lambda value: (value.sequence, value.id))
        if values:
            return list(values.mapped('result'))
        count = max(self.sn_iqc_inspect_qty or 1, 1)
        if self.result in ('pass', 'fail'):
            return [self.result] * count
        return ['pending'] * count
