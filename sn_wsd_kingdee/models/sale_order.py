# -*- coding: utf-8 -*-
"""Sales orders pushed to ``SAL_SaleOrder``.

The account requires sixteen values, and four of them are not obvious:

``FSalerId``
    a **BD_Saler** number, not a user and not the BD_Empinfo employee number the
    two catalogues number differently (``XS1005`` is the employee, the salesman
    is ``XS1005_GW000002_1``). The customer carries the BD_Saler number the
    account already uses on its own orders (``FSELLER``), which is the value read
    here; the account default is the last resort.
``FDeliveryDate``
    the requested date of the line. Odoo keeps it on the line in this database
    (``sn_delivery_date``), with the delivery date of the order then the order date
    as fallbacks - the same chain the printed order uses.
``FReserveType`` / ``FOUTLMTUNIT``
    ``1`` (weak reservation) and ``SAL`` (over-delivery controlled on the sales
    unit): the two values a standard order of this account carries.
``FSettleOrgIds``
    the settlement organization of the line, which is the organization itself.

The amounts of a line are the two fields the account keeps (``FAmount`` without
tax, ``FAllAmount`` with tax); the prices are derived from those amounts, never
from ``price_unit``, because this database records its sale prices tax included
(the P00270 lesson, see docs/kingdee-接入SOP.md).

``FSalOrderTrace`` (logistics number) is left out on purpose: it is mandatory in
the metadata, but the whole entity can be omitted (measured on ``BD_Customer``:
a mandatory field of an entity that is not sent is not enforced). It is written
only when Odoo has a tracking number to give.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)


def _kingdee_watched_snapshot(record, fields):
    """Values of watched fields, for a before/after comparison.

    A relational value is compared by its ids, a scalar (date, float, text) by
    its own value: writing the same value again must not queue a push.
    """
    values = []
    for field in fields:
        value = record[field]
        if isinstance(value, models.BaseModel):
            value = tuple(sorted(value.ids))
        values.append(value)
    return tuple(values)


class SaleOrder(models.Model):
    """A sales order of the MES, pushed as ``SAL_SaleOrder``."""

    _name = "sale.order"
    _inherit = ["sale.order", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "sale_order"

    # Header fields the Kingdee payload reads: a write of one of them on an
    # order the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "partner_id", "currency_id", "date_order", "commitment_date",
        "user_id", "sn_order_type", "sn_summary", "company_id",
    )

    kingdee_id = fields.Integer(
        string="Kingdee Id", readonly=True, copy=False,
        help="Internal id (FID) of the order in Kingdee, used to convert it into "
             "its delivery notice.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new order the way the Kingdee account does."""
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, "SAL_SaleOrder", "XSDD01_SYS",
                document_date=vals.get("date_order"),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
        return super().create(vals_list)

    def _kd_creator_candidates(self):
        self.ensure_one()
        return [self.create_uid, self.user_id]

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_creator_candidates()

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = sum(self.order_line.mapped("product_uom_qty"))
        amount = sum(self.order_line.mapped("price_subtotal"))
        return quantity, amount

    def _kingdee_tax_rate(self, line):
        rate = 0.0
        for tax in line.tax_ids:
            if tax.amount_type == "percent":
                rate += tax.amount
        return rate

    def _kingdee_delivery_date(self, line):
        """Requested date of a line, the way the printed order reads it."""
        date = getattr(line, "sn_delivery_date", False) or self.commitment_date \
            or self.date_order
        return date

    def _kingdee_salesman_number(self):
        """BD_Saler number of the salesman of the order.

        The account identifies a salesman by a **BD_Saler** number
        (``XS1002_XS1002_1``), not by the ``BD_Empinfo`` number of the employee
        (``XS1002``): the two catalogues number the same person differently, and
        the employee number is refused as a salesman. The customer carries the
        BD_Saler number the account already writes on its own orders (``FSELLER``,
        see models/res_partner.py), so it is the value read here; the salesman of
        the user and the default of the account are the fallbacks.
        """
        self.ensure_one()
        number = (getattr(self.user_id, "kingdee_saler_number", False) or "").strip()
        if number:
            return number
        number = (getattr(self.partner_id, "kingdee_salesman_number", False) or "").strip()
        if number:
            return number
        account = self._kd_account()
        return (account.default_salesman_number or "").strip() if account else ""

    def _kingdee_bill_amounts(self):
        """Amount without tax and amount with tax of the whole order."""
        self.ensure_one()
        return (
            sum(self.order_line.mapped("price_subtotal")),
            sum(self.order_line.mapped("price_total")),
        )

    def _kingdee_readback_amounts(self, data):
        """Amounts the account holds on the lines of the order.

        ``Amount`` is the amount without tax and ``AllAmount`` the amount with tax,
        the two figures the push writes on every line. The read-back of the sales
        order keeps the ``F`` prefix off the entity and its fields, so both names
        are read.
        """
        entries = data.get("SaleOrderEntry") or data.get("FSaleOrderEntry") or []
        if not entries:
            return None, None
        return (
            sum(entry.get("Amount") or 0.0 for entry in entries),
            sum(entry.get("AllAmount") or 0.0 for entry in entries),
        )

    def _kingdee_readback_ordered_entries(self, data):
        """Read-back entries in the order their ``Seq`` gives them."""
        entries = data.get("SaleOrderEntry") or data.get("FSaleOrderEntry") or []
        entries = [entry for entry in entries if isinstance(entry, dict)]
        return sorted(entries, key=lambda entry: entry.get("Seq") or 0)

    def _kingdee_bill_entry_count(self):
        """Number of lines the order is sent with."""
        self.ensure_one()
        return len(self.order_line.filtered(
            lambda line: line.product_uom_qty and not line.display_type))

    def _kingdee_readback_entry_count(self, data):
        """Number of lines the account holds on the order."""
        return len(self._kingdee_readback_ordered_entries(data))

    def _kingdee_bill_tax_rates(self):
        """Tax rates of the lines that are sent, in the order they are sent."""
        self.ensure_one()
        return [
            self._kingdee_tax_rate(line)
            for line in self.order_line
            if line.product_uom_qty and not line.display_type
        ]

    def _kingdee_readback_tax_rates(self, data):
        """Tax rates the account holds on the lines of the order."""
        entries = self._kingdee_readback_ordered_entries(data)
        if not entries:
            return None
        return [
            self._kd_readback_float(
                entry, "FEntryTaxRate", "EntryTaxRate", "TaxRate")
            for entry in entries
        ]

    def _kingdee_bill_unit_prices(self):
        """Prices of the order lines in the order they are sent."""
        self.ensure_one()
        return [
            self._kd_line_unit_prices(line, line.product_uom_qty)
            for line in self.order_line
            if line.product_uom_qty and not line.display_type
        ]

    def _kingdee_readback_unit_prices(self, data):
        """Prices the account holds on the lines of the order."""
        entries = self._kingdee_readback_ordered_entries(data)
        if not entries:
            return None
        return [
            (
                self._kd_readback_float(entry, "Price", "FPrice"),
                self._kd_readback_float(entry, "TaxPrice", "FTaxPrice"),
            )
            for entry in entries
        ]

    def _kingdee_bill_gift_flags(self):
        """Gift flags of the lines that are sent, in the order they are sent."""
        self.ensure_one()
        return [
            bool(getattr(line, "sn_is_gift", False))
            for line in self.order_line
            if line.product_uom_qty and not line.display_type
        ]

    @staticmethod
    def _kd_readback_flag(entry, *keys):
        """First boolean value of a read-back entry among ``keys``."""
        for key in keys:
            value = entry.get(key)
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes")
            if value is not None:
                return bool(value)
        return False

    def _kingdee_readback_gift_flags(self, data):
        """Gift flags the account holds on the lines of the order."""
        entries = self._kingdee_readback_ordered_entries(data)
        if not entries:
            return None
        return [
            self._kd_readback_flag(entry, "IsFree", "FIsFree")
            for entry in entries
        ]

    def _kingdee_gift_difference(self, data):
        """Message for gift flags the account does not hold as they were sent."""
        expected = self._kingdee_bill_gift_flags()
        read = self._kingdee_readback_gift_flags(data)
        if read is None or len(expected) != len(read):
            return ""
        for index, (sent, held) in enumerate(zip(expected, read), start=1):
            if sent != held:
                return _(
                    "The gift flag of line %(line)s differs from what was sent: "
                    "sent %(sent)s, Kingdee holds %(held)s."
                ) % {
                    "line": index,
                    "sent": _("Yes") if sent else _("No"),
                    "held": _("Yes") if held else _("No"),
                }
        return ""

    def _kingdee_amount_difference(self, data):
        """Amounts, prices, tax rates and gift flags the account holds."""
        difference = super()._kingdee_amount_difference(data)
        gift_difference = self._kingdee_gift_difference(data)
        if gift_difference:
            return (difference + " " + gift_difference).strip()
        return difference

    def _kingdee_store_readback(self, data):
        """Keep the internal id of the order and of its Kingdee lines.

        The delivery notice is created by the account's conversion from the order
        (``Push``): it names the order by its internal id and the lines by their
        entry ids. Without them the notice, even saved with the order number as
        text, is not linked and the order shows no notice.
        """
        header_id = data.get("Id")
        if header_id:
            self.kingdee_id = header_id
        entries = [entry for entry in (
            data.get("SaleOrderEntry") or data.get("FSaleOrderEntry") or [])
            if isinstance(entry, dict)]
        lines = self.order_line.filtered(
            lambda line: line.product_uom_qty and not line.display_type)
        entries.sort(key=lambda entry: entry.get("Seq") or 0)
        if not entries or len(entries) != len(lines):
            return
        for line, entry in zip(lines, entries):
            entry_id = entry.get("Id")
            number = ((entry.get("MaterialId") or {}).get("Number") or "").strip()
            product_number = (line.product_id.kingdee_number
                              or line.product_id.default_code or "").strip()
            if not entry_id or (number and product_number and number != product_number):
                continue
            line.kingdee_entry_id = entry_id

    def _kingdee_read_sale_entries(self, client=None):
        """Read the order back and keep the internal id of its lines."""
        self.ensure_one()
        if not self.kingdee_number:
            return False
        client = client or self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        data = client.get_response_data(
            client.view("SAL_SaleOrder", number=self.kingdee_number, res_record=self))
        if data:
            self._kingdee_store_readback(data)
        return True

    def _kingdee_bill_type_number(self, map_row):
        """Kingdee bill type of this order, by the order type of the MES.

        The account maps the MES order type to a bill type on its mapping row
        (consignment -> consignment sales order, XSDD02_SYS; toll -> entrusted
        processing sales order, XSDD03_SYS); an order type without an entry
        keeps the bill type of the row (standard sales order).
        """
        self.ensure_one()
        order_type = (getattr(self, "sn_order_type", "") or "").strip()
        mapping = map_row.order_type_bill_types or {}
        if order_type and isinstance(mapping, dict):
            number = str(mapping.get(order_type) or "").strip()
            if number:
                return number
        return map_row.bill_type_number

    def _kingdee_bill_attachment_ids(self):
        """Contract PDFs of the order, mirrored on the Kingdee sales order."""
        self.ensure_one()
        return self.contract_attachment_ids.filtered(
            lambda attachment: attachment.type == "binary" and not attachment.res_field)

    def _kingdee_bill_parts(self, kind, map_row, account):
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDate", self._kd_date(self.date_order))
        self._kd_put(header, "FSaleOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBillTypeID",
                     self._kd_ref(self._kingdee_bill_type_number(map_row)))
        self._kd_put(header, "FCustId", self._kd_ref(
            self._kd_partner_number(self.partner_id, "customer")))
        self._kd_put(header, "FSalerId", self._kd_ref(self._kingdee_salesman_number()))
        # The note of the account is the summary the sales staff typed on the
        # order (摘要, sn_summary): it is what a reader of the account expects.
        # An order without a summary leaves the note empty - the Kingdee number
        # already is the Odoo number, so the trace is not repeated there.
        summary = (getattr(self, "sn_summary", "") or "").strip()
        self._kd_put(header, "FNote", summary)
        header["FSaleOrderFinance"] = {
            "FSettleCurrId": self._kd_ref(self._kd_currency_number(self.currency_id)),
        }
        entries = []
        for line in self.order_line:
            if not line.product_uom_qty or line.display_type:
                continue
            entry = {}
            if line.kingdee_entry_id:
                # Updating a line the account already holds must keep its entry
                # id: delivery notices point at that id as their source.
                entry["FEntryID"] = line.kingdee_entry_id
            self._kd_put(entry, "FMaterialId",
                         self._kd_ref(self._kd_product_number(line.product_id)))
            entry["FQty"] = line.product_uom_qty
            uom_number = self._kd_uom_number(line.product_uom_id)
            self._kd_put(entry, "FUnitID", self._kd_ref(uom_number))
            self._kd_put(entry, "FPriceUnitId", self._kd_ref(uom_number))
            self._kd_put(entry, "FStockUnitID", self._kd_ref(uom_number))
            self._kd_put(entry, "FBaseUnitId", self._kd_ref(
                self._kd_uom_number(line.product_id.uom_id)))
            self._kd_put(entry, "FSettleOrgIds", self._kd_ref(self._kd_org("create")))
            self._kd_put(entry, "FDeliveryDate",
                         self._kd_datetime(self._kingdee_delivery_date(line)))
            entry["FReserveType"] = "1"
            entry["FOUTLMTUNIT"] = "SAL"
            price, tax_price = self._kd_line_unit_prices(line, line.product_uom_qty)
            entry["FPrice"] = price
            rate = self._kingdee_tax_rate(line)
            # Send both prices even for a tax-free line: Kingdee reads an omitted
            # FTaxPrice as zero instead of the tax included price of the line.
            entry["FEntryTaxRate"] = rate
            entry["FTaxPrice"] = tax_price
            entry["FAmount"] = line.price_subtotal
            entry["FAllAmount"] = line.price_total
            # A gift line keeps its zero prices and amounts above; Kingdee
            # flags it as a gift so its delivery notice and outbound follow.
            # Sent even when False: unchecking the gift clears the flag.
            entry["FIsFree"] = bool(getattr(line, "sn_is_gift", False))
            entries.append(entry)
        self._kd_put(header, "FSaleOrderEntry", entries)
        return header

    def _kingdee_bill_required_settings(self):
        return [
            (_("customer"), self.partner_id and self.partner_id.kingdee_number),
            (_("salesman"), self._kingdee_salesman_number()),
        ]

    def write(self, vals):
        watched = [
            field for field in self._kingdee_change_watched_fields
            if field in vals
        ]
        syncing = self.env.context.get("sn_kingdee_syncing")
        before = {}
        if watched and not syncing:
            for order in self:
                before[order.id] = _kingdee_watched_snapshot(order, watched)
        result = super().write(vals)
        if "contract_attachment_ids" in vals and not syncing:
            self._kingdee_defer_attachment_sync()
        if before:
            changed = self.filtered(
                lambda order: order.state == "sale"
                and _kingdee_watched_snapshot(order, watched)
                != before.get(order.id))
            if changed:
                changed._kingdee_mark_modified()
        return result

    def _kingdee_is_existing_document(self):
        """Whether the account already holds a copy of this order."""
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip()
        )

    def _kingdee_prepare_existing_document(self, client, map_row, number):
        """Un-close and un-audit the order before saving an update.

        Saving an audited sales order directly makes Kingdee create a change
        version, which recreates its entries with new internal ids and breaks the
        source entries named by the delivery notices (FSOEntryId). The order is
        therefore un-audited first so the save updates the entries in place; a
        refusal (for example a notice or an outbound transfer already exists in
        the account) is reported and stops before any save.
        """
        self.ensure_one()
        if not self._kingdee_is_existing_document():
            return False
        state = client.bill_state(map_row.form_id, number)
        if not state:
            if (self.kingdee_master_id or "").strip():
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": False,
                    "kingdee_id": False,
                })
            return False
        if state.get("cancelled"):
            raise UserError(_(
                "%(document)s is voided in Kingdee (%(number)s): reopen it in "
                "Kingdee or cancel it in Odoo before updating it.",
            ) % {"document": self.display_name, "number": number})
        status = state.get("status") or ""
        closed = bool(state.get("closed"))
        if closed:
            self._kingdee_set_closed(client, map_row, number, closed=False)
        try:
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", map_row.form_id, numbers=[number], res_record=self)
        except UserError:
            if closed:
                try:
                    self._kingdee_set_closed(client, map_row, number, closed=True)
                except Exception:  # noqa: BLE001 - keep the original refusal
                    _logger.warning(
                        "Kingdee could not re-close %s after a failed un-audit", number)
            raise
        return True

    def action_confirm(self):
        """Push the order to Kingdee once it is confirmed."""
        result = super().action_confirm()
        self.filtered(lambda order: order.state == "sale")._kingdee_auto_push()
        return result

    # ------------------------------------------------------------------
    # Whole-order closure
    # ------------------------------------------------------------------
    def _kingdee_close_orders(self):
        """Close the copies of the orders in Kingdee, when the account holds one."""
        closed = self.browse()
        for order in self:
            if order._kingdee_close_sale_order():
                closed |= order
        return closed

    def _kingdee_close_sale_order(self):
        """Close the whole sales order in the account (YLBillClose).

        A document the account does not hold is left alone. The close is a
        business operation: it does not need an un-audit and is not blocked by an
        approval workflow or by the downstream documents already created.
        """
        self.ensure_one()
        number = (self._kingdee_number() or "").strip()
        if not number or not self._kingdee_is_existing_document():
            return False
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        try:
            map_row = self._kingdee_bill_map()
        except UserError:
            return False
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(self.kingdee_master_id or "").strip() or None)
        if not state:
            return False
        if state.get("cancelled"):
            raise UserError(_(
                "The order %(order)s is voided in Kingdee: it cannot be closed.",
                order=self.name,
            ))
        if state.get("closed"):
            return False
        self._kingdee_set_closed(client, map_row, number, closed=True)
        return True

    def _kingdee_reopen_sale_order(self):
        """Reopen the whole sales order in the account (YLUnBillClose)."""
        self.ensure_one()
        number = (self._kingdee_number() or "").strip()
        if not number or not self._kingdee_is_existing_document():
            return False
        client = self.env[CLIENT_MODEL].with_company(self.company_id or self.env.company)
        if not client.is_enabled():
            return False
        try:
            map_row = self._kingdee_bill_map()
        except UserError:
            return False
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(self.kingdee_master_id or "").strip() or None)
        if not state or not state.get("closed"):
            return False
        self._kingdee_set_closed(client, map_row, number, closed=False)
        return True

    def action_sn_close_order(self):
        """Close the whole order locally, then close its copy in Kingdee."""
        result = super().action_sn_close_order()
        closed = self._kingdee_close_orders()
        for order in closed:
            self._kingdee_log_order_action(order, _("Closed in Kingdee."))
        return result

    def action_sn_reopen_order(self):
        """Reopen the order locally, then reopen its copy in Kingdee."""
        result = super().action_sn_reopen_order()
        reopened = self.browse()
        for order in self:
            if order._kingdee_reopen_sale_order():
                reopened |= order
        for order in reopened:
            self._kingdee_log_order_action(order, _("Reopened in Kingdee."))
        return result

    @staticmethod
    def _kingdee_log_order_action(order, message):
        order.with_context(sn_kingdee_syncing=True).write({
            "kingdee_sync_message": message,
        })
        order.message_post(body=message)

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def _kingdee_is_cancelled(self):
        """A cancelled or closed order is never pushed (its copy is settled instead)."""
        return self.state == "cancel" or self.sn_closed

    def action_kingdee_push(self):
        """Refuse to push an order closed in Odoo: it has to be reopened first."""
        closed = self.filtered("sn_closed")
        if closed:
            raise UserError(_(
                "The order %(order)s is closed: reopen it before pushing it to "
                "Kingdee.",
                order=closed[:1].name,
            ))
        return super().action_kingdee_push()

    def action_cancel(self):
        """Settle the copy of the order in Kingdee when it is cancelled.

        A cancelled order must not survive audited in the account: the sales
        staff would keep shipping against it and the finance team would book the
        invoice. The call runs inside the transaction of the cancellation, so an
        account that refuses (a delivery or a bill already exists) rolls the
        cancellation back instead of leaving the two systems apart.
        """
        result = super().action_cancel()
        self._kingdee_auto_cancel()
        return result

    def action_draft(self):
        """Reopen the copy of the order in Kingdee when it goes back to draft."""
        result = super().action_draft()
        self.filtered(
            lambda order: order.kingdee_sync_state == "cancelled"
        )._kingdee_auto_reopen()
        return result


