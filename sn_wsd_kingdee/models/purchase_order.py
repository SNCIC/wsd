# -*- coding: utf-8 -*-
"""Purchase orders pushed to ``PUR_PurchaseOrder``.

Every purchase order of the account is created by **converting an audited
purchase requisition** (``Push`` on ``PUR_Requisition`` with the conversion rule
``PUR_Requisition-PUR_PurchaseOrder``): the account refuses to treat an order
saved on its own as linked to its requisitions. The conversion gives the target
order its number and links every target entry to the requisition entry that
produced it (``FPOOrderEntry_Link.SId``), and writes the ordered quantity back
to the requisition.

The account requires twelve values on a standard purchase order and four of them
are its own data: the purchase organization, the supplier number, the bill type
(``CGDD01_SYS`` standard) and the business type (``CG`` standard). The three
entities of the object are used as the account expects them:

``FBillHead``
    flat fields (date, organization, supplier, bill type, business type);
``FPOOrderFinance``
    the settlement currency and the pricing point, one per document;
``FPOOrderEntry``
    one row per order line, with the three units the account insists on (purchase,
    pricing and stock unit), the tax rate and the amount.

The tax rate is computed from the taxes of the Odoo line, so an account that books
the purchase tax from the line rate gets the same figure as the order. The prices,
however, are read from the amounts of the line and not from its unit price: this
database records its purchase prices **tax included**, so ``price_unit`` already
carries the tax and sending it as the tax excluded price of the account books the
tax twice (the P00270 case, see docs/kingdee-接入SOP.md).

**Merge and partial quantities.** A purchase order may buy several purchase
request lines (several requisitions, or several lines of one request) and only a
part of the approved quantity of each (the buyer splits a request into several
orders). The conversion is called with all source requisitions and the selected
requisition entries; it converts the open quantity of every selected entry and
builds a target entry per source entry. Before the target order is submitted the
payload is saved on its ``FID`` keeping one ``FEntryID`` per selected target entry
and reducing its ``FQty`` to the quantity this order buys; ``IsDeleteEntry``
removes the entries of requisition lines this order does not buy. The conversion
link rows stay attached to the kept entries, so the requisitions get exactly the
ordered quantity written back and remain open for the next batch.

The order number follows the Kingdee numbering rule of ``PUR_PurchaseOrder``
(``CGDD`` + year and month + serial) when the order is created, so the number
printed on the Odoo purchase contract is already the Kingdee ``FBillNo``. The
conversion of the requisitions creates the target order in the account; when
that order carries another number, it is changed to the Odoo number right after
the conversion, so both sides keep one document number (the Odoo number never
changes after the push).
"""

import logging

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)

REQUISITION_FORM_ID = "PUR_Requisition"
# Conversion rule of the account (read from the link rows of an order it
# converted: CGDD26120053 links to CGSQ26120041 with RuleId below).
PURCHASE_REQUISITION_CONVERSION_RULE = "PUR_Requisition-PUR_PurchaseOrder"
# Conversion rule of the account turning a subcontract order into a standard
# subcontract purchase order (observed on CGDD26100021: FPOOrderEntry_Link RuleId).
SUBCONTRACT_PURCHASE_CONVERSION_RULE = "PUR_SUBREQORDER-PurchaseOrder"


def _kingdee_watched_snapshot(record, fields):
    """Values of watched fields, for a before/after comparison."""
    values = []
    for field in fields:
        value = record[field]
        if isinstance(value, models.BaseModel):
            value = tuple(sorted(value.ids))
        values.append(value)
    return tuple(values)


