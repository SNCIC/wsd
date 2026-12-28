# -*- coding: utf-8 -*-
"""Purchase order change orders (``PUR_POXChange``, the new change order).

The account lets a confirmed purchase order be changed after it holds downstream
documents only through its **new change order** (``PUR_POXChange``): the account
keeps 254 audited and effective change orders and no document of the legacy
``PUR_POChange``. A change copies the editable fields of the order into a
versioned document numbered ``<order number>_V001``, ``_V002``...; the buyer
changes the quantity, price, tax, discount or expected date of a line, deletes a
line or adds one, gives a required change reason, then submits it. Once the
document is approved and effective, the account applies the change to the
purchase order and raises its version number; after that the change order can no
longer be unaudited or deleted. The entries of the change order name their
original order entry (``FPKIDX``), their type (``FCHANGETYPE``: ``A`` add, ``B``
modify, ``C`` delete) and the previous quantity and prices (``FQtyX``,
``FPriceX``, ``FTaxPriceX``).

This module reproduces that document in Odoo:

* ``sn.purchase.order.change`` is the change document, one open change per
  purchase order, with the snapshot of every original line (``old_*`` fields)
  and the editable new values;
* approving and making the change effective writes the difference to the
  purchase order through the standard purchase flow (the official
  ``purchase_stock`` code updates open stock moves and creates the receipt of a
  new line), raises ``sn_change_version`` on the order and keeps the change
  document as its audit trail;
* the change is pushed to the account as ``PUR_POXChange`` with
  ``Save -> Submit -> Audit -> TakeEffect``; the payload carries only the
  changed lines, with their old values read from the live Kingdee order;
* when the company enables ``sn_po_change_enabled``, the fields the change order
  controls are locked on confirmed orders that exist in Kingdee, so the buyer
  goes through the change order instead of editing the order directly.
"""

import logging

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare, float_is_zero

from .kingdee_client import PURCHASE_ORDER_CHANGE_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_DOCUMENT_STATE

_logger = logging.getLogger(__name__)

CHANGE_STATE_SELECTION = [
    ("draft", "Draft"),
    ("submitted", "Submitted"),
    ("approved", "Approved"),
    ("effective", "Effective"),
    ("cancel", "Cancelled"),
]

CHANGE_TYPE_SELECTION = [
    ("A", "Add"),
    ("B", "Modify"),
    ("C", "Delete"),
]

OPEN_CHANGE_STATES = ("draft", "submitted", "approved")
PENDING_CHANGE_STATES = ("draft", "submitted", "approved")

# Fields a change order controls on a confirmed purchase order that exists in
# Kingdee. They mirror the editable fields of the new change order and the
# fields the purchase order payload reads.
ORDER_CHANGE_FIELDS = (
    "partner_id", "currency_id", "company_id", "date_order", "date_approve",
    "contract_number", "user_id", "order_line",
)
LINE_CHANGE_FIELDS = (
    "product_id", "product_qty", "product_uom_id", "price_unit",
    "price_unit_tax_included", "price_unit_tax_excluded", "tax_ids", "discount",
    "date_planned", "sn_weight_pricing", "sn_weight", "sn_weight_price_tax_included",
    "sn_weight_price_tax_excluded", "sn_weight_price",
)

# Answers of the account that mean the document has already reached the step.
BENIGN_ACTION_ERRORS = (
    "已提交", "已经提交", "已审核", "已经审核", "已生效", "已经生效", "重复提交",
    "重复审核", "already submitted", "already audited", "already effective",
)

# Price precision used when comparing snapshot values.
PRICE_PRECISION = 6


def _sn_normalize_version(value):
    """Version number padded on three digits: ``5`` / ``005`` / ``5.0`` -> ``005``."""
    if value in (None, False, ""):
        return "000"
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    if text.isdigit():
        return text.zfill(3) if len(text) <= 3 else text
    return text or "000"


def _sn_entry_material_number(entry):
    material = (entry or {}).get("MaterialId")
    if isinstance(material, dict):
        return str(
            material.get("Number") or material.get("FNumber")
            or material.get("Name") or "").strip()
    for key in ("FMaterialId", "MaterialId"):
        value = (entry or {}).get(key)
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, dict):
            return str(value.get("Number") or value.get("FNumber") or "").strip()
    return ""


