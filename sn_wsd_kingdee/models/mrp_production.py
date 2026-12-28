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

import logging

_logger = logging.getLogger(__name__)

MO_FORM = "PRD_MO"
SUB_SUBREQORDER_FORM = "SUB_SUBREQORDER"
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
        "mes_route_id", "mes_order_type", "picking_type_id", "date_start",
        "subcontractor_id", "move_raw_ids",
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
            form_id, bill_type = (
                (SUB_SUBREQORDER_FORM, "WWDD01_SYS")
                if vals.get("subcontractor_id") else (MO_FORM, "SCDD03_SYS"))
            number = rule_model._sn_allocate_number(
                company, form_id, bill_type,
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

    def _kingdee_bill_check_ready(self):
        self.ensure_one()
        if not self.date_start:
            raise UserError(_(
                "Please fill in the Planned Start of %s before pushing it to Kingdee."
            ) % self.display_name)
        return super()._kingdee_bill_check_ready()

    @staticmethod
    def _kingdee_watched_value(record, field):
        value = record[field]
        if isinstance(value, models.BaseModel):
            return tuple(value.ids)
        return value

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

    def _kd_mo_local_datetime(self, value):
        """Format an Odoo datetime in the manufacturing order's local timezone.

        Odoo stores datetimes in UTC while the operators plan in their own
        timezone: formatting the raw UTC value sent a document date late in the
        evening as the previous day in Kingdee (MO26120339). Background pushes
        run as the superuser without a timezone, so the creator's timezone is
        the fallback before the company's and ``Asia/Shanghai``.
        """
        if not value:
            return ""
        tz_name = (
            self.env.context.get("tz")
            or (self.create_uid.partner_id.tz if self.create_uid else False)
            or (self.company_id.partner_id.tz if self.company_id else False)
            or "Asia/Shanghai"
        )
        local_value = fields.Datetime.context_timestamp(
            self.with_context(tz=tz_name), value)
        return local_value.strftime("%Y-%m-%d %H:%M:%S")

    def _kd_mo_date(self, value):
        """Local calendar date of a manufacturing order datetime."""
        return self._kd_mo_local_datetime(value)[:10]

    def _kingdee_bill_qty_amount(self):
        self.ensure_one()
        return self.product_qty or 0.0, 0.0

    def _kingdee_is_subcontract_mo(self):
        return "subcontractor_id" in self._fields and bool(self.subcontractor_id)

    def _kingdee_bill_kind(self):
        self.ensure_one()
        if self._kingdee_is_subcontract_mo():
            return "subcontract_order"
        return super()._kingdee_bill_kind()

    def _kd_creator_candidates(self):
        self.ensure_one()
        candidates = []
        if self._kingdee_is_subcontract_mo():
            # Subcontracting manufacturing orders are created automatically by
            # the receipt of the subcontracting purchase order: their Odoo
            # creator is the system administrator. Name the buyer of the
            # purchase order instead.
            for picking in self.picking_ids:
                purchase = getattr(picking, "purchase_id", False)
                if not purchase:
                    continue
                candidates.append(purchase.create_uid)
                reviewer = getattr(purchase, "sn_reviewer_id", False)
                if reviewer:
                    candidates.append(reviewer)
                if getattr(purchase, "user_id", False):
                    candidates.append(purchase.user_id)
        candidates.extend([self.create_uid, self.user_id])
        return candidates

    def _kd_approver_is_required(self):
        return True

    def _kd_approver_candidates(self):
        self.ensure_one()
        return self._kd_creator_candidates()

    def _kingdee_subcontract_stock_number(self):
        """Kingdee warehouse receiving the finished product of the subcontract order."""
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id or self.env["stock.warehouse"].search(
            [("company_id", "=", self.company_id.id)], limit=1)
        locations = self.env["stock.location"]
        if warehouse:
            locations |= warehouse.lot_stock_id
        for move in self.move_finished_ids:
            if move.location_dest_id.usage == "internal":
                locations |= move.location_dest_id
        for location in locations:
            number = self._kd_stock_number(location)
            if number:
                return number
        return self._kd_stock_number(self.location_dest_id)

    def _kingdee_parts_subcontract_order(self, map_row, account):
        """``SUB_SUBREQORDER``: the outsourcing order behind a subcontract MO."""
        self.ensure_one()
        org = self._kd_org("create")
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDATE", self._kd_mo_date(self.date_start))
        self._kd_put(header, "FBillType", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FSubOrgId", self._kd_ref(org))
        header["FOwnerTypeId"] = self._kd_owner_type(account)
        self._kd_put(header, "FOwnerId", self._kd_ref(org))
        header["FPPBOMType"] = (map_row.production_bom_type or "1").strip()
        entry = {}
        self._kd_put(entry, "FMaterialId",
                     self._kd_ref(self._kd_product_number(self.product_id)))
        entry["FProductType"] = "1"
        entry["FQty"] = self.product_qty or 0.0
        uom = self._kingdee_product_uom()
        self._kd_put(entry, "FUnitID", self._kd_ref(self._kd_uom_number(uom)))
        self._kd_put(entry, "FBaseUnitId", self._kd_ref(
            self._kd_uom_number(self.product_id.uom_id)))
        self._kd_put(entry, "FPlanStartDate",
                     self._kd_mo_local_datetime(self.date_start))
        self._kd_put(entry, "FPlanFinishDate", self._kd_mo_local_datetime(
            self.date_finished or self.date_deadline or self.date_start))
        self._kd_put(entry, "FBomId",
                     self._kd_ref(self.bom_id.kingdee_number))
        self._kd_put(entry, "FSupplierId", self._kd_ref(
            self._kd_partner_number(self.subcontractor_id, "supplier")))
        entry["FStatus"] = "1"
        self._kd_put(entry, "FRequestOrgId", self._kd_ref(org))
        self._kd_put(entry, "FStockInOrgId", self._kd_ref(org))
        self._kd_put(entry, "FPurorgId", self._kd_ref(org))
        self._kd_put(entry, "FSettleOrgId", self._kd_ref(org))
        self._kd_put(entry, "FStockID",
                     self._kd_ref(self._kingdee_subcontract_stock_number()))
        entry["FStockInLimitH"] = self.product_qty or 0.0
        entry["FStockInLimitL"] = self.product_qty or 0.0
        entry["FYieldRate"] = 100.0
        entry["FCostRate"] = 100.0
        entry["FCreateType"] = "1"
        entry["FScheduleStatus"] = "1"
        header["FTreeEntity"] = [entry]
        return header

    def _kingdee_bill_parts(self, kind, map_row, account):
        if kind == "subcontract_order":
            return self._kingdee_parts_subcontract_order(map_row, account)
        header = {"FBillNo": self._kingdee_number()}
        self._kd_put(header, "FDate", self._kd_mo_date(self.date_start))
        self._kd_put(header, "FBillType", self._kd_ref(map_row.bill_type_number))
        self._kd_put(header, "FPrdOrgId", self._kd_ref(self._kd_org("create")))
        self._kd_put(header, "FOwnerTypeId", self._kd_owner_type(account))
        self._kd_put(header, "FOwnerId", self._kd_ref(self._kd_org("create")))
        header["FPPBOMType"] = (map_row.production_bom_type or "2").strip()
        entry = {}
        self._kd_put(entry, "FMaterialId",
                     self._kd_ref(self._kd_product_number(self.product_id)))
        entry["FQty"] = self.product_qty or 0.0
        uom = self._kingdee_product_uom()
        self._kd_put(entry, "FUnitId", self._kd_ref(self._kd_uom_number(uom)))
        self._kd_put(entry, "FBaseUnitId", self._kd_ref(
            self._kd_uom_number(self.product_id.uom_id)))
        entry["FProductType"] = "1"
        self._kd_put(entry, "FPlanStartDate", self._kd_mo_local_datetime(self.date_start))
        self._kd_put(entry, "FPlanFinishDate", self._kd_mo_local_datetime(
            self.date_finished or self.date_deadline))
        self._kd_put(entry, "FStockInOrgId", self._kd_ref(self._kd_org("create")))
        entry["FCreateType"] = "1"
        entry["FReqType"] = "2"
        entry["FScheduleStatus"] = "1"
        entry["FFirstInspectStatus"] = "B"
        entry["FFirstQCControlType"] = "0"
        if account.linked_manufacturing:
            rework = self.mes_order_type == "rework"
            header.update(
                FBillType=self._kd_ref("SCDD09_SYS" if rework else "SCDD05_SYS"),
                # A rework order is kept on the main product only in the account
                # even when it names a bill of materials: it forces FPPBOMType 2.
                FPPBOMType="2" if rework else ("1" if self.bom_id else "2"),
                FIsRework=rework,
            )
            workshop = self._kingdee_workshop_number()
            header["FWorkShopID0"] = self._kd_ref(workshop)
            entry.update(
                FRoutingId=self._kd_ref(self.mes_route_id._kingdee_number()),
                FWorkShopID=self._kd_ref(workshop),
            )
            if self.bom_id:
                entry["FBomId"] = self._kd_ref(self.bom_id.kingdee_number)
        header["FTreeEntity"] = [entry]
        return header

    def _kingdee_bill_required_settings(self):
        checks = [
            (_("product"), self._kd_product_number(self.product_id)),
        ]
        if self._kingdee_is_subcontract_mo():
            checks.extend([
                (_("bill of materials"),
                 self.bom_id and (self.bom_id.kingdee_number or "").strip()),
                (_("subcontractor"), self._kd_partner_number(
                    self.subcontractor_id, "supplier")),
                (_("stock location"), self._kingdee_subcontract_stock_number()),
                (_("unit of measure"),
                 self._kd_uom_number(self._kingdee_product_uom())),
            ])
            return checks
        if self._kingdee_linked_mode():
            checks.extend([
                (_("process route"), self.mes_route_id and self.mes_route_id._kingdee_number()),
                (_("workshop"), self._kingdee_workshop_number()),
            ])
            if self.mes_order_type != "rework" or self.bom_id:
                checks.append((_("bill of materials"), self.bom_id.kingdee_number))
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

    def _kingdee_view_document(self, client, record_id=None, number=None):
        """Read the Kingdee production order and its main entry."""
        self.ensure_one()
        record_id = str(record_id or (self.kingdee_master_id or "")).strip()
        if record_id.isdigit():
            answer = client.view(MO_FORM, record_id=record_id, res_record=self)
        else:
            number = (number or self._kingdee_number()).strip()
            if not number:
                raise UserError(_(
                    "%s has no number to identify it in Kingdee.") % self.display_name)
            answer = client.view(MO_FORM, number=number, res_record=self)
        data = client.get_response_data(answer)
        if not isinstance(data, dict) or not data.get("Id"):
            raise UserError(_(
                "Kingdee returned nothing for production order %(number)s.",
            ) % {"number": number or self._kingdee_number()})
        return data, self._kingdee_mo_identity(data)

    def _kingdee_execute(self, client, form_id, operation, numbers=None,
                         head_id=None, entry_ids=None):
        """Run one business operation of a form on its bill/entry ids."""
        pk_entry_ids = []
        if head_id and entry_ids:
            pk_entry_ids = [{
                "Id": str(head_id),
                "EntryIds": ",".join(str(entry) for entry in entry_ids),
            }]
        return client.execute_operation(
            form_id, operation, numbers=numbers or [],
            pk_entry_ids=pk_entry_ids, res_record=self)

    @staticmethod
    def _kingdee_operation_errors(answer):
        """Error messages Kingdee returns inside an operation answer."""
        result = answer.get("Result") if isinstance(answer, dict) else {}
        status = result.get("ResponseStatus") if isinstance(result, dict) else {}
        errors = (status or {}).get("Errors") or []
        return "; ".join(
            str(error.get("Message") or error) for error in errors if error)

    def _kingdee_view_plan(self, client, plan_number):
        """Operation plan read-back: head id, operation ids and their statuses."""
        data = client.get_response_data(client.view(
            PLAN_FORM, number=plan_number, res_record=self))
        entry_ids = []
        statuses = []
        for entity in data.get("Entity", []) or []:
            for sub in (entity.get("SubEntity") or entity.get("FSubEntity") or []):
                if sub.get("Id"):
                    entry_ids.append(sub["Id"])
                    statuses.append(str(sub.get("OperStatus") or ""))
        return data, entry_ids, statuses

    def _kingdee_unwind_plans(self, client, number):
        """Remove the operation plans Kingdee generated for a released order.

        A production order only goes back to plan-confirmed while its operation
        plans are not released, started or closed. The plan of an order pushed
        from Odoo is derived from the order itself and Kingdee regenerates it on
        the next audit, so it is stepped back to plan-confirmed and deleted.
        """
        rows = list(client.iter_bill_query(
            PLAN_FORM, "FID,FBillNo,FMONumber,FDocumentStatus",
            filter_string="FMONumber = '%s'" % number.replace("'", "''"),
            page_size=50))
        for row in rows:
            plan_number = (row.get("FBillNo") or "").strip()
            if not plan_number:
                continue
            data, entry_ids, statuses = self._kingdee_view_plan(client, plan_number)
            head_id = data.get("Id") or row.get("FID")
            doc_status = str(data.get("DocumentStatus") or "").strip()
            if any(status not in ("0", "1", "2", "3", "4") for status in statuses):
                raise UserError(_(
                    "The Kingdee operation plan %(plan)s of %(number)s is finished "
                    "or closed: it cannot be reversed automatically.",
                ) % {"plan": plan_number, "number": number})
            if "4" in statuses:
                self._kingdee_execute(
                    client, PLAN_FORM, "UnDoToRelease",
                    head_id=head_id, entry_ids=entry_ids)
                data, entry_ids, statuses = self._kingdee_view_plan(client, plan_number)
                doc_status = str(data.get("DocumentStatus") or "").strip()
                if any(status not in ("0", "1", "2", "3") for status in statuses):
                    raise UserError(_(
                        "Kingdee refused to step the operation plan %(plan)s back "
                        "from started.",) % {"plan": plan_number})
            if doc_status == "C":
                client.bill_action(
                    "UnAudit", PLAN_FORM, numbers=[plan_number], res_record=self)
            if "3" in statuses:
                self._kingdee_execute(
                    client, PLAN_FORM, "UnDoToPlanConfirm",
                    head_id=head_id, entry_ids=entry_ids)
                data, entry_ids, statuses = self._kingdee_view_plan(client, plan_number)
            if any(status not in ("0", "1", "2") for status in statuses):
                raise UserError(_(
                    "Kingdee refused to step the operation plan %(plan)s back to "
                    "plan-confirmed.",) % {"plan": plan_number})
            client.bill_action(
                "Delete", PLAN_FORM, numbers=[plan_number], res_record=self)

    def _kingdee_unwind_business_status(self, client, number, record_id=None):
        """Bring a released or started order back to plan-confirmed.

        Kingdee only accepts UnAudit (and therefore Save) while the business
        status of the entry is 计划 or 计划确认. Reversing a started order first
        removes the operation plan Kingdee generated for it and steps the order
        back to 计划确认; the next audit regenerates the plan and ``ToStart``
        releases the order again.
        """
        self.ensure_one()
        data, entry = self._kingdee_view_document(
            client, record_id=record_id, number=number)
        status = str(entry.get("Status") or "")
        if status in ("1", "2"):
            return data, entry
        if status not in ("3", "4"):
            raise UserError(_(
                "The Kingdee production order %(number)s is finished or closed "
                "(business status %(status)s): reverse it in Kingdee before "
                "updating or cancelling it.",
            ) % {"number": data.get("BillNo") or number, "status": status})
        self._kingdee_unwind_plans(client, data.get("BillNo") or number)
        data, entry = self._kingdee_view_document(
            client, record_id=data.get("Id"), number=number)
        number = data.get("BillNo") or number
        status = str(entry.get("Status") or "")
        if status == "4":
            self._kingdee_execute(
                client, MO_FORM, "UndoToRelease", numbers=[number],
                head_id=data.get("Id"), entry_ids=[entry.get("Id")])
            data, entry = self._kingdee_view_document(
                client, record_id=data.get("Id"), number=number)
            status = str(entry.get("Status") or "")
        if status == "3":
            self._kingdee_execute(
                client, MO_FORM, "UndoToPlanConfirm", numbers=[number],
                head_id=data.get("Id"), entry_ids=[entry.get("Id")])
            data, entry = self._kingdee_view_document(
                client, record_id=data.get("Id"), number=number)
            status = str(entry.get("Status") or "")
        if status not in ("1", "2"):
            raise UserError(_(
                "Kingdee could not bring the production order %(number)s back to "
                "plan-confirmed (business status %(status)s).",
            ) % {"number": number, "status": status})
        return data, entry

    def _kingdee_align_operation_plan_users(self, client):
        """Name the production order operator as the operation plan creator/approver.

        Kingdee generates the operation plan (``SFC_OperationPlanning``) from the
        production order when the order is released/started, under the WebAPI
        session user. The plan must carry the same creator and approver as the
        production order.
        """
        self.ensure_one()
        ref = self._kd_creator_ref()
        expected = str((ref or {}).get("FUserId") or "").strip()
        number = (self.kingdee_number or "").strip()
        if not expected or not number:
            return 0
        try:
            rows = list(client.iter_bill_query(
                PLAN_FORM, "FID,FBillNo,FMONumber,FCreatorId,FApproverId",
                filter_string="FMONumber = '%s'" % number.replace("'", "''"),
                page_size=100,
            ))
        except Exception:
            _logger.warning(
                "Unable to read the Kingdee operation plans of %s", number,
                exc_info=True)
            return 0
        seen = set()
        aligned = 0
        for row in rows:
            fid = str(row.get("FID") or "").strip()
            if not fid.isdigit() or fid in seen:
                continue
            seen.add(fid)
            creator = str(row.get("FCreatorId") or "").strip()
            approver = str(row.get("FApproverId") or "").strip()
            if creator == expected and approver == expected:
                continue
            try:
                client.save(
                    PLAN_FORM,
                    {"FID": int(fid), "FCreatorId": ref, "FApproverId": ref},
                    res_record=self, IsDeleteEntry="False",
                    NeedUpDateFields=["FCreatorId", "FApproverId"],
                    ValidateFlag="False",
                )
                aligned += 1
            except Exception:
                _logger.warning(
                    "Unable to set the operator on Kingdee operation plan %s of %s",
                    row.get("FBillNo"), number, exc_info=True)
        return aligned

    def _kingdee_start_production(self, client):
        """Release the audited order to 开工 in Kingdee and verify the status."""
        self.ensure_one()
        data, entry = self._kingdee_view_document(client)
        if str(data.get("DocumentStatus") or "") != "C":
            return data, entry
        status = str(entry.get("Status") or "")
        if status in ("4", "5", "6", "7"):
            self._kingdee_align_operation_plan_users(client)
            return data, entry
        number = data.get("BillNo") or self._kingdee_number()
        last_error = ""
        for operation in ("ToStart", "ToRelease"):
            try:
                answer = self._kingdee_execute(
                    client, MO_FORM, operation, numbers=[number],
                    head_id=data.get("Id"), entry_ids=[entry.get("Id")])
            except UserError as error:
                last_error = str(error)
                continue
            last_error = self._kingdee_operation_errors(answer) or last_error
            after, after_entry = self._kingdee_view_document(
                client, record_id=data.get("Id"), number=number)
            status = str(after_entry.get("Status") or "")
            if status in ("4", "5", "6", "7"):
                self._kingdee_align_operation_plan_users(client)
                return after, after_entry
        if self.mes_order_type == "rework" and "必须存在工序计划" in last_error:
            after, after_entry = self._kingdee_view_document(
                client, record_id=data.get("Id"), number=number)
            status = str(after_entry.get("Status") or "")
            if status not in ("4", "5", "6", "7"):
                message = _(
                    "Pushed to Kingdee: %(number)s, document status %(document)s. "
                    "The Kingdee rework order has business status %(status)s and no "
                    "operation plan yet: generate and audit its operation plan in "
                    "Kingdee, then push again to start it.",
                ) % {
                    "number": number,
                    "document": after.get("DocumentStatus") or data.get("DocumentStatus") or "",
                    "status": status,
                }
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_sync_message": message,
                })
                return after, after_entry
        raise UserError(_(
            "Kingdee did not start the production order %(number)s (business "
            "status %(status)s %(error)s).",
        ) % {"number": number, "status": status, "error": last_error})

    def _kingdee_ensure_route(self, client):
        """Make sure an MO-specific route exists in Kingdee before the push."""
        self.ensure_one()
        route = self.mes_route_id
        if route and route.is_mo_override:
            route.with_company(self.company_id)._kingdee_save_mo_override(
                activate=True)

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
            self._kingdee_unwind_business_status(
                client, number, record_id=record_id or None)
            client.bill_action(
                "UnAudit", MO_FORM, numbers=[number], res_record=self)
        return True

    def _kingdee_mo_same_datetime(self, value, expected):
        """Compare a Kingdee read-back datetime with an Odoo datetime."""
        text = str(value or "").replace("T", " ").strip()[:19]
        expected_text = self._kd_mo_local_datetime(expected)
        return text == expected_text

    def _kingdee_mo_mismatch_reasons(self, data, entry):
        """Fields on which the existing Kingdee order differs from this order."""
        self.ensure_one()
        workshop = self._kingdee_workshop_number()
        header = data.get("WorkShopID") if isinstance(data.get("WorkShopID"), dict) else {}
        item = entry.get("WorkShopID") if isinstance(entry.get("WorkShopID"), dict) else {}
        rework = self.mes_order_type == "rework"
        bom_number = (self.bom_id.kingdee_number or "") if self.bom_id else ""
        checks = (
            ("bill type", (data.get("BillType") or {}).get("Number"),
             "SCDD09_SYS" if rework else "SCDD05_SYS"),
            ("rework flag", bool(data.get("IsRework")), rework),
            ("cancelled", data.get("CancelStatus") == "B", False),
            ("bom expansion", str(data.get("PPBOMType")),
             "2" if rework else ("1" if self.bom_id else "2")),
            ("organization", (data.get("PrdOrgId") or {}).get("Number"),
             self._kd_org("create")),
            ("workshop", header.get("Number") or "", workshop),
            ("date", (data.get("Date") or "")[:10],
             self._kd_mo_date(self.date_start)),
            ("start", str(entry.get("PlanStartDate") or "").replace("T", " ")[:19],
             self._kd_mo_local_datetime(self.date_start)),
            ("material", (entry.get("MaterialId") or {}).get("Number"),
             self._kd_product_number(self.product_id)),
            ("routing", (entry.get("RoutingId") or {}).get("Number"),
             self.mes_route_id._kingdee_number()),
            ("line workshop", item.get("Number") or "", workshop),
            ("unit", (entry.get("UnitId") or {}).get("Number"),
             self._kd_uom_number(self.product_uom_id)),
        )
        reasons = [
            "%s (%s != %s)" % (label, read, expected)
            for label, read, expected in checks if read != expected
        ]
        if self.bom_id and not reasons:
            if ((entry.get("BomId") or {}).get("Number") or "") != bom_number:
                reasons.append("bom (%s != %s)" % (
                    (entry.get("BomId") or {}).get("Number") or "", bom_number))
        if self.product_uom_id.compare(entry.get("Qty", 0), self.product_qty):
            reasons.append("quantity (%s != %s)" % (
                entry.get("Qty", 0), self.product_qty))
        return reasons

    def _kingdee_mo_matches(self, data, entry):
        """Whether the Kingdee copy carries the values of this order."""
        self.ensure_one()
        return not self._kingdee_mo_mismatch_reasons(data, entry)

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

    def _kingdee_component_requirements(self):
        """Material quantities the Odoo order consumes, keyed by Kingdee identity."""
        self.ensure_one()
        requirements = {}
        for move in self.move_raw_ids:
            if move.state == "cancel" or not move.product_id:
                continue
            material = (self._kd_product_number(move.product_id) or "").strip()
            if not material:
                continue
            uom = (self._kd_uom_number(move.product_uom or move.product_id.uom_id)
                   or "").strip()
            key = (material, uom)
            requirements[key] = (
                requirements.get(key, 0.0) + float(move.product_uom_qty or 0.0))
        return requirements

    def _kingdee_ppbom_entry_values(self, entry, qty, material=None, unit=None):
        """Save row of one production material list entry with the required quantity.

        The entry fields that share a name with a header field carry a ``2``
        suffix in the object metadata (``FMaterialID2``, ``FUnitID2``,
        ``FTimeUnit2``, ``FNeedQty2``); an existing row is matched by its entry
        id and names its material ``FMaterialID``. A new row also needs the
        usage ratio fields, whose denominators must not be zero.
        """
        entry = entry or {}
        existing = bool(entry.get("Id"))
        material = material or (entry.get("MaterialID") or {}).get("Number") or ""
        unit = unit or (entry.get("UnitID") or {}).get("Number") or ""
        supply = entry.get("SupplyOrg") or {}

        def ratio(field, default=1.0):
            try:
                value = float(entry.get(field) or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            return value or default

        row = {
            "FMaterialID" if existing else "FMaterialID2": self._kd_ref(material),
            "FMaterialType": entry.get("MaterialType") or "1",
            "FUnitID2": self._kd_ref(unit),
            "FTimeUnit2": entry.get("TimeUnit") or "1",
            "FDosageType": entry.get("DosageType") or "2",
            "FIssueType": entry.get("IssueType") or "1",
            "FSupplyOrg": self._kd_ref(
                supply.get("Number") or self._kd_org("create")),
            "FReserveType": entry.get("ReserveType") or "1",
            "FOverControlMode": entry.get("OverControlMode") or "3",
            "FNumerator": ratio("Numerator"),
            "FDenominator": ratio("Denominator"),
            "FBOMNumerator": ratio("BOMNumerator"),
            "FBOMDenominator": ratio("BOMDenominator"),
            "FBaseNumerator": ratio("BaseNumerator"),
            "FBASEDENOMINATOR": ratio("BaseDenominator"),
            "FBaseBOMNumerator": ratio("BaseBOMNumerator"),
            "FBASEBOMDENOMINATOR": ratio("BaseBomDenominator"),
            "FNeedQty2": qty,
            "FMustQty": qty,
            "FStdQty": qty,
            "FBaseNeedQty": qty,
            "FBaseMustQty": qty,
            "FBaseStdQty": qty,
        }
        if existing:
            row["FEntryID"] = entry["Id"]
        return row

    def _kingdee_ppbom_status(self, client, doc_id):
        data = client.get_response_data(client.view(
            "PRD_PPBOM", record_id=str(doc_id), res_record=self))
        return str(data.get("DocumentStatus") or "").strip()

    def _kingdee_sync_material_list(self, client):
        """Align the Kingdee production material list with the Odoo components.

        The account generated its material list from its own BOM. A component
        added, removed or resized on the Odoo order changes only the order, so
        the list is edited directly: existing entries keep their identity, a
        removed material leaves the Save rows (``IsDeleteEntry``) and a new one
        is appended. The list is audited again because the material issue push
        reads the audited one.
        """
        self.ensure_one()
        if not self._kingdee_linked_mode() or not self.bom_id:
            return False
        if not self.kingdee_mo_entry_id:
            return False
        requirements = self._kingdee_component_requirements()
        if not requirements:
            return False
        source = self._kingdee_manufacturing_query(
            client, "PRD_PPBOM", "FID",
            f"FMOEntryID = {int(self.kingdee_mo_entry_id)} "
            "AND FDocumentStatus = 'C'",
        )
        if not source:
            rows = list(client.iter_bill_query(
                "PRD_PPBOM", "FID,FBillNo,FDocumentStatus",
                filter_string="FMOEntryID = %s" % int(self.kingdee_mo_entry_id),
                page_size=10))
            if not rows:
                raise UserError(_(
                    "No audited Kingdee production material list was found."))
            source = max(rows, key=lambda row: int(row.get("FID") or 0))
        data = client.get_response_data(client.view(
            "PRD_PPBOM", record_id=str(source["FID"]), res_record=self))
        doc_id = data.get("Id") or source.get("FID")
        bill_no = data.get("BillNo")
        entries = list(data.get("PPBomEntry") or [])
        save_entries = []
        seen = set()
        changed = len(entries) != len(requirements)
        for entry in entries:
            key = ((entry.get("MaterialID") or {}).get("Number") or "",
                   (entry.get("UnitID") or {}).get("Number") or "")
            if key in requirements and key not in seen:
                seen.add(key)
                qty = requirements[key]
                if (abs(float(entry.get("NeedQty") or 0.0) - qty) > 1e-5
                        or abs(float(entry.get("MustQty") or 0.0) - qty) > 1e-5):
                    changed = True
                save_entries.append(
                    self._kingdee_ppbom_entry_values(entry, qty))
            else:
                changed = True
        for key, qty in requirements.items():
            if key in seen:
                continue
            changed = True
            save_entries.append(self._kingdee_ppbom_entry_values(
                {}, qty, material=key[0], unit=key[1]))
        if not changed:
            return False
        audited = str(data.get("DocumentStatus") or "").strip() == "C"
        try:
            if audited:
                client.bill_action(
                    "UnAudit", "PRD_PPBOM", numbers=[bill_no], res_record=self)
            client.save("PRD_PPBOM", {
                "FID": int(doc_id),
                "FEntity": save_entries,
            }, res_record=self, IsDeleteEntry="True")
            status = self._kingdee_ppbom_status(client, doc_id)
            if status in ("A", "D"):
                client.bill_action(
                    "Submit", "PRD_PPBOM", numbers=[bill_no], res_record=self)
                status = self._kingdee_ppbom_status(client, doc_id)
            if status == "B":
                client.bill_action(
                    "Audit", "PRD_PPBOM", numbers=[bill_no], res_record=self)
                status = self._kingdee_ppbom_status(client, doc_id)
            if status != "C":
                raise UserError(_(
                    "Kingdee did not confirm the production material list %(number)s "
                    "after synchronizing the components (document status %(status)s).",
                ) % {"number": bill_no, "status": status})
            after = client.get_response_data(client.view(
                "PRD_PPBOM", record_id=str(doc_id), res_record=self))
            after_rows = {}
            for row in after.get("PPBomEntry") or []:
                key = ((row.get("MaterialID") or {}).get("Number") or "",
                       (row.get("UnitID") or {}).get("Number") or "")
                after_rows[key] = (
                    after_rows.get(key, 0.0) + float(row.get("MustQty") or 0.0))
            if (set(after_rows) != set(requirements)
                    or any(abs(after_rows[key] - requirements[key]) > 1e-5
                           for key in requirements)):
                raise UserError(_(
                    "The Kingdee material list %(number)s does not match the Odoo "
                    "components after the update.",
                ) % {"number": bill_no})
        except Exception:
            if audited:
                try:
                    current = self._kingdee_ppbom_status(client, doc_id)
                    if current in ("A", "D"):
                        client.bill_action(
                            "Submit", "PRD_PPBOM", numbers=[bill_no], res_record=self)
                        current = self._kingdee_ppbom_status(client, doc_id)
                    if current == "B":
                        client.bill_action(
                            "Audit", "PRD_PPBOM", numbers=[bill_no], res_record=self)
                except Exception:  # noqa: BLE001
                    _logger.warning(
                        "Unable to restore the audit state of Kingdee material list %s",
                        bill_no)
            raise
        return True

    def _kingdee_push_one(self):
        self.ensure_one()
        if self._kingdee_is_subcontract_mo():
            return super()._kingdee_push_one()
        if not self._kingdee_linked_mode():
            result = super()._kingdee_push_one()
            if (self.kingdee_master_id or "").strip():
                client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
                _data, entry = self._kingdee_start_production(client)
                self.kingdee_mo_entry_id = str(entry["Id"])
            return result
        self.lock_for_update(allow_referencing=True)
        if self.state in ("draft", "cancel"):
            raise UserError(_("Confirm the manufacturing order before pushing it to Kingdee."))
        change_seq = self.kingdee_change_seq or 0
        self._kingdee_bill_check_ready()
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
        mapping = self._kingdee_bill_map()
        self._kingdee_ensure_route(client)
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
            reasons = self._kingdee_mo_mismatch_reasons(data, entry)
            raise UserError(_(
                "The existing Kingdee production order does not match this "
                "manufacturing order: %s.",
            ) % "; ".join(reasons))
        result = self._kingdee_finish_manufacturing(client, mapping, data, self.product_qty)
        self._kingdee_sync_material_list(client)
        _started, started_entry = self._kingdee_start_production(client)
        self.kingdee_mo_entry_id = str(started_entry["Id"])
        self.invalidate_recordset(["kingdee_change_seq"])
        if (self.kingdee_change_seq or 0) != change_seq:
            self._kingdee_mark_modified(_(
                "Changed in Odoo while it was being synchronized: it will be sent "
                "again."))
        return result

    def action_cancel(self):
        """Cancel the Kingdee copy with the order: an audited order must not survive."""
        result = super().action_cancel()
        self._kingdee_auto_cancel()
        return result

    def _kingdee_store_readback(self, data):
        result = super()._kingdee_store_readback(data)
        if self._kingdee_is_subcontract_mo():
            entries = [
                entry for entry in data.get("TreeEntity") or []
                if isinstance(entry, dict) and str(entry.get("ProductType")) == "1"
            ]
            if entries and entries[0].get("Id") and not self.kingdee_mo_entry_id:
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_mo_entry_id": str(entries[0]["Id"]),
                })
        return result

    def _kingdee_void_bill(self, client, map_row, number, status):
        if self._kingdee_is_subcontract_mo():
            return super()._kingdee_void_bill(client, map_row, number, status)
        """Step a released order back before Kingdee voids its copy."""
        self._kingdee_unwind_business_status(client, number)
        return super()._kingdee_void_bill(client, map_row, number, status)

    def _kingdee_unsubmit(self, client, map_row, number, status):
        if self._kingdee_is_subcontract_mo():
            return super()._kingdee_unsubmit(client, map_row, number, status)
        """Step a released order back before Kingdee un-audits or deletes it."""
        self._kingdee_unwind_business_status(client, number)
        return super()._kingdee_unsubmit(client, map_row, number, status)

    def action_customize_mes_route(self):
        """Push the MO-specific route as soon as the order forks it."""
        result = super().action_customize_mes_route()
        route = self.mes_route_id
        if route and route.is_mo_override and not route._kingdee_sync_disabled():
            try:
                route._kingdee_save_mo_override()
            except Exception as error:  # noqa: BLE001 - the designer must still open
                _logger.warning(
                    "Kingdee route sync failed for %s: %s", route.display_name, error)
        return result

    def action_confirm(self):
        """Push the order to Kingdee as soon as the plan releases it."""
        result = super().action_confirm()
        self.filtered(lambda mo: mo.state == "confirmed")._kingdee_auto_push()
        return result


