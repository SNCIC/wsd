# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


AQL_LEVEL_SELECTION = [
    ('S-1', 'Special S-1'),
    ('S-2', 'Special S-2'),
    ('S-3', 'Special S-3'),
    ('S-4', 'Special S-4'),
    ('I', 'General Level I'),
    ('II', 'General Level II'),
    ('III', 'General Level III'),
]

AQL_STRICTNESS_SELECTION = [
    ('normal', 'Normal'),
    ('tightened', 'Tightened'),
    ('reduced', 'Reduced'),
]


class QmsAqlTable(models.Model):
    _name = 'qms.aql.table'
    _description = 'GB/T 2828.1 AQL Sampling Table Row'
    _order = 'level, strictness, aql_value, lot_min, id'

    _lot_range_valid = models.Constraint(
        'CHECK (lot_min >= 1 AND lot_max >= lot_min AND sample_qty >= 1 AND ac >= 0 AND re > ac)',
        'Invalid AQL table bounds: ensure lot_min >= 1, lot_max >= lot_min, sample_qty >= 1, and re > ac >= 0.',
    )

    level = fields.Selection(
        AQL_LEVEL_SELECTION,
        string='Inspection Level',
        default='II',
        required=True,
        index=True,
    )
    strictness = fields.Selection(
        AQL_STRICTNESS_SELECTION,
        string='Strictness',
        default='normal',
        required=True,
        index=True,
    )
    aql_value = fields.Float(
        string='AQL Value',
        digits=(16, 3),
        required=True,
        index=True,
    )
    lot_min = fields.Integer(string='Lot Size Min', required=True)
    lot_max = fields.Integer(string='Lot Size Max', required=True)
    sample_letter = fields.Char(string='Code Letter', required=True)
    sample_qty = fields.Integer(string='Sample Qty', required=True)
    ac = fields.Integer(string='Ac (Accept)', required=True)
    re = fields.Integer(string='Re (Reject)', required=True)

    @api.model
    def _lookup_row(self, level, strictness, aql_value, lot_qty):
        """Find the matching GB/T 2828.1 row for level, strictness, AQL value, and lot size."""
        qty = max(1, int(lot_qty))
        row = self.search([
            ('level', '=', level),
            ('strictness', '=', strictness),
            ('aql_value', '=', aql_value),
            ('lot_min', '<=', qty),
            ('lot_max', '>=', qty),
        ], limit=1)
        if not row:
            # Fallback to the largest lot_max row for this (level, strictness, aql_value)
            row = self.search([
                ('level', '=', level),
                ('strictness', '=', strictness),
                ('aql_value', '=', aql_value),
            ], order='lot_max desc, id desc', limit=1)
        return row


class QmsAqlPlan(models.Model):
    _name = 'qms.aql.plan'
    _description = 'GB/T 2828.1 AQL Sampling Plan'
    _order = 'code, id'
    _check_company_auto = True

    _code_company_uniq = models.Constraint(
        'unique (code, company_id)',
        'AQL plan code must be unique per company.',
    )

    name = fields.Char(string='Plan Name', required=True)
    code = fields.Char(string='Plan Code', required=True, index=True)
    inspection_level = fields.Selection(
        AQL_LEVEL_SELECTION,
        string='Inspection Level',
        default='II',
        required=True,
    )
    default_strictness = fields.Selection(
        AQL_STRICTNESS_SELECTION,
        string='Default Strictness',
        default='normal',
        required=True,
    )
    aql_cr = fields.Float(string='Critical AQL (CR)', default=0.0, digits=(16, 3))
    aql_ma = fields.Float(string='Major AQL (MA)', default=0.65, digits=(16, 3))
    aql_mi = fields.Float(string='Minor AQL (MI)', default=1.5, digits=(16, 3))
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )

    @api.constrains('aql_cr', 'aql_ma', 'aql_mi')
    def _check_aql_non_negative(self):
        for plan in self:
            if plan.aql_cr < 0 or plan.aql_ma < 0 or plan.aql_mi < 0:
                raise ValidationError(_('AQL values cannot be negative.'))

    def _get_effective_strictness(self, product=None, partner=None, stage='iqc'):
        """Dynamic GB/T 2828.1 switching rules based on recent inspection history.

        - 2 or more failures in the last 5 completed lots -> tightened
        - 5 consecutive passes -> reduced
        - Otherwise -> default_strictness
        """
        self.ensure_one()
        if not product or stage != 'iqc':
            return self.default_strictness

        domain = [
            ('stage', '=', 'iqc'),
            ('product_id', '=', product.id),
            ('state', '=', 'done'),
            ('result', 'in', ('pass', 'fail')),
        ]
        if partner:
            domain.append(('partner_id', '=', partner.id))

        recent = self.env['qms.inspection'].search(domain, order='id desc', limit=5)
        if not recent:
            return self.default_strictness

        fail_count = len(recent.filtered(lambda r: r.result == 'fail'))
        if fail_count >= 2:
            return 'tightened'
        if len(recent) >= 5 and fail_count == 0:
            return 'reduced'
        return self.default_strictness

    def compute_sampling(self, lot_qty, strictness=None, product=None, partner=None, stage='iqc'):
        """Calculate sample size and Ac/Re thresholds for CR, MA, and MI."""
        self.ensure_one()
        qty = int(lot_qty or 0)
        if qty <= 0:
            raise UserError(_('Lot quantity must be strictly positive for AQL sampling.'))

        eff_strictness = strictness or self._get_effective_strictness(
            product=product, partner=partner, stage=stage,
        )
        table_model = self.env['qms.aql.table']

        ma_row = table_model._lookup_row(self.inspection_level, eff_strictness, self.aql_ma, qty) if self.aql_ma > 0 else False
        mi_row = table_model._lookup_row(self.inspection_level, eff_strictness, self.aql_mi, qty) if self.aql_mi > 0 else False

        if not ma_row and not mi_row:
            raise UserError(_(
                'No AQL table entries found for level %(level)s, strictness %(strict)s, AQL MA=%(ma)s / MI=%(mi)s.',
                level=self.inspection_level,
                strict=eff_strictness,
                ma=self.aql_ma,
                mi=self.aql_mi,
            ))

        base_sample = max(
            ma_row.sample_qty if ma_row else 0,
            mi_row.sample_qty if mi_row else 0,
        )
        sample_qty = min(qty, max(1, base_sample))
        sample_letter = (ma_row.sample_letter if ma_row else False) or (mi_row.sample_letter if mi_row else '')

        return {
            'strictness': eff_strictness,
            'sample_letter': sample_letter,
            'sample_qty': sample_qty,
            'ac_cr': 0,
            're_cr': 1,
            'ac_ma': ma_row.ac if ma_row else 0,
            're_ma': ma_row.re if ma_row else 1,
            'ac_mi': mi_row.ac if mi_row else 0,
            're_mi': mi_row.re if mi_row else 1,
        }
