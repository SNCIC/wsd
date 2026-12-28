# -*- coding: utf-8 -*-
"""Change log of bills of materials (``sn.bom.change.log``).

Every modification made to a bill of materials is recorded with its user and
time: header fields, component additions / updates / deletions and the same
for by-products. The log is read-only for the users and survives the deletion
of the bill; the snapshots of the BOM and the component keep it readable.

Automatic synchronisations (``sn_kingdee_syncing``) and bulk imports
(``sn_bom_change_log_skip``) opt out through the context so the log keeps the
changes made by the users.
"""

import logging

from odoo import _, fields, models

_logger = logging.getLogger(__name__)

LOG_SKIP_CONTEXTS = ("sn_bom_change_log_skip",)
SYNC_CONTEXT = "sn_kingdee_syncing"

HEADER_LOG_FIELDS = (
    "code",
    "product_tmpl_id",
    "product_id",
    "product_qty",
    "product_uom_id",
    "type",
    "sequence",
    "active",
    "version",
    "remark",
    "x_workshop_id",
    "picking_type_id",
    "company_id",
    "consumption",
    "ready_to_produce",
    "produce_delay",
    "allow_operation_dependencies",
)

HEADER_SUMMARY_FIELDS = (
    "code",
    "product_tmpl_id",
    "product_qty",
    "product_uom_id",
    "type",
    "version",
    "x_workshop_id",
    "remark",
)

LINE_LOG_FIELDS = (
    "product_id",
    "product_qty",
    "product_uom_id",
    "qty_numerator",
    "qty_denominator",
    "loss_rate",
    "remark",
    "sequence",
    "operation_id",
    "x_board_side",
    "x_advance_issue",
)

LINE_SUMMARY_FIELDS = (
    "qty_numerator",
    "qty_denominator",
    "product_qty",
    "product_uom_id",
    "loss_rate",
    "operation_id",
    "remark",
    "x_board_side",
    "x_advance_issue",
    "sequence",
)

BYPRODUCT_LOG_FIELDS = (
    "product_id",
    "product_qty",
    "product_uom_id",
    "operation_id",
    "sequence",
    "cost_share",
    "source_bom_line_id",
)

BYPRODUCT_SUMMARY_FIELDS = (
    "product_qty",
    "product_uom_id",
    "operation_id",
    "sequence",
    "cost_share",
    "source_bom_line_id",
)

TECHNICAL_PREFIXES = (
    "kingdee_",
    "message_",
    "activity_",
    "website_message_",
)


def change_log_enabled(env):
    """Whether the context wants change log entries to be written."""
    return not any(env.context.get(key) for key in LOG_SKIP_CONTEXTS)


def _automatic_sync(env):
    return bool(env.context.get(SYNC_CONTEXT))


def _is_log_field(fields_map, name):
    field = fields_map.get(name)
    if not field:
        return None
    if field.type in ("one2many", "many2many", "binary"):
        return None
    if name.startswith(TECHNICAL_PREFIXES):
        return None
    return field


def _field_label(record, field_name):
    field = record._fields.get(field_name)
    if not field:
        return field_name
    try:
        return field.get_description(record.env)["string"]
    except Exception:  # noqa: BLE001 - a logging label must never raise
        return field.string or field_name


def _format_field_value(record, field_name):
    field = record._fields.get(field_name)
    if not field:
        return ""
    value = record[field_name]
    if field.type == "boolean":
        return _("Yes") if value else _("No")
    if field.type == "selection":
        try:
            selection = dict(field._description_selection(record.env))
        except Exception:  # noqa: BLE001 - fall back on the raw value
            selection = {}
        return str(selection.get(value, value)) if value else ""
    if field.type == "many2one":
        return value.display_name if value else ""
    if field.type in ("one2many", "many2many"):
        return ", ".join(value.mapped("display_name"))
    if value in (False, None):
        return ""
    if isinstance(value, float):
        text = ("%.6f" % value).rstrip("0").rstrip(".")
        return text or "0"
    return str(value)