class StockMove(models.Model):
    """Component changes of an order mirror into its Kingdee material list."""

    _inherit = "stock.move"

    def _kingdee_mark_raw_component_change(self):
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        productions = self.mapped("raw_material_production_id").filtered(
            lambda production: production.state not in ("draft", "cancel", "done"))
        if productions:
            productions._kingdee_mark_modified()
        return True

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        moves._kingdee_mark_raw_component_change()
        return moves

    def write(self, vals):
        watched = [
            field for field in ("product_id", "product_uom_qty", "product_uom")
            if field in vals and field in self._fields
        ]
        before = {}
        if (watched and not self.env.context.get("sn_kingdee_syncing")
                and vals.get("state") not in ("done", "cancel")):
            for move in self:
                before[move.id] = tuple(
                    move[field].id if isinstance(move[field], models.BaseModel)
                    else move[field]
                    for field in watched)
        result = super().write(vals)
        if before and not self.env.context.get("sn_kingdee_syncing"):
            changed = self.filtered(lambda move: tuple(
                move[field].id if isinstance(move[field], models.BaseModel)
                else move[field]
                for field in watched) != before[move.id])
            if changed:
                changed._kingdee_mark_raw_component_change()
        return result

    def unlink(self):
        productions = self.mapped("raw_material_production_id").filtered(
            lambda production: production.state not in ("draft", "cancel", "done"))
        result = super().unlink()
        if productions and not self.env.context.get("sn_kingdee_syncing"):
            productions._kingdee_mark_modified()
        return result
