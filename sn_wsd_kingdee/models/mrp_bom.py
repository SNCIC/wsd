# -*- coding: utf-8 -*-
"""Kingdee bill of materials synchronization for ``mrp.bom`` (ENG_BOM).

Outbound only, and automatic: a bill of materials is created or updated in the
account a few seconds after it is saved in Odoo.

**The number is the version.** Kingdee names a bill of materials
``<parent material code>_V<major>.<minor>`` and treats that number as its version,
so two versions of the same product are two records, not one record edited. The
Odoo reference keeps that convention: a bill of materials without one is numbered
``<material code>_V<version>.0`` on creation, and a reference that already follows
the convention is sent unchanged.

**A duplicate is the next version, not the same number again.** Copying a bill
gives it the next free number of its product: two bills with one number would be
one version saved twice, and the account would update the same bill instead of
holding the new version.

**A bill of materials is found before it is created.** A number the account already
holds is adopted (its internal id is stored and the next save updates it), so
pushing the same bill twice never creates a second one and never fails on the
number.

**The lines travel with the header.** The account receives the whole tree
(``FTreeEntity``) in one Save: a bill of materials is not sent line by line.

**The usage is the numerator / denominator pair.** A component carries the
fraction the bill stores (``qty_numerator`` / ``qty_denominator``), not the
quantity over one: both systems then hold the same fraction, and the side a user
edits (the numerator or the denominator) is the side that changes in the other
system. A bill read from the account is stored the same way, so a numerator of
0.25 over a denominator of 1 stays 0.25/1 instead of being rewritten as 1/4.

**An archived bill is disabled, not saved again.** The number of a bill is its
version, so the version of a product that stopped being produced stays in the
account for years; the account must stop proposing it. Archiving a bill here
(by hand, or when an engineering change replaces it with the next version) runs
the account's ``Forbid`` operation, and unarchiving runs ``Enable`` again — but
only for the bills **this module** disabled: a version the team disabled by hand
stays disabled, which is what ``kingdee_forbidden_by_archive`` records. That
disable state (``FForbidStatus``) is independent from the document status
(``FDocumentStatus``): a disabled bill is still audited in the account, which is
why it is shown on its own field.

**The material property of the parent travels with the bill.** The account shows
the material property of the parent material (``BD_MATERIAL.FErpClsID``) on its
bill of materials, while ``ENG_BOM`` itself has no such field. A bill read from
the account therefore takes its type from that property (3 outsourced ->
subcontract, 2 self-made -> manufacturing; a kit stays a kit) and a bill pushed
here turns its type back into the property of the parent material. The kit flag
of the parent material (``BD_MATERIAL.FSuite``, 1 yes / 0 no) is mirrored the
same way: a kit bill turns it on and a component whose child material is a kit
carries the account's level skip flag (``ENG_BOM.FTreeEntity.FISSkip``). The BOM
use (``FBOMUSE``) is a value of the bill itself, so it is mirrored and pushed
unchanged instead of being replaced by the default.

**The remarks travel with the bill.** The bill description (``FDescription``)
and the component remark (``FMEMO``) are mirrored to the remark fields of the
bill and its lines when ``sn_wsd_bom`` provides them: an imported bill keeps
the remarks the account holds, and a remark typed here is sent back with the
bill.

**Co-products and by-products are read from and sent to the bill.** The account
keeps them in the ``FEntryBOMCOBY`` sub-entry (material, quantity, unit and cost
weight, plus output process, dates and remark). Importing a bill mirrors them
onto the ``mrp.bom.byproduct`` lines of the bill, and pushing a bill sends them
back. The Kingdee-only fields of a by-product are kept on its
``kingdee_coby_data`` so a pushed bill keeps the process, dates and remark the
account holds; a by-product created here leaves them to the account defaults.
"""

import json
import logging
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_FORBIDDEN_STATUS

_logger = logging.getLogger(__name__)

BOM_FORM_ID = "ENG_BOM"

# The usage denominator the ERP stores is an integer (measured up to 200000 on
# the live accounts, 2026-12-08); the bound is a sanity guard, not the account's
# limit. Mirrored here because this integration does not depend on ``sn_wsd_bom``.
MAX_BOM_DENOMINATOR = 1000000

# ``<parent material code>_V<major>.<minor>``, the account's own convention.
BOM_NUMBER_PATTERN = re.compile(r"^.+_V\d+\.\d+$")

# Fields read from the account: the header row carries the number and the parent.
KINGDEE_BOM_FIELDS = (
    "FNumber",
    "FName",
    "FMATERIALID.FNumber",
    "FUNITID.FNumber",
    "FQty",
    "FDocumentStatus",
    "FBOMUSE",
)

# Values the account requires and that have one answer for the whole catalogue:
# measured on 2026-11-30 on the materials of the first account (BOMUSE 2, category
# 1, bill type WLQD01_SYS, dosage 2 = variable, material type 1 = standard,
# issue type 1 = push, owner type BD_OwnerOrg, open-ended effective dates).
BOM_DEFAULTS = {
    "bom_category": "1",
    "bom_use": "2",
    "bom_bill_type": "WLQD01_SYS",
    "bom_material_type": "1",
    "bom_dosage_type": "2",
    "bom_issue_type": "1",
    "bom_time_unit": "1",
    "bom_owner_type": "BD_OwnerOrg",
    "bom_effective_date": "1900-01-01T00:00:00",
    "bom_expiry_date": "9999-12-31T00:00:00",
}

# Material property (BD_MATERIAL.FErpClsID) of the parent material -> BoM type.
# The account shows that property on the bill screen, while the bill itself has
# no such field: 2 self-made is a manufacturing bill, 3 outsourced is a
# subcontracting one. Other properties do not name a BoM type.
KINGDEE_ERP_CLS_BOM_TYPE = {"2": "normal", "3": "subcontract"}

# BoM type -> material property written on the parent material. A kit keeps the
# property its product carries and uses the kit flag below instead.
ODOO_BOM_TYPE_KINGDEE_ERP_CLS = {"normal": "2", "subcontract": "3"}

# Material kit flag (BD_MATERIAL.FSuite) by BoM type: a kit bill marks its parent
# material as a kit so the account expands the children (skip level) instead of
# planning or manufacturing the kit itself; other types clear the flag.
ODOO_BOM_TYPE_KINGDEE_SUITE = {"normal": "0", "subcontract": "0", "phantom": "1"}