class PurchaseOrder(models.Model):
    """A purchase order of the MES, pushed as ``PUR_PurchaseOrder``."""

    _name = "purchase.order"
    _inherit = ["purchase.order", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "purchase_order"

    # Header fields the Kingdee payload reads: a write of one of them on an order
    # the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "name", "contract_number", "partner_id", "currency_id", "date_order",
        "date_approve", "company_id", "user_id", "order_line",
    )

    kingdee_push_down = fields.Boolean(
        string="Converted from Purchase Requisitions", readonly=True, copy=False,
        help="Whether the Kingdee purchase order was created by converting the "
             "linked purchase requisitions. Off on orders already pushed before "
             "the conversion existed: they stay on the direct save path and are "
             "never converted a second time.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new order the way the Kingdee account does.

        The rule is the one measured on the account (``CGDD`` + ``YYMM`` + a
        4 digit serial reset each month). The conversion of the requisitions
        later adopts this number as the target ``FBillNo``, so the order keeps
        the number its contract was printed with before the push.
        """
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, "PUR_PurchaseOrder", "CGDD01_SYS",
                document_date=vals.get("date_order") or fields.Datetime.now(),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
        return super().create(vals_list)

    def _kingdee_number_document_date(self):
        """Date the purchase order numbering rule reads.

        The order date (``date_order``) is the date the number was allocated
        with at creation. The approval/purchase date may be in a later month;
        reading it here would renumber an order when it is pushed, which is
        exactly what the fixed contract number must not do.
        """
        self.ensure_one()
        return self.date_order or self.create_date or fields.Datetime.now()

    def write(self, vals):
        """Queue the pushed order for an update when a watched field changes."""
        syncing = (self.env.context.get("sn_kingdee_syncing")
                   or self.env.context.get("sn_kingdee_skip_numbering"))
        watched = [
            field for field in self._kingdee_change_watched_fields
            if field in vals and field in self._fields
        ]
        before = {}
        if watched and not syncing:
            for order in self:
                before[order.id] = _kingdee_watched_snapshot(order, watched)
        result = super().write(vals)
        if syncing:
            return result
        if "name" in vals:
            for order in self:
                has_copy = bool(
                    (order.kingdee_master_id or "").strip()
                    or (order.kingdee_number or "").strip()
                )
                if has_copy and order.name != order.kingdee_number:
                    order.with_context(sn_kingdee_syncing=True).write({
                        "kingdee_number": order.name,
                    })
        if before:
            changed = self.filtered(
                lambda order: order.state in ("purchase", "done")
                and _kingdee_watched_snapshot(order, watched)
                != before.get(order.id))
            if changed:
                changed._kingdee_mark_modified()
        return result

    # ------------------------------------------------------------------
    # Values of the document
    # ------------------------------------------------------------------
    def _kd_creator_candidates(self):
        self.ensure_one()
        request_lines = self.env["purchase.request.line"]
        for line in self.order_line:
            request_lines |= line.purchase_request_lines
            request_lines |= (
                line.purchase_request_allocation_ids.purchase_request_line_id)
        candidates = [self.create_uid, self.user_id]
        reviewer = getattr(self, "sn_reviewer_id", False)
        if reviewer:
            candidates.append(reviewer)
        candidates.extend(request_lines.request_id.requested_by)
        return candidates

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_creator_candidates()

    def _kingdee_has_purchase_requests(self):
        """Whether this order buys purchase request lines."""
        self.ensure_one()
        return any(
            line.purchase_request_lines or line.purchase_request_allocation_ids
            for line in self.order_line if not line.display_type)

    def _kingdee_uses_push_down(self):
        """Whether the Kingdee copy of this order comes from the requisitions.

        A new order and an order whose conversion already returned a Kingdee
        copy use the conversion. An order the account received before the
        conversion existed (its copy carries a number but no conversion flag or
        entry ids) keeps the direct save path so its history and downstream
        documents stay valid.
        """
        self.ensure_one()
        if self.kingdee_push_down:
            return True
        if (not (self.kingdee_master_id or "").strip()
                and not (self.kingdee_number or "").strip()):
            return True
        return any(line.kingdee_entries for line in self.order_line)

    def _kingdee_purchase_sources(self):
        """Kingdee purchase orders the product lines of this order map to.

        The order's primary Kingdee purchase order (``kingdee_master_id`` /
        ``kingdee_number``) comes first, followed by any other Kingdee purchase
        order named by a line mapping. A ``kingdee_entries`` item may carry its
        own ``kingdee_master_id`` and/or ``kingdee_number`` when the order is
        linked to several existing Kingdee purchase orders; items without those
        keys belong to the primary Kingdee purchase order.
        """
        self.ensure_one()
        sources = []
        by_key = {}

        def _add(master_id, number):
            master_id = str(master_id or "").strip()
            number = str(number or "").strip()
            if not master_id and not number:
                return
            key = master_id or ("number:%s" % number)
            source = by_key.get(key)
            if source is None:
                source = {"master_id": master_id, "number": number}
                by_key[key] = source
                sources.append(source)
                return
            if not source["master_id"] and master_id:
                source["master_id"] = master_id
            if not source["number"] and number:
                source["number"] = number

        _add(self.kingdee_master_id, self.kingdee_number)
        for line in self.order_line:
            if line.display_type:
                continue
            for mapping in (line.kingdee_entries or []):
                if not isinstance(mapping, dict):
                    continue
                _add(
                    mapping.get("kingdee_master_id") or mapping.get("master_id"),
                    mapping.get("kingdee_number") or mapping.get("number"),
                )
        return sources

    def _kingdee_has_converted_target(self):
        """Whether the conversion already produced the Kingdee order.

        A push that converted the requisitions and then failed on the Save
        keeps the target identity (``_kingdee_flag_push_failure``) so the next
        attempt updates that copy. Those entries are already converted: the
        retry must not build a supplementary requisition for them.
        """
        self.ensure_one()
        return bool(
            self._kingdee_uses_push_down()
            and ((self.kingdee_master_id or "").strip()
                 or (self.kingdee_number or "").strip()))

    def _kingdee_clear_target_order(self):
        """Forget a conversion target the account no longer holds."""
        self.ensure_one()
        vals = {}
        for field_name in ("kingdee_master_id", "kingdee_number",
                           "kingdee_push_down"):
            if field_name in self._fields:
                vals[field_name] = False
        if vals:
            self.with_context(sn_kingdee_syncing=True).write(vals)
        for line in self.order_line:
            if line.kingdee_entries:
                line.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_entries": False,
                })

    def _kingdee_subcontract_productions(self):
        """Subcontracting manufacturing orders generated by this order's receipt."""
        self.ensure_one()
        if "subcontractor_id" not in self.env["mrp.production"]._fields:
            return self.env["mrp.production"]
        productions = self.env["mrp.production"]
        pickings = self.picking_ids | self.order_line.move_ids.picking_id
        for picking in pickings:
            if hasattr(picking, "_get_subcontract_production"):
                productions |= picking._get_subcontract_production()
        if not productions:
            moves = self.order_line.move_ids.filtered(
                lambda move: getattr(move, "is_subcontract", False))
            if moves and hasattr(moves, "_get_subcontract_production"):
                productions |= moves._get_subcontract_production()
        return productions.filtered(lambda production: production.subcontractor_id)

    @staticmethod
    def _kingdee_partner_in_hierarchy(partner, parents):
        current = partner
        seen = set()
        while current and current.id not in seen:
            seen.add(current.id)
            if current in parents:
                return True
            current = current.parent_id
        return False

    def _kingdee_is_subcontract_order(self):
        """Whether this purchase order follows Odoo's subcontracting flow."""
        self.ensure_one()
        if self._kingdee_subcontract_productions():
            return True
        partner = self.partner_id
        if not partner:
            return False
        bom_model = self.env["mrp.bom"].sudo()
        for line in self.order_line:
            if line.display_type or not line.product_id:
                continue
            boms = bom_model.search([
                ("active", "=", True), ("type", "=", "subcontract"),
                ("product_tmpl_id", "=", line.product_id.product_tmpl_id.id),
                "|", ("company_id", "=", False),
                ("company_id", "=", self.company_id.id),
            ])
            for bom in boms:
                if self._kingdee_partner_in_hierarchy(
                        partner, bom.subcontractor_ids):
                    return True
        return False

    def _kingdee_uses_requisition_pushdown(self):
        """Whether the order is converted from purchase requisitions."""
        return self._kingdee_uses_push_down() and not self._kingdee_is_subcontract_order()

    def _kingdee_bill_kind(self):
        self.ensure_one()
        if self._kingdee_is_subcontract_order():
            return "subcontract_purchase_order"
        return super()._kingdee_bill_kind()

    def _kingdee_order_product_lines(self):
        """Order lines that carry a purchasable quantity."""
        self.ensure_one()
        return self.order_line.filtered(
            lambda line: not line.display_type and line.product_id
            and line.product_qty > 0)

    def _kingdee_line_allocation_records(self, line):
        """All purchase request allocations that feed an order line."""
        self.ensure_one()
        allocations = line.purchase_request_allocation_ids
        move_allocations = self.env["purchase.request.allocation"].sudo().search([
            ("stock_move_id.purchase_line_id", "=", line.id),
            ("purchase_request_line_id", "!=", False),
        ])
        return (allocations | move_allocations).filtered(
            lambda allocation: allocation.purchase_request_line_id).sorted("id")

    def _kingdee_line_allocations(self, line):
        """``[(request line, quantity in its UOM)]`` an order line buys."""
        self.ensure_one()
        grouped = {}
        order = []
        for allocation in self._kingdee_line_allocation_records(line):
            request_line = allocation.purchase_request_line_id
            if request_line.cancelled:
                continue
            if request_line.id not in grouped:
                grouped[request_line.id] = [request_line, 0.0]
                order.append(request_line.id)
            grouped[request_line.id][1] += (
                allocation.requested_product_uom_qty or 0.0)
        return [grouped[key] for key in order]

    def _kingdee_line_pair_shares(self, line):
        """Request lines of an order line with the quantity sent for each.

        The ordered quantity of the order line is authoritative: when the
        current allocations no longer add up to it, the quantity is distributed
        over the linked request lines in proportion to their requested
        quantities instead of refusing the push.
        """
        self.ensure_one()
        pairs = self._kingdee_line_allocations(line)
        po_uom = line.product_uom_id or line.product_id.uom_id

        def convert_qty(quantity, request_line):
            request_uom = (
                request_line.product_uom_id or request_line.product_id.uom_id)
            return (request_uom._compute_quantity(quantity, po_uom)
                    if request_uom and po_uom and request_uom != po_uom
                    else quantity)

        shares = []
        weights = []
        total = 0.0
        for request_line, qty_request in pairs:
            qty = convert_qty(qty_request, request_line)
            shares.append([request_line, qty])
            total += qty
            requested = request_line.product_qty or qty_request
            weights.append(max(convert_qty(requested, request_line), 0.0))
        if (po_uom and shares and float_compare(
                total, line.product_qty,
                precision_rounding=po_uom.rounding) != 0):
            total_weight = sum(weights)
            if total_weight <= 0:
                weights = [share[1] for share in shares]
                total_weight = sum(weights)
            if total_weight <= 0:
                weights = [1.0] * len(shares)
                total_weight = float(len(shares))
            remaining = line.product_qty
            for index, (share, weight) in enumerate(zip(shares, weights)):
                if index == len(shares) - 1:
                    share[1] = remaining
                else:
                    qty = line.product_qty * weight / total_weight
                    share[1] = qty
                    remaining -= qty
        return [(request_line, qty) for request_line, qty in shares]

    def _kingdee_order_specs(self, require_entries=True):
        """One entry spec per purchase request line this order buys.

        The Kingdee target entry of the request line is read from
        ``kingdee_entries`` on the order line when ``require_entries`` is set.
        """
        self.ensure_one()
        specs = []
        seen = {}
        for line in self._kingdee_order_product_lines():
            pairs = self._kingdee_line_pair_shares(line)
            if not pairs:
                raise UserError(_(
                    "%(document)s line %(line)s cannot be pushed to Kingdee: it "
                    "has no purchase request allocation. Create the order from "
                    "the purchase request.",
                ) % {"document": self.display_name, "line": line.display_name})
            entries = {}
            if require_entries:
                for mapping in (line.kingdee_entries or []):
                    if (isinstance(mapping, dict)
                            and mapping.get("request_line_id")):
                        entries[int(mapping["request_line_id"])] = mapping
            for request_line, qty in pairs:
                if request_line.id in seen:
                    raise UserError(_(
                        "Purchase request line %(line)s is allocated to more than "
                        "one line of %(document)s: one purchase request entry can "
                        "be converted only once per purchase order.",
                    ) % {"line": request_line.display_name,
                         "document": self.display_name})
                seen[request_line.id] = line
                spec = {
                    "line": line,
                    "request_line": request_line,
                    "qty": qty,
                    "source_entry_id": (
                        getattr(request_line, "kingdee_entry_id", 0) or 0),
                    "entry_id": 0,
                }
                if require_entries:
                    if not spec["source_entry_id"]:
                        raise UserError(_(
                            "%(document)s line %(line)s has no Kingdee requisition "
                            "entry: synchronize the purchase request %(request)s "
                            "first.",
                        ) % {"document": self.display_name,
                             "line": line.display_name,
                             "request": request_line.request_id.display_name})
                    mapping = entries.get(request_line.id)
                    if not mapping or not mapping.get("entry_id"):
                        raise UserError(_(
                            "%(document)s line %(line)s has no Kingdee purchase "
                            "order entry for purchase request line %(request)s: "
                            "the order was changed after the requisition was "
                            "converted.",
                        ) % {"document": self.display_name,
                             "line": line.display_name,
                             "request": request_line.display_name})
                    spec["entry_id"] = int(mapping["entry_id"])
                specs.append(spec)
        return specs

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        quantity = sum(self.order_line.mapped("product_qty"))
        amount = sum(self.order_line.mapped("price_subtotal"))
        return quantity, amount

    def _kingdee_bill_amounts(self):
        """Amount without tax and amount with tax of the whole order."""
        self.ensure_one()
        return (
            sum(self.order_line.mapped("price_subtotal")),
            sum(self.order_line.mapped("price_total")),
        )

    def _kingdee_readback_entries(self, data):
        entries = data.get("POOrderEntry") or data.get("FPOOrderEntry") or []
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _kingdee_readback_entry_count(self, data):
        """Lines the account holds on the order."""
        return len(self._kingdee_readback_entries(data))

    def _kingdee_readback_ordered_entries(self, data):
        """Read-back entries in the order of the specs that produced them."""
        entries = self._kingdee_readback_entries(data)
        if self._kingdee_uses_requisition_pushdown():
            specs = self._kingdee_order_specs()
            by_id = {str(entry.get("Id")): entry for entry in entries}
            ordered = []
            for spec in specs:
                entry = by_id.get(str(spec["entry_id"]))
                if entry is not None:
                    ordered.append(entry)
            return ordered
        return sorted(entries, key=lambda entry: entry.get("Seq") or 0)

    def _kingdee_readback_amounts(self, data):
        """Amounts the account holds on the lines of the order."""
        entries = self._kingdee_readback_entries(data)
        if not entries:
            return None, None
        return (
            sum(entry.get("Amount") or 0.0 for entry in entries),
            sum(entry.get("AllAmount") or 0.0 for entry in entries),
        )

    def _kingdee_bill_unit_prices(self):
        """Prices of the order lines in the order they are sent."""
        self.ensure_one()
        if self._kingdee_uses_requisition_pushdown():
            return [
                self._kd_line_unit_prices(spec["line"],
                                          spec["line"].product_qty)
                for spec in self._kingdee_order_specs()
            ]
        return [
            self._kd_line_unit_prices(line, line.product_qty)
            for line in self.order_line if line.product_qty
        ]

    def _kingdee_bill_tax_rates(self):
        """Tax rates of the lines that are sent, in the order they are sent."""
        self.ensure_one()
        if self._kingdee_uses_requisition_pushdown():
            return [
                self._kingdee_tax_rate(spec["line"])
                for spec in self._kingdee_order_specs()
            ]
        return [
            self._kingdee_tax_rate(line)
            for line in self.order_line if line.product_qty
        ]

    def _kingdee_readback_tax_rates(self, data):
        """Tax rates the account holds on the lines of the order."""
        entries = self._kingdee_readback_ordered_entries(data)
        if not entries:
            return None
        return [
            self._kd_readback_float(entry, "FEntryTaxRate", "TaxRate")
            for entry in entries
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

    def _kingdee_bill_entry_materials(self):
        """Materials of the lines that are sent, with the code they mirror."""
        self.ensure_one()
        lines = self.order_line.filtered(
            lambda line: line.product_qty and line.product_id)
        return [
            (
                line.product_id.display_name,
                self._kd_product_number(line.product_id),
                (line.product_id.default_code or "").strip(),
            )
            for line in lines
        ]

    def _kingdee_bill_entry_count(self):
        """Lines the order is sent with: the ones carrying a quantity."""
        self.ensure_one()
        if self._kingdee_uses_requisition_pushdown():
            return len(self._kingdee_order_specs())
        return len([line for line in self.order_line if line.product_qty])

    def _kingdee_tax_rate(self, line):
        """Tax rate in percent of an order line (0 when it carries no tax)."""
        rate = 0.0
        for tax in line.tax_ids:
            if tax.amount_type == "percent":
                rate += tax.amount
        return rate

    def _kd_purchase_date(self, value):
        """Business date of a purchase datetime in the local ledger timezone.

        Odoo stores datetimes in UTC while the operators plan in their own
        timezone: a date-only planning date (for example one created by the
        purchase request wizard) is stored as local midnight, which in UTC falls
        on the previous day. Formatting the raw UTC value sent a delivery date
        one day earlier than the date the buyer saw (P00377). Background pushes
        run as the superuser without a timezone, so the order's user timezone is
        the fallback instead of ``env.tz``.
        """
        if not value:
            return ""
        tz_name = (
            self.env.context.get("tz")
            or (self.user_id.partner_id.tz if self.user_id else False)
            or (self.create_uid.partner_id.tz if self.create_uid else False)
            or "Asia/Shanghai"
        )
        local_value = fields.Datetime.context_timestamp(
            self.with_context(tz=tz_name), value)
        return local_value.strftime("%Y-%m-%d")

    def _kingdee_delivery_date(self, line, purchase_date):
        """Delivery date of an order line, never before the purchase date.

        Kingdee refuses to save a purchase order whose entry delivery date is
        earlier than the document date (``FDeliveryDate < FDate``). Odoo allows
        a planned date before the confirmation date (an overdue purchase
        request, for example), so the payload falls back to the purchase date
        when the line is earlier.
        """
        planned_date = self._kd_purchase_date(
            line.date_planned or self.date_approve or self.date_order)
        if purchase_date and planned_date:
            return max(planned_date, purchase_date)
        return planned_date or purchase_date

    # ------------------------------------------------------------------
    # Requisition down-push
    # ------------------------------------------------------------------
    def _kingdee_requisition_live_entries(self, client, request, cache):
        """Live entries of a Kingdee requisition, by entry id, or None."""
        self.ensure_one()
        key = ("live", request.id)
        if key in cache:
            return cache[key]
        entries_map = None
        if ((request.kingdee_master_id or "").strip()
                or (request.kingdee_number or "").strip()):
            data = client.get_response_data(client.view(
                REQUISITION_FORM_ID,
                number=request.kingdee_number or None,
                record_id=request.kingdee_master_id or None,
                res_record=request))
            if isinstance(data, dict) and data:
                entries = data.get("ReqEntry") or data.get("FEntity") or []
                entries_map = {}
                if isinstance(entries, list):
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        entry_id = entry.get("Id")
                        if entry_id:
                            entries_map[str(entry_id)] = entry
        cache[key] = entries_map
        return entries_map

    def _kingdee_requisition_entry_remaining(self, client, request, cache):
        """Open quantity of every entry of a Kingdee requisition, by entry id."""
        self.ensure_one()
        entries_map = self._kingdee_requisition_live_entries(
            client, request, cache)
        if entries_map is None:
            return None
        open_map = {}
        for key, entry in entries_map.items():
            remain = entry.get("RemainQty")
            if remain is None:
                approve = entry.get("ApproveQty")
                if approve is None:
                    approve = entry.get("ReqQty")
                ordered = entry.get("OrderQty") or 0.0
                try:
                    remain = max(
                        float(approve or 0.0) - float(ordered or 0.0),
                        0.0)
                except (TypeError, ValueError):
                    remain = 0.0
            try:
                open_map[key] = float(remain or 0.0)
            except (TypeError, ValueError):
                open_map[key] = 0.0
        return open_map

    def _kingdee_request_line_open_qty(self, client, request, request_line,
                                       open_map):
        """Open Kingdee quantity of a request line, refreshing a stale entry id.

        A requisition un-audited and saved again (the conversion alignment, for
        one) gets new entry ids in the account; the id kept on the Odoo line may
        then match no live entry even though the line is still convertible. The
        line is refreshed from the account once before it is judged unusable.
        """
        entry_id = getattr(request_line, "kingdee_entry_id", 0) or 0
        if not entry_id:
            return None
        remaining = open_map.get(str(entry_id))
        if remaining is not None:
            return remaining
        request._kingdee_read_requisition_entries(client)
        request_line.invalidate_recordset(["kingdee_entry_id"])
        entry_id = getattr(request_line, "kingdee_entry_id", 0) or 0
        if not entry_id:
            return None
        return open_map.get(str(entry_id))

    def _kingdee_request_line_is_convertible(self, client, line, request_line,
                                             qty_po, cache):
        """Whether a request line can still supply a quantity from Kingdee."""
        self.ensure_one()
        request = request_line.request_id
        po_uom = line.product_uom_id or line.product_id.uom_id
        base_uom = line.product_id.uom_id or po_uom
        needed_base = (
            po_uom._compute_quantity(qty_po, base_uom)
            if po_uom and base_uom and po_uom != base_uom else qty_po)
        precision = (base_uom.rounding if base_uom else 0.0) or 0.000001
        entry_id = getattr(request_line, "kingdee_entry_id", 0) or 0
        if request.kingdee_skip_push:
            if request.kingdee_sync_state != "audited":
                return False
            if not ((request.kingdee_master_id or "").strip()
                    or (request.kingdee_number or "").strip()):
                return False
            if not entry_id:
                return False
            open_map = self._kingdee_requisition_entry_remaining(
                client, request, cache)
            if not open_map:
                return False
            remaining = self._kingdee_request_line_open_qty(
                client, request, request_line, open_map)
            return remaining is not None and remaining + precision >= needed_base
        if (request.kingdee_sync_state != "audited"
                or not (request.kingdee_number or "").strip()
                or request.kingdee_sync_state == "modified"):
            # The regular synchronization step pushes or updates this request
            # before the conversion, so its current open quantity is not final.
            return True
        if not entry_id:
            return True
        open_map = self._kingdee_requisition_entry_remaining(
            client, request, cache)
        if open_map is None:
            return True
        remaining = self._kingdee_request_line_open_qty(
            client, request, request_line, open_map)
        if remaining is None:
            return False
        return remaining + precision >= needed_base

    def _kingdee_generated_marker(self, line_quantities):
        """Stable marker of the generated requisition of this order."""
        self.ensure_one()
        parts = ["SNKG-%s" % self.id]
        for line_id, qty in sorted(line_quantities):
            parts.append("%s:%.4f" % (line_id, qty or 0.0))
        return "-".join(parts)

    def _kingdee_adopt_generated_requisition(self, client, request):
        """Adopt a requisition a rolled-back generated push already created.

        A push transaction that saved the generated requisition in Kingdee and
        then rolled back loses the local copy and its number. The next attempt
        creates a new local request with a fresh number, so before Save it looks
        up the marker written into ``FNote`` and adopts the existing account
        document instead of creating a duplicate.
        """
        self.ensure_one()
        if ((request.kingdee_master_id or "").strip()
                or (request.kingdee_number or "").strip()):
            return False
        generated_lines = request.line_ids.filtered(
            lambda line: line.sn_kingdee_generated_order_line_id)
        if not generated_lines:
            return False
        marker = self._kingdee_generated_marker([
            (line.sn_kingdee_generated_order_line_id.id, line.product_qty)
            for line in generated_lines
        ])
        escaped = marker.replace("'", "''")
        bill_no = ""
        try:
            for row in client.iter_bill_query(
                    REQUISITION_FORM_ID,
                    "FBillNo,FNote,FCancelStatus",
                    filter_string="FNote like '%%%s%%'" % escaped,
                    page_size=20):
                if marker not in str(row.get("FNote") or ""):
                    continue
                if str(row.get("FCancelStatus") or "A").strip() == "B":
                    continue
                bill_no = str(row.get("FBillNo") or "").strip()
                if bill_no:
                    break
        except Exception as error:  # noqa: BLE001 - lookup is best effort
            _logger.warning(
                "Kingdee lookup of generated requisition %s failed: %s",
                marker, error)
            return False
        if not bill_no:
            return False
        data = client.get_response_data(client.view(
            REQUISITION_FORM_ID, number=bill_no, res_record=request))
        master_id = str((data or {}).get("Id") or "").strip()
        if not master_id:
            return False
        status = str(
            (data or {}).get("DocumentStatus")
            or (data or {}).get("FDocumentStatus") or "").strip()
        request.with_context(sn_kingdee_syncing=True).write({
            "kingdee_number": bill_no,
            "kingdee_master_id": master_id,
            "kingdee_sync_state": "audited" if status == "C" else "saved",
        })
        if status == "C":
            request._kingdee_store_readback(data)
        return True

    def _kingdee_create_generated_requisition(self, plans):
        """Create the supplementary requisition in the current transaction."""
        self.ensure_one()
        company = self.company_id or self.env.company
        purchase_date = fields.Date.to_date(self._kd_purchase_date(
            self.date_approve or self.date_order or fields.Datetime.now()
        )) or fields.Date.context_today(self)
        requester = (self.user_id or getattr(self, "sn_reviewer_id", False)
                     or self.create_uid or self.env.ref("base.user_root"))
        marker = self._kingdee_generated_marker([
            (plan["line"].id, plan["qty"]) for plan in plans])
        line_vals = []
        for plan in plans:
            line = plan["line"]
            planned_text = self._kd_purchase_date(
                line.date_planned or self.date_approve or self.date_order
                or fields.Datetime.now())
            planned = (fields.Date.to_date(planned_text)
                       if planned_text else purchase_date)
            uom = line.product_uom_id or line.product_id.uom_id
            line_vals.append({
                "name": line.name or line.product_id.display_name,
                "product_id": line.product_id.id,
                "product_qty": plan["qty"],
                "product_uom_id": uom.id,
                "approved_qty": plan["qty"],
                "date_required": planned or purchase_date,
                "sn_kingdee_generated_order_line_id": line.id,
            })
        vals = {
            "company_id": company.id,
            "requested_by": requester.id,
            "origin": self.name,
            "description": _(
                "Automatically created for the Kingdee conversion of purchase "
                "order %s.") % self.name + " [%s]" % marker,
            "date_start": purchase_date,
            "state": "in_progress",
            "line_ids": [Command.create(item) for item in line_vals],
        }
        if self.picking_type_id:
            vals["picking_type_id"] = self.picking_type_id.id
        request = self.env["purchase.request"].sudo().with_company(
            company).with_context(sn_kingdee_syncing=True).create([vals])
        return request.id, request.line_ids.ids

    def _kingdee_push_generated_requisition(self, request):
        """Push a generated requisition with the normal requisition flow."""
        self.ensure_one()
        request.sudo()._kingdee_push_one()

    def _kingdee_prepare_generated_requisitions(self, client):
        """Replace missing requisition quantities with supplementary requests.

        A purchase order without any purchase request (a manual RFQ or a
        replenishment order) gets a generated approved request line for the
        quantity it buys, pushed to Kingdee and attached to the order line so
        the conversion still produces the purchase order from a requisition. An
        order line that already references a purchase request never generates a
        second requisition: it is refused instead when that request cannot
        supply the quantity.
        """
        self.ensure_one()
        if self._kingdee_has_converted_target():
            # The chosen requisition entries are already converted into the
            # Kingdee target order: a supplementary request would carry entries
            # the target does not link to.
            return False
        plans = []
        open_cache = {}
        for line in self._kingdee_order_product_lines():
            shares = self._kingdee_line_pair_shares(line)
            keep_request_lines = self.env["purchase.request.line"]
            usable_qty = 0.0
            for request_line, qty in shares:
                if self._kingdee_request_line_is_convertible(
                        client, line, request_line, qty, open_cache):
                    keep_request_lines |= request_line
                    usable_qty += qty
            po_uom = line.product_uom_id or line.product_id.uom_id
            missing = line.product_qty - usable_qty
            if po_uom and float_compare(
                    missing, 0.0, precision_rounding=po_uom.rounding) <= 0:
                missing = 0.0
            keep_ids = set(keep_request_lines.ids)
            allocations = self._kingdee_line_allocation_records(line)
            keep_allocations = allocations.filtered(
                lambda allocation: allocation.purchase_request_line_id.id
                in keep_ids)
            stale_allocations = allocations - keep_allocations
            if missing <= 0.0 and not stale_allocations:
                continue
            if shares:
                # An order linked to an existing purchase request keeps that
                # request: never replace its lines with a supplementary one.
                request_names = ", ".join(dict.fromkeys(
                    request_line.request_id.display_name
                    for request_line, _qty in shares))
                raise UserError(_(
                    "%(document)s line %(line)s references purchase request(s) "
                    "%(requests)s that cannot supply the ordered quantity in "
                    "Kingdee (%(missing)s missing). Adjust the purchase order or "
                    "the purchase request; no supplementary purchase request is "
                    "created for an existing request.",
                ) % {
                    "document": self.display_name,
                    "line": line.display_name,
                    "requests": request_names,
                    "missing": missing,
                })
            plans.append({
                "line": line,
                "qty": max(missing, 0.0),
                "keep_request_lines": keep_request_lines,
                "stale_allocations": stale_allocations,
                "generated_line": self.env["purchase.request.line"],
            })
        if not plans:
            return False
        requested_plans = [plan for plan in plans if plan["qty"] > 0.0]
        if requested_plans:
            existing = self.env["purchase.request.line"].sudo().search([
                ("sn_kingdee_generated_order_line_id", "in",
                 [plan["line"].id for plan in requested_plans]),
                ("cancelled", "=", False),
                ("request_id.state", "!=", "rejected"),
            ])
            for plan in requested_plans:
                line = plan["line"]
                po_uom = line.product_uom_id or line.product_id.uom_id
                precision = (po_uom.rounding if po_uom else 0.0) or 0.000001
                matches = existing.filtered(
                    lambda generated: (
                        generated.sn_kingdee_generated_order_line_id == line
                        and generated.product_id == line.product_id
                        and (generated.product_uom_id
                             or generated.product_id.uom_id) == po_uom
                        and abs((generated.approved_qty
                                 or generated.product_qty) - plan["qty"])
                        <= precision))
                if matches:
                    plan["generated_line"] = matches.sorted("id")[-1:]
            to_create = [plan for plan in requested_plans
                         if not plan["generated_line"]]
            if to_create:
                request_id, created_ids = self._kingdee_create_generated_requisition(
                    to_create)
                created_lines = self.env["purchase.request.line"].sudo().browse(
                    created_ids)
                for plan in to_create:
                    plan["generated_line"] = created_lines.filtered(
                        lambda generated: (
                            generated.sn_kingdee_generated_order_line_id
                            == plan["line"]))[:1]
                    if not plan["generated_line"]:
                        raise UserError(_(
                            "The supplementary purchase request of %s has no "
                            "line for %s.",
                        ) % (self.display_name,
                             plan["line"].display_name))
        generated_requests = self.env["purchase.request"]
        for plan in plans:
            if plan["generated_line"]:
                generated_requests |= plan["generated_line"].request_id
        for request in generated_requests:
            self._kingdee_adopt_generated_requisition(client, request)
            if (request.kingdee_sync_state != "audited"
                    or not (request.kingdee_number or "").strip()
                    or request.kingdee_sync_state == "modified"):
                if request.state not in ("approved", "in_progress"):
                    raise UserError(_(
                        "Purchase request %s is not approved: its purchase order "
                        "can only be converted after the requisition is approved.",
                    ) % request.display_name)
                try:
                    self._kingdee_push_generated_requisition(request)
                except UserError as error:
                    raise UserError(_(
                        "Purchase request %(request)s could not be synchronized "
                        "to Kingdee: %(error)s",
                    ) % {"request": request.display_name, "error": error}) from error
        allocation_model = self.env["purchase.request.allocation"].sudo()
        for plan in plans:
            line = plan["line"]
            generated_line = plan["generated_line"]
            desired_lines = plan["keep_request_lines"]
            stale_allocations = plan["stale_allocations"]
            if generated_line:
                desired_lines |= generated_line
                po_uom = line.product_uom_id or line.product_id.uom_id
                generated_uom = (
                    generated_line.product_uom_id
                    or generated_line.product_id.uom_id)
                generated_qty = (
                    po_uom._compute_quantity(plan["qty"], generated_uom)
                    if po_uom and generated_uom and po_uom != generated_uom
                    else plan["qty"])
                if stale_allocations:
                    primary = (
                        stale_allocations.filtered(
                            lambda allocation: allocation.stock_move_id)[:1]
                        or stale_allocations[:1])
                    primary.with_context(sn_kingdee_syncing=True).write({
                        "purchase_request_line_id": generated_line.id,
                        "requested_product_uom_qty": generated_qty,
                    })
                    remaining_stale = stale_allocations - primary
                    if remaining_stale:
                        remaining_stale.unlink()
                else:
                    allocation_model.create({
                        "purchase_request_line_id": generated_line.id,
                        "purchase_line_id": line.id,
                        "requested_product_uom_qty": generated_qty,
                    })
            elif stale_allocations:
                stale_allocations.unlink()
            if line.purchase_request_lines.ids != desired_lines.ids:
                line.sudo().with_context(
                    sn_kingdee_syncing=True, tracking_disable=True,
                ).write({
                    "purchase_request_lines": [Command.set(desired_lines.ids)],
                })
        return True

    def _kingdee_ensure_requisitions(self, client):
        """Synchronize every purchase request behind this order to Kingdee.

        The order is converted from the requisitions, so they must exist there,
        be audited and carry the entry internal ids the conversion names.
        Unusable or missing request quantities were supplemented by
        ``_kingdee_prepare_generated_requisitions()`` just before.
        """
        self.ensure_one()
        self._kingdee_prepare_generated_requisitions(client)
        specs = self._kingdee_order_specs(require_entries=False)
        if not specs:
            raise UserError(_(
                "%s has no purchase request line to convert in Kingdee.",
            ) % self.display_name)
        missing_request_lines = [
            spec["line"].display_name for spec in specs
            if not spec["request_line"]]
        if missing_request_lines:
            raise UserError(_(
                "%(document)s lines have no purchase request to convert in "
                "Kingdee: %(lines)s.",
            ) % {"document": self.display_name,
                 "lines": ", ".join(missing_request_lines)})
        request_ids = list(dict.fromkeys(
            spec["request_line"].request_id.id for spec in specs))
        requests = self.env["purchase.request"].browse(request_ids)
        refreshed = set()
        for request in requests:
            number = (request.kingdee_number or "").strip()
            needs_sync = (
                request.kingdee_sync_state != "audited"
                or not number
                or request.kingdee_sync_state == "modified")
            if request.kingdee_skip_push:
                if (request.kingdee_sync_state != "audited"
                        or not ((request.kingdee_master_id or "").strip()
                                or number)):
                    raise UserError(_(
                        "Purchase request %(request)s is excluded from Kingdee "
                        "synchronization: reconcile its existing Kingdee requisition "
                        "before pushing a purchase order from it.",
                    ) % {"request": request.display_name})
            elif needs_sync:
                if number and request._kingdee_requisition_has_downstream(
                        client, number):
                    # The account refuses UnAudit once a downstream document
                    # exists (the split orders push several purchase orders from
                    # one requisition). Keep the audited Kingdee copy and convert
                    # the remaining entries from it.
                    _logger.info(
                        "Kingdee requisition %s of %s already has downstream "
                        "documents: keeping the account copy as is.",
                        number, self.display_name)
                    request._kingdee_read_requisition_entries(client)
                    refreshed.add(request.id)
                    request.with_context(sn_kingdee_syncing=True).write({
                        "kingdee_sync_state": "audited",
                        "kingdee_sync_message": _(
                            "Kept audited in Kingdee: downstream documents "
                            "already exist, so it cannot be un-audited."),
                        "kingdee_push_attempts": 0,
                        "kingdee_next_retry_at": False,
                    })
                else:
                    if request.state not in ("approved", "in_progress"):
                        raise UserError(_(
                            "Purchase request %s is not approved: its purchase order "
                            "can only be converted after the requisition is approved.",
                        ) % request.display_name)
                    try:
                        request._kingdee_push_one()
                    except UserError as error:
                        raise UserError(_(
                            "Purchase request %(request)s could not be synchronized "
                            "to Kingdee: %(error)s",
                        ) % {"request": request.display_name, "error": error}) from error
            if ((request.kingdee_master_id or "").strip()
                    or (request.kingdee_number or "").strip()):
                # A re-saved requisition renumbers its entries: always read the
                # live ids instead of trusting the ones kept from an earlier
                # attempt that may have rolled back.
                if request.id not in refreshed:
                    request._kingdee_read_requisition_entries(client)
                request.line_ids.invalidate_recordset(["kingdee_entry_id"])
            request_lines = [
                spec["request_line"] for spec in specs
                if spec["request_line"].request_id == request]
            missing = [
                line.display_name for line in request_lines
                if not line.kingdee_entry_id]
            if missing:
                raise UserError(_(
                    "Purchase request %(request)s has lines without a Kingdee "
                    "entry id: %(lines)s. Refresh the purchase request first.",
                ) % {"request": request.display_name,
                     "lines": ", ".join(missing)})

    def _kingdee_find_converted_order(self, client, specs):
        """A purchase order the account already converted from these requests.

        A push that created the target order but lost the write-back (an Odoo
        error after the conversion, a rolled-back transaction) leaves the account
        holding the converted order without its link in Odoo. Converting again
        would create a second purchase order, so look for the order linked to
        exactly the requisition entries this order buys before calling Push.
        """
        self.ensure_one()
        requests = self.env["purchase.request"].browse(list(dict.fromkeys(
            spec["request_line"].request_id.id for spec in specs)))
        numbers = [
            (request.kingdee_number or "").strip() for request in requests
            if (request.kingdee_number or "").strip()]
        needed = {
            str(spec["request_line"].kingdee_entry_id)
            for spec in specs
            if getattr(spec["request_line"], "kingdee_entry_id", 0)}
        if not numbers or not needed:
            return {}
        candidates = []
        for number in dict.fromkeys(numbers):
            escaped = number.replace("'", "''")
            rows = client.iter_bill_query(
                "PUR_PurchaseOrder",
                "FBillNo,FSrcBillNo,FCancelStatus,FCloseStatus,FDocumentStatus",
                filter_string="FSrcBillNo = '%s'" % escaped,
                page_size=500)
            for row in rows:
                bill_no = str(row.get("FBillNo") or "").strip()
                if not bill_no:
                    continue
                if str(row.get("FCancelStatus") or "A").strip() == "B":
                    continue
                if str(row.get("FCloseStatus") or "A").strip() == "B":
                    continue
                if bill_no not in candidates:
                    candidates.append(bill_no)
        best = None
        for bill_no in candidates:
            data = client.get_response_data(client.view(
                "PUR_PurchaseOrder", number=bill_no, res_record=self))
            master_id = str(data.get("Id") or "").strip()
            if not data or not master_id:
                continue
            if str(data.get("CancelStatus") or data.get("FCancelStatus")
                   or "").strip() == "B":
                continue
            sources = self._kingdee_target_order_sources(data)
            if not needed.issubset(sources):
                continue
            taken = self.search_count([
                ("id", "!=", self.id),
                ("kingdee_master_id", "=", master_id),
            ])
            if taken:
                continue
            extra = len(sources - needed)
            if best is None or extra < best[0]:
                best = (extra, data, bill_no, master_id)
        if best:
            _extra, data, bill_no, master_id = best
            return {"data": data, "number": bill_no, "master_id": master_id}
        return {}

    @staticmethod
    def _kingdee_target_order_sources(data):
        """Requisition entry ids the target order was converted from."""
        sources = set()
        for entry in (data or {}).get("POOrderEntry") or []:
            if not isinstance(entry, dict):
                continue
            for link in entry.get("FPOOrderEntry_Link") or []:
                if not isinstance(link, dict):
                    continue
                source_id = link.get("SId")
                if source_id in (None, "", 0):
                    continue
                sources.add(str(source_id))
        return sources

    def _kingdee_target_order_data(self, client, number=None, record_id=None):
        return client.get_response_data(client.view(
            "PUR_PurchaseOrder",
            number=number or None,
            record_id=str(record_id or "") or None,
            res_record=self))

    def _kingdee_prepare_document_number(self, kingdee_number):
        """Release a number from a cancelled local copy before adopting it.

        The conversion numbers the order in the account, and that number may
        still sit on an Odoo-only order cancelled before it reached the account.
        Such an order holds no account identity and no downstream document, so
        it releases the exact number to the audited order.
        """
        self.ensure_one()
        number = (kingdee_number or "").strip()
        if not number or (self.name or "").strip() == number:
            return True
        blockers = self.search([
            ("id", "!=", self.id),
            ("name", "=", number),
            ("company_id", "=", self.company_id.id),
        ])
        if not blockers:
            return True
        unreleased = blockers.filtered(
            lambda order: order.state != "cancel"
            or (order.kingdee_master_id or "").strip()
            or (order.kingdee_number or "").strip()
            or order.kingdee_push_down)
        if unreleased:
            raise UserError(_(
                "Kingdee assigned the purchase order number %(number)s to "
                "%(document)s, but another purchase order of this company "
                "already uses it: %(orders)s. Release the number before pushing "
                "again.",
            ) % {
                "number": number,
                "document": self.display_name,
                "orders": ", ".join(unreleased.mapped("display_name")),
            })
        for order in blockers:
            order.with_context(
                sn_purchase_release_number=True,
                sn_kingdee_skip_numbering=True,
            ).write({"name": "%s-C%s" % (number, order.id)})
        return True

    def _kingdee_push_down_requisitions(self, client):
        """Convert the linked requisitions into this purchase order."""
        self.ensure_one()
        specs = self._kingdee_order_specs(require_entries=False)
        requests = self.env["purchase.request"].browse(list(dict.fromkeys(
            spec["request_line"].request_id.id for spec in specs)))
        missing = requests.filtered(
            lambda request: not (request.kingdee_master_id or "").strip())
        if missing:
            raise UserError(_(
                "Purchase request(s) %s have no Kingdee internal id yet.",
            ) % ", ".join(missing.mapped("display_name")))
        entry_ids = []
        for spec in specs:
            entry_id = getattr(spec["request_line"], "kingdee_entry_id", 0) or 0
            if not entry_id:
                raise UserError(_(
                    "Purchase request line %s has no Kingdee entry id.",
                ) % spec["request_line"].display_name)
            if str(entry_id) not in [str(item) for item in entry_ids]:
                entry_ids.append(entry_id)
        purchase_date = self._kd_purchase_date(
            self.date_approve or self.date_order or fields.Datetime.now())
        today = self._kd_purchase_date(fields.Datetime.now())
        supplier_number = self._kd_partner_number(self.partner_id, "supplier")
        for request in requests:
            delivery_dates = {}
            for spec in specs:
                request_line = spec["request_line"]
                if request_line.request_id != request:
                    continue
                line = spec["line"]
                planned = self._kd_purchase_date(
                    line.date_planned or self.date_approve or self.date_order)
                delivery_dates[request_line.id] = max(
                    value for value in (planned, purchase_date, today) if value)
            if delivery_dates:
                request._kingdee_align_for_conversion(
                    client, supplier_number, delivery_dates, floor_date=today)
        existing = self._kingdee_find_converted_order(client, specs)
        if existing:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_master_id": existing["master_id"],
                "kingdee_number": self._kingdee_number() or False,
                "kingdee_push_down": True,
            })
            return existing["data"]
        data = {
            "Ids": ",".join(
                str(request.kingdee_master_id) for request in requests),
            "Numbers": [],
            "EntryIds": ",".join(str(entry_id) for entry_id in entry_ids),
            "RuleId": PURCHASE_REQUISITION_CONVERSION_RULE,
            "TargetBillTypeId": "",
            "TargetOrgId": 0,
            "TargetFormId": "",
            "IsEnableDefaultRule": "false",
            # When a validation fails (for one, a source requisition entry
            # whose arrival date precedes the conversion date), keep the
            # generated target as a draft so the following Save on its FID can
            # write the Odoo dates and audit it. No second requisition is made.
            "IsDraftWhenSaveFail": "true",
            "CustomParams": {},
        }
        answer = client._call(
            "Push",
            lambda: client._get_sdk().Push(REQUISITION_FORM_ID, data),
            form_id=REQUISITION_FORM_ID, res_record=self,
            request_payload=data, durable_success=True)
        result = client.get_result(answer)
        status = result.get("ResponseStatus")
        if not isinstance(status, dict):
            status = {}
        entities = status.get("SuccessEntitys") or []
        if not status.get("IsSuccess") or not entities:
            raise UserError(_(
                "Kingdee refused the conversion of the purchase requests of "
                "%(document)s into a purchase order: %(message)s",
            ) % {
                "document": self.display_name,
                "message": status.get("Message") or status.get("Errors")
                or _("no status"),
            })
        targets = []
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            entity_id = str(entity.get("Id") or "").strip()
            entity_number = str(entity.get("Number") or "").strip()
            if entity_id:
                # A draft saved after a failed validation carries no number yet.
                targets.append((entity_id, entity_number))
        if not targets:
            raise UserError(_(
                "Kingdee converted %s without returning the purchase order "
                "numbers and internal ids.",
            ) % self.display_name)
        required = {
            str(spec["source_entry_id"]) for spec in specs
            if spec.get("source_entry_id")}
        chosen = None
        others = []
        for entity_id, entity_number in targets:
            data = self._kingdee_target_order_data(
                client, number=entity_number or None, record_id=entity_id)
            if (not data.get("Id")
                    or str(data.get("CancelStatus") or data.get("FCancelStatus")
                           or "").strip() == "B"):
                others.append((entity_id, entity_number))
                continue
            sources = self._kingdee_target_order_sources(data)
            if not required or not required.issubset(sources):
                others.append((entity_id, entity_number))
                continue
            extra = len(sources - required)
            if chosen is None or extra < chosen["extra"]:
                if chosen:
                    others.append((chosen["id"], chosen["number"]))
                chosen = {
                    "id": entity_id, "number": entity_number,
                    "data": data, "extra": extra,
                }
            else:
                others.append((entity_id, entity_number))
        if not chosen:
            raise UserError(_(
                "Kingdee converted the purchase requests of %(document)s into "
                "%(count)s purchase orders, none carrying the request entries "
                "of this order.",
            ) % {"document": self.display_name, "count": len(targets)})
        for entity_id, entity_number in others:
            try:
                client.bill_action(
                    "Delete", "PUR_PurchaseOrder", ids=entity_id,
                    res_record=self)
            except Exception as error:  # noqa: BLE001 - keep the chosen order
                _logger.warning(
                    "Kingdee could not remove the extra converted order %s of "
                    "%s: %s", entity_number or entity_id, self.display_name, error)
        target_id = chosen["id"]
        number = chosen["number"]
        if not number:
            # The conversion stopped at a draft because a field validation
            # failed (e.g. delivery date before purchase date). Number the order
            # from the numbering rule and let the Save on its FID finish it.
            allocated = self._kingdee_ensure_rule_number(self._kingdee_bill_map())
            number = allocated or self._kingdee_number()
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_master_id": target_id,
            "kingdee_number": self._kingdee_number() or number or False,
            "kingdee_push_down": True,
        })
        return chosen["data"]

    def _kingdee_align_target_order_number(self, client, map_row, data, target_id):
        """Make the converted order carry this order's Odoo number as FBillNo.

        The conversion numbers the target order itself. The account accepts a
        Save of the target carrying the Odoo number once the target is editable
        (un-audited / un-closed); when the Kingdee number already equals the
        Odoo number nothing is sent. The number written by Odoo is kept on the
        target, so both systems show the same document number.
        """
        self.ensure_one()
        number = (self._kingdee_number() or "").strip()
        if not number:
            return data
        master_id = str(
            target_id or (data or {}).get("Id") or self.kingdee_master_id or ""
        ).strip()
        if not master_id:
            raise UserError(_(
                "%s has no Kingdee internal id to align its purchase order number.",
            ) % self.display_name)
        actual = str(
            (data or {}).get("FBillNo") or (data or {}).get("BillNo") or ""
        ).strip()
        if not actual and master_id.isdigit():
            data = self._kingdee_target_order_data(client, record_id=master_id)
            actual = str(
                (data or {}).get("FBillNo") or (data or {}).get("BillNo") or ""
            ).strip()
        if actual == number:
            return data
        try:
            self._kingdee_prepare_existing_document(client, map_row, actual or number)
        except UserError as error:
            raise UserError(_(
                "Kingdee purchase order %(actual)s of %(document)s cannot be "
                "renumbered to %(number)s: %(error)s",
            ) % {
                "actual": actual or master_id,
                "document": self.display_name,
                "number": number,
                "error": error,
            }) from error
        try:
            client.save(
                map_row.form_id,
                {"FID": int(master_id), "FBillNo": number},
                res_record=self, IsDeleteEntry="False",
                NeedUpDateFields=["FBillNo"],
            )
        except UserError as error:
            raise UserError(_(
                "Kingdee refused changing the purchase order number of "
                "%(document)s from %(actual)s to %(number)s: %(error)s. Allow "
                "the Kingdee bill type %(bill_type)s to change the document "
                "number manually before pushing the order again.",
            ) % {
                "document": self.display_name,
                "actual": actual or master_id,
                "number": number,
                "error": error,
                "bill_type": map_row.bill_type_number or "",
            }) from error
        readback = self._kingdee_target_order_data(client, record_id=master_id)
        stored = str(
            (readback or {}).get("FBillNo") or (readback or {}).get("BillNo") or ""
        ).strip()
        if not (readback or {}).get("Id") or stored != number:
            raise UserError(_(
                "Kingdee did not keep purchase order number %(number)s for "
                "%(document)s: the order %(actual)s still carries %(stored)s.",
            ) % {
                "number": number,
                "document": self.display_name,
                "actual": actual or master_id,
                "stored": stored or _("another number"),
            })
        return readback

    def _kingdee_read_target_order(self, client, record_id=None):
        """Read the Kingdee purchase order this order is converted into.

        Returns an empty mapping when the account no longer holds the target or
        voided it, so the caller can convert again instead of staying pointed
        at a dead copy.
        """
        self.ensure_one()
        target_id = str(record_id or self.kingdee_master_id or "").strip()
        data = client.get_response_data(client.view(
            "PUR_PurchaseOrder",
            number=None if target_id else (self.kingdee_number or None),
            record_id=target_id or None,
            res_record=self))
        if (not isinstance(data, dict) or not data.get("Id")
                or str(data.get("CancelStatus") or data.get("FCancelStatus")
                       or "").strip() == "B"):
            return {}
        return data

    def _kingdee_prepare_target_mapping(self, client, data):
        """Match the Kingdee target entries to the purchase request entries.

        The conversion creates one target entry per converted source entry and
        links it with ``FPOOrderEntry_Link.SId``. The mapping is kept on the
        order line (``kingdee_entries``) so the Save payload names each target
        entry by its ``FEntryID``; entries the order does not buy are left out
        and removed by ``IsDeleteEntry``.
        """
        self.ensure_one()
        requests = self.env["purchase.request"].browse(list(dict.fromkeys(
            spec["request_line"].request_id.id
            for spec in self._kingdee_order_specs(require_entries=False))))
        for request in requests:
            if ((request.kingdee_master_id or "").strip()
                    or (request.kingdee_number or "").strip()):
                # The requisition may have been re-saved (new entry ids) after
                # the local lines were last read: map against the live ids.
                request._kingdee_read_requisition_entries(client)
                request.line_ids.invalidate_recordset(["kingdee_entry_id"])
        specs = self._kingdee_order_specs(require_entries=False)
        entries = self._kingdee_readback_entries(data)
        by_source = {}
        for entry in entries:
            entry_id = entry.get("Id")
            if not entry_id:
                continue
            links = entry.get("FPOOrderEntry_Link") or []
            if not isinstance(links, list):
                continue
            for link in links:
                if not isinstance(link, dict):
                    continue
                source_id = link.get("SId")
                if source_id in (None, "", 0):
                    continue
                key = str(source_id)
                if key in by_source and by_source[key].get("Id") != entry_id:
                    raise UserError(_(
                        "%(document)s: Kingdee returned several purchase order "
                        "entries linked to requisition entry %(entry)s.",
                    ) % {"document": self.display_name, "entry": key})
                by_source[key] = entry
        line_maps = {}
        for spec in specs:
            request_line = spec["request_line"]
            source_entry_id = (
                getattr(request_line, "kingdee_entry_id", 0) or 0)
            if not source_entry_id:
                raise UserError(_(
                    "Purchase request line %s has no Kingdee entry id: refresh "
                    "the purchase request first.",
                ) % request_line.display_name)
            entry = by_source.get(str(source_entry_id))
            if not entry or not entry.get("Id"):
                raise UserError(_(
                    "%(document)s cannot be pushed to Kingdee: the purchase "
                    "requisition entry of %(request)s was not converted into a "
                    "purchase order entry.",
                ) % {"document": self.display_name,
                     "request": request_line.display_name})
            available = float(entry.get("Qty") or entry.get("FQty") or 0.0)
            if spec["qty"] > available + 0.000001:
                raise UserError(_(
                    "%(document)s cannot be pushed to Kingdee: the purchase "
                    "requisition has less open quantity than the purchase order "
                    "asks (%(request)s: %(requested)s > %(available)s).",
                ) % {"document": self.display_name,
                     "request": request_line.display_name,
                     "requested": spec["qty"],
                     "available": available})
            line_maps.setdefault(spec["line"].id, []).append({
                "entry_id": int(entry.get("Id")),
                "request_line_id": request_line.id,
                "source_entry_id": int(source_entry_id),
            })
        for line in self.order_line:
            if line.display_type:
                continue
            mapping = line_maps.get(line.id, [])
            if (line.kingdee_entries or []) != mapping:
                line.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_entries": mapping,
                })

    def _kingdee_bill_required_settings(self):
        self.ensure_one()
        checks = super()._kingdee_bill_required_settings()
        if self._kingdee_is_subcontract_order():
            checks = list(checks) + [
                (_("supplier"), self._kd_partner_number(
                    self.partner_id, "supplier")),
            ]
        return checks

    def _kingdee_check_subcontract_order(self):
        """The order must be one product matching one subcontracting MO."""
        self.ensure_one()
        if self.state not in ("purchase", "done"):
            raise UserError(_(
                "Confirm purchase order %s before pushing its standard subcontract "
                "order to Kingdee.", self.display_name))
        productions = self._kingdee_subcontract_productions()
        if len(productions) != 1:
            raise UserError(_(
                "Purchase order %(order)s must have exactly one subcontracting "
                "manufacturing order to be pushed to Kingdee (found %(count)s). "
                "Split the order per product before pushing.",
            ) % {"order": self.display_name, "count": len(productions)})
        lines = self.order_line.filtered(
            lambda line: not line.display_type and line.product_id
            and line.product_qty > 0)
        if len(lines) != 1:
            raise UserError(_(
                "Purchase order %(order)s has %(count)s product lines: a standard "
                "subcontract order comes from one subcontracting manufacturing "
                "order. Split the order per product before pushing.",
            ) % {"order": self.display_name, "count": len(lines)})
        line = lines[0]
        production = productions[0]
        if line.product_id != production.product_id:
            raise UserError(_(
                "Purchase order %(order)s buys %(product)s but the linked "
                "subcontracting manufacturing order %(mo)s makes %(mo_product)s.",
            ) % {
                "order": self.display_name,
                "product": line.product_id.display_name,
                "mo": production.display_name,
                "mo_product": production.product_id.display_name,
            })
        product_uom = line.product_uom_id or line.product_id.uom_id
        production_uom = production.product_uom_id or production.product_id.uom_id
        line_qty = product_uom._compute_quantity(line.product_qty, production_uom)
        if production_uom.compare(line_qty, production.product_qty) != 0:
            raise UserError(_(
                "Purchase order %(order)s quantity %(qty)s must match the linked "
                "subcontracting manufacturing order %(mo)s quantity %(mo_qty)s.",
            ) % {
                "order": self.display_name,
                "qty": line.product_qty,
                "mo": production.display_name,
                "mo_qty": production.product_qty,
            })
        return production

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if self._kingdee_is_subcontract_order():
            self._kingdee_check_subcontract_order()
            return super()._kingdee_bill_check_ready()
        if self._kingdee_uses_push_down():
            if (self.kingdee_master_id or "").strip():
                self._kingdee_order_specs()
            elif not self._kingdee_order_product_lines():
                raise UserError(_(
                    "%s has no purchase request quantity to push.",
                ) % self.display_name)
        return super()._kingdee_bill_check_ready()

    def _kingdee_ensure_subcontract_order(self, client, production):
        """Synchronize the linked subcontract MO so its outsourcing order exists."""
        self.ensure_one()
        production = production.sudo()
        if (production.kingdee_sync_state != "audited"
                or not (production.kingdee_master_id or "").strip()
                or not (production.kingdee_number or "").strip()):
            if production.state in ("draft", "cancel"):
                raise UserError(_(
                    "Subcontracting manufacturing order %s is not confirmed: "
                    "confirm the purchase order so Odoo creates its subcontracting "
                    "manufacturing order before pushing.",
                ) % production.display_name)
            try:
                production._kingdee_push_one()
            except UserError as error:
                raise UserError(_(
                    "Subcontracting manufacturing order %(mo)s could not be "
                    "synchronized to Kingdee as a subcontract order: %(error)s",
                ) % {"mo": production.display_name, "error": error}) from error
        if not (production.kingdee_mo_entry_id or "").strip():
            data = client.get_response_data(client.view(
                "SUB_SUBREQORDER",
                record_id=str(production.kingdee_master_id),
                res_record=production))
            entries = [
                entry for entry in data.get("TreeEntity") or []
                if isinstance(entry, dict) and str(entry.get("ProductType")) == "1"
            ]
            if len(entries) != 1 or not entries[0].get("Id"):
                raise UserError(_(
                    "Kingdee did not return a unique main entry for subcontract "
                    "order %s.", production.kingdee_number or production.display_name))
            production.with_context(sn_kingdee_syncing=True).write({
                "kingdee_mo_entry_id": str(entries[0]["Id"]),
            })
        return production

    def _kingdee_prepare_subcontract_order_mapping(self, data):
        """Store the converted purchase order entry id on the Odoo line."""
        self.ensure_one()
        entries = self._kingdee_readback_entries(data)
        lines = self.order_line.filtered(
            lambda line: not line.display_type and line.product_id
            and line.product_qty > 0)
        if len(entries) != len(lines) or not entries:
            raise UserError(_(
                "Kingdee returned %(read)s purchase order lines for %(document)s, "
                "expected %(expected)s.",
            ) % {
                "read": len(entries),
                "document": self.display_name,
                "expected": len(lines),
            })
        ordered = sorted(entries, key=lambda entry: (entry.get("Seq") or 0, entry.get("Id") or 0))
        for line, entry in zip(lines.sorted(lambda item: (item.sequence, item.id)), ordered):
            if not entry.get("Id"):
                raise UserError(_(
                    "The converted Kingdee purchase order line has no entry id "
                    "for %s.", self.display_name))
            mapping = [{
                "entry_id": int(entry["Id"]),
            }]
            if (line.kingdee_entries or []) != mapping:
                line.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_entries": mapping,
                })

    def _kingdee_subcontract_purchase_order(self, client, production):
        """Purchase order the account already generated from the subcontract one.

        The business flow of the account pushes the audited subcontract order to
        its standard subcontract purchase order by itself: the material entry then
        carries ``PurOrderNo`` and ``PurOrderId`` and the account refuses another
        Push because the purchase order field is not empty. The linked order is
        read from the entry instead.
        """
        data = client.get_response_data(client.view(
            "SUB_SUBREQORDER",
            record_id=str(production.kingdee_master_id),
            res_record=self))
        entries = [
            entry for entry in data.get("TreeEntity") or []
            if isinstance(entry, dict) and str(entry.get("ProductType")) == "1"
        ]
        entry_id = (production.kingdee_mo_entry_id or "").strip()
        if entry_id:
            entries = [
                entry for entry in entries
                if str(entry.get("Id") or "").strip() == entry_id
            ] or entries
        for entry in entries:
            order_id = str(entry.get("PurOrderId") or "").strip()
            order_no = (entry.get("PurOrderNo") or "").strip()
            if order_id and order_no:
                return order_id, order_no
        return "", ""

    def _kingdee_push_subcontract_order(self):
        """Convert the Kingdee subcontract order into this standard subcontract PO."""
        self.ensure_one()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled purchase order is not pushed to "
                "Kingdee.",) % self.display_name)
        production = self._kingdee_check_subcontract_order()
        client = self.env[CLIENT_MODEL].with_company(
            self.company_id or self.env.company)
        self._kingdee_ensure_subcontract_order(client, production)
        target_id = (self.kingdee_master_id or "").strip()
        target_number = (self.kingdee_number or "").strip()
        try:
            if not target_id:
                target_id, target_number = self._kingdee_subcontract_purchase_order(
                    client, production)
            if not target_id:
                order_entry_id = (production.kingdee_mo_entry_id or "").strip()
                try:
                    answer = client.push(
                        "SUB_SUBREQORDER",
                        (production.kingdee_master_id or "").strip(),
                        [order_entry_id],
                        SUBCONTRACT_PURCHASE_CONVERSION_RULE,
                        "PUR_PurchaseOrder",
                        self,
                    )
                except UserError:
                    target_id, target_number = self._kingdee_subcontract_purchase_order(
                        client, production)
                    if not target_id or not target_number:
                        raise
                else:
                    result = client.get_result(answer)
                    status = result.get("ResponseStatus")
                    if not isinstance(status, dict):
                        status = {}
                    entities = status.get("SuccessEntitys") or []
                    if not status.get("IsSuccess") or not entities:
                        raise UserError(_(
                            "Kingdee refused the conversion of the subcontract order "
                            "%(order)s into a purchase order: %(message)s",
                        ) % {
                            "order": production.kingdee_number or production.display_name,
                            "message": status.get("Message") or status.get("Errors")
                            or _("no status"),
                        })
                    if len(entities) != 1 or not isinstance(entities[0], dict):
                        raise UserError(_(
                            "Kingdee returned %(count)s purchase orders from the "
                            "conversion of subcontract order %(order)s: it must create "
                            "one.",
                        ) % {
                            "count": len(entities),
                            "order": production.kingdee_number or production.display_name,
                        })
                    entity = entities[0]
                    target_id = str(entity.get("Id") or "").strip()
                    target_number = str(entity.get("Number") or "").strip()
                    if not target_id or not target_number:
                        raise UserError(_(
                            "Kingdee converted subcontract order %s without returning "
                            "the purchase order number and internal id.",
                        ) % (production.kingdee_number or production.display_name))
            if ((self.kingdee_master_id or "").strip() != target_id
                    or (self.kingdee_number or "").strip() != target_number
                    or not self.kingdee_push_down):
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": target_id,
                    "kingdee_number": target_number,
                    "kingdee_push_down": True,
                })
            data = client.get_response_data(client.view(
                "PUR_PurchaseOrder", record_id=target_id, res_record=self))
            if not data.get("Id") or str(data.get("CancelStatus") or "") == "B":
                raise UserError(_(
                    "Kingdee does not hold the purchase order %s converted from "
                    "the subcontract order.", target_number))
            self._kingdee_prepare_subcontract_order_mapping(data)
            if not self.kingdee_push_down:
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_push_down": True,
                })
            return super()._kingdee_push_one()
        except Exception as err:
            if target_id and target_number:
                err.kingdee_notice_number = target_number
                err.kingdee_master_id = target_id
                err.kingdee_push_down = True
            raise

    def _kingdee_prepare_existing_document(self, client, map_row, number):
        """Un-close and un-audit the copy before saving an update.

        Kingdee refuses a Save on an audited or a closed purchase order. A copy
        that was closed is re-opened first; an audited one is un-audited so the
        Save lands the new prices, tax rates and amounts. The document is audited
        again by the push itself (``auto_audit``). A failed un-audit re-closes the
        copy it had re-opened, so the account is left as it was found.
        """
        self.ensure_one()
        if not self._kingdee_is_existing_document():
            return False
        state = client.bill_state(
            map_row.form_id, number,
            record_id=(self.kingdee_master_id or "").strip() or None)
        if not state:
            if (self.kingdee_master_id or "").strip():
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": False,
                })
            return False
        if state.get("cancelled"):
            raise UserError(_(
                "%(document)s is voided in Kingdee (%(number)s): reopen it in "
                "Kingdee or cancel it in Odoo before updating it.",
            ) % {"document": self.display_name, "number": number})
        # The account actions name the current Kingdee bill number: when the
        # Odoo number differs (a rename or the number aligned after a
        # conversion), the read-back by internal id carries the number the
        # account really holds.
        current_number = str(state.get("number") or number).strip()
        status = state.get("status") or ""
        closed = bool(state.get("closed"))
        if closed:
            client.bill_action(
                "BillUnClose", map_row.form_id, numbers=[current_number],
                res_record=self)
        try:
            if status in ("B", "C"):
                client.bill_action(
                    "UnAudit", map_row.form_id, numbers=[current_number],
                    res_record=self)
        except UserError:
            if closed:
                try:
                    client.bill_action(
                        "BillClose", map_row.form_id, numbers=[current_number],
                        res_record=self)
                except Exception:  # noqa: BLE001 - keep the original refusal
                    _logger.warning(
                        "Kingdee could not re-close %s after a failed un-audit",
                        current_number)
            raise
        return True

    def _kingdee_is_existing_document(self):
        """Whether the account already holds a copy of this order."""
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip()
        )

    def _kingdee_bill_parts(self, kind, map_row, account):
        header = {"FBillNo": self._kingdee_number()}
        # ``date_order`` is the RFQ deadline (Order Deadline) in Odoo 19, not the
        # purchase date: ``date_approve`` is the date the order was confirmed and
        # is the purchase date the account expects (P00270, P00280).
        purchase_date = self._kd_purchase_date(
            self.date_approve or self.date_order or fields.Datetime.now())
        self._kd_put(header, "FDate", purchase_date)
        self._kd_put(header, "FPurchaseOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FBillTypeID", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FBusinessType", (map_row.business_type or "").strip())
        # The buyer of the order, as the account staffs it: an employee (BD_Empinfo),
        # not a user, so an operator who has no Kingdee login can still be named. This
        # account does not write the field back yet (measured on P00283: the payload
        # carried CG0005 and the bill stayed empty), so the creator is the operator a
        # reader sees.
        self._kd_put(header, "FPurchaserId", self._kd_ref(
            self._kd_employee_number(getattr(self.user_id, "employee_id", False))))
        self._kd_put(header, "FSupplierId", self._kd_ref(
            self._kd_partner_number(self.partner_id, "supplier")))
        header["FPOOrderFinance"] = {
            "FSettleCurrId": self._kd_ref(self._kd_currency_number(self.currency_id)),
            "FPriceTimePoint": "1",
        }
        entries = []
        if self._kingdee_uses_requisition_pushdown():
            specs = self._kingdee_order_specs()
            groups = {}
            for spec in specs:
                groups.setdefault(spec["line"].id, []).append(spec)
            for line_specs in groups.values():
                line = line_specs[0]["line"]
                price, tax_price = self._kd_line_unit_prices(
                    line, line.product_qty)
                subtotal_left = line.price_subtotal
                total_left = line.price_total
                for index, spec in enumerate(line_specs):
                    if index == len(line_specs) - 1:
                        amount = round(subtotal_left, 2)
                        all_amount = round(total_left, 2)
                    else:
                        amount = round(price * spec["qty"], 2)
                        all_amount = round(tax_price * spec["qty"], 2)
                        subtotal_left -= amount
                        total_left -= all_amount
                    entry = self._kingdee_order_entry_values(
                        line, spec["qty"], spec["entry_id"],
                        amount, all_amount, purchase_date)
                    entries.append(entry)
        else:
            for line in self.order_line:
                if not line.product_qty:
                    continue
                entry_id = 0
                if self._kingdee_is_subcontract_order():
                    for mapping in (line.kingdee_entries or []):
                        if isinstance(mapping, dict) and mapping.get("entry_id"):
                            entry_id = int(mapping["entry_id"])
                            break
                entries.append(self._kingdee_order_entry_values(
                    line, line.product_qty, entry_id,
                    line.price_subtotal, line.price_total, purchase_date))
        self._kd_put(header, "FPOOrderEntry", entries)
        return header

    def _kingdee_order_entry_values(self, line, quantity, entry_id,
                                    amount, all_amount, purchase_date):
        """Values of one ``FPOOrderEntry`` row."""
        entry = {}
        if entry_id:
            entry["FEntryID"] = entry_id
        self._kd_put(entry, "FMaterialId",
                     self._kd_ref(self._kd_product_number(line.product_id)))
        entry["FQty"] = quantity
        uom_number = self._kd_uom_number(line.product_uom_id)
        self._kd_put(entry, "FUnitId", self._kd_ref(uom_number))
        self._kd_put(entry, "FPriceUnitId", self._kd_ref(uom_number))
        self._kd_put(entry, "FStockUnitID", self._kd_ref(uom_number))
        self._kd_put(entry, "FBaseUnitId", self._kd_ref(
            self._kd_uom_number(line.product_id.uom_id)))
        self._kd_put(entry, "FEntrySettleOrgId",
                     self._kd_ref(self._kd_org("create")))
        price, tax_price = self._kd_line_unit_prices(line, line.product_qty)
        entry["FPrice"] = price
        rate = self._kingdee_tax_rate(line)
        entry["FEntryTaxRate"] = rate
        entry["FTaxPrice"] = tax_price
        entry["FEntryAmount"] = amount
        entry["FAllAmount"] = all_amount
        self._kd_put(
            entry, "FDeliveryDate",
            self._kingdee_delivery_date(line, purchase_date))
        self._kd_put(entry, "FContractNo", (self.contract_number or "").strip())
        return entry

    def _kingdee_store_readback(self, data):
        """Verify and keep the link between the order and its requisitions.

        The entries the order holds must be the ones the conversion created for
        the selected requisition entries, still pointing at those requisition
        entries, with the material and quantity this order asked.
        """
        super()._kingdee_store_readback(data)
        self.ensure_one()
        if not self._kingdee_uses_requisition_pushdown():
            return
        specs = self._kingdee_order_specs()
        entries = self._kingdee_readback_entries(data)
        by_id = {str(entry.get("Id")): entry for entry in entries}
        problems = []
        if len(entries) != len(specs):
            problems.append(_("entries %(read)s != %(expected)s") % {
                "read": len(entries), "expected": len(specs)})
        for spec in specs:
            entry = by_id.get(str(spec["entry_id"]))
            request_line = spec["request_line"]
            if not entry:
                problems.append(_("entry %(entry)s of %(request)s missing") % {
                    "entry": spec["entry_id"],
                    "request": request_line.display_name})
                continue
            links = entry.get("FPOOrderEntry_Link") or []
            source_ids = set()
            if isinstance(links, list):
                for link in links:
                    if (isinstance(link, dict)
                            and link.get("SId") not in (None, "", 0)):
                        source_ids.add(str(link.get("SId")))
            if str(spec["source_entry_id"]) not in source_ids:
                problems.append(_(
                    "entry %(entry)s is not linked to requisition entry %(source)s"
                ) % {"entry": spec["entry_id"],
                     "source": spec["source_entry_id"]})
            material = entry.get("MaterialId")
            number = ""
            if isinstance(material, dict):
                number = (material.get("Number") or "").strip()
            expected = self._kd_product_number(spec["line"].product_id)
            if number and expected and number != expected:
                problems.append(_("material %(read)s != %(expected)s") % {
                    "read": number, "expected": expected})
            actual = float(entry.get("Qty") or entry.get("FQty") or 0.0)
            if abs(actual - spec["qty"]) > 0.000001:
                problems.append(_("quantity %(read)s != %(expected)s") % {
                    "read": actual, "expected": spec["qty"]})
        if problems:
            raise UserError(_(
                "%(document)s: the Kingdee purchase order %(number)s does not "
                "match the purchase requests (%(details)s).",
            ) % {"document": self.display_name,
                 "number": self.kingdee_number or "",
                 "details": "; ".join(problems)})

    def _kingdee_push_one(self):
        """Convert the linked requisitions, then save, audit and verify the order."""
        self.ensure_one()
        if self._kingdee_is_subcontract_order():
            return self._kingdee_push_subcontract_order()
        if self._kingdee_is_cancelled():
            raise UserError(_(
                "%s is cancelled: a cancelled purchase order is not pushed to "
                "Kingdee.",
            ) % self.display_name)
        push_down = self._kingdee_uses_push_down()
        target_id = (self.kingdee_master_id or "").strip()
        target_number = (self.kingdee_number or self.name or "").strip()
        try:
            if not push_down:
                return super()._kingdee_push_one()
            map_row = self._kingdee_bill_map()
            # The order number is the Odoo rule number from creation; a legacy
            # order still carrying the Odoo sequence is renumbered before the
            # account gets a copy, never after the push.
            self._kingdee_ensure_rule_number(map_row)
            client = self.env[CLIENT_MODEL].with_company(
                self.company_id or self.env.company)
            data = {}
            if target_id:
                data = self._kingdee_read_target_order(
                    client, record_id=target_id)
                if not data:
                    _logger.info(
                        "Kingdee purchase order %s of %s is gone or voided: "
                        "converting the requisitions again.",
                        target_number or target_id, self.display_name)
                    self._kingdee_clear_target_order()
                    target_id = ""
                    target_number = ""
            self._kingdee_ensure_requisitions(client)
            if not target_id:
                data = self._kingdee_push_down_requisitions(client)
                target_id = (self.kingdee_master_id or "").strip()
            target_number = (
                self.kingdee_number or self.name or target_number or "").strip()
            data = self._kingdee_align_target_order_number(
                client, map_row, data, target_id)
            self._kingdee_prepare_target_mapping(client, data)
            if not self.kingdee_push_down:
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_push_down": True,
                })
            return super()._kingdee_push_one()
        except Exception as err:
            if push_down and target_id and target_number:
                err.kingdee_notice_number = target_number
                err.kingdee_master_id = target_id
                err.kingdee_push_down = True
            raise

    # ------------------------------------------------------------------
    # Business events
    # ------------------------------------------------------------------
    def button_confirm(self):
        """Push the order to Kingdee once it is confirmed.

        With a two or three step validation the confirmation only moves the order
        to "to approve", so this hook stays silent there and the approval below
        does the push.
        """
        result = super().button_confirm()
        self.filtered(lambda order: order.state == "purchase")._kingdee_auto_push()
        return result

    def button_approve(self, force=False):
        """Push the order once the approval makes it a purchase order.

        A company with at least two validation steps confirms the order into
        ``to approve`` and only the approval turns it into a purchase order: the
        document of P00327 sat outside the account for forty minutes because the
        push hung on the confirmation alone (see docs/kingdee-接入SOP.md).
        """
        result = super().button_approve(force=force)
        self.filtered(lambda order: order.state == "purchase")._kingdee_auto_push()
        return result

    def button_cancel(self):
        """Settle the copy of the order in Kingdee when it is cancelled.

        A cancelled order must not survive audited in the account: the purchase
        staff would keep receiving against it and the finance team would book the
        bill. The call runs inside the transaction of the cancellation, so an
        account that refuses (a receipt or a bill already exists) rolls the
        cancellation back instead of leaving the two systems apart.
        """
        result = super().button_cancel()
        self._kingdee_auto_cancel()
        return result

    def button_draft(self):
        """Reopen the copy of the order in Kingdee when the order goes back to draft."""
        result = super().button_draft()
        self.filtered(
            lambda order: order.kingdee_sync_state == "cancelled"
        )._kingdee_auto_reopen()
        return result

    def _kingdee_is_cancelled(self):
        """A cancelled order is never pushed (its copy is voided instead)."""
        return self.state == "cancel"


