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

    # Fields the Kingdee payload reads from the order: a write of one of them on
    # an order the account already holds means its copy is out of date.
    _kingdee_change_watched_fields = (
        "product_id", "product_qty", "product_uom_id", "bom_id",
        "mes_route_id", "picking_type_id", "date_start",
    )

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

    def write(self, vals):
        watched = [
            field for field in self._kingdee_change_watched_fields if field in vals
        ]
        before = {}
        if watched and not self.env.context.get("sn_kingdee_syncing"):
            for production in self:
                before[production.id] = tuple(
                    self._kingdee_watched_value(production, field) for field in watched)
        result = super().write(vals)
        if before:
            changed = self.filtered(
                lambda production: production.state not in ("draft", "cancel", "done")
                and tuple(self._kingdee_watched_value(production, field)
                          for field in watched) != before.get(production.id))
            if changed:
                changed._kingdee_mark_modified()
        return result

    @staticmethod
    def _kingdee_watched_value(record, field):
        value = record[field]
        return value.id if hasattr(value, "id") else value

    def _kingdee_workshop_number(self):
        """Workshop written on the production order (``FWorkShopID``).

        The operation type names the Kingdee workshops it manufactures for; when
        the user changes the operation type of an order, its workshop changes with
        it even if the material master carries another default workshop. The
        material workshop is the fallback for an operation type without a mapping
        and the tie-breaker of an operation type serving several workshops.
        """
        self.ensure_one()
        product_workshop = (
            self.product_id.product_tmpl_id.kingdee_workshop_number or "").strip()
        picking_type = self.picking_type_id
        numbers = (
            self.env["stock.picking.type"]._kingdee_workshop_numbers(picking_type)
            if picking_type else set())
        if numbers:
            if product_workshop in numbers:
                return product_workshop
            if len(numbers) == 1:
                return next(iter(numbers))
            if product_workshop:
                return product_workshop
            return sorted(numbers)[0]
        return product_workshop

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
            workshop = self._kingdee_workshop_number()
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
                (_("workshop"), self._kingdee_workshop_number()),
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

    def _kingdee_is_existing_document(self):
        """Whether the account already holds a copy of this order."""
        self.ensure_one()
        if self.kingdee_sync_state == "cancelled":
            return False
        return bool(
            (self.kingdee_master_id or "").strip()
            or (self.kingdee_number or "").strip())

    def _kingdee_prepare_existing_document(self, client, map_row, number, record_id=None):
        """Un-audit the order before saving an update of its fields."""
        self.ensure_one()
        record_id = str(record_id or (self.kingdee_master_id or "")).strip()
        if not record_id.isdigit() and not self._kingdee_is_existing_document():
            return False
        state = client.bill_state(
            MO_FORM, number,
            record_id=record_id if record_id.isdigit() else None)
        if not state:
            if record_id.isdigit():
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_master_id": False,
                })
            return False
        if state.get("cancelled"):
            raise UserError(_(
                "%(document)s is voided in Kingdee (%(number)s): reopen it in "
                "Kingdee or cancel it in Odoo before updating it.",
            ) % {"document": self.display_name, "number": number})
        status = state.get("status") or ""
        if status in ("B", "C"):
            client.bill_action(
                "UnAudit", MO_FORM, numbers=[number], res_record=self)
        return True

    @api.model
    def _kingdee_mo_same_datetime(self, value, expected):
        """Compare a Kingdee read-back datetime with an Odoo datetime."""
        text = str(value or "").replace("T", " ").strip()[:19]
        expected_text = fields.Datetime.to_string(expected)[:19] if expected else ""
        return text == expected_text

    def _kingdee_mo_matches(self, data, entry):
        """Whether the Kingdee copy carries the values of this order."""
        self.ensure_one()
        workshop = self._kingdee_workshop_number()
        header = data.get("WorkShopID") if isinstance(data.get("WorkShopID"), dict) else {}
        item = entry.get("WorkShopID") if isinstance(entry.get("WorkShopID"), dict) else {}
        return (
            (data.get("BillType") or {}).get("Number") == "SCDD05_SYS"
            and data.get("CancelStatus") != "B"
            and str(data.get("PPBOMType")) == "1"
            and (data.get("PrdOrgId") or {}).get("Number") == self._kd_org("create")
            and (header.get("Number") or "") == workshop
            and (data.get("Date") or "")[:10] == self._kd_date(self.date_start)
            and self._kingdee_mo_same_datetime(
                entry.get("PlanStartDate"), self.date_start)
            and (entry.get("MaterialId") or {}).get("Number")
            == self._kd_product_number(self.product_id)
            and (entry.get("BomId") or {}).get("Number") == self.bom_id.kingdee_number
            and (entry.get("RoutingId") or {}).get("Number")
            == self.mes_route_id._kingdee_number()
            and (item.get("Number") or "") == workshop
            and (entry.get("UnitId") or {}).get("Number")
            == self._kd_uom_number(self.product_uom_id)
            and not self.product_uom_id.compare(entry.get("Qty", 0), self.product_qty)
        )

    def _kingdee_mo_update(self, client, mapping, data, entry, record_id):
        """Save the current values on the Kingdee copy of an existing order."""
        self.ensure_one()
        self._kingdee_prepare_existing_document(
            client, mapping, (data.get("BillNo") or self._kingdee_number()),
            record_id=str(record_id))
        payload = self._kingdee_bill_payload(client)
        payload["FID"] = int(record_id)
        tree = payload.get("FTreeEntity") or []
        if len(tree) != 1 or not entry.get("Id"):
            raise UserError(_("Kingdee did not return a unique main production entry."))
        # Keep the existing entry and every other row of the Kingdee tree
        # (co-products or by-products): only the values of the main entry are
        # sent, IsDeleteEntry stays off so nothing is removed.
        tree[0]["FEntryID"] = int(entry["Id"])
        options = dict(mapping.save_options or {})
        options["IsDeleteEntry"] = "False"
        client.save(MO_FORM, payload, res_record=self, **options)
        updated = client.get_response_data(client.view(
            MO_FORM, record_id=str(record_id), res_record=self))
        return updated, self._kingdee_mo_identity(updated)

    def _kingdee_push_one(self):
        if not self._kingdee_linked_mode():
            return super()._kingdee_push_one()
        self.lock_for_update(allow_referencing=True)
        if self.state in ("draft", "cancel"):
            raise UserError(_("Confirm the manufacturing order before pushing it to Kingdee."))
        change_seq = self.kingdee_change_seq or 0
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
        if existing and not self._kingdee_mo_matches(data, entry):
            data, entry = self._kingdee_mo_update(
                client, mapping, data, entry, record_id)
        if not self._kingdee_mo_matches(data, entry):
            raise UserError(_("The existing Kingdee production order does not match this manufacturing order."))
        result = self._kingdee_finish_manufacturing(client, mapping, data, self.product_qty)
        self.kingdee_mo_entry_id = str(entry["Id"])
        self.invalidate_recordset(["kingdee_change_seq"])
        if (self.kingdee_change_seq or 0) != change_seq:
            self._kingdee_mark_modified(_(
                "Changed in Odoo while it was being synchronized: it will be sent "
                "again."))
        return result

    def action_confirm(self):
        """Push the order to Kingdee as soon as the plan releases it."""
        result = super().action_confirm()
        self.filtered(lambda mo: mo.state == "confirmed")._kingdee_auto_push()
        return result