class SaleOrderLine(models.Model):
    """A line of the order, linked to its Kingdee entry."""

    _name = "sale.order.line"
    _inherit = ["sale.order.line"]

    # Line fields the Kingdee payload reads: a write of one of them on a
    # confirmed order the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "product_id", "product_uom_qty", "product_uom_id", "price_unit",
        "discount", "tax_ids", "sn_delivery_date", "sequence", "display_type",
        "sn_is_gift",
    )

    kingdee_entry_id = fields.Integer(
        string="Kingdee Entry Id", readonly=True, copy=False,
        help="Internal id of this line in the Kingdee sales order. A delivery "
             "notice names it as its source (FSOEntryId), which is what makes the "
             "order show the notice.",
    )

    def _kingdee_mark_orders_modified(self):
        """Queue the confirmed orders whose copy in Kingdee is now outdated."""
        orders = self.mapped("order_id").filtered(
            lambda order: order.state == "sale")
        if orders:
            orders._kingdee_mark_modified()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            changed = lines.filtered(
                lambda line: not line.display_type
                and (line.product_id or line.product_uom_qty))
            changed._kingdee_mark_orders_modified()
        return lines

    def write(self, vals):
        watched = [
            field for field in self._kingdee_change_watched_fields
            if field in vals
        ]
        before = {}
        if watched and not self.env.context.get("sn_kingdee_syncing"):
            for line in self:
                before[line.id] = _kingdee_watched_snapshot(line, watched)
        result = super().write(vals)
        if before:
            changed = self.filtered(
                lambda line: _kingdee_watched_snapshot(line, watched)
                != before.get(line.id))
            if changed:
                changed._kingdee_mark_orders_modified()
        return result

    def unlink(self):
        orders = self.mapped("order_id").filtered(
            lambda order: order.state == "sale")
        result = super().unlink()
        if orders and not self.env.context.get("sn_kingdee_syncing"):
            orders.exists()._kingdee_mark_modified()
        return result
