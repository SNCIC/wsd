# -*- coding: utf-8 -*-
"""Sales delivery notices pushed to ``SAL_DELIVERYNOTICE``.

The notice is a document of its own in both systems: the sales staff selects the
order lines to ship, the notice is sent to the warehouse keeper, and the keeper
validates the deliveries behind it. The account builds every sales outbound from
such a notice, so the notice is pushed when it is **sent to the warehouse**
(``action_confirm``) and the outbound names it as its source
(``stock.picking._kingdee_parts_delivery``).

``FSalerId`` / ``FSaleDeptID``
    the account identifies the salesman by a **BD_Saler** number, not by the
    ``BD_Empinfo`` number of the employee; the value is read from the customer
    (``FSELLER`` the customer synchronization stores), then from the account
    default. The sales department follows the customer (``FSALDEPTID``).
``FDeliveryDate``
    the delivery date of the notice, the date the staff agreed with the customer.
``FOutLmtUnit``
    ``SAL``: the over-delivery of this account is controlled on the sales unit.

The lines carry the prices of their sale line (the amounts are the ones Odoo
computed, see ``kingdee_bill_mixin._kd_line_unit_prices()``): this database
records its sale prices tax included, so the tax excluded figure is derived from
``price_subtotal`` instead of being read on ``price_unit``.
"""

from odoo import _, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL

DELIVERY_NOTICE_KIND = "delivery_notice"
# Conversion rule of the account: a delivery notice is created from the sales
# order, never saved standalone (a standalone notice is not linked to the order).
CONVERSION_RULE = "SaleOrder-DeliveryNotice"


