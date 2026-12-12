# Part of Odoo. See LICENSE file for full copyright and licensing details.

"""GB/T 2828.1 sampling matrix of the incoming inspection.

The matrix is kept apart from the AQL plans of the QMS: one standard holds
the lot ranges of the seven inspection levels and the plan cells of the three
switching modes. The QMS AQL plan using the standard asks it for the sample
size and the acceptance numbers of every AQL, which keeps the CR/MA/MI
categorisation of the QMS while the figures come from the GB/T 2828.1 master
table the incoming inspection has always printed.
"""

import math

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_compare


INSPECTION_LEVEL_SELECTION = [
    ('s1', 'S-1'),
    ('s2', 'S-2'),
    ('s3', 'S-3'),
    ('s4', 'S-4'),
    ('g1', 'General I'),
    ('g2', 'General II'),
    ('g3', 'General III'),
]

SWITCHING_MODE_SELECTION = [
    ('normal', 'Normal'),
    ('tightened', 'Tightened'),
    ('reduced', 'Reduced'),
]

# Inspection level codes of the QMS AQL plan, mapped on the matrix codes.
LEVEL_MATRIX_CODES = {
    'S-1': 's1',
    'S-2': 's2',
    'S-3': 's3',
    'S-4': 's4',
    'I': 'g1',
    'II': 'g2',
    'III': 'g3',
}

DEFAULT_AQL_VALUES = [
    0.01, 0.015, 0.025, 0.04, 0.065, 0.1, 0.15, 0.25, 0.4, 0.65, 1.0,
    1.5, 2.5, 4.0, 6.5, 10.0,
]
DEFAULT_SAMPLE_SIZE_CODES = [
    'A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'J', 'K', 'L', 'M', 'N',
    'P', 'Q', 'R',
]

# GB/T 2828.1 (identical to ISO 2859-1) single sampling plans. A plan cell
# only depends on the sample size and the AQL, and walks the R5 acceptance
# number series from the first size whose defect expectation reaches the
# minimum lambda of the standard.
GB2828_SAMPLE_SIZES = {
    'A': 2, 'B': 3, 'C': 5, 'D': 8, 'E': 13, 'F': 20, 'G': 32, 'H': 50,
    'J': 80, 'K': 125, 'L': 200, 'M': 315, 'N': 500, 'P': 800, 'Q': 1250,
    'R': 2000,
}
GB2828_ACCEPT_NUMBERS = [
    0, 1, 2, 3, 5, 7, 10, 14, 21, 30, 44, 68, 100, 150, 200, 300, 450, 700,
    1000,
]
GB2828_MIN_LAMBDA = 0.12
GB2828_STEP_RATIO = 1.585

