"""Manual corrections of the collection rows -- every business field.

A correction states a value that truly exists but was missed,
mis-captured or superseded (nameplate numbers, model codes, re-tested
measurements, a conclusion flipped by a documented repair...). The
correction never touches the raw columns: it rides along at synthesis
(gates and payload judge the composed value) and is fully audited
(who/when/old/new/basis). Row identity columns (SN, anchors, interface
code, family, test_code) and the detail lines stay read-only by design,
and delivered rows are frozen.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

# the business columns a correction may target, with the type the
# stored string must parse as (the gates coerce with the same rule).
# Row identity (sn_name, anchors, info_type_code, spec_family,
# test_code, work-order numbers managed by the ledger write-back) and
# detail lines are not correctable by design.
CORRECTABLE_FIELDS = [
    # verdict + stamps + stationing snapshots
    ('conclusion', 'Conclusion', 'int'),
    ('check_time', 'Check Time', 'datetime'),
    ('create_time', 'Create Time', 'datetime'),
    ('device_no', 'Device No', 'char'),
    ('pcb_code', 'PCB Code', 'char'),
    ('test_name', 'Test Name', 'char'),
    # archive columns
    ('model_code', 'Model Code', 'char'),
    ('plant_code', 'Plant Code', 'char'),
    ('nameplate_code', 'Nameplate Code', 'char'),
    ('table_no', 'Table No', 'char'),
    ('table_address', 'Table Address', 'char'),
    ('asset_management_no', 'Asset Management No', 'char'),
    ('software_version', 'Software Version', 'char'),
    ('logic_address', 'Logic Address', 'char'),
    ('bureau_num', 'Bureau Number', 'char'),
    # measured values (kind mirrors the payload formatter: duration /
    # voltage / allowable error ship as text)
    ('current_value', 'Current Value', 'float'),
    ('check_duration', 'Check Duration', 'char'),
    ('testing_voltage', 'Testing Voltage', 'char'),
    ('leakage_current', 'Leakage Current', 'float'),
    ('allowable_error', 'Allowable Error', 'char'),
    ('real_error', 'Real Error', 'float'),
    ('standard_value', 'Standard Value', 'float'),
    ('measured_value', 'Measured Value', 'float'),
    ('error_value', 'Error Value', 'float'),
    ('agingroom_temperature', 'Aging Room Temperature', 'float'),
    ('warming_zone', 'Warming Zone', 'float'),
    ('constant_temperature_zone', 'Constant Temperature Zone', 'float'),
    ('welding_zone', 'Welding Zone', 'float'),
    ('cooling_zone', 'Cooling Zone', 'float'),
    ('preheating_area', 'Preheating Area', 'float'),
]
CORRECTABLE_SELECTION = [
    (field, label) for field, label, _kind in CORRECTABLE_FIELDS]
CORRECTABLE_KINDS = {
    field: kind for field, _label, kind in CORRECTABLE_FIELDS}


def _eip_fix_value(field_name, raw):
    """Coerce a stored correction string to the column type; None when
    it does not parse (the caller then falls back to the raw column)."""
    kind = CORRECTABLE_KINDS.get(field_name, 'char')
    text = str(raw or '').strip()
    if kind == 'char':
        return text
    if not text:
        return None
    try:
        if kind == 'int':
            return int(text)
        if kind == 'float':
            return float(text)
        if kind == 'datetime':
            return fields.Datetime.to_datetime(text)
    except (ValueError, TypeError):
        return None
    return None



class EipCleanFix(models.Model):
    _name = 'sn.wsd.eip.clean.fix'
    _description = 'EIP Collection Correction'
    _order = 'source_id, field_name, id'
    _rec_name = 'field_name'
    _check_company_auto = True

    company_id = fields.Many2one(
        'res.company', string='Company', required=True, index=True,
        default=lambda self: self.env.company)
    source_id = fields.Many2one(
        'sn.wsd.eip.pass.record', string='Collection Row', required=True,
        ondelete='cascade', index=True, check_company=True)
    field_name = fields.Selection(
        selection=CORRECTABLE_SELECTION, string='Field', required=True,
        index=True,
        help='Business column the correction supplies; row identity, '
             'work-order numbers and detail lines are never '
             'correctable.')
    original_value = fields.Char(
        string='Original Value', readonly=True,
        help='Raw column value when the correction was written (audit).')
    value = fields.Char(
        string='Corrected Value', required=True,
        help='The true value, taken from a real source (issued lists, '
             'paper records, the physical unit).')
    basis = fields.Char(
        string='Basis', required=True,
        help='Where the corrected value comes from; mandatory for the '
             'audit trail.')

    _fix_uniq = models.Constraint(
        'unique(source_id, field_name)',
        'This collection row already has a correction for the field.',
    )

    @api.model
    def _original_of(self, record, field_name):
        value = record[field_name]
        return str(value) if value else ''

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            record = self.env['sn.wsd.eip.pass.record'].browse(
                vals.get('source_id'))
            if record.state == 'delivered':
                raise UserError(_(
                    'Delivered rows are frozen; corrections are not '
                    'possible.'))
            field_name = vals.get('field_name')
            if field_name not in CORRECTABLE_KINDS:
                raise UserError(_(
                    'Field %s is not correctable.', field_name))
            kind = CORRECTABLE_KINDS.get(field_name)
            if kind != 'char' and _eip_fix_value(
                    field_name, vals.get('value')) is None:
                raise UserError(_(
                    'The corrected value "%s" does not parse as a valid '
                    '%s.', vals.get('value'), kind))
            vals.setdefault('original_value', self._original_of(
                record, field_name))
            # the correction always belongs to the row's company
            vals.setdefault('company_id', record.company_id.id)
        return super().create(vals_list)

    def write(self, vals):
        # a value update must parse just like at create (the batch
        # wizard rewrites existing fixes in place)
        if 'value' in vals:
            for fix in self:
                field_name = vals.get('field_name') or fix.field_name
                kind = CORRECTABLE_KINDS.get(field_name)
                if kind and kind != 'char' and _eip_fix_value(
                        field_name, vals['value']) is None:
                    raise UserError(_(
                        'The corrected value "%s" does not parse as a '
                        'valid %s.', vals['value'], kind))
        return super().write(vals)


class EipCleanFixWizard(models.TransientModel):
    """Batch correction: one true value applied to a whole filtered
    batch of rows (e.g. every rejected parameter-setting row missing
    the nameplate), then an immediate batch re-clean."""

    _name = 'sn.wsd.eip.clean.fix.wizard'
    _description = 'EIP Collection Batch Correction'

    record_ids = fields.Char(
        string='Collection Rows',
        help='Comma-separated ids of the rows the correction applies '
             'to (filled from the ledger selection).')
    field_name = fields.Selection(
        selection=CORRECTABLE_SELECTION, string='Field', required=True)
    value = fields.Char(
        string='Corrected Value', required=True,
        help='The true value, taken from a real source.')
    basis = fields.Char(string='Basis', required=True)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        ids = self.env.context.get('active_ids') or []
        if ids:
            values.setdefault(
                'record_ids', ','.join(str(record_id) for record_id in ids))
        return values

    def action_apply(self):
        self.ensure_one()
        ids = [
            int(piece) for piece in (self.record_ids or '').split(',')
            if piece.strip().isdigit()]
        rows = self.env['sn.wsd.eip.pass.record'].browse(ids).exists()
        rows = rows.filtered(lambda item: item.state != 'delivered')
        if not rows:
            raise UserError(_('No correctable collection rows selected.'))
        Fix = self.env['sn.wsd.eip.clean.fix']
        for row in rows:
            fix = Fix.search([('source_id', '=', row.id),
                              ('field_name', '=', self.field_name)],
                             limit=1)
            if fix:
                fix.write({'value': self.value, 'basis': self.basis})
            else:
                Fix.create({
                    'source_id': row.id,
                    'field_name': self.field_name,
                    'value': self.value,
                    'basis': self.basis,
                })
        rows._eip_clean_rows()
        return {'type': 'ir.actions.act_window_close'}


class EipPassRecordInlineFix(models.Model):
    """Inline-correction write interceptor: cell edits made in the
    inline-fix view or the ledger form (the mode action carries the
    context, the form carries the basis column) become correction
    records -- the raw columns are never rewritten. Every other write
    path (capture, report channel, tests) is untouched."""
    _inherit = 'sn.wsd.eip.pass.record'

    fix_basis = fields.Char(
        string='Correction Basis', copy=False,
        help='Basis typed on the ledger form (repair order, re-test '
             'sheet, issued list); saving an edited cell records it '
             'on the correction for the audit trail.')

    def write(self, vals):
        vals = dict(vals)
        touched = {name for name in vals if name in CORRECTABLE_KINDS}
        # the ledger form supplies the basis as its own column: the key
        # riding in the same write as an edited cell marks a human edit
        # just like the inline-fix mode context does (an empty basis
        # still intercepts -- saving then demands the basis be filled)
        form_basis = str(vals.get('fix_basis') or '').strip()
        inline = self.env.context.get('eip_inline_edit')
        inline = inline or (bool(touched) and 'fix_basis' in vals)
        if not inline or not touched:
            return super().write(vals)
        basis = form_basis or str(
            self.env.context.get('eip_fix_basis') or '').strip()
        Fix = self.env['sn.wsd.eip.clean.fix']
        clean_vals = {name: value for name, value in vals.items()
                      if name not in touched}
        for record in self:
            if record.state == 'delivered':
                raise UserError(_(
                    'Delivered rows are frozen; corrections are not '
                    'possible.'))
            # manual-import rows (gap backfill) keep direct edits: the
            # values are human-entered data in the first place
            if getattr(record, 'is_manual_import', False):
                super(EipPassRecordInlineFix, record).write(vals)
                continue
            if not basis:
                raise UserError(_(
                    'Provide a correction basis (fill the basis field of '
                    'the form, or open the inline correction entry) '
                    'before editing cells.'))
            for name in touched:
                new_value = vals[name]
                fix = Fix.search([
                    ('source_id', '=', record.id),
                    ('field_name', '=', name)], limit=1)
                if new_value in (False, ''):
                    # clearing the cell retracts the correction
                    if fix:
                        fix.unlink()
                    continue
                fix_vals = {'value': str(new_value), 'basis': basis}
                if fix:
                    fix.write(fix_vals)
                else:
                    fix_vals.update({
                        'source_id': record.id,
                        'field_name': name,
                        'original_value': Fix._original_of(record, name),
                    })
                    Fix.create(fix_vals)
            # the row goes back to the to-clean state: the order-wide
            # re-clean (the single cleansing entry) picks it up
            super(EipPassRecordInlineFix, record).write(
                dict(clean_vals, state='pending'))
        return True


class EipInlineFixWizard(models.TransientModel):
    """Entry of the inline-correction mode: one basis for the whole
    editing batch, then the ledger opens in the editable view whose
    writes carry it (intercepted into correction records)."""

    _name = 'sn.wsd.eip.inline.fix.wizard'
    _description = 'EIP Inline Correction Mode'

    basis = fields.Char(
        string='Basis', required=True,
        help='Where the corrected values come from; every cell edited '
             'in this mode records it (repair order, re-test sheet...).')

    def action_open_ledger(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Collection Ledger (Inline Correction)',
            'res_model': 'sn.wsd.eip.pass.record',
            'view_mode': 'list',
            'views': [(
                self.env.ref(
                    'sn_wsd_eip.view_eip_pass_record_ledger_edit_list').id,
                'list')],
            'context': dict(self.env.context, eip_inline_edit=True,
                            eip_fix_basis=self.basis),
        }


class EipCleanOrderWizard(models.TransientModel):
    """The single cleansing trigger: type a work order number, and every
    collection row of that order is (re-)cleansed. No cron, no free
    selection -- re-cleaning is only possible against a work order."""

    _name = 'sn.wsd.eip.clean.order.wizard'
    _description = 'EIP Collection Re-clean by Work Order'

    work_order_no = fields.Char(
        string='Work Order No', required=True,
        help='Every collection row carrying this work order number is '
             're-judged by the gates; qualified rows regenerate their '
             'outbox snapshots, rejected rows keep the fresh reason.')

    def action_re_clean(self):
        self.ensure_one()
        rows = self.env['sn.wsd.eip.pass.record']._eip_clean_by_order(
            self.work_order_no.strip())
        qualified = sum(1 for row in rows if row.state == 'qualified')
        # the result as a toast on the bus; the 'effect' key of the
        # returned action is not handled by the Odoo 19 webclient
        self.env['bus.bus']._sendone(
            self.env.user.partner_id, 'simple_notification', {
                'type': 'success' if qualified else 'warning',
                'title': _('Re-clean by Work Order'),
                'message': _(
                    '%(total)s rows re-cleaned for %(order)s: '
                    '%(qualified)s qualified, %(rejected)s rejected.',
                    total=len(rows),
                    order=self.work_order_no,
                    qualified=qualified,
                    rejected=len(rows) - qualified),
            })
        return {'type': 'ir.actions.act_window_close'}
