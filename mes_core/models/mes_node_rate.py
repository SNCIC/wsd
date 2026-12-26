# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

RATE_DIGITS = (12, 5)


class MesNodeRate(models.Model):
    """Piece-rate unit price of a process node, versioned by effective period.

    A price is a version valid for a period, resolved by the business date of
    the document that consumes it (the work report date of a settlement, the
    quotation date of an estimate). A used version keeps its price: a change
    opens a new version and closes the previous one the day before, so periods
    already paid never move.

    ``mes.route.node.piece_unit_price`` remains the price in force today, what
    the route designer, the work report default and the account route line
    read; this table is the history behind it.
    """

    _name = 'mes.node.rate'
    _description = 'MES Process Node Piece Rate Version'
    _order = 'node_id, date_start desc, id desc'
    _rec_name = 'display_label'

    node_id = fields.Many2one(
        'mes.route.node',
        string='Process Node',
        required=True,
        index=True,
        ondelete='cascade',
    )
    route_id = fields.Many2one(
        'mes.route',
        string='Route',
        related='node_id.route_id',
        store=True,
        index=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        related='node_id.route_id.company_id',
        store=True,
        index=True,
    )
    price = fields.Float(
        string='Price per Unit',
        digits=RATE_DIGITS,
        required=True,
        help='Amount paid to the crew for one OK unit of this node. A rate is '
             'a version valid for a period: a change opens a new version '
             'instead of rewriting history, and work report lines store a '
             'price snapshot.',
    )
    piece_rate_factor = fields.Float(
        string='Pay Ratio',
        digits=RATE_DIGITS,
        default=0.0,
        help='Share of the process amount paid to the crew when the batch '
             'work report runs in ratio (split by weight) mode: the process '
             'amount is good qty x unit price x this ratio, shared across '
             'the operators by their weights. 0 = not maintained, and '
             'ratio-based reporting stays blocked until a version with a '
             'ratio covers the report date (quantity mode ignores it). '
             'Frozen with the price once the version paid reports.',
    )
    date_start = fields.Date(
        string='Effective From',
        required=True,
        index=True,
        default=fields.Date.context_today,
        help='First business day this version prices. A work report resolves '
             'the version whose period contains its business date.',
    )
    date_end = fields.Date(
        string='Effective To',
        index=True,
        help='Last business day this version prices (inclusive). Leave it '
             'empty for a version that stays valid until a newer one starts.',
    )
    display_label = fields.Char(compute='_compute_display_label')
    validity_state = fields.Selection(
        [
            ('future', 'Scheduled'),
            ('current', 'Current'),
            ('expired', 'Expired'),
        ],
        string='Validity',
        compute='_compute_validity_state',
        search='_search_validity_state',
        help='Where the version stands against today, independent of the '
             'business date a work report resolves.',
    )
    report_line_count = fields.Integer(
        string='Work Report Lines',
        compute='_compute_report_line_count',
        help='Work report lines priced by this version. A used version keeps '
             'its price: open a new version to change it.',
    )
    is_used = fields.Boolean(
        string='Used',
        compute='_compute_report_line_count',
    )

    _node_rate_start_uniq = models.Constraint(
        'UNIQUE (node_id, date_start)',
        'A piece rate version already starts on this date for this process '
        'node.',
    )
    _price_positive = models.Constraint(
        'CHECK(price > 0)',
        'The piece rate price must be greater than zero.',
    )
    _factor_non_negative = models.Constraint(
        'CHECK(piece_rate_factor >= 0)',
        'The pay ratio cannot be negative (0 = not maintained).',
    )
    _period_valid = models.Constraint(
        'CHECK(date_end IS NULL OR date_end >= date_start)',
        'The end date of the piece rate cannot be before its start date.',
    )

    @api.constrains('node_id', 'date_start', 'date_end')
    def _check_period_overlap(self):
        for rate in self:
            domain = [
                ('node_id', '=', rate.node_id.id),
                ('id', '!=', rate.id),
            ]
            others = self.sudo().search(domain)
            for other in others:
                other_end = other.date_end or fields.Date.to_date('9999-12-31')
                rate_end = rate.date_end or fields.Date.to_date('9999-12-31')
                if other.date_start <= rate_end and rate.date_start <= other_end:
                    raise ValidationError(_(
                        'The period %(start)s - %(end)s overlaps version '
                        '%(other)s (%(other_start)s - %(other_end)s) of the '
                        'same process node.',
                        start=rate.date_start,
                        end=rate.date_end or _('open'),
                        other=other.display_label,
                        other_start=other.date_start,
                        other_end=other.date_end or _('open'),
                    ))

    @api.depends('node_id.display_name', 'route_id.display_name',
                 'date_start', 'date_end')
    def _compute_display_label(self):
        for rate in self:
            period = '%s - %s' % (rate.date_start or '...',
                                  rate.date_end or '...')
            rate.display_label = ' / '.join(filter(None, [
                rate.node_id.display_name,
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

    @api.model
    def _search_validity_state(self, operator, value):
        """Search the period state, which is computed against today."""
        today = fields.Date.context_today(self)
        values = value if isinstance(value, (list, tuple)) else [value]
        domains = []
        for state in values:
            if state == 'current':
                domains.append(['&', ('date_start', '<=', today),
                                '|', ('date_end', '=', False),
                                ('date_end', '>=', today)])
            elif state == 'future':
                domains.append([('date_start', '>', today)])
            elif state == 'expired':
                domains.append(['&', ('date_end', '!=', False),
                                ('date_end', '<', today)])
        if not domains:
            return []
        domain = domains[0]
        for extra in domains[1:]:
            domain = ['|'] + domain + extra
        if operator in ('!=', 'not in'):
            return ['!'] + domain
        return domain

    def _compute_report_line_count(self):
        Line = self.env['mes.work.report.line'].sudo()
        counts = {}
        if self.ids:
            grouped = Line._read_group(
                [('node_rate_id', 'in', self.ids)],
                ['node_rate_id'],
                ['__count'],
            )
            counts = {rate.id: count for rate, count in grouped}
        for rate in self:
            rate.report_line_count = counts.get(rate.id, 0)
            rate.is_used = rate.report_line_count > 0

    # ------------------------------------------------------------------
    # price protection: a version that paid keeps its price
    # ------------------------------------------------------------------
    def write(self, vals):
        # the price and the pay ratio of a version that already paid are
        # frozen together: history keeps the exact figures it settled with
        if {'price', 'piece_rate_factor'} & vals.keys() and not self.env.context.get(
                'mes_node_rate_force_price'):
            used = self.filtered('is_used')
            if used:
                raise UserError(_(
                    'Piece rate %(rate)s already priced work reports: its '
                    'price and pay ratio are frozen. Use "Change Price" to '
                    'open a new version from a later date.',
                    rate=used[0].display_label,
                ))
        return super().write(vals)

    # ------------------------------------------------------------------
    # resolution (business date -> version)
    # ------------------------------------------------------------------
    @api.model
    def _rate_for(self, node, date=None):
        """Version pricing ``date`` for a process node.

        The business date decides: a work report dated before a price change
        keeps resolving the version that was valid then, exactly like the
        account resolves the operation price of a reporting date.
        """
        if not node:
            return self.browse()
        date = date or fields.Date.context_today(self)
        return self.sudo().search([
            ('node_id', '=', node.id),
            ('date_start', '<=', date),
            '|',
            ('date_end', '=', False),
            ('date_end', '>=', date),
        ], order='date_start desc, id desc', limit=1)

    @api.model
    def _price_for(self, node, date=None):
        """Price of the node on the business date, with a safe fallback.

        Falls back to the earliest known version when the date precedes every
        version, then to the price carried by the node itself (the price in
        force today) when the node has no version at all.
        """
        if not node:
            return 0.0
        rate = self._rate_for(node, date)
        if rate:
            return rate.price
        date = date or fields.Date.context_today(self)
        first = self.sudo().search(
            [('node_id', '=', node.id)],
            order='date_start asc, id asc', limit=1)
        if first and date < first.date_start:
            return first.price
        return node.piece_unit_price or 0.0

    # ------------------------------------------------------------------
    # versioning (manual change, account import, node edit)
    # ------------------------------------------------------------------
    @api.model
    def _ensure_version(self, node, price, date=None, piece_rate_factor=None):
        """Get or create the version of ``node`` starting on ``date``.

        Returns ``(rate, action)`` with action in ``unchanged``, ``updated``,
        ``created`` or ``skipped`` (non-positive price). A version that
        already priced work reports is never rewritten by a later change: it
        is closed the day before ``date`` and a new version starts, which is
        how a price change stays out of the periods already paid.
        """
        Rate = self.sudo()
        if not node:
            return Rate.browse(), 'skipped'
        price = float(price or 0.0)
        if price <= 0.0:
            return Rate.browse(), 'skipped'
        if piece_rate_factor is not None:
            piece_rate_factor = max(0.0, float(piece_rate_factor or 0.0))
        date = date or fields.Date.context_today(self)
        base_domain = [('node_id', '=', node.id)]
        exact = Rate.search(base_domain + [('date_start', '=', date)], limit=1)
        if exact:
            if self._price_differs(exact.price, price) or (
                piece_rate_factor is not None
                and self._price_differs(exact.piece_rate_factor, piece_rate_factor)
            ):
                vals = {'price': price}
                if piece_rate_factor is not None:
                    vals['piece_rate_factor'] = piece_rate_factor
                exact.with_context(mes_node_rate_force_price=True).write(vals)
                return exact, 'updated'
            return exact, 'unchanged'
        covering = self._rate_for(node, date)
        if covering and not self._price_differs(covering.price, price):
            return covering, 'unchanged'
        following = Rate.search(
            base_domain + [('date_start', '>', date)],
            order='date_start asc', limit=1)
        end = following.date_start - timedelta(days=1) if following else False
        if covering and covering.date_start < date:
            covering.with_context(mes_node_rate_force_price=True).write({
                'date_end': date - timedelta(days=1),
            })
        rate = Rate.create({
            'node_id': node.id,
            'price': price,
            'piece_rate_factor': piece_rate_factor or 0.0,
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
        return {
            'type': 'ir.actions.act_window',
            'name': _('Change Price'),
            'res_model': 'mes.node.rate.change.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_rate_id': self.id},
        }

    def action_view_versions(self):
        """Every version of the same process node, newest first."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Piece Rate Versions'),
            'res_model': 'mes.node.rate',
            'view_mode': 'list,form',
            'domain': [('node_id', '=', self.node_id.id)],
        }

    def _apply_price_change(self, price, date_start, piece_rate_factor=None):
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
                'current version.',
                start=self.date_start,
            ))
        rate, _action = self.env['mes.node.rate']._ensure_version(
            self.node_id, price, date=date_start,
            piece_rate_factor=(
                self.piece_rate_factor if piece_rate_factor is None
                else piece_rate_factor),
        )
        self._sync_node_price(date_start)
        return rate

    def _sync_node_price(self, date=None):
        """Keep the node price (the value in force today) aligned with the versions."""
        today = fields.Date.context_today(self)
        for node in self.mapped('node_id'):
            price = self.env['mes.node.rate']._price_for(node, today)
            if self.env['mes.node.rate']._price_differs(
                    node.piece_unit_price, price):
                node.with_context(mes_skip_rate_version=True).write({
                    'piece_unit_price': price,
                })