# Table 1 of GB/T 2828.1: lot quantity range and the code each of the seven
# inspection levels maps it to.
GB2828_LOT_CODE_TABLE = [
    (2, 8, {'s1': 'A', 's2': 'A', 's3': 'A', 's4': 'A', 'g1': 'A', 'g2': 'A', 'g3': 'B'}),
    (9, 15, {'s1': 'A', 's2': 'A', 's3': 'A', 's4': 'A', 'g1': 'A', 'g2': 'B', 'g3': 'C'}),
    (16, 25, {'s1': 'A', 's2': 'A', 's3': 'B', 's4': 'B', 'g1': 'B', 'g2': 'C', 'g3': 'D'}),
    (26, 50, {'s1': 'A', 's2': 'B', 's3': 'B', 's4': 'C', 'g1': 'C', 'g2': 'D', 'g3': 'E'}),
    (51, 90, {'s1': 'B', 's2': 'B', 's3': 'C', 's4': 'C', 'g1': 'C', 'g2': 'E', 'g3': 'F'}),
    (91, 150, {'s1': 'B', 's2': 'B', 's3': 'C', 's4': 'D', 'g1': 'D', 'g2': 'F', 'g3': 'G'}),
    (151, 280, {'s1': 'B', 's2': 'C', 's3': 'D', 's4': 'E', 'g1': 'E', 'g2': 'G', 'g3': 'H'}),
    (281, 500, {'s1': 'B', 's2': 'C', 's3': 'D', 's4': 'E', 'g1': 'F', 'g2': 'H', 'g3': 'J'}),
    (501, 1200, {'s1': 'C', 's2': 'C', 's3': 'E', 's4': 'F', 'g1': 'G', 'g2': 'J', 'g3': 'K'}),
    (1201, 3200, {'s1': 'C', 's2': 'D', 's3': 'E', 's4': 'G', 'g1': 'H', 'g2': 'K', 'g3': 'L'}),
    (3201, 10000, {'s1': 'C', 's2': 'D', 's3': 'F', 's4': 'G', 'g1': 'J', 'g2': 'L', 'g3': 'M'}),
    (10001, 35000, {'s1': 'C', 's2': 'D', 's3': 'F', 's4': 'H', 'g1': 'K', 'g2': 'M', 'g3': 'N'}),
    (35001, 150000, {'s1': 'C', 's2': 'D', 's3': 'G', 's4': 'J', 'g1': 'L', 'g2': 'N', 'g3': 'P'}),
    (150001, 500000, {'s1': 'C', 's2': 'D', 's3': 'G', 's4': 'J', 'g1': 'M', 'g2': 'P', 'g3': 'Q'}),
    (500001, 999999999, {'s1': 'C', 's2': 'D', 's3': 'H', 's4': 'K', 'g1': 'N', 'g2': 'Q', 'g3': 'R'}),
]


