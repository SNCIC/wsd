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

    def _kd_creator_candidates(self):
        self.ensure_one()
        candidates = [self.create_uid]
        for order in self._kingdee_sale_orders():
            candidates.extend(order._kd_creator_candidates())
        return candidates

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_creator_candidates()

    def _kingdee_fill_sale_entry_ids(self, client=None):
        """Keep the current Kingdee entry id of the lines of the notice's orders.

        The entry ids are read again before every conversion: an order changed
        in the account may have new entry ids, and a notice naming an old id
        would lose its source link (FSOEntryId) and fail the Kingdee "上查".
        """
        self.ensure_one()
        orders = self._kingdee_sale_orders()
        if not orders:
            return
        client = client or self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        for order in orders:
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
            "name": number,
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
        number = (self.kingdee_number or "").strip()
        converted = not number
        try:
            if converted:
                number = self._kingdee_convert(client)
            self._kingdee_apply_notice_quantities(client, number)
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
            self._kingdee_ensure_approver(client, map_row.form_id, None, number)
            self._kingdee_verify_readback(client, map_row, number)
        except Exception as err:
            if converted and number:
                # The caller rolls the savepoint back on error; carry the
                # number Kingdee already created so the failure keeps it and
                # the retry reconciles that notice instead of converting the
                # orders into a second one.
                err.kingdee_notice_number = number
            raise
        return True

    def _kingdee_notice_target_lines(self):
        """Map Kingdee sales order entry id -> notice line quantity and material."""
        self.ensure_one()
        targets = {}
        missing = []
        for line in self.line_ids:
            if not line.quantity or line.move_id.state == "cancel":
                continue
            sale_line = line.sale_line_id
            entry_id = sale_line.kingdee_entry_id if sale_line else 0
            if not entry_id:
                missing.append(line.product_id.display_name or line.display_name)
                continue
            target = targets.setdefault(entry_id, {
                "quantity": 0.0,
                "product": line.product_id.display_name or str(entry_id),
                "materials": set(),
            })
            target["quantity"] += line.quantity
            number = (self._kd_product_number(line.product_id) or "").strip()
            if number:
                target["materials"].add(number)
        if missing:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: these lines have no "
                "Kingdee sales order entry: %(lines)s.",
            ) % {
                "document": self.display_name,
                "lines": ", ".join(sorted(set(missing))),
            })
        return targets

    @staticmethod
    def _kingdee_readback_entries(data):
        entries = data.get("SAL_DELIVERYNOTICEENTRY") or data.get("FEntity") or []
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_check_notice_matches(self, entries, targets, number, data=None):
        """Refuse a converted notice whose lines, quantities or dates differ."""
        self.ensure_one()
        details = []
        seen = set()
        expected_date = self._kd_date(self.date_delivery)
        if data is not None and expected_date:
            header_date = str(
                data.get("Date") or data.get("FDate") or "")[:10]
            if header_date != expected_date:
                details.append("date %s != %s" % (header_date, expected_date))
        for entry in entries:
            source = entry.get("SOEntryId")
            target = targets.get(source)
            material = entry.get("MaterialID") or {}
            material_number = (
                material.get("Number") if isinstance(material, dict) else "")
            material_number = (material_number or "").strip()
            quantity = entry.get("Qty") or 0.0
            if target is None:
                details.append("%s x %s" % (
                    material_number or source or "?", quantity))
                continue
            if source in seen:
                details.append("%s x %s (duplicate)" % (
                    material_number or source, quantity))
                continue
            seen.add(source)
            if expected_date:
                entry_date = str(
                    entry.get("DeliveryDate")
                    or entry.get("FDeliveryDate") or "")[:10]
                if entry_date != expected_date:
                    details.append("date %s != %s" % (
                        entry_date, expected_date))
            if abs(quantity - target["quantity"]) > 0.000001:
                details.append("%s: %s != %s" % (
                    target["product"], quantity, target["quantity"]))
            if target["materials"] and material_number not in target["materials"]:
                details.append("%s: %s not in %s" % (
                    target["product"], material_number or "?",
                    ", ".join(sorted(target["materials"]))))
        for source, target in targets.items():
            if source not in seen:
                details.append("%s x %s" % (
                    target["product"], target["quantity"]))
        if details:
            raise UserError(_(
                "%(document)s: the Kingdee delivery notice %(number)s does not "
                "match the notice (%(details)s).",
            ) % {
                "document": self.display_name,
                "number": number,
                "details": "; ".join(details),
            })

    def _kingdee_apply_notice_quantities(self, client, number):
        """Make the converted notice carry the lines, quantities and date of this notice.

        Kingdee Push converts every open line of the sales orders involved and
        ignores ``EntryIds``, so a notice that carries only part of the orders
        receives extra entries. The entries the notice does not carry are
        removed by saving only its own entries with ``IsDeleteEntry=True``; the
        lines it ships keep the account price because only ``FEntryID``,
        ``FQty`` and ``FDeliveryDate`` are sent. A notice that asks more than
        the sales order has open is refused here instead of leaving a different
        quantity in the account.

        The conversion dates the delivery notice on the day of the conversion
        and its entries on the delivery date of the sales order, so the header
        date and the delivery date of the entries are set to the delivery date
        of this notice. An audited document is un-audited before the save and
        audited again by the push.
        """
        self.ensure_one()
        targets = self._kingdee_notice_target_lines()
        if not targets:
            raise UserError(_("%s has no quantity to push.") % self.display_name)
        data = client.get_response_data(
            client.view("SAL_DELIVERYNOTICE", number=number, res_record=self))
        if not data.get("Id"):
            raise UserError(_(
                "Kingdee returned no delivery notice %s to check.",
            ) % number)
        entries = self._kingdee_readback_entries(data)
        by_source = {}
        for entry in entries:
            source = entry.get("SOEntryId")
            if not source:
                continue
            if source in by_source:
                raise UserError(_(
                    "%(document)s: Kingdee returned several lines for entry "
                    "%(entry)s.",
                ) % {"document": self.display_name, "entry": source})
            by_source[source] = entry
        missing = [
            target for source, target in targets.items() if source not in by_source]
        if missing:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: the Kingdee sales order "
                "has no open quantity for %(lines)s.",
            ) % {
                "document": self.display_name,
                "lines": ", ".join(sorted(
                    "%s x %s" % (target["product"], target["quantity"])
                    for target in missing)),
            })
        over = []
        for source, target in targets.items():
            available = by_source[source].get("Qty") or 0.0
            if target["quantity"] > available + 0.000001:
                over.append("%s: %s > %s" % (
                    target["product"], target["quantity"], available))
        if over:
            raise UserError(_(
                "%(document)s cannot be pushed to Kingdee: the Kingdee sales order "
                "has less open quantity than the notice asks (%(lines)s).",
            ) % {
                "document": self.display_name,
                "lines": "; ".join(sorted(over)),
            })
        notice_date = self._kd_date(self.date_delivery)
        save_entries = []
        entries_dated = False
        for source, entry in by_source.items():
            if source not in targets:
                continue
            row = {
                "FEntryID": entry.get("Id"),
                "FQty": targets[source]["quantity"],
            }
            if notice_date:
                row["FDeliveryDate"] = notice_date
                entry_date = str(
                    entry.get("DeliveryDate")
                    or entry.get("FDeliveryDate") or "")[:10]
                if entry_date != notice_date:
                    entries_dated = True
            save_entries.append(row)
        header_date = str(data.get("Date") or data.get("FDate") or "")[:10]
        header_dated = bool(notice_date) and header_date != notice_date
        creator_ref = self._kd_creator_ref()
        creator_mismatch = bool(creator_ref) and (
            self._kingdee_document_creator_id(data)
            != str(creator_ref.get("FUserId") or "").strip())
        approver_ref = self._kd_approver_ref()
        approver_mismatch = bool(approver_ref) and (
            self._kingdee_document_approver_id(data)
            != str(approver_ref.get("FUserId") or "").strip())
        needs_save = (
            len(entries) != len(targets)
            or any(
                abs((by_source[source].get("Qty") or 0.0)
                    - targets[source]["quantity"]) > 0.000001
                for source in targets)
            or header_dated
            or entries_dated
            or creator_mismatch
            or approver_mismatch
        )
        if needs_save:
            model = {"FID": data.get("Id"), "FEntity": save_entries}
            if notice_date:
                model["FDate"] = notice_date
            if creator_mismatch:
                model["FCreatorId"] = creator_ref
            if approver_mismatch:
                model["FApproverId"] = approver_ref
            status = str(data.get("DocumentStatus") or "").strip()
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", "SAL_DELIVERYNOTICE",
                    numbers=[number], res_record=self)
            client.save(
                "SAL_DELIVERYNOTICE", model,
                res_record=self, IsDeleteEntry="True",
            )
            data = client.get_response_data(
                client.view("SAL_DELIVERYNOTICE", number=number, res_record=self))
            if not data.get("Id"):
                raise UserError(_(
                    "Kingdee returned no delivery notice %s after saving it.",
                ) % number)
            entries = self._kingdee_readback_entries(data)
            self._kingdee_check_creator_applied(data, creator_ref, number)
            self._kingdee_check_approver_applied(data, approver_ref, number)
        self._kingdee_check_notice_matches(entries, targets, number, data)
        return True

    def _kingdee_bill_entry_count(self):
        """Lines the notice is sent with, one per Kingdee sales order entry."""
        self.ensure_one()
        return len(self._kingdee_notice_target_lines())

    def _kingdee_readback_entry_count(self, data):
        """Lines the account holds on the notice."""
        return len(self._kingdee_readback_entries(data))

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
