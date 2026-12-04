# -*- coding: utf-8 -*-
"""Process routes, their drawing bindings and their piece rates, read from the
account (ENG_Route).

The account owns the routes: a route is referenced by the production orders
built on it, so this module only mirrors them here (``_kingdee_inbound_only``)
and never writes one there.

**One route of the account is one drawing.** The account names a route per
material (``FMATERIALID``, the 图号 of this project) and carries the piece rates
on its operation lines (``F_GYGX_Price``, 工序单价). That is exactly the pair
"图号绑定 + 工序单价" of the MES, so a route of the account becomes:

* ``sn.wsd.process.route`` — the route itself, confirmed, with its operation
  sequence as the flow graph (``route_flow_json``);
* ``sn.wsd.process.route.drawing`` — the drawing binding, keyed by the material
  the route is built for;
* ``sn.wsd.piece.rate`` — one price per (drawing, operation), the value the
  account holds on the operation line.

**A route without a material is skipped.** The account also keeps routes for a
material group or a generic operation set (``FProcessType`` G/C, no
``FMATERIALID``): they bind no drawing, so there is nothing to import them onto.

**The department is the workshop.** A route names a production department and
the MES keeps workshops: the number is mapped on the workshop form
(``kingdee_department_number``) and an unmapped department skips the route
instead of inventing a workshop.

Nothing is guessed: a drawing whose board is double-sided has no single side the
account route could mean, a drawing already bound to another route in the same
workshop keeps that binding, and both are reported instead of overwritten.
"""

import json
import logging
import re
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES

_logger = logging.getLogger(__name__)

ROUTE_FORM_ID = "ENG_Route"

# Header fields. ``FMATERIALID`` is the drawing number (物料编码), the key of the
# binding; ``FProDepartmentId`` is the production department (车间) the route is
# booked under.
KINGDEE_ROUTE_HEADER_FIELDS = (
    "FNumber",
    "FName",
    "FMATERIALID.FNumber",
    "FProDepartmentId.FNumber",
    "FProDepartmentId.FName",
    "FProcessType",
    "FDocumentStatus",
    "FForbidStatus",
    "FEFFECTDATE",
    "FExpireDate",
    "FID",
)

# Entry fields. ``FOperNumber`` is the position of the operation in the route
# (10, 20, ...) and the only order a query exposes: a BillQuery returns the
# entries unordered, so the operations are sorted on it. ``FDepartmentID`` is the
# department of the line (加工车间): the header's production department is empty on
# most audited routes of the account, so the line is what tells the workshop.
KINGDEE_ROUTE_ENTRY_FIELDS = (
    "FNumber",
    "FSeqType",
    "FSeqNumber",
    "FOperNumber",
    "FProcessId.FNumber",
    "FProcessId.FName",
    "FOperDescription",
    "F_GYGX_Price",
    "FDEPARTMENTID.FNumber",
    "FDEPARTMENTID.FName",
)

# Main sequence (FSeqType): alternate and parallel sequences are not part of the
# linear flow the MES runs and are left out.
MAIN_SEQUENCE = "M"