# BOM use (FBOMUSE) options of ENG_BOM, measured on the account 2026-12-17.
KINGDEE_BOM_USE_SELECTION = [
    ("2", "Self-made"),
    ("3", "Subcontract"),
    ("4", "Assembly"),
    ("5", "Quotation"),
    ("99", "General"),
]

# Fallback BOM use of a bill that carries none yet, by its BoM type.
ODOO_BOM_TYPE_KINGDEE_BOM_USE = {"normal": "2", "subcontract": "3", "phantom": "2"}


class MrpBom(models.Model):
    """A bill of materials, kept in step with ENG_BOM."""

    _name = "mrp.bom"
    _inherit = ["mrp.bom", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = BOM_FORM_ID
    _kingdee_query_fields = KINGDEE_BOM_FIELDS
    _kingdee_number_field = "code"

    kingdee_forbidden_by_archive = fields.Boolean(
        string="Disabled by Archive",
        copy=False,
        readonly=True,
        help="The bill was disabled in Kingdee because it is archived here. Only "
             "such a bill is enabled again when it is unarchived: a version the "
             "team disabled by hand stays disabled.",
    )
    kingdee_bom_use = fields.Selection(
        KINGDEE_BOM_USE_SELECTION,
        string="Kingdee BOM Use",
        copy=False,
        help="Usage of the bill in the account (FBOMUSE): 2 self-made, 3 subcontract, "
             "4 assembly, 5 quotation, 99 general. Read from Kingdee so a push keeps "
             "the value the account holds; when empty it follows the BoM type.",
    )

    # ------------------------------------------------------------------
    # Numbering
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Number of the bill in the account: ``<material code>_V1.<minor>``.

        The number the account gave the bill wins; then a reference that already
        follows the convention; anything else gets the next free number of its
        product, the way a new bill is numbered.
        """
        self.ensure_one()
        if (self.kingdee_number or "").strip():
            return self.kingdee_number.strip()
        code = (self.code or "").strip()
        if code and BOM_NUMBER_PATTERN.match(code):
            return code
        return self._kingdee_number_for(self.product_tmpl_id)

    @api.model
    def _kingdee_number_for(self, product, exclude=None):
        """Next free number of a material: ``<material code>_V1.<minor>``.

        The account names a bill after its product and a version, and two versions
        of a product are two bills (``S.01.001.0010_V1.0``, ``_V1.1``, ``_V1.2`` in
        the existing catalogue): the minor of a new bill is the one after the
        highest already used by that product in this company. A product without a
        code cannot be numbered, and a bill numbered without it would be a bill the
        account cannot line up with the material. ``exclude`` leaves out the bill
        being changed, whose old reference must not count as a version of the new
        product.
        """
        parent = (product.default_code or "").strip() if product else ""
        if not parent:
            return ""
        company = (product.company_id or self.env.company)
        domain = [
            ("company_id", "=", company.id),
            ("code", "=like", "%s\\_V%%" % parent),
        ]
        if exclude:
            domain.append(("id", "not in", exclude.ids))
        boms = self.with_context(active_test=False).search(domain)
        pattern = re.compile(r"^%s_V(\d+)\.(\d+)$" % re.escape(parent))
        major, minor = 1, -1
        for code in boms.mapped("code"):
            match = pattern.match((code or "").strip())
            if not match:
                continue
            if int(match.group(1)) > major:
                major, minor = int(match.group(1)), int(match.group(2))
            elif int(match.group(1)) == major:
                minor = max(minor, int(match.group(2)))
        return "%s_V%d.%d" % (parent, major, minor + 1)

    def _kingdee_next_copy_number(self, reserved):
        """Next free number for a copy of this bill, avoiding ``reserved``.

        The number of a product already in use is skipped: a batch that copies the
        same product twice must not give both copies the same version.
        """
        self.ensure_one()
        number = self._kingdee_number_for(self.product_tmpl_id)
        while number and number in reserved:
            head, _dot, minor = number.rpartition(".")
            if not minor.isdigit():
                break
            number = "%s.%d" % (head, int(minor) + 1)
        if number:
            reserved.add(number)
        return number

    @api.model
    def _kingdee_number_matches_product(self, number, product):
        """Whether a reference follows the material code of the given product."""
        parent = (product.default_code or "").strip() if product else ""
        if not parent or not number:
            return False
        pattern = re.compile(r"^%s_V\d+\.\d+$" % re.escape(parent))
        return bool(pattern.match(number.strip()))

    # ------------------------------------------------------------------
    # BoM type and material property of the parent
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_bom_type(self, erp_cls_id, current=None, suite=None):
        """BoM type matching the material property and kit flag of the parent.

        The account shows ``BD_MATERIAL.FErpClsID`` (物料属性) and ``FSuite``
        (套件) on the bill screen: 3 outsourced is a subcontracting bill, 2
        self-made a manufacturing one, and a kit flag turns the bill into a kit.
        A kit flag explicitly cleared turns a kit back into the type of the
        material property; missing information keeps the current type.
        """
        current = current or "normal"
        suite = str(suite if suite is not None else "").strip().lower()
        if suite in ("1", "true", "yes"):
            return "phantom"
        explicit_clear = suite in ("0", "false", "no")
        target = KINGDEE_ERP_CLS_BOM_TYPE.get((erp_cls_id or "").strip())
        if not target:
            return current
        if target == "subcontract" and "subcontract" not in dict(
                self._fields["type"].selection):
            # The subcontracting module is not installed: the value cannot be stored.
            return current
        if target == "normal" and current == "phantom" and not explicit_clear:
            return current
        return target

    def _kingdee_material_type_values(self):
        """Pairs (product, values) whose material property or kit flag changes.

        A subcontracting bill needs an outsourced material (3); a manufacturing
        bill turns an outsourced material back to self-made (2) or fills an empty
        one, but leaves a purchased/feature material its own property. A kit
        (phantom) keeps the material property and sets the kit flag (FSuite=1);
        the other types clear that flag. The material property stays untouched
        for a kit, since a kit material keeps the property it already carries.
        """
        pairs = []
        for bom in self:
            product = bom.product_tmpl_id
            if not product:
                continue
            values = {}
            suite = ODOO_BOM_TYPE_KINGDEE_SUITE.get(bom.type)
            if suite:
                current_suite = (product.kingdee_suite or "").strip()
                if suite == "1" and current_suite != "1":
                    values["kingdee_suite"] = "1"
                elif suite == "0" and current_suite == "1":
                    values["kingdee_suite"] = "0"
            target = ODOO_BOM_TYPE_KINGDEE_ERP_CLS.get(bom.type)
            if target:
                current = (product.kingdee_erp_cls_id or "").strip()
                if current != target and not (
                        bom.type == "normal" and current and current != "3"):
                    values["kingdee_erp_cls_id"] = target
            if values:
                pairs.append((product, values))
        return pairs

    def _kingdee_apply_material_type(self):
        """Follow a change of the BoM type on the material of its product.

        The product is written normally: ``kingdee_erp_cls_id`` and
        ``kingdee_suite`` are watched fields of the product, so its automatic push
        sends the material whose property the Kingdee bill screen shows.
        """
        for product, values in self._kingdee_material_type_values():
            product.write(values)

    def _kingdee_push_material_type(self):
        """Save the parent material when its property or kit flag disagrees.

        ``ENG_BOM.Save`` has no material property or kit flag field: moving them is
        a material Save. Pushing a bill therefore saves the parent material first
        when its type does not match the bill, so the account holds both sides
        agreeing.
        """
        for product, values in self._kingdee_material_type_values():
            product.with_context(sn_kingdee_syncing=True).write(values)
            product._kingdee_save_record()

    @api.onchange("product_tmpl_id")
    def onchange_product_tmpl_id(self):
        """Preview the reference of the newly chosen product on the form."""
        result = super().onchange_product_tmpl_id()
        if self.product_tmpl_id:
            number = self.env["mrp.bom"]._kingdee_number_for(
                self.product_tmpl_id, exclude=self._origin)
            if number:
                self.code = number
        return result

    def _kingdee_reconcile_number_with_product(self):
        """Give a bill whose product changed the reference of its new product.

        A copied bill carries the reference of its old product; changing the
        product leaves that number unless it is regenerated. The number names the
        material, so it follows the product. A reference already following the new
        product is kept.
        """
        for bom in self:
            product = bom.product_tmpl_id
            code = (bom.code or "").strip()
            if (not product
                    or self._kingdee_number_matches_product(code, product)):
                continue
            number = bom._kingdee_number_for(product, exclude=bom)
            if number and number != code:
                bom.with_context(sn_kingdee_syncing=True).write({"code": number})

    def copy_data(self, default=None):
        """A duplicate is the next version of its bill, not the same number twice.

        The reference is the version of the bill in the account, so a copy that kept
        it would be one version saved twice. A copy therefore takes the next free
        number of its product; a bill whose product has no material code keeps its
        reference, since there is nothing to number it after.
        """
        default = dict(default or {})
        vals_list = super().copy_data(default)
        if "code" in default:
            return vals_list
        reserved = set()
        for bom, vals in zip(self, vals_list):
            if not vals:
                continue
            number = bom._kingdee_next_copy_number(reserved)
            if number:
                vals["code"] = number
        return vals_list

    # ------------------------------------------------------------------
    # CRUD and automatic push
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_apply_workshop_operation_type(self, vals_list):
        """Start a bill with the operation type of the workshop of its product.

        The account states the production workshop of a material and the product
        carries the operation type that workshop manufactures with (see
        ``product.template.sn_operation_type_id``): a bill created here inherits it,
        so a new version needs nothing typed in and the orders built on it run on
        the workshop's operation type. An operation type the caller gives always
        wins.
        """
        product_ids = {
            vals["product_tmpl_id"] for vals in vals_list
            if vals.get("product_tmpl_id") and not vals.get("picking_type_id")}
        if not product_ids:
            return
        products = {
            product.id: product
            for product in self.env["product.template"].sudo().browse(product_ids)}
        for vals in vals_list:
            if vals.get("picking_type_id"):
                continue
            product = products.get(vals.get("product_tmpl_id"))
            picking_type = product and product.sn_operation_type_id
            if picking_type:
                vals["picking_type_id"] = picking_type.id

    @api.model_create_multi
    def create(self, vals_list):
        self._kingdee_apply_workshop_operation_type(vals_list)
        boms = super().create(vals_list)
        for bom in boms:
            number = bom._kingdee_number()
            if number and (bom.code or "").strip() != number:
                # The account numbers the bill: writing it here is what makes the
                # reference of a new bill readable before it reaches Kingdee.
                bom.with_context(sn_kingdee_syncing=True).write({"code": number})
        if boms._kingdee_auto_push_enabled():
            boms._kingdee_defer_save()
        return boms

    def write(self, vals):
        product_changed = (
            "product_tmpl_id" in vals
            and not self.env.context.get("sn_kingdee_syncing")
            and any(
                bom.product_tmpl_id.id != (vals.get("product_tmpl_id") or False)
                for bom in self
            )
        )
        result = super().write(vals)
        if product_changed:
            self._kingdee_reconcile_number_with_product()
        if ("type" in vals
                and not self.env.context.get("sn_kingdee_syncing")):
            self._kingdee_apply_material_type()
        self._kingdee_auto_push_after_write(vals)
        if "active" in vals:
            # The archive flag is not a field the account reads: it moves the disable
            # state (FForbidStatus), which is a business operation of its own.
            self._kingdee_defer_visibility()
        return result

    def _kingdee_watched_fields(self, form_id=None):
        """Fields of a bill the account reads (see ``_kingdee_payload``).

        ``active`` is deliberately absent: archiving a bill does not change what the
        account reads, it disables the bill there (see ``_kingdee_visibility_target``).
        A bill is one object, so ``form_id`` is not needed.
        """
        return ("code", "product_tmpl_id", "product_qty", "product_uom_id",
                "bom_line_ids", "byproduct_ids", "version", "type",
                "kingdee_bom_use", "remark")

    # ------------------------------------------------------------------
    # Archived bills: disabling the version in the account
    # ------------------------------------------------------------------
    def _kingdee_visibility_target(self):
        """Operation matching the archive flag of the bill.

        A bill archived here is a version that stopped being produced (the next
        version of the same product is a new bill) and the account must stop
        proposing it: it is disabled there. Unarchiving gives the bill back to
        production, so a bill **this module** disabled for that reason is enabled
        again; one the team disabled by hand, here or in the account, is left alone
        (``kingdee_forbidden_by_archive`` tells them apart).
        """
        if not self.active:
            return "Forbid"
        return "Enable" if self.kingdee_forbidden_by_archive else None

    def _kingdee_save_record(self):
        """Disable an archived bill instead of saving it again.

        The manual push, the push after a write and the scheduled retry all land
        here: once a bill is archived, sending it again would only refresh a version
        the account should no longer use.
        """
        if (self._kingdee_visibility_target() == "Forbid"
                and (self.kingdee_number or "").strip()):
            self._kingdee_apply_visibility("Forbid", by_archive=True)
            return
        self._kingdee_push_material_type()
        super()._kingdee_save_record()

    # ------------------------------------------------------------------
    # Payload
    # ------------------------------------------------------------------
    def _kingdee_check_ready(self):
        """Refuse early when the bill cannot be described to the account."""
        self.ensure_one()
        if not (self.product_tmpl_id.default_code or "").strip():
            raise UserError(_(
                "The product of the bill of materials %(bom)s has no material code: "
                "the account identifies an item by that code.",
            ) % {"bom": self.display_name})
        if not self.bom_line_ids:
            raise UserError(_(
                "The bill of materials %(bom)s has no component: the account refuses "
                "an empty bill.",
            ) % {"bom": self.display_name})
        missing = [line.product_id.default_code or line.product_id.display_name
                   for line in self.bom_line_ids
                   if not (line.product_id.default_code or "").strip()]
        if missing:
            raise UserError(_(
                "These components of %(bom)s have no material code: %(items)s",
            ) % {"bom": self.display_name, "items": ", ".join(missing[:5])})
        missing_byproducts = [
            byproduct.product_id.default_code or byproduct.product_id.display_name
            for byproduct in self.byproduct_ids
            if not (byproduct.product_id.default_code or "").strip()]
        if missing_byproducts:
            raise UserError(_(
                "These by-products of %(bom)s have no material code: %(items)s",
            ) % {"bom": self.display_name,
                 "items": ", ".join(missing_byproducts[:5])})

    def _kingdee_component_unit(self, line, client):
        """Kingdee unit of a component: the unit of its Odoo unit of measure."""
        unit = (line.product_uom_id.kingdee_number or "").strip()
        return unit or client.get_setting("unit_number")

    @api.model
    def _kingdee_line_fraction(self, line):
        """Usage fraction of a component, the way the ERP stores it.

        ``sn_wsd_bom`` owns the two fields and this integration does not depend
        on it: a line that only carries a quantity is sent the way it always was,
        the quantity over one.
        """
        if "qty_numerator" in line._fields and line.qty_numerator:
            return line.qty_numerator, line.qty_denominator or 1
        return line.product_qty or 1.0, 1.0

    @api.model
    def _kingdee_usage_fraction(self, component):
        """Fraction the ERP can store, or the quantity over one as a fallback.

        The account states the usage as numerator / denominator and the ERP
        keeps that pair; a denominator the ERP cannot store (zero, not an
        integer, above the bound) becomes the quantity over one instead of
        blocking the whole bill.
        """
        numerator = float(component.get("numerator") or 1.0)
        denominator = float(component.get("denominator") or 1.0)
        if denominator.is_integer() and 0 < denominator <= MAX_BOM_DENOMINATOR:
            return numerator, int(denominator)
        return float(component.get("quantity") or 0.0), 1

    @api.model
    def _kingdee_line_key(self, line):
        """What the account says about one component, for the unchanged test.

        The usage is compared as its fraction, not as its quantity: 1/4 and
        0.25/1 are the same usage but not the same row of the bill, and the side
        the user edited in one system must reach the other one.
        """
        numerator, denominator = self._kingdee_line_fraction(line)
        remark = (line.remark or "") if "remark" in line._fields else ""
        skip = (bool(line.kingdee_is_skip)
                if "kingdee_is_skip" in line._fields else False)
        return ((line.product_id.default_code or "").strip(),
                round(numerator, 6), denominator,
                round(line.loss_rate or 0.0, 4),
                line.product_uom_id.id,
                remark, skip)

    @api.model
    def _kingdee_byproduct_extras_key(self, data):
        """Canonical text of the Kingdee-only values of a by-product row."""
        return json.dumps(data or {}, sort_keys=True, ensure_ascii=False)

    @api.model
    def _kingdee_byproduct_extras(self, row):
        """Kingdee-only values of one ``FEntryBOMCOBY`` row, kept for the push."""
        extras = {}
        coby_type = str(row.get("FCOBYTYPE") or "").strip()
        if coby_type:
            extras["FCOBYTYPE"] = coby_type
        raw = row.get("FISBACKFLUSH")
        if raw not in (None, ""):
            extras["FISBACKFLUSH"] = str(raw).strip().lower() in ("true", "1", "yes")
        for key in ("FOutPutOptQueue", "FPPROCESSID"):
            raw = row.get(key)
            if raw in (None, ""):
                continue
            try:
                extras[key] = int(float(raw))
            except (TypeError, ValueError):
                continue
        for out_key, row_key in (
                ("FTASKIDCOBY", "FTASKIDCOBY.FNumber"),
                ("FBOMIDCoby", "FBOMIDCoby.FNumber"),
                ("FBaseUnitIdCoby", "FBaseUnitIdCoby.FNumber")):
            text = str(row.get(row_key) or "").strip()
            if text:
                extras[out_key] = text
        for key in ("FEFFECTDATECOBY", "FEXPIREDATECOBY", "FNOTECOBY"):
            text = str(row.get(key) or "").strip()
            if text:
                extras[key] = text
        raw = row.get("FBaseQtyCoby")
        if raw not in (None, ""):
            try:
                extras["FBaseQtyCoby"] = float(raw)
            except (TypeError, ValueError):
                pass
        return extras

    @api.model
    def _kingdee_byproduct_key(self, byproduct):
        """What the account says about one co-product / by-product row."""
        return ((byproduct.product_id.default_code or "").strip(),
                round(byproduct.product_qty or 0.0, 8),
                byproduct.product_uom_id.id,
                round(byproduct.cost_share or 0.0, 4),
                self._kingdee_byproduct_extras_key(
                    byproduct.kingdee_coby_data))

    def _kingdee_line_fraction_values(self, numerator, denominator):
        """Line values carrying the usage pair, when ``sn_wsd_bom`` is installed."""
        line_model = self.env["mrp.bom.line"]
        if ("qty_numerator" in line_model._fields
                and "qty_denominator" in line_model._fields):
            return {"qty_numerator": numerator, "qty_denominator": denominator}
        return {"product_qty": numerator / denominator}

    def _kingdee_kit_product_ids(self):
        """Products that skip their level in Kingdee: kit products.

        A product is a kit when it has an active kit (phantom) bill of materials
        or its material carries the kit flag read from the account. The company
        of the bill and the shared records belong to the same catalogue.
        """
        company_domain = [
            "|", ("company_id", "=", self.company_id.id), ("company_id", "=", False)]
        kits = self.env["mrp.bom"].sudo().search(
            [("type", "=", "phantom")] + company_domain)
        product_ids = set(kits.product_tmpl_id.ids)
        product_ids.update(self.env["product.template"].sudo().search(
            [("kingdee_suite", "=", "1")] + company_domain).ids)
        return product_ids

    def _kingdee_component_skip(self, line, kit_tmpl_ids=None):
        """Whether the component skips its own level (``FISSkip``) in the account."""
        if "kingdee_is_skip" in line._fields and line.kingdee_is_skip:
            return True
        if kit_tmpl_ids is None:
            kit_tmpl_ids = self._kingdee_kit_product_ids()
        return line.product_id.product_tmpl_id.id in kit_tmpl_ids

    def _kingdee_payload(self, client):
        """Return the bill of materials Save payload, header and tree in one call."""
        self.ensure_one()
        parent_unit = ((self.product_uom_id.kingdee_number or "").strip()
                       or client.get_setting("unit_number"))
        bom_use = ((self.kingdee_bom_use or "").strip()
                   or ODOO_BOM_TYPE_KINGDEE_BOM_USE.get(self.type, "")
                   or client.get_setting("bom_use")
                   or BOM_DEFAULTS["bom_use"])
        kit_tmpl_ids = self._kingdee_kit_product_ids()
        values = {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": self._kingdee_number(),
            "FName": (self.product_tmpl_id.name or "").strip(),
            "FMATERIALID": {"FNumber": self.product_tmpl_id.default_code.strip()},
            "FUNITID": {"FNumber": parent_unit},
            "FQty": self.product_qty,
            "FBOMUSE": bom_use,
            "FBOMCATEGORY": (client.get_setting("bom_category")
                             or BOM_DEFAULTS["bom_category"]),
            "FBILLTYPE": {"FNumber": client.get_setting("bom_bill_type")
                          or BOM_DEFAULTS["bom_bill_type"]},
            "FTreeEntity": [self._kingdee_component(line, client, kit_tmpl_ids)
                            for line in self.bom_line_ids],
            "FEntryBOMCOBY": [self._kingdee_byproduct_line(byproduct, client)
                              for byproduct in self.byproduct_ids],
        }
        master_id = (self.kingdee_master_id or "").strip()
        if master_id.isdigit():
            # An update is matched by the internal id of the account.
            values["FID"] = int(master_id)
        if "remark" in self._fields:
            values["FDescription"] = self.remark or ""
        return values

    def _kingdee_component(self, line, client, kit_tmpl_ids=None):
        """One row of the component tree (``FTreeEntity``).

        The usage is sent as the numerator / denominator pair of the bill: the
        denominator a user changed here must change there, and the numerator the
        same way, instead of being folded into one decimal over one. The level
        skip (``FISSkip``) is sent from the line flag or because the component is
        a kit whose children have to be expanded in the account.
        """
        numerator, denominator = self._kingdee_line_fraction(line)
        component = {
            "FMATERIALIDCHILD": {
                "FNumber": (line.product_id.default_code or "").strip()},
            "FNUMERATOR": numerator,
            "FDENOMINATOR": denominator,
            "FSCRAPRATE": line.loss_rate or 0.0,
            "FCHILDUNITID": {"FNumber": self._kingdee_component_unit(line, client)},
            "FISSkip": self._kingdee_component_skip(line, kit_tmpl_ids),
            "FDOSAGETYPE": BOM_DEFAULTS["bom_dosage_type"],
            "FMATERIALTYPE": BOM_DEFAULTS["bom_material_type"],
            "FISSUETYPE": BOM_DEFAULTS["bom_issue_type"],
            "FTIMEUNIT": BOM_DEFAULTS["bom_time_unit"],
            "FOWNERTYPEID": BOM_DEFAULTS["bom_owner_type"],
            "FEFFECTDATE": BOM_DEFAULTS["bom_effective_date"],
            "FEXPIREDATE": BOM_DEFAULTS["bom_expiry_date"],
        }
        if line.loss_rate:
            # The account only issues the loss when this flag is set; the
            # catalogue has it set on every component, loss or not.
            component["FISGETSCRAP"] = True
        if "remark" in line._fields:
            component["FMEMO"] = line.remark or ""
        return component

    def _kingdee_byproduct_unit(self, byproduct, client):
        """Kingdee unit of a by-product: the unit of its Odoo unit of measure."""
        unit = (byproduct.product_uom_id.kingdee_number or "").strip()
        return unit or client.get_setting("unit_number")

    def _kingdee_byproduct_line(self, byproduct, client):
        """One row of the co-product / by-product list (``FEntryBOMCOBY``).

        The values the bill here holds are sent as they are; the Kingdee-only
        columns (output process, dates, remark, co-product type) are sent back
        from the data read with the bill so a push keeps what the account holds.
        """
        data = (byproduct.kingdee_coby_data
                if isinstance(byproduct.kingdee_coby_data, dict) else {})
        entry = {
            "FCOBYTYPE": str(data.get("FCOBYTYPE") or "2"),
            "FMATERIALIDCOBY": {
                "FNumber": (byproduct.product_id.default_code or "").strip()},
            "FQTYCOBY": byproduct.product_qty or 0.0,
            "FUNITIDCOBY": {
                "FNumber": self._kingdee_byproduct_unit(byproduct, client)},
            "FCOSTRATECOBY": byproduct.cost_share or 0.0,
        }
        for key in ("FISBACKFLUSH", "FOutPutOptQueue", "FPPROCESSID",
                    "FEFFECTDATECOBY", "FEXPIREDATECOBY", "FNOTECOBY",
                    "FBaseQtyCoby"):
            value = data.get(key)
            if value not in (None, ""):
                entry[key] = value
        for key in ("FTASKIDCOBY", "FBOMIDCoby", "FBaseUnitIdCoby"):
            value = data.get(key)
            text = str(value).strip() if value not in (None, "") else ""
            if text:
                entry[key] = {"FNumber": text}
        return entry

    # ------------------------------------------------------------------
    # Adoption of a bill the account already holds
    # ------------------------------------------------------------------
    def _kingdee_prepare_save(self):
        """Adopt the bill the account already numbers like this one, then save."""
        self._kingdee_adopt_existing()
        return super()._kingdee_prepare_save()

    def _kingdee_adopt_existing(self):
        """Link the bill of the account that already carries this number.

        Two versions of a product are two bills; the same version pushed twice must
        update, not duplicate, so a number the account already holds is adopted
        before the save.
        """
        self.ensure_one()
        if self.kingdee_master_id:
            return False
        number = self._kingdee_number()
        if not number:
            return False
        client = self.env[CLIENT_MODEL]
        try:
            payload = client.bill_query(
                BOM_FORM_ID, "FNumber,FID",
                filter_string="FNumber = '%s'" % number.replace("'", "''"),
                limit=1)
            rows = client.query_rows(payload, "FNumber,FID")
        except Exception:  # noqa: BLE001 - a lookup failure must not block a create
            _logger.warning("Kingdee bill lookup failed for %s", number, exc_info=True)
            return False
        if not rows or not rows[0].get("FID"):
            return False
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_master_id": str(rows[0]["FID"]),
        })
        return True

    # ------------------------------------------------------------------
    # Console entry point
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_boms(self, filter_string="", limit=0, dry_run=False,
                             include_disabled=False):
        """Read the bills of the account and make Odoo match them.

        The account is the reference for a bill of materials: a bill it holds is
        created here when it is missing, and the header and the components of the
        bill here are replaced by the ones of the account. The components are read
        in one pass and grouped by number, so the account is walked twice and not
        once per bill.

        A bill whose parent material or whose component is unknown here is skipped
        with the reason: creating it with a missing item would be a bill nobody can
        produce from.

        A bill the account holds as disabled is skipped like a draft unless
        ``include_disabled`` is set: reading it would bring back a version the
        account stopped proposing.
        """
        self = self.with_context(sn_kingdee_syncing=True, active_test=False)
        company = self.env.company
        client = self.env[CLIENT_MODEL]
        summary = {"read": 0, "created": 0, "updated": 0, "unchanged": 0,
                   "archived": 0, "skipped": 0, "failed": 0, "errors": []}
        component_filter = filter_string
        byproduct_filter = "FMATERIALIDCOBY.FNumber <> ''"
        if filter_string:
            byproduct_filter = "(%s) and %s" % (filter_string, byproduct_filter)

        headers = list(client.iter_bill_query(
            BOM_FORM_ID,
            "FNumber,FMATERIALID.FNumber,FMATERIALID.FErpClsID,FMATERIALID.FSuite,"
            "FBOMUSE,FQty,FUNITID.FNumber,FDocumentStatus,FForbidStatus,FID,FDescription",
            filter_string=filter_string))
        components = {}
        for row in client.iter_bill_query(
                BOM_FORM_ID,
                "FNumber,FMATERIALIDCHILD.FNumber,FNUMERATOR,FDENOMINATOR,"
                "FSCRAPRATE,FCHILDUNITID.FNumber,FMEMO,FISSkip",
                filter_string=component_filter):
            number = str(row.get("FNumber") or "").strip()
            child = str(row.get("FMATERIALIDCHILD.FNumber") or "").strip()
            if not number or not child:
                continue
            numerator = float(row.get("FNUMERATOR") or 0) or 1.0
            denominator = float(row.get("FDENOMINATOR") or 0) or 1.0
            lines_of_bom = components.setdefault(number, [])
            lines_of_bom.append({
                "code": child,
                # The pair travels as it is: the account states the usage as
                # numerator / denominator and Odoo keeps the same fraction.
                "numerator": numerator,
                "denominator": denominator,
                "quantity": numerator / denominator,
                "loss_rate": float(row.get("FSCRAPRATE") or 0.0),
                "unit": str(row.get("FCHILDUNITID.FNumber") or "").strip(),
                "remark": str(row.get("FMEMO") or ""),
                "skip": str(row.get("FISSkip") or "").strip().lower()
                        in ("true", "1", "yes"),
                # The account returns its entries in its own Seq order; the bill keeps
                # that order so the shop floor and the account read the same list.
                "sequence": (len(lines_of_bom) + 1) * 10,
            })
        cobys = {}
        for row in client.iter_bill_query(
                BOM_FORM_ID,
                "FNumber,FCOBYTYPE,FMATERIALIDCOBY.FNumber,FQTYCOBY,"
                "FCOSTRATECOBY,FUNITIDCOBY.FNumber,FISBACKFLUSH,"
                "FOutPutOptQueue,FPPROCESSID,FTASKIDCOBY.FNumber,"
                "FEFFECTDATECOBY,FEXPIREDATECOBY,FNOTECOBY,"
                "FBOMIDCoby.FNumber,FBaseQtyCoby,FBaseUnitIdCoby.FNumber",
                filter_string=byproduct_filter):
            number = str(row.get("FNumber") or "").strip()
            material_code = str(row.get("FMATERIALIDCOBY.FNumber") or "").strip()
            if not number or not material_code:
                continue
            cobys_of_bom = cobys.setdefault(number, [])
            cobys_of_bom.append({
                "code": material_code,
                "quantity": float(row.get("FQTYCOBY") or 0.0),
                "cost_share": float(row.get("FCOSTRATECOBY") or 0.0),
                "unit": str(row.get("FUNITIDCOBY.FNumber") or "").strip(),
                "extras": self._kingdee_byproduct_extras(row),
                "sequence": (len(cobys_of_bom) + 1) * 10,
            })

        done = 0
        for header in headers:
            if limit and done >= limit:
                break
            number = str(header.get("FNumber") or "").strip()
            parent_code = str(header.get("FMATERIALID.FNumber") or "").strip()
            if not number or not parent_code:
                continue
            if not include_disabled and (
                    str(header.get("FForbidStatus") or "").strip() == KINGDEE_FORBIDDEN_STATUS
                    or str(header.get("FDocumentStatus") or "") == "Z"):
                summary["skipped"] += 1
                continue
            done += 1
            summary["read"] += 1
            try:
                with self.env.cr.savepoint():
                    outcome = self._kingdee_import_bom(
                        number, parent_code, header,
                        components.get(number) or [], dry_run,
                        cobys.get(number) or [])
                summary[outcome] += 1
            except Exception as error:  # noqa: BLE001 - one bill must not stop the run
                summary["failed"] += 1
                if len(summary["errors"]) < 20:
                    summary["errors"].append("%s: %s" % (number, error))
        return summary

    def _kingdee_import_bom(self, number, parent_code, header, components,
                            dry_run, cobys=None):
        """Create or update one bill; return ``created``/``updated``/``skipped``."""
        Product = self.env["product.template"].with_context(active_test=False)
        Variant = self.env["product.product"].with_context(active_test=False)
        company = self.env.company
        forbidden = (str(header.get("FForbidStatus") or "").strip()
                     == KINGDEE_FORBIDDEN_STATUS)

        product = Product.search([
            ("default_code", "=", parent_code),
            ("company_id", "in", [company.id, False]),
        ], limit=1)
        if not product:
            raise UserError(_("unknown parent material %(code)s") % {"code": parent_code})

        unit = self._kingdee_uom(header.get("FUNITID.FNumber"))
        values = {
            "product_tmpl_id": product.id,
            "product_qty": float(header.get("FQty") or 1.0) or 1.0,
            "product_uom_id": (unit or product.uom_id).id,
        }
        bom_use = str(header.get("FBOMUSE") or "").strip()
        if bom_use in dict(KINGDEE_BOM_USE_SELECTION):
            values["kingdee_bom_use"] = bom_use
        if "remark" in self._fields:
            values["remark"] = str(header.get("FDescription") or "")
        line_fields = self.env["mrp.bom.line"]._fields
        lines = []
        target = []
        byproduct_lines = []
        byproduct_target = []
        for component in components:
            child = Variant.search([
                ("default_code", "=", component["code"]),
                ("company_id", "in", [company.id, False]),
            ], limit=1)
            if not child:
                raise UserError(_("unknown component %(code)s") % {
                    "code": component["code"]})
            child_unit = self._kingdee_uom(component.get("unit")) or child.uom_id
            numerator, denominator = self._kingdee_usage_fraction(component)
            target.append(((component["code"] or "").strip(),
                           round(numerator, 6),
                           denominator,
                           round(component["loss_rate"], 4),
                           child_unit.id,
                           str(component.get("remark") or ""),
                           bool(component.get("skip"))))
            line_values = {
                "product_id": child.id,
                "loss_rate": component["loss_rate"],
                "product_uom_id": child_unit.id,
                "sequence": component.get("sequence", 10),
            }
            if "remark" in line_fields:
                line_values["remark"] = str(component.get("remark") or "")
            if "kingdee_is_skip" in line_fields:
                line_values["kingdee_is_skip"] = bool(component.get("skip"))
            line_values.update(
                self._kingdee_line_fraction_values(numerator, denominator))
            lines.append(Command.create(line_values))
        for coby in cobys or []:
            material = Variant.search([
                ("default_code", "=", coby["code"]),
                ("company_id", "in", [company.id, False]),
            ], limit=1)
            if not material:
                raise UserError(_("unknown by-product %(code)s") % {
                    "code": coby["code"]})
            coby_unit = self._kingdee_uom(coby.get("unit")) or material.uom_id
            quantity = float(coby.get("quantity") or 0.0)
            cost_share = float(coby.get("cost_share") or 0.0)
            byproduct_target.append(((coby["code"] or "").strip(),
                                     round(quantity, 8),
                                     coby_unit.id,
                                     round(cost_share, 4),
                                     self._kingdee_byproduct_extras_key(
                                         coby.get("extras"))))
            byproduct_lines.append(Command.create({
                "product_id": material.id,
                "product_qty": quantity,
                "product_uom_id": coby_unit.id,
                "cost_share": cost_share,
                "sequence": coby.get("sequence", 10),
                "kingdee_coby_data": coby.get("extras") or {},
            }))
        if not lines:
            raise UserError(_("the bill has no component in the account"))

        # The number is unique per account, so the bill is looked for in the
        # company of that account and never in the company of the other one.
        bom = self.search([("code", "=", number), ("company_id", "=", company.id)],
                          limit=1)
        if not bom:
            # A bill here whose reference does not follow the account convention is
            # adopted when it is the only bill of that product: the account names it,
            # so its number becomes this one instead of a second bill appearing.
            same_product = self.search([("product_tmpl_id", "=", product.id),
                                        ("company_id", "=", company.id)])
            if (len(same_product) == 1
                    and not BOM_NUMBER_PATTERN.match((same_product.code or "").strip())):
                bom = same_product
        if bom and not bom.active:
            summary_archived = True
        else:
            summary_archived = False
        # The material property (BD_MATERIAL.FErpClsID) and kit flag (FSuite) of
        # the parent are what the bill screen of the account shows; mirror them on
        # the BoM type.
        values["type"] = self._kingdee_bom_type(
            str(header.get("FMATERIALID.FErpClsID") or "").strip(),
            bom.type if bom else "normal",
            str(header.get("FMATERIALID.FSuite") or "").strip())
        stamp = {
            "code": number,
            "kingdee_number": number,
            # The status of the account (FDocumentStatus) is what the panel shows:
            # a bill read in the account may already be audited there.
            "kingdee_sync_state": self._kingdee_sync_state(header),
            # The disable state is read besides the status: it is what tells a bill
            # the account stopped proposing from one it still uses.
            "kingdee_forbidden": forbidden,
            "kingdee_last_sync_at": fields.Datetime.now(),
            "kingdee_sync_message": _("Read from Kingdee."),
        }
        master_id = str(header.get("FID") or "").strip()
        if master_id:
            stamp["kingdee_master_id"] = master_id
        if bom:
            # Nothing to write when the bill here already says what the account
            # says: rewriting 6 000 identical bills would only churn the database.
            # A component may appear twice (two operations of the same item), so the
            # comparison keeps every row instead of collapsing them by code.
            current = sorted(self._kingdee_line_key(line)
                             for line in bom.bom_line_ids)
            lines_same = current == sorted(target)
            current_byproducts = sorted(
                self._kingdee_byproduct_key(byproduct)
                for byproduct in bom.byproduct_ids)
            byproducts_same = current_byproducts == sorted(byproduct_target)
            core_same = (
                bom.product_tmpl_id.id == product.id
                and bom.product_uom_id.id == values["product_uom_id"]
                and abs((bom.product_qty or 0) - values["product_qty"]) < 1e-6)
            target_bom_use = values.get("kingdee_bom_use")
            remark_same = (
                "remark" not in self._fields
                or (bom.remark or "") == values.get("remark", ""))
            meta_same = (
                bom.type == values["type"]
                and remark_same
                and (target_bom_use is None
                     or (bom.kingdee_bom_use or "") == target_bom_use))
            if core_same and lines_same and byproducts_same and meta_same:
                if not bom.kingdee_number or bom.kingdee_sync_state != "saved":
                    bom.write({
                        "kingdee_number": stamp["kingdee_number"],
                        "kingdee_sync_state": stamp["kingdee_sync_state"],
                        "kingdee_forbidden": stamp["kingdee_forbidden"],
                        "kingdee_last_sync_at": stamp["kingdee_last_sync_at"],
                        "kingdee_sync_message": stamp["kingdee_sync_message"],
                    })
                return "archived" if summary_archived else "unchanged"
            if dry_run:
                return "updated"
            if core_same and lines_same and meta_same:
                # Only header values or by-products changed: keep the component
                # lines, whose ids other records may reference.
                header_values = dict(values, **stamp)
                if not byproducts_same:
                    header_values["byproduct_ids"] = (
                        [Command.clear()] + byproduct_lines)
                bom.with_context(active_test=False).write(header_values)
                return "archived" if summary_archived else "updated"
        if dry_run:
            return "updated" if bom else "created"
        if bom:
            bom.with_context(active_test=False).write(dict(
                values,
                bom_line_ids=[Command.clear()] + lines,
                byproduct_ids=[Command.clear()] + byproduct_lines,
                **stamp))
            return "archived" if summary_archived else "updated"
        create_values = dict(
            values, bom_line_ids=lines, byproduct_ids=byproduct_lines, **stamp)
        self.create(create_values)
        return "created"

    def _kingdee_uom(self, number):
        """Unit of measure of the account, by the number it carries."""
        number = (number or "").strip()
        if not number:
            return self.env["uom.uom"]
        return self.env["uom.uom"].with_context(active_test=False).search(
            [("kingdee_number", "=", number)], limit=1)

    @api.model
    def _kingdee_push_boms(self, filter_string="", limit=0, dry_run=False):
        """Save the bills of materials that are not in sync yet, oldest first.

        Only pending bills: the archived ones the account still proposes are left to
        the archive they came from and to the "Disable in Kingdee" button, so a run
        never disables a batch of old versions behind the back of the team.
        """
        boms = self.search(
            [("kingdee_sync_state", "in", ("not_synced", "error"))],
            limit=limit or 20, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s bill(s) of materials to send.") % len(boms))
        if not boms:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every bill of materials is already in sync."))
        return boms.action_kingdee_save()

    def _kingdee_request_push(self):
        """Send the bill again after one of its components or by-products changed."""
        return self._kingdee_auto_push_after_write(
            {"bom_line_ids": True, "byproduct_ids": True})


class MrpBomByproduct(models.Model):
    """A co-product / by-product of a bill: a change sends the whole bill.

    The account receives the bill, by-products included, in a single Save, so a
    by-product written on its own is what makes the parent bill the record to send.
    """

    _name = "mrp.bom.byproduct"
    _inherit = ["mrp.bom.byproduct"]

    kingdee_coby_data = fields.Json(
        string="Kingdee By-product Data",
        help="Kingdee-only values of the by-product (co-product type, output "
             "process, dates, remark) kept so a push sends them back unchanged.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        byproducts = super().create(vals_list)
        byproducts.bom_id._kingdee_request_push()
        return byproducts

    def write(self, vals):
        result = super().write(vals)
        self.bom_id._kingdee_request_push()
        return result

    def unlink(self):
        boms = self.bom_id
        result = super().unlink()
        boms.exists()._kingdee_request_push()
        return result


class MrpBomLine(models.Model):
    """A component of a bill of materials: a change sends the whole bill.

    The account receives the bill, tree included, in a single Save, so a component
    written on its own (the list view of the lines, an import, a script) is what
    makes the parent bill the record to send.
    """

    _name = "mrp.bom.line"
    _inherit = ["mrp.bom.line"]

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.bom_id._kingdee_request_push()
        return lines

    def write(self, vals):
        result = super().write(vals)
        self.bom_id._kingdee_request_push()
        return result

    def unlink(self):
        boms = self.bom_id
        result = super().unlink()
        boms.exists()._kingdee_request_push()
        return result


class MrpBomLine(models.Model):
    """The component line, numbered the way the account lists it."""

    _inherit = "mrp.bom.line"

    x_line_no = fields.Integer(
        string="Line No.", compute="_compute_x_line_no", store=True,
        help="Position of the component in the list, in the order the account returns it.")
    kingdee_is_skip = fields.Boolean(
        string="Skip Level in Kingdee", copy=False,
        help="Kingdee level skip of this component line (FISSkip): the bill of the "
             "component is expanded instead of the component being planned or issued. "
             "A kit (phantom) component is sent with it regardless; the value read "
             "from Kingdee is kept so a push sends it back unchanged.")
    # Kingdee columns of the parent bill on the component lines, so the flat
    # PLM Bill of Materials list keeps the fields of the BOM list.
    kingdee_sync_state = fields.Selection(
        related="bom_id.kingdee_sync_state", store=True, readonly=True)
    kingdee_forbidden = fields.Boolean(
        related="bom_id.kingdee_forbidden", store=True, readonly=True)
    kingdee_number = fields.Char(
        related="bom_id.kingdee_number", store=True, readonly=True)

    @api.depends("bom_id", "sequence")
    def _compute_x_line_no(self):
        for bom in self.bom_id:
            for index, line in enumerate(bom.bom_line_ids.sorted("sequence"), start=1):
                line.x_line_no = index
