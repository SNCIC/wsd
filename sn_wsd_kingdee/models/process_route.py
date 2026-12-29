# -*- coding: utf-8 -*-
"""Process routes read from the account (ENG_Route), mirrored onto ``mes.route``.

The account owns the routes: a route is referenced by the production orders
built on it, so this module mirrors them here and pushes back only the values
the users maintain (the operations, their order and their prices).

**One route of the account is one material.** The account names a route per
material (``FMATERIALID``, the 图号 of this project) and carries the piece rates
on its operation lines (``F_GYGX_Price``, 工序单价). The MES core keys a route the
same way, so a route of the account becomes:

* ``mes.route`` — the route itself, the account number mirrored on ``code``;
* ``mes.route.node`` — one node per account operation line, with the piece unit
  price written directly on ``piece_unit_price`` and the work center of the line
  linked on ``workcenter_ids`` (the default work center the shop floor starts
  from);
* ``mes.route.edge`` — the linear main sequence as pass edges between the nodes;
* ``mes.route.product_ids`` — the applicable material of the route
  (``FMATERIALID``). The default route of a material is not inferred from it:
  the account keeps that choice on the material (``BD_MATERIAL.FDefaultRouting``)
  and it is mirrored from there (see ``_kingdee_default_route`` in
  ``product_template.py``).

**A route without a material is skipped.** The account also keeps routes for a
material group or a generic operation set (``FProcessType`` G/C, no
``FMATERIALID``): they bind no material here, so there is nothing to import them
onto. Their **name** is still read back onto a route of this database carrying
the same number, so one number never shows two names.

**A generic route bound to one material is repaired.** A route the account holds
as a generic operation set (``C``, no ``FMATERIALID``) becomes the material route
(``M``) of the single product bound here on the next push, so a route first
created before a product was bound stops being generic.

**Structure changes are versions, not edits.** The MES core locks a route once it
is active or referenced by manufacturing orders: an import whose sequence changed
never edits such a route, it publishes a new draft version of it and activates
it, exactly the versioning the MES core runs on. A price, on the other hand, is a
value the account owns: it is updated on the nodes of the live route.
"""

import logging
import re

from datetime import date

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import ROUTE_OPT_CTRL_CODE_SELECTION
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES

_logger = logging.getLogger(__name__)

ROUTE_FORM_ID = "ENG_Route"

# Header fields. ``FMATERIALID`` is the drawing number (物料编码), the key of the
# binding; ``FID`` lets a save update the bill instead of creating a second one.
# The effective window (``FEFFECTDATE``/``FExpireDate``) is read onto the route so
# the dates a user maintains here and the ones the account keys the version on are
# the same value, never a second copy.
KINGDEE_ROUTE_HEADER_FIELDS = (
    "FNumber",
    "FName",
    "FMATERIALID.FNumber",
    "FProcessType",
    "FDocumentStatus",
    "FForbidStatus",
    "FEFFECTDATE",
    "FExpireDate",
    "FRouteGroupId.FNumber",
    "FRouteGroupId.FName",
    "FUnitID.FNumber",
    "FUnitID.FName",
    "FMaterialGroupId.FName",
    "F_QNBG_Combo",
    "FID",
)

# Entry fields. ``FOperNumber`` is the position of the operation in the route
# (10, 20, ...) and the only order a query exposes: a BillQuery returns the
# entries unordered, so the operations are sorted on it. ``FWorkCenterId`` is the
# work center the account plans the line in (WC000003, 整机): it is what fills the
# default work center of the node here.
KINGDEE_ROUTE_ENTRY_FIELDS = (
    "FNumber",
    "FSeqType",
    "FSeqNumber",
    "FSeqName",
    "FOperNumber",
    "FProcessId.FNumber",
    "FProcessId.FName",
    "FOperDescription",
    "F_GYGX_Price",
    "FWorkCenterId.FNumber",
    "FOptCtrlCodeId.FNumber",
    "FDepartmentId.FNumber",
    "FDepartmentId.FName",
    "FActivity1Id.FNumber",
    "FActivity1Id.FName",
    "FActivity1Qty",
    "FActivity1UnitID.FNumber",
    "FActivity1UnitID.FName",
    "FActivity2Id.FNumber",
    "FActivity2Id.FName",
    "FActivity2Qty",
    "FActivity2UnitID.FNumber",
    "FActivity2UnitID.FName",
    "FOperUnitID.FNumber",
    "FOperUnitID.FName",
)

# Selections of the Kingdee route list columns. The values and labels are the
# account ones (ENG_Route metadata), translated in the Chinese PO file.
KINGDEE_PROCESS_TYPE_SELECTION = [
    ("M", "Material Route"),
    ("G", "Material Group Type"),
    ("C", "Generic Operation Set"),
]
KINGDEE_DOCUMENT_STATUS_SELECTION = [
    ("Z", "Temporary"),
    ("A", "Created"),
    ("B", "Under Review"),
    ("C", "Audited Route"),
    ("D", "Re-audited"),
]
KINGDEE_FORBID_STATUS_SELECTION = [
    ("A", "No"),
    ("B", "Yes"),
]
KINGDEE_REVIEW_STATE_SELECTION = [
    ("0", "All"),
    ("1", "Reviewed"),
    ("2", "Not Reviewed"),
]
KINGDEE_SEQ_TYPE_SELECTION = [
    ("M", "Main Sequence"),
    ("A", "Alternate Sequence"),
    ("P", "Parallel Sequence"),
]

# Main sequence (FSeqType): alternate and parallel sequences are not part of the
# linear flow the account runs and are left out.
MAIN_SEQUENCE = "M"

# The header of the price import only needs the number; everything else is on the
# line.
KINGDEE_PRICE_HEADER_FIELDS = ("FNumber",)

# One row per priced operation line. ``FProcessId.FNumber`` is the operation code
# the route node carries (on its template or on its own code).
KINGDEE_PRICE_ENTRY_FIELDS = (
    "FNumber",
    "FProcessId.FNumber",
    "FProcessId.FName",
    "FOperNumber",
    "F_GYGX_Price",
)

PRICE_FILTER = "F_GYGX_Price > 0"


