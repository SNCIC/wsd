# -*- coding: utf-8 -*-
"""Piece rates read from the operation lines of the account's process routes.

The account keeps the 工序单价 on the operation line of a process route
(``ENG_Route.FSubEntity.F_GYGX_Price``): a price belongs to "this operation, for
the material this route is built for". The MES keys a piece rate the same way,
on ``(product, operation)``, so a priced line becomes a piece rate for every
drawing the route is bound to.

**The route period is the price period.** A route carries the 生效日期 of the
version it belongs to (``FEFFECTDATE``, required) and its 失效日期
(``FExpireDate``, required, ``9999-12-31`` for an open end). A material therefore
has several routes over time, each with its own prices. They are read as
versions of the piece rate: ``date_start``/``date_end`` on
``sn.wsd.piece.rate``, so a settlement keeps resolving the version in force on
its business date.

**Only live routes are read.** A route that is not audited (``FDocumentStatus``
其它 than ``C``) or that is forbidden (``FForbidStatus = B``) does not price
production in the account either, so it is skipped instead of being imported.

**The route is the bridge, not the material.** A route of the account names one
material, but a MES route is bound to many drawings (a drawing is bound to the
route it runs), so the price of a line is written for each drawing of the route.
That is also why this import is separate from the route import: the routes and
their bindings are already loaded, only the prices were missing.

**Operations are matched on the step code.** The operation nodes of a MES route
carry the account operation code (``PRC000015``, ``ZY0001``) in ``step_code``;
a line is matched on it instead of on a name, which the two sides spell
differently ("G程序烧录…" against "程序烧录…").

A line at zero is skipped: zero is the absence of a price in the account, not a
price of zero, and writing it would erase a rate a human maintained.
"""

import json
import logging
from datetime import date

from odoo import _, api, fields, models

from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)

ROUTE_FORM_ID = "ENG_Route"

# The header only needs the number and the period of the route version.
KINGDEE_PRICE_HEADER_FIELDS = (
    "FNumber",
    "FEFFECTDATE",
    "FExpireDate",
)

# One row per priced operation line. ``FProcessId.FNumber`` is the operation code
# the route flow node carries in ``step_code``.
KINGDEE_PRICE_ENTRY_FIELDS = (
    "FNumber",
    "FProcessId.FNumber",
    "FProcessId.FName",
    "FOperNumber",
    "F_GYGX_Price",
)

PRICE_FILTER = "F_GYGX_Price > 0"

# Audited and not forbidden: the routes the account itself prices production on.
LIVE_ROUTE_FILTER = "FDocumentStatus = 'C' AND FForbidStatus = 'A'"

OPEN_END_YEAR = 9999