def _sn_entry_float(entry, *keys):
    for key in keys:
        value = (entry or {}).get(key)
        if value in (None, False, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


def _sn_date_text(value):
    if not value:
        return ""
    if isinstance(value, str):
        return value[:10]
    return fields.Date.to_string(value)


class PurchaseOrder(models.Model):
    """Purchase order extended with the change order history and the lock."""

    _inherit = "purchase.order"

    sn_change_version = fields.Char(
        string="Change Version", default="000", copy=False, readonly=True,
        tracking=True,
        help="Version of the order in Kingdee: 000 on a new order, then 001, 002... "
             "after each effective change order (FVersionNo).",
    )
    sn_change_ids = fields.One2many(
        "sn.purchase.order.change", "order_id", string="Change Orders",
        copy=False, readonly=True,
    )
    sn_change_count = fields.Integer(
        string="Change Order Count", compute="_compute_sn_change_count",
    )
    sn_open_change_count = fields.Integer(
        string="Open Change Orders", compute="_compute_sn_change_count",
    )
    sn_po_change_enabled = fields.Boolean(
        string="Change Orders Enabled",
        related="company_id.sn_po_change_enabled",
    )
    sn_po_change_locked = fields.Boolean(
        string="Change Order Locked", compute="_compute_sn_po_change_locked",
    )
    sn_last_change_date = fields.Datetime(
        string="Last Change Date", copy=False, readonly=True,
    )
    sn_last_changer_id = fields.Many2one(
        "res.users", string="Last Changer", copy=False, readonly=True,
    )
    sn_last_change_reason = fields.Text(
        string="Last Change Reason", copy=False, readonly=True,
    )

    @api.depends("sn_change_ids.state")
    def _compute_sn_change_count(self):
        for order in self:
            changes = order.sn_change_ids
            order.sn_change_count = len(changes)
            order.sn_open_change_count = len(
                changes.filtered(lambda change: change.state in OPEN_CHANGE_STATES))

    def _sn_is_in_kingdee(self):
        """Whether the account already holds a copy of the order."""
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip()
        )

    @api.depends(
        "state", "company_id.sn_po_change_enabled", "kingdee_sync_state",
        "kingdee_master_id", "kingdee_number",
    )
    def _compute_sn_po_change_locked(self):
        for order in self:
            order.sn_po_change_locked = bool(
                order.company_id.sn_po_change_enabled
                and order.state == "purchase"
                and order._sn_is_in_kingdee()
            )

    def _sn_changeable_lines(self):
        """Order lines a change order snapshots: product lines, not sections."""
        self.ensure_one()
        return self.order_line.filtered(
            lambda line: not line.display_type and line.product_id)

    def _sn_next_change_version(self):
        self.ensure_one()
        current = _sn_normalize_version(self.sn_change_version)
        try:
            number = int(current)
        except ValueError:
            number = 0
        return "%03d" % (number + 1)

    # ------------------------------------------------------------------
    # Change order actions
    # ------------------------------------------------------------------
    def action_sn_create_change(self):
        """Open a new change order for this confirmed order."""
        self.ensure_one()
        if self.state != "purchase":
            raise UserError(_(
                "Only a confirmed purchase order can be changed: %s is %s.",
                self.display_name, self.state,
            ))
        if self.locked:
            raise UserError(_(
                "Unlock purchase order %s before requesting a change.",
                self.display_name,
            ))
        if not self._sn_is_in_kingdee():
            raise UserError(_(
                "Purchase order %s must exist in Kingdee before it can be changed: "
                "push it first, or edit it while it is not in the account.",
                self.display_name,
            ))
        open_changes = self.sn_change_ids.filtered(
            lambda change: change.state in OPEN_CHANGE_STATES)
        if open_changes:
            raise UserError(_(
                "Purchase order %(order)s already has an open change order: "
                "%(changes)s.",
                order=self.display_name,
                changes=", ".join(open_changes.mapped("name")),
            ))
        change = self.env["sn.purchase.order.change"].with_company(
            self.company_id).create({"order_id": self.id})
        return {
            "type": "ir.actions.act_window",
            "name": _("Purchase Order Change"),
            "res_model": "sn.purchase.order.change",
            "res_id": change.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_sn_view_changes(self):
        """List the change orders of this purchase order."""
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "sn_wsd_kingdee.action_sn_purchase_order_change")
        action["domain"] = [("order_id", "=", self.id)]
        action["context"] = {"default_order_id": self.id}
        return action

    # ------------------------------------------------------------------
    # Guard against direct edits of a confirmed order in Kingdee
    # ------------------------------------------------------------------
    @staticmethod
    def _sn_value_changed(record, field_name, new_value):
        field = record._fields[field_name]
        if field.type == "many2one":
            if isinstance(new_value, models.BaseModel):
                new_id = new_value.id
            else:
                new_id = new_value or False
            return (record[field_name].id or False) != (new_id or False)
        if field.type == "one2many":
            return bool(new_value)
        if field.type == "many2many":
            values = new_value or []
            if len(values) == 1 and isinstance(values[0], (list, tuple)) \
                    and values[0] and values[0][0] == 6:
                return set(record[field_name].ids) != set(values[0][2] or [])
            if values and all(isinstance(value, int) for value in values):
                return set(record[field_name].ids) != set(values)
            return True
        if field.type == "datetime":
            current = record[field_name] or False
            candidate = fields.Datetime.to_datetime(new_value) if new_value else False
            return current != candidate
        if field.type == "date":
            current = record[field_name] or False
            candidate = fields.Date.to_date(new_value) if new_value else False
            return current != candidate
        if field.type == "boolean":
            return bool(record[field_name]) != bool(new_value)
        if field.type in ("float", "monetary"):
            return float_compare(
                record[field_name] or 0.0, new_value or 0.0,
                precision_digits=PRICE_PRECISION) != 0
        return (record[field_name] or False) != (new_value or False)

    def _sn_check_order_direct_change(self, vals):
        if (self.env.context.get("sn_po_change_apply")
                or self.env.context.get("sn_kingdee_syncing")):
            return
        for order in self:
            if "name" in vals:
                new_name = (vals.get("name") or "").strip()
                if new_name and new_name != (order.name or "").strip():
                    has_history = (
                        _sn_normalize_version(order.sn_change_version) != "000"
                        or any(change.state != "cancel" for change in order.sn_change_ids))
                    if has_history and not (
                            self.env.context.get("sn_purchase_release_number")
                            or self.env.context.get("sn_kingdee_skip_numbering")):
                        raise UserError(_(
                            "Purchase order %(order)s already has change orders: its "
                            "number cannot be changed anymore.",
                            order=order.display_name,
                        ))
            if not (order.company_id.sn_po_change_enabled
                    and order.state == "purchase" and order._sn_is_in_kingdee()):
                continue
            changed = [
                order._fields[field_name].string or field_name
                for field_name in ORDER_CHANGE_FIELDS
                if field_name in vals and field_name in order._fields
                and self._sn_value_changed(order, field_name, vals[field_name])
            ]
            if changed:
                raise UserError(_(
                    "Purchase order %(order)s is confirmed and exists in Kingdee: "
                    "%(fields)s can only be changed through a purchase order "
                    "change order. Use Request Change on the order.",
                    order=order.display_name,
                    fields=", ".join(changed),
                ))

    def write(self, vals):
        self._sn_check_order_direct_change(vals)
        return super().write(vals)

    # ------------------------------------------------------------------
    # Kingdee entry ids of the lines
    # ------------------------------------------------------------------
    def _sn_store_kingdee_entry_ids(self, data, hints=None):
        """Remember the Kingdee entry ids of every line, and return the mapping.

        The change order names the original entry of each changed line by its
        ``FPKIDX``. A line created by requisition conversion already keeps its
        entry ids in ``kingdee_entries``; a line added by an earlier change order
        or pushed on the direct path did not, so the ids are matched on the live
        order (by product and quantity) and stored on the new field.
        """
        self.ensure_one()
        hints = {
            int(key): [str(item) for item in (value or []) if str(item)]
            for key, value in (hints or {}).items()
        }
        raw_entries = data.get("POOrderEntry") or data.get("FPOOrderEntry") or []
        entries = [
            entry for entry in raw_entries
            if isinstance(entry, dict) and entry.get("Id")
        ]
        by_id = {str(entry.get("Id")): entry for entry in entries}
        lines = self.order_line.filtered(
            lambda line: not line.display_type and line.product_id)
        mapping = {}
        claimed = set()

        def _claim(line, ids):
            ids = [str(item) for item in ids if str(item) in by_id and str(item) not in claimed]
            if ids:
                mapping[line.id] = ids
                claimed.update(ids)

        for line in lines:
            if line.id in hints:
                _claim(line, hints[line.id])
        for line in lines:
            if line.id in mapping:
                continue
            stored = [
                token.strip()
                for token in (line.sn_kingdee_entry_ids or "").split(",")
                if token.strip() in by_id
            ]
            _claim(line, stored)
        for line in lines:
            if line.id in mapping:
                continue
            entry_ids = []
            for item in line.kingdee_entries or []:
                if isinstance(item, dict) and item.get("entry_id"):
                    entry_ids.append(str(item["entry_id"]))
            _claim(line, entry_ids)
        for line in lines:
            if line.id in mapping:
                continue
            number = self._kd_product_number(line.product_id)
            candidates = [
                key for key, entry in by_id.items()
                if key not in claimed
                and _sn_entry_material_number(entry) == number
            ]
            if not candidates:
                continue
            candidates.sort(key=lambda key: (
                abs(_sn_entry_float(by_id[key], "Qty", "FQty")
                    - (line.product_qty or 0.0)),
                int(by_id[key].get("Seq") or 0),
                int(key) if key.isdigit() else 0,
            ))
            _claim(line, [candidates[0]])
        for line in lines:
            value = ",".join(mapping.get(line.id, []))
            if (line.sn_kingdee_entry_ids or "") != value:
                line.with_context(
                    sn_kingdee_syncing=True, sn_po_change_apply=True,
                ).write({"sn_kingdee_entry_ids": value})
        return mapping

    def _kingdee_store_readback(self, data):
        super()._kingdee_store_readback(data)
        self._sn_store_kingdee_entry_ids(data)

    # ------------------------------------------------------------------
    # Synchronization after a change order
    # ------------------------------------------------------------------
    def _sn_apply_change_fields(self, change):
        """Write the effective change version and its audit values on the order."""
        self.ensure_one()
        self.with_context(
            sn_po_change_apply=True, sn_kingdee_syncing=True,
        ).write({
            "sn_change_version": change.version_no,
            "sn_last_change_date": fields.Datetime.now(),
            "sn_last_changer_id": (change.approver_id or self.env.user).id,
            "sn_last_change_reason": change.change_reason,
        })


class PurchaseOrderLine(models.Model):
    """Purchase order line: Kingdee entry ids and the change order lock."""

    _inherit = "purchase.order.line"

    sn_kingdee_entry_ids = fields.Char(
        string="Kingdee Entry IDs", copy=False, readonly=True,
        help="Internal ids of the Kingdee purchase order entries this line is "
             "converted into, comma separated (empty until the order is read "
             "back from Kingdee). The change order sends them as PKIDX.",
    )
    sn_change_locked = fields.Boolean(
        string="Change Order Locked", compute="_compute_sn_change_locked",
    )

    @api.depends(
        "order_id.state", "order_id.sn_po_change_locked",
    )
    def _compute_sn_change_locked(self):
        for line in self:
            line.sn_change_locked = bool(line.order_id.sn_po_change_locked)

    def _sn_change_snapshot_values(self):
        """Values a change order line keeps of this order line as its original."""
        self.ensure_one()
        taxes = [Command.set(self.tax_ids.ids)]
        return {
            "order_line_id": self.id,
            "is_new_line": False,
            "product_id": self.product_id.id,
            "name": self.name,
            "product_qty": self.product_qty,
            "product_uom_id": self.product_uom_id.id,
            "price_unit": self.price_unit,
            "price_unit_tax_included": self.price_unit_tax_included,
            "price_unit_tax_excluded": self.price_unit_tax_excluded,
            "tax_ids": taxes,
            "discount": self.discount,
            "date_planned": self.date_planned,
            "old_product_id": self.product_id.id,
            "old_name": self.name,
            "old_product_qty": self.product_qty,
            "old_product_uom_id": self.product_uom_id.id,
            "old_price_unit": self.price_unit,
            "old_price_unit_tax_included": self.price_unit_tax_included,
            "old_price_unit_tax_excluded": self.price_unit_tax_excluded,
            "old_tax_ids": [Command.set(self.tax_ids.ids)],
            "old_discount": self.discount,
            "old_date_planned": self.date_planned,
        }

    def _sn_check_line_direct_change(self, vals):
        if (self.env.context.get("sn_po_change_apply")
                or self.env.context.get("sn_kingdee_syncing")):
            return
        for line in self:
            order = line.order_id
            if not (order and order.company_id.sn_po_change_enabled
                    and order.state == "purchase" and order._sn_is_in_kingdee()):
                continue
            changed = [
                line._fields[field_name].string or field_name
                for field_name in LINE_CHANGE_FIELDS
                if field_name in vals and field_name in line._fields
                and PurchaseOrder._sn_value_changed(line, field_name, vals[field_name])
            ]
            if changed:
                raise UserError(_(
                    "Purchase order %(order)s is confirmed and exists in Kingdee: "
                    "its lines cannot be edited directly (%(fields)s). Use Request "
                    "Change to create a purchase order change order.",
                    order=order.display_name,
                    fields=", ".join(changed),
                ))

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.context.get("sn_po_change_apply")
                or self.env.context.get("sn_kingdee_syncing")):
            for vals in vals_list:
                order = self.env["purchase.order"].browse(vals.get("order_id"))
                if (order and order.company_id.sn_po_change_enabled
                        and order.state == "purchase" and order._sn_is_in_kingdee()):
                    raise UserError(_(
                        "Purchase order %s is confirmed and exists in Kingdee: add "
                        "its lines through a purchase order change order.",
                        order.display_name,
                    ))
        return super().create(vals_list)

    def write(self, vals):
        self._sn_check_line_direct_change(vals)
        return super().write(vals)

    def unlink(self):
        if not (self.env.context.get("sn_po_change_apply")
                or self.env.context.get("sn_kingdee_syncing")):
            for line in self:
                order = line.order_id
                if (order and order.company_id.sn_po_change_enabled
                        and order.state == "purchase" and order._sn_is_in_kingdee()):
                    raise UserError(_(
                        "Purchase order %s is confirmed and exists in Kingdee: delete "
                        "its lines through a purchase order change order.",
                        order.display_name,
                    ))
        return super().unlink()

    @api.ondelete(at_uninstall=False)
    def _unlink_except_purchase(self):
        if self.env.context.get("sn_po_change_apply"):
            return
        return super()._unlink_except_purchase()


