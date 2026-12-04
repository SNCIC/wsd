from datetime import date, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class SnWsdPieceRate(models.Model):
    _name = 'sn.wsd.piece.rate'
    _description = 'Piece Rate'
    _check_company_auto = True
    _order = 'product_id, operation_id, date_start desc, id'
    _rec_name = 'display_label'

    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        required=True,
        index=True,
        check_company=True,
        ondelete='restrict',
    )
    material_specification = fields.Char(
        string='Material Specification',
        related='product_id.material_specification',
    )
    product_code = fields.Char(
        string='Material Code',
        related='product_id.default_code',
        readonly=True,
    )
    product_name = fields.Char(
        string='Material Name',
        related='product_id.name',
        readonly=True,
    )
    operation_id = fields.Many2one(
        'sn.wsd.operation',
        string='Operation',
        required=True,
        index=True,
        check_company=True,
        ondelete='restrict',
    )
    price = fields.Float(
        string='Price per Unit',
        digits=(12, 5),
        required=True,
        help='Amount paid to the crew for one OK unit of this product at '
             'this operation. A rate is a version valid for a period: a '
             'change opens a new version instead of rewriting history, and '
             'settlements store a price snapshot.',
    )
    date_start = fields.Date(
        string='Effective From',
        required=True,
        index=True,
        default=fields.Date.context_today,
        help='First business day this version prices. A settlement resolves '
             'the version whose period contains its business date (the '
             'operation report date in report mode).',
    )
    date_end = fields.Date(
        string='Effective To',
        index=True,
        help='Last business day this version prices (inclusive). Leave it '
             'empty for a version that stays valid until a newer one starts.',
    )
    display_label = fields.Char(compute='_compute_display_label')
    validity_state = fields.Selection(
        [('future', 'Scheduled'),
         ('current', 'Current'),
         ('expired', 'Expired')],
        string='Validity',
        compute='_compute_validity_state',
        help='Where the version stands against today, independent of the '
             'business date a settlement resolves.',
    )
    settlement_count = fields.Integer(
        string='Settlements',
        compute='_compute_settlement_count',
        help='Non-void settlements already priced by this version. A used '
             'version keeps its price: open a new version to change it.',
    )
    is_used = fields.Boolean(
        string='Used',
        compute='_compute_settlement_count',
    )

    _sn_wsd_piece_rate_start_uniq = models.Constraint(
        'UNIQUE (company_id, product_id, operation_id, date_start)',
        'A piece rate version already starts on this date for this product '
        'and operation.',
    )

    @api.constrains('price')
    def _check_price_positive(self):
        for rate in self:
            if rate.price <= 0.0:
                raise ValidationError(_(
                    'The piece rate price must be greater than zero.'))

    @api.constrains('company_id', 'product_id', 'operation_id',
                    'date_start', 'date_end')
    def _check_period(self):
        for rate in self:
            if rate.date_end and rate.date_end < rate.date_start:
                raise ValidationError(_(
                    'The end date of the piece rate (%(end)s) cannot be '
                    'before its start date (%(start)s).',
                    end=rate.date_end, start=rate.date_start))
            others = self.search([
                ('company_id', '=', rate.company_id.id),
                ('product_id', '=', rate.product_id.id),
                ('operation_id', '=', rate.operation_id.id),
                ('id', '!=', rate.id),
            ])
            for other in others:
                other_end = other.date_end or date.max
                rate_end = rate.date_end or date.max
                if other.date_start <= rate_end and rate.date_start <= other_end:
                    raise ValidationError(_(
                        'The period %(start)s - %(end)s overlaps version '
                        '%(other)s (%(other_start)s - %(other_end)s) of the '
                        'same product and operation.',
                        start=rate.date_start, end=rate.date_end or _('open'),
                        other=other.display_label,
                        other_start=other.date_start,
                        other_end=other.date_end or _('open')))

    @api.depends('product_id.display_name', 'operation_id.display_name',
                 'date_start', 'date_end')
    def _compute_display_label(self):
        for rate in self:
            period = '%s - %s' % (rate.date_start or '...',
                                  rate.date_end or '...')
            rate.display_label = ' / '.join(filter(None, [
                rate.product_id.display_name,
                rate.operation_id.display_name,
                period,
            ]))

    @api.depends('date_start', 'date_end')
    def _compute_validity_state(self):
        today = fields.Date.context_today(self)
        for rate in self:
            if rate.date_start and rate.date_start > today:
                rate.validity_state = 'future'
            elif rate.date_end and rate.date_end < today:
                rate.validity_state = 'expired'
            else:
                rate.validity_state = 'current'

    def _compute_settlement_count(self):
        Settlement = self.env['sn.wsd.piece.settlement'].sudo()
        counts = {}
        if self.ids:
            grouped = Settlement._read_group(
                [('rate_id', 'in', self.ids), ('state', '!=', 'void')],
                ['rate_id'], ['__count'])
            counts = {rate.id: count for rate, count in grouped}
        for rate in self:
            rate.settlement_count = counts.get(rate.id, 0)
            rate.is_used = rate.settlement_count > 0

    # ------------------------------------------------------------------
    # price protection: a version that paid keeps its price
    # ------------------------------------------------------------------
    def write(self, vals):
        if 'price' in vals and not self.env.context.get(
                'sn_piece_rate_force_price'):
            used = self.filtered('is_used')
            if used:
                raise UserError(_(
                    'Piece rate %(rate)s already priced settlements: its '
                    'price is frozen. Use "Change Price" to open a new '
                    'version from a later date.',
                    rate=used[0].display_label))
        return super().write(vals)

    # ------------------------------------------------------------------
    # resolution (business date -> version)
    # ------------------------------------------------------------------
    @api.model
    def _rate_for(self, company, product, operation, date=None):
        """Version pricing ``date`` for (company, product, operation).

        The business date decides: a settlement dated before a price change
        keeps resolving the version that was valid then, exactly like the
        account resolves the operation price of a reporting date.
        """
        if not company or not product or not operation:
            return self.browse()
        date = date or fields.Date.context_today(self)
        return self.search([
            ('company_id', '=', company.id),
            ('product_id', '=', product.id),
            ('operation_id', '=', operation.id),
            ('date_start', '<=', date),
            '|',
            ('date_end', '=', False),
            ('date_end', '>=', date),
        ], order='date_start desc, id desc', limit=1)

    # ------------------------------------------------------------------
    # versioning (manual change, daily price entry, account import)
    # ------------------------------------------------------------------
    @api.model
    def _ensure_version(self, company, product, operation, price,
                        date=None, date_end=False):
        """Get or create the version starting on ``date``.

        Returns ``(rate, action)`` with action in ``unchanged``, ``updated``,
        ``created`` or ``skipped`` (non-positive price). A version that
        already priced settlements is never rewritten: it is closed the day
        before ``date`` and a new version starts, which is how the account
        keeps a price change out of the periods already paid.
        """
        Rate = self.sudo()
        if not company or not product or not operation:
            return Rate.browse(), 'skipped'
        price = float(price or 0.0)
        if price <= 0.0:
            return Rate.browse(), 'skipped'
        date = date or fields.Date.context_today(self)
        base_domain = [
            ('company_id', '=', company.id),
            ('product_id', '=', product.id),
            ('operation_id', '=', operation.id),
        ]
        exact = Rate.search(base_domain + [('date_start', '=', date)],
                            limit=1)
        if exact:
            vals = {}
            if self._price_differs(exact.price, price):
                vals['price'] = price
            if date_end is not False and exact.date_end != (date_end or False):
                vals['date_end'] = date_end or False
            if vals:
                exact.with_context(sn_piece_rate_force_price=True).write(vals)
                return exact, 'updated'
            return exact, 'unchanged'
        covering = self._rate_for(company, product, operation, date)
        if covering and not self._price_differs(covering.price, price):
            return covering, 'unchanged'
        following = Rate.search(
            base_domain + [('date_start', '>', date)],
            order='date_start asc', limit=1)
        end = date_end or False
        if following and (not end or end >= following.date_start):
            end = following.date_start - timedelta(days=1)
        elif not end and covering and covering.date_end:
            end = covering.date_end
        if covering and covering.date_start < date:
            covering.with_context(sn_piece_rate_force_price=True).write({
                'date_end': date - timedelta(days=1),
            })
        rate = Rate.create({
            'company_id': company.id,
            'product_id': product.id,
            'operation_id': operation.id,
            'price': price,
            'date_start': date,
            'date_end': end,
        })
        return rate, 'created'

    @api.model
    def _price_differs(self, left, right):
        return round(float(left) - float(right), 5) != 0.0

    def action_open_change_wizard(self):
        """Open the price change wizard on this version."""
        self.ensure_one()
        if not isinstance(self.id, int):
            raise UserError(_('Save the rate before changing its price.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Change Price'),
            'res_model': 'sn.wsd.piece.rate.change.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_rate_id': self.id},
        }

    def action_view_versions(self):
        """Every version of the same product and operation, newest first."""
        self.ensure_one()
        if not isinstance(self.id, int):
            raise UserError(_('Save the rate first.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Piece Rate Versions'),
            'res_model': 'sn.wsd.piece.rate',
            'view_mode': 'list,form',
            'domain': [
                ('company_id', '=', self.company_id.id),
                ('product_id', '=', self.product_id.id),
                ('operation_id', '=', self.operation_id.id),
            ],
        }

    def _apply_price_change(self, price, date_start):
        """Open a new version of this rate from ``date_start``."""
        self.ensure_one()
        if price <= 0.0:
            raise ValidationError(_(
                'The piece rate price must be greater than zero.'))
        if not date_start:
            raise ValidationError(_(
                'Select the date the new price starts on.'))
        if date_start <= self.date_start:
            raise UserError(_(
                'The new price must start after %(start)s, the start of the '
                'version being replaced.',
                start=self.date_start))
        following = self.search([
            ('company_id', '=', self.company_id.id),
            ('product_id', '=', self.product_id.id),
            ('operation_id', '=', self.operation_id.id),
            ('date_start', '>', date_start),
        ], order='date_start asc', limit=1)
        if following:
            date_end = following.date_start - timedelta(days=1)
        elif self.date_end and self.date_end > date_start:
            date_end = self.date_end
        else:
            date_end = False
        if not self.date_end or self.date_end >= date_start:
            self.write({'date_end': date_start - timedelta(days=1)})
        return self.create({
            'company_id': self.company_id.id,
            'product_id': self.product_id.id,
            'operation_id': self.operation_id.id,
            'price': price,
            'date_start': date_start,
            'date_end': date_end,
        })