class SnIqcSamplingStandard(models.Model):
    _name = 'sn.wsd.iqc.sampling.standard'
    _description = 'Incoming Inspection Sampling Standard'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'code, id'
    _check_company_auto = True

    name = fields.Char(string='Standard Name', required=True, tracking=True)
    code = fields.Char(string='Standard Code', required=True, index=True, tracking=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        index=True,
    )
    note = fields.Text(string='Notes')
    lot_range_ids = fields.One2many(
        'sn.wsd.iqc.sampling.lot.range',
        'standard_id',
        string='Lot Ranges',
        copy=True,
    )
    plan_ids = fields.One2many(
        'sn.wsd.iqc.sampling.plan',
        'standard_id',
        string='Sampling Plans',
        copy=True,
    )

    _code_company_uniq = models.Constraint(
        'unique(company_id, code)',
        'The sampling standard code must be unique per company.',
    )

    @api.model
    def _matrix_level_columns(self):
        return [
            {'key': key, 'label': _(label)}
            for key, label in INSPECTION_LEVEL_SELECTION
        ]

    @api.model
    def _matrix_mode_columns(self):
        return [
            {'key': key, 'label': _(label)}
            for key, label in SWITCHING_MODE_SELECTION
        ]

    @api.model
    def _matrix_aql_columns(self):
        return [
            {'key': self._matrix_aql_key(value), 'value': value, 'label': ('%g' % value)}
            for value in DEFAULT_AQL_VALUES
        ]

    @api.model
    def _matrix_aql_key(self, value):
        return ('%g' % float(value)).replace('.', '_')

    @api.model
    def _matrix_aql_value_from_key(self, key):
        return float(str(key).replace('_', '.'))

    @api.model
    def _default_lot_range_rows(self):
        return [
            {'lot_qty_min': lot_min, 'lot_qty_max': lot_max}
            for lot_min, lot_max, _codes in GB2828_LOT_CODE_TABLE
        ]

    @api.model
    def _default_plan_rows(self):
        return [
            {'sample_size_code': code, 'sample_size': GB2828_SAMPLE_SIZES[code]}
            for code in DEFAULT_SAMPLE_SIZE_CODES
        ]

    @api.model
    def _gb2828_plan_cell(self, sample_size, aql_value):
        """Acceptance numbers of one GB/T 2828.1 single sampling cell."""
        aql = float(aql_value or 0.0)
        if aql <= 0.0:
            return sample_size, 0, 1
        sizes = [GB2828_SAMPLE_SIZES[code] for code in DEFAULT_SAMPLE_SIZE_CODES]
        applied_size = sample_size
        if applied_size * aql / 100.0 < GB2828_MIN_LAMBDA:
            applied_size = next(
                (size for size in sizes if size * aql / 100.0 >= GB2828_MIN_LAMBDA),
                sizes[-1],
            )
        step = math.log(
            applied_size * aql / 100.0 / GB2828_MIN_LAMBDA
        ) / math.log(GB2828_STEP_RATIO)
        index = max(0, min(int(math.floor(step + 1e-9)), len(GB2828_ACCEPT_NUMBERS) - 1))
        accept_qty = GB2828_ACCEPT_NUMBERS[index]
        return applied_size, accept_qty, accept_qty + 1

    @api.model
    def _gb2828_plan_values(self, switching_mode, sample_size, aql_value):
        applied_size, accept_qty, reject_qty = self._gb2828_plan_cell(sample_size, aql_value)
        if switching_mode == 'tightened':
            accept_qty = max(0, accept_qty - 1)
            reject_qty = accept_qty + 1
        elif switching_mode == 'reduced':
            accept_qty += 1
            reject_qty = accept_qty + 1
        return applied_size, accept_qty, reject_qty

    def _generate_gb2828_matrix(self, overwrite=False):
        """Fill the standard with the GB/T 2828.1 master table."""
        self.ensure_one()
        range_model = self.env['sn.wsd.iqc.sampling.lot.range']
        plan_model = self.env['sn.wsd.iqc.sampling.plan']

        existing_ranges = {
            (record.inspection_level, record.lot_qty_min, record.lot_qty_max): record
            for record in self.lot_range_ids
        }
        created_ranges = aligned_ranges = 0
        for lot_qty_min, lot_qty_max, codes in GB2828_LOT_CODE_TABLE:
            for level in dict(INSPECTION_LEVEL_SELECTION):
                code = codes[level]
                record = existing_ranges.get((level, lot_qty_min, lot_qty_max))
                if record:
                    if overwrite and record.sample_size_code != code:
                        record.write({'sample_size_code': code})
                        aligned_ranges += 1
                    continue
                range_model.create({
                    'standard_id': self.id,
                    'inspection_level': level,
                    'lot_qty_min': lot_qty_min,
                    'lot_qty_max': lot_qty_max,
                    'sample_size_code': code,
                })
                created_ranges += 1

        existing_plans = {
            (record.switching_mode, record.sample_size_code, round(record.aql_value, 3)): record
            for record in self.plan_ids
        }
        created_plans = aligned_plans = 0
        pending = []
        for mode in dict(SWITCHING_MODE_SELECTION):
            for aql_value in DEFAULT_AQL_VALUES:
                for code in DEFAULT_SAMPLE_SIZE_CODES:
                    sample_size, accept_qty, reject_qty = self._gb2828_plan_values(
                        mode, GB2828_SAMPLE_SIZES[code], aql_value)
                    record = existing_plans.get((mode, code, round(aql_value, 3)))
                    if record:
                        if overwrite and (
                                record.sample_size != sample_size
                                or record.accept_qty != accept_qty
                                or record.reject_qty != reject_qty):
                            record.write({
                                'sample_size': sample_size,
                                'accept_qty': accept_qty,
                                'reject_qty': reject_qty,
                            })
                            aligned_plans += 1
                        continue
                    pending.append({
                        'standard_id': self.id,
                        'switching_mode': mode,
                        'sample_size_code': code,
                        'sample_size': sample_size,
                        'aql_value': aql_value,
                        'accept_qty': accept_qty,
                        'reject_qty': reject_qty,
                    })
                    created_plans += 1
        if pending:
            plan_model.create(pending)
        return created_ranges, aligned_ranges, created_plans, aligned_plans

    def _get_lot_sample_code(self, lot_qty, level_code):
        """Sample size code and size of a lot quantity on one inspection level."""
        self.ensure_one()
        matrix_level = LEVEL_MATRIX_CODES.get(level_code, 'g2')
        qty = max(1, int(round(lot_qty or 0)))
        range_record = self.lot_range_ids.filtered(
            lambda record: (
                record.inspection_level == matrix_level
                and record.lot_qty_min <= qty
                and record.lot_qty_max >= qty
            )
        )[:1]
        if not range_record:
            ranges = self.lot_range_ids.filtered(
                lambda record: record.inspection_level == matrix_level
            ).sorted('lot_qty_max')
            range_record = ranges[:1] if qty < (ranges[:1].lot_qty_min or 1) else ranges[-1:]
        if not range_record:
            raise UserError(_(
                'The sampling matrix %(standard)s has no lot range for '
                'inspection level %(level)s.',
                standard=self.display_name,
                level=level_code,
            ))
        code = range_record.sample_size_code
        sample_size = GB2828_SAMPLE_SIZES.get(code, 0)
        if not sample_size:
            raise UserError(_(
                'Sample size code "%(code)s" of the sampling matrix '
                '%(standard)s is not a GB/T 2828.1 code.',
                code=code, standard=self.display_name,
            ))
        return code, sample_size

    def _get_plan_cell(self, switching_mode, sample_size_code, aql_value):
        self.ensure_one()
        plan = self.plan_ids.filtered(
            lambda record: (
                record.switching_mode == switching_mode
                and record.sample_size_code == sample_size_code
                and float_compare(record.aql_value, aql_value, precision_digits=3) == 0
            )
        )[:1]
        if plan:
            return plan.sample_size, plan.accept_qty, plan.reject_qty
        # Arrow cells of the printed table: borrow the first plan of the AQL
        # whose sample size code is greater than the requested one.
        candidates = self.plan_ids.filtered(
            lambda record: (
                record.switching_mode == switching_mode
                and float_compare(record.aql_value, aql_value, precision_digits=3) == 0
                and record.sample_size_code in GB2828_SAMPLE_SIZES
                and GB2828_SAMPLE_SIZES.get(record.sample_size_code, 0)
                >= GB2828_SAMPLE_SIZES.get(sample_size_code, 0)
            )
        ).sorted(lambda record: GB2828_SAMPLE_SIZES[record.sample_size_code])
        if candidates:
            plan = candidates[:1]
            return plan.sample_size, plan.accept_qty, plan.reject_qty
        # The missing cell is not fatal: the acceptance number is computed
        # from the standard, so an incomplete edited matrix still answers.
        return self._gb2828_plan_values(
            switching_mode,
            GB2828_SAMPLE_SIZES.get(sample_size_code, 1),
            aql_value,
        )

    def compute_sampling(self, lot_qty, level_code='II', strictness='normal',
                         aql_cr=0.0, aql_ma=0.65, aql_mi=1.5):
        """Sampling figures of the QMS plan, read from this matrix."""
        self.ensure_one()
        qty = int(round(lot_qty or 0))
        if qty <= 0:
            raise UserError(_('Lot quantity must be strictly positive for sampling.'))
        code, sample_size = self._get_lot_sample_code(qty, level_code)
        sample_qty = min(sample_size, qty)

        def cell(aql):
            if float_compare(aql or 0.0, 0.0, precision_digits=3) <= 0:
                return 0, 1
            _size, accept_qty, reject_qty = self._get_plan_cell(
                strictness, code, aql)
            return accept_qty, reject_qty

        ac_cr, re_cr = cell(aql_cr)
        ac_ma, re_ma = cell(aql_ma)
        ac_mi, re_mi = cell(aql_mi)
        return {
            'strictness': strictness,
            'sample_letter': code,
            'sample_qty': sample_qty,
            'ac_cr': ac_cr,
            're_cr': re_cr,
            'ac_ma': ac_ma,
            're_ma': re_ma,
            'ac_mi': ac_mi,
            're_mi': re_mi,
        }

    def _sampling_gap_message(self):
        """Plan cells the IQC specifications using this matrix still miss."""
        self.ensure_one()
        specs = self.env['qms.spec'].search([
            ('stage', '=', 'iqc'),
            ('sn_iqc_sampling_standard_id', '=', self.id),
            ('sn_iqc_sampling_method', '=', 'aql'),
            ('active', '=', True),
        ])
        gaps = []
        seen = set()
        for spec in specs:
            plan = spec.aql_plan_id
            if not plan:
                continue
            code, _size = self._get_lot_sample_code(
                spec.sn_iqc_sample_size or 1, plan.inspection_level)
            for aql in (plan.aql_cr, plan.aql_ma, plan.aql_mi):
                if float_compare(aql or 0.0, 0.0, precision_digits=3) <= 0:
                    continue
                key = (plan.default_strictness, code, round(aql, 3))
                if key in seen:
                    continue
                if not self._get_plan_cell(plan.default_strictness, code, aql):
                    seen.add(key)
                    gaps.append('%s / %s / AQL %g' % (
                        dict(SWITCHING_MODE_SELECTION).get(plan.default_strictness),
                        code, aql,
                    ))
        return gaps

    def action_generate_gb2828_matrix(self):
        self.ensure_one()
        created_ranges, _aligned_ranges, created_plans, _aligned_plans = \
            self._generate_gb2828_matrix(overwrite=False)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Sampling matrix generated'),
                'message': _(
                    '%(ranges)s lot ranges and %(plans)s sampling plans added '
                    'from the GB/T 2828.1 master table. Existing cells were '
                    'left untouched.',
                    ranges=created_ranges,
                    plans=created_plans,
                ),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_align_gb2828_matrix(self):
        self.ensure_one()
        _created_ranges, aligned_ranges, _created_plans, aligned_plans = \
            self._generate_gb2828_matrix(overwrite=True)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Sampling matrix aligned'),
                'message': _(
                    '%(ranges)s lot ranges and %(plans)s sampling plans '
                    'rewritten from the GB/T 2828.1 master table.',
                    ranges=aligned_ranges, plans=aligned_plans,
                ),
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    @api.model
    def action_open_sampling_matrix(self):
        return {
            'type': 'ir.actions.client',
            'tag': 'sn_wsd_iqc.sampling_matrix',
            'name': _('AQL Sampling Matrix'),
        }

    @api.model
    def get_sampling_matrix_data(self, standard_id=False, switching_mode='normal'):
        standards = self.search([('active', '=', True)], order='code, id')
        standard = self.browse(standard_id).exists() if standard_id else standards[:1]
        if not standard:
            return {
                'standards': [],
                'standard_id': False,
                'switching_mode': switching_mode,
                'levels': self._matrix_level_columns(),
                'modes': self._matrix_mode_columns(),
                'aqls': self._matrix_aql_columns(),
                'lot_rows': self._default_lot_range_rows(),
                'plan_rows': self._default_plan_rows(),
            }

        range_groups = {}
        for range_record in standard.lot_range_ids.sorted(
                lambda record: (record.lot_qty_min, record.lot_qty_max, record.id)):
            key = (range_record.lot_qty_min, range_record.lot_qty_max)
            row = range_groups.setdefault(key, {
                'lot_qty_min': range_record.lot_qty_min,
                'lot_qty_max': range_record.lot_qty_max,
                'codes': {},
            })
            row['codes'][range_record.inspection_level] = range_record.sample_size_code
        lot_rows = list(range_groups.values()) or self._default_lot_range_rows()
        for row in lot_rows:
            row.setdefault('codes', {})

        plan_groups = {}
        plans = standard.plan_ids.filtered(
            lambda plan: plan.switching_mode == switching_mode)
        for plan in plans.sorted(
                lambda record: (record.sample_size_code, record.sample_size,
                                record.aql_value, record.id)):
            row = plan_groups.setdefault(plan.sample_size_code, {
                'sample_size_code': plan.sample_size_code,
                'sample_size': plan.sample_size,
                'cells': {},
            })
            row['sample_size'] = plan.sample_size
            row['cells'][self._matrix_aql_key(plan.aql_value)] = {
                'accept_qty': plan.accept_qty,
                'reject_qty': plan.reject_qty,
            }
        plan_rows = list(plan_groups.values()) or self._default_plan_rows()
        for row in plan_rows:
            row.setdefault('cells', {})

        return {
            'standards': [
                {'id': item.id, 'display_name': item.display_name}
                for item in standards
            ],
            'standard_id': standard.id,
            'switching_mode': switching_mode,
            'levels': self._matrix_level_columns(),
            'modes': self._matrix_mode_columns(),
            'aqls': self._matrix_aql_columns(),
            'lot_rows': lot_rows,
            'plan_rows': plan_rows,
        }

    @api.model
    def save_sampling_matrix_data(self, standard_id, switching_mode, lot_rows, plan_rows):
        standard = self.browse(standard_id).exists()
        if not standard:
            raise UserError(_('Select a sampling standard before saving.'))
        if switching_mode not in dict(SWITCHING_MODE_SELECTION):
            raise UserError(_('Select a valid switching mode.'))

        range_model = self.env['sn.wsd.iqc.sampling.lot.range']
        plan_model = self.env['sn.wsd.iqc.sampling.plan']

        existing_ranges = {
            (record.lot_qty_min, record.lot_qty_max, record.inspection_level): record
            for record in standard.lot_range_ids
        }
        seen_ranges = set()
        for row in lot_rows:
            lot_qty_min = int(row.get('lot_qty_min') or 0)
            lot_qty_max = int(row.get('lot_qty_max') or 0)
            codes = row.get('codes') or {}
            for level in dict(INSPECTION_LEVEL_SELECTION):
                code = (codes.get(level) or '').strip().upper()
                key = (lot_qty_min, lot_qty_max, level)
                if not code:
                    if key in existing_ranges:
                        existing_ranges[key].unlink()
                    continue
                seen_ranges.add(key)
                values = {
                    'standard_id': standard.id,
                    'inspection_level': level,
                    'lot_qty_min': lot_qty_min,
                    'lot_qty_max': lot_qty_max,
                    'sample_size_code': code,
                }
                if key in existing_ranges:
                    existing_ranges[key].write(values)
                else:
                    range_model.create(values)
        for key, record in existing_ranges.items():
            if key not in seen_ranges:
                record.unlink()

        existing_plans = {
            (record.sample_size_code, self._matrix_aql_key(record.aql_value)): record
            for record in standard.plan_ids.filtered(
                lambda plan: plan.switching_mode == switching_mode)
        }
        seen_plans = set()
        for row in plan_rows:
            code = (row.get('sample_size_code') or '').strip().upper()
            sample_size = int(row.get('sample_size') or 0)
            if not code or sample_size <= 0:
                continue
            for aql_key, cell in (row.get('cells') or {}).items():
                accept_qty = cell.get('accept_qty')
                reject_qty = cell.get('reject_qty')
                key = (code, aql_key)
                if accept_qty in (None, '') and reject_qty in (None, ''):
                    if key in existing_plans:
                        existing_plans[key].unlink()
                    continue
                accept_qty = int(accept_qty or 0)
                reject_qty = int(reject_qty or 0)
                seen_plans.add(key)
                values = {
                    'standard_id': standard.id,
                    'switching_mode': switching_mode,
                    'sample_size_code': code,
                    'sample_size': sample_size,
                    'aql_value': self._matrix_aql_value_from_key(aql_key),
                    'accept_qty': accept_qty,
                    'reject_qty': reject_qty,
                }
                if key in existing_plans:
                    existing_plans[key].write(values)
                else:
                    plan_model.create(values)
        for key, record in existing_plans.items():
            if key not in seen_plans:
                record.unlink()

        data = self.get_sampling_matrix_data(standard.id, switching_mode)
        data['missing_plans'] = standard._sampling_gap_message()
        return data


