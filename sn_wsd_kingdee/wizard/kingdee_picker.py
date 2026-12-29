# -*- coding: utf-8 -*-
"""Picker of the Kingdee warehouses, bins and workshops of the account.

The material form keeps the Kingdee codes, but a user thinks in the names of the
account (``智能仪表成品仓``, ``A000``, ``生产部—智能仪表一车间``). These lists
are read from the live account when the picker opens: no master data has to be
mirrored in Odoo first, and the options always match the account of the product.
"""

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from ..models.kingdee_client import DEPARTMENT_FORM_ID, STOCK_FORM_ID

PICKER_KIND_SELECTION = [
    ("stock", "Warehouse"),
    ("workshop", "Workshop"),
    ("place", "Bin"),
]

PICKER_REFERENCE_QUERIES = {
    "stock": (
        STOCK_FORM_ID,
        "FNumber,FName,FForbidStatus",
        "FForbidStatus = 'A'",
    ),
    "workshop": (
        DEPARTMENT_FORM_ID,
        "FNumber,FName,FForbidStatus,FDocumentStatus",
        "FForbidStatus = 'A' and FDocumentStatus = 'C'",
    ),
}


class SnWsdKingdeePicker(models.TransientModel):
    """Live option list of one reference field of the material."""

    _name = "sn.wsd.kingdee.picker"
    _description = "Kingdee Reference Picker"

    product_tmpl_id = fields.Many2one(
        "product.template", string="Product", required=True,
        ondelete="cascade", readonly=True,
    )
    kind = fields.Selection(
        PICKER_KIND_SELECTION, string="Kind", required=True, readonly=True,
    )
    warehouse_number = fields.Char(
        string="Warehouse Number", readonly=True,
        help="Kingdee warehouse number whose bins are listed (bin picker only).",
    )
    line_ids = fields.One2many(
        "sn.wsd.kingdee.picker.line", "picker_id", string="Options",
    )

    @api.model_create_multi
    def create(self, vals_list):
        pickers = super().create(vals_list)
        for picker in pickers:
            picker._kingdee_load_options()
        return pickers

    def _kingdee_environment(self):
        """Environment of the company of the product, whose account is read."""
        self.ensure_one()
        product = self.product_tmpl_id
        company = product.company_id or self.env.company
        return self.with_company(company), self.env["sn.wsd.kingdee.client"].with_company(company)

    def _kingdee_load_options(self):
        self.ensure_one()
        picker_env, client = self._kingdee_environment()
        if not client.is_enabled():
            raise UserError(_(
                "Kingdee synchronization is not enabled for this company."))
        options = []
        if self.kind in PICKER_REFERENCE_QUERIES:
            form_id, fields, filter_string = PICKER_REFERENCE_QUERIES[self.kind]
            rows = client.query_rows(
                client.bill_query(
                    form_id, fields, filter_string=filter_string,
                    order_string="FNumber ASC", limit=500,
                ),
                fields,
            )
            options = [
                {
                    "code": (row.get("FNumber") or "").strip(),
                    "name": (row.get("FName") or "").strip(),
                }
                for row in rows
                if (row.get("FNumber") or "").strip()
            ]
        else:
            product = picker_env.product_tmpl_id
            if not (self.warehouse_number or "").strip():
                raise UserError(_(
                    "Fill in the Kingdee warehouse before selecting the Kingdee bin."))
            for row in product._kingdee_stock_place_rows(
                    client, self.warehouse_number):
                options.append({"code": row["code"], "name": row["name"]})
        options.sort(key=lambda item: ((item["name"] or "").lower(),
                                       (item["code"] or "").lower()))
        self.write({"line_ids": [Command.clear()] + [
            Command.create({"code": item["code"], "name": item["name"]})
            for item in options
        ]})
        return True


class SnWsdKingdeePickerLine(models.TransientModel):
    """One option (code and name) of the picker."""

    _name = "sn.wsd.kingdee.picker.line"
    _description = "Kingdee Reference Option"
    _order = "name, code"

    picker_id = fields.Many2one(
        "sn.wsd.kingdee.picker", required=True, ondelete="cascade",
    )
    code = fields.Char(string="Code", readonly=True)
    name = fields.Char(string="Name", readonly=True)

    def action_choose(self):
        self.ensure_one()
        picker = self.picker_id
        product = picker.product_tmpl_id
        company = product.company_id or self.env.company
        product = product.with_company(company)
        values = {}
        if picker.kind == "stock":
            values = {
                "kingdee_stock_number": self.code,
                "kingdee_stock_name": self.name,
            }
        elif picker.kind == "workshop":
            values = {
                "kingdee_workshop_number": self.code,
                "kingdee_workshop_name": self.name,
            }
        else:
            values = {
                "kingdee_stock_place_id": self.code,
                "kingdee_stock_place_name": self.name,
            }
        product.with_context(sn_kingdee_skip_reference_resolve=True).write(values)
        return {
            "type": "ir.actions.act_window",
            "res_model": "product.template",
            "res_id": product.id,
            "view_mode": "form",
            "target": "current",
        }
