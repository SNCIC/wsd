# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SnIqcMeasureWizard(models.TransientModel):
    _name = 'sn.wsd.iqc.measure.wizard'
    _description = 'Incoming Inspection Measuring Wizard'

    line_id = fields.Many2one(
        'qms.inspection.line',
        string='Inspection Item',
        required=True,
        ondelete='cascade',
    )
    inspection_id = fields.Many2one(
        related='line_id.inspection_id',
        string='Inspection',
        readonly=True,
    )
    product_id = fields.Many2one(
        related='inspection_id.product_id',
        string='Material',
        readonly=True,
    )
    lot_id = fields.Many2one(
        related='inspection_id.lot_id',
        string='Batch',
        readonly=True,
    )
    lot_qty = fields.Integer(
        related='inspection_id.sn_iqc_lot_qty',
        string='Received Qty',
        readonly=True,
    )
    inspect_qty = fields.Integer(
        related='line_id.sn_iqc_inspect_qty',
        string='Qty to Inspect',
        readonly=True,
    )
    nominal_value = fields.Float(
        related='line_id.sn_iqc_nominal_value',
        string='Nominal Value',
        readonly=True,
    )
    lower_limit = fields.Float(
        related='line_id.lower_limit',
        string='Lower Limit',
        readonly=True,
    )
    upper_limit = fields.Float(
        related='line_id.upper_limit',
        string='Upper Limit',
        readonly=True,
    )
    uom = fields.Char(related='line_id.uom', string='Unit', readonly=True)
    value_ids = fields.One2many(
        'sn.wsd.iqc.measure.wizard.line',
        'wizard_id',
        string='Measurements',
    )

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        line_id = self.env.context.get('active_line_id') \
            or self.env.context.get('default_line_id')
        if not line_id:
            return values
        line = self.env['qms.inspection.line'].browse(line_id).exists()
        if not line:
            return values
        line.inspection_id._sn_iqc_ensure_sample_ledger()
        rows = []
        for value in line.sn_iqc_sample_value_ids.sorted(
                lambda record: (record.sequence, record.id)):
            rows.append(fields.Command.create({
                'sample_id': value.sample_id.id,
                'sequence': value.sequence,
                'measured_value': value.measured_value,
                'text_value': value.text_value,
                'selection_value': value.selection_value,
                'pass_fail_val': value.pass_fail_val,
                'result': value.result,
            }))
        values.update({
            'line_id': line.id,
            'value_ids': rows,
        })
        return values

    def action_apply(self):
        self.ensure_one()
        line = self.line_id
        for row in self.value_ids:
            value = line.sn_iqc_sample_value_ids.filtered(
                lambda record: (
                    record.sample_id == row.sample_id
                    and record.sequence == row.sequence
                )
            )[:1]
            if not value:
                value = self.env['sn.wsd.iqc.sample.value'].create({
                    'inspection_id': line.inspection_id.id,
                    'line_id': line.id,
                    'sample_id': row.sample_id.id,
                    'sequence': row.sequence,
                })
            value.write({
                'measured_value': row.measured_value,
                'measured_at': fields.Datetime.now(),
                'text_value': row.text_value,
                'selection_value': row.selection_value,
                'pass_fail_val': row.pass_fail_val,
            })
            line._sn_iqc_judge_value(value)
        line._sn_iqc_evaluate_values()
        line.inspection_id._sn_iqc_sync_sample_results()
        return {'type': 'ir.actions.act_window_close'}


class SnIqcMeasureWizardLine(models.TransientModel):
    _name = 'sn.wsd.iqc.measure.wizard.line'
    _description = 'Incoming Inspection Measuring Wizard Line'
    _order = 'sequence, id'

    wizard_id = fields.Many2one(
        'sn.wsd.iqc.measure.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade',
    )
    sample_id = fields.Many2one('sn.wsd.iqc.sample', string='Sample')
    sequence = fields.Integer(string='Sequence', default=10)
    measured_value = fields.Float(string='Measured Value', digits=(16, 4))
    text_value = fields.Char(string='Text Value')
    selection_value = fields.Char(string='Selected Option')
    pass_fail_val = fields.Selection(
        [('pass', 'PASS'), ('fail', 'FAIL')],
        string='Pass / Fail',
    )
    result = fields.Selection(
        [('pending', 'Pending'), ('pass', 'PASS'), ('fail', 'FAIL')],
        string='Result',
        default='pending',
        readonly=True,
    )