def _summary_text(record, field_names):
    parts = []
    for field_name in field_names:
        if field_name not in record._fields:
            continue
        field = record._fields[field_name]
        value = record[field_name]
        if field.type == "boolean" and not value:
            continue
        text = _format_field_value(record, field_name)
        if text in ("", "0", "0.0"):
            continue
        parts.append("%s: %s" % (_field_label(record, field_name), text))
    return "; ".join(parts)


def _snapshot_values(records, field_names):
    snapshot = {}
    for record in records:
        values = {}
        for field_name in field_names:
            if field_name in record._fields:
                try:
                    values[field_name] = _format_field_value(record, field_name)
                except Exception:  # noqa: BLE001 - a logging snapshot must never raise
                    values[field_name] = ""
        snapshot[record.id] = values
    return snapshot


def bom_header_log_fields(boms, vals):
    names = []
    for name in vals:
        field = _is_log_field(boms._fields, name)
        if not field or field.compute or field.related:
            continue
        if name not in HEADER_LOG_FIELDS:
            continue
        names.append(name)
    return names


def line_log_fields(lines, vals, allowed=LINE_LOG_FIELDS):
    names = []
    for name in vals:
        field = _is_log_field(lines._fields, name)
        if not field or name not in allowed:
            continue
        names.append(name)
    if "qty_numerator" in names or "qty_denominator" in names:
        names = [name for name in names if name != "product_qty"]
    return names


def _bom_snapshot(bom, keep_reference=True):
    company = bom.company_id or bom.env.company
    product = bom.product_tmpl_id
    return {
        "bom_id": bom.id if keep_reference and bom.id else False,
        "bom_code": bom.code or "",
        "product_tmpl_id": product.id or False,
        "product_code": product.default_code or "",
        "product_name": product.name or "",
        "bom_version": getattr(bom, "version", 0) or 0,
        "user_id": bom.env.uid,
        "change_time": fields.Datetime.now(),
        "company_id": company.id,
    }


def _line_snapshot(line):
    values = _bom_snapshot(line.bom_id)
    product = line.product_id
    values.update({
        "component_code": product.default_code or "",
        "component_name": product.name or "",
    })
    return values


def _byproduct_snapshot(byproduct):
    values = _bom_snapshot(byproduct.bom_id)
    product = byproduct.product_id
    values.update({
        "component_code": product.default_code or "",
        "component_name": product.name or "",
    })
    return values


def create_log_entries(env, values_list):
    values_list = [values for values in values_list if values]
    if not values_list:
        return env["sn.bom.change.log"]
    return env["sn.bom.change.log"].sudo().create(values_list)


def log_bom_created(boms):
    if not change_log_enabled(boms.env) or _automatic_sync(boms.env) or not boms:
        return
    values = []
    for bom in boms:
        entry = _bom_snapshot(bom)
        entry.update({
            "action": "create",
            "target": "bom",
            "old_value": "",
            "new_value": _summary_text(bom, HEADER_SUMMARY_FIELDS),
        })
        values.append(entry)
    create_log_entries(boms.env, values)


def prepare_bom_update(boms, vals):
    if not change_log_enabled(boms.env) or not boms:
        return {}
    names = bom_header_log_fields(boms, vals)
    if _automatic_sync(boms.env):
        # The account assigns the BOM reference when it adopts a new bill:
        # that reference change is the only write of the sync worth keeping.
        names = [name for name in names if name == "code"]
    if not names:
        return {}
    return {"fields": names, "old": _snapshot_values(boms, names)}