class SnWsdProcessRoute(models.Model):
    """A process route of the account, mirrored in Odoo."""

    _name = "sn.wsd.process.route"
    _inherit = ["sn.wsd.process.route", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = ROUTE_FORM_ID
    _kingdee_query_fields = (
        "FNumber",
        "FName",
        "FMATERIALID.FNumber",
        "FProDepartmentId.FNumber",
        "FDocumentStatus",
        "FForbidStatus",
    )
    # The route code mirrors the account number: a route is imported under the
    # number the account gave it, so the console counts a mirrored route as one.
    _kingdee_number_field = "code"
    # The console counts a route as linked when its code is set: the code *is* the
    # account number, and the sync mixin's ``kingdee_number`` stays empty because it
    # is unique across the database while both accounts number their routes in the
    # same RT series.
    _kingdee_form_fields = {
        "ENG_Route": {"number": "code"},
    }
    # A route is imported and pushed: once loaded, the MES owns it and the account
    # receives what the users maintain here.
    _kingdee_inbound_only = False

    x_material_code = fields.Char(
        string="Material Code", compute="_compute_x_material", store=True)
    x_material_name = fields.Char(
        string="Material Name", compute="_compute_x_material", store=True)
    x_material_spec = fields.Char(
        string="Specification", compute="_compute_x_material", store=True)
    x_material_count = fields.Integer(
        string="Materials", compute="_compute_x_material", store=True)

    @api.depends("x_drawing_ids.x_drawing_no", "x_drawing_ids.product_id")
    def _compute_x_material(self):
        for route in self:
            products = route.x_drawing_ids.mapped("product_id")
            route.x_material_count = len(route.x_drawing_ids)
            if len(products) == 1:
                product = products
                route.x_material_code = product.default_code or ""
                route.x_material_name = product.name or ""
                route.x_material_spec = getattr(
                    product, "material_specification", "") or ""
            else:
                route.x_material_code = False
                route.x_material_name = False
                route.x_material_spec = False

    kingdee_dirty = fields.Boolean(
        string="To Send to Kingdee",
        copy=False,
        readonly=True,
        help="The route changed here since its last successful push. The console "
             "sends the dirty routes and the ones whose push failed.",
    )

    # ------------------------------------------------------------------
    # Outbound: the route maintained here goes back to the account
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Route number in the account: the number read back, else the code."""
        self.ensure_one()
        return (self.kingdee_number or self.code or "").strip()

    @api.model
    def _kingdee_route_header(self, client, number=None):
        """Header of this route in the account, empty when it does not exist yet.

        The identity of a route (its material, its process type, its department and
        its unit) belongs to the account: a save updates the operations and the
        prices, never the identity. Reading it first is what lets a generic route
        of the account (no material) be saved back unchanged.
        """
        number = number or self._kingdee_number()
        if not number:
            return {}
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID,
            "FNumber,FMATERIALID.FNumber,FProcessType,FProDepartmentId.FNumber,"
            "FUnitID.FNumber,FDocumentStatus,FID",
            filter_string="FNumber = '%s'" % number.replace("'", "''"),
            page_size=1))
        return rows[0] if rows else {}

    def _kingdee_check_ready(self):
        """Refuse a route the account cannot take, before calling it."""
        self.ensure_one()
        if not self._kingdee_number():
            raise UserError(_("The route has no number to identify it in Kingdee."))
        if not (self.x_workshop_id.kingdee_department_number or "").strip():
            raise UserError(_(
                "The workshop of %s has no Kingdee department: the account files a "
                "route under the department it is executed in.", self.display_name))
        if not self._flow_graph()["nodes"]:
            raise UserError(_(
                "The route has no operation: the account refuses an empty route."))

    def _kingdee_payload(self, client, binding=None, number=None):
        """Save payload of one drawing of the route (the account route of the binding).

        The account keeps one route per material; a MES template serves many
        drawings. Passing the binding builds the payload of *that drawing's* route:
        the number of the binding and the prices of that drawing. Without a binding
        the template itself is described, which is what "save" on the form does.
        """
        self.ensure_one()
        number = (number or (binding.kingdee_route_number if binding else "")
                  or self._kingdee_number())
        if not number:
            raise UserError(_(
                "%s has no Kingdee route number: the import did not link it.",
                binding.x_drawing_no if binding else self.display_name))
        header = self._kingdee_route_header(client, number)
        material = (header.get("FMATERIALID.FNumber") or "").strip()
        if binding and not material and not header:
            # A route the account does not hold yet is created for this drawing. An
            # existing route without a material is generic on purpose: keeping it
            # generic is what lets several drawings share it.
            material = (binding.x_drawing_no or "").strip()
        if not material:
            drawings = [drawing for drawing in self.x_drawing_ids.mapped("x_drawing_no")
                        if drawing]
            if len(drawings) != 1:
                raise UserError(_(
                    "%s is not built for a material in Kingdee and binds %s drawing "
                    "numbers: the account needs exactly one to create the route.",
                    self.display_name, len(drawings)))
            material = drawings[0]
        unit = ((header.get("FUnitID.FNumber") or "").strip()
                or client.get_setting("unit_number"))
        workcenters = self._kingdee_route_workcenters(client, number)
        period_start, period_end = self._kingdee_price_period(material)
        values = {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or number).strip(),
            "FProcessType": (header.get("FProcessType") or "M").strip(),
            "FProDepartmentId": {
                "FNumber": self.x_workshop_id.kingdee_department_number.strip()},
            "FUnitID": {"FNumber": unit},
            "FProduceType": "C",
            "FAutoInStore": "C",
            "FFailAutoInStore": "A",
            "FEFFECTDATE": period_start.strftime("%Y-%m-%dT00:00:00"),
            "FExpireDate": period_end.strftime("%Y-%m-%dT00:00:00"),
            "FEntity": [{
                "FSeqNumber": "0",
                "FSeqName": "Main",
                "FSeqType": "M",
                "FSubEntity": self._kingdee_save_lines(
                    client, unit, material, workcenters, binding),
            }],
        }
        if material:
            values["FMATERIALID"] = {"FNumber": material}
        master_id = str(header.get("FID") or self.kingdee_master_id or "").strip()
        if master_id.isdigit():
            # The internal id tells Save to update the bill instead of creating a
            # second one with the same number.
            values["FID"] = int(master_id)
        return values

    @api.model
    def _kingdee_route_workcenters(self, client, number):
        """Work center of each account line, keyed by the operation code.

        Reusing the line's own work center keeps the account's planning intact; a
        line the account does not have yet falls back to the workshop's work center.
        """
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID, "FNumber,FProcessId.FNumber,FWorkCenterId.FNumber",
            filter_string="FNumber = '%s'" % number.replace("'", "''"),
            page_size=200))
        workcenters = {}
        for row in rows:
            operation = (row.get("FProcessId.FNumber") or "").strip()
            workcenter = (row.get("FWorkCenterId.FNumber") or "").strip()
            if operation and workcenter:
                workcenters[operation] = workcenter
        return workcenters

    def _kingdee_save_lines(self, client, unit, material, workcenters=None, binding=None):
        """The operation lines of the route, in flow order, with their price."""
        org = client.get_default_org("create")
        nodes = sorted(self._flow_graph()["nodes"],
                       key=lambda node: node.get("sequence") or 0)
        lines = []
        for node in nodes:
            code = (node.get("step_code") or "").strip()
            operation = self.env["sn.wsd.operation"].browse(node.get("operation_id"))
            if not code:
                raise UserError(_(
                    "An operation of %s has no Kingdee code (step code).",
                    self.display_name))
            workcenter = ((workcenters or {}).get(code)
                          or (self.x_workshop_id.kingdee_workcenter_number or "").strip())
            if not workcenter:
                raise UserError(_(
                    "The workshop of %(route)s has no Kingdee work center and the "
                    "account has no line for operation %(operation)s: the account "
                    "needs one on every line of a normal production route.") % {
                        "route": self.display_name, "operation": code})
            lines.append({
                "FProcessId": {"FNumber": code},
                "FWorkCenterId": {"FNumber": workcenter},
                "FOperDescription": (node.get("name") or operation.name or code)[:50],
                "FOptCtrlCodeId": {"FNumber": client.get_setting(
                    "route_opt_ctrl_code") or "OCC000002"},
                "FOperUnitID": {"FNumber": unit},
                "FKeyOper": "S",
                "FSplitMinWorkTimeUnit": "20",
                "FIterationMinTimeUnit": "20",
                "FProOrgId": {"FNumber": org},
                "FScheduleTime": "A",
                "FScanFeatureCode": "N",
                "FSelMoType": "A",
                "FWorkTimeColect": "C",
                "F_GYGX_Price": (float(node.get("price") or 0.0)
                                 or self._kingdee_operation_price(
                                     operation,
                                     material or (binding and binding.x_drawing_no) or "")),
            })
        return lines

    def _kingdee_operation_price(self, operation, material):
        """Piece rate of the operation for the material the route is built for.

        The account route line carries one price: the version in force today
        (the periods live on the rate versions, see ``_kingdee_price_period``).
        """
        if "sn.wsd.piece.rate" not in self.env or not material:
            return 0.0
        product = self.env["product.product"].with_context(
            active_test=False).search([
                ("default_code", "=", material),
                ("company_id", "in", [False, self.company_id.id]),
            ], limit=1)
        if not product:
            return 0.0
        rate = self.env["sn.wsd.piece.rate"].sudo()._rate_for(
            self.company_id, product, operation,
            fields.Date.context_today(self))
        return rate.price or 0.0

    def _kingdee_price_period(self, material):
        """Effective window written on the account route version.

        The account dates the route version, the MES dates the rate version.
        The route gets the shared window of the rate versions in force today;
        when the lines of the route disagree, or none is priced, the route
        stays open from today — never truncated by a guess.
        """
        open_end = date(9999, 12, 31)
        today = fields.Date.context_today(self)
        if "sn.wsd.piece.rate" not in self.env or not material:
            return today, open_end
        product = self.env["product.product"].with_context(
            active_test=False).search([
                ("default_code", "=", material),
                ("company_id", "in", [False, self.company_id.id]),
            ], limit=1)
        if not product:
            return today, open_end
        Rate = self.env["sn.wsd.piece.rate"].sudo()
        Operation = self.env["sn.wsd.operation"]
        windows = set()
        for node in self._flow_graph()["nodes"]:
            operation_id = node.get("operation_id")
            if not operation_id:
                continue
            rate = Rate._rate_for(
                self.company_id, product, Operation.browse(operation_id), today)
            if rate:
                windows.add((rate.date_start, rate.date_end or open_end))
        if len(windows) == 1:
            return windows.pop()
        return today, open_end

    def _kingdee_save_record(self):
        """Un-audit an audited route before saving it again.

        The account refuses to save a route it has audited: the un-audit is the
        step a user would otherwise have to know about.
        """
        client = self.env[CLIENT_MODEL]
        header = self._kingdee_route_header(client)
        if (header.get("FDocumentStatus") or "").strip() in ("C", "D"):
            client.bill_action(
                "UnAudit", ROUTE_FORM_ID, numbers=[self._kingdee_number()],
                res_record=self)
        return super()._kingdee_save_record()

    def action_kingdee_pull(self):
        result = super().action_kingdee_pull()
        for route in self:
            if route.kingdee_number:
                # The account number of a route is its code; the read back used to
                # leave the internal id on the number field, which no longer means
                # anything (and is unique across the database, so it must stay empty).
                route.write({"kingdee_number": False})
        return result

    def _kingdee_mark_done(self, state, message, number=None, master_id=None,
                           name=None):
        result = super()._kingdee_mark_done(
            state, message, number=number, master_id=master_id, name=name)
        self.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": False})
        return result

    def _kingdee_route_watched(self, vals):
        """Fields whose change makes the route pending again."""
        watched = {"name", "code", "x_workshop_id", "x_production_side",
                   "route_flow_json"}
        return bool(watched & set(vals))

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get("sn_kingdee_syncing"):
            if "route_flow_json" in vals:
                self._kingdee_sync_node_rates()
            if self._kingdee_route_watched(vals):
                self.with_context(sn_kingdee_syncing=True).write(
                    {"kingdee_dirty": True})
        return result

    def _kingdee_sync_node_rates(self):
        """Write the price of each flow node back to the piece rate of the drawings.

        The account keeps one price per route line; the payroll prices the pair
        (product, operation). A node changed in the canvas is therefore spread over
        every drawing the route serves, which is what the import does the other way.

        The price is versioned: an unchanged price keeps the version in force,
        a changed one opens a new version from today and closes the previous
        one the day before, so periods already paid keep their price.
        """
        if "sn.wsd.piece.rate" not in self.env:
            return
        Rate = self.env["sn.wsd.piece.rate"].sudo().with_context(
            sn_kingdee_syncing=True)
        Operation = self.env["sn.wsd.operation"]
        today = fields.Date.context_today(self)
        for route in self:
            products = route.x_drawing_ids.mapped("product_id")
            if not products:
                continue
            try:
                nodes = route._flow_graph()["nodes"]
            except (TypeError, ValueError):
                continue
            for node in nodes:
                operation_id = node.get("operation_id")
                price = float(node.get("price") or 0.0)
                if not operation_id or price <= 0.0:
                    continue
                operation = Operation.browse(operation_id)
                for product in products:
                    Rate._ensure_version(
                        route.company_id, product, operation, price,
                        date=today)

    @api.model
    def _kingdee_account_route_number(self, client, drawing):
        """The account route already built for a drawing, when there is exactly one."""
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID, "FNumber",
            filter_string="FMATERIALID.FNumber = '%s'" % drawing.replace("'", "''"),
            page_size=5))
        numbers = [(row.get("FNumber") or "").strip() for row in rows]
        numbers = [number for number in numbers if number]
        if len(numbers) > 1:
            raise UserError(_(
                "The account holds %(count)s routes for material %(material)s: "
                "link one of them to the drawing before pushing.") % {
                    "count": len(numbers), "material": drawing})
        return numbers[0] if numbers else ""

    @api.model
    def _kingdee_material_class(self, client, drawing):
        """Business class of the material in this account (None when absent).

        ``FErpClsID``: 1 purchased, 2 self-made, 3 outsourced. A route is only born
        for the two last ones.
        """
        if not drawing:
            return None
        rows = list(client.iter_bill_query(
            "BD_MATERIAL", "FNumber,FErpClsID",
            filter_string="FNumber = '%s'" % drawing.replace("'", "''"),
            page_size=1))
        if not rows:
            return None
        return (rows[0].get("FErpClsID") or "").strip()

    @api.model
    def _kingdee_material_exists(self, client, drawing):
        """Whether the account of this client holds the material."""
        if not drawing:
            return False
        rows = list(client.iter_bill_query(
            "BD_MATERIAL", "FNumber",
            filter_string="FNumber = '%s'" % drawing.replace("'", "''"),
            page_size=1))
        return bool(rows)

    @api.model
    def _kingdee_max_route_number(self, client):
        """Highest RT number of the account, to allocate the next one."""
        highest = 0
        for row in client.iter_bill_query(
                ROUTE_FORM_ID, "FNumber", filter_string="FNumber like 'RT%'",
                page_size=2000):
            match = re.match(r"^RT(\d+)$", (row.get("FNumber") or "").strip())
            if match:
                highest = max(highest, int(match.group(1)))
        return highest

    @api.model
    def _kingdee_push_routes(self, filter_string="", limit=0, dry_run=False):
        """Send the routes changed here, and the ones whose push failed."""
        domain = [
            ("state", "=", "confirmed"),
            ("code", "=like", "RT%"),
            "|",
            ("kingdee_dirty", "=", True),
            ("kingdee_sync_state", "in", list(KINGDEE_PENDING_STATES)),
        ]
        selected = self.env.context.get("sn_kingdee_route_ids")
        if selected:
            # The list action: only the rows the user ticked, whatever their state.
            routes = self.browse(selected).exists()
        else:
            routes = self.search(domain, limit=limit or 20, order="id")
        if dry_run:
            count = sum(len(route.x_drawing_ids) for route in routes)
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s route(s) to send.") % count)
        if not routes:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every route is already in sync."))
        sent = created = failed = skipped = 0
        errors = []
        next_number = {}
        for route in routes:
            # The account of the route's company, never another one: a Save with the
            # credentials of the wrong data centre creates a route there.
            client = self.env[CLIENT_MODEL].with_company(route.company_id)
            bindings = route.x_drawing_ids
            if not bindings:
                continue
            # One account route per number: a generic route carries many drawings,
            # and saving it once per drawing would send the same bill again and again.
            unique = {}
            for binding in bindings:
                unique.setdefault(binding.kingdee_route_number or binding.id, binding)
            for binding in unique.values():
                try:
                    with self.env.cr.savepoint():
                        # One route, one account route: the number is the route code.
                        from_code = bool(re.match(
                            r"^RT\d+$", (route.code or "").strip()))
                        number = route.code.strip() if from_code else ""
                        if not number:
                            number = (binding.kingdee_route_number or "").strip()
                        header = route._kingdee_route_header(client, number) if number else {}
                        holder = (header.get("FMATERIALID.FNumber") or "").strip()
                        if holder and holder != (binding.x_drawing_no or "").strip():
                            # The account route belongs to another material: the binding
                            # is wrong, and saving would rewrite somebody else's route.
                            skipped += 1
                            errors.append("%s / %s: %s" % (
                                route.code, binding.x_drawing_no, _(
                                    "the account route %(route)s belongs to material "
                                    "%(material)s") % {"route": number, "material": holder}))
                            continue
                        if (header.get("FDocumentStatus") or "").strip() in ("C", "D"):
                            # An audited route cannot be changed through the API: the
                            # account links it to a workflow instance and refuses the
                            # un-audit, so it is reported instead of tried.
                            skipped += 1
                            errors.append("%s / %s: %s" % (
                                route.code, binding.x_drawing_no, _(
                                    "the route is audited in the account: un-audit it in "
                                    "Kingdee before pushing")))
                            continue
                        if number and not header and not from_code:
                            skipped += 1
                            errors.append("%s / %s: %s" % (
                                route.code, binding.x_drawing_no, _(
                                    "the route %s is not in the account of this "
                                    "company") % number))
                            continue
                        if not number:
                            number = route._kingdee_account_route_number(
                                client, binding.x_drawing_no)
                            if number:
                                binding.write({"kingdee_route_number": number})
                                header = route._kingdee_route_header(client, number)
                        if not number:
                            # The account has no route for it: create one, but only when
                            # the route is one material's (a generic route is created in
                            # the account, not here) and the account builds it.
                            if len(bindings) != 1:
                                skipped += 1
                                errors.append("%s: %s" % (route.code, _(
                                    "a route that serves several drawings must exist in "
                                    "Kingdee before it is pushed")))
                                continue
                            erp_class = route._kingdee_material_class(
                                client, binding.x_drawing_no)
                            if erp_class is None:
                                skipped += 1
                                errors.append("%s / %s: %s" % (
                                    route.code, binding.x_drawing_no, _(
                                        "the material is not in the account of this "
                                        "company")))
                                continue
                            if erp_class not in ("2", "3"):
                                skipped += 1
                                errors.append("%s / %s: %s" % (
                                    route.code, binding.x_drawing_no, _(
                                        "the material is not manufactured: the account "
                                        "builds no route for a purchased item")))
                                continue
                            if not from_code:
                                if route.company_id.id not in next_number:
                                    next_number[route.company_id.id] = (
                                        route._kingdee_max_route_number(client))
                                next_number[route.company_id.id] += 1
                                number = "RT%06d" % next_number[route.company_id.id]
                        payload = route._kingdee_payload(
                            client, binding, number=number)
                        client.save(ROUTE_FORM_ID, payload, res_record=binding)
                        if not header:
                            # A new route only counts when the account kept the
                            # material: a route the account filed without one is rolled
                            # back here instead of being left as an orphan.
                            saved = route._kingdee_route_header(client, number)
                            if not (saved.get("FMATERIALID.FNumber") or "").strip():
                                client.bill_action("Delete", ROUTE_FORM_ID,
                                                   numbers=[number], res_record=binding)
                                raise UserError(_(
                                    "the account saved %s without its material and the "
                                    "route was removed again") % number)
                        if binding.kingdee_route_number != number:
                            binding.write({"kingdee_route_number": number})
                        if binding.kingdee_route_number == number and not header:
                            created += 1
                        sent += 1
                except Exception as error:  # noqa: BLE001 - one drawing must not stop the rest
                    failed += 1
                    errors.append("%s / %s: %s" % (
                        route.code, binding.x_drawing_no or "?", error))
            route.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": False})
        message = _(
            "Push process routes to Kingdee: %(sent)s account route(s) saved "
            "(%(created)s created), %(skipped)s skipped, %(failed)s failed.") % {
                "sent": sent, "created": created, "skipped": skipped,
                "failed": failed}
        if errors:
            message += "\n" + "\n".join(errors[:10])
            return self._kingdee_notify(_("Kingdee"), message, kind="danger",
                                        sticky=True)
        return self._kingdee_notify(_("Kingdee"), message)

    # ------------------------------------------------------------------
    # Console entry point
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Give a route its account number when the code is not one.

        A route copied from another ("RT204030-COPY") or created empty takes the next
        RT number of its company, so the user never types a number by hand.
        """
        for vals in vals_list:
            code = (vals.get("code") or "").strip()
            if re.match(r"^RT\d+$", code):
                continue
            company_id = vals.get("company_id") or self.env.company.id
            last = self.with_context(active_test=False).search(
                [("company_id", "=", company_id), ("code", "=like", "RT%")],
                order="code desc", limit=1)
            match = re.match(r"^RT(\d+)$", (last.code or "").strip())
            vals["code"] = "RT%06d" % ((int(match.group(1)) if match else 0) + 1)
        return super().create(vals_list)

    @api.model
    def _kingdee_import_routes(self, filter_string="", limit=0, dry_run=False,
                               include_disabled=False, **kwargs):
        """Read the routes of the account and mirror them here.

        The headers and the operation lines are read in two passes: a route is a
        tree in the account (``FEntity`` / ``FSubEntity``) and one query returns
        its lines flattened, so the lines are grouped by route number instead of
        one query per route.
        """
        company = self.env.company
        client = self.env[CLIENT_MODEL]
        summary = {
            "created": 0, "updated": 0, "skipped": 0, "failed": 0, "errors": [],
            "read": 0, "bindings": 0, "prices": 0, "operations": 0,
        }
        headers = list(client.iter_bill_query(
            ROUTE_FORM_ID, ",".join(KINGDEE_ROUTE_HEADER_FIELDS),
            filter_string=filter_string))
        entries = {}
        for row in client.iter_bill_query(
                ROUTE_FORM_ID, ",".join(KINGDEE_ROUTE_ENTRY_FIELDS),
                filter_string=filter_string):
            number = (row.get("FNumber") or "").strip()
            if number:
                entries.setdefault(number, []).append(row)

        for header in headers:
            number = (header.get("FNumber") or "").strip()
            if not number:
                continue
            if limit and summary["read"] >= limit:
                break
            summary["read"] += 1
            reason = self._kingdee_route_skip_reason(header, include_disabled)
            if reason:
                self._kingdee_route_skip(summary, number, reason)
                continue
            lines = self._kingdee_route_lines(entries.get(number, []))
            if not lines:
                self._kingdee_route_skip(
                    summary, number,
                    _("no operation in the main sequence"))
                continue
            workshop = self._kingdee_route_workshop(
                *self._kingdee_route_department(header, lines))
            if not workshop:
                self._kingdee_route_skip(summary, number, _(
                    "production department %(department)s is not mapped to a "
                    "workshop") % {
                        "department": (header.get("FProDepartmentId.FNumber")
                                       or lines[0].get("department")
                                       or "none"),
                    })
                continue
            drawing = (header.get("FMATERIALID.FNumber") or "").strip()
            product = self._kingdee_route_product(drawing)
            operations = self._kingdee_route_operations(
                lines, summary, dry_run)
            if not operations:
                if not dry_run:
                    self._kingdee_route_skip(
                        summary, number,
                        _("an operation of the route is unknown"))
                    continue
                # A preview writes nothing, so a route that still needs an
                # operation created is reported as a route to import instead of
                # being described with an operation that does not exist yet.
                route = self._kingdee_find_record(
                    number, data={"FName": header.get("FName") or number})
                summary["created" if not route else "updated"] += 1
                summary["errors"].append("%s: %s" % (number, _(
                    "its operations would be created first")))
                continue
            try:
                route, created = self._kingdee_route_write(
                    header, lines, operations, workshop, company, dry_run)
            except (UserError, ValueError) as error:
                summary["failed"] += 1
                summary["errors"].append("%s: %s" % (number, error))
                continue
            if dry_run:
                summary["created" if created else "updated"] += 1
                self._kingdee_route_preview_binding(summary, drawing, product)
                summary["prices"] += len(
                    [line for line in lines if line["price"] > 0.0])
                continue
            summary["created" if created else "updated"] += 1
            self._kingdee_route_bind(
                route, drawing, product, summary, number)
            summary["prices"] += self._kingdee_route_prices(
                lines, operations, product, company, number, summary,
                header)
        return self._kingdee_route_notification(summary, dry_run=dry_run)

    # ------------------------------------------------------------------
    # Header helpers
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_skip_reason(self, header, include_disabled):
        """Why a route of the account cannot be mirrored, if it cannot."""
        if self._kingdee_is_forbidden(header) and not include_disabled:
            return _("disabled in Kingdee")
        if not (header.get("FMATERIALID.FNumber") or "").strip():
            return _("no material (process type group or generic)")
        return False

    @api.model
    def _kingdee_route_skip(self, summary, number, reason):
        summary["skipped"] += 1
        summary["errors"].append("%s: %s" % (number, reason))

    @api.model
    def _kingdee_route_department(self, header, lines):
        """Department number and name the route is booked under.

        The header's production department is the one a route is planned for, but
        the account leaves it empty on most audited routes (1,230 of 1,366 when
        this was measured on 2026-11-05) and fills the processing department of
        every operation line instead. The header wins; the first line that names a
        department is the fallback, so a route is not dropped for a field the
        account routinely leaves blank.
        """
        number = (header.get("FProDepartmentId.FNumber") or "").strip()
        if number:
            return number, (header.get("FProDepartmentId.FName") or "").strip()
        for line in lines:
            number = (line.get("department") or "").strip()
            if number:
                return number, (line.get("department_name") or "").strip()
        return "", ""

    @api.model
    def _kingdee_route_workshop(self, department_number, department_name=""):
        """Workshop of the production department the route names.

        The number mapped on the workshop form wins; a department whose short name
        equals a workshop name is mapped on the fly and used, so the account
        departments of this project ("生产部—SMT车间") land on the workshop without
        a manual mapping. Anything else leaves the route out.
        """
        Workshop = self.env["sn.mrp.workshop"].with_context(active_test=False)
        number = (department_number or "").strip()
        company = self.env.company
        domain = [("company_id", "=", company.id)]
        if number:
            workshop = Workshop.search(
                domain + [("kingdee_department_number", "=", number)], limit=1)
            if workshop:
                return workshop
        short = self._kingdee_department_short_name(department_name)
        if not short:
            return Workshop.browse()
        workshop = Workshop.search(domain + [("name", "=", short)], limit=1)
        if workshop and number and not workshop.kingdee_department_number:
            workshop.write({"kingdee_department_number": number})
        return workshop

    @staticmethod
    def _kingdee_department_short_name(name):
        """Department name without the parent prefix ("生产部—SMT车间" -> "SMT车间")."""
        text = (name or "").strip()
        for separator in ("—", "–", "-"):
            if separator in text:
                text = text.split(separator)[-1].strip()
        return text

    @api.model
    def _kingdee_route_product(self, drawing):
        """Product carrying the drawing number, if the catalogue has it."""
        if not drawing:
            return self.env["product.product"].browse()
        return self.env["product.product"].with_context(
            active_test=False).search([
                ("default_code", "=", drawing),
                ("company_id", "in", [False, self.env.company.id]),
            ], limit=1)

    # ------------------------------------------------------------------
    # Operation lines
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_lines(self, rows):
        """The operation lines of a route, main sequence only, in flow order."""
        lines = []
        for row in rows:
            sequence_type = (row.get("FSeqType") or "").strip()
            if sequence_type and sequence_type != MAIN_SEQUENCE:
                continue
            code = (row.get("FProcessId.FNumber") or "").strip()
            if not code:
                continue
            try:
                position = int(float(row.get("FOperNumber") or 0))
            except (TypeError, ValueError):
                position = 0
            try:
                price = float(row.get("F_GYGX_Price") or 0.0)
            except (TypeError, ValueError):
                price = 0.0
            lines.append({
                "code": code,
                "name": (row.get("FProcessId.FName") or "").strip(),
                "description": (row.get("FOperDescription") or "").strip(),
                "position": position,
                "price": price,
                "department": (row.get("FDEPARTMENTID.FNumber") or "").strip(),
                "department_name": (row.get("FDEPARTMENTID.FName") or "").strip(),
            })
        lines.sort(key=lambda line: line["position"])
        return lines

    @api.model
    def _kingdee_route_operations(self, lines, summary, dry_run):
        """Odoo operation of every line, creating the ones the account has only."""
        Operation = self.env["sn.wsd.operation"].with_context(active_test=False)
        company = self.env.company
        operations = []
        for line in lines:
            operation = Operation.search([
                ("company_id", "in", [False, company.id]),
                "|",
                ("kingdee_number", "=", line["code"]),
                ("code", "=", line["code"]),
            ], limit=1)
            if not operation and dry_run:
                # A preview reports the route without writing the operation it
                # would need first; the real run creates it.
                return []
            if not operation:
                operation = Operation.create({
                    "code": line["code"],
                    "name": line["name"] or line["code"],
                    "company_id": company.id,
                    "kingdee_number": line["code"],
                    "kingdee_name": line["name"] or line["code"],
                    "kingdee_sync_state": "saved",
                    "kingdee_last_sync_at": fields.Datetime.now(),
                    "kingdee_sync_message": _("Imported from Kingdee."),
                })
                summary["operations"] += 1
            operations.append(operation)
        return operations

    # ------------------------------------------------------------------
    # Route
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_write(self, header, lines, operations, workshop, company,
                             dry_run):
        """Create or update the route, and return ``(route, created)``."""
        number = (header.get("FNumber") or "").strip()
        name = (header.get("FName") or "").strip() or number
        flow = self._kingdee_route_flow(number, lines, operations)
        route = self._kingdee_find_record(
            number, data={"FName": name})
        if dry_run:
            return route, not route
        statistics = {
            "x_daily_input_operation_id": operations[0].id,
            "x_daily_output_operation_id": operations[-1].id,
            "x_workorder_input_operation_id": operations[0].id,
        }
        if not route:
            # The flow of an imported route is the account's, so it is published
            # as V1 in one write instead of running the editing pipeline (one
            # message per route and a version bump on a record nobody edited).
            route = self.with_context(
                sn_wsd_skip_flow_versioning=True).create(dict(
                    statistics,
                    code=number,
                    name=name,
                    company_id=company.id,
                    x_workshop_id=workshop.id,
                    route_flow_json=flow,
                    state="confirmed",
                    version=1,
                    confirmed_by=self.env.user.id,
                    confirmed_date=fields.Datetime.now(),
                    kingdee_name=name,
                    kingdee_sync_state=self._kingdee_sync_state(header),
                    kingdee_last_sync_at=fields.Datetime.now(),
                    kingdee_sync_message=_("Imported from Kingdee."),
                ))
            self.env["sn.wsd.process.route.version"].create({
                "route_id": route.id,
                "version_no": 1,
                "route_flow_json": flow,
                "confirmed_by": self.env.user.id,
                "confirmed_date": fields.Datetime.now(),
                "change_note": _("Imported from Kingdee."),
            })
            return route, True
        values = dict(
            statistics,
            name=name,
            kingdee_name=name,
            kingdee_sync_state=self._kingdee_sync_state(header),
            kingdee_last_sync_at=fields.Datetime.now(),
            kingdee_sync_message=_("Imported from Kingdee."),
        )
        if route.x_workshop_id != workshop:
            values["x_workshop_id"] = workshop.id
        graph = json.loads(flow)
        if route._flow_signature(graph) != route._flow_signature():
            # A structural change is a new live version of the route: the flow
            # pipeline archives it, exactly like a save from the canvas.
            values["route_flow_json"] = flow
        route.with_context(sn_kingdee_syncing=True).write(values)
        return route, False

    @api.model
    def _kingdee_route_flow(self, number, lines, operations):
        """Flow graph of the route: the operations in the order of the account."""
        nodes, edges = [], []
        previous = False
        last = len(operations) - 1
        for index, (line, operation) in enumerate(zip(lines, operations)):
            uid = "kd-%s-%s" % (number, index + 1)
            nodes.append({
                "uid": uid,
                "id": False,
                "operation_id": operation.id,
                "name": operation.name,
                "step_code": operation.code or "",
                "sequence": (index + 1) * 10,
                # The duration is the operation's own standard duration: the
                # account route carries no time per line for this catalogue.
                "time_cycle_manual": operation.time_cycle_manual or 0.0,
                "x_allow_entry": index == 0,
                "x_allow_exit": index == last,
                "x_allow_serial_creation": index == 0,
                "x": 260,
                "y": 40 + index * 110,
            })
            if previous:
                edges.append({"source": previous, "target": uid})
            previous = uid
        return json.dumps({"nodes": nodes, "edges": edges})

    # ------------------------------------------------------------------
    # Drawing binding
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_bind(self, route, drawing, product, summary, number):
        """Bind the drawing to the route, unless the MES already binds it."""
        Drawing = self.env["sn.wsd.process.route.drawing"]
        existing = Drawing.search([
            ("route_id", "=", route.id),
            ("x_drawing_no", "=", drawing),
        ], limit=1)
        if existing:
            if product and not existing.product_id:
                existing.write({"product_id": product.id})
            return
        if product and product.x_board_side == "double":
            summary["errors"].append(
                "%s: %s" % (number, _(
                    "double-sided drawing: the side of the route is unknown")))
            return
        conflict = Drawing.search([
            ("company_id", "=", route.company_id.id),
            ("x_workshop_id", "=", route.x_workshop_id.id),
            ("x_drawing_no", "=", drawing),
            ("x_side", "=", "single"),
            ("route_id", "!=", route.id),
        ], limit=1)
        if conflict:
            summary["errors"].append(
                "%s: %s" % (number, _(
                    "the drawing is already bound to route %s in this workshop",
                    conflict.route_id.display_name)))
            return
        Drawing.create({
            "route_id": route.id,
            "x_drawing_no": drawing,
            "product_id": product.id if product else False,
        })
        summary["bindings"] += 1

    @api.model
    def _kingdee_route_preview_binding(self, summary, drawing, product):
        """Count what a real run would bind, without writing anything."""
        if not drawing or (product and product.x_board_side == "double"):
            return
        exists = self.env["sn.wsd.process.route.drawing"].search_count([
            ("x_drawing_no", "=", drawing),
        ])
        if not exists:
            summary["bindings"] += 1

    # ------------------------------------------------------------------
    # Piece rates
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_prices(self, lines, operations, product, company, number,
                              summary, header=None):
        """Store the piece rate of every priced operation, and return the count.

        The route version dates the price: the route header carries the
        生效日期/失效日期 of the period, so the price lands on the rate version
        covering it instead of overwriting the price of every period.

        A line the account left at zero keeps the price the MES holds: zero is
        the absence of a price on the account side, not a price of zero — writing
        it would erase a rate a human maintained.
        """
        if not product:
            if any(line["price"] > 0.0 for line in lines):
                summary["errors"].append("%s: %s" % (number, _(
                    "the drawing has no product here, its piece rates are not "
                    "stored")))
            return 0
        if "sn.wsd.piece.rate" not in self.env:
            # The piece-rate module is optional: without it the routes and their
            # drawings are still imported, the prices simply have no table.
            return 0
        Rate = self.env["sn.wsd.piece.rate"].sudo()
        date_start, date_end = Rate._kingdee_period(header or {})
        written = 0
        for line, operation in zip(lines, operations):
            if line["price"] <= 0.0:
                continue
            rate, _action = Rate._ensure_version(
                company, product, operation, line["price"],
                date_start, date_end)
            if rate and rate.kingdee_route_number != number:
                rate.write({"kingdee_route_number": number})
            written += 1
        return written

    # ------------------------------------------------------------------
    # Notification
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_notification(self, summary, dry_run=False):
        """Report what the run did, and why the routes it left out were left out."""
        counts = {
            "created": summary["created"],
            "updated": summary["updated"],
            "skipped": summary["skipped"],
            "failed": summary["failed"],
            "bindings": summary["bindings"],
            "prices": summary["prices"],
            "operations": summary["operations"],
            "read": summary["read"],
        }
        if dry_run:
            message = _(
                "Preview process routes: %(read)s read, %(created)s to create, "
                "%(updated)s to update, %(skipped)s skipped, %(failed)s failed; "
                "%(bindings)s drawing bindings and %(prices)s prices would be "
                "written.") % counts
        else:
            message = _(
                "Import process routes from Kingdee: %(read)s read, %(created)s "
                "created, %(updated)s updated, %(skipped)s skipped, %(failed)s "
                "failed; %(bindings)s drawing bindings and %(prices)s prices "
                "written, %(operations)s operations created.") % counts
        details = summary["errors"]
        if not details:
            return self._kingdee_notify(_("Kingdee"), message)
        message += "\n" + "\n".join(details[:20])
        if len(details) > 20:
            message += "\n" + _("... and %s more.") % (len(details) - 20)
        return self._kingdee_notify(
            _("Kingdee"), message, kind="warning", sticky=True)


class SnWsdProcessRouteDrawing(models.Model):
    """The drawing binding, with the number of its route in the account.

    A MES route is a template shared by many drawings; the account keeps one route
    per drawing. This number is therefore per binding and not per template: it is
    what a write back saves, and several bindings carry the same number when the
    account shares one generic route between several materials.
    """

    _inherit = "sn.wsd.process.route.drawing"

    kingdee_route_number = fields.Char(
        string="Kingdee Route",
        copy=False,
        index=True,
        help="Number (FNumber) of the account route this drawing runs. Filled by the "
             "import; a binding without it is a route the account does not hold yet.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        bindings = super().create(vals_list)
        if not self.env.context.get("sn_kingdee_syncing"):
            bindings._kingdee_mark_route_dirty()
        return bindings

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and {"x_drawing_no", "product_id", "route_id", "x_side"} & set(vals)):
            self._kingdee_mark_route_dirty()
        return result

    def _kingdee_mark_route_dirty(self):
        routes = self.mapped("route_id").filtered(lambda route: route.state == "confirmed")
        if routes:
            routes.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": True})