class SnPurchaseOrderChange(models.Model):
    """A versioned change of a confirmed purchase order."""

    _name = "sn.purchase.order.change"
    _description = "Purchase Order Change Order"
    _inherit = ["sn.wsd.kingdee.sync.mixin", "mail.thread", "mail.activity.mixin"]
    _order = "date desc, id desc"
    _check_company_auto = True

    _kingdee_form_id = PURCHASE_ORDER_CHANGE_FORM_ID
    _kingdee_number_field = None

    name = fields.Char(
        string="Change Number", required=True, copy=False, readonly=True, index=True,
        default=lambda self: _("New"),
        help="Change order number: the Kingdee purchase order number followed by "
             "_V001, _V002... (FBillNo).",
    )
    order_id = fields.Many2one(
        "purchase.order", string="Purchase Order", required=True, index=True,
        ondelete="restrict", check_company=True,
    )
    order_name = fields.Char(
        string="Original Order Number", readonly=True,
        help="Number of the purchase order when the change was requested.",
    )
    partner_id = fields.Many2one(
        "res.partner", string="Vendor", related="order_id.partner_id",
        store=True, readonly=True,
    )
    currency_id = fields.Many2one(
        "res.currency", string="Currency", related="order_id.currency_id",
        readonly=True,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
        default=lambda self: self.env.company,
    )
    date = fields.Date(
        string="Date", required=True, default=fields.Date.context_today,
        tracking=True,
    )
    change_reason = fields.Text(
        string="Change Reason", tracking=True,
        help="Why the order changes (FChangeReason); mandatory in Kingdee too.",
    )
    state = fields.Selection(
        CHANGE_STATE_SELECTION, string="Status", default="draft", required=True,
        copy=False, readonly=True, tracking=True, index=True,
    )
    version_no = fields.Char(
        string="Version", required=True, copy=False, readonly=True,
        help="Version the order reaches when the change becomes effective (001, 002...).",
    )
    base_version_no = fields.Char(
        string="Base Version", copy=False, readonly=True, default="000",
        help="Version of the purchase order the change was prepared on. The push "
             "refuses the change when the order in Kingdee moved to another version "
             "in the meantime.",
    )
    line_ids = fields.One2many(
        "sn.purchase.order.change.line", "change_id", string="Lines", copy=True,
    )
    line_count = fields.Integer(string="Line Count", compute="_compute_line_count")
    changed_line_count = fields.Integer(
        string="Changed Line Count", compute="_compute_line_count",
    )
    requested_by = fields.Many2one(
        "res.users", string="Requested By", default=lambda self: self.env.user,
        readonly=True, copy=False,
    )
    submitted_by = fields.Many2one(
        "res.users", string="Submitted By", readonly=True, copy=False,
    )
    submitted_at = fields.Datetime(string="Submitted At", readonly=True, copy=False)
    approver_id = fields.Many2one(
        "res.users", string="Approved By", readonly=True, copy=False,
    )
    approved_at = fields.Datetime(string="Approved At", readonly=True, copy=False)
    effective_at = fields.Datetime(
        string="Effective At", readonly=True, copy=False,
    )
    kingdee_required = fields.Boolean(
        string="Kingdee Change Required", readonly=True, copy=False,
        help="Whether the change was sent to Kingdee as PUR_POXChange.",
    )

    _sn_name_unique = models.Constraint(
        "UNIQUE(name)", "The change order number must be unique.",
    )

    @api.depends("line_ids.change_type")
    def _compute_line_count(self):
        for change in self:
            change.line_count = len(change.line_ids)
            change.changed_line_count = len(
                change.line_ids.filtered(lambda line: line.change_type))

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for raw_vals in vals_list:
            vals = dict(raw_vals)
            auto_copy = False
            order = self.env["purchase.order"]
            if not vals.get("name") or vals.get("name") == _("New"):
                order = self.env["purchase.order"].browse(vals.get("order_id"))
                if not order:
                    raise UserError(_(
                        "Select a purchase order to open a change order: use "
                        "Request Change on a confirmed purchase order."))
                if order.state != "purchase":
                    raise UserError(_(
                        "Only a confirmed purchase order can be changed: %s is %s.",
                        order.display_name, order.state,
                    ))
                if order.locked:
                    raise UserError(_(
                        "Unlock purchase order %s before requesting a change.",
                        order.display_name,
                    ))
                if not order._sn_is_in_kingdee():
                    raise UserError(_(
                        "Purchase order %s must exist in Kingdee before it can be "
                        "changed: push it first.", order.display_name,
                    ))
                open_changes = order.sn_change_ids.filtered(
                    lambda change: change.state in OPEN_CHANGE_STATES)
                if open_changes:
                    raise UserError(_(
                        "Purchase order %(order)s already has an open change order: "
                        "%(changes)s.",
                        order=order.display_name,
                        changes=", ".join(open_changes.mapped("name")),
                    ))
                version = order._sn_next_change_version()
                number = "%s_V%s" % (
                    (order.kingdee_number or order.name or "").strip(), version)
                vals["name"] = number
                vals["order_name"] = order.name
                vals["version_no"] = version
                vals["base_version_no"] = _sn_normalize_version(order.sn_change_version)
                vals.setdefault("company_id", order.company_id.id)
                vals.setdefault("requested_by", self.env.user.id)
                auto_copy = not vals.get("line_ids")
            else:
                order = self.env["purchase.order"].browse(vals.get("order_id"))
            prepared.append((vals, auto_copy, order))
        records = super().create([vals for vals, _auto, _order in prepared])
        for record, (_vals, auto_copy, order) in zip(records, prepared):
            if not auto_copy or not order:
                continue
            snapshots = []
            for index, order_line in enumerate(
                    order._sn_changeable_lines(), start=1):
                values = order_line._sn_change_snapshot_values()
                values["change_id"] = record.id
                values["sequence"] = index * 10
                snapshots.append(values)
            if snapshots:
                self.env["sn.purchase.order.change.line"].with_company(
                    record.company_id).create(snapshots)
        return records

    @api.constrains("order_id", "state")
    def _check_one_open_change(self):
        for change in self:
            if change.state not in OPEN_CHANGE_STATES:
                continue
            others = self.search_count([
                ("id", "!=", change.id),
                ("order_id", "=", change.order_id.id),
                ("state", "in", list(OPEN_CHANGE_STATES)),
            ])
            if others:
                raise UserError(_(
                    "Purchase order %s already has another open change order.",
                    change.order_id.display_name,
                ))

    def _kingdee_number(self):
        self.ensure_one()
        return (self.kingdee_number or self.name or "").strip()

    def _kingdee_status_number_field(self):
        return "FBillNo"

    # ------------------------------------------------------------------
    # Edit guard
    # ------------------------------------------------------------------
    @api.model
    def _sn_check_draft_fields(self, vals):
        if self.env.context.get("sn_po_change_transition"):
            return
        editable = {"change_reason", "date"}
        locked = set(vals) - editable - {"line_ids"}
        if locked and self.filtered(lambda change: change.state != "draft"):
            raise UserError(_(
                "A purchase order change order can only be edited while it is a draft."))

    def write(self, vals):
        if any(change.state != "draft" for change in self):
            if not self.env.context.get("sn_po_change_transition"):
                allowed = {
                    "state", "submitted_by", "submitted_at", "approver_id",
                    "approved_at", "effective_at", "kingdee_required",
                    "kingdee_number", "kingdee_master_id", "kingdee_sync_state",
                    "kingdee_last_sync_at", "kingdee_sync_message",
                    "kingdee_auto_push_attempts", "kingdee_auto_push_retry_at",
                }
                forbidden = set(vals) - allowed
                if forbidden:
                    raise UserError(_(
                        "A purchase order change order can only be edited while it "
                        "is a draft."))
        return super().write(vals)

    def unlink(self):
        not_draft = self.filtered(lambda change: change.state != "draft")
        if not_draft:
            raise UserError(_(
                "%s cannot be deleted: only a draft change order can be deleted.",
                ", ".join(not_draft.mapped("display_name")),
            ))
        return super().unlink()

    # ------------------------------------------------------------------
    # Permissions and workflow
    # ------------------------------------------------------------------
    def _sn_check_manager(self):
        if self.env.su or self.env.user.has_group("purchase.group_purchase_manager"):
            return
        raise AccessError(_(
            "Only a Purchase Manager can approve a purchase order change order."))

    def action_submit(self):
        """Submit the draft change order for approval."""
        self.ensure_one()
        if self.state != "draft":
            raise UserError(_("%s is not a draft.", self.display_name))
        self._sn_validate_basic()
        self.with_context(sn_po_change_transition=True).write({
            "state": "submitted",
            "submitted_by": self.env.user.id,
            "submitted_at": fields.Datetime.now(),
        })
        self.message_post(body=_("Submitted for approval."))
        return True

    def action_approve(self):
        """Approve the change; make it effective unless the company delays it."""
        self.ensure_one()
        self._sn_check_manager()
        if self.state != "submitted":
            raise UserError(_("%s is not submitted.", self.display_name))
        self.with_context(sn_po_change_transition=True).write({
            "state": "approved",
            "approver_id": self.env.user.id,
            "approved_at": fields.Datetime.now(),
        })
        if self.company_id.sn_po_change_manual_effect:
            self.message_post(body=_(
                "Approved; it waits for a Purchase Manager to make it effective."))
            return True
        self._sn_make_effective()
        return True

    def action_make_effective(self):
        """Make an approved change effective."""
        self.ensure_one()
        self._sn_check_manager()
        if self.state != "approved":
            raise UserError(_(
                "%s must be approved before it can be made effective.",
                self.display_name,
            ))
        self._sn_make_effective()
        return True

    def action_cancel(self):
        """Cancel a change order that is not effective yet."""
        self.ensure_one()
        if self.state == "effective":
            raise UserError(_(
                "%s is effective: it cannot be cancelled anymore.",
                self.display_name,
            ))
        if self.state == "cancel":
            return True
        if self.state in ("submitted", "approved"):
            self._sn_check_manager()
        values = {"state": "cancel"}
        if not self.kingdee_number:
            # A change cancelled before it reached the account keeps its audit
            # trail, but releases its version number: the order version did not
            # move, so the next change is prepared on the same next version.
            values["name"] = "%s-C%s" % (self.name, self.id)
        self.with_context(sn_po_change_transition=True).write(values)
        if values.get("name"):
            # The released number must be visible to a change created in the same
            # transaction (a script or a test): flush the rename before the next
            # document claims it.
            self.flush_recordset(["name"])
        self.message_post(body=_("Change order cancelled."))
        return True

    def _sn_make_effective(self):
        """Apply the change to the order and push it to Kingdee."""
        self.ensure_one()
        if self.state not in ("submitted", "approved"):
            raise UserError(_("%s cannot be made effective from this status.",
                              self.display_name))
        self._sn_validate_for_effective()
        push_result = None
        if self._sn_kingdee_required():
            push_result = self._sn_push_kingdee_change()
        self._sn_apply_to_order()
        if push_result:
            hints = self._sn_entry_hints_after_apply(push_result.get("new_entries") or [])
            self.order_id._sn_store_kingdee_entry_ids(
                push_result["po_data"], hints=hints)
            live_version = _sn_normalize_version(
                push_result["po_data"].get("VersionNo")
                or push_result["po_data"].get("FVersionNo"))
            if live_version != _sn_normalize_version(self.version_no):
                raise UserError(_(
                    "Kingdee purchase order %(order)s is at version %(live)s after "
                    "making change order %(change)s effective, expected %(expected)s.",
                    order=self.order_name or self.order_id.display_name,
                    live=live_version,
                    change=self.name,
                    expected=self.version_no,
                ))
        self.with_context(sn_po_change_transition=True).write({
            "state": "effective",
            "effective_at": fields.Datetime.now(),
            "kingdee_required": bool(push_result),
        })
        message = _(
            "Change order %(name)s made purchase order %(order)s effective at "
            "version %(version)s.",
            name=self.name,
            order=self.order_id.display_name,
            version=self.version_no,
        )
        self.order_id.message_post(body=message)
        self.message_post(body=message)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def _sn_changed_lines(self):
        self.ensure_one()
        return self.line_ids.filtered(lambda line: line.change_type)

    def _sn_validate_basic(self):
        self.ensure_one()
        if not (self.change_reason or "").strip():
            raise UserError(_("Enter the reason of the purchase order change."))
        changed = self._sn_changed_lines()
        if not changed:
            raise UserError(_(
                "%s does not change anything: edit a line, delete a line or add "
                "a line.", self.display_name,
            ))
        for line in changed:
            if line.change_type == "A":
                if not line.product_id or not line.product_uom_id:
                    raise UserError(_(
                        "Line %s needs a product and a unit.", line.display_name))
                if line.product_qty <= 0:
                    raise UserError(_(
                        "The quantity of line %s must be greater than zero.",
                        line.display_name))
                if not line.date_planned:
                    raise UserError(_(
                        "Line %s needs an expected arrival date.", line.display_name))
            elif line.change_type == "B":
                if not line.order_line_id or line.order_line_id.order_id != self.order_id:
                    raise UserError(_(
                        "Line %s has no original purchase order line anymore.",
                        line.display_name))
                if line.product_qty <= 0:
                    raise UserError(_(
                        "The new quantity of line %s must be greater than zero; "
                        "delete the line instead.", line.display_name))
                if line.product_id != line.old_product_id \
                        or line.product_uom_id != line.old_product_uom_id:
                    raise UserError(_(
                        "The product and unit of an existing line cannot be changed: "
                        "delete the line and add a new one."))
            elif line.change_type == "C":
                if not line.order_line_id:
                    raise UserError(_(
                        "Line %s has no original purchase order line to delete.",
                        line.display_name))
        return True

    def _sn_validate_for_effective(self):
        self.ensure_one()
        self._sn_validate_basic()
        order = self.order_id
        if order.state != "purchase":
            raise UserError(_(
                "Purchase order %s is not confirmed anymore: the change cannot be "
                "made effective.", order.display_name))
        if order.locked:
            raise UserError(_(
                "Purchase order %s is locked: unlock it before making the change "
                "effective.", order.display_name))
        for line in self._sn_changed_lines():
            order_line = line.order_line_id
            if line.change_type == "A":
                if line.product_id.company_id and line.product_id.company_id != order.company_id:
                    raise UserError(_(
                        "Product %s belongs to another company.",
                        line.product_id.display_name))
                continue
            if line.change_type == "B":
                if not order_line:
                    raise UserError(_(
                        "The original line of %s no longer exists.", line.display_name))
                if line._sn_line_moved(order_line):
                    raise UserError(_(
                        "Purchase order line %(line)s changed after change order "
                        "%(change)s was prepared: cancel this change order and "
                        "request a new one.",
                        line=order_line.display_name, change=self.display_name,
                    ))
                rounding = order_line.product_uom_id.rounding if order_line.product_uom_id else 0.000001
                if float_compare(
                        line.product_qty, order_line.qty_received,
                        precision_rounding=rounding) < 0:
                    raise UserError(_(
                        "Line %(line)s: the new quantity %(qty)s is below the "
                        "received quantity %(received)s.",
                        line=order_line.display_name,
                        qty=line.product_qty,
                        received=order_line.qty_received,
                    ))
                if float_compare(
                        line.product_qty, order_line.qty_invoiced,
                        precision_rounding=rounding) < 0:
                    raise UserError(_(
                        "Line %(line)s: the new quantity %(qty)s is below the "
                        "billed quantity %(billed)s.",
                        line=order_line.display_name,
                        qty=line.product_qty,
                        billed=order_line.qty_invoiced,
                    ))
                price_changed = (
                    float_compare(
                        line.price_unit, line.old_price_unit,
                        precision_digits=PRICE_PRECISION) != 0
                    or set(line.tax_ids.ids) != set(line.old_tax_ids.ids)
                    or float_compare(
                        line.discount or 0.0, line.old_discount or 0.0,
                        precision_digits=PRICE_PRECISION) != 0
                )
                if price_changed and order_line.qty_invoiced:
                    raise UserError(_(
                        "Line %(line)s is already billed: its price, tax or "
                        "discount cannot be changed by a change order. Issue a "
                        "credit note first.",
                        line=order_line.display_name,
                    ))
                continue
            if line.change_type == "C":
                if not order_line:
                    raise UserError(_(
                        "The original line of %s no longer exists.", line.display_name))
                if line._sn_line_moved(order_line):
                    raise UserError(_(
                        "Purchase order line %(line)s changed after change order "
                        "%(change)s was prepared: cancel this change order and "
                        "request a new one.",
                        line=order_line.display_name, change=self.display_name,
                    ))
                rounding = order_line.product_uom_id.rounding if order_line.product_uom_id else 0.000001
                if not float_is_zero(order_line.qty_received, precision_rounding=rounding):
                    raise UserError(_(
                        "Line %(line)s has received quantity %(received)s: it "
                        "cannot be deleted by a change order.",
                        line=order_line.display_name,
                        received=order_line.qty_received,
                    ))
                if order_line.qty_invoiced:
                    raise UserError(_(
                        "Line %(line)s is billed: it cannot be deleted by a change "
                        "order.", line=order_line.display_name,
                    ))
                if order_line.move_ids.filtered(lambda move: move.state == "done"):
                    raise UserError(_(
                        "Line %(line)s has completed stock moves: it cannot be "
                        "deleted by a change order.",
                        line=order_line.display_name,
                    ))
                if order_line.invoice_lines.filtered(
                        lambda inv_line: inv_line.move_id.state != "cancel"):
                    raise UserError(_(
                        "Line %(line)s is referenced by a vendor bill: it cannot be "
                        "deleted by a change order.",
                        line=order_line.display_name,
                    ))
        return True

    # ------------------------------------------------------------------
    # Apply to the Odoo purchase order
    # ------------------------------------------------------------------
    def _sn_apply_to_order(self):
        self.ensure_one()
        order = self.order_id.with_company(self.company_id)
        order_ctx = order.with_context(
            sn_po_change_apply=True, sn_kingdee_syncing=True)
        line_model = self.env["purchase.order.line"].with_context(
            sn_po_change_apply=True, sn_kingdee_syncing=True)
        changed = self._sn_changed_lines()
        max_sequence = max(order.order_line.mapped("sequence") or [0])
        for line in changed.filtered(lambda item: item.change_type == "B"):
            order_line = line.order_line_id.with_context(
                sn_po_change_apply=True, sn_kingdee_syncing=True)
            values = {
                "product_qty": line.product_qty,
                "price_unit": line.price_unit,
                "tax_ids": [Command.set(line.tax_ids.ids)],
                "discount": line.discount,
                "date_planned": line.date_planned,
            }
            if line.name and line.name != order_line.name:
                values["name"] = line.name
            order_line.write(values)
        new_lines = {}
        for line in changed.filtered(lambda item: item.change_type == "A"):
            max_sequence += 10
            created = line_model.create({
                "order_id": order.id,
                "sequence": max_sequence,
                "product_id": line.product_id.id,
                "name": line.name or line.product_id.display_name,
                "product_qty": line.product_qty,
                "product_uom_id": line.product_uom_id.id,
                "price_unit": line.price_unit,
                "tax_ids": [Command.set(line.tax_ids.ids)],
                "discount": line.discount,
                "date_planned": line.date_planned,
            })
            new_lines[line.id] = created
            line.with_context(sn_po_change_apply=True).write({
                "new_order_line_id": created.id,
            })
        for line in changed.filtered(lambda item: item.change_type == "C"):
            if line.order_line_id:
                line.order_line_id.with_context(
                    sn_po_change_apply=True, sn_kingdee_syncing=True,
                ).unlink()
        order._sn_apply_change_fields(self)
        return new_lines

    # ------------------------------------------------------------------
    # Kingdee synchronization
    # ------------------------------------------------------------------
    def _sn_kingdee_required(self):
        self.ensure_one()
        return self.order_id._sn_is_in_kingdee()

    @staticmethod
    def _sn_is_benign_action_error(error):
        text = str(error)
        return any(token in text for token in BENIGN_ACTION_ERRORS)

    @staticmethod
    def _sn_extract_saved_entity(result):
        status = result.get("ResponseStatus") if isinstance(result, dict) else None
        if not isinstance(status, dict):
            return "", ""
        entities = status.get("SuccessEntitys") or []
        if not entities or not isinstance(entities[0], dict):
            return "", ""
        entity = entities[0]
        return str(entity.get("Id") or "").strip(), str(entity.get("Number") or "").strip()

    def _sn_kingdee_find_existing(self, client):
        """The change order the account holds under this number, or an empty dict."""
        self.ensure_one()
        number = self._kingdee_number()
        answer = client.view(
            PURCHASE_ORDER_CHANGE_FORM_ID, number=number, res_record=self)
        data = client.get_response_data(answer)
        if not isinstance(data, dict) or not data:
            return {}
        doc_number = str(
            data.get("BillNo") or data.get("FBillNo") or "").strip()
        if doc_number and doc_number != number:
            return {}
        return data

    def _sn_kingdee_read_po(self, client, order):
        """Read the live Kingdee purchase order of ``order``."""
        order.ensure_one()
        master_id = (order.kingdee_master_id or "").strip()
        number = (order.kingdee_number or "").strip()
        answer = client.view(
            "PUR_PurchaseOrder",
            number=None if master_id else (number or None),
            record_id=master_id or None,
            res_record=self,
        )
        data = client.get_response_data(answer)
        if not isinstance(data, dict) or not data:
            raise UserError(_(
                "Kingdee does not hold purchase order %s: push it before changing "
                "it.", order.display_name))
        cancel = str(
            data.get("CancelStatus") or data.get("FCancelStatus") or "").strip()
        if cancel == "B":
            raise UserError(_(
                "Purchase order %(order)s is voided in Kingdee (%(number)s): it "
                "cannot be changed.",
                order=order.display_name, number=number or master_id,
            ))
        return data

    def _sn_kingdee_build_payload(self, client, order, po_data):
        """The ``Save`` model of the change order, from the live order and lines."""
        self.ensure_one()
        entries_raw = po_data.get("POOrderEntry") or po_data.get("FPOOrderEntry") or []
        entries = [
            entry for entry in entries_raw
            if isinstance(entry, dict) and entry.get("Id")
        ]
        entries_by_id = {str(entry.get("Id")): entry for entry in entries}
        entry_mapping = order._sn_store_kingdee_entry_ids(po_data)
        purchase_date = order._kd_purchase_date(
            order.date_approve or order.date_order or fields.Datetime.now())
        map_row = order._kingdee_bill_map()
        header = {
            "FBillNo": self._kingdee_number(),
            "FDate": purchase_date,
            "FBusinessType": (map_row.business_type or "CG").strip(),
            "FChangeReason": self.change_reason,
            "FVersionNo": self.version_no,
            "FChangeDate": fields.Datetime.to_string(fields.Datetime.now()),
        }
        order._kd_put(header, "FPurchaseOrgId", order._kd_ref(order._kd_org("create")))
        order._kd_put(header, "FSupplierId", order._kd_ref(
            order._kd_partner_number(order.partner_id, "supplier")))
        po_id = str(po_data.get("Id") or po_data.get("FID") or "").strip()
        if po_id.isdigit():
            header["FPKIDX_H"] = int(po_id)
        header["FPOOrderFinance"] = {
            "FSettleCurrId": order._kd_ref(
                order._kd_currency_number(order.currency_id)),
            "FPriceTimePoint": "1",
        }
        payload_entries = []
        for line in self._sn_changed_lines():
            if line.change_type == "A":
                payload_entries.extend(self._sn_entry_payload_for_new_line(
                    order, line, purchase_date))
            elif line.change_type == "B":
                entry_ids = entry_mapping.get(line.order_line_id.id, [])
                old_entries = [
                    entries_by_id[entry_id] for entry_id in entry_ids
                    if entry_id in entries_by_id
                ]
                if not old_entries:
                    raise UserError(_(
                        "Cannot find the Kingdee entries of purchase order line "
                        "%(line)s (%(product)s): refresh the order from Kingdee "
                        "before changing it.",
                        line=line.order_line_id.display_name,
                        product=line.product_id.display_name,
                    ))
                payload_entries.extend(self._sn_entry_payload_for_modified_line(
                    order, line, old_entries, purchase_date))
            elif line.change_type == "C":
                entry_ids = entry_mapping.get(line.order_line_id.id, [])
                old_entries = [
                    entries_by_id[entry_id] for entry_id in entry_ids
                    if entry_id in entries_by_id
                ]
                if not old_entries:
                    raise UserError(_(
                        "Cannot find the Kingdee entries of purchase order line "
                        "%(line)s (%(product)s): refresh the order from Kingdee "
                        "before deleting it.",
                        line=line.order_line_id.display_name,
                        product=line.product_id.display_name,
                    ))
                for old_entry in old_entries:
                    payload_entries.append(self._sn_entry_payload_for_deleted_line(
                        order, line, old_entry))
        if not payload_entries:
            raise UserError(_(
                "%s has no line change to send to Kingdee.", self.display_name))
        header["FPOOrderEntry"] = payload_entries
        return header

    def _sn_base_entry_fields(self, order, product, uom, quantity,
                              price, tax_price, subtotal, total,
                              delivery_date, purchase_date):
        """Fields common to every entry row of the change order."""
        entry = {}
        order._kd_put(entry, "FMaterialId",
                      order._kd_ref(order._kd_product_number(product)))
        entry["FQty"] = quantity
        uom_number = order._kd_uom_number(uom)
        order._kd_put(entry, "FUnitId", order._kd_ref(uom_number))
        order._kd_put(entry, "FPriceUnitId", order._kd_ref(uom_number))
        order._kd_put(entry, "FStockUnitID", order._kd_ref(uom_number))
        order._kd_put(entry, "FBaseUnitId", order._kd_ref(
            order._kd_uom_number(product.uom_id)))
        order._kd_put(entry, "FEntrySettleOrgId",
                      order._kd_ref(order._kd_org("create")))
        entry["FPrice"] = price
        entry["FTaxPrice"] = tax_price
        entry["FEntryAmount"] = round(subtotal, 2)
        entry["FAllAmount"] = round(total, 2)
        order._kd_put(entry, "FDeliveryDate", delivery_date)
        order._kd_put(entry, "FContractNo", (order.contract_number or "").strip())
        entry["FEntryNote"] = order._kd_note_text()
        return entry

    def _sn_delivery_date(self, order, line, purchase_date):
        planned = order._kd_purchase_date(
            line.date_planned or order.date_approve or order.date_order)
        if purchase_date and planned:
            return max(planned, purchase_date)
        return planned or purchase_date

    def _sn_entry_payload_for_new_line(self, order, line, purchase_date):
        self.ensure_one()
        price, tax_price = line._sn_unit_prices()
        subtotal, total = line._sn_amounts()
        entry = self._sn_base_entry_fields(
            order, line.product_id, line.product_uom_id, line.product_qty,
            price, tax_price, subtotal, total,
            self._sn_delivery_date(order, line, purchase_date), purchase_date)
        entry["FEntryTaxRate"] = line._sn_tax_rate()
        entry["FCHANGETYPE"] = "A"
        return [entry]

    def _sn_entry_payload_for_modified_line(self, order, line, old_entries,
                                            purchase_date):
        self.ensure_one()
        price, tax_price = line._sn_unit_prices()
        subtotal, total = line._sn_amounts()
        delivery_date = self._sn_delivery_date(order, line, purchase_date)
        rows = []
        if len(old_entries) == 1:
            old_entry = old_entries[0]
            entry = self._sn_base_entry_fields(
                order, line.product_id, line.product_uom_id, line.product_qty,
                price, tax_price, subtotal, total, delivery_date, purchase_date)
            entry["FPKIDX"] = int(old_entry.get("Id"))
            entry["FQtyX"] = _sn_entry_float(old_entry, "Qty", "FQty")
            entry["FPriceX"] = _sn_entry_float(old_entry, "Price", "FPrice")
            entry["FTaxPriceX"] = _sn_entry_float(old_entry, "TaxPrice", "FTaxPrice")
            entry["FEntryTaxRate"] = line._sn_tax_rate()
            entry["FCHANGETYPE"] = "B"
            return [entry]
        weights = [max(_sn_entry_float(entry, "Qty", "FQty"), 0.0)
                   for entry in old_entries]
        if sum(weights) <= 0:
            weights = [1.0] * len(old_entries)
        total_weight = sum(weights)
        remaining_qty = line.product_qty
        remaining_subtotal = subtotal
        remaining_total = total
        for index, old_entry in enumerate(old_entries):
            last = index == len(old_entries) - 1
            if last:
                share_qty = remaining_qty
                share_subtotal = remaining_subtotal
                share_total = remaining_total
            else:
                share_qty = round(line.product_qty * weights[index] / total_weight, 6)
                share_subtotal = round(subtotal * weights[index] / total_weight, 2)
                share_total = round(total * weights[index] / total_weight, 2)
                remaining_qty -= share_qty
                remaining_subtotal -= share_subtotal
                remaining_total -= share_total
            entry = self._sn_base_entry_fields(
                order, line.product_id, line.product_uom_id, share_qty,
                price, tax_price, share_subtotal, share_total,
                delivery_date, purchase_date)
            entry["FPKIDX"] = int(old_entry.get("Id"))
            entry["FQtyX"] = _sn_entry_float(old_entry, "Qty", "FQty")
            entry["FPriceX"] = _sn_entry_float(old_entry, "Price", "FPrice")
            entry["FTaxPriceX"] = _sn_entry_float(old_entry, "TaxPrice", "FTaxPrice")
            entry["FEntryTaxRate"] = line._sn_tax_rate()
            entry["FCHANGETYPE"] = "B"
            rows.append(entry)
        return rows

    def _sn_entry_payload_for_deleted_line(self, order, line, old_entry):
        self.ensure_one()
        order_line = line.order_line_id
        product = order_line.product_id if order_line else line.product_id
        uom = order_line.product_uom_id if order_line else line.product_uom_id
        quantity = _sn_entry_float(old_entry, "Qty", "FQty")
        price = _sn_entry_float(old_entry, "Price", "FPrice")
        tax_price = _sn_entry_float(old_entry, "TaxPrice", "FTaxPrice")
        subtotal = _sn_entry_float(old_entry, "Amount", "FEntryAmount")
        total = _sn_entry_float(old_entry, "AllAmount", "FAllAmount")
        if not subtotal and not total:
            subtotal = price * quantity
            total = tax_price * quantity
        delivery_date = _sn_date_text(old_entry.get("DeliveryDate"))
        entry = self._sn_base_entry_fields(
            order, product, uom, quantity, price, tax_price, subtotal, total,
            delivery_date, delivery_date)
        entry["FPKIDX"] = int(old_entry.get("Id"))
        entry["FQtyX"] = quantity
        entry["FPriceX"] = price
        entry["FTaxPriceX"] = tax_price
        entry["FCHANGETYPE"] = "C"
        return entry

    def _sn_push_kingdee_change(self):
        """Save, submit, audit and make the change order effective in Kingdee."""
        self.ensure_one()
        client = self.env[CLIENT_MODEL].with_company(self.company_id)
        if not client.is_enabled():
            raise UserError(_(
                "The Kingdee integration is not configured: change order %s "
                "cannot be synchronized.", self.display_name))
        order = self.order_id.with_company(self.company_id)
        number = self._kept_kingdee_number()
        existing = self._sn_kingdee_find_existing(client)
        po_data = self._sn_kingdee_read_po(client, order)
        old_entry_ids = {
            str(entry.get("Id"))
            for entry in (po_data.get("POOrderEntry")
                          or po_data.get("FPOOrderEntry") or [])
            if isinstance(entry, dict) and entry.get("Id")
        }
        live_version = _sn_normalize_version(
            po_data.get("VersionNo") or po_data.get("FVersionNo"))
        base_version = _sn_normalize_version(self.base_version_no)
        target_version = _sn_normalize_version(self.version_no)
        already_active = (
            bool(existing)
            and str(existing.get("IsActive") or "").strip() == "B"
            and live_version == target_version
        )
        if not already_active and live_version != base_version:
            raise UserError(_(
                "Kingdee purchase order %(order)s is at version %(live)s but change "
                "order %(change)s was prepared on version %(base)s: refresh the "
                "order and request a new change order.",
                order=order.kingdee_number or order.display_name,
                live=live_version, change=self.name, base=base_version,
            ))
        if existing:
            cancel = str(existing.get("CancelStatus") or "").strip()
            if cancel == "B":
                raise UserError(_(
                    "Change order %s is voided in Kingdee: it cannot be pushed "
                    "anymore.", number))
        master_id = str((existing or {}).get("Id") or "").strip()
        if not existing:
            header = self._sn_kingdee_build_payload(client, order, po_data)
            try:
                answer = client.save(
                    PURCHASE_ORDER_CHANGE_FORM_ID, header, res_record=self)
            except UserError:
                existing = self._sn_kingdee_find_existing(client)
                if not existing:
                    raise
            else:
                result = client.get_result(answer)
                saved_id, saved_number = self._sn_extract_saved_entity(result)
                master_id = saved_id
                if saved_number:
                    number = saved_number
        if not existing:
            status = "A"
            active = ""
        else:
            status = str(
                existing.get("DocumentStatus") or existing.get("FDocumentStatus")
                or "").strip()
            active = str(existing.get("IsActive") or existing.get("FIsActive")
                         or "").strip()
        if status in ("", "Z", "A", "D"):
            try:
                client.bill_action(
                    "Submit", PURCHASE_ORDER_CHANGE_FORM_ID, numbers=[number],
                    res_record=self)
            except UserError as error:
                if not self._sn_is_benign_action_error(error):
                    raise
                _logger.info("Kingdee Submit of %s: %s", number, error)
        if status != "C":
            try:
                client.bill_action(
                    "Audit", PURCHASE_ORDER_CHANGE_FORM_ID, numbers=[number],
                    res_record=self)
            except UserError as error:
                if not self._sn_is_benign_action_error(error):
                    raise
                _logger.info("Kingdee Audit of %s: %s", number, error)
        if active != "B":
            try:
                client.bill_action(
                    "TakeEffect", PURCHASE_ORDER_CHANGE_FORM_ID, numbers=[number],
                    res_record=self)
            except UserError as error:
                if not self._sn_is_benign_action_error(error):
                    raise
                _logger.info("Kingdee TakeEffect of %s: %s", number, error)
        final = self._sn_kingdee_find_existing(client)
        final_status = str(
            (final or {}).get("DocumentStatus") or (final or {}).get("FDocumentStatus")
            or "").strip()
        final_active = str(
            (final or {}).get("IsActive") or (final or {}).get("FIsActive")
            or "").strip()
        if final_status != "C" or final_active != "B":
            raise UserError(_(
                "Kingdee did not make change order %(number)s effective "
                "(document status %(status)s, active %(active)s).",
                number=number, status=final_status or "-", active=final_active or "-",
            ))
        self._kingdee_mark_done(
            "audited",
            _("Saved, audited and made effective in Kingdee."),
            number=number,
            master_id=(final or {}).get("Id") or master_id,
        )
        after = self._sn_kingdee_read_po(client, order)
        new_entries = [
            entry for entry in
            (after.get("POOrderEntry") or after.get("FPOOrderEntry") or [])
            if isinstance(entry, dict) and entry.get("Id")
            and str(entry.get("Id")) not in old_entry_ids
        ]
        return {"po_data": after, "new_entries": new_entries}

    def _kept_kingdee_number(self):
        """The FBillNo the change order must carry in Kingdee."""
        self.ensure_one()
        return self.name

    def _sn_entry_hints_after_apply(self, new_entries):
        """Match the lines added by the change to the new Kingdee entries."""
        self.ensure_one()
        hints = {}
        new_lines = self.line_ids.filtered(
            lambda line: line.change_type == "A" and line.new_order_line_id)
        if not new_lines:
            return hints
        remaining = sorted(
            new_entries,
            key=lambda entry: (
                int(entry.get("Seq") or 0),
                int(entry.get("Id") or 0) if str(entry.get("Id") or "").isdigit() else 0,
            ))
        for line in new_lines.sorted(lambda item: (item.sequence, item.id)):
            number = self.order_id._kd_product_number(line.product_id)
            chosen = None
            for entry in remaining:
                if _sn_entry_material_number(entry) == number:
                    chosen = entry
                    break
            if chosen is not None:
                remaining.remove(chosen)
                hints[line.new_order_line_id.id] = [str(chosen.get("Id"))]
        return hints

    def action_kingdee_pull(self):
        """Refresh the state of an effective change order from Kingdee."""
        def worker(record):
            client = record.env[CLIENT_MODEL]
            if not record._sn_kingdee_required():
                raise UserError(_(
                    "%s has no Kingdee change order.", record.display_name))
            data = record._sn_kingdee_find_existing(client)
            if not data:
                raise UserError(_(
                    "Kingdee does not hold change order %s.", record.display_name))
            status = str(
                data.get("DocumentStatus") or data.get("FDocumentStatus")
                or "").strip()
            active = str(data.get("IsActive") or data.get("FIsActive") or "").strip()
            state = KINGDEE_DOCUMENT_STATE.get(status, "saved")
            record._kingdee_mark_done(
                state,
                _("Refreshed from Kingdee: document status %(status)s, active "
                  "%(active)s.") % {"status": status or "-", "active": active or "-"},
                number=record.name,
                master_id=data.get("Id"),
            )
        return self._kingdee_run(_("Refresh from Kingdee"), worker)

    def action_kingdee_push(self):
        """Push an effective change order that has not reached Kingdee yet."""
        def worker(record):
            if record.state != "effective":
                raise UserError(_(
                    "%s must be effective before it is pushed to Kingdee.",
                    record.display_name))
            record._sn_push_kingdee_change()
        return self._kingdee_run(_("Push to Kingdee"), worker)


