# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class SnIqcSample(models.Model):
    _name = 'sn.wsd.iqc.sample'
    _description = 'Incoming Inspection Sample'
    _order = 'inspection_id, sequence, id'

    inspection_id = fields.Many2one(
        'qms.inspection',
        string='Inspection',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10, required=True)
    name = fields.Char(string='Sample', required=True)
    lot_id = fields.Many2one('stock.lot', string='Batch')
    qty = fields.Integer(string='Qty', default=1, required=True)
    result = fields.Selection(
        [('pending', 'Pending'), ('pass', 'PASS'), ('fail', 'FAIL')],
        string='Result',
        default='pending',
        required=True,
    )
    defect_code_id = fields.Many2one('mes.defect.code', string='Defect Code')
    note = fields.Char(string='Remarks')
    company_id = fields.Many2one(
        related='inspection_id.company_id',
        string='Company',
        store=True,
        index=True,
    )
    value_ids = fields.One2many(
        'sn.wsd.iqc.sample.value',
        'sample_id',
        string='Measurements',
    )


class SnIqcSampleValue(models.Model):
    _name = 'sn.wsd.iqc.sample.value'
    _description = 'Incoming Inspection Sample Measurement'
    _order = 'line_id, sequence, id'

    inspection_id = fields.Many2one(
        'qms.inspection',
        string='Inspection',
        required=True,
        ondelete='cascade',
        index=True,
    )
    line_id = fields.Many2one(
        'qms.inspection.line',
        string='Inspection Item',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sample_id = fields.Many2one(
        'sn.wsd.iqc.sample',
        string='Sample',
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10, required=True)
    measured_value = fields.Float(string='Measured Value', digits=(16, 4))
    measured_at = fields.Datetime(string='Measured At')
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
        required=True,
    )
    note = fields.Char(string='Remarks')

    @api.onchange('measured_value', 'text_value', 'selection_value', 'pass_fail_val')
    def _onchange_measured_value(self):
        """Stamp and judge a measurement as soon as the inspector types it."""
        for value in self:
            value.measured_at = fields.Datetime.now()
            if value.line_id:
                value.line_id._sn_iqc_judge_value(value)