class PurchaseOrderLine(models.Model):
    """A purchase order line: its price, tax or date changes the order payload."""

    _inherit = "purchase.order.line"

    # Fields the purchase order payload reads from a line (the two display price
    # fields belong to sn_wsd_purchase: editing them rewrites price_unit).
    _kingdee_change_watched_fields = (
        "product_id", "product_qty", "product_uom_id", "price_unit", "tax_ids",
        "discount", "date_planned", "price_unit_tax_included",
        "price_unit_tax_excluded",
    )

    kingdee_entries = fields.Json(
        string="Kingdee Entries", copy=False, readonly=True,
        help="Kingdee purchase order entries this line is converted into: one "
             "per purchase request line it buys, with the internal id of the "
             "requisition entry it comes from.",
    )

    def _kingdee_mark_orders_modified(self):
        orders = self.mapped("order_id").filtered(
            lambda order: order.state in ("purchase", "done"))
        if orders:
            orders._kingdee_mark_modified()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            changed = lines.filtered(
                lambda line: not line.display_type
                and (line.product_id or line.product_qty))
            changed._kingdee_mark_orders_modified()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and any(field in vals for field in self._kingdee_change_watched_fields)):
            self._kingdee_mark_orders_modified()
        return result

    def unlink(self):
        orders = self.mapped("order_id").filtered(
            lambda order: order.state in ("purchase", "done"))
        result = super().unlink()
        if orders and not self.env.context.get("sn_kingdee_syncing"):
            orders._kingdee_mark_modified()
        return result


class PurchaseRequestLineMakePurchaseOrder(models.TransientModel):
    """Create the order with its Kingdee rule number.

    The conversion later adopts the Odoo number as the target ``FBillNo``, so
    the numbering rule allocation is not skipped here. The allocation only
    happens for a company with an active Kingdee account, like every other
    pushed document.
    """

    _inherit = "purchase.request.line.make.purchase.order"

    def make_purchase_order(self):
        return super().make_purchase_order()