class MesRoute(models.Model):
    """A process route of the account, mirrored onto the MES route."""

    _name = "mes.route"
    _inherit = ["mes.route", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = ROUTE_FORM_ID
    _kingdee_query_fields = (
        "FNumber",
        "FName",
        "FMATERIALID.FNumber",
        "FDocumentStatus",
        "FForbidStatus",
    )
    # The route code mirrors the account number: a route is imported under the
    # number the account gave it, so the console counts a mirrored route as one.
    _kingdee_number_field = "code"
    # The console counts a route as linked when its code is set: the code *is* the
    # account number, and the sync mixin's ``kingdee_number`` stays empty because
    # it is unique across the database while both accounts number their routes in
    # the same RT series.
    _kingdee_form_fields = {
        "ENG_Route": {"number": "code"},
    }
    # A route is imported and pushed: once loaded, the MES owns it and the account
    # receives what the users maintain here.
    _kingdee_inbound_only = False

    kingdee_material_code = fields.Char(
        string="Material Code", compute="_compute_kingdee_material",
        search="_search_kingdee_material_code")
    kingdee_material_name = fields.Char(
        string="Material Name", compute="_compute_kingdee_material",
        search="_search_kingdee_material_name")
    kingdee_material_count = fields.Integer(
        string="Materials", compute="_compute_kingdee_material")
    kingdee_material_spec = fields.Char(
        string="Specification", compute="_compute_kingdee_material",
        search="_search_kingdee_material_spec")

    @api.depends("product_ids.default_code", "product_ids.name",
                 "product_ids.material_specification",
                 "product_record_ids.product_code",
                 "product_record_ids.product_name",
                 "product_record_ids.material_specification")
    def _compute_kingdee_material(self):
        for route in self:
            products = route.product_ids
            route.kingdee_material_count = len(products)
            if len(products) == 1:
                product = products[0]
                route.kingdee_material_code = product.default_code or ""
                route.kingdee_material_name = product.name or ""
                route.kingdee_material_spec = getattr(
                    product, "material_specification", "") or ""
            elif not products:
                # The binding was removed from the product: fall back on the
                # latest persisted drawing-number record so the material of
                # the route stays visible after the unbind.
                record = route.product_record_ids[:1]
                if record:
                    route.kingdee_material_code = record.product_code or ""
                    route.kingdee_material_name = record.product_name or ""
                    route.kingdee_material_spec = record.material_specification or ""
                else:
                    route.kingdee_material_code = False
                    route.kingdee_material_name = False
                    route.kingdee_material_spec = False
            else:
                route.kingdee_material_code = False
                route.kingdee_material_name = False
                route.kingdee_material_spec = False

    @api.model
    def _search_kingdee_material_code(self, operator, value):
        return ["|",
                ("product_ids.default_code", operator, value),
                ("product_record_ids.product_code", operator, value)]

    @api.model
    def _search_kingdee_material_name(self, operator, value):
        return ["|",
                ("product_ids.name", operator, value),
                ("product_record_ids.product_name", operator, value)]

    @api.model
    def _search_kingdee_material_spec(self, operator, value):
        return ["|",
                ("product_ids.material_specification", operator, value),
                ("product_record_ids.material_specification", operator, value)]

    @api.model
    def _kingdee_route_group_category(self, code, company=None):
        """Mirrored material group category of an account route group number."""
        code = (code or "").strip()
        if not code:
            return self.env["product.category"]
        Category = self.env["product.category"].sudo()
        domain = [("kingdee_group_number", "=", code)]
        if company:
            domain += [("company_id", "in", [False, company.id])]
        category = Category.search(domain, limit=1)
        if not category:
            name_domain = [("name", "=like", code + "(%")]
            if company:
                name_domain += [("company_id", "in", [False, company.id])]
            category = Category.search(name_domain, limit=1)
        return category

    @api.model
    def _kingdee_route_header_display_values(self, header, company=None,
                                             product=None):
        """List columns of the account route header, ready to write."""
        header = header or {}
        group_code = (header.get("FRouteGroupId.FNumber") or "").strip()
        category = self._kingdee_route_group_category(group_code, company)
        if not category and product:
            category = product.categ_id
        process_type = (header.get("FProcessType") or "").strip()
        document_status = (header.get("FDocumentStatus") or "").strip()
        forbid_status = (header.get("FForbidStatus") or "").strip()
        review_state = (header.get("F_QNBG_Combo") or "").strip()
        return {
            "kingdee_process_type": process_type
            if process_type in dict(KINGDEE_PROCESS_TYPE_SELECTION) else False,
            "kingdee_document_status": document_status
            if document_status in dict(KINGDEE_DOCUMENT_STATUS_SELECTION) else False,
            "kingdee_forbid_status": forbid_status
            if forbid_status in dict(KINGDEE_FORBID_STATUS_SELECTION) else False,
            "kingdee_forbidden": forbid_status == "B",
            "kingdee_route_group_code": group_code or False,
            "kingdee_route_group": (
                header.get("FRouteGroupId.FName") or "").strip() or False,
            "kingdee_route_group_category_id": category.id or False,
            "kingdee_unit": (header.get("FUnitID.FName") or "").strip() or False,
            "kingdee_material_group": (
                header.get("FMaterialGroupId.FName") or "").strip() or False,
            "kingdee_review_state": review_state
            if review_state in dict(KINGDEE_REVIEW_STATE_SELECTION) else False,
        }

    # Kingdee list columns read from the route header: they mirror the account
    # values so the flat route list reads like the Kingdee outline list.
    kingdee_process_type = fields.Selection(
        KINGDEE_PROCESS_TYPE_SELECTION,
        string="Process Type",
        copy=False,
        readonly=True,
        help="Process type of the account route (FProcessType): material, "
             "material group or generic operation set.",
    )
    kingdee_document_status = fields.Selection(
        KINGDEE_DOCUMENT_STATUS_SELECTION,
        string="Document Status",
        copy=False,
        readonly=True,
        help="Document status of the account route (FDocumentStatus).",
    )
    kingdee_forbid_status = fields.Selection(
        KINGDEE_FORBID_STATUS_SELECTION,
        string="Disabled Status",
        copy=False,
        readonly=True,
        help="Disable status of the account route (FForbidStatus).",
    )
    kingdee_route_group_code = fields.Char(
        string="Route Group Code",
        copy=False,
        readonly=True,
        help="Group number of the account route (FRouteGroupId.FNumber).",
    )
    kingdee_route_group = fields.Char(
        string="Route Group",
        copy=False,
        readonly=True,
        help="Group name of the account route (FRouteGroupId.FName).",
    )
    kingdee_route_group_category_id = fields.Many2one(
        "product.category",
        string="Route Group Category",
        ondelete="set null",
        copy=False,
        readonly=True,
        help="Mirrored material group category of the route group, used by the "
             "route list group tree.",
    )
    kingdee_unit = fields.Char(
        string="Route Unit",
        copy=False,
        readonly=True,
        help="Unit name of the account route (FUnitID.FName).",
    )
    kingdee_material_group = fields.Char(
        string="Route Material Group",
        copy=False,
        readonly=True,
        help="Material group name of the account route (FMaterialGroupId.FName).",
    )
    kingdee_review_state = fields.Selection(
        KINGDEE_REVIEW_STATE_SELECTION,
        string="Review Status",
        copy=False,
        readonly=True,
        help="Review status of the account route (F_QNBG_Combo).",
    )

    x_flow_text = fields.Char(
        string="Flow", compute="_compute_x_flow_text",
        help="Operations of the route, in order, as the list shows them.")

    @api.depends("node_ids.name", "node_ids.sequence")
    def _compute_x_flow_text(self):
        for route in self:
            nodes = route.node_ids.sorted(lambda node: (node.sequence or 0, node.id))
            names = [node.name for node in nodes if node.name]
            route.x_flow_text = " → ".join(names[:10])

    kingdee_dirty = fields.Boolean(
        string="To Send to Kingdee",
        copy=False,
        readonly=True,
        help="The route changed here since its last successful push. The console "
             "sends the dirty routes and the ones whose push failed.",
    )
    kingdee_forbidden_by_archive = fields.Boolean(
        string="Disabled as Obsolete",
        copy=False,
        readonly=True,
        help="The route was disabled in Kingdee because it was marked obsolete "
             "here. Only such a route is enabled again when it is restored: a "
             "route the team disabled by hand stays disabled.",
    )

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Route number in the account: the number read back, else the code."""
        self.ensure_one()
        return (self.kingdee_number or self.code or "").strip()

    def _kingdee_mo_material(self):
        """Material code of the manufacturing order an override route serves."""
        self.ensure_one()
        if not self.is_mo_override:
            return ""
        return (self.mo_id.product_id.default_code or "").strip()

    def _kingdee_route_products(self):
        """Products the route is built for in the account.

        An MO override route is a copy of a standard route that may be bound to
        several materials: in Kingdee it is the one material of its manufacturing
        order that identifies it.
        """
        self.ensure_one()
        if self.is_mo_override:
            return self.mo_id.product_id
        return self.product_ids

    @api.model
    def _kingdee_find_record(self, number, form_id=None, data=None):
        """Route of the account number, the live one, inside one company.

        Several versions share the code: the active one is the route the account
        mirrors, a draft one is a version in preparation and an obsolete one is
        history. They are searched in that order, and a MO override never
        matches: it belongs to its manufacturing order, not to the account.
        """
        if not (number or "").strip():
            return self.browse()
        domain = self._kingdee_company_domain() + [
            ("code", "=", number.strip()),
            ("is_mo_override", "=", False),
        ]
        for state in ("active", "draft", "obsolete"):
            route = self.with_context(active_test=False).search(
                domain + [("state", "=", state)],
                order="version desc, id desc", limit=1)
            if route:
                return route
        return self.browse()

    @api.model
    def _kingdee_target_domain(self, form_id=None):
        """The console row of a route counts the standard routes only."""
        return [("is_mo_override", "=", False)]

    # ------------------------------------------------------------------
    # Outbound: the route maintained here goes back to the account
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_header(self, client, number=None):
        """Header of this route in the account, empty when it does not exist yet.

        The identity of a route (its material, its process type and its unit)
        belongs to the account: a save updates the operations and the prices,
        never the identity. Reading it first is what lets a generic route of the
        account (no material) be saved back unchanged. The effective window is
        read too: the account dates the version it keeps, and a push must not
        re-date it.
        """
        if number is None:
            number = self._kingdee_number()
        number = (number or "").strip()
        if not number:
            return {}
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID,
            ",".join(KINGDEE_ROUTE_HEADER_FIELDS),
            filter_string="FNumber = '%s'" % number.replace("'", "''"),
            page_size=1))
        return rows[0] if rows else {}

    def _kingdee_check_ready(self):
        """Refuse a route the account cannot take, before calling it."""
        self.ensure_one()
        if not self._kingdee_number():
            raise UserError(_("The route has no number to identify it in Kingdee."))
        if not self.node_ids:
            raise UserError(_(
                "The route has no operation: the account refuses an empty route."))

    def _kingdee_process_type(self, header=None):
        """Process type of the account route: ``M`` material, ``G`` group, ``C`` generic.

        The account types a route by what it is built for: a material
        (``FMATERIALID``), a material group (``FMaterialGroupId``) or a generic
        operation set (通用工序集, no material at all). The type of a bill the
        account already holds is kept, with one exception: a generic operation
        set binding no material becomes a material route when exactly one
        product with a material code is bound here, so a route first saved as
        generic is repaired on the next push. A route created from here is a
        material route when it is bound to exactly one product and a generic
        one otherwise.
        """
        self.ensure_one()
        header = header or {}
        existing = (header.get("FProcessType") or "").strip()
        if existing:
            if existing == "C" and not (
                    header.get("FMATERIALID.FNumber") or "").strip():
                products = self._kingdee_route_products()
                if len(products) == 1 \
                        and (products[0].default_code or "").strip():
                    return "M"
            return existing
        if self.is_mo_override:
            return "M" if self._kingdee_mo_material() else "C"
        return "M" if len(self.product_ids) == 1 else "C"

    def _kingdee_payload(self, client, number=None, header=None):
        """Save payload of the route.

        The account keeps one route per material, and also generic routes that
        bind no material (``FProcessType`` ``C`` 通用工序集 and ``G`` material
        group). The identity of a route (its type and its material) belongs to
        the account and is kept, with one exception:

        * a bill the account already holds keeps its type and its material,
          which is what lets a generic route be saved back unchanged; a generic
          operation set holding no material is upgraded to the material route
          (``M``) of the single product bound here when there is one;
        * a bill it does not hold yet is built for the one product bound here
          (``M``), or as a generic operation set when no product is bound
          (``C``). Several products cannot be turned into one account route and
          are refused.

        The effective window is the one maintained on the route
        (``date_start``/``date_end``). An empty date keeps the window the account
        already holds, then the one of the rate versions, so a route pushed before
        these fields existed is never re-dated by a push.
        """
        self.ensure_one()
        number = (number or self._kingdee_number()).strip()
        if not number:
            raise UserError(_(
                "%s has no Kingdee route number: the import did not link it.",
                self.display_name))
        header = self._kingdee_route_header(client, number) if header is None else (header or {})
        process_type = self._kingdee_process_type(header)
        material = (header.get("FMATERIALID.FNumber") or "").strip()
        products = self._kingdee_route_products()
        if not header and not material and len(products) > 1:
            raise UserError(_(
                "%(route)s is bound to %(count)s materials: a route created in "
                "Kingdee is built for one material, or for none of them when it is "
                "generic.") % {
                    "route": self.display_name, "count": len(products)})
        if process_type == "M" and not material:
            if len(products) != 1:
                raise UserError(_(
                    "%(route)s is not built for one material in Kingdee: bind one "
                    "product, or create the route as a generic one in the "
                    "account.") % {"route": self.display_name})
            material = (products[0].default_code or "").strip()
            if not material:
                raise UserError(_(
                    "%(route)s is bound to %(product)s, which has no material "
                    "code: the account cannot identify the material.") % {
                        "route": self.display_name,
                        "product": products[0].display_name})
        unit = ((header.get("FUnitID.FNumber") or "").strip()
                or client.get_setting("unit_number"))
        entries = self._kingdee_route_entries(client, number)
        workcenters = {
            line["code"]: line["workcenter"]
            for line in entries if line.get("workcenter")}
        prices = {line["code"]: line["price"] for line in entries}
        control_codes = {
            line["code"]: line.get("control_code", "")
            for line in entries if line.get("control_code")}
        period_start, period_end = self._kingdee_effective_period(header)
        values = {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or number).strip(),
            "FProcessType": process_type,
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
                    client, unit, material, workcenters, prices,
                    control_codes),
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
    def _kingdee_route_entries(self, client, number):
        """Operation lines of the account route, main sequence, in flow order.

        One query answers everything a push needs to know about the lines the
        account already holds: the operation code and its description, the piece
        price and the work center. The work center is kept as the account holds
        it, the price is what the account pays today (0 when it holds none).
        """
        if not number:
            return []
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID,
            ",".join(KINGDEE_ROUTE_ENTRY_FIELDS),
            filter_string="FNumber = '%s'" % number.replace("'", "''"),
            page_size=200))
        lines = self._kingdee_route_lines(rows)
        workcenters = {}
        for row in rows:
            operation = (row.get("FProcessId.FNumber") or "").strip()
            workcenter = (row.get("FWorkCenterId.FNumber") or "").strip()
            if operation and workcenter and operation not in workcenters:
                workcenters[operation] = workcenter
        for line in lines:
            line["workcenter"] = workcenters.get(line["code"], "")
        return lines

    @api.model
    def _kingdee_route_workcenters(self, client, number):
        """Work center of each account line, keyed by the operation code.

        Reusing the line's own work center keeps the account's planning intact; a
        line the account does not have yet falls back to the work center of the
        node (see ``_kingdee_node_workcenter``).
        """
        return {
            line["code"]: line["workcenter"]
            for line in self._kingdee_route_entries(client, number)
            if line.get("workcenter")}

    @api.model
    def _kingdee_node_workcenter(self, node, workcenters=None):
        """Kingdee work center of a node, and why it has none.

        Returns ``(number, reason)``. The number is looked for, in order, on:

        * the line the account already holds for the operation of the node
          (``workcenters``, keyed by operation code): the account's own planning
          stays untouched;
        * a work center linked on the node and belonging to the company of the
          route;
        * the operation template of the node.

        A work center of **another company** is reported as such instead of being
        read as "no work center": ``mrp.workcenter`` carries a multi-company rule,
        so a node linked to the work center of the other company looks empty to
        this one and a push would otherwise fail with a message that names nothing.
        """
        code = (node.code or "").strip()
        number = (workcenters or {}).get(code)
        if number:
            return number, ""
        company = node.route_id.company_id
        # Read through a sudoed node: the multi-company rule of ``mrp.workcenter``
        # would otherwise hide the work center of the other company, and the node
        # would look as if it had none at all.
        linked = node.sudo().workcenter_ids
        own = foreign = self.env["mrp.workcenter"]
        for workcenter in linked:
            if company and workcenter.company_id and workcenter.company_id != company:
                foreign |= workcenter
            else:
                own |= workcenter
        for workcenter in own:
            number = (workcenter.kingdee_workcenter_number or "").strip()
            if number:
                return number, ""
        template = node.sudo().template_id
        if template:
            number = (template.kingdee_workcenter_number or "").strip()
            if number:
                return number, ""
        if foreign:
            return "", _(
                "it is linked to %(workcenters)s, which belong(s) to another company "
                "and are not visible to %(company)s",
                workcenters=", ".join(foreign.mapped("display_name")),
                company=company.name or _("this company"))
        if own:
            return "", _(
                "its work center(s) %s carry no Kingdee work center number",
                ", ".join(own.mapped("display_name")))
        if template:
            return "", _(
                "it has no work center and its operation %s has no Kingdee work "
                "center number", template.display_name)
        return "", _("it has no work center")

    def _kingdee_line_price(self, node, account_price=0.0):
        """Piece price written on the account line of ``node``.

        Zero on the node means "no price maintained here", not "the price is
        zero": the rate the account already pays stays, otherwise a version
        created without a price would erase the piece rate of the payroll.
        """
        price = float(node.piece_unit_price or 0.0)
        if price <= 0.0 and account_price:
            return float(account_price)
        return price

    def _kingdee_missing_workcenters(self, workcenters=None):
        """Lines of the route whose work center the account cannot be told."""
        missing = []
        for node in self.node_ids.sorted(key=lambda item: (item.sequence, item.id)):
            number, reason = self._kingdee_node_workcenter(node, workcenters)
            if not number:
                missing.append("%s (%s): %s" % (
                    node.display_name, (node.code or "").strip(), reason))
        return missing

    def _kingdee_check_workcenters(self, workcenters=None):
        """Refuse a route whose lines cannot name a work center, before any call."""
        missing = self._kingdee_missing_workcenters(workcenters)
        if not missing:
            return
        raise UserError(_(
            "The account needs a work center on every line of a normal production "
            "route and %(route)s cannot name one for:\n%(lines)s\n\n"
            "Link a work center of the route's company carrying a Kingdee work "
            "center number on the node, or fill the Kingdee work center of the "
            "operation.") % {
                "route": self.display_name, "lines": "\n".join(missing)})

    def _kingdee_expected_control_code(self, client, existing_code="", node=None):
        """Control code to write on a pushed route line.

        The code set on the operation node wins; otherwise an explicitly
        configured account/Settings value overrides every line. While neither
        is set, an existing Kingdee line keeps the code it already holds and a
        new line takes the integration default (OCC000003, Inspection Exempt +
        Report + Rework).
        """
        if node is not None:
            node_code = (node.kingdee_opt_ctrl_code or "").strip()
            if node_code and node_code != "account":
                return node_code
        explicit = client.get_configured_setting("route_opt_ctrl_code")
        if explicit:
            return explicit
        if existing_code:
            return existing_code
        return client.get_setting("route_opt_ctrl_code") or "OCC000003"

    def _kingdee_save_lines(self, client, unit, material, workcenters=None,
                            prices=None, control_codes=None):
        """The operation lines of the route, in flow order, with their price.

        The price of a line is the piece unit price of its node: the value the
        account holds on the operation line is the one the MES core pays on the
        node (``mes.route.node.piece_unit_price``). A node without a price keeps
        the one the account holds (see ``_kingdee_line_price``). The control code
        follows ``_kingdee_expected_control_code``.
        """
        self._kingdee_check_workcenters(workcenters)
        org = client.get_default_org("create")
        nodes = self.node_ids.sorted(key=lambda node: (node.sequence, node.id))
        lines = []
        for node in nodes:
            code = (node.code or "").strip()
            operation = node.template_id
            if not code:
                raise UserError(_(
                    "An operation of %s has no Kingdee code (node code).",
                    self.display_name))
            workcenter = self._kingdee_node_workcenter(node, workcenters)[0]
            control_code = self._kingdee_expected_control_code(
                client, (control_codes or {}).get(code, ""), node)
            lines.append({
                "FProcessId": {"FNumber": code},
                "FWorkCenterId": {"FNumber": workcenter},
                "FOperDescription": (node.name or operation.name or code)[:50],
                "FOptCtrlCodeId": {"FNumber": control_code},
                "FOperUnitID": {"FNumber": unit},
                "FKeyOper": "S",
                "FSplitMinWorkTimeUnit": "20",
                "FIterationMinTimeUnit": "20",
                "FProOrgId": {"FNumber": org},
                "FScheduleTime": "A",
                "FScanFeatureCode": "N",
                "FSelMoType": "A",
                "FWorkTimeColect": "C",
                "F_GYGX_Price": self._kingdee_line_price(
                    node, (prices or {}).get(code) or 0.0),
            })
        return lines

    @api.model
    def _kingdee_route_date(self, value):
        """Date of a Kingdee timestamp, ``False`` when it is the open end.

        The account writes ``9999-12-31`` on a route with no expiry. That is not a
        date a user maintains: it reads as an empty expiration here and is written
        back as the open date on the next push.
        """
        text = str(value or "").strip()[:10]
        if not text:
            return False
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return False
        return False if parsed.year >= 9999 else parsed

    def _kingdee_effective_period(self, header=None):
        """Effective window written on the account route version.

        The dates maintained on the route win. An empty one falls back to the
        window the account already holds, then to the rate versions of the nodes:
        a route pushed before these fields existed keeps the window it was given,
        and a new route is dated the way it always was.
        """
        fallback_start, fallback_end = self._kingdee_price_period(header)
        start = self.date_start or fallback_start
        end = self.date_end or fallback_end
        if start and end and end < start:
            raise UserError(_(
                "The expiration date of %(route)s (%(end)s) is before its effective "
                "date (%(start)s).") % {
                    "route": self.display_name, "end": end, "start": start})
        return start, end

    def _kingdee_price_period(self, header=None):
        """Effective window written on the account route version.

        The account dates the route version, the MES dates the rate version of
        every node (``mes.node.rate``). The route gets the shared window of the
        versions in force today; when the nodes disagree, or none is priced, the
        route stays open from today, never truncated by a guess.

        A bill the account already holds keeps its own window: pushing new
        operations must not re-date a route the account has been running since
        long, and its dates are what the account keys the version on.
        """
        existing_start = str((header or {}).get("FEFFECTDATE") or "").strip()[:10]
        existing_end = str((header or {}).get("FExpireDate") or "").strip()[:10]
        if existing_start and existing_end:
            return self._kingdee_iso_date(existing_start), self._kingdee_iso_date(
                existing_end)
        open_end = date(9999, 12, 31)
        today = fields.Date.context_today(self)
        Rate = self.env["mes.node.rate"].sudo()
        windows = set()
        for node in self.node_ids:
            if node.piece_unit_price <= 0.0:
                continue
            rate = Rate._rate_for(node, today)
            if rate:
                windows.add((rate.date_start, rate.date_end or open_end))
        if len(windows) == 1:
            return windows.pop()
        return today, open_end

    @api.model
    def _kingdee_iso_date(self, value):
        """The date part of a Kingdee timestamp (``2023-05-09T00:00:00``)."""
        try:
            return date.fromisoformat(str(value)[:10])
        except (TypeError, ValueError):
            return fields.Date.context_today(self)

    @api.model
    def _kingdee_operations_known(self, client, codes):
        """Codes of ``codes`` the account already holds as operations."""
        if not codes:
            return set()
        known = set()
        for row in client.iter_bill_query(
                "ENG_Process", "FNumber",
                filter_string="FNumber in (%s)" % ",".join(
                    "'%s'" % code.replace("'", "''") for code in sorted(codes)),
                page_size=200):
            number = (row.get("FNumber") or "").strip()
            if number in codes:
                known.add(number)
        return known

    def _kingdee_create_operations(self, codes):
        """Create the operations of ``codes`` the account does not hold.

        Returns a line per operation it could not create, saying why: a node with
        no template, a template of another company (its own save goes to that
        company's account, not to the one of the route) and the answer of the
        account itself. A created operation is submitted and audited: a route
        line only resolves an operation the account has approved.
        """
        nodes = self.node_ids.filtered(
            lambda node: (node.code or "").strip() in codes)
        reported = []
        done = set()
        for node in nodes:
            code = (node.code or "").strip()
            if code in done:
                continue
            done.add(code)
            template = node.template_id
            if not template:
                reported.append(_("%(code)s: the node has no operation template.",
                                  code=code))
                continue
            if template.company_id and template.company_id != self.company_id:
                reported.append(_(
                    "%(code)s (%(name)s) belongs to %(template_company)s while the "
                    "route belongs to %(route_company)s: its account is a different "
                    "one", code=code, name=template.display_name,
                    template_company=template.company_id.display_name,
                    route_company=self.company_id.display_name))
                continue
            try:
                template.action_kingdee_save()
            except Exception as error:  # noqa: BLE001 - reported with the route
                reported.append("%s: %s" % (code, error))
                continue
            # The save of a template reports a refusal of the account on the
            # template instead of raising, so its state is what says whether the
            # operation really exists now.
            if template.kingdee_sync_state in KINGDEE_PENDING_STATES:
                reported.append("%s: %s" % (
                    code, template.kingdee_sync_message or ""))
                continue
            if template.kingdee_sync_state != "audited":
                try:
                    template.action_kingdee_audit()
                except Exception as error:  # noqa: BLE001 - reported with the route
                    reported.append("%s: %s" % (code, error))
                    continue
                if template.kingdee_sync_state != "audited":
                    reported.append("%s: %s" % (
                        code, template.kingdee_sync_message or ""))
        return reported

    def _kingdee_ensure_operations(self, client):
        """Make sure every operation of this route exists in the route's account.

        Kingdee saves a line whose operation it does not know *without* the
        operation: the route keeps a description and a price but no operation, and
        no production order can be scheduled on it. The operations are therefore
        created first and the account is read back: a route is only sent when all
        of them resolve.
        """
        codes = {
            (node.code or "").strip() for node in self.node_ids
            if (node.code or "").strip()}
        if not codes:
            return
        missing = codes - self._kingdee_operations_known(client, codes)
        if not missing:
            return
        reported = self._kingdee_create_operations(missing)
        missing = codes - self._kingdee_operations_known(client, codes)
        if not missing:
            return
        raise UserError(_(
            "Kingdee does not know these operations of %(route)s: %(codes)s. A line "
            "without its operation is saved without one and cannot be scheduled, so "
            "the route was not sent. %(reasons)s") % {
                "route": self.display_name,
                "codes": ", ".join(sorted(missing)),
                "reasons": "; ".join(reported) or ""})

    def _kingdee_route_matches(self, entries, client=None):
        """Whether the account already holds the operations and prices of this route.

        A version created here is usually a copy of the one the account runs: the
        operations, their order, their prices and their control codes are the
        same. Sending it would un-audit an audited route for no change at all, so
        a version that matches the account is not sent.
        """
        client = client or self.env["sn.wsd.kingdee.client"].with_company(
            self.company_id)
        nodes = self.node_ids.sorted(key=lambda node: (node.sequence, node.id))
        if len(nodes) != len(entries):
            return False
        for node, entry in zip(nodes, entries):
            if (node.code or "").strip() != entry["code"]:
                return False
            description = (node.name or node.template_id.name or node.code or "")[:50]
            if description.strip() != entry["description"]:
                return False
            if round(self._kingdee_line_price(node, entry["price"])
                     - float(entry["price"] or 0.0), 5) != 0.0:
                return False
            existing_code = (entry.get("control_code") or "").strip()
            expected_code = self._kingdee_expected_control_code(
                client, existing_code, node)
            if expected_code != existing_code:
                return False
            expected_workcenter, _reason = self._kingdee_node_workcenter(node)
            account_workcenter = (entry.get("workcenter") or "").strip()
            if expected_workcenter and account_workcenter \
                    and expected_workcenter != account_workcenter:
                return False
        return True

    def _kingdee_route_header_matches(self, header):
        """Whether local header fields agree with the account route."""
        account_type = (header.get("FProcessType") or "").strip()
        if account_type and account_type != self._kingdee_process_type(header):
            return False
        if not (header.get("FMATERIALID.FNumber") or "").strip():
            products = self._kingdee_route_products()
            expected_material = (
                (products[0].default_code or "").strip()
                if len(products) == 1 else "")
            if expected_material \
                    and self._kingdee_process_type(header) == "M":
                return False
        account_name = (header.get("FName") or "").strip()
        if account_name and (self.name or "").strip() != account_name:
            return False
        if self.date_start and self.date_start != self._kingdee_route_date(
                header.get("FEFFECTDATE")):
            return False
        if self.date_end and self.date_end != self._kingdee_route_date(
                header.get("FExpireDate")):
            return False
        return True

    def _kingdee_route_content_matches(self, client, number, header):
        """Compare all route content that the outbound payload can change."""
        return (self._kingdee_route_header_matches(header)
                and self._kingdee_route_matches(
                    self._kingdee_route_entries(client, number), client))

    def _kingdee_save_number(self, client):
        """Number the route in the account, allocating one when it carries none.

        A route created here carries an ``RT`` number of its company's series, but
        a code typed by hand (``SMT01``) is not a number of the account. A push
        over such a route takes the account route of its material when there is
        one, otherwise the next ``RT`` number, exactly the way the console push
        allocates one; the code then mirrors the number, as the import does.
        """
        self.ensure_one()
        number = self._kingdee_number()
        if not number or re.match(r"^RT\d+$", number) or self.is_mo_override:
            return number
        if self._kingdee_route_header(client, number):
            return number
        products = self._kingdee_route_products()
        material = ((products[0].default_code or "").strip()
                    if len(products) == 1 else "")
        allocated = (self._kingdee_account_route_number(client, material)
                     if material else "")
        if not allocated:
            highest = self._kingdee_max_route_number(client)
            while True:
                highest += 1
                allocated = "RT%06d" % highest
                taken = self.with_context(active_test=False).search_count([
                    ("code", "=", allocated),
                    ("company_id", "=", self.company_id.id),
                    ("id", "!=", self.id),
                ])
                if not taken:
                    break
        self.with_context(sn_kingdee_syncing=True).write({"code": allocated})
        return allocated

    def _kingdee_save_record(self):
        """Save this version to the account, un-auditing it only when needed.

        Three rules keep the push harmless for the route the account runs:

        * a version whose header (name and effective window), operations, order
          and prices already match the account is not sent at all: a new version
          is usually a copy of the live one, and un-auditing an audited route
          for nothing would be a change to the account made by a button that has
          nothing to say;
        * only an audited bill (``C``) is un-audited before the save; ``D``
          (re-audited) and ``A`` are editable and the account refuses to un-audit
          them ("the data is not submitted or audited");
        * when the save is then refused (the bill is open in another Kingdee
          session), the bill is submitted and audited again, so a refused push
          never leaves an audited route un-audited.
        """
        client = self.env[CLIENT_MODEL]
        number = self._kingdee_save_number(client)
        header = self._kingdee_route_header(client, number) if number else {}
        entries = self._kingdee_route_entries(client, number) if header else []
        if header and self._kingdee_route_header_matches(header) \
                and self._kingdee_route_matches(entries, client):
            self._kingdee_mark_done(
                self._kingdee_sync_state(header),
                _("Kingdee already holds the same route content: status "
                  "refreshed without saving."),
                number=number)
            return None
        audited = (header.get("FDocumentStatus") or "").strip() == "C"
        # The work centers first: a line without one is refused by the account, and
        # checking it here keeps a push that cannot succeed from un-auditing the
        # route the plant runs.
        self._kingdee_check_workcenters({
            entry["code"]: entry["workcenter"]
            for entry in entries if entry.get("workcenter")})
        # The operations next: a line Kingdee cannot resolve is saved without its
        # operation, and un-auditing a route for a payload that must not be sent
        # would be the very damage this push has to avoid.
        self._kingdee_ensure_operations(client)
        if audited:
            client.bill_action(
                "UnAudit", ROUTE_FORM_ID, numbers=[number], res_record=self)
        try:
            result = super()._kingdee_save_record()
            self._kingdee_route_submit(client, self, number)
        except Exception:
            if audited:
                self._kingdee_route_restore(client, number)
            raise
        return result

    @api.model
    def _kingdee_route_submit(self, client, route, number):
        """Submit a route the save left editable, when the account allows it.

        The account approves a route only once it is submitted, but submitting is
        also what starts the approval workflow of the account when it binds one
        (流程模板 工艺路线审核). An instance started through the WebAPI cannot resolve
        its initiator, it hangs with "参与人变量维度解析不到参与人:发起人", and the bill
        then refuses the audit **and** the un-audit of the API
        ("不支持通过WebAPI接口进行传统审批"). The switch of the account keeps the push
        on the Save: the user submits and audits the route in Kingdee, which is
        where an initiator exists, and the pull reads the audit back here.
        """
        after = route._kingdee_route_header(client, number)
        status = (after.get("FDocumentStatus") or "").strip()
        state = route._kingdee_sync_state(after)
        # Read as superuser: the account carries the API secret, so it is readable
        # by the administrators only (``base.group_system``), and a user who pushes
        # a route must not be refused. Only the account wide submit switch leaves
        # this lookup, never the credentials; ``_for_company()`` still restricts the
        # result to the companies of the route.
        account = self.env["sn.wsd.kingdee.account"].sudo()._for_company(
            route.company_id)
        if status in ("A", "D") and account and account.route_submit_after_save:
            client.bill_action(
                "Submit", ROUTE_FORM_ID, numbers=[number], res_record=route)
            state = "submitted"
        route._kingdee_mark_done(
            state,
            _("Saved and submitted to Kingdee.") if state == "submitted"
            else _("Saved to Kingdee."),
            number=number)
        return state

    def _kingdee_route_restore(self, client, number):
        """Put an audited route back to audited after a refused save.

        The un-audit runs before the save and the account keeps no transaction of
        ours: without this, a save refused by the account (a user holds the bill
        open) would leave a route the plant has been running un-audited. An audit
        that fails still leaves the bill submitted, which the account shows and a
        user can approve.

        A route bound to a workflow instance is never restored through the API:
        the account refuses the traditional approval there, and the un-audit that
        precedes the save fails before this is reached (see
        ``_kingdee_route_submit``).
        """
        try:
            client.bill_action(
                "Submit", ROUTE_FORM_ID, numbers=[number], res_record=self)
            client.bill_action(
                "Audit", ROUTE_FORM_ID, numbers=[number], res_record=self)
        except Exception as error:  # noqa: BLE001 - the save error is what the user needs
            _logger.warning(
                "Unable to restore the audit state of Kingdee route %s: %s",
                number, error)

    def action_kingdee_pull(self):
        """Refresh a version from the account, its audit state included.

        The generic refresh marks the record ``saved``, which is enough for a
        master data but not for a version: a route is activated here only once
        the account has audited it, so the state follows the document status of
        the bill (``C`` audited, ``B`` submitted, anything else saved). That is
        what lets a version pushed and approved in Kingdee be activated here.
        """
        def worker(record):
            client = record.env[CLIENT_MODEL]
            number = record._kingdee_number()
            if not number:
                raise UserError(_(
                    "The route has no number to identify it in Kingdee."))
            header = record._kingdee_route_header(client, number)
            if not header:
                raise UserError(_("Kingdee does not hold the route %s.", number))
            record._kingdee_mark_done(
                record._kingdee_sync_state(header),
                _("Refreshed from Kingdee."),
                number=number,
                master_id=header.get("FID"),
                name=(header.get("FName") or "").strip() or None)
            # The effective window follows the account too: it is the value the
            # account keys the version on, not a copy maintained on both sides.
            record.with_context(sn_kingdee_syncing=True).write({
                "date_start": record._kingdee_route_date(header.get("FEFFECTDATE")),
                "date_end": record._kingdee_route_date(header.get("FExpireDate")),
            })
            record.with_context(sn_kingdee_syncing=True).write(
                record._kingdee_route_header_display_values(
                    header,
                    company=record.company_id,
                    product=record.product_ids[:1] or None))

        return self._kingdee_run(_("Refresh from Kingdee"), worker)

    def _kingdee_mark_done(self, state, message, number=None, master_id=None,
                           name=None):
        result = super()._kingdee_mark_done(
            state, message, number=number, master_id=master_id, name=name)
        self.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": False})
        return result

    def _kingdee_mark_visibility(self, forbidden, by_archive=False):
        super()._kingdee_mark_visibility(forbidden, by_archive=by_archive)
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_forbid_status": "B" if forbidden else "A",
        })

    def _kingdee_route_watched(self, vals):
        """Fields whose change makes the route pending again."""
        watched = {"name", "code", "version", "product_ids",
                   "default_track_mode", "date_start", "date_end",
                   "node_ids", "edge_ids"}
        return bool(watched & set(vals))

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get("sn_kingdee_syncing"):
            if self._kingdee_route_watched(vals):
                self.with_context(sn_kingdee_syncing=True).write(
                    {"kingdee_dirty": True})
            if "state" in vals:
                # Obsolete here is disabled in the account, and a restored route
                # is enabled there again (FForbidStatus), once the write commits.
                self._kingdee_defer_route_visibility()
        return result

    # ------------------------------------------------------------------
    # Obsolete routes: the disable state of the account
    # ------------------------------------------------------------------
    def _kingdee_visibility_target(self):
        """Operation matching the state of the route in the account.

        The versions of a route share its code, which is the account number: an
        old version obsoleted by the activation of the next one must not disable
        the number the new version lives on. The account route is disabled only
        when no version of the code is still active or in preparation, and
        enabled again when a route this module disabled comes back.
        """
        self.ensure_one()
        if self.is_mo_override or not (self.code or "").strip():
            return None
        alive = self.search_count([
            ("code", "=", self.code),
            ("company_id", "=", self.company_id.id),
            ("is_mo_override", "=", False),
            ("state", "in", ("active", "draft")),
        ])
        if not alive:
            return "Forbid"
        return "Enable" if self.kingdee_forbidden_by_archive else None

    def _kingdee_apply_visibility(self, api_name, by_archive=False):
        """Disable or enable the route in the account, by its code.

        A route is identified in the account by its code (``kingdee_number``
        stays empty, see ``_kingdee_number_field``), so the generic operation is
        run on the code.
        """
        self.ensure_one()
        number = (self.code or "").strip()
        if not number:
            raise UserError(_(
                "The record has no Kingdee number: it does not exist in the account yet."))
        current = self._kingdee_read_forbidden(number)
        if current is None:
            raise UserError(_(
                "Kingdee does not hold %(number)s: there is nothing to %(action)s.") % {
                    "number": number,
                    "action": _("disable") if api_name == "Forbid" else _("enable"),
                })
        forbidden = api_name == "Forbid"
        if current != forbidden:
            self.env[CLIENT_MODEL].bill_action(
                api_name, ROUTE_FORM_ID, numbers=[number], res_record=self)
        self._kingdee_mark_visibility(forbidden, by_archive=by_archive)
        # The other versions of the code are the same account route.
        siblings = self.search([
            ("id", "!=", self.id),
            ("code", "=", self.code),
            ("company_id", "=", self.company_id.id),
            ("is_mo_override", "=", False),
        ])
        if siblings:
            siblings.with_context(sn_kingdee_syncing=True).write({
                "kingdee_forbidden": forbidden,
                "kingdee_forbid_status": "B" if forbidden else "A",
                "kingdee_forbidden_by_archive": bool(by_archive) and forbidden,
            })
        return current != forbidden

    def _kingdee_defer_route_visibility(self):
        """Align the disable state of the account once the transaction commits."""
        routes = self.filtered(
            lambda route: not route.is_mo_override and (route.code or "").strip()
            and route.code.startswith("RT")
            and not route._kingdee_sync_disabled())
        if not routes:
            return False
        ids = routes.ids
        registry = self.env.registry

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    for route in env["mes.route"].browse(ids).exists():
                        route = route.with_company(route.company_id)
                        if not route.env[CLIENT_MODEL].is_enabled():
                            continue
                        target = route._kingdee_visibility_target()
                        if not target:
                            continue
                        route = route.with_context(sn_kingdee_syncing=True)
                        try:
                            with cr.savepoint():
                                route._kingdee_apply_visibility(
                                    target, by_archive=target == "Forbid")
                        except Exception as error:  # noqa: BLE001 - one route must not stop the batch
                            _logger.warning("Kingdee %s failed for %s: %s",
                                            target, route.display_name, error)
                            with cr.savepoint():
                                route._kingdee_mark_failed(str(error))
            except Exception:  # noqa: BLE001 - never break the caller
                _logger.exception("Deferred Kingdee route disable failed for %s", ids)

        self.env.cr.postcommit.add(_run)
        return True

    # ------------------------------------------------------------------
    # Push
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_account_route_number(self, client, material):
        """The account route already built for a material, when there is exactly one."""
        rows = list(client.iter_bill_query(
            ROUTE_FORM_ID, "FNumber",
            filter_string="FMATERIALID.FNumber = '%s'" % material.replace("'", "''"),
            page_size=5))
        numbers = [(row.get("FNumber") or "").strip() for row in rows]
        numbers = [number for number in numbers if number]
        if len(numbers) > 1:
            raise UserError(_(
                "The account holds %(count)s routes for material %(material)s: "
                "link one of them to the route before pushing.") % {
                    "count": len(numbers), "material": material})
        return numbers[0] if numbers else ""

    @api.model
    def _kingdee_material_class(self, client, material):
        """Business class of the material in this account (None when absent).

        ``FErpClsID``: 1 purchased, 2 self-made, 3 outsourced. A route is only born
        for the two last ones.
        """
        if not material:
            return None
        rows = list(client.iter_bill_query(
            "BD_MATERIAL", "FNumber,FErpClsID",
            filter_string="FNumber = '%s'" % material.replace("'", "''"),
            page_size=1))
        if not rows:
            return None
        return (rows[0].get("FErpClsID") or "").strip()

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

    def _kingdee_save_mo_override(self, activate=False):
        """Save an MO-specific route in Kingdee (create or update).

        ``activate=False`` (creation) keeps the account route editable so the
        user can adjust its operations in the designer and save the changes on
        the next sync. ``activate=True`` (before the manufacturing order is
        sent) submits and audits the route, which is what the account requires
        for a production order to reference it.
        """
        self.ensure_one()
        if not self.is_mo_override:
            raise UserError(_(
                "%s is not a manufacturing order route.") % self.display_name)
        route = self.with_company(self.company_id)
        client = self.env[CLIENT_MODEL].with_company(route.company_id)
        if route._kingdee_sync_disabled():
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account of "
                "%(company)s. Enable it in Settings > Kingdee > Accounts before "
                "synchronizing.",
                company=route.company_id.display_name,
            ))
        if not client.is_enabled():
            raise UserError(_(
                "The Kingdee account of %s is not enabled.") % route.company_id.display_name)
        number = (route.code or "").strip() or (route.kingdee_number or "").strip()
        if not number:
            raise UserError(_(
                "%s has no number to identify it in Kingdee.") % route.display_name)
        header = route._kingdee_route_header(client, number)
        status = (header.get("FDocumentStatus") or "").strip()
        matches = bool(header) and route._kingdee_route_content_matches(
            client, number, header)
        if matches and not activate:
            route._kingdee_mark_done(
                route._kingdee_sync_state(header),
                _("Kingdee already holds the same route content: status refreshed "
                  "without saving."),
                number=number, master_id=header.get("FID"),
                name=(header.get("FName") or "").strip() or None)
            return number
        if not matches:
            if status == "B":
                raise UserError(_(
                    "%(route)s is submitted in Kingdee: withdraw it in Kingdee before "
                    "pushing.") % {"route": route.display_name})
            if status == "C":
                raise UserError(_(
                    "%(route)s is audited in Kingdee: un-audit it in Kingdee before "
                    "pushing.") % {"route": route.display_name})
            material = route._kingdee_mo_material()
            if not material:
                raise UserError(_(
                    "The product of the manufacturing order of %s has no material "
                    "code: Kingdee cannot identify the material.") % route.display_name)
            if not header:
                erp_class = route._kingdee_material_class(client, material)
                if erp_class is None:
                    raise UserError(_(
                        "The material %(material)s is not in the Kingdee account of "
                        "%(company)s.") % {
                            "material": material,
                            "company": route.company_id.display_name})
                if erp_class not in ("2", "3"):
                    raise UserError(_(
                        "The material %s is not manufactured: Kingdee builds no route "
                        "for a purchased item.") % material)
            try:
                with self.env.cr.savepoint():
                    payload = route._kingdee_payload(
                        client, number=number, header=header)
                    route._kingdee_ensure_operations(client)
                    client.save(ROUTE_FORM_ID, payload, res_record=route)
                    saved = route._kingdee_route_header(client, number)
                    if material and not (
                            saved.get("FMATERIALID.FNumber") or "").strip():
                        client.bill_action(
                            "Delete", ROUTE_FORM_ID, numbers=[number], res_record=route)
                        raise UserError(_(
                            "Kingdee saved %s without its material and the route was "
                            "removed again.") % number)
                    if not activate:
                        route._kingdee_route_submit(client, route, number)
            except Exception as error:  # noqa: BLE001 - reported on the route
                route._kingdee_mark_failed(error)
                raise
        if not activate:
            route.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": False})
            return number
        try:
            with self.env.cr.savepoint():
                saved = route._kingdee_route_header(client, number)
                status = (saved.get("FDocumentStatus") or "").strip()
                if status in ("A", "D"):
                    client.bill_action(
                        "Submit", ROUTE_FORM_ID, numbers=[number], res_record=route)
                if status != "C":
                    try:
                        client.bill_action(
                            "Audit", ROUTE_FORM_ID, numbers=[number], res_record=route)
                    except UserError as error:
                        if not any(token in str(error) for token in (
                                "无需再审", "已经审核")):
                            raise
                saved = route._kingdee_route_header(client, number)
                state = route._kingdee_sync_state(saved)
                if state != "audited":
                    raise UserError(_(
                        "Kingdee did not audit the process route %(number)s.",
                    ) % {"number": number})
                route._kingdee_mark_done(
                    state, _("Saved and audited in Kingdee."),
                    number=number, master_id=saved.get("FID"),
                    name=(saved.get("FName") or "").strip() or None)
        except Exception as error:  # noqa: BLE001 - reported on the route
            route._kingdee_mark_failed(error)
            raise
        route.with_context(sn_kingdee_syncing=True).write({"kingdee_dirty": False})
        return number

    @api.model
    def _kingdee_push_routes(self, filter_string="", limit=0, dry_run=False):
        """Send the routes changed here, and the ones whose push failed."""
        domain = [
            ("is_mo_override", "=", False),
            ("state", "!=", "obsolete"),
            ("code", "=like", "RT%"),
            "|",
            ("kingdee_dirty", "=", True),
            ("kingdee_sync_state", "in", list(KINGDEE_PENDING_STATES)),
        ]
        selected = self.env.context.get("sn_kingdee_route_ids")
        if selected:
            # The list action: only the rows the user ticked, whatever their state.
            routes = self.browse(selected).exists().filtered(
                lambda route: not route.is_mo_override)
        else:
            routes = self.search(domain, limit=limit or 20, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s route(s) to send.") % len(routes))
        if not routes:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every route is already in sync."))
        sent = created = failed = skipped = 0
        errors = []
        next_number = {}
        for route in routes:
            # The account of the route's company, never another one: a Save with the
            # credentials of the wrong data centre creates a route there. The route
            # itself is read in that company too, so the work centers of the other
            # company are not mistaken for the ones it may use.
            route = route.with_company(route.company_id)
            client = self.env[CLIENT_MODEL].with_company(route.company_id)
            try:
                with self.env.cr.savepoint():
                    from_code = bool(re.match(
                        r"^RT\d+$", (route.code or "").strip()))
                    # The code *is* the account number: a route imported from the
                    # account carries it, whether or not it is an RT number, and a
                    # push updates that bill instead of creating a second one.
                    number = (route.code or "").strip()
                    if not number:
                        number = (route.kingdee_number or "").strip()
                    header = route._kingdee_route_header(client, number) if number else {}
                    status = (header.get("FDocumentStatus") or "").strip()
                    if header and route._kingdee_route_content_matches(
                            client, number, header):
                        route._kingdee_mark_done(
                            route._kingdee_sync_state(header),
                            _("Kingdee already holds the same route content: "
                              "status refreshed without saving."),
                            number=number,
                            master_id=header.get("FID"),
                            name=(header.get("FName") or "").strip() or None)
                        skipped += 1
                        continue
                    if status == "B":
                        route.with_context(sn_kingdee_syncing=True).write({
                            "kingdee_sync_state": "submitted",
                            "kingdee_dirty": False,
                        })
                        skipped += 1
                        errors.append("%s: %s" % (route.code, _(
                            "the route is submitted in the account: withdraw it in "
                            "Kingdee before pushing")))
                        continue
                    if status == "C":
                        # An audited route cannot be changed through the API: the
                        # account links it to a workflow instance and refuses the
                        # un-audit, so it is reported instead of tried. ``D``
                        # (re-audited) is *not* audited and stays pushable.
                        skipped += 1
                        errors.append("%s: %s" % (route.code, _(
                            "the route is audited in the account: un-audit it in "
                            "Kingdee before pushing")))
                        continue
                    process_type = route._kingdee_process_type(header)
                    material = (header.get("FMATERIALID.FNumber") or "").strip()
                    products = route.product_ids
                    if not header and not material and len(products) > 1:
                        skipped += 1
                        errors.append("%s: %s" % (route.code, _(
                            "a route bound to several materials cannot be created "
                            "in Kingdee: bind at most one")))
                        continue
                    if process_type == "M" and not material:
                        if len(products) != 1:
                            skipped += 1
                            errors.append("%s: %s" % (route.code, _(
                                "a material route needs exactly one product")))
                            continue
                        material = (products[0].default_code or "").strip()
                        if not material:
                            skipped += 1
                            errors.append("%s: %s" % (route.code, _(
                                "the product %s has no material code")
                                % products[0].display_name))
                            continue
                    if not header and material:
                        # The account has no route for it: create one, but only when
                        # the account builds the material (a purchased item carries
                        # no route).
                        erp_class = route._kingdee_material_class(client, material)
                        if erp_class is None:
                            skipped += 1
                            errors.append("%s: %s" % (route.code, _(
                                "the material %s is not in the account of this "
                                "company") % material))
                            continue
                        if erp_class not in ("2", "3"):
                            skipped += 1
                            errors.append("%s: %s" % (route.code, _(
                                "the material is not manufactured: the account "
                                "builds no route for a purchased item")))
                            continue
                    if not header and not from_code and number:
                        # A number the MES built itself: the account does not hold
                        # it, so the route is created under the next RT number.
                        number = ""
                    if not header and not number:
                        # A route the MES numbered itself: a material route takes
                        # the account route of its material when there is one, and
                        # both take the next RT number otherwise. A generic route
                        # has no material to look the account up with, so it always
                        # takes a new number.
                        if material:
                            number = route._kingdee_account_route_number(
                                client, material)
                        if not number:
                            if route.company_id.id not in next_number:
                                next_number[route.company_id.id] = (
                                    route._kingdee_max_route_number(client))
                            next_number[route.company_id.id] += 1
                            number = "RT%06d" % next_number[route.company_id.id]
                    payload = route._kingdee_payload(
                        client, number=number, header=header)
                    route._kingdee_ensure_operations(client)
                    client.save(ROUTE_FORM_ID, payload, res_record=route)
                    # The account approves a route only once it is submitted, so the
                    # push leaves it submitted rather than as a draft nobody sees.
                    route._kingdee_route_submit(client, route, number)
                    if not header:
                        # A new material route only counts when the account kept
                        # its material: a bill the account filed without one is
                        # rolled back here instead of being left as an orphan. A
                        # generic route is expected to carry no material.
                        if material:
                            saved = route._kingdee_route_header(client, number)
                            if not (saved.get("FMATERIALID.FNumber") or "").strip():
                                client.bill_action("Delete", ROUTE_FORM_ID,
                                                   numbers=[number], res_record=route)
                                raise UserError(_(
                                    "the account saved %s without its material and "
                                    "the route was removed again") % number)
                        created += 1
                    if not from_code and number and route.code != number:
                        # The account allocated the number: the code of the route
                        # mirrors it, the way the import does.
                        route.with_context(sn_kingdee_syncing=True).write(
                            {"code": number})
                    sent += 1
            except Exception as error:  # noqa: BLE001 - one route must not stop the rest
                failed += 1
                errors.append("%s: %s" % (route.code or route.display_name, error))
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
    # Console entry point: import
    # ------------------------------------------------------------------
    def action_activate(self):
        """A route goes live only once the account has approved it.

        The shop floor must not start an order on a route the account has not
        audited: the account is the authority on the process.
        """
        blocked = self.filtered(
            lambda route: not route.is_mo_override
            and route.kingdee_sync_state != "audited")
        if blocked:
            raise UserError(_(
                "Route %s must be audited in Kingdee before it is activated here.",
                blocked[0].display_name))
        return super().action_activate()

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new route the way the account of its company does.

        A company keeps the series its account runs: the routes of 南锦 are
        ``RT2xxxxx`` while the ones of 中南 are ``RT0xxxxx``. A route created
        without a code, or a copy left as ``RT204030-COPY``, takes the next number
        of the series the routes of **its company** use; a code the MES builds
        itself (an MO override) is kept.
        """
        for vals in vals_list:
            code = (vals.get("code") or "").strip()
            if code and "-COPY" not in code.upper():
                continue
            company = (self.env["res.company"].browse(vals["company_id"])
                       if vals.get("company_id") else self.env.company)
            vals["code"] = self._kingdee_next_route_code(company)
        return super().create(vals_list)

    @api.model
    def _kingdee_next_route_code(self, company=None):
        """Next number of the series the routes of ``company`` end with.

        The two companies number their routes differently: 南锦 runs ``RT2xxxxx``
        (the series its account has always used) while 中南 moved to ``RT0xxxxx``
        for the routes built here. The series of a company is therefore the one its
        **latest** route carries, not the one holding most of the history, and the
        next number is the highest of that series plus one. A company with no route
        yet starts at ``RT000001``.
        """
        company = company or self.env.company
        routes = self.sudo().with_context(active_test=False)
        last = routes.search([
            ("code", "=like", "RT%"), ("company_id", "=", company.id),
        ], order="id desc", limit=1)
        match = re.match(r"^RT(\d+)$", (last.code or "").strip())
        if not match:
            return "RT%06d" % 1
        leading = match.group(1)[0]
        highest = 0
        for code in routes.search([
            ("code", "=like", "RT%s%%" % leading), ("company_id", "=", company.id),
        ]).mapped("code"):
            digits = re.match(r"^RT(\d+)$", (code or "").strip())
            if digits and digits.group(1)[0] == leading:
                highest = max(highest, int(digits.group(1)))
        return "RT%06d" % (highest + 1)

    @api.model
    def _kingdee_import_routes(self, filter_string="", limit=0, dry_run=False,
                               include_disabled=False, **kwargs):
        """Read the routes of the account and mirror them here.

        The headers and the operation lines are read in two passes: a route is a
        tree in the account (``FEntity`` / ``FSubEntity``) and one query returns
        its lines flattened, so the lines are grouped by route number instead of
        one query per route.

        The piece unit price of every operation line is written on the node of
        its operation (``mes.route.node.piece_unit_price``): the price the account
        holds on the line is the one the MES core pays on the node.
        """
        company = self.env.company
        client = self.env[CLIENT_MODEL]
        summary = {
            "created": 0, "updated": 0, "skipped": 0, "failed": 0, "errors": [],
            "read": 0, "bindings": 0, "prices": 0, "operations": 0,
            "renamed": 0,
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
                self._kingdee_route_adopt_generic_name(
                    header, summary, dry_run)
                continue
            lines = self._kingdee_route_lines(entries.get(number, []))
            if not lines:
                self._kingdee_route_skip(
                    summary, number,
                    _("no operation in the main sequence"))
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
                with self.env.cr.savepoint():
                    route, created = self._kingdee_route_write(
                        header, lines, operations, product, company, dry_run)
            except (UserError, ValueError) as error:
                summary["failed"] += 1
                summary["errors"].append("%s: %s" % (number, error))
                continue
            summary["created" if created else "updated"] += 1
            summary["prices"] += len(
                [line for line in lines if line["price"] > 0.0])
            if dry_run:
                self._kingdee_route_preview_binding(summary, route, product)
                continue
            self._kingdee_route_bind(route, product, summary, number)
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
    def _kingdee_route_adopt_generic_name(self, header, summary, dry_run=False):
        """Give a route the account does not mirror the name the account holds.

        A route without a material is not imported: it binds no product here, so
        its lines and its state stay with the MES. Its **name** is another
        matter. A route of this database may carry the number of the account - a
        generic route the MES created and pushed, or a local one numbered after
        the account - and the account is the reference for what that number is
        called. Reading the name back is what keeps one number from showing two
        names, which is the first thing a user compares.

        Only the name is written: the structure, the state and the products of
        the route stay as the MES maintains them. A disabled route is left alone,
        the way a disabled bill is.
        """
        if self._kingdee_is_forbidden(header):
            return
        if (header.get("FMATERIALID.FNumber") or "").strip():
            return
        number = (header.get("FNumber") or "").strip()
        name = (header.get("FName") or "").strip()
        if not number or not name:
            return
        route = self._kingdee_find_record(number)
        if not route or (route.name or "").strip() == name:
            return
        summary["renamed"] += 1
        if dry_run:
            return
        route.with_context(sn_kingdee_syncing=True).write({
            "name": name,
            "kingdee_name": name,
        })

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
                "workcenter": (row.get("FWorkCenterId.FNumber") or "").strip(),
                "control_code": (
                    row.get("FOptCtrlCodeId.FNumber") or "").strip(),
                "seq_number": (row.get("FSeqNumber") or "").strip(),
                "seq_name": (row.get("FSeqName") or "").strip(),
                "seq_type": sequence_type,
                "department_number": (
                    row.get("FDepartmentId.FNumber") or "").strip(),
                "department": (row.get("FDepartmentId.FName") or "").strip(),
                "oper_unit": (row.get("FOperUnitID.FName") or "").strip(),
                "activity1_name": (
                    row.get("FActivity1Id.FName") or "").strip(),
                "activity1_qty": self._kingdee_route_float(
                    row.get("FActivity1Qty")),
                "activity1_unit": (
                    row.get("FActivity1UnitID.FName") or "").strip(),
                "activity2_name": (
                    row.get("FActivity2Id.FName") or "").strip(),
                "activity2_qty": self._kingdee_route_float(
                    row.get("FActivity2Qty")),
                "activity2_unit": (
                    row.get("FActivity2UnitID.FName") or "").strip(),
            })
        lines.sort(key=lambda line: line["position"])
        return lines

    @api.model
    def _kingdee_route_float(self, value):
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @api.model
    def _kingdee_route_line_node_values(self, line):
        """Kingdee list columns stored on the node of one operation line."""
        seq_type = (line.get("seq_type") or "").strip()
        return {
            "kingdee_seq_number": (line.get("seq_number") or "").strip() or False,
            "kingdee_seq_name": (line.get("seq_name") or "").strip() or False,
            "kingdee_seq_type": seq_type
            if seq_type in dict(KINGDEE_SEQ_TYPE_SELECTION) else False,
            "kingdee_department_number": (
                line.get("department_number") or "").strip() or False,
            "kingdee_department": (
                line.get("department") or "").strip() or False,
            "kingdee_description": (
                line.get("description") or "").strip() or False,
            "kingdee_oper_unit": (line.get("oper_unit") or "").strip() or False,
            "kingdee_activity1_name": (
                line.get("activity1_name") or "").strip() or False,
            "kingdee_activity1_qty": line.get("activity1_qty") or 0.0,
            "kingdee_activity1_unit": (
                line.get("activity1_unit") or "").strip() or False,
            "kingdee_activity2_name": (
                line.get("activity2_name") or "").strip() or False,
            "kingdee_activity2_qty": line.get("activity2_qty") or 0.0,
            "kingdee_activity2_unit": (
                line.get("activity2_unit") or "").strip() or False,
        }

    @api.model
    def _kingdee_route_operations(self, lines, summary, dry_run):
        """Operation template of every line, creating the ones the account has only."""
        Template = self.env["mes.operation.template"].with_context(
            active_test=False)
        company = self.env.company
        operations = []
        for line in lines:
            template = Template.search([
                ("company_id", "in", [False, company.id]),
                "|",
                ("kingdee_number", "=", line["code"]),
                ("code", "=", line["code"]),
            ], limit=1)
            if not template and dry_run:
                # A preview reports the route without writing the operation it
                # would need first; the real run creates it.
                return []
            if not template:
                template = Template.create({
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
            operations.append(template)
        return operations

    # ------------------------------------------------------------------
    # Route
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_write(self, header, lines, operations, product, company,
                             dry_run):
        """Create or update the route, and return ``(route, created)``.

        An update whose sequence changed never edits a route the shop floor
        already runs: a new draft version is published and activated, which is
        the versioning the MES core runs on. The piece unit price of every line
        is written on the node of its operation, including on a live route: a
        price is a value the account owns, not a structure.
        """
        number = (header.get("FNumber") or "").strip()
        name = (header.get("FName") or "").strip() or number
        audited = self._kingdee_sync_state(header) == "audited"
        route = self._kingdee_find_record(number)
        if dry_run:
            return route, not route
        sync_values = {
            "kingdee_name": name,
            "kingdee_sync_state": self._kingdee_sync_state(header),
            "kingdee_last_sync_at": fields.Datetime.now(),
            "kingdee_sync_message": _("Imported from Kingdee."),
            # The effective window of the account version, so the dates a user
            # sees here are the ones the account keys the route on.
            "date_start": self._kingdee_route_date(header.get("FEFFECTDATE")),
            "date_end": self._kingdee_route_date(header.get("FExpireDate")),
        }
        sync_values.update(self._kingdee_route_header_display_values(
            header, company=company, product=product))
        if not route:
            route = self._kingdee_route_create(
                number, name, lines, operations, product, company,
                sync_values, audited)
            return route, True
        route = self._kingdee_route_update(
            route, name, lines, operations, sync_values, audited)
        return route, False

    @api.model
    def _kingdee_route_create(self, number, name, lines, operations, product,
                              company, sync_values, audited):
        """Create the mirrored route, its nodes, its edges and its prices."""
        route = self.with_context(sn_kingdee_syncing=True).create(dict(
            sync_values,
            code=number,
            name=name,
            company_id=company.id,
            version="1.0",
            state="draft",
            product_ids=[fields.Command.link(product.id)] if product and audited else [],
        ))
        self._kingdee_route_apply_nodes(route, lines, operations)
        if audited and route.node_ids:
            # An audited route of the account is live: the mirror is active, the
            # state the manufacturing orders of its product expect.
            route.with_context(
                sn_kingdee_syncing=True,
                mes_skip_route_lock=True).write({"state": "active"})
        return route

    @api.model
    def _kingdee_route_update(self, route, name, lines, operations,
                              sync_values, audited):
        """Bring an existing mirrored route in step with the account."""
        if self._kingdee_route_structure_matches(route, lines, operations):
            return self._kingdee_route_update_nodes(
                route, lines, sync_values, name)
        if route.state == "draft" and not self._kingdee_route_referenced(route):
            # A draft nobody referenced yet is rebuilt in place: the account is
            # the source of truth and no execution record points at the nodes.
            return self._kingdee_route_rebuild(
                route, lines, operations, sync_values, name)
        # A live route is never edited: a new draft version is published with the
        # sequence of the account, then activated, which obsoletes the previous
        # versions and moves the default route of the product over (the smooth
        # version switch of the MES core).
        new_route = route.copy({
            "code": route.code,
            "version": route._get_next_version(),
        })
        new_route = self._kingdee_route_rebuild(
            new_route, lines, operations, sync_values, name)
        if audited and new_route.node_ids:
            new_route.with_context(
                sn_kingdee_syncing=True).action_activate()
        return new_route

    @api.model
    def _kingdee_route_structure_matches(self, route, lines, operations):
        """Whether the nodes of the route already run the sequence of the account."""
        nodes = route.node_ids.sorted(key=lambda node: (node.sequence, node.id))
        if len(nodes) != len(lines):
            return False
        return all(
            node.template_id.id == operation.id
            for node, operation in zip(nodes, operations))

    @api.model
    def _kingdee_route_workcenter(self, number, company):
        """Work center here carrying the account number ``number``, if any.

        The account plans a line in a workshop-level work center (``WC000003``,
        整机) while the MES also keeps its own reporting points: the number the
        account gave the work center is what ties the two sides, never the name.
        A number the MES does not know is left unlinked (the line still imports)
        and reported by the caller, so a missing work center is never read as
        "this line runs nowhere".
        """
        number = (number or "").strip()
        if not number:
            return self.env["mrp.workcenter"]
        domain = [("kingdee_workcenter_number", "=", number)]
        if company:
            domain += [("company_id", "in", [False, company.id])]
        # Read through sudo: the multi-company rule of ``mrp.workcenter`` would
        # hide a work center shared with the other company and the line would
        # look as if the MES had none.
        return self.env["mrp.workcenter"].sudo().with_context(
            active_test=False).search(domain, limit=1)

    @api.model
    def _kingdee_route_update_nodes(self, route, lines, sync_values, name):
        """Update the nodes and the prices of a route whose sequence did not change."""
        nodes = route.node_ids.sorted(key=lambda node: (node.sequence, node.id))
        commands = []
        for index, (node, line) in enumerate(zip(nodes, lines)):
            values = {
                "sequence": (index + 1) * 10,
                "name": line["name"] or node.name,
            }
            values.update(self._kingdee_route_line_node_values(line))
            if line["price"] > 0.0:
                # Zero is the absence of a price in the account, not a price of
                # zero: a rate a human maintains here is never erased by the
                # import.
                values["piece_unit_price"] = line["price"]
            workcenter = self._kingdee_route_workcenter(
                line.get("workcenter"), route.company_id)
            if workcenter and workcenter not in node.workcenter_ids:
                # The account's work center is added, never substituted for the
                # reporting point a user linked here: both default the station
                # selection, and only the first one is the account's planning.
                values["workcenter_ids"] = [
                    fields.Command.link(workcenter.id)]
            commands.append(fields.Command.update(node.id, values))
        route.with_context(
            sn_kingdee_syncing=True, mes_skip_route_lock=True,
            mes_skip_wip_sync=True,
        ).write(dict(sync_values, name=name, node_ids=commands))
        return route

    @api.model
    def _kingdee_route_rebuild(self, route, lines, operations, sync_values,
                               name):
        """Replace the nodes and the edges of the route with the account's lines."""
        route.with_context(
            sn_kingdee_syncing=True, mes_skip_route_lock=True,
            mes_skip_wip_sync=True,
        ).write(dict(sync_values, name=name))
        if route.node_ids:
            route.node_ids.with_context(
                mes_skip_route_lock=True,
                mes_skip_wip_sync=True).unlink()
        self._kingdee_route_apply_nodes(route, lines, operations)
        return route

    @api.model
    def _kingdee_route_apply_nodes(self, route, lines, operations):
        """Write the operation lines of the account as the nodes and edges of the route.

        The account runs one main sequence: the nodes are chained by pass edges,
        in the order of the operations (``FOperNumber``). Each node carries the
        piece unit price of its line directly (``piece_unit_price``) and the work
        center of the line on ``workcenter_ids`` (the default work center the shop
        floor starts from).
        """
        Node = self.env["mes.route.node"].with_context(
            mes_skip_route_lock=True, mes_skip_wip_sync=True)
        Edge = self.env["mes.route.edge"].with_context(
            mes_skip_route_lock=True, mes_skip_wip_sync=True)
        nodes = Node
        for index, (line, operation) in enumerate(zip(lines, operations)):
            values = operation._prepare_route_node_vals(route)
            workcenter = self._kingdee_route_workcenter(
                line.get("workcenter"), route.company_id)
            if workcenter:
                values["workcenter_ids"] = list(
                    values.get("workcenter_ids") or []) + [
                        fields.Command.link(workcenter.id)]
            elif line.get("workcenter"):
                _logger.warning(
                    "Route %s: work center %s of operation %s is unknown here, "
                    "the node is imported without it.",
                    route.code, line["workcenter"], line["code"])
            values.update({
                "sequence": (index + 1) * 10,
                "name": line["name"] or operation.name or line["code"],
                "piece_unit_price": line["price"] or 0.0,
            })
            values.update(self._kingdee_route_line_node_values(line))
            nodes |= Node.create(values)
        previous = Node
        for node in nodes.sorted(key=lambda item: (item.sequence, item.id)):
            if previous:
                Edge.create({
                    "route_id": route.id,
                    "from_node_id": previous.id,
                    "to_node_id": node.id,
                    "condition_type": "pass",
                    "priority": 10,
                })
            previous = node
        return nodes

    @api.model
    def _kingdee_route_referenced(self, route):
        """Whether the shop floor already runs this route (orders or units)."""
        return route.id in route._get_referenced_route_ids()

    # ------------------------------------------------------------------
    # Material binding
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_route_bind(self, route, product, summary, number):
        """Bind the material of the account to the route.

        ``FMATERIALID`` only states which material the route belongs to: the
        product joins ``route.product_ids`` (the applicable routes) and its
        default route is left alone. The account keeps the default route on the
        material (``BD_MATERIAL.FDefaultRouting``), which the material import
        stores in ``kingdee_default_route_number``. When that number names this
        route and the route is live, the default is resolved to it — that is how
        a material imported before its route still ends up with the default the
        account holds. A route the material does not name as default never
        overwrites an existing default.
        """
        if not product or route.state != "active":
            return
        if product not in route.product_ids:
            route.with_context(
                sn_kingdee_syncing=True,
                mes_skip_route_lock=True).write({
                    "product_ids": [fields.Command.link(product.id)]})
            summary["bindings"] += 1
        route_number = (route.kingdee_number or route.code or "").strip()
        desired = (
            (product.kingdee_default_route_number or "").strip()
            if "kingdee_default_route_number" in product._fields else ""
        )
        if desired and desired == route_number and product.mes_default_route_id != route:
            product.with_context(sn_kingdee_syncing=True).write({
                "mes_default_route_id": route.id})

    @api.model
    def _kingdee_route_preview_binding(self, summary, route, product):
        """Count what a real run would bind, without writing anything."""
        if not product:
            return
        if not route or product not in route.product_ids:
            summary["bindings"] += 1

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
            "renamed": summary["renamed"],
        }
        if dry_run:
            message = _(
                "Preview process routes: %(read)s read, %(created)s to create, "
                "%(updated)s to update, %(skipped)s skipped, %(failed)s failed; "
                "%(bindings)s material bindings and %(prices)s prices would be "
                "written, %(renamed)s name(s) aligned on the account.") % counts
        else:
            message = _(
                "Import process routes from Kingdee: %(read)s read, %(created)s "
                "created, %(updated)s updated, %(skipped)s skipped, %(failed)s "
                "failed; %(bindings)s material bindings and %(prices)s prices "
                "written, %(operations)s operations created, %(renamed)s name(s) "
                "aligned on the account.") % counts
        details = summary["errors"]
        if not details:
            return self._kingdee_notify(_("Kingdee"), message)
        message += "\n" + "\n".join(details[:20])
        if len(details) > 20:
            message += "\n" + _("... and %s more.") % (len(details) - 20)
        return self._kingdee_notify(
            _("Kingdee"), message, kind="warning", sticky=True)


class MesRouteNode(models.Model):
    """A process node of a mirrored route, carrying its piece unit price.

    The piece unit price the account keeps on the operation line of its route
    (``ENG_Route.FSubEntity.F_GYGX_Price``, 工序单价) is an attribute of the
    process node here: ``piece_unit_price``. It is written by the route import
    and by the price import below, and pushed back by the route save.
    """

    _inherit = "mes.route.node"

    kingdee_sync_state = fields.Selection(
        related="route_id.kingdee_sync_state",
        string="Kingdee Status",
        readonly=True,
    )
    kingdee_dirty = fields.Boolean(
        related="route_id.kingdee_dirty",
        string="To Send to Kingdee",
        readonly=True,
    )
    kingdee_forbidden = fields.Boolean(
        related="route_id.kingdee_forbidden",
        string="Disabled in Kingdee",
        readonly=True,
    )
    kingdee_opt_ctrl_code = fields.Selection(
        [("account", "Use Account Default")] + ROUTE_OPT_CTRL_CODE_SELECTION,
        string="Process Control Code",
        default="account",
        help="Control code (FOptCtrlCodeId) written on this operation when the "
             "route is pushed to Kingdee. Use Account Default takes the code "
             "configured on the Kingdee account or in Settings, or keeps the "
             "code Kingdee already holds for the line.",
    )

    # Kingdee list columns of the operation line itself.
    kingdee_seq_number = fields.Char(
        string="Sequence No.", copy=False, readonly=True,
        help="Sequence number of the account route line (FSeqNumber).")
    kingdee_seq_name = fields.Char(
        string="Sequence Name", copy=False, readonly=True,
        help="Sequence name of the account route line (FSeqName).")
    kingdee_seq_type = fields.Selection(
        KINGDEE_SEQ_TYPE_SELECTION,
        string="Sequence Type",
        copy=False,
        readonly=True,
        help="Sequence type of the account route line (FSeqType).",
    )
    kingdee_department_number = fields.Char(
        string="Processing Department Code", copy=False, readonly=True,
        help="Processing department number of the account operation line "
             "(FDepartmentId.FNumber).")
    kingdee_department = fields.Char(
        string="Processing Department", copy=False, readonly=True,
        help="Processing department name of the account operation line "
             "(FDepartmentId.FName).")
    kingdee_description = fields.Char(
        string="Operation Description", copy=False, readonly=True,
        help="Operation description of the account operation line "
             "(FOperDescription).")
    kingdee_oper_unit = fields.Char(
        string="Operation Unit", copy=False, readonly=True,
        help="Operation unit of the account operation line (FOperUnitID.FName).")
    kingdee_activity1_name = fields.Char(
        string="Activity 1 Name", copy=False, readonly=True,
        help="First activity of the account operation line (FActivity1Id.FName).")
    kingdee_activity1_qty = fields.Float(
        string="Activity 1 Qty", copy=False, readonly=True,
        help="First activity quantity of the account operation line "
             "(FActivity1Qty).")
    kingdee_activity1_unit = fields.Char(
        string="Activity 1 Unit", copy=False, readonly=True,
        help="First activity unit of the account operation line "
             "(FActivity1UnitID.FName).")
    kingdee_activity2_name = fields.Char(
        string="Activity 2 Name", copy=False, readonly=True,
        help="Second activity of the account operation line "
             "(FActivity2Id.FName).")
    kingdee_activity2_qty = fields.Float(
        string="Activity 2 Qty", copy=False, readonly=True,
        help="Second activity quantity of the account operation line "
             "(FActivity2Qty).")
    kingdee_activity2_unit = fields.Char(
        string="Activity 2 Unit", copy=False, readonly=True,
        help="Second activity unit of the account operation line "
             "(FActivity2UnitID.FName).")

    # Route header columns carried on every node line of the flat route list.
    route_document_status = fields.Selection(
        related="route_id.kingdee_document_status",
        string="Document Status",
        store=True,
        readonly=True,
    )
    route_forbid_status = fields.Selection(
        related="route_id.kingdee_forbid_status",
        string="Disabled Status",
        store=True,
        readonly=True,
    )
    route_process_type = fields.Selection(
        related="route_id.kingdee_process_type",
        string="Process Type",
        store=True,
        readonly=True,
    )
    route_group = fields.Char(
        related="route_id.kingdee_route_group",
        string="Route Group",
        store=True,
        readonly=True,
    )
    route_group_category_id = fields.Many2one(
        related="route_id.kingdee_route_group_category_id",
        string="Route Group Category",
        store=True,
        readonly=True,
    )
    route_unit = fields.Char(
        related="route_id.kingdee_unit",
        string="Route Unit",
        store=True,
        readonly=True,
    )
    route_material_group = fields.Char(
        related="route_id.kingdee_material_group",
        string="Route Material Group",
        store=True,
        readonly=True,
    )
    route_review_state = fields.Selection(
        related="route_id.kingdee_review_state",
        string="Review Status",
        store=True,
        readonly=True,
    )

    def write(self, vals):
        result = super().write(vals)
        if (not self.env.context.get("sn_kingdee_syncing")
                and ({"piece_unit_price", "kingdee_opt_ctrl_code"} & set(vals))):
            # A price or control code changed here has to reach the account: the
            # route it belongs to is marked as pending, the way a structural
            # change is.
            routes = self.mapped("route_id").filtered(
                lambda route: not route.is_mo_override)
            if routes:
                routes.with_context(
                    sn_kingdee_syncing=True).write({"kingdee_dirty": True})
        return result

    # ------------------------------------------------------------------
    # Console entry point: the prices alone
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_piece_rates(self, filter_string="", limit=0,
                                    dry_run=False, **kwargs):
        """Read the priced operation lines of the account and store them on the nodes.

        The price belongs to the route line in the account and to the process
        node here: this run only updates ``piece_unit_price``, on the routes the
        route import already mirrored, and leaves their structure alone. The
        companies are walked one by one: each one talks to its own account.
        """
        summary = {
            "companies": 0, "routes": 0, "matched": 0, "missing": 0,
            "lines": 0, "updated": 0, "unchanged": 0, "unmatched": 0,
            "errors": [],
        }
        Route = self.env["mes.route"]
        for company in self.env["res.company"].search([("active", "=", True)]):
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
                        Route, company, filter_string, limit, dry_run, summary)
            except Exception as error:  # noqa: BLE001 - reported per company
                _logger.exception(
                    "Kingdee piece price import failed for %s", company.name)
                summary["errors"].append("%s: %s" % (company.name, error))
        return self._kingdee_price_notification(summary, dry_run=dry_run)

    @api.model
    def _kingdee_import_company_prices(self, Route, company, filter_string,
                                       limit, dry_run, summary):
        """Read the priced lines of one company and update its route nodes."""
        model = self.with_company(company)
        client = model.env[CLIENT_MODEL]
        route_filter = filter_string or ""
        price_filter = ("(%s) AND %s" % (route_filter, PRICE_FILTER)
                        if route_filter else PRICE_FILTER)
        headers = list(client.iter_bill_query(
            ROUTE_FORM_ID, ",".join(KINGDEE_PRICE_HEADER_FIELDS),
            filter_string=route_filter))
        entries = {}
        for row in client.iter_bill_query(
                ROUTE_FORM_ID, ",".join(KINGDEE_PRICE_ENTRY_FIELDS),
                filter_string=price_filter):
            number = (row.get("FNumber") or "").strip()
            if number:
                entries.setdefault(number, []).append(row)

        seen = {}
        handled = 0
        for header in headers:
            number = (header.get("FNumber") or "").strip()
            if not number:
                continue
            lines = [line for line in entries.get(number, [])
                     if self._kingdee_price(line) > 0.0]
            if not lines:
                continue
            if limit and handled >= limit:
                break
            handled += 1
            summary["routes"] += 1
            route = Route.with_company(company)._kingdee_find_record(number)
            if not route:
                summary["missing"] += 1
                summary["errors"].append("%s: %s" % (number, _(
                    "no process route with this number in %s") % company.name))
                continue
            summary["matched"] += 1
            occurrences = {}
            for line in sorted(lines,
                               key=lambda row: row.get("FOperNumber") or 0):
                code = (line.get("FProcessId.FNumber") or "").strip()
                name = (line.get("FProcessId.FName") or "").strip()
                occurrence = occurrences.get(code, 0)
                occurrences[code] = occurrence + 1
                node = model._kingdee_price_node(
                    route, code, occurrence, name)
                summary["lines"] += 1
                if not node:
                    summary["unmatched"] += 1
                    summary["errors"].append("%s: %s" % (number, _(
                        "operation %(operation)s is not on the route") % {
                            "operation": code or "?"}))
                    continue
                price = self._kingdee_price(line)
                key = (route.id, node.id)
                previous = seen.get(key)
                if previous is not None and previous != price:
                    # Two account routes price the same operation differently.
                    # Taking the last one would make the value flip on every run;
                    # the first one is kept and the conflict is reported.
                    summary["errors"].append("%s: %s" % (number, _(
                        "conflicting price for node %(node)s: %(price)s against "
                        "%(previous)s") % {
                            "node": node.display_name,
                            "price": price,
                            "previous": previous,
                        }))
                    continue
                seen[key] = price
                if node.piece_unit_price == price:
                    summary["unchanged"] += 1
                    continue
                summary["updated"] += 1
                if not dry_run:
                    node.with_context(
                        sn_kingdee_syncing=True, mes_skip_route_lock=True,
                    ).write({"piece_unit_price": price})

    @api.model
    def _kingdee_price_node(self, route, code, occurrence=0, name=None):
        """Node of the route running the account operation ``code``.

        The node of an imported route carries the account operation code, either
        on its template or on its own code (a repeated operation gets a suffix:
        ``PRC000015-2``). A route may run the same operation twice at two
        different prices (点胶 0.05 then 0.26): ``occurrence`` picks the n-th node
        in flow order, so the two lines never overwrite each other.

        An operation the MES runs under its own code (``ZN-BBTY`` for the account
        ``PRC001000``, 板表通用) is matched on its name, and only when that name
        designates a single node of the route.
        """
        nodes = route.node_ids.sorted(
            key=lambda item: (item.sequence, item.id))
        if code:
            matches = nodes.filtered(
                lambda item: (item.template_id.code or "").split("-")[0] == code
                or (item.code or "").split("-")[0] == code)
            if occurrence < len(matches):
                return matches[occurrence]
        if name:
            named = nodes.filtered(
                lambda item: (item.name or "").strip() == name)
            if len(named) == 1:
                return named
        return self.browse()

    @staticmethod
    def _kingdee_price(line):
        try:
            return float(line.get("F_GYGX_Price") or 0.0)
        except (TypeError, ValueError):
            return 0.0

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
            "updated": summary["updated"],
            "unchanged": summary["unchanged"],
        }
        if dry_run:
            message = _(
                "Preview operation prices: %(companies)s company(ies), "
                "%(routes)s route(s) with a price, %(matched)s matched, "
                "%(missing)s without a route, %(lines)s priced line(s); "
                "%(updated)s to update, %(unchanged)s unchanged.") % counts
        else:
            message = _(
                "Import operation prices from Kingdee: %(companies)s company(ies), "
                "%(routes)s route(s) with a price, %(matched)s matched, "
                "%(missing)s without a route, %(lines)s priced line(s); "
                "%(updated)s updated, %(unchanged)s unchanged.") % counts
        details = summary["errors"]
        if not details:
            return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
                _("Kingdee"), message)
        message += "\n" + "\n".join(details[:20])
        if len(details) > 20:
            message += "\n" + _("... and %s more.") % (len(details) - 20)
        return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
            _("Kingdee"), message, kind="warning", sticky=True)
