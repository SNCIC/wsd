# -*- coding: utf-8 -*-
"""Manufacturing orders pushed to ``PRD_MO``.

The account models a production order as a **tree**: ``FTreeEntity`` holds the
product to produce, and its children are the co-products and the by-products. The
MES produces one product per order, so the tree has a single row - the main product
(``FProductType`` 1).

Sixteen values are mandatory. Three of them are decisions worth writing down:

``FPPBOMType``
    ``2`` (main product only) is the default of the mapping row: the MES explodes
    its own bill of materials and issues the components itself, so the account must
    not expand a second one. Switch it to ``1`` only if the account is meant to own
    the material list.
``FCreateType`` / ``FReqType``
    ``1`` (manual entry) and ``2`` (independent demand): the order comes from the
    MES plan, not from a Kingdee MRP run.
``FScheduleStatus`` / ``FFirstInspectStatus``
    ``1`` (not scheduled) and ``B`` (first inspection pending): the account's
    scheduling and first-article control stay untouched until the shop floor tells
    them otherwise.

A material issue, a material return and a finished goods receipt point at this
order by its **Kingdee number** (``FMoBillNo``): the Odoo name means nothing to the
account. The three transfers therefore require this order to be pushed first and say
so with an explicit error.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

MO_FORM = "PRD_MO"
PLAN_FORM = "SFC_OperationPlanning"


class MrpProduction(models.Model):
    """A manufacturing order of the MES, pushed as ``PRD_MO``."""

    _name = "mrp.production"
    _inherit = ["mrp.production", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "production_order"

    kingdee_mo_entry_id = fields.Char(string="Kingdee Production Entry ID", readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new production order the way the Kingdee account does."""
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, MO_FORM, "SCDD03_SYS",
                document_date=vals.get("date_start"),
                create_date=fields.Datetime.now())
            if number:
                vals["name"] = number
        return super().create(vals_list)

    def _kingdee_product_uom(self):
        self.ensure_one()
        return getattr(self, "product_uom_id", False) or getattr(self, "product_uom", False)

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        return self.product_qty or 0.0, 0.0

    def _kingdee_bill_parts(self, kind, map_row, account):
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDate", self._kd_date(self.date_start))
        self._kd_put(header, "FBillType", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FPrdOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FOwnerTypeId", self._kd_owner_type(account))
        self._kd_put(header, "FOwnerId", self._kd_ref(self._kd_org("create")))
        header["FPPBOMType"] = (map_row.production_bom_type or "2").strip()
        self._kd_put(header, "FDescription", self._kd_note_text())
        entry = {}
        self._kd_put(entry, "FMaterialId",
                     self._kd_ref(self._kd_product_number(self.product_id)))
        entry["FQty"] = self.product_qty or 0.0
        uom = self._kingdee_product_uom()
        self._kd_put(entry, "FUnitId", self._kd_ref(self._kd_uom_number(uom)))
        self._kd_put(entry, "FBaseUnitId", self._kd_ref(
            self._kd_uom_number(self.product_id.uom_id)))
        entry["FProductType"] = "1"
        self._kd_put(entry, "FPlanStartDate", self._kd_datetime(self.date_start))
        self._kd_put(entry, "FPlanFinishDate",
                     self._kd_datetime(self.date_finished or self.date_deadline))
        self._kd_put(entry, "FStockInOrgId", self._kd_ref(self._kd_org("create")))
        entry["FCreateType"] = "1"
        entry["FReqType"] = "2"
        entry["FScheduleStatus"] = "1"
        entry["FFirstInspectStatus"] = "B"
        entry["FFirstQCControlType"] = "0"
        if account.linked_manufacturing:
            header.update(FBillType=self._kd_ref("SCDD05_SYS"), FPPBOMType="1")
            workshop = self.product_id.product_tmpl_id.kingdee_workshop_number
            header["FWorkShopID0"] = self._kd_ref(workshop)
            entry.update(
                FBomId=self._kd_ref(self.bom_id.kingdee_number),
                FRoutingId=self._kd_ref(self.mes_route_id._kingdee_number()),
                FWorkShopID=self._kd_ref(workshop),
            )
        header["FTreeEntity"] = [entry]
        return header

    def _kingdee_bill_required_settings(self):
        checks = [
            (_("product"), self._kd_product_number(self.product_id)),
        ]
        if self._kingdee_linked_mode():
            checks.extend([
                (_("bill of materials"), self.bom_id.kingdee_number),
                (_("process route"), self.mes_route_id and self.mes_route_id._kingdee_number()),
                (_("workshop"), self.product_id.product_tmpl_id.kingdee_workshop_number),
            ])
        return checks

    def _kingdee_is_cancelled(self):
        return self.state == "cancel"

    def _kingdee_mo_identity(self, data):
        entries = [entry for entry in data.get("TreeEntity", [])
                   if str(entry.get("ProductType")) == "1"]
        if len(entries) != 1 or not entries[0].get("Id"):
            raise UserError(_("Kingdee did not return a unique main production entry."))
        return entries[0]

    def _kingdee_push_one(self):
        if not self._kingdee_linked_mode():
            return super()._kingdee_push_one()
        self.lock_for_update(allow_referencing=True)
        if self.state in ("draft", "cancel"):
            raise UserError(_("Confirm the manufacturing order before pushing it to Kingdee."))
        self._kingdee_bill_check_ready()
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
        mapping = self._kingdee_bill_map()
        number = self._kingdee_number().replace("'", "''")
        existing = self._kingdee_manufacturing_query(
            client, MO_FORM, "FID", f"FBillNo = '{number}'",
        )
        if not existing:
            self._kingdee_verify_materials(client)
            result = client.get_result(client.save(
                MO_FORM, self._kingdee_bill_payload(client), res_record=self,
                **(mapping.save_options or {}),
            ))
            record_id = result.get("Id")
        else:
            record_id = existing["FID"]
        if not record_id:
            raise UserError(_("Kingdee did not return the production order ID."))
        data = client.get_response_data(client.view(MO_FORM, record_id=str(record_id), res_record=self))
        entry = self._kingdee_mo_identity(data)
        if ((data.get("BillType") or {}).get("Number") != "SCDD05_SYS"
                or data.get("CancelStatus") == "B"
                or str(data.get("PPBOMType")) != "1"
                or (data.get("PrdOrgId") or {}).get("Number") != self._kd_org("create")
                or (entry.get("MaterialId") or {}).get("Number") != self._kd_product_number(self.product_id)
                or (entry.get("BomId") or {}).get("Number") != self.bom_id.kingdee_number
                or (entry.get("RoutingId") or {}).get("Number") != self.mes_route_id._kingdee_number()
                or (entry.get("UnitId") or {}).get("Number") != self._kd_uom_number(self.product_uom_id)
                or self.product_uom_id.compare(entry.get("Qty", 0), self.product_qty)):
            raise UserError(_("The existing Kingdee production order does not match this manufacturing order."))
        result = self._kingdee_finish_manufacturing(client, mapping, data, self.product_qty)
        self.kingdee_mo_entry_id = str(entry["Id"])
        return result

    def action_confirm(self):
        """Push the order to Kingdee as soon as the plan releases it."""
        result = super().action_confirm()
        self.filtered(lambda mo: mo.state == "confirmed")._kingdee_auto_push()
        return result
