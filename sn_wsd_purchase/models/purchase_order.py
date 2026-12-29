from decimal import Decimal
from datetime import datetime

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import formatLang
from odoo.tools.float_utils import float_compare, float_round
from odoo.tools.misc import NON_BREAKING_SPACE, format_amount, get_lang

from .demand_source import demand_source_create_values


def cncurrency(value, capital=True, prefix=False, classical=None):
    """Convert a decimal amount to Chinese currency wording."""
    if classical is None:
        classical = True if capital else False

    prefix = '人民币' if prefix is True else ''
    dunit = ('角', '分')
    if capital:
        num = ('零', '壹', '贰', '叁', '肆', '伍', '陆', '柒', '捌', '玖')
        iunit = [
            None, '拾', '佰', '仟', '万', '拾', '佰', '仟',
            '亿', '拾', '佰', '仟', '万', '拾', '佰', '仟',
        ]
    else:
        num = ('〇', '一', '二', '三', '四', '五', '六', '七', '八', '九')
        iunit = [
            None, '十', '百', '千', '万', '十', '百', '千',
            '亿', '十', '百', '千', '万', '十', '百', '千',
        ]
    iunit[0] = '元' if classical else '圆'

    value = Decimal(str(value)).quantize(Decimal('0.01'))

    if value < 0:
        prefix += '负'
        value = -value

    amount_text = str(value)
    if len(amount_text) > 19:
        raise ValueError('Amount is too large to convert to Chinese currency wording.')
    integer_text, decimal_text = amount_text.split('.')
    integer_text = integer_text[::-1]
    result = []

    if value == 0:
        return prefix + num[0] + iunit[0] + '整'

    has_zero = decimal_text == '00'
    if decimal_text[1] != '0':
        result.extend((dunit[1], num[int(decimal_text[1])]))
    else:
        result.append('整')
    if decimal_text[0] != '0':
        result.extend((dunit[0], num[int(decimal_text[0])]))

    if integer_text == '0':
        if has_zero:
            result.pop()
        result.append(prefix)
        result.reverse()
        return ''.join(result)

    for index, digit in enumerate(integer_text):
        digit = int(digit)
        if index % 4 == 0:
            if index == 8 and result[-1] == iunit[4]:
                result.pop()
            result.append(iunit[index])
            if digit:
                result.append(num[digit])
                has_zero = False
        elif digit:
            result.extend((iunit[index], num[digit]))
            has_zero = False
        elif not has_zero:
            result.append(num[0])
            has_zero = True

    result.append(prefix)
    result.reverse()
    return ''.join(result)


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    # Order reference of the official model, tracked so that a manual
    # renumbering leaves a trace in the chatter. Odoo 19 merges the inherited
    # definition, so required/index/copy/default stay as the official ones.
    name = fields.Char(tracking=True)

    @staticmethod
    def _strip_trailing_zeroes(value, decimal_point):
        """Remove insignificant decimal zeroes without changing integer zeroes."""
        decimal_position = value.rfind(decimal_point)
        if decimal_position == -1:
            return value
        return value[:decimal_position] + value[decimal_position:].rstrip('0').rstrip(decimal_point)

    def _format_contract_quantity(self, value):
        """Format a quantity using the Product Unit precision without trailing zeroes."""
        precision = self.env['decimal.precision'].precision_get('Product Unit')
        formatted = formatLang(self.env, value, digits=precision)
        decimal_point = get_lang(self.env).decimal_point
        return self._strip_trailing_zeroes(formatted, decimal_point)

    def _format_contract_amount(self, value):
        """Format a detail amount using the currency precision without trailing zeroes."""
        currency = self.currency_id or self.company_id.currency_id
        return format_amount(self.env, value, currency, trailing_zeroes=False)

    def _format_contract_unit_price(self, value):
        """Format a unit price using Product Price precision without trailing zeroes."""
        currency = self.currency_id or self.company_id.currency_id
        formatted = formatLang(self.env, value, dp='Product Price')
        formatted = self._strip_trailing_zeroes(formatted, get_lang(self.env).decimal_point)
        symbol = currency.symbol or ''
        if currency.position == 'before':
            return f'{symbol}{NON_BREAKING_SPACE}{formatted}'
        return f'{formatted}{NON_BREAKING_SPACE}{symbol}'

    def _format_contract_total(self, value):
        """Format a contract summary amount with exactly two decimal places."""
        currency = self.currency_id or self.company_id.currency_id
        formatted = formatLang(self.env, value, digits=2)
        symbol = currency.symbol or ''
        if currency.position == 'before':
            return f'{symbol}{NON_BREAKING_SPACE}{formatted}'
        return f'{formatted}{NON_BREAKING_SPACE}{symbol}'

    def _format_contract_yuan(self, value):
        """Format an amount with a forced CNY symbol prefix and two decimals.

        Used by the contract footer (untaxed amount and VAT amount) to keep
        the printed output aligned with the Chinese purchase contract layout
        regardless of the configured currency symbol position.
        """
        formatted = formatLang(self.env, value, digits=2)
        return f'\u00a5{NON_BREAKING_SPACE}{formatted}'

    def _get_contract_address(self, partner):
        """Return a contract address from the largest region to the smallest."""
        self.ensure_one()
        address_parts = (
            partner.state_id.name,
            partner.city,
            partner.street2,
            partner.street,
        )
        return ' '.join(part.strip() for part in address_parts if part and part.strip())

    def _format_contract_date(self, value):
        """Return a contract date in YYYY/M/D format."""
        self.ensure_one()
        if not value:
            return ''
        if isinstance(value, datetime):
            value = value.date()
        return f'{value.year}/{value.month}/{value.day}'

    amount_total_chinese = fields.Char(
        string='Total Amount in Chinese',
        compute='_compute_amount_total_chinese',
    )
    amount_untaxed_chinese = fields.Char(
        string='Untaxed Amount in Chinese',
        compute='_compute_amount_total_chinese',
    )
    amount_tax_chinese = fields.Char(
        string='Tax Amount in Chinese',
        compute='_compute_amount_total_chinese',
    )

    contract_number = fields.Char(
        string='Contract Number',
        copy=True,
        help='Contract number printed on the purchase contract.',
    )
    signing_date = fields.Date(
        string='Signing Date',
        copy=True,
        help='Date printed as the contract signing date.',
    )
    signing_location = fields.Char(
        string='Signing Location',
        copy=True,
        default='浙江省温州乐清市',
    )
    contract_attachment_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='purchase_order_contract_attachment_rel',
        column1='purchase_order_id',
        column2='attachment_id',
        string='Contract Attachments',
        copy=True,
    )
    has_contract_attachment = fields.Boolean(
        string='Contract Attached',
        compute='_compute_has_contract_attachment',
        store=True,
    )
    sync_price_to_vendor_pricelist = fields.Boolean(
        string='Update Vendor Pricelist',
        default=True,
        copy=True,
        help="Write the unit prices and discounts changed on the order lines back "
             "to the vendor pricelist of the order vendor when the order is "
             "confirmed, so that the next purchase order defaults to them.",
    )

    # Sale information of the replenishment need, read from the sale
    # references forwarded by the replenishment report.
    sn_sale_order_names = fields.Char(
        string='Sale Orders',
        compute='_compute_sn_sale_info',
        store=False,
        help='Sales orders behind the replenishment need of this purchase order.',
    )
    sn_sale_contract_number = fields.Char(
        string='Sale Contract Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Contract number of the source sales orders. Empty contract numbers '
             'fall back to the order number.',
    )
    sn_sale_supply_order_number = fields.Char(
        string='Sale Supply Order Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Supply order number the customer issued for the source sales orders.',
    )
    sn_sale_asset_number = fields.Char(
        string='Sale Asset Number',
        compute='_compute_sn_sale_info',
        store=False,
        help='Asset number the customer assigned to the equipment of the source '
             'sales orders.',
    )

    @api.depends('contract_attachment_ids')
    def _compute_has_contract_attachment(self):
        for order in self:
            order.has_contract_attachment = bool(order.contract_attachment_ids)

    @api.depends('reference_ids')
    def _compute_sn_sale_info(self):
        """Sale information of the sale references carried by the PO."""
        for order in self:
            sales = order.reference_ids.sale_ids
            order.sn_sale_order_names = ', '.join(sorted(set(sales.mapped('name'))))
            has_contract = 'contract_number' in sales._fields
            order.sn_sale_contract_number = ', '.join(sorted({
                sale.contract_number or sale.name
                for sale in sales if has_contract
            }))
            supply_numbers = sales.mapped('sn_supply_order_number') \
                if 'sn_supply_order_number' in sales._fields else []
            order.sn_sale_supply_order_number = ', '.join(sorted({
                number for number in supply_numbers if number
            }))
            asset_numbers = sales.mapped('sn_asset_number') \
                if 'sn_asset_number' in sales._fields else []
            order.sn_sale_asset_number = ', '.join(sorted({
                number for number in asset_numbers if number
            }))

    @api.depends('amount_total', 'amount_untaxed', 'amount_tax')
    def _compute_amount_total_chinese(self):
        for order in self:
            order.amount_total_chinese = cncurrency(order.amount_total, prefix=True)
            order.amount_untaxed_chinese = cncurrency(order.amount_untaxed, prefix=True)
            order.amount_tax_chinese = cncurrency(order.amount_tax, prefix=True)

    def _prepare_supplier_info(self, partner, line, price, currency):
        """Vendor pricelist entry created for an unknown vendor of a line."""
        return {
            'partner_id': partner.id,
            'sequence': max(line.product_id.seller_ids.mapped('sequence')) + 1
            if line.product_id.seller_ids else 1,
            'min_qty': 1.0,
            'price': price,
            'currency_id': currency.id,
            'discount': line.discount,
            'delay': 0,
        }

    def _add_supplier_to_product(self):
        """Register the vendor of the order on its products when confirmed.

        20.0 no longer adds the vendor to the product on confirmation; this
        company relies on it, so the 19.0 behaviour is kept here: an unknown
        vendor (limited to 10 vendors per product) is added with the price of
        the line, then the manually changed prices are synced to the vendor
        pricelist.
        """
        for order in self:
            for line in order.order_line:
                # Do not add a contact as a supplier
                partner = order.partner_id.parent_id or order.partner_id
                already_seller = (partner | order.partner_id) & line.product_id.seller_ids.partner_id
                if line.product_id and not already_seller and len(line.product_id.seller_ids) <= 10:
                    price = line.price_unit
                    # The vendor price is expressed in the template unit.
                    default_uom = line.product_id.product_tmpl_id.uom_id
                    if line.uom_id and default_uom != line.uom_id:
                        price = line.uom_id._compute_price(price, default_uom)
                    supplierinfo = order._prepare_supplier_info(partner, line, price, line.currency_id)
                    # When the order partner is a contact address, the entry is
                    # created on the parent company with the product name and code.
                    if line.selected_seller_id:
                        supplierinfo['product_name'] = line.selected_seller_id.product_name
                        supplierinfo['product_code'] = line.selected_seller_id.product_code
                        supplierinfo['uom_id'] = line.uom_id.id
                    # The vendor is added regardless of the user access rights.
                    line.product_id.product_tmpl_id.sudo().write({
                        'seller_ids': [Command.create(supplierinfo)],
                    })
        self._sync_vendor_pricelist_prices()

    def _sync_vendor_pricelist_prices(self):
        """Remember the prices changed on the order as the default vendor prices."""
        for order in self:
            if not order.sync_price_to_vendor_pricelist:
                continue
            order.order_line._sync_price_to_vendor_pricelist()

    sn_reviewer_id = fields.Many2one(
        'res.users',
        string='Reviewer',
        copy=False,
        readonly=True,
        index=True,
        help="The user who confirmed the order. In this company the confirmation is "
             "the review of the purchase (the approval is a second step), so this is "
             "the reviewer a document carries to the account.",
    )

    sn_missing_receipt = fields.Boolean(
        string='Missing Receipt',
        compute='_compute_sn_missing_receipt',
        help="Set when the order is confirmed, the final storage of a quantity "
             "is still expected and no reception move of the order is open. "
             "Only then is the missing receipt not reachable from the standard flow.",
    )

    def button_confirm(self):
        """Remember who reviewed the order: the user who confirms it."""
        for order in self:
            if order.state not in ('draft', 'sent') or order._confirmation_error_message():
                continue
            order._add_supplier_to_product()
        result = super().button_confirm()
        reviewed = self.filtered(lambda order: order.state in ('purchase', 'to approve'))
        if reviewed:
            reviewed.write({'sn_reviewer_id': self.env.user.id})
        return result

    def _sn_get_open_reception_pickings(self):
        """Pickings of the order whose reception chain is still open."""
        self.ensure_one()
        chain, _origin = self.order_line._sn_get_reception_chain()
        pickings = chain.picking_id | self.picking_ids
        return pickings.filtered(
            lambda picking: picking.state not in ('done', 'cancel')
        )

    @api.depends(
        'state',
        'order_line.product_qty',
        'order_line.qty_received',
        'order_line.move_ids.state',
        'picking_ids.state',
    )
    def _compute_sn_missing_receipt(self):
        for order in self:
            chain, _origin = order.order_line._sn_get_reception_chain()
            has_open_receipt = bool(
                (chain.filtered(
                    lambda move: move.state not in ('done', 'cancel'))
                 )
                or (order.picking_ids.filtered(
                    lambda picking: picking.state not in ('done', 'cancel')))
            )
            has_missing_qty = any(
                line.uom_id.compare(line.product_qty - line.qty_received, 0.0) > 0
                for line in order.order_line
                if not line.display_type and line.product_id.type == 'consu'
            )
            order.sn_missing_receipt = (
                order.state == 'purchase' and has_missing_qty and not has_open_receipt
            )

    def action_sn_create_missing_receipt(self):
        """Open or create the receipt of the quantity still expected.

        The standard Receive button disappears as soon as every receipt of the
        order is done or cancelled: that happens when the goods are received in
        full and part of them is returned to the vendor, or when a partial
        receipt is validated without backorder. The receipt is rebuilt here with
        the same logic used when the order is confirmed, so the new moves stay
        linked to the order lines and feed the received quantity.

        The reception is followed through its whole chain (receipt, quality
        control and storage): an order whose goods are still moving downstream
        is simply sent to the open transfer instead of raising a second
        reception on top of it. The new receipt covers the quantity that is not
        finally stored yet.
        """
        self.ensure_one()
        if self.state != 'purchase':
            raise UserError(_("A missing receipt can only be created on a confirmed purchase order."))
        pickings = self._sn_get_open_reception_pickings()
        if not pickings:
            if not self.sn_missing_receipt:
                raise UserError(_("There is no quantity left to receive on this purchase order."))
            self.with_context(sn_create_missing_receipt=True)._create_picking()
            self.invalidate_recordset(['picking_ids'])
            pickings = self._sn_get_open_reception_pickings()
        if not pickings:
            raise UserError(_(
                "No receipt was created: the order lines must hold a storable product "
                "with a quantity left to receive."
            ))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Receipt'),
            'res_model': 'stock.picking',
            'res_id': pickings[0].id,
            'view_mode': 'form',
            'target': 'current',
        }

    # ------------------------------------------------------------------
    # Order number
    # ------------------------------------------------------------------
    @api.constrains('name', 'company_id')
    def _check_order_number_unique(self):
        """One number per company: two orders of the same company must not
        share a reference, whatever their state (cancelled ones included)."""
        for order in self:
            if not order.name:
                continue
            duplicate = self.search_count([
                ('id', '!=', order.id),
                ('name', '=', order.name),
                ('company_id', '=', order.company_id.id),
            ], limit=1)
            if duplicate:
                raise ValidationError(_(
                    "The order number %(number)s is already used by another "
                    "purchase order of %(company)s.",
                    number=order.name,
                    company=order.company_id.display_name,
                ))

    def write(self, vals):
        if 'name' in vals:
            name = (vals.get('name') or '').strip()
            if not name:
                raise ValidationError(_(
                    "The purchase order number cannot be empty."))
            vals = dict(vals, name=name)
            changing = self.filtered(lambda order: order.name != name)
            locked = changing.filtered('locked')
            if locked:
                raise UserError(_(
                    "Unlock %s before changing its number.",
                    ', '.join(locked.mapped('display_name')),
                ))
            cancelled = changing.filtered(lambda order: order.state == 'cancel')
            if cancelled and not self.env.context.get('sn_purchase_release_number'):
                raise UserError(_(
                    "Set %s back to draft before changing its number.",
                    ', '.join(cancelled.mapped('display_name')),
                ))
            confirmed = changing.filtered(
                lambda order: order.state not in ('draft', 'sent'))
            if (confirmed and not self.env.context.get('sn_purchase_release_number')
                    and not self.env.su
                    and not self.env.user.has_group('purchase.group_purchase_user')
                    and not self.env.user.has_group('purchase.group_purchase_manager')):
                raise AccessError(_(
                    "Only purchase users can change the number of a "
                    "confirmed order."))
        return super().write(vals)

    def action_sn_change_number(self):
        """Open the renumbering wizard of the order (purchase users)."""
        self.ensure_one()
        if (not self.env.user.has_group('purchase.group_purchase_user')
                and not self.env.user.has_group('purchase.group_purchase_manager')):
            raise AccessError(_(
                "Only purchase users can change an order number."))
        if self.locked:
            raise UserError(_(
                "Unlock %s before changing its number.", self.display_name))
        if self.state == 'cancel':
            raise UserError(_(
                "Set %s back to draft before changing its number.",
                self.display_name,
            ))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Change Number'),
            'res_model': 'sn.purchase.order.rename',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def _sn_update_number_references(self, old_name):
        """Rewrite the source reference of the receipts and vendor bills that
        carry the previous number. Historical chatter and printed documents
        are never touched."""
        self.ensure_one()
        if not old_name or old_name == self.name:
            return
        self.env['stock.picking'].search([
            ('origin', '=', old_name),
            ('company_id', '=', self.company_id.id),
        ]).write({'origin': self.name})
        self.env['account.move'].search([
            ('invoice_origin', '=', old_name),
            ('company_id', '=', self.company_id.id),
        ]).write({'invoice_origin': self.name})


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    # Purchase details report: the supplier comes from the order itself (an
    # order line always has one), the material fields from the product.
    supplier_id = fields.Many2one(
        comodel_name='res.partner',
        related='order_id.partner_id',
        string='Supplier',
        readonly=True,
    )
    product_code = fields.Char(
        related='product_id.default_code',
        string='Material Code',
        readonly=True,
    )
    product_name = fields.Char(
        related='product_id.name',
        string='Material Name',
        readonly=True,
    )
    material_code_id = fields.Many2one(
        'product.product',
        string='Material Code',
        compute='_compute_material_code_id',
        readonly=False,
        help='Select the material by its code: the line product is set to '
             'the picked material, the same way the product field does.',
    )

    @api.depends('product_id')
    def _compute_material_code_id(self):
        for line in self:
            line.material_code_id = line.product_id

    @api.onchange('material_code_id')
    def _onchange_material_code_id(self):
        for line in self:
            line.product_id = line.material_code_id
    brand_id = fields.Many2one(
        comodel_name='sn.wsd.brand',
        related='product_id.brand_id',
        string='Brand',
        readonly=True,
        help='Brand of the ordered product, printed on the purchase contract.',
    )
    qc_qty = fields.Float(
        string='Quality Control Quantity',
        compute='_compute_reception_step_quantities',
        digits='Product Unit',
        help='Quantity that has completed the quality control step of the reception.',
    )
    stocked_qty = fields.Float(
        string='Stocked Quantity',
        compute='_compute_reception_step_quantities',
        digits='Product Unit',
        help='Quantity finally stored in the warehouse stock location through the '
             'reception, net of the returns leaving that location.',
    )
    # Receipt status of the order the line belongs to. The receipt step is
    # tracked on the receipts of the order, so a partial receipt validated
    # without a backorder already reports the receipt as fully received.
    receipt_status = fields.Selection(
        related='order_id.receipt_status',
        string='Receipt Status',
    )
    price_unit_tax_included = fields.Float(
        string='Unit Price Tax Included',
        min_display_digits='Product Price',
    )
    price_unit_tax_excluded = fields.Float(
        string='Untaxed Unit Price',
        min_display_digits='Product Price',
    )
    # Demand snapshot of the shortage, copied from the procurement values of
    # the replenishment report. A make to stock procurement has no downstream
    # move, so the sale orders behind the order line cannot be rebuilt later.
    sn_sale_order_ids = fields.Many2many(
        comodel_name='sale.order',
        relation='sn_purchase_order_line_sale_order_rel',
        column1='line_id',
        column2='sale_id',
        string='Source Sales Orders',
        copy=False,
        readonly=True,
        help='Sales orders of the demand that generated this order line.',
    )
    sn_mo_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='sn_purchase_order_line_mo_rel',
        column1='line_id',
        column2='mo_id',
        string='Source Productions',
        copy=False,
        readonly=True,
        help='Manufacturing orders consuming the ordered material.',
    )
    sn_source_contracts = fields.Char(
        string='Source Contracts',
        copy=False,
        readonly=True,
        help='Contract numbers of the sales orders, the order number when the '
             'order carries no contract.',
    )
    sn_source_customers = fields.Char(
        string='Source Customers',
        copy=False,
        readonly=True,
    )
    sn_source_supply_numbers = fields.Char(
        string='Source Supply Orders',
        copy=False,
        readonly=True,
        help='Supply order numbers the customer gave for the demand.',
    )
    sn_source_asset_numbers = fields.Char(
        string='Source Asset Numbers',
        copy=False,
        readonly=True,
        help='Asset numbers the customer gave for the demand.',
    )
    sn_required_date = fields.Date(
        string='Required Date',
        copy=False,
        readonly=True,
        help='Earliest date the demand needs the material.',
    )
    sn_source_count = fields.Integer(
        string='Source Documents',
        compute='_compute_sn_source_count',
        store=True,
        help='Number of sale and manufacturing documents behind the order line. '
             'More than one means the quantity is shared by several documents.',
    )
    sn_arrival_delay_days = fields.Integer(
        string='Arrival Delay (Days)',
        compute='_compute_sn_arrival_delay_days',
        store=True,
        help='Planned arrival after the required date of the demand.',
    )
    # The lateness of a receipt changes with the calendar, not with a write on
    # the line: the field is read live and its search filters on the planned
    # date, so a line becomes late without waiting for the nightly jobs.
    sn_receipt_overdue_days = fields.Integer(
        string='Receipt Overdue (Days)',
        compute='_compute_sn_receipt_overdue_days',
        search='_search_sn_receipt_overdue_days',
        help='Days the receipt is late: the order is still waiting for the '
             'quantity after the planned arrival date.',
    )

    @api.depends('sn_sale_order_ids', 'sn_mo_ids')
    def _compute_sn_source_count(self):
        for line in self:
            line.sn_source_count = len(line.sn_sale_order_ids) + len(line.sn_mo_ids)

    @api.depends('date_planned', 'sn_required_date')
    def _compute_sn_arrival_delay_days(self):
        for line in self:
            planned = line.date_planned.date() if line.date_planned else False
            line.sn_arrival_delay_days = 0
            if planned and line.sn_required_date:
                line.sn_arrival_delay_days = max((planned - line.sn_required_date).days, 0)

    def _compute_sn_receipt_overdue_days(self):
        today = fields.Date.context_today(self)
        for line in self:
            planned = line.date_planned.date() if line.date_planned else False
            line.sn_receipt_overdue_days = 0
            if planned and planned < today and line.product_qty - line.qty_received > 0:
                line.sn_receipt_overdue_days = (today - planned).days

    def _search_sn_receipt_overdue_days(self, operator, value):
        """Late lines, read on the planned date: the day count is not stored."""
        now = fields.Datetime.now()
        confirmed = ('purchase', 'done')
        if operator in ('>', '>=') and not value:
            return [('date_planned', '<', now), ('state', 'in', confirmed)]
        if operator in ('=', '==', 'in') and value in (0, [0]):
            return ['|', ('date_planned', '>=', now), ('state', 'not in', confirmed)]
        return []

    @api.model
    def _prepare_purchase_order_line_from_procurement(self, product_id, product_qty,
                                                      product_uom, location_dest_id,
                                                      name, origin, company_id,
                                                      values, po):
        res = super()._prepare_purchase_order_line_from_procurement(
            product_id, product_qty, product_uom, location_dest_id, name, origin,
            company_id, values, po)
        res.update(demand_source_create_values(values))
        return res

    def _sn_get_reception_chain(self):
        """Moves of the reception chain of these lines and their origin map.

        The receipt move carries the purchase line; the push rules create the
        following quality control and storage moves without it, and the return
        wizard links returned moves through ``origin_returned_move_id`` or
        ``move_orig_ids``. Walking both links from the receipt moves reaches
        every move of the chain, and the origin map attributes each of them to
        the receipt move it came from.
        """
        lines = self
        empty_moves = self.env['stock.move']
        if not lines:
            return empty_moves, {}
        receipt_moves = self.env['stock.move'].search([
            ('purchase_line_id', 'in', lines.ids),
        ])
        if not receipt_moves:
            return empty_moves, {}
        origin_moves = {move.id: move for move in receipt_moves}
        chain = receipt_moves
        frontier = receipt_moves
        while frontier:
            frontier = self.env['stock.move'].search([
                '|',
                ('move_orig_ids', 'in', frontier.ids),
                ('origin_returned_move_id', 'in', frontier.ids),
                ('id', 'not in', chain.ids),
            ])
            for move in frontier:
                parents = (
                    move.move_orig_ids | move.origin_returned_move_id) & chain
                parent = parents[:1]
                origin_moves[move.id] = (
                    origin_moves.get(parent.id, move) if parent else move)
            chain |= frontier
        return chain, origin_moves

    @api.model
    def _sn_location_in(self, location, parent):
        return bool(
            location and parent
            and (location == parent or location._child_of(parent))
        )

    @api.model
    def _sn_in_accrual_date(self, move):
        if not self.env.context.get('accrual_entry_date'):
            return True
        accrual_date = fields.Date.from_string(
            self.env.context['accrual_entry_date'])
        return fields.Date.context_today(move, move.date) <= accrual_date

    def _sn_is_qc_in(self, move, warehouse):
        """Move bringing the goods into the quality control location."""
        if move.state != 'done' or move.quantity <= 0.0:
            return False
        qc_type = warehouse.qc_type_id
        if not qc_type or not qc_type.active \
                or move.picking_type_id != qc_type:
            return False
        return self._sn_location_in(
            move.location_dest_id, warehouse.wh_qc_stock_loc_id)

    def _sn_is_qc_return(self, move, warehouse):
        """Returned move reducing the quantity that completed quality control.

        The returned goods leave the quality control location, either straight
        to the vendor or back to the input location, or leave the stock
        location straight to the vendor once they were stored. A storage return
        back to quality control only moves the goods between the two internal
        locations: the later return out of quality control is the one that
        reduces the quality control quantity.
        """
        if move.state != 'done' or move.quantity <= 0.0:
            return False
        if not (move.origin_returned_move_id or move._is_purchase_return()):
            return False
        qc_type = warehouse.qc_type_id
        if not qc_type or not qc_type.active:
            return False
        qc_location = warehouse.wh_qc_stock_loc_id
        if not qc_location:
            return False
        if self._sn_location_in(move.location_id, qc_location):
            return not self._sn_location_in(
                move.location_dest_id, qc_location)
        stock_location = warehouse.lot_stock_id
        if self._sn_location_in(move.location_id, stock_location):
            return bool(
                move._is_purchase_return()
                and not self._sn_location_in(
                    move.location_dest_id, stock_location)
            )
        return False

    def _sn_is_final_storage_in(self, move, warehouse):
        """Move bringing the goods into the final stock location."""
        if move.state != 'done' or move.quantity <= 0.0:
            return False
        if move.origin_returned_move_id or move._is_purchase_return():
            return False
        if warehouse.reception_steps == 'one_step':
            if move.picking_type_id != warehouse.in_type_id:
                return False
        elif move.picking_type_id != warehouse.store_type_id:
            return False
        stock_location = warehouse.lot_stock_id
        return self._sn_location_in(move.location_dest_id, stock_location)

    def _sn_is_stock_return(self, move, warehouse):
        """Returned move taking the goods out of the final stock location."""
        if move.state != 'done' or move.quantity <= 0.0:
            return False
        stock_location = warehouse.lot_stock_id
        if not self._sn_location_in(move.location_id, stock_location):
            return False
        if self._sn_location_in(move.location_dest_id, stock_location):
            return False
        return bool(move._is_purchase_return() or move.origin_returned_move_id)

    def _sn_get_reception_quantities(self):
        """Quality control and final storage quantities per purchase line.

        The final storage quantity counts the goods entering the warehouse
        stock location through the storage step (or the receipt of a one-step
        reception) and subtracts the returned goods leaving that location.
        Goods returned before reaching the stock location do not change the
        final stored quantity.
        """
        lines = self
        totals = {
            line.id: {'qc': 0.0, 'storage': 0.0} for line in lines
        }
        if not lines:
            return totals
        chain, origin_moves = lines._sn_get_reception_chain()
        for move in chain:
            if move.state != 'done' or move.quantity <= 0.0:
                continue
            if not self._sn_in_accrual_date(move):
                continue
            origin = origin_moves.get(move.id, move)
            line = origin.purchase_line_id
            if not line or line not in lines:
                continue
            warehouse = (
                move.picking_type_id.warehouse_id
                or line.order_id.picking_type_id.warehouse_id
            )
            if not warehouse:
                continue
            quantity = move.uom_id._compute_quantity(
                move.quantity, line.uom_id,
                rounding_method='HALF-UP')
            if line._sn_is_qc_in(move, warehouse):
                totals[line.id]['qc'] += quantity
            elif line._sn_is_qc_return(move, warehouse):
                totals[line.id]['qc'] -= quantity
            if line._sn_is_final_storage_in(move, warehouse):
                totals[line.id]['storage'] += quantity
            elif line._sn_is_stock_return(move, warehouse):
                totals[line.id]['storage'] -= quantity
        return totals

    def _sn_get_final_stored_quantities(self):
        """Net quantity finally stored per purchase line, in line UoM."""
        quantities = self._sn_get_reception_quantities()
        return {
            line_id: values['storage']
            for line_id, values in quantities.items()
        }

    def _prepare_qty_received(self):
        """Received quantity follows the final storage of the reception."""
        stock_lines = self.filtered(
            lambda line: line.qty_received_method == 'stock_moves')
        received_qties = super(
            PurchaseOrderLine, self - stock_lines)._prepare_qty_received()
        if not stock_lines:
            return received_qties
        final_qties = stock_lines._sn_get_final_stored_quantities()
        for line in stock_lines:
            total = final_qties.get(line.id, 0.0)
            if not self.env.context.get('sn_skip_qty_received_tracking'):
                line._track_qty_received(total)
            received_qties[line] = total
        return received_qties

    def _get_qty_procurement(self):
        if self.env.context.get('sn_create_missing_receipt'):
            self.ensure_one()
            return self._sn_get_final_stored_quantities().get(self.id, 0.0)
        return super()._get_qty_procurement()

    def _get_reception_step(self, move):
        """Reception step a move belongs to, read on the operation types."""
        self.ensure_one()
        picking_type = move.picking_type_id
        warehouse = picking_type.warehouse_id
        if not warehouse:
            return False
        qc_type = warehouse.qc_type_id
        if qc_type.active and picking_type == qc_type:
            return 'qc'
        store_type = warehouse.store_type_id
        if store_type.active:
            return 'storage' if picking_type == store_type else False
        return 'storage' if picking_type.code == 'incoming' else False

    @api.depends(
        'move_ids.quantity',
        'move_ids.state',
        'move_ids.picking_type_id',
    )
    def _compute_reception_step_quantities(self):
        """Quality control and final stored quantities of the purchase lines."""
        lines = self.filtered('id')
        quantities = lines._sn_get_reception_quantities() if lines else {}
        for line in self:
            values = quantities.get(line.id, {})
            line.qc_qty = values.get('qc', 0.0)
            line.stocked_qty = values.get('storage', 0.0)

    def _get_tax_details(self, price_unit, special_mode=False):
        self.ensure_one()
        if not self.tax_ids:
            return {
                'total_excluded': price_unit,
                'total_included': price_unit,
            }
        return self.tax_ids._get_tax_details(
            price_unit,
            1.0,
            precision_rounding=self.currency_id.rounding,
            rounding_method='round_globally',
            product=self.product_id,
            product_uom=self.uom_id,
            special_mode=special_mode,
        )

    def _get_unit_price_values(self, price_unit):
        self.ensure_one()
        tax_details = self._get_tax_details(price_unit)
        return tax_details['total_included'], tax_details['total_excluded']

    def _get_display_values_from_price_unit(self, price_unit):
        self.ensure_one()
        return self._get_unit_price_values(price_unit)

    def _get_price_unit_from_tax_included(self, price_unit_tax_included):
        self.ensure_one()
        if self.order_id.company_price_include == 'tax_included':
            return price_unit_tax_included
        return self._get_tax_details(
            price_unit_tax_included,
            special_mode='total_included',
        )['total_excluded']

    def _get_price_unit_from_tax_excluded(self, price_unit_tax_excluded):
        self.ensure_one()
        if self.order_id.company_price_include == 'tax_excluded':
            return price_unit_tax_excluded
        return self._get_tax_details(
            price_unit_tax_excluded,
            special_mode='total_excluded',
        )['total_included']

    @api.onchange('price_unit', 'tax_ids', 'product_id', 'uom_id', 'currency_id')
    def _onchange_price_unit_tax_values(self):
        for line in self:
            line.price_unit_tax_included, line.price_unit_tax_excluded = line._get_display_values_from_price_unit(
                line.price_unit
            )

    @api.onchange('price_unit_tax_included')
    def _onchange_price_unit_tax_included(self):
        for line in self:
            line.price_unit = line._get_price_unit_from_tax_included(line.price_unit_tax_included)
            line.price_unit_tax_included, line.price_unit_tax_excluded = line._get_display_values_from_price_unit(
                line.price_unit
            )

    @api.onchange('price_unit_tax_excluded')
    def _onchange_price_unit_tax_excluded(self):
        for line in self:
            line.price_unit = line._get_price_unit_from_tax_excluded(line.price_unit_tax_excluded)
            line.price_unit_tax_included, line.price_unit_tax_excluded = line._get_display_values_from_price_unit(
                line.price_unit
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            line = self.new(vals)
            if 'price_unit_tax_included' in vals or 'price_unit_tax_excluded' in vals:
                if 'price_unit_tax_included' in vals and 'price_unit_tax_excluded' not in vals:
                    vals['price_unit'] = line._get_price_unit_from_tax_included(
                        vals['price_unit_tax_included']
                    )
                elif 'price_unit_tax_excluded' in vals and 'price_unit_tax_included' not in vals:
                    vals['price_unit'] = line._get_price_unit_from_tax_excluded(
                        vals['price_unit_tax_excluded']
                    )
                elif line.order_id.company_price_include == 'tax_included':
                    vals['price_unit'] = line._get_price_unit_from_tax_included(
                        vals['price_unit_tax_included']
                    )
                else:
                    vals['price_unit'] = line._get_price_unit_from_tax_excluded(
                        vals['price_unit_tax_excluded']
                    )
                included, excluded = line._get_display_values_from_price_unit(vals['price_unit'])
                vals.update(
                    price_unit_tax_included=included,
                    price_unit_tax_excluded=excluded,
                )
        lines = super().create(vals_list)
        lines._sync_display_price_values()
        return lines

    def write(self, vals):
        display_fields = {'price_unit_tax_included', 'price_unit_tax_excluded'}
        if self.env.context.get('skip_wsd_price_sync'):
            return super().write(vals)
        if not (display_fields & vals.keys()):
            result = super().write(vals)
            if result and ('price_unit' in vals or {'tax_ids', 'product_id', 'uom_id', 'currency_id'} & vals.keys()):
                self._sync_display_price_values()
            return result
        for line in self:
            line_vals = dict(vals)
            included = vals.get('price_unit_tax_included')
            excluded = vals.get('price_unit_tax_excluded')
            if included is not None and excluded is None:
                line_vals['price_unit'] = line._get_price_unit_from_tax_included(included)
            elif excluded is not None and included is None:
                line_vals['price_unit'] = line._get_price_unit_from_tax_excluded(excluded)
            elif line.order_id.company_price_include == 'tax_included':
                line_vals['price_unit'] = line._get_price_unit_from_tax_included(included)
            else:
                line_vals['price_unit'] = line._get_price_unit_from_tax_excluded(excluded)
            included, excluded = line._get_display_values_from_price_unit(line_vals['price_unit'])
            line_vals.update(
                price_unit_tax_included=included,
                price_unit_tax_excluded=excluded,
            )
            super(PurchaseOrderLine, line.with_context(skip_wsd_price_sync=True)).write(line_vals)
        return True

    def _sync_display_price_values(self):
        for line in self:
            included, excluded = line._get_display_values_from_price_unit(line.price_unit)
            super(PurchaseOrderLine, line.with_context(skip_wsd_price_sync=True)).write({
                'price_unit_tax_included': included,
                'price_unit_tax_excluded': excluded,
            })

    def _get_price_precision(self):
        """Return the precision used by the standard flow to compare unit prices."""
        self.ensure_one()
        return max(
            self.currency_id.decimal_places,
            self.env['decimal.precision'].precision_get('Product Price'),
        )

    def _is_price_manually_changed(self):
        """Return whether the unit price of the line was changed by hand.

        The standard computation stores the price it derived from the vendor
        pricelist in ``technical_price_unit`` and stops refreshing
        ``price_unit`` as soon as both differ, which makes that difference the
        reliable flag of a manual price change.
        """
        self.ensure_one()
        return float_compare(
            self.price_unit,
            self.technical_price_unit,
            precision_digits=self._get_price_precision(),
        ) != 0

    def _get_quantity_in_seller_uom(self, seller):
        """Return the ordered quantity expressed in the unit of the vendor pricelist."""
        self.ensure_one()
        quantity = abs(self.product_qty)
        if self.uom_id and seller.uom_id != self.uom_id:
            quantity = self.uom_id._compute_quantity(quantity, seller.uom_id)
        return quantity

    def _find_vendor_pricelist_entry(self):
        """Return the vendor pricelist entry holding the default price of the line.

        The entry already selected by the standard flow is used when available.
        Otherwise the most specific entry (the one with the highest reached
        minimum quantity) of the order vendor for that product is returned, and
        failing that the entry with the lowest minimum quantity.
        """
        self.ensure_one()
        if self.selected_seller_id:
            return self.selected_seller_id
        partner = self.order_id.partner_id
        entries = self.product_id.seller_ids.filtered(
            lambda seller: seller.partner_id in (partner | partner.parent_id)
            and (not seller.company_id or seller.company_id == self.company_id)
            and (not seller.product_id or seller.product_id == self.product_id)
        )
        if not entries:
            return self.env['product.supplierinfo']
        precision = self.env['decimal.precision'].precision_get('Product Unit')
        reached = entries.filtered(
            lambda seller: float_compare(
                self._get_quantity_in_seller_uom(seller),
                seller.min_qty,
                precision_digits=precision,
            ) >= 0
        )
        if reached:
            return reached.sorted(key=lambda seller: (seller.min_qty, -seller.sequence, -seller.id))[-1]
        return entries.sorted(key=lambda seller: (seller.min_qty, seller.sequence, seller.id))[0]

    def _is_price_writable_to_vendor_pricelist(self):
        """Return whether the line price can be stored as the vendor price.

        A vendor price is expressed with the vendor taxes of the product. A line
        taxed differently on a price-included tax cannot be written back without
        shifting the default price of the next order.
        """
        self.ensure_one()
        line_taxes = self.tax_ids
        seller_taxes = self.product_id.supplier_taxes_id.filtered(
            lambda tax: tax.company_id == self.company_id
        )
        differing_taxes = (seller_taxes - line_taxes) | (line_taxes - seller_taxes)
        return not differing_taxes.filtered('price_include')

    def _write_price_to_vendor_pricelist(self, seller):
        """Store the line price and discount on the given vendor pricelist entry."""
        self.ensure_one()
        if not self._is_price_writable_to_vendor_pricelist():
            self.product_id.product_tmpl_id.sudo().message_post(body=_(
                "%(order)s: the vendor pricelist was not updated for %(product)s, the "
                "taxes of the order line differ from the vendor taxes of the product.",
                order=self.order_id.display_name,
                product=self.product_id.display_name,
            ))
            return
        price = self._price_in_seller_uom_and_currency(seller)
        if self._request_price_adjustment(seller, price):
            return
        discount = self.discount
        if (
            seller.currency_id.compare_amounts(price, seller.price) == 0
            and float_compare(
                discount,
                seller.discount,
                precision_digits=self.env['decimal.precision'].precision_get('Discount'),
            ) == 0
        ):
            return
        old_price = seller.price
        old_discount = seller.discount
        seller.sudo().write({
            'price': price,
            'discount': discount,
        })
        seller.product_tmpl_id.sudo().message_post(body=_(
            "%(order)s updated the vendor price of %(vendor)s from %(old_price)s to "
            "%(new_price)s %(currency)s (discount %(old_discount)s%% -> %(new_discount)s%%).",
            order=self.order_id.display_name,
            vendor=seller.partner_id.display_name,
            old_price=old_price,
            new_price=price,
            currency=seller.currency_id.name,
            old_discount=old_discount,
            new_discount=discount,
        ))

    def _price_in_seller_uom_and_currency(self, seller):
        """Unit price of the line, expressed the way the vendor price is kept."""
        self.ensure_one()
        price = self.price_unit
        if seller.uom_id != self.uom_id:
            price = self.uom_id._compute_price(price, seller.uom_id)
        if seller.currency_id != self.currency_id:
            price = self.currency_id._convert(
                price,
                seller.currency_id,
                self.company_id,
                self.order_id.date_order or fields.Date.context_today(self),
            )
        return float_round(price, precision_digits=max(
            seller.currency_id.decimal_places,
            self.env['decimal.precision'].precision_get('Product Price'),
        ))

    def _request_price_adjustment(self, seller, price):
        """Route a price change of a price list entry through an adjustment.

        An entry of a purchase price list is not a free vendor price: the account
        only moves a price through a 调价单, and the entry is what the price list
        synchronization sends. Writing the price here would change Odoo without
        changing the account, so a draft adjustment is prepared instead and the
        price list keeps its price until someone applies it.

        Returns whether the entry was taken over (the caller then writes nothing).
        A plain vendor price - an entry without a price list - keeps the old
        behaviour.
        """
        self.ensure_one()
        price_list = getattr(seller, 'sn_price_list_id', False)
        if not price_list or 'sn.purchase.price.adjust' not in self.env:
            return False
        if seller.currency_id.compare_amounts(price, seller.price) == 0:
            # Nothing to change, and the row belongs to the list: it must not be
            # written either way.
            return True
        adjust = self.env['sn.purchase.price.adjust'].sudo()
        existing = adjust.search([
            ('state', '=', 'draft'),
            ('line_ids.price_list_id', '=', price_list.id),
            ('line_ids.product_tmpl_id', '=', seller.product_tmpl_id.id),
            ('line_ids.from_qty', '=', seller.min_qty),
            ('line_ids.after_price', '=', price),
        ], limit=1)
        if not existing:
            rate = seller.sn_tax_rate or 0.0
            adjust.create({
                'description': _('Price change requested by %s', self.order_id.name),
                'reason': 'TJYY03_SYS',
                'company_id': seller.company_id.id or self.company_id.id,
                'note': _(
                    "%(order)s: %(product)s quoted at %(price)s %(currency)s by "
                    "%(vendor)s.",
                    order=self.order_id.display_name,
                    product=self.product_id.display_name,
                    price=price,
                    currency=seller.currency_id.name,
                    vendor=seller.partner_id.display_name,
                ),
                'line_ids': [Command.create({
                    # The row the buyer priced with: the adjustment line takes the
                    # list, the material, the unit and the price before from it.
                    'price_entry_id': seller.id,
                    'adjust_type': 'A',
                    'after_price': price,
                    'after_tax_price': price * (1 + rate / 100.0),
                    'after_tax_rate': rate,
                    'date_start': fields.Date.context_today(self),
                })],
            })
        self.product_id.product_tmpl_id.sudo().message_post(body=_(
            "%(order)s: the price of %(product)s changed to %(price)s %(currency)s. "
            "The price list %(list)s belongs to the Kingdee price lists, so a price "
            "adjustment was prepared instead of overwriting the vendor price: apply it "
            "to change the price on both sides.",
            order=self.order_id.display_name,
            product=self.product_id.display_name,
            price=price,
            currency=seller.currency_id.name,
            list=price_list.display_name,
        ))
        return True

    def _sync_price_to_vendor_pricelist(self):
        """Remember the prices changed on the lines as the default vendor prices."""
        for line in self:
            if line.display_type or line.is_downpayment or not line.product_id:
                continue
            if not line._is_price_manually_changed():
                continue
            seller = line._find_vendor_pricelist_entry()
            if not seller:
                # The standard flow already created the entry of an unknown
                # vendor with the price of this line.
                continue
            line._write_price_to_vendor_pricelist(seller)