class SnWsdPieceRate(models.Model):
    """A version of an operation's unit price, read from a process route."""

    _inherit = "sn.wsd.piece.rate"

    kingdee_route_number = fields.Char(
        string="Kingdee Route", index=True, copy=False, readonly=True,
        help="Number of the account route version the price was read from. "
             "Every route version is a price version.",
    )

    # ------------------------------------------------------------------
    # The price travels with the route
    # ------------------------------------------------------------------
    def _kingdee_mark_route_dirty(self):
        """Mark the routes of these products as pending, so the price is sent.

        The account holds the price on the route line, so a rate changed here only
        reaches it through the route it belongs to. A price read from the account
        (the import) must not mark anything: it comes from there.
        """
        if self.env.context.get("sn_kingdee_syncing"):
            return
        bindings = self.env["sn.wsd.process.route.drawing"].sudo().search([
            ("product_id", "in", self.product_id.ids),
        ])
        routes = bindings.mapped("route_id")
        if routes:
            routes.sudo().with_context(sn_kingdee_syncing=True).write({
                "kingdee_dirty": True,
            })

    @api.model_create_multi
    def create(self, vals_list):
        rates = super().create(vals_list)
        rates._kingdee_mark_route_dirty()
        return rates

    def write(self, vals):
        result = super().write(vals)
        if {"price", "product_id", "operation_id"} & set(vals):
            self._kingdee_mark_route_dirty()
        return result

    # ------------------------------------------------------------------
    # Console entry point
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_piece_rates(self, filter_string="", limit=0, dry_run=False,
                                    **kwargs):
        """Read the operation prices of every company and store them here.

        The companies are walked one by one: each one talks to its own account
        (a multi-company database binds one account per company), so a run loads
        the prices of both companies in one click without ever mixing them.
        """
        summary = {
            "companies": 0, "routes": 0, "matched": 0, "missing": 0,
            "lines": 0, "rates": 0, "created": 0, "updated": 0, "unchanged": 0,
            "skipped": 0, "conflicts": 0, "errors": [],
        }
        companies = self.env["res.company"].search([("active", "=", True)])
        for company in companies:
            model = self.with_company(company)
            client = model.env[CLIENT_MODEL]
            try:
                if not client.is_enabled():
                    continue
            except Exception as error:  # noqa: BLE001 - one company must not stop the others
                summary["errors"].append("%s: %s" % (company.name, error))
                continue
            summary["companies"] += 1
            try:
                with self.env.cr.savepoint():
                    self._kingdee_import_company_prices(
                        company, filter_string, limit, dry_run, summary)
            except Exception as error:  # noqa: BLE001 - reported per company
                _logger.exception("Kingdee piece rate import failed for %s", company.name)
                summary["errors"].append("%s: %s" % (company.name, error))
        return self._kingdee_price_notification(summary, dry_run=dry_run)

    @api.model
    def _kingdee_import_company_prices(self, company, filter_string, limit,
                                       dry_run, summary):
        """Read the priced lines of one company and write its piece rate versions."""
        model = self.with_company(company)
        client = model.env[CLIENT_MODEL]
        route_filter = filter_string or ""
        header_filter = ("(%s) AND %s" % (route_filter, LIVE_ROUTE_FILTER)
                         if route_filter else LIVE_ROUTE_FILTER)
        price_filter = ("(%s) AND %s" % (route_filter, PRICE_FILTER)
                        if route_filter else PRICE_FILTER)
        windows = {}
        for row in client.iter_bill_query(
                ROUTE_FORM_ID, ",".join(KINGDEE_PRICE_HEADER_FIELDS),
                filter_string=header_filter):
            number = (row.get("FNumber") or "").strip()
            if number:
                windows[number] = self._kingdee_period(row)
        entries = {}
        for row in client.iter_bill_query(
                ROUTE_FORM_ID, ",".join(KINGDEE_PRICE_ENTRY_FIELDS),
                filter_string=price_filter):
            number = (row.get("FNumber") or "").strip()
            if number:
                entries.setdefault(number, []).append(row)

        Rate = model.env["sn.wsd.piece.rate"].sudo().with_context(
            sn_kingdee_syncing=True)
        Route = model.env["sn.wsd.process.route"].sudo()
        Product = model.env["product.product"].with_context(active_test=False)
        Operation = model.env["sn.wsd.operation"].sudo()
        seen = {}
        handled = 0
        for number, lines in entries.items():
            if number not in windows:
                continue
            date_start, date_end = windows[number]
            live = [line for line in lines if self._kingdee_price(line) > 0.0]
            if not live:
                continue
            if limit and handled >= limit:
                break
            handled += 1
            summary["routes"] += 1
            route = self._kingdee_price_route(Route, company, number)
            if not route:
                summary["missing"] += 1
                summary["errors"].append("%s: %s" % (number, _(
                    "no process route with this number in %s") % company.name))
                continue
            summary["matched"] += 1
            operations = self._kingdee_price_operations(route)
            targets = self._kingdee_price_targets(route, Product)
            if not targets:
                summary["errors"].append("%s: %s" % (number, _(
                    "the route binds no drawing with a product")))
                continue
            for line in live:
                code = (line.get("FProcessId.FNumber") or "").strip()
                operation_id = operations.get(code)
                summary["lines"] += 1
                if not operation_id:
                    summary["errors"].append("%s: %s" % (number, _(
                        "operation %(operation)s is not on the route flow") % {
                            "operation": code or "?"}))
                    continue
                price = self._kingdee_price(line)
                for product in targets:
                    key = (product.id, operation_id, date_start)
                    previous = seen.get(key)
                    if previous is not None and previous != price:
                        # Two route versions of the same material start on the
                        # same day and price the operation differently. Taking
                        # the last one would make the value flip on every run;
                        # the first one is kept and the conflict is reported.
                        summary["conflicts"] += 1
                        summary["errors"].append("%s: %s" % (number, _(
                            "conflicting price for %(product)s / %(operation)s "
                            "from %(date)s: %(price)s against %(previous)s") % {
                                "product": product.display_name,
                                "operation": operation_id,
                                "date": date_start,
                                "price": price,
                                "previous": previous,
                            }))
                        continue
                    seen[key] = price
                    if dry_run:
                        rate = Rate.search([
                            ("company_id", "=", company.id),
                            ("product_id", "=", product.id),
                            ("operation_id", "=", operation_id),
                            ("date_start", "=", date_start),
                        ], limit=1)
                        action = "unchanged" if rate and rate.price == price \
                            else ("updated" if rate else "created")
                    else:
                        rate, action = Rate._ensure_version(
                            company, product, Operation.browse(operation_id),
                            price, date_start, date_end)
                        if rate and rate.kingdee_route_number != number:
                            rate.write({"kingdee_route_number": number})
                    if action == "skipped":
                        summary["skipped"] += 1
                        continue
                    summary[action] += 1
                    summary["rates"] += 1

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _kingdee_price(line):
        try:
            return float(line.get("F_GYGX_Price") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @api.model
    def _kingdee_period(self, header):
        """(date_start, date_end) of a route version; end is False when open."""
        start = self._kingdee_date(header.get("FEFFECTDATE"))
        end = self._kingdee_date(header.get("FExpireDate"))
        if not start:
            start = fields.Date.context_today(self)
        if end and end.year >= OPEN_END_YEAR:
            end = False
        if end and end < start:
            end = False
        return start, end

    @staticmethod
    def _kingdee_date(value):
        """Date part of an account date or datetime value."""
        text = (value or "").strip()[:10]
        try:
            year, month, day = (int(part) for part in text.split("-"))
            return date(year, month, day)
        except (TypeError, ValueError):
            return None

    @api.model
    def _kingdee_price_route(self, Route, company, number):
        """MES route of the account number, inside one company."""
        return Route.search([
            ("company_id", "=", company.id),
            "|",
            ("code", "=", number),
            ("kingdee_number", "=", number),
        ], limit=1)

    @api.model
    def _kingdee_price_operations(self, route):
        """Operation of the route flow keyed by its step code."""
        operations = {}
        try:
            graph = json.loads(route.route_flow_json or "{}")
        except (TypeError, ValueError):
            graph = {}
        for node in graph.get("nodes") or []:
            code = (node.get("step_code") or "").strip()
            if code and node.get("operation_id"):
                operations[code] = node["operation_id"]
        return operations

    @api.model
    def _kingdee_price_targets(self, route, Product):
        """Products of the drawings the route is bound to."""
        products = self.env["product.product"]
        for binding in route.x_drawing_ids:
            product = binding.product_id
            if not product and binding.x_drawing_no:
                product = Product.search([
                    ("default_code", "=", binding.x_drawing_no),
                    ("company_id", "in", [False, route.company_id.id]),
                ], limit=1)
            if product:
                products |= product
        return products

    # ------------------------------------------------------------------
    # Notification
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_price_notification(self, summary, dry_run=False):
        counts = {
            "companies": summary["companies"],
            "routes": summary["routes"],
            "matched": summary["matched"],
            "missing": summary["missing"],
            "lines": summary["lines"],
            "created": summary["created"],
            "updated": summary["updated"],
            "unchanged": summary["unchanged"],
        }
        if dry_run:
            message = _(
                "Preview operation prices: %(companies)s company(ies), "
                "%(routes)s route version(s) with a price, %(matched)s matched, "
                "%(missing)s without a route, %(lines)s priced line(s); "
                "%(created)s to create, %(updated)s to update, %(unchanged)s "
                "unchanged.") % counts
        else:
            message = _(
                "Import operation prices from Kingdee: %(companies)s company(ies), "
                "%(routes)s route version(s) with a price, %(matched)s matched, "
                "%(missing)s without a route, %(lines)s priced line(s); "
                "%(created)s created, %(updated)s updated, %(unchanged)s "
                "unchanged.") % counts
        details = summary["errors"]
        if not details:
            return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
            _("Kingdee"), message)
        message += "\n" + "\n".join(details[:20])
        if len(details) > 20:
            message += "\n" + _("... and %s more.") % (len(details) - 20)
        return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
            _("Kingdee"), message, kind="warning", sticky=True)