class SnDeliveryNotice(models.Model):
    """A sales delivery notice of the MES, pushed as ``SAL_DELIVERYNOTICE``."""

    _name = "sn.delivery.notice"
    _inherit = ["sn.delivery.notice", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = DELIVERY_NOTICE_KIND

    # ------------------------------------------------------------------
    # Account values
    # ------------------------------------------------------------------
    def _kingdee_salesman_number(self):
        """BD_Saler number of the salesman of the notice."""
        self.ensure_one()
        if self.sale_order_id:
            return self.sale_order_id._kingdee_salesman_number()
        partner = self.partner_id
        number = (getattr(partner, "kingdee_salesman_number", False) or "").strip()
        if number:
            return number
        account = self._kd_account()
        return (account.default_salesman_number or "").strip() if account else ""

    def _kingdee_department_number(self):
        """BD_Department number the account expects on a delivery."""
        self.ensure_one()
        number = (getattr(self.partner_id, "kingdee_sales_dept_number", False)
                  or "").strip()
        if number:
            return number
        account = self._kd_account()
        return (account.default_sales_dept_number or "").strip() if account else ""

    def _kingdee_notice_amounts(self, line):
        """``(price, tax_price, rate, amount, all_amount)`` of a notice line."""
        self.ensure_one()
        sale_line = line.sale_line_id
        if not sale_line or not sale_line.product_uom_qty:
            return None, None, None, None, None
        price, tax_price = self._kd_line_unit_prices(
            sale_line, sale_line.product_uom_qty)
        rate = sum(
            tax.amount for tax in sale_line.tax_ids
            if tax.amount_type == "percent")
        return (
            price,
            tax_price,
            rate,
            round(price * line.quantity, 2),
            round(tax_price * line.quantity, 2),
        )

    # ------------------------------------------------------------------
    # Link to the sales order
    # ------------------------------------------------------------------
    def _kingdee_sale_orders(self):
        """Sale orders the lines of the notice ship."""
        self.ensure_one()
        return self.line_ids.sale_line_id.order_id

    def _kingdee_fill_sale_entry_ids(self, client=None):
        """Keep the Kingdee entry id of the lines of the orders of the notice.

        The id is read back from the order when the push of the order did not
        store it (orders pushed before the ids were kept). Without it the notice
        line cannot name its source and the order does not count the notice.
        """
        self.ensure_one()
        orders = self._kingdee_sale_orders()
        if not orders:
            return
        client = client or self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        for order in orders:
            if any(not line.kingdee_entry_id for line in order.order_line
                   if line.product_uom_qty and not line.display_type):
                order._kingdee_read_sale_entries(client)

    def _kingdee_bill_check_ready(self):
        """Fill the entry ids first: the readiness check needs them."""
        self._kingdee_fill_sale_entry_ids()
        return super()._kingdee_bill_check_ready()

    # ------------------------------------------------------------------
    # Push: conversion from the sales orders
    # ------------------------------------------------------------------
    def _kingdee_convert(self, client):
        """Create the notice in the account by converting its sales orders.

        The account links a notice to its orders through the entries of the
        conversion (``T_SAL_DELIVERYNOTICEENTRY_LK``); a standalone ``Save``
        carries the order number as text but is not linked, and the order shows
        no notice. ``Push`` builds the linked notice natively.
        """
        orders = self._kingdee_sale_orders()
        for order in orders:
            if not order.kingdee_id:
                order._kingdee_read_sale_entries(client)
        missing = orders.filtered(lambda order: not order.kingdee_id)
        if missing:
            raise UserError(_(
                "The sales order %(orders)s is not in Kingdee: push it before its "
                "delivery notice.",
            ) % {"orders": ", ".join(missing.mapped("name"))})
        entry_ids = [
            str(line.sale_line_id.kingdee_entry_id)
            for line in self.line_ids
            if line.sale_line_id and line.sale_line_id.kingdee_entry_id
        ]
        data = {
            "Ids": ",".join(str(order.kingdee_id) for order in orders),
            "Numbers": [],
            "EntryIds": ",".join(entry_ids),
            "RuleId": CONVERSION_RULE,
            "TargetBillTypeId": "",
            "TargetOrgId": 0,
            "TargetFormId": "",
            "IsEnableDefaultRule": "false",
            "IsDraftWhenSaveFail": "false",
            "CustomParams": {},
        }
        answer = client._call(
            "Push", lambda: client._get_sdk().Push("SAL_SaleOrder", data),
            form_id="SAL_SaleOrder", res_record=self, request_payload=data)
        result = client.get_result(answer)
        status = (result.get("ResponseStatus") or {}) if isinstance(
            result.get("ResponseStatus"), dict) else {}
        entities = status.get("SuccessEntitys") or []
        if not status.get("IsSuccess") or not entities:
            raise UserError(_(
                "Kingdee refused the conversion of %(document)s: %(message)s",
            ) % {
                "document": self.display_name,
                "message": status.get("Message") or status.get("Errors")
                or _("no status"),
            })
        entity = entities[0] if isinstance(entities[0], dict) else {}
        number = str(entity.get("Number") or "").strip()
        if not number:
            raise UserError(_(
                "Kingdee returned no number for the notice converted from %s.",
            ) % self.display_name)
        self.write({
            "kingdee_number": number,
            "kingdee_sync_state": "saved",
            "kingdee_pushed_at": fields.Datetime.now(),
            "kingdee_sync_message": _(
                "Converted from the sales orders: %(number)s.",
            ) % {"number": number},
        })
        return number

    def _kingdee_push_one(self):
        """Convert the notice from its sales orders, submit it and audit it."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled document is not pushed to Kingdee.",
            ) % self.display_name)
        map_row = self._kingdee_bill_map()
        self._kingdee_bill_check_ready()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        number = (self.kingdee_number or "").strip() or self._kingdee_convert(client)
        limited = []
        if self.kingdee_sync_state != "audited":
            limited = self._kingdee_apply_notice_quantities(client, number)
        for api_name, target in (("Submit", "submitted"), ("Audit", "audited")):
            try:
                client.bill_action(
                    api_name, map_row.form_id, numbers=[number], res_record=self)
            except UserError as err:
                if not self._kingdee_is_benign_action_error(err):
                    self.write({"kingdee_sync_message": str(err)})
                    raise
            self.write({
                "kingdee_sync_state": target,
                "kingdee_sync_message": _("Submitted to Kingdee.")
                if target == "submitted" else _("Pushed to Kingdee and audited."),
            })
        self._kingdee_verify_readback(client, map_row, number)
        if limited:
            text = ", ".join(
                "%(product)s: %(asked)s of %(available)s" % {
                    "product": product, "asked": asked, "available": available}
                for product, asked, available in limited)
            self.write({"kingdee_sync_message": "%s %s" % (
                self.kingdee_sync_message or "",
                _("The Kingdee order had less left than the notice asked: %s.") % text)})
        return True

    def _kingdee_apply_notice_quantities(self, client, number):
        """Reduce the converted lines to the quantities the notice ships.

        The conversion brings the quantity still open on the order; a notice
        that ships less reduces its line here. Only ``FQty`` is sent with the
        entry id: the account keeps the price and recomputes the amounts, while
        sending the base quantities as well would clear the price. A notice that
        asks more than the order has left keeps the account quantity and reports
        the lines, instead of over-notifying the order.
        """
        self.ensure_one()
        data = client.get_response_data(
            client.view("SAL_DELIVERYNOTICE", number=number, res_record=self))
        entries = data.get("SAL_DELIVERYNOTICEENTRY") or []
        updates = []
        limited = []
        for entry in entries:
            source = entry.get("SOEntryId")
            if not source:
                continue
            line = self.line_ids.filtered(
                lambda notice_line: notice_line.sale_line_id
                and notice_line.sale_line_id.kingdee_entry_id == source)[:1]
            if not line:
                continue
            available = entry.get("Qty") or 0.0
            if abs(available - line.quantity) < 0.000001:
                continue
            if line.quantity < available:
                updates.append({"FEntryID": entry.get("Id"), "FQty": line.quantity})
            else:
                limited.append(
                    (line.product_id.display_name, line.quantity, available))
        if updates and data.get("Id"):
            client.save(
                "SAL_DELIVERYNOTICE",
                {"FID": data.get("Id"), "FEntity": updates},
                res_record=self, IsDeleteEntry="False",
            )
        return limited

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = 0.0
        amount = 0.0
        for line in self.line_ids:
            quantity += line.quantity
            line_amount = self._kingdee_notice_amounts(line)[3]
            if line_amount is not None:
                amount += line_amount
        return quantity, amount

    def _kingdee_bill_amounts(self):
        """Amount without tax and amount with tax of the whole notice."""
        self.ensure_one()
        amount = all_amount = 0.0
        for line in self.line_ids:
            entry = self._kingdee_notice_amounts(line)
            if entry[3] is not None:
                amount += entry[3]
                all_amount += entry[4]
        return amount, all_amount

    def _kingdee_readback_amounts(self, data):
        """Amounts the account holds on the lines of the notice.

        The read-back of the notice keeps the ``F`` prefix off the entity and its
        fields (``SAL_DELIVERYNOTICEENTRY``, ``Amount``, ``AllAmount``).
        """
        entries = data.get("SAL_DELIVERYNOTICEENTRY") or data.get("FEntity") or []
        if not entries:
            return None, None
        return (
            sum(entry.get("Amount") or 0.0 for entry in entries),
            sum(entry.get("AllAmount") or 0.0 for entry in entries),
        )

    def _kingdee_bill_parts(self, kind, map_row, account):
        self.ensure_one()
        partner = self.partner_id
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDate", self._kd_date(self.date_delivery))
        self._kd_put(header, "FSaleOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FDeliveryOrgID", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FCustomerID", self._kd_ref(
            partner and partner.kingdee_number))
        self._kd_put(header, "FBillTypeID", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FSaleDeptID", self._kd_ref(
            self._kingdee_department_number()))
        self._kd_put(header, "FSalesManID", self._kd_ref(
            self._kingdee_salesman_number()))
        self._kd_put(header, "FNote", self._kd_note_text())
        header["SubHeadEntity"] = {
            "FSettleOrgID": self._kd_ref(self._kd_org("create")),
            "FSettleCurrID": self._kd_ref(self._kd_currency_number(
                self.company_id.currency_id)),
        }
        entries = []
        for line in self.line_ids:
            if not line.quantity or line.move_id.state in ("cancel",):
                continue
            entry = {}
            self._kd_put(entry, "FMaterialID", self._kd_ref(
                self._kd_product_number(line.product_id)))
            entry["FQty"] = line.quantity
            uom_number = self._kd_uom_number(line.product_uom_id)
            self._kd_put(entry, "FUnitID", self._kd_ref(uom_number))
            self._kd_put(entry, "FBaseUnitID", self._kd_ref(
                self._kd_uom_number(line.product_id.uom_id)))
            self._kd_put(entry, "FStockID", self._kd_ref(
                self._kd_stock_number(line.move_id.location_id)))
            self._kd_put(entry, "FStockStatusId",
                         self._kd_ref(self._kd_stock_status()))
            self._kd_put(entry, "FDeliveryDate", self._kd_date(self.date_delivery))
            entry["FOutLmtUnit"] = "SAL"
            order = line.sale_line_id.order_id
            order_number = (order.kingdee_number or order.name) if order else ""
            self._kd_put(entry, "FOrderNo", order_number)
            self._kd_put(entry, "FSrcBillNo", order_number)
            if order_number:
                entry["FSrcType"] = "SAL_SaleOrder"
            if line.sale_line_id and line.sale_line_id.kingdee_entry_id:
                # The key the account links the notice to the order with: the
                # order number as text does not make the order show the notice.
                entry["FSOEntryId"] = line.sale_line_id.kingdee_entry_id
            self._kd_put(entry, "FNoteEntry", line.note or self._kd_note_text())
            self._kd_put(entry, "FOwnerTypeID", self._kd_owner_type(account))
            self._kd_put(entry, "FOwnerID", self._kd_ref(self._kd_org("create")))
            price, tax_price, rate, amount, all_amount = \
                self._kingdee_notice_amounts(line)
            if price is not None:
                entry["FPrice"] = price
                entry["FTaxPrice"] = tax_price
                entry["FEntryTaxRate"] = rate
                self._kd_put(entry, "FPriceUnitId", self._kd_ref(uom_number))
                entry["FPriceUnitQty"] = line.quantity
                entry["FAmount"] = amount
                entry["FAllAmount"] = all_amount
            entries.append(entry)
        self._kd_put(header, "FEntity", entries)
        return header

    def _kingdee_bill_required_settings(self):
        checks = [
            (_("customer"), self.partner_id and self.partner_id.kingdee_number),
            (_("salesman"), self._kingdee_salesman_number()),
        ]
        missing = self.line_ids.filtered(
            lambda line: line.sale_line_id
            and not line.sale_line_id.kingdee_entry_id)
        if missing:
            checks.append((_("sales order line in Kingdee"), ", ".join(sorted(
                set(missing.mapped("sale_line_id.order_id.name"))))))
        return checks

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def _kingdee_is_cancelled(self):
        """A cancelled notice is never pushed (its copy is voided instead)."""
        return self.state == "cancel"

    def action_confirm(self):
        """Send the notice to the warehouse and push it to Kingdee."""
        result = super().action_confirm()
        notices = self.filtered(lambda notice: notice.state == "confirmed")
        if notices:
            account = notices[:1]._kd_account()
            if account and account.auto_push_delivery_notice:
                notices._kingdee_auto_push()
        return result

    def action_cancel(self):
        """Cancel the notice and settle its copy in Kingdee."""
        result = super().action_cancel()
        self._kingdee_auto_cancel()
        return result