def log_bom_updated(boms, prepared):
    if not prepared or not change_log_enabled(boms.env) or not boms:
        return
    fields = prepared["fields"]
    old_values = prepared["old"]
    values = []
    for bom in boms:
        if not bom.exists():
            continue
        base = _bom_snapshot(bom)
        old_for_bom = old_values.get(bom.id, {})
        for field_name in fields:
            old_text = old_for_bom.get(field_name, "")
            new_text = _format_field_value(bom, field_name)
            if old_text == new_text:
                continue
            entry = dict(base)
            entry.update({
                "action": "update",
                "target": "bom",
                "field_name": field_name,
                "field_label": _field_label(bom, field_name),
                "old_value": old_text,
                "new_value": new_text,
            })
            values.append(entry)
    create_log_entries(boms.env, values)


def prepare_bom_delete(boms):
    if not change_log_enabled(boms.env) or _automatic_sync(boms.env) or not boms:
        return []
    snapshots = []
    for bom in boms:
        entry = _bom_snapshot(bom, keep_reference=False)
        entry.update({
            "action": "delete",
            "target": "bom",
            "old_value": _summary_text(bom, HEADER_SUMMARY_FIELDS),
            "new_value": "",
        })
        snapshots.append(entry)
    return snapshots


def log_bom_deleted(env, snapshots):
    if not snapshots:
        return
    create_log_entries(env, snapshots)


def log_line_created(lines):
    if not change_log_enabled(lines.env) or _automatic_sync(lines.env) or not lines:
        return
    values = []
    for line in lines:
        if not line.bom_id:
            continue
        entry = _line_snapshot(line)
        entry.update({
            "action": "create",
            "target": "line",
            "old_value": "",
            "new_value": _summary_text(line, LINE_SUMMARY_FIELDS),
        })
        values.append(entry)
    create_log_entries(lines.env, values)


def prepare_line_update(lines, vals):
    if not change_log_enabled(lines.env) or _automatic_sync(lines.env) or not lines:
        return {}
    names = line_log_fields(lines, vals)
    if not names:
        return {}
    return {"fields": names, "old": _snapshot_values(lines, names)}


def log_line_updated(lines, prepared):
    if not prepared or not change_log_enabled(lines.env) or not lines:
        return
    fields_to_log = prepared["fields"]
    old_values = prepared["old"]
    values = []
    for line in lines:
        if not line.exists() or not line.bom_id:
            continue
        base = _line_snapshot(line)
        old_for_line = old_values.get(line.id, {})
        for field_name in fields_to_log:
            old_text = old_for_line.get(field_name, "")
            new_text = _format_field_value(line, field_name)
            if old_text == new_text:
                continue
            entry = dict(base)
            entry.update({
                "action": "update",
                "target": "line",
                "field_name": field_name,
                "field_label": _field_label(line, field_name),
                "old_value": old_text,
                "new_value": new_text,
            })
            values.append(entry)
    create_log_entries(lines.env, values)


def prepare_line_delete(lines):
    if not change_log_enabled(lines.env) or _automatic_sync(lines.env) or not lines:
        return []
    snapshots = []
    for line in lines:
        if not line.bom_id:
            continue
        entry = _line_snapshot(line)
        entry.update({
            "action": "delete",
            "target": "line",
            "old_value": _summary_text(line, LINE_SUMMARY_FIELDS),
            "new_value": "",
        })
        snapshots.append(entry)
    return snapshots


def log_line_deleted(env, snapshots):
    if not snapshots:
        return
    create_log_entries(env, snapshots)


def log_byproduct_created(byproducts):
    if not change_log_enabled(byproducts.env) or _automatic_sync(byproducts.env) or not byproducts:
        return
    values = []
    for byproduct in byproducts:
        if not byproduct.bom_id:
            continue
        entry = _byproduct_snapshot(byproduct)
        entry.update({
            "action": "create",
            "target": "byproduct",
            "old_value": "",
            "new_value": _summary_text(byproduct, BYPRODUCT_SUMMARY_FIELDS),
        })
        values.append(entry)
    create_log_entries(byproducts.env, values)


