# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""Incoming inspection on the QMS inspection order.

The generic QMS inspection keeps the SIP, the AQL plan and the verdict; this
module brings back the incoming-inspection workflow that used to live in the
retired ``sn_wsd_quality`` module: the batch and supplier data of the receipt,
the sample ledger, the per-sample measurements and the printed incoming
inspection record.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.modules.module import get_module_path

import base64
import binascii
import functools
import io
import os

from odoo.tools.pdf import PdfFileReader, PdfReadError


@functools.lru_cache(maxsize=1)
def sn_iqc_stamp_data_uri():
    """Inline PNG of the quality department stamp of the printed sheets."""
    module_path = get_module_path('sn_wsd_iqc')
    if not module_path:
        return ''
    path = os.path.join(
        module_path, 'static', 'src', 'img', 'pinzhibu_38mm_300dpi.png')
    if not os.path.exists(path):
        return ''
    with open(path, 'rb') as stamp:
        encoded = base64.b64encode(stamp.read()).decode()
    return 'data:image/png;base64,%s' % encoded


# Height of the printed record, in millimetres, and the height of every block
# that is not the item table. The item table takes the room that is left, the
# way the paper form fills one A4 page.
REPORT_PAGE_HEIGHT_MM = 270.0
REPORT_HEIGHT_MM = {
    'title': 18.0,
    'meta': 8.0,
    'info_row': 11.0,
    'description': 26.0,
    'conclusion': 11.0,
    'inspector': 11.0,
    'item_header': 8.0,
    'plain_item_row': 13.0,
}
REPORT_INFO_ROWS = 4
REPORT_GRID_PADDING_MM = 4.0
REPORT_MAX_ROW_HEIGHT_MM = 12.0
REPORT_MIN_ROW_HEIGHT_MM = 3.0
REPORT_MAX_FONT_SIZE = 11.0
REPORT_MIN_FONT_SIZE = 6.5
REPORT_FILE_SUFFIX = '.pdf'