class SnIqcSamplingLotRange(models.Model):
    _name = 'sn.wsd.iqc.sampling.lot.range'
    _description = 'Incoming Inspection Sampling Lot Range'
    _order = 'standard_id, inspection_level, lot_qty_min, id'

    standard_id = fields.Many2one(
        'sn.wsd.iqc.sampling.standard',
        string='Sampling Standard',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(
        related='standard_id.company_id',
        string='Company',
        store=True,
        index=True,
    )
    inspection_level = fields.Selection(
        INSPECTION_LEVEL_SELECTION,
        string='Inspection Level',
        required=True,
        default='g2',
        index=True,
    )
    lot_qty_min = fields.Integer(string='From Quantity', required=True, default=1)
    lot_qty_max = fields.Integer(string='To Quantity', required=True, default=1)
    sample_size_code = fields.Char(
        string='Sample Size Code', required=True, index=True)

    _lot_range_uniq = models.Constraint(
        'unique(standard_id, inspection_level, lot_qty_min, lot_qty_max)',
        'A lot range can only be recorded once per standard and inspection level.',
    )

    @api.constrains('lot_qty_min', 'lot_qty_max')
    def _check_lot_range(self):
        for record in self:
            if record.lot_qty_min < 1:
                raise ValidationError(_('The range must start at 1 or more.'))
            if record.lot_qty_max < record.lot_qty_min:
                raise ValidationError(_(
                    'The upper bound of the lot range must reach its lower bound.'))


class SnIqcSamplingPlan(models.Model):
    _name = 'sn.wsd.iqc.sampling.plan'
    _description = 'Incoming Inspection Sampling Plan'
    _order = 'standard_id, switching_mode, sample_size_code, aql_value, id'

    standard_id = fields.Many2one(
        'sn.wsd.iqc.sampling.standard',
        string='Sampling Standard',
        required=True,
        ondelete='cascade',
        index=True,
    )
    company_id = fields.Many2one(
        related='standard_id.company_id',
        string='Company',
        store=True,
        index=True,
    )
    switching_mode = fields.Selection(
        SWITCHING_MODE_SELECTION,
        string='Switching Mode',
        required=True,
        default='normal',
        index=True,
    )
    sample_size_code = fields.Char(
        string='Sample Size Code', required=True, index=True)
    sample_size = fields.Integer(string='Sample Size', required=True, default=1)
    aql_value = fields.Float(
        string='AQL', required=True, digits=(16, 3), index=True)
    accept_qty = fields.Integer(string='Accept Qty', required=True, default=0)
    reject_qty = fields.Integer(string='Reject Qty', required=True, default=1)

    _plan_uniq = models.Constraint(
        'unique(standard_id, switching_mode, sample_size_code, aql_value)',
        'A sampling plan can only be recorded once per standard, mode, code and AQL.',
    )

    @api.constrains('sample_size', 'accept_qty', 'reject_qty')
    def _check_sampling_plan(self):
        for record in self:
            if record.sample_size < 1:
                raise ValidationError(_('The sample size must be at least 1.'))
            if record.accept_qty < 0 or record.reject_qty <= record.accept_qty:
                raise ValidationError(_(
                    'The rejection number must be greater than the acceptance '
                    'number, and both must be positive.'))