def prepare_byproduct_update(byproducts, vals):
    if not change_log_enabled(byproducts.env) or _automatic_sync(byproducts.env) or not byproducts:
        return {}
    names = line_log_fields(byproducts, vals, BYPRODUCT_LOG_FIELDS)
    if not names:
        return {}
    return {"fields": names, "old": _snapshot_values(byproducts, names)}


def log_byproduct_updated(byproducts, prepared):
    if not prepared or not change_log_enabled(byproducts.env) or not byproducts:
        return
    fields_to_log = prepared["fields"]
    old_values = prepared["old"]
    values = []
    for byproduct in byproducts:
        if not byproduct.exists() or not byproduct.bom_id:
            continue
        base = _byproduct_snapshot(byproduct)
        old_for_record = old_values.get(byproduct.id, {})
        for field_name in fields_to_log:
            old_text = old_for_record.get(field_name, "")
            new_text = _format_field_value(byproduct, field_name)
            if old_text == new_text:
                continue
            entry = dict(base)
            entry.update({
                "action": "update",
                "target": "byproduct",
                "field_name": field_name,
                "field_label": _field_label(byproduct, field_name),
                "old_value": old_text,
                "new_value": new_text,
            })
            values.append(entry)
    create_log_entries(byproducts.env, values)


def prepare_byproduct_delete(byproducts):
    if not change_log_enabled(byproducts.env) or _automatic_sync(byproducts.env) or not byproducts:
        return []
    snapshots = []
    for byproduct in byproducts:
        if not byproduct.bom_id:
            continue
        entry = _byproduct_snapshot(byproduct)
        entry.update({
            "action": "delete",
            "target": "byproduct",
            "old_value": _summary_text(byproduct, BYPRODUCT_SUMMARY_FIELDS),
            "new_value": "",
        })
        snapshots.append(entry)
    return snapshots


def log_byproduct_deleted(env, snapshots):
    if not snapshots:
        return
    create_log_entries(env, snapshots)


class SnBomChangeLog(models.Model):
    _name = "sn.bom.change.log"
    _description = "BOM Change Log"
    _order = "change_time desc, id desc"
    _check_company_auto = True

    bom_id = fields.Many2one(
        "mrp.bom",
        string="BOM",
        ondelete="set null",
        index=True,
    )
    bom_code = fields.Char(string="BOM Reference", index=True)
    product_tmpl_id = fields.Many2one(
        "product.template",
        string="Product",
        ondelete="set null",
        index=True,
    )
    product_code = fields.Char(string="Product Code", index=True)
    product_name = fields.Char(string="Product Name")
    bom_version = fields.Integer(string="Version")
    action = fields.Selection(
        [
            ("create", "Create"),
            ("update", "Update"),
            ("delete", "Delete"),
        ],
        string="Action",
        required=True,
        index=True,
    )
    target = fields.Selection(
        [
            ("bom", "BOM"),
            ("line", "Component"),
            ("byproduct", "By-product"),
        ],
        string="Target",
        required=True,
        default="bom",
        index=True,
    )
    component_code = fields.Char(string="Component Code", index=True)
    component_name = fields.Char(string="Component Name")
    field_name = fields.Char(string="Field Name")
    field_label = fields.Char(string="Field Label")
    old_value = fields.Text(string="Old Value")
    new_value = fields.Text(string="New Value")
    user_id = fields.Many2one(
        "res.users",
        string="Changed By",
        required=True,
        readonly=True,
        index=True,
    )
    change_time = fields.Datetime(
        string="Changed At",
        required=True,
        readonly=True,
        index=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        index=True,
    )

    def action_open_bom(self):
        self.ensure_one()
        if not self.bom_id:
            return False
        return {
            "type": "ir.actions.act_window",
            "res_model": "mrp.bom",
            "res_id": self.bom_id.id,
            "view_mode": "form",
            "target": "current",
        }
