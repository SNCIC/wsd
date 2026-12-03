# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .qms_aql import AQL_STRICTNESS_SELECTION
from .qms_spec import (
    QMS_AUTO_VALIDATOR_SELECTION,
    QMS_DEFECT_LEVEL_SELECTION,
    QMS_INPUT_TYPE_SELECTION,
    QMS_STAGE_SELECTION,
)


class QmsInspection(models.Model):
    _name = 'qms.inspection'
    _description = 'QMS Unified Quality Inspection Order'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    _code_uniq = models.UniqueIndex('(code)')
    _rec_name = 'code'

    code = fields.Char(
        string='Inspection No.',
        required=True,
        copy=False,
        default=lambda self: _('New'),
        index=True,
    )
    stage = fields.Selection(
        QMS_STAGE_SELECTION,
        string='Stage',
        required=True,
        index=True,
        tracking=True,
    )
    spec_id = fields.Many2one(
        'qms.spec',
        string='Inspection Spec (SIP)',
        check_company=True,
    )
    aql_plan_id = fields.Many2one(
        'qms.aql.plan',
        string='AQL Plan',
        check_company=True,
    )
    strictness = fields.Selection(
        AQL_STRICTNESS_SELECTION,
        string='AQL Strictness',
        default='normal',
        required=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Supplier / Customer',
        index='btree_not_null',
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        index=True,
        check_company=True,
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
        readonly=True,
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Lot / Reel / Batch',
        index='btree_not_null',
    )
    picking_id = fields.Many2one(
        'stock.picking',
        string='Stock Transfer',
        index='btree_not_null',
        check_company=True,
    )
    mo_id = fields.Many2one(
        'mrp.production',
        string='Manufacturing Order',
        index='btree_not_null',
        check_company=True,
    )
    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        index='btree_not_null',
    )
    workcenter_id = fields.Many2one(
        'mrp.workcenter',
        string='Work Center',
        index='btree_not_null',
        check_company=True,
    )
    unit_ids = fields.Many2many(
        'mes.unit',
        'qms_inspection_unit_rel',
        'inspection_id',
        'unit_id',
        string='Inspected Units (SN)',
    )
    report_id = fields.Many2one(
        'mes.work.report',
        string='Work Report',
        index='btree_not_null',
    )
    package_ids = fields.Many2many(
        'mes.package',
        'qms_inspection_package_rel',
        'inspection_id',
        'package_id',
        string='Inspected Packages',
    )
    total_qty = fields.Float(string='Lot / Batch Qty', default=1.0, required=True)
    sample_letter = fields.Char(string='AQL Code Letter')
    sample_qty = fields.Integer(string='Sample Qty', default=1, required=True)
    ac_cr = fields.Integer(string='Ac (CR)', default=0)
    re_cr = fields.Integer(string='Re (CR)', default=1)
    ac_ma = fields.Integer(string='Ac (MA)', default=0)
    re_ma = fields.Integer(string='Re (MA)', default=1)
    ac_mi = fields.Integer(string='Ac (MI)', default=0)
    re_mi = fields.Integer(string='Re (MI)', default=1)
    cr_qty = fields.Integer(string='CR NG Qty', compute='_compute_defect_totals', store=True)
    ma_qty = fields.Integer(string='MA NG Qty', compute='_compute_defect_totals', store=True)
    mi_qty = fields.Integer(string='MI NG Qty', compute='_compute_defect_totals', store=True)
    inspector_id = fields.Many2one(
        'res.users',
        string='Inspector',
        default=lambda self: self.env.user,
    )
    inspected_at = fields.Datetime(string='Inspected At')
    result = fields.Selection(
        [
            ('pending', 'Pending'),
            ('pass', 'PASS'),
            ('fail', 'FAIL'),
        ],
        string='Verdict',
        default='pending',
        required=True,
        tracking=True,
        index=True,
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('in_progress', 'In Progress'),
            ('done', 'Completed'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
        index=True,
    )
    line_ids = fields.One2many(
        'qms.inspection.line',
        'inspection_id',
        string='Inspection Lines',
    )
    ncr_id = fields.Many2one(
        'qms.ncr',
        string='Triggered NCR / MRB',
        readonly=True,
        index='btree_not_null',
    )
    note = fields.Text(string='Notes')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        default=lambda self: self.env.company,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == _('New'):
                vals['code'] = self.env['ir.sequence'].next_by_code('qms.inspection') or _('New')
        return super().create(vals_list)

    @api.depends('line_ids.ng_qty', 'line_ids.defect_level', 'line_ids.result')
    def _compute_defect_totals(self):
        for insp in self:
            cr = 0
            ma = 0
            mi = 0
            for line in insp.line_ids:
                qty = line.ng_qty
                if qty <= 0 and line.result == 'fail':
                    qty = 1
                if line.defect_level == 'cr':
                    cr += qty
                elif line.defect_level == 'ma':
                    ma += qty
                else:
                    mi += qty
            insp.cr_qty = cr
            insp.ma_qty = ma
            insp.mi_qty = mi

    def action_load_spec_and_aql(self):
        """Match SIP specification, compute AQL sampling thresholds, and populate check lines."""
        for insp in self:
            spec = insp.spec_id
            if not spec:
                spec = self.env['qms.spec']._match_spec(
                    stage=insp.stage,
                    product=insp.product_id,
                    partner=insp.partner_id,
                    node=insp.node_id,
                    company=insp.company_id,
                )
                if spec:
                    insp.spec_id = spec.id

            aql_plan = insp.aql_plan_id or (spec.aql_plan_id if spec else False)
            if aql_plan:
                insp.aql_plan_id = aql_plan.id
                sampling = aql_plan.compute_sampling(
                    lot_qty=insp.total_qty or 1,
                    product=insp.product_id,
                    partner=insp.partner_id,
                    stage=insp.stage,
                )
                insp.write({
                    'strictness': sampling['strictness'],
                    'sample_letter': sampling['sample_letter'],
                    'sample_qty': sampling['sample_qty'],
                    'ac_cr': sampling['ac_cr'],
                    're_cr': sampling['re_cr'],
                    'ac_ma': sampling['ac_ma'],
                    're_ma': sampling['re_ma'],
                    'ac_mi': sampling['ac_mi'],
                    're_mi': sampling['re_mi'],
                })

            if spec and not insp.line_ids:
                line_vals = []
                for item in spec.item_ids:
                    line_vals.append({
                        'inspection_id': insp.id,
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
                    })
                if line_vals:
                    self.env['qms.inspection.line'].create(line_vals)

    def action_start(self):
        for insp in self:
            if insp.state != 'draft':
                continue
            if not insp.line_ids:
                insp.action_load_spec_and_aql()
            insp.state = 'in_progress'

    def action_submit_result(self):
        """Validate all required lines, evaluate AQL Ac/Re verdict, and trigger stage hooks."""
        now = fields.Datetime.now()
        for insp in self:
            if insp.state in ('done', 'cancelled'):
                raise UserError(_('Inspection %s is already closed.', insp.code))

            # Evaluate each line
            for line in insp.line_ids:
                line._evaluate_line()

            # Force recompute defect totals after line evaluations
            insp._compute_defect_totals()

            # Determine batch verdict
            failed_by_aql = (
                insp.cr_qty >= insp.re_cr
                or insp.ma_qty >= insp.re_ma
                or insp.mi_qty >= insp.re_mi
            )
            failed_without_aql = (
                not insp.aql_plan_id
                and any(line.result == 'fail' for line in insp.line_ids)
            )
            verdict = 'fail' if (failed_by_aql or failed_without_aql) else 'pass'

            insp.write({
                'result': verdict,
                'state': 'done',
                'inspected_at': now,
                'inspector_id': self.env.user.id,
            })
            insp._on_inspection_completed()

    def _on_inspection_completed(self):
        """Stage-specific integration hooks after inspection verdict is finalized."""
        self.ensure_one()
        if self.result == 'fail':
            self._create_ncr_on_fail()

        if self.stage == 'iqc':
            if self.picking_id:
                self.picking_id.qms_iqc_state = 'passed' if self.result == 'pass' else 'failed'

        elif self.stage == 'fai':
            if self.workcenter_id:
                if self.result == 'pass':
                    self.workcenter_id.write({
                        'fai_status': 'passed',
                        'fai_inspection_id': self.id,
                        'fai_pass_count': 0,
                    })
                else:
                    self.workcenter_id.write({
                        'fai_status': 'failed',
                        'fai_inspection_id': self.id,
                    })

        elif self.stage == 'fqc':
            for pkg in self.package_ids:
                mode = pkg._get_effective_fg_qc_mode(partner=self.partner_id)
                if self.result == 'pass':
                    if mode == 'both':
                        pkg.write({
                            'fqc_passed': True,
                            'qc_state': 'pending_oqc',
                        })
                    else:
                        pkg.write({
                            'fqc_passed': True,
                            'qc_state': 'passed',
                        })
                else:
                    pkg.write({
                        'fqc_passed': False,
                        'qc_state': 'failed',
                    })

        elif self.stage == 'oqc':
            if self.result == 'pass':
                self.package_ids.write({
                    'oqc_passed': True,
                    'qc_state': 'passed',
                })
                if self.picking_id:
                    self.picking_id.qms_oqc_state = 'passed'
            else:
                self.package_ids.write({
                    'oqc_passed': False,
                    'qc_state': 'failed',
                })
                if self.picking_id:
                    self.picking_id.qms_oqc_state = 'failed'

    def _create_ncr_on_fail(self):
        """Auto-create MRB NCR record when an inspection fails."""
        self.ensure_one()
        if self.ncr_id:
            return self.ncr_id
        defect_qty = max(1.0, float(self.cr_qty + self.ma_qty + self.mi_qty))
        ncr = self.env['qms.ncr'].create({
            'inspection_id': self.id,
            'stage': self.stage,
            'product_id': self.product_id.id,
            'partner_id': self.partner_id.id if self.partner_id else False,
            'lot_id': self.lot_id.id if self.lot_id else False,
            'picking_id': self.picking_id.id if self.picking_id else False,
            'mo_id': self.mo_id.id if self.mo_id else False,
            'workcenter_id': self.workcenter_id.id if self.workcenter_id else False,
            'package_ids': [fields.Command.set(self.package_ids.ids)],
            'defect_qty': defect_qty,
            'company_id': self.company_id.id,
        })
        self.ncr_id = ncr.id
        return ncr

    def action_cancel(self):
        self.write({'state': 'cancelled'})


class QmsInspectionLine(models.Model):
    _name = 'qms.inspection.line'
    _description = 'QMS Inspection Measurement Line'
    _order = 'sequence, id'

    inspection_id = fields.Many2one(
        'qms.inspection',
        string='Inspection',
        required=True,
        ondelete='cascade',
        index=True,
    )
    sequence = fields.Integer(string='Sequence', default=10, required=True)
    spec_item_id = fields.Many2one('qms.spec.item', string='Spec Item')
    code = fields.Char(string='Item Code')
    name = fields.Char(string='Check Item', required=True)
    input_type = fields.Selection(
        QMS_INPUT_TYPE_SELECTION,
        string='Input Type',
        default='pass_fail',
        required=True,
    )
    defect_level = fields.Selection(
        QMS_DEFECT_LEVEL_SELECTION,
        string='Defect Level',
        default='ma',
        required=True,
    )
    is_required = fields.Boolean(string='Required', default=True)
    auto_validator = fields.Selection(
        QMS_AUTO_VALIDATOR_SELECTION,
        string='Auto Validator',
        default='none',
        required=True,
    )
    lower_limit = fields.Float(string='Lower Limit', digits=(16, 4))
    upper_limit = fields.Float(string='Upper Limit', digits=(16, 4))
    uom = fields.Char(string='Unit')
    selection_options = fields.Char(string='Allowed Options')

    # Dynamic input values for the 5 input types
    pass_fail_val = fields.Selection(
        [('pass', 'PASS'), ('fail', 'FAIL')],
        string='Pass / Fail',
    )
    measured_values = fields.Char(
        string='Measured Values',
        help='Comma-separated numeric measurements (e.g. 0.12, -0.05, 0.08).',
    )
    measured_avg = fields.Float(
        string='Average Value',
        compute='_compute_measured_avg',
        store=True,
        digits=(16, 4),
    )
    measured_text = fields.Text(string='Text Result')
    measured_selection = fields.Char(string='Selected Option')
    photo = fields.Binary(string='Photo Evidence', attachment=True)
    attachment_ids = fields.Many2many(
        'ir.attachment',
        'qms_inspection_line_attachment_rel',
        'line_id',
        'attachment_id',
        string='Attachments / Curves',
    )
    ng_qty = fields.Integer(string='NG Qty', default=0)
    result = fields.Selection(
        [
            ('pending', 'Pending'),
            ('pass', 'PASS'),
            ('fail', 'FAIL'),
        ],
        string='Item Result',
        default='pending',
        required=True,
    )
    note = fields.Char(string='Remarks')

    @api.depends('measured_values')
    def _compute_measured_avg(self):
        for line in self:
            vals = line._parse_numeric_values(strict=False)
            line.measured_avg = (sum(vals) / len(vals)) if vals else 0.0

    def _parse_numeric_values(self, strict=True):
        self.ensure_one()
        if not self.measured_values:
            return []
        raw_parts = [p.strip() for p in self.measured_values.replace(';', ',').split(',') if p.strip()]
        parsed = []
        for part in raw_parts:
            try:
                parsed.append(float(part))
            except ValueError as err:
                if strict:
                    raise UserError(_(
                        'Invalid numeric measurement "%(val)s" on item %(item)s.',
                        val=part,
                        item=self.name,
                    )) from err
        return parsed

    def _run_auto_validator(self):
        """Run built-in auto validator hooks such as 3-code consistency verification."""
        self.ensure_one()
        if self.auto_validator != 'verify_3codes':
            return None
        insp = self.inspection_id
        units = insp.package_ids.mapped('unit_ids') | insp.unit_ids
        if not units:
            return ('fail', 1, _('No units found to verify 3-code binding.'))
        bad_units = units.filtered(lambda u: not u.sn or not u.external_sn or not u.package_id)
        if bad_units:
            return (
                'fail',
                len(bad_units),
                _('3-code mismatch on SN(s): %s', ', '.join(bad_units.mapped('sn'))),
            )
        return ('pass', 0, False)

    def _evaluate_line(self):
        """Validate required input and compute item PASS/FAIL result."""
        self.ensure_one()

        # Built-in auto validator takes precedence if configured
        if self.auto_validator != 'none':
            auto_res = self._run_auto_validator()
            if auto_res:
                res_state, ng_count, msg = auto_res
                vals = {'result': res_state, 'ng_qty': ng_count}
                if self.input_type == 'pass_fail':
                    vals['pass_fail_val'] = res_state
                if msg:
                    vals['note'] = msg
                self.write(vals)
                return

        if self.input_type == 'pass_fail':
            if self.is_required and not self.pass_fail_val:
                raise UserError(_('Required check item "%s" must be marked PASS or FAIL.', self.name))
            if self.pass_fail_val == 'fail':
                self.write({
                    'result': 'fail',
                    'ng_qty': max(1, self.ng_qty),
                })
            elif self.pass_fail_val == 'pass':
                self.write({'result': 'pass', 'ng_qty': 0})

        elif self.input_type == 'numeric':
            vals = self._parse_numeric_values(strict=True)
            if self.is_required and not vals:
                raise UserError(_('Required numeric check item "%s" has no measured values.', self.name))
            if vals:
                out_of_spec = [
                    v for v in vals
                    if (self.lower_limit != self.upper_limit)
                    and (v < self.lower_limit or v > self.upper_limit)
                ]
                if out_of_spec:
                    self.write({
                        'result': 'fail',
                        'ng_qty': max(len(out_of_spec), self.ng_qty),
                    })
                else:
                    self.write({'result': 'pass', 'ng_qty': 0})

        elif self.input_type == 'text':
            if self.is_required and not (self.measured_text and self.measured_text.strip()):
                raise UserError(_('Required text check item "%s" cannot be empty.', self.name))
            if self.result == 'pending':
                self.result = 'fail' if self.ng_qty > 0 else 'pass'

        elif self.input_type == 'selection':
            if self.is_required and not (self.measured_selection and self.measured_selection.strip()):
                raise UserError(_('Required selection check item "%s" must have a selected value.', self.name))
            if self.measured_selection and self.selection_options:
                allowed = [opt.strip() for opt in self.selection_options.split(',') if opt.strip()]
                if allowed and self.measured_selection.strip() not in allowed:
                    raise UserError(_(
                        'Value "%(val)s" on item "%(item)s" is not in allowed options: %(opts)s.',
                        val=self.measured_selection,
                        item=self.name,
                        opts=', '.join(allowed),
                    ))
            if self.result == 'pending':
                if (self.measured_selection or '').strip().upper() in ('NG', 'FAIL'):
                    self.write({'result': 'fail', 'ng_qty': max(1, self.ng_qty)})
                else:
                    self.write({'result': 'fail' if self.ng_qty > 0 else 'pass'})

        elif self.input_type == 'photo':
            if self.is_required and not self.photo and not self.attachment_ids:
                raise UserError(_('Required photo check item "%s" requires a photo or attachment.', self.name))
            if self.result == 'pending':
                self.result = 'fail' if self.ng_qty > 0 else 'pass'