class QmsInspection(models.Model):
    _inherit = 'qms.inspection'

    result = fields.Selection(
        selection_add=[('concession', 'Concession')],
        ondelete={'concession': 'set default'},
    )

    sn_iqc_lot_qty = fields.Integer(string='Lot Quantity', copy=False)
    sn_iqc_sample_size_code = fields.Char(string='Sample Size Code', copy=False)
    sn_iqc_sampling_method = fields.Selection(
        [('fixed', 'Fixed Quantity'), ('aql', 'AQL'), ('full', '100% Inspection')],
        string='Sampling Method',
        default='fixed',
        required=True,
        copy=False,
    )
    sn_iqc_lot_qty_source = fields.Selection(
        [('picking_product', 'Transfer Product Quantity'),
         ('move_line', 'Operation Line Quantity'),
         ('manual', 'Manual')],
        string='Lot Quantity Source',
        default='picking_product',
        copy=False,
    )
    sn_iqc_sample_selection_method = fields.Selection(
        [('manual', 'Manual'), ('systematic', 'Systematic')],
        string='Sample Selection',
        default='systematic',
        copy=False,
    )
    sn_iqc_sampling_standard_id = fields.Many2one(
        'sn.wsd.iqc.sampling.standard',
        string='Sampling Matrix',
        check_company=True,
    )
    sn_iqc_inspection_basis = fields.Char(
        string='Inspection Basis',
        help='Standard the incoming inspection follows; copied from the spec.',
    )
    sn_iqc_manufacturer = fields.Char(
        string='Manufacturer',
        help='Maker of the incoming material, printed next to the supplier.',
    )
    sn_iqc_production_batch = fields.Char(
        string='Production Batch No.',
        copy=False,
        help='Production batch printed on the incoming inspection record. '
             'Prefilled from the recorded supplier batch and editable until '
             'the inspection is submitted.',
    )
    sn_iqc_reviewer_id = fields.Many2one(
        'res.users',
        string='Reviewer',
        default=lambda self: self.env.user,
        tracking=True,
    )
    sn_iqc_sample_ids = fields.One2many(
        'sn.wsd.iqc.sample',
        'inspection_id',
        string='Samples',
        copy=False,
    )
    sn_iqc_sample_value_ids = fields.One2many(
        'sn.wsd.iqc.sample.value',
        'inspection_id',
        string='Sample Measurements',
        copy=False,
    )
    sn_iqc_sample_checked_qty = fields.Integer(
        string='Checked Samples',
        compute='_compute_sn_iqc_sample_counts',
        store=True,
    )
    sn_iqc_sample_defect_qty = fields.Integer(
        string='Defect Samples',
        compute='_compute_sn_iqc_sample_counts',
        store=True,
    )
    sn_iqc_pass_qty = fields.Integer(
        string='Qualified Qty',
        compute='_compute_sn_iqc_pass_stats',
        store=True,
    )
    sn_iqc_pass_rate = fields.Float(
        string='Qualified Rate (%)',
        compute='_compute_sn_iqc_pass_stats',
        store=True,
        digits=(16, 2),
    )
    sn_iqc_report_file = fields.Binary(
        string='Inspection Report',
        attachment=True,
        copy=False,
        help='Measuring report handed in by the inspection unit (PDF only).',
    )
    sn_iqc_report_filename = fields.Char(string='Report Filename', copy=False)
    sn_iqc_agency_certificate = fields.Binary(
        string='Agency Certificate', attachment=True, copy=False,
        help='PDF appended after this inspection record when printing.',
    )
    sn_iqc_agency_certificate_filename = fields.Char(
        string='Agency Certificate Filename', copy=False,
    )

    def _sn_iqc_check_pdf_readable(self, value, message):
        self.ensure_one()
        try:
            content = base64.b64decode(value)
            reader = PdfFileReader(io.BytesIO(content), strict=False)
            if reader.isEncrypted or not reader.numPages:
                raise ValueError('Encrypted or empty PDF')
            for page in reader.pages:
                page.get_contents()
        except (binascii.Error, PdfReadError, ValueError, TypeError,
                NotImplementedError, KeyError) as error:
            raise ValidationError(message) from error

    @api.constrains('sn_iqc_agency_certificate', 'sn_iqc_agency_certificate_filename')
    def _check_sn_iqc_agency_certificate(self):
        for inspection in self:
            if not inspection.sn_iqc_agency_certificate:
                continue
            name = inspection.sn_iqc_agency_certificate_filename or ''
            if name and not name.lower().endswith(REPORT_FILE_SUFFIX):
                raise ValidationError(_('The agency certificate must be a PDF file.'))
            inspection._sn_iqc_check_pdf_readable(
                inspection.sn_iqc_agency_certificate,
                _('Upload a readable, unencrypted agency certificate PDF with at least one page.'),
            )

    @api.depends('sn_iqc_sample_ids.result', 'sn_iqc_sample_ids.qty')
    def _compute_sn_iqc_sample_counts(self):
        for inspection in self:
            samples = inspection.sn_iqc_sample_ids
            judged = samples.filtered(lambda sample: sample.result in ('pass', 'fail'))
            inspection.sn_iqc_sample_checked_qty = sum(judged.mapped('qty'))
            inspection.sn_iqc_sample_defect_qty = sum(
                samples.filtered(lambda sample: sample.result == 'fail').mapped('qty')
            )

    @api.depends('sn_iqc_sample_ids.result', 'sn_iqc_sample_ids.qty',
                 'line_ids.result', 'sample_qty')
    def _compute_sn_iqc_pass_stats(self):
        for inspection in self:
            samples = inspection.sn_iqc_sample_ids
            judged = samples.filtered(lambda sample: sample.result in ('pass', 'fail'))
            if samples:
                defect_qty = sum(
                    sample.qty
                    for sample in samples
                    if sample.result == 'fail'
                )
                measured = bool(judged)
            else:
                failed_lines = inspection.line_ids.filtered(
                    lambda line: line.result == 'fail'
                )
                defect_qty = len(failed_lines)
                measured = bool(inspection.line_ids.filtered(
                    lambda line: line.result in ('pass', 'fail')
                ))
            size = inspection.sample_qty or 0
            inspection.sn_iqc_pass_qty = (
                max(size - defect_qty, 0) if measured and size else 0
            )
            inspection.sn_iqc_pass_rate = (
                100.0 * inspection.sn_iqc_pass_qty / size
                if measured and size else 0.0
            )

    @api.constrains('sn_iqc_report_file', 'sn_iqc_report_filename')
    def _check_sn_iqc_report_file(self):
        for inspection in self:
            name = (inspection.sn_iqc_report_filename or '').strip()
            if name and not name.lower().endswith(REPORT_FILE_SUFFIX):
                raise ValidationError(_('The inspection report must be a PDF file.'))
            if not inspection.sn_iqc_report_file:
                continue
            inspection._sn_iqc_check_pdf_readable(
                inspection.sn_iqc_report_file,
                _('Upload a readable, unencrypted inspection report PDF with at least one page.'),
            )

    # ------------------------------------------------------------------
    # Filling the inspection from its spec and sampling matrix
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Creation, defaults and sample regeneration
    # ------------------------------------------------------------------
    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        stage = values.get('stage') or self.env.context.get('default_stage')
        if stage == 'iqc':
            company = self.env.company
            if company.sn_iqc_default_inspector_id:
                values['inspector_id'] = company.sn_iqc_default_inspector_id.id
            if company.sn_iqc_default_reviewer_id:
                values['sn_iqc_reviewer_id'] = \
                    company.sn_iqc_default_reviewer_id.id
        return values

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('stage') != 'iqc':
                continue
            company = self.env['res.company'].browse(
                vals.get('company_id') or self.env.company.id).exists()
            vals.setdefault(
                'inspector_id',
                company.sn_iqc_default_inspector_id.id
                if company and company.sn_iqc_default_inspector_id
                else self.env.user.id,
            )
            vals.setdefault(
                'sn_iqc_reviewer_id',
                company.sn_iqc_default_reviewer_id.id
                if company and company.sn_iqc_default_reviewer_id
                else self.env.user.id,
            )
        records = super().create(vals_list)
        records._sn_iqc_prefill_production_batch()
        return records

    def _sn_iqc_prefill_production_batch(self):
        """Default the production batch from the batch already recorded."""
        for inspection in self.filtered(
                lambda record: record.stage == 'iqc'
                and not record.sn_iqc_production_batch):
            batch_no = inspection._sn_iqc_get_recorded_batch_no()
            if batch_no:
                inspection.sn_iqc_production_batch = batch_no

    def write(self, vals):
        if 'total_qty' in vals and 'sn_iqc_lot_qty' not in vals:
            vals['sn_iqc_lot_qty'] = int(vals['total_qty'] or 0)
        regenerate = 'sample_qty' in vals \
            and not self.env.context.get('sn_iqc_skip_regenerate')
        refresh_batch = 'lot_id' in vals or 'picking_id' in vals
        result = super().write(vals)
        if refresh_batch:
            self._sn_iqc_prefill_production_batch()
        if regenerate:
            inspections = self.filtered(
                lambda inspection: inspection.stage == 'iqc'
                and inspection.state in ('draft', 'in_progress')
                and inspection.line_ids)
            if inspections:
                inspections.with_context(
                    sn_iqc_skip_regenerate=True)._sn_iqc_regenerate_samples()
        return result

    def _sn_iqc_regenerate_samples(self):
        """Rebuild the sample ledger and measurements from the header."""
        for inspection in self:
            inspection.with_context(sn_iqc_skip_regenerate=True).write({
                'sn_iqc_lot_qty': int(
                    inspection.total_qty or inspection.sn_iqc_lot_qty or 0),
                'sn_iqc_sample_value_ids': [fields.Command.clear()],
                'sn_iqc_sample_ids': [fields.Command.clear()],
            })
            inspection._sn_iqc_ensure_sample_ledger()
            inspection._sn_iqc_sync_sample_results()
        return True

    def action_sn_iqc_regenerate_samples(self):
        self._sn_iqc_regenerate_samples()
        return True

    def _sn_iqc_batch_records(self):
        return self.filtered(
            lambda inspection: inspection.stage == 'iqc'
            and inspection.state not in ('done', 'cancelled'))

    def action_sn_iqc_batch_set_pass(self):
        records = self._sn_iqc_batch_records()
        if records:
            records.action_set_all_pass()
        return True

    def action_sn_iqc_batch_submit(self):
        records = self._sn_iqc_batch_records()
        if records:
            records.action_submit_result()
        return True

    def _sn_iqc_snapshot_from_spec(self, spec):
        self.ensure_one()
        if not spec:
            return
        vals = {
            'sn_iqc_sampling_method': spec.sn_iqc_sampling_method,
            'sn_iqc_lot_qty_source': spec.sn_iqc_lot_qty_source,
            'sn_iqc_sample_selection_method': spec.sn_iqc_sample_selection_method,
            'sn_iqc_sampling_standard_id': spec.sn_iqc_sampling_standard_id.id,
        }
        if spec.sn_iqc_inspection_basis:
            vals['sn_iqc_inspection_basis'] = spec.sn_iqc_inspection_basis
        if not self.sn_iqc_manufacturer and self.picking_id.partner_id:
            vals['sn_iqc_manufacturer'] = (
                self.picking_id.partner_id.manufacturer or ''
            )
        self.write(vals)

    def _sn_iqc_lot_qty(self, spec):
        """Received quantity the sampling is computed on."""
        self.ensure_one()
        picking = self.picking_id
        if not picking or not self.product_id:
            return int(round(self.total_qty or 0))
        source = spec.sn_iqc_lot_qty_source if spec else 'picking_product'
        lines = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_id)
        if source == 'move_line':
            qty = sum(lines.mapped('quantity_product_uom'))
        else:
            qty = sum(lines.mapped('quantity_product_uom'))
            if not qty:
                qty = sum(
                    move.product_uom._compute_quantity(
                        move.product_uom_qty, self.product_id.uom_id)
                    for move in picking.move_ids.filtered(
                        lambda move: move.product_id == self.product_id)
                )
        if not qty:
            qty = self.total_qty or 0
        return int(round(qty))

    def _sn_iqc_apply_sampling(self, spec, plan):
        """Apply the sampling method of the spec on the inspection header."""
        self.ensure_one()
        method = spec.sn_iqc_sampling_method if spec else self.sn_iqc_sampling_method
        lot_qty = self.sn_iqc_lot_qty or self._sn_iqc_lot_qty(spec) or 1
        vals = {
            'sn_iqc_lot_qty': lot_qty,
            'sn_iqc_sampling_method': method,
            'sn_iqc_lot_qty_source': spec.sn_iqc_lot_qty_source
            if spec else self.sn_iqc_lot_qty_source,
            'sn_iqc_sample_selection_method': spec.sn_iqc_sample_selection_method
            if spec else self.sn_iqc_sample_selection_method,
        }
        if method == 'full':
            vals.update({
                'sample_qty': max(lot_qty, 1),
                'sample_letter': 'FULL',
                'sn_iqc_sample_size_code': 'FULL',
                'strictness': plan.default_strictness if plan else self.strictness,
                'ac_cr': 0, 're_cr': 1,
                'ac_ma': 0, 're_ma': 1,
                'ac_mi': 0, 're_mi': 1,
            })
        elif method == 'fixed':
            sample_size = (spec.sn_iqc_sample_size if spec else self.sample_qty) or 1
            accept_qty = spec.sn_iqc_accept_qty if spec else 0
            reject_qty = spec.sn_iqc_reject_qty if spec else 1
            vals.update({
                'sample_qty': min(sample_size, lot_qty) if lot_qty else sample_size,
                'sample_letter': 'FIXED',
                'sn_iqc_sample_size_code': 'FIXED',
                'strictness': plan.default_strictness if plan else self.strictness,
                'ac_cr': accept_qty, 're_cr': reject_qty,
                'ac_ma': accept_qty, 're_ma': reject_qty,
                'ac_mi': accept_qty, 're_mi': reject_qty,
            })
        elif plan:
            standard = (
                (plan.sn_iqc_sampling_standard_id if plan else False)
                or (spec.sn_iqc_sampling_standard_id if spec else False)
                or self.sn_iqc_sampling_standard_id
            )
            if standard:
                sampling = standard.compute_sampling(
                    lot_qty,
                    level_code=plan.inspection_level,
                    strictness=plan._get_effective_strictness(
                        product=self.product_id,
                        partner=self.partner_id,
                        stage='iqc',
                    ),
                    aql_cr=plan.aql_cr,
                    aql_ma=plan.aql_ma,
                    aql_mi=plan.aql_mi,
                )
            else:
                sampling = plan.compute_sampling(
                    lot_qty,
                    product=self.product_id,
                    partner=self.partner_id,
                    stage='iqc',
                )
            vals.update({
                'strictness': sampling['strictness'],
                'sample_letter': sampling['sample_letter'],
                'sn_iqc_sample_size_code': sampling['sample_letter'],
                'sample_qty': sampling['sample_qty'],
                'ac_cr': sampling['ac_cr'],
                're_cr': sampling['re_cr'],
                'ac_ma': sampling['ac_ma'],
                're_ma': sampling['re_ma'],
                'ac_mi': sampling['ac_mi'],
                're_mi': sampling['re_mi'],
            })
        self.write(vals)

    def action_load_spec_and_aql(self):
        """Match the incoming spec, compute the sampling and load the items."""
        for inspection in self:
            spec = inspection.spec_id
            if not spec and inspection.product_id:
                spec = self.env['qms.spec']._sn_iqc_match_spec(
                    inspection.product_id,
                    partner=inspection.partner_id,
                    company=inspection.company_id,
                    node=inspection.node_id,
                )
                if spec:
                    inspection.spec_id = spec.id
            if spec:
                inspection._sn_iqc_snapshot_from_spec(spec)
            plan = inspection.aql_plan_id or (spec.aql_plan_id if spec else False)
            if plan:
                inspection.aql_plan_id = plan.id
            if spec or plan:
                inspection._sn_iqc_apply_sampling(spec, plan)
            if spec and not inspection.line_ids:
                line_vals = []
                for item in spec.item_ids:
                    line_vals.append({
                        'inspection_id': inspection.id,
                        'sequence': item.sequence,
                        'spec_item_id': item.id,
                        'code': item.code,
                        'name': item.name,
                        'input_type': item.input_type,
                        'defect_level': item.defect_level,
                        'is_required': item.is_required,
                        'auto_validator': item.auto_validator,
                        'lower_limit': item.lower_limit,
                        'upper_limit': item.upper_limit,
                        'uom': item.uom,
                        'selection_options': item.selection_options,
                        'sn_iqc_sample_record_mode': item.sn_iqc_sample_record_mode,
                        'sn_iqc_nominal_value': item.sn_iqc_nominal_value,
                        'sn_iqc_tolerance': item.sn_iqc_tolerance,
                        'sn_iqc_decimal_places': item.sn_iqc_decimal_places,
                        'sn_iqc_expected_value': item.sn_iqc_expected_value,
                        'sn_iqc_instruction': item.sn_iqc_instruction,
                    })
                for group in spec.sn_iqc_item_group_ids:
                    for item in group.item_ids:
                        if any(value['code'] == item.code for value in line_vals):
                            continue
                        line_vals.append({
                            'inspection_id': inspection.id,
                            'sequence': 100 + len(line_vals),
                            'code': item.code,
                            'name': item.name,
                            'input_type': item.input_type,
                            'defect_level': item.defect_level,
                            'is_required': item.is_required,
                            'auto_validator': item.auto_validator,
                            'lower_limit': item.lower_limit,
                            'upper_limit': item.upper_limit,
                            'uom': item.uom,
                            'selection_options': item.selection_options,
                            'sn_iqc_sample_record_mode': 'per_lot',
                            'sn_iqc_nominal_value': item.sn_iqc_nominal_value,
                            'sn_iqc_tolerance': item.sn_iqc_tolerance,
                            'sn_iqc_decimal_places': item.sn_iqc_decimal_places,
                            'sn_iqc_expected_value': item.sn_iqc_expected_value,
                            'sn_iqc_instruction': item.description,
                        })
                if line_vals:
                    self.env['qms.inspection.line'].create(line_vals)
            inspection._sn_iqc_ensure_sample_ledger()

    # ------------------------------------------------------------------
    # Sample ledger and measurements
    # ------------------------------------------------------------------
    def _sn_iqc_ensure_sample_ledger(self):
        """Materialise the sample rows and measurement rows of an IQC order."""
        self.ensure_one()
        if self.stage != 'iqc':
            return self.env['sn.wsd.iqc.sample']
        sample_count = max(self.sample_qty or 1, 1)
        samples = self.sn_iqc_sample_ids
        commands = []
        if not samples:
            if sample_count > 500:
                commands.append(fields.Command.create({
                    'inspection_id': self.id,
                    'sequence': 1,
                    'name': _('Lot sample'),
                    'lot_id': self.lot_id.id if self.lot_id else False,
                    'qty': sample_count,
                }))
            else:
                for sequence in range(1, sample_count + 1):
                    commands.append(fields.Command.create({
                        'inspection_id': self.id,
                        'sequence': sequence,
                        'name': _('Sample %(number)s', number=sequence),
                        'lot_id': self.lot_id.id if self.lot_id else False,
                        'qty': 1,
                    }))
            if commands:
                self.write({'sn_iqc_sample_ids': commands})
                samples = self.sn_iqc_sample_ids

        value_commands = []
        existing = self.sn_iqc_sample_value_ids
        for line in self.line_ids:
            if line.sn_iqc_sample_record_mode == 'per_lot':
                if existing.filtered(lambda value: value.line_id == line):
                    continue
                value_commands.append(fields.Command.create({
                    'inspection_id': self.id,
                    'line_id': line.id,
                    'sample_id': samples[:1].id if samples else False,
                    'sequence': line.sequence,
                }))
            else:
                for sample in samples:
                    if existing.filtered(
                            lambda value: value.line_id == line
                            and value.sample_id == sample):
                        continue
                    value_commands.append(fields.Command.create({
                        'inspection_id': self.id,
                        'line_id': line.id,
                        'sample_id': sample.id,
                        'sequence': sample.sequence,
                    }))
        if value_commands:
            self.write({'sn_iqc_sample_value_ids': value_commands})
        return samples

    def _sn_iqc_sync_sample_results(self):
        """Roll the measurements up on the sample ledger."""
        self.ensure_one()
        for sample in self.sn_iqc_sample_ids:
            values = sample.value_ids
            for value in values.filtered(
                    lambda record: record.result == 'pending'
                    and record.line_id.sn_iqc_sample_record_mode == 'per_lot'
                    and record.line_id.result in ('pass', 'fail')):
                value.result = value.line_id.result
            if values:
                results = set(values.mapped('result'))
                if 'fail' in results:
                    sample.result = 'fail'
                elif results == {'pass'}:
                    sample.result = 'pass'
                else:
                    sample.result = 'pending'
                continue
            required_lines = self.line_ids.filtered('is_required')
            if not required_lines:
                sample.result = 'pass' if not self.line_ids else sample.result
                continue
            if any(line.result == 'fail' for line in required_lines):
                sample.result = 'fail'
            elif all(line.result == 'pass' for line in required_lines):
                sample.result = 'pass'
            else:
                sample.result = 'pending'

    def action_start(self):
        result = super().action_start()
        for inspection in self.filtered(lambda record: record.stage == 'iqc'):
            inspection._sn_iqc_ensure_sample_ledger()
        return result

    def action_set_all_pass(self):
        """Settle every item and sample of an incoming inspection at once."""
        for inspection in self.filtered(lambda record: record.stage == 'iqc'):
            inspection._sn_iqc_ensure_sample_ledger()
            for line in inspection.line_ids:
                values = line.sn_iqc_sample_value_ids
                if values:
                    for value in values:
                        value.write({'measured_at': fields.Datetime.now()})
                        if line.input_type == 'numeric':
                            value.measured_value = \
                                line._sn_iqc_generate_numeric_value()
                        elif line.input_type == 'pass_fail':
                            value.pass_fail_val = 'pass'
                        elif line.input_type == 'selection':
                            options = [
                                option.strip()
                                for option in (line.selection_options or '').split(',')
                                if option.strip()
                            ]
                            value.selection_value = options[0] if options else 'OK'
                        else:
                            value.text_value = (
                                value.text_value
                                or line.sn_iqc_expected_value or 'OK')
                        line._sn_iqc_judge_value(value)
                    line._sn_iqc_evaluate_values()
                else:
                    vals = {'result': 'pass', 'ng_qty': 0}
                    if line.input_type == 'pass_fail':
                        vals['pass_fail_val'] = 'pass'
                    elif line.input_type == 'selection':
                        options = [
                            option.strip()
                            for option in (line.selection_options or '').split(',')
                            if option.strip()
                        ]
                        expected = line.sn_iqc_expected_value or ''
                        vals['measured_selection'] = (
                            expected if expected in options
                            else (options[0] if options else 'OK'))
                    elif line.input_type == 'text':
                        vals['measured_text'] = (
                            line.sn_iqc_expected_value
                            or line.measured_text or 'OK')
                    elif line.input_type == 'numeric':
                        values = [
                            line._sn_iqc_generate_numeric_value()
                            for _index in range(
                                max(line.inspection_id.sample_qty or 1, 1))
                        ]
                        vals['measured_values'] = ', '.join(
                            '%.*f' % (line.sn_iqc_decimal_places or 2, value)
                            for value in values
                        )
                    line.write(vals)
            inspection._sn_iqc_sync_sample_results()
        return True

    def action_generate_all_values(self):
        """Generate pass measurements on every item still waiting for input."""
        self.ensure_one()
        if self.stage != 'iqc':
            return True
        self._sn_iqc_ensure_sample_ledger()
        self.action_set_all_pass()
        return True

    def action_submit_result(self):
        for inspection in self.filtered(lambda record: record.stage == 'iqc'):
            inspection._sn_iqc_ensure_sample_ledger()
            for line in inspection.line_ids:
                line._evaluate_line()
            missing = inspection.line_ids.filtered(
                lambda line: line.is_required and line.result == 'pending')
            if missing:
                raise UserError(_(
                    'Complete all required inspection items before submitting: %s',
                    ', '.join(missing.mapped('name')),
                ))
            inspection._sn_iqc_sync_sample_results()
            if inspection.sn_iqc_sample_ids:
                pending = inspection.sn_iqc_sample_ids.filtered(
                    lambda sample: sample.result == 'pending')
                if pending:
                    raise UserError(_(
                        'Record the result of every sample before submitting: '
                        '%(done)s of %(total)s are recorded.',
                        done=len(inspection.sn_iqc_sample_ids) - len(pending),
                        total=len(inspection.sn_iqc_sample_ids),
                    ))
        return super().action_submit_result()

    def action_mark_concession(self):
        for inspection in self:
            if inspection.stage != 'iqc':
                raise UserError(_('Concession is recorded on incoming inspections only.'))
            inspection.write({
                'result': 'concession',
                'state': 'done',
                'inspected_at': inspection.inspected_at or fields.Datetime.now(),
                'inspector_id': self.env.user.id,
            })
            inspection._sn_iqc_release_quality_hold()
            inspection._sn_iqc_sync_picking()
        return True

    def action_reset_open(self):
        for inspection in self:
            inspection.write({
                'state': 'in_progress',
                'result': 'pending',
            })
            inspection._sn_iqc_sync_picking()
        return True

    # ------------------------------------------------------------------
    # Receipt integration
    # ------------------------------------------------------------------
    def _on_inspection_completed(self):
        result = super()._on_inspection_completed()
        for inspection in self.filtered(lambda record: record.stage == 'iqc'):
            if inspection.result in ('fail', 'partial'):
                inspection._sn_iqc_apply_quality_hold()
            elif inspection.result == 'concession':
                inspection._sn_iqc_release_quality_hold()
            inspection._sn_iqc_sync_picking()
        return result

    def action_open_form(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.display_name,
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'current',
        }

    def _sn_iqc_sync_picking(self):
        for inspection in self.filtered(lambda record: record.stage == 'iqc'
                                        and record.picking_id):
            picking = inspection.picking_id
            inspections = picking.qms_inspection_ids.filtered(
                lambda record: record.stage == 'iqc'
                and record.state != 'cancelled')
            if not inspections:
                continue
            picking.qms_iqc_required = True
            if any(record.result in ('fail', 'partial') for record in inspections):
                picking.qms_iqc_state = 'failed'
            elif all(record.state == 'done'
                     and record.result in ('pass', 'concession')
                     for record in inspections):
                picking.qms_iqc_state = 'passed'
            else:
                picking.qms_iqc_state = 'pending'

    def _sn_iqc_apply_quality_hold(self):
        self.ensure_one()
        lot = self.lot_id
        if not lot:
            return
        reason = _(
            'Incoming inspection %(name)s failed.',
            name=self.display_name,
        )
        self.env['sn.wsd.stock.hold'].with_company(self.company_id)._create_hold(
            lot.product_id, lot, 'blocked', reason, origin=self.code)

    def _sn_iqc_release_quality_hold(self):
        self.ensure_one()
        if not self.lot_id:
            return
        holds = self.env['sn.wsd.stock.hold'].search([
            ('lot_id', '=', self.lot_id.id),
            ('state', '=', 'active'),
            ('origin', '=', self.code),
            ('company_id', '=', self.company_id.id),
        ])
        if holds:
            holds.action_release()

    # ------------------------------------------------------------------
    # Printed incoming inspection record
    # ------------------------------------------------------------------
    @api.model
    def _sn_iqc_get_stamp_data_uri(self):
        return sn_iqc_stamp_data_uri()

    def _sn_iqc_get_receipt_picking(self):
        """Receipt the inspected material came from."""
        self.ensure_one()
        picking = self.picking_id
        if not picking:
            return self.env['stock.picking']
        if picking.picking_type_code == 'incoming':
            return picking
        visited = self.env['stock.move']
        pending = picking.move_ids
        while pending:
            origins = pending.move_orig_ids - visited
            if not origins:
                break
            visited |= origins
            receipts = origins.picking_id.filtered(
                lambda origin: origin.picking_type_code == 'incoming')
            if receipts:
                return receipts[:1]
            pending = origins
        return self.env['stock.picking']

    def _sn_iqc_get_supplier_batch_no(self):
        """Supplier batch printed on the incoming record."""
        self.ensure_one()
        if self.sn_iqc_production_batch:
            return self.sn_iqc_production_batch
        return self._sn_iqc_get_recorded_batch_no()

    def _sn_iqc_get_recorded_batch_no(self):
        """Supplier batch already recorded on the lot or the operation lines."""
        self.ensure_one()
        if self.lot_id.supplier_batch_no:
            return self.lot_id.supplier_batch_no
        picking = self.picking_id
        if not picking:
            return self._sn_iqc_get_arrival_batch_no()
        lines = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_id)
        receipt = self._sn_iqc_get_receipt_picking()
        if receipt and receipt != picking:
            lines |= receipt.move_line_ids.filtered(
                lambda line: line.product_id == self.product_id)
        batch_no = next(
            (line.supplier_batch_no for line in lines
             if line.supplier_batch_no), '')
        return batch_no or self._sn_iqc_get_arrival_batch_no()

    def _sn_iqc_get_arrival_batch_no(self):
        """Arrival batch quoted while the supplier batch is not known yet."""
        self.ensure_one()
        if self.lot_id.arrival_batch_no:
            return self.lot_id.arrival_batch_no
        receipt = self._sn_iqc_get_receipt_picking() or self.picking_id
        arrival_date = (
            (receipt.date_done or receipt.scheduled_date) if receipt else False
        )
        return (arrival_date or fields.Datetime.now()).strftime('%Y%m%d')

    def _sn_iqc_get_manufacturer_supplier_lines(self):
        """Maker and supplier as the maker cell of the paper form reads."""
        self.ensure_one()
        manufacturer = (self.sn_iqc_manufacturer or '').strip()
        supplier = (
            self.picking_id.partner_id.name
            or (self.partner_id.name if self.partner_id else '')
            or ''
        ).strip()
        if not manufacturer:
            return [supplier] if supplier else []
        if not supplier or supplier == manufacturer:
            return [manufacturer]
        return [
            manufacturer,
            _('Supplier: %(name)s', name=supplier),
        ]

    def _sn_iqc_get_sampling_notice(self):
        self.ensure_one()
        plan = self.aql_plan_id
        if self.sn_iqc_sampling_method == 'full':
            return _('100% inspection')
        if self.sn_iqc_sampling_method == 'fixed':
            return _('Fixed sample size')
        if not plan:
            return ''
        levels = dict(plan._fields['inspection_level']._description_selection(self.env))
        return _(
            'GB/T 2828.1 normal inspection, single sampling: level %(level)s, '
            'AQL %(aql)s, AC %(ac)s, Re %(re)s',
            level=levels.get(plan.inspection_level, ''),
            aql=plan.aql_ma,
            ac=self.ac_ma,
            re=self.re_ma,
        )

    def _sn_iqc_get_result_labels(self):
        self.ensure_one()
        return {
            'pass': _('Qualified'),
            'fail': _('Unqualified Product (Return)'),
            'concession': _('Concession Acceptance'),
        }

    def _sn_iqc_get_report_metrics(self):
        self.ensure_one()
        heights = dict(REPORT_HEIGHT_MM)
        numeric_lines = self.line_ids.filtered(
            lambda line: line.input_type == 'numeric')
        rows = 8
        items_height = REPORT_PAGE_HEIGHT_MM - (
            heights['title'] + heights['meta']
            + REPORT_INFO_ROWS * heights['info_row']
            + heights['description'] + heights['conclusion']
            + heights['inspector'])
        other_rows = len(self.line_ids) - len(numeric_lines)
        numeric_row = max(
            items_height - heights['item_header']
            - other_rows * heights['plain_item_row'],
            heights['plain_item_row'])
        row_height = max(
            min(REPORT_MAX_ROW_HEIGHT_MM,
                (numeric_row - REPORT_GRID_PADDING_MM) / rows),
            REPORT_MIN_ROW_HEIGHT_MM)
        font_size = max(
            min(REPORT_MAX_FONT_SIZE, row_height * 1.55),
            REPORT_MIN_FONT_SIZE)
        metrics = {
            'rows': rows,
            'row_height': round(row_height, 2),
            'font_size': round(font_size, 2),
            'items_height': round(items_height, 1),
            'numeric_row': round(numeric_row, 2),
        }
        metrics.update(heights)
        return metrics

    def _sn_iqc_get_report_styles(self):
        self.ensure_one()
        values = dict(self._sn_iqc_get_report_metrics())
        values['grid_row_height'] = values['row_height']
        rules = (
            'table.head td.head-block { height: %(title)smm; }',
            'table.meta td.meta-block { height: %(meta)smm; }',
            'table.info td.info-block { height: %(info_row)smm; }',
            'table.items tbody td.plain-item-block { height: %(plain_item_row)smm; }',
            'table.items tbody td.numeric-item-block { height: %(numeric_row)smm; }',
            'table.summary td.description { height: %(description)smm; }',
            'table.summary td.conclusion { height: %(conclusion)smm; }',
            'table.summary td.inspector { height: %(inspector)smm; }',
            'table.test-data td { height: %(grid_row_height)smm; }',
        )
        return '\n'.join(
            '                    .o_sn_iqc_record %s' % (rule % values)
            for rule in rules)