class SnPurchaseOrderChangeLine(models.Model):
    """One line of a purchase order change order: old values and new values."""

    _name = "sn.purchase.order.change.line"
    _description = "Purchase Order Change Line"
    _order = "change_id, sequence, id"
    _check_company_auto = True

    change_id = fields.Many2one(
        "sn.purchase.order.change", string="Change Order", required=True,
        ondelete="cascade", index=True,
    )
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one(
        related="change_id.company_id", store=True, readonly=True, index=True,
    )
    currency_id = fields.Many2one(
        related="change_id.currency_id", readonly=True,
    )
    order_line_id = fields.Many2one(
        "purchase.order.line", string="Original Order Line", ondelete="set null",
        readonly=True, index=True,
    )
    new_order_line_id = fields.Many2one(
        "purchase.order.line", string="Created Order Line", ondelete="set null",
        readonly=True, copy=False, index=True,
    )
    is_new_line = fields.Boolean(string="New Line", default=False, readonly=True, copy=False)
    is_deleted = fields.Boolean(
        string="Delete", default=False,
        help="Mark an existing line to be deleted by the change order.",
    )
    change_type = fields.Selection(
        CHANGE_TYPE_SELECTION, string="Change Type",
        compute="_compute_change_type",
    )
    old_product_id = fields.Many2one(
        "product.product", string="Old Product", readonly=True,
    )
    old_name = fields.Char(string="Old Description", readonly=True)
    old_product_qty = fields.Float(
        string="Old Quantity", digits="Product Unit", readonly=True,
    )
    old_product_uom_id = fields.Many2one(
        "uom.uom", string="Old Unit", readonly=True,
    )
    old_price_unit = fields.Float(
        string="Old Unit Price", digits="Product Price", readonly=True,
    )
    old_price_unit_tax_included = fields.Float(
        string="Old Tax Included Unit Price", min_display_digits="Product Price",
        readonly=True,
    )
    old_price_unit_tax_excluded = fields.Float(
        string="Old Untaxed Unit Price", min_display_digits="Product Price",
        readonly=True,
    )
    old_tax_ids = fields.Many2many(
        "account.tax", relation="sn_po_change_line_old_tax_rel",
        column1="line_id", column2="tax_id", string="Old Taxes", readonly=True,
    )
    old_discount = fields.Float(
        string="Old Discount (%)", digits="Discount", readonly=True,
    )
    old_date_planned = fields.Datetime(
        string="Old Expected Arrival", readonly=True,
    )
    product_id = fields.Many2one(
        "product.product", string="Product", check_company=True,
        domain="[('purchase_ok', '=', True)]",
    )
    name = fields.Char(string="Description")
    product_qty = fields.Float(
        string="Quantity", digits="Product Unit", default=1.0,
    )
    product_uom_id = fields.Many2one(
        "uom.uom", string="Unit",
    )
    price_unit = fields.Float(
        string="Unit Price", digits="Product Price",
    )
    price_unit_tax_included = fields.Float(
        string="Tax Included Unit Price", min_display_digits="Product Price",
    )
    price_unit_tax_excluded = fields.Float(
        string="Untaxed Unit Price", min_display_digits="Product Price",
    )
    tax_ids = fields.Many2many(
        "account.tax", relation="sn_po_change_line_tax_rel",
        column1="line_id", column2="tax_id", string="Taxes",
        domain="[('type_tax_use', '=', 'purchase')]",
    )
    discount = fields.Float(string="Discount (%)", digits="Discount")
    date_planned = fields.Datetime(
        string="Expected Arrival", default=lambda self: fields.Datetime.now(),
    )

    @api.onchange("product_id")
    def _onchange_product_id(self):
        for line in self:
            if not line.is_new_line or not line.product_id:
                continue
            product = line.product_id
            line.name = product.display_name
            line.product_uom_id = product.uom_po_id or product.uom_id
            taxes = product.supplier_taxes_id.filtered(
                lambda tax: not tax.company_id
                or tax.company_id == (line.company_id or self.env.company))
            line.tax_ids = taxes
            if not line.date_planned:
                line.date_planned = fields.Datetime.now()
            line._sn_sync_display_price_values()

    def _sn_proxy_line(self):
        """An in-memory purchase order line carrying the values of this line.

        The price and tax computation of the purchase order line (and the
        company price-included setting) is reused instead of being copied, so
        the change line displays and amounts agree with the order line.
        """
        self.ensure_one()
        order = self.change_id.order_id
        product = self.product_id
        uom = self.product_uom_id or (product.uom_id if product else self.env["uom.uom"])
        return self.env["purchase.order.line"].new({
            "order_id": order.id,
            "product_id": product.id if product else False,
            "name": self.name or (product.display_name if product else " ") or " ",
            "product_qty": self.product_qty or 1.0,
            "product_uom_id": uom.id if uom else False,
            "price_unit": self.price_unit,
            "tax_ids": [Command.set(self.tax_ids.ids)],
            "discount": self.discount or 0.0,
            "date_planned": self.date_planned or fields.Datetime.now(),
        })

    def _sn_sync_display_price_values(self):
        for line in self:
            if not line.product_id:
                line.price_unit_tax_included = line.price_unit
                line.price_unit_tax_excluded = line.price_unit
                continue
            proxy = line._sn_proxy_line()
            included, excluded = proxy._get_display_values_from_price_unit(
                line.price_unit)
            line.price_unit_tax_included = included
            line.price_unit_tax_excluded = excluded

    @api.onchange("price_unit", "tax_ids", "product_id", "product_uom_id")
    def _onchange_price_unit_display(self):
        self._sn_sync_display_price_values()

    @api.onchange("price_unit_tax_included")
    def _onchange_price_unit_tax_included(self):
        for line in self:
            if not line.product_id:
                line.price_unit = line.price_unit_tax_included
                line.price_unit_tax_excluded = line.price_unit_tax_included
                continue
            proxy = line._sn_proxy_line()
            line.price_unit = proxy._get_price_unit_from_tax_included(
                line.price_unit_tax_included)
            line.price_unit_tax_included, line.price_unit_tax_excluded = (
                proxy._get_display_values_from_price_unit(line.price_unit))

    @api.onchange("price_unit_tax_excluded")
    def _onchange_price_unit_tax_excluded(self):
        for line in self:
            if not line.product_id:
                line.price_unit = line.price_unit_tax_excluded
                line.price_unit_tax_included = line.price_unit_tax_excluded
                continue
            proxy = line._sn_proxy_line()
            line.price_unit = proxy._get_price_unit_from_tax_excluded(
                line.price_unit_tax_excluded)
            line.price_unit_tax_included, line.price_unit_tax_excluded = (
                proxy._get_display_values_from_price_unit(line.price_unit))

    @api.depends(
        "is_new_line", "is_deleted", "order_line_id", "product_id",
        "product_qty", "product_uom_id", "price_unit", "tax_ids", "discount",
        "date_planned", "old_product_qty", "old_price_unit", "old_tax_ids",
        "old_discount", "old_date_planned", "old_product_uom_id",
    )
    def _compute_change_type(self):
        for line in self:
            if line.is_new_line:
                line.change_type = "A" if line.product_id else False
            elif line.is_deleted:
                line.change_type = "C"
            elif line.order_line_id and line._sn_differs_from_old():
                line.change_type = "B"
            else:
                line.change_type = False

    def _sn_differs_from_old(self):
        self.ensure_one()
        uom = self.product_uom_id or self.old_product_uom_id
        rounding = uom.rounding if uom else 0.000001
        if float_compare(
                self.product_qty or 0.0, self.old_product_qty or 0.0,
                precision_rounding=rounding) != 0:
            return True
        if float_compare(
                self.price_unit or 0.0, self.old_price_unit or 0.0,
                precision_digits=PRICE_PRECISION) != 0:
            return True
        if set(self.tax_ids.ids) != set(self.old_tax_ids.ids):
            return True
        if float_compare(
                self.discount or 0.0, self.old_discount or 0.0,
                precision_digits=PRICE_PRECISION) != 0:
            return True
        if (self.date_planned or False) != (self.old_date_planned or False):
            return True
        if self.product_id != self.old_product_id:
            return True
        if self.product_uom_id != self.old_product_uom_id:
            return True
        return False

    def _sn_line_moved(self, order_line):
        """Whether the order line no longer holds the snapshot the change saw."""
        self.ensure_one()
        if self.old_product_id != order_line.product_id:
            return True
        if self.old_product_uom_id != order_line.product_uom_id:
            return True
        uom = self.old_product_uom_id or order_line.product_uom_id
        rounding = uom.rounding if uom else 0.000001
        if float_compare(
                order_line.product_qty, self.old_product_qty,
                precision_rounding=rounding) != 0:
            return True
        if float_compare(
                order_line.price_unit, self.old_price_unit,
                precision_digits=PRICE_PRECISION) != 0:
            return True
        if set(order_line.tax_ids.ids) != set(self.old_tax_ids.ids):
            return True
        if float_compare(
                order_line.discount or 0.0, self.old_discount or 0.0,
                precision_digits=PRICE_PRECISION) != 0:
            return True
        if (order_line.date_planned or False) != (self.old_date_planned or False):
            return True
        return False

    def _sn_amounts(self):
        """``(untaxed, total)`` amounts of the new line values."""
        self.ensure_one()
        if not self.product_id:
            return 0.0, 0.0
        proxy = self._sn_proxy_line()
        proxy._compute_amount()
        return proxy.price_subtotal, proxy.price_total

    def _sn_unit_prices(self):
        """``(price, tax_price)`` of the line, the way the account reads them."""
        self.ensure_one()
        quantity = self.product_qty or 0.0
        if not quantity:
            return 0.0, 0.0
        subtotal, total = self._sn_amounts()
        return round(subtotal / quantity, 6), round(total / quantity, 6)

    def _sn_tax_rate(self):
        self.ensure_one()
        return sum(
            tax.amount for tax in self.tax_ids
            if tax.amount_type == "percent"
        )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("order_line_id"):
                vals["is_new_line"] = True
            change = self.env["sn.purchase.order.change"].browse(vals.get("change_id"))
            if change and change.state != "draft" \
                    and not self.env.context.get("sn_po_change_apply"):
                raise UserError(_(
                    "Lines can only be added to a draft change order."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get("sn_po_change_apply"):
            for line in self:
                if line.change_id.state != "draft":
                    allowed = {"new_order_line_id", "old_price_unit", "old_price_unit_tax_included",
                               "old_price_unit_tax_excluded", "old_product_qty", "old_tax_ids"}
                    if set(vals) - allowed:
                        raise UserError(_(
                            "Lines can only be edited while the change order is a draft."))
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get("sn_po_change_apply"):
            for line in self:
                if line.change_id.state != "draft":
                    raise UserError(_(
                        "Lines can only be deleted while the change order is a draft."))
        return super().unlink()
