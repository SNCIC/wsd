from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .mrp_production import MO_FORM, PLAN_FORM


REPORT_FORM = "SFC_OperationReport"
WAGE_CATEGORY = {"piece": "\u8ba1\u4ef6", "hourly": "\u8ba1\u65f6"}


class MesWorkReport(models.Model):
    _name = "mes.work.report"
    _inherit = ["mes.work.report", "sn.wsd.kingdee.bill.mixin"]

    _kingdee_bill_kind_default = "operation_report"
    kingdee_report_queued = fields.Boolean(string="Queued for Kingdee", copy=False, readonly=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        """Number a new report the way the Kingdee account does."""
        rule_model = self.env["sn.wsd.kingdee.number.rule"].sudo()
        now = fields.Datetime.now()
        for vals in vals_list:
            if vals.get("name") and vals.get("name") not in (_("New"), "/"):
                continue
            company = (
                self.env["res.company"].browse(vals.get("company_id"))
                if vals.get("company_id") else self.env.company)
            number = rule_model._sn_allocate_number(
                company, REPORT_FORM, "GXHB01_SYS",
                document_date=now, create_date=now)
            if number:
                vals["name"] = number
        return super().create(vals_list)

    def _kingdee_is_cancelled(self):
        return self.state == "cancelled"

    def _kingdee_bill_map(self):
        if not self._kingdee_linked_mode():
            raise UserError(_("Enable linked manufacturing on the Kingdee account."))
        return super()._kingdee_bill_map()

    def _kingdee_bill_qty_amount(self):
        return self.qty_good, 0.0

    def action_kingdee_push(self):
        if not self.env.user.has_group("mes_core.mes_core_group_manager"):
            raise UserError(_("Only a MES manager can push a work report manually."))
        self.check_access("write")
        self.filtered(lambda report: report.state == "confirmed" and report._kingdee_linked_mode()).kingdee_report_queued = True
        return super().action_kingdee_push()

    def action_confirm(self):
        draft = self.filtered(lambda report: report.state == "draft")
        result = super().action_confirm()
        reports = draft.filtered(lambda report: report.state == "confirmed" and report._kingdee_linked_mode())
        reports.kingdee_report_queued = True
        reports._kingdee_auto_push()
        return result

    def _kingdee_operation_plan(self, client):
        mo = self.mo_id
        if not mo.kingdee_mo_entry_id or not mo.kingdee_master_id:
            raise UserError(_("Synchronize the linked Kingdee production order first."))
        mo.lock_for_update(allow_referencing=True)
        query = f"FMOEntryId = {int(mo.kingdee_mo_entry_id)} AND FCancelStatus = 'A'"
        source = self._kingdee_manufacturing_query(client, PLAN_FORM, "FID", query)
        if source:
            return client.get_response_data(client.view(
                PLAN_FORM, record_id=str(source["FID"]), res_record=self,
            ))
        return mo._kingdee_convert_manufacturing(
            client, MO_FORM, mo.kingdee_master_id, [mo.kingdee_mo_entry_id],
            "SFC_MO2OPTPLN", PLAN_FORM,
        )

    def _kingdee_report_operation(self, plan):
        template = self.node_id.template_id
        operation_code = template._kingdee_number() if template else ""
        operations = [(sequence, step) for sequence in plan.get("Entity", [])
                      if sequence.get("SeqType") == "M"
                      for step in sequence.get("SubEntity", [])
                      if operation_code and (step.get("ProcessId") or {}).get("Number") == operation_code]
        if len(operations) > 1:
            operations = [(sequence, step) for sequence, step in operations
                          if str(step.get("OperNumber")) == str(self.node_id.sequence)]
        if len(operations) != 1:
            raise UserError(_("No unique Kingdee operation matches this route node."))
        return operations[0]

    def _kingdee_report_operators(self):
        operators = []
        for line in self.line_ids:
            employee = line.employee_id.sudo().kingdee_number
            if not employee:
                raise UserError(_("Map the Kingdee employee number for %s.", line.employee_id.display_name))
            operators.append({
                "FEmpinfoId": self._kd_ref(employee),
                "F_QNBG_Combo": WAGE_CATEGORY[line.wage_type],
                "F_QNBG_Qty1": line.piece_qty if line.wage_type == "piece" else 0,
            })
        return operators

    def _kingdee_push_one(self):
        self.lock_for_update(allow_referencing=True)
        if self.state != "confirmed":
            raise UserError(_("Confirm the work report before pushing it to Kingdee."))
        if self.report_type != "normal" or self.qty_ng or self.qty_scrap:
            raise UserError(_("Linked manufacturing currently supports good quantities on normal reports."))
        self._kingdee_bill_check_ready()
        client = self.env["sn.wsd.kingdee.client"].with_company(self.company_id)
        mapping = self._kingdee_bill_map()
        operators = self._kingdee_report_operators()
        if not operators:
            raise UserError(_("Add at least one operator to the work report."))
        plan = self._kingdee_operation_plan(client)
        if plan.get("DocumentStatus") != "C":
            raise UserError(_("Audit and release the Kingdee operation plan %s.", plan.get("BillNo")))
        sequence, step = self._kingdee_report_operation(plan)
        if not self.kingdee_master_id and str(step.get("OperStatus")) not in ("3", "4", "5"):
            raise UserError(_("Audit and release the Kingdee operation plan %s.", plan.get("BillNo")))
        if plan.get("AutoInStore") != "B":
            raise UserError(_("Set automatic receipt to No on Kingdee operation plan %s.", plan.get("BillNo")))
        unit = self._kd_uom_number(self.mo_id.product_uom_id)
        if not unit or (step.get("OperUnitId") or {}).get("Number") != unit:
            raise UserError(_("The Kingdee operation unit must match the manufacturing order unit."))
        if self.kingdee_master_id:
            target = client.get_response_data(client.view(
                REPORT_FORM, record_id=self.kingdee_master_id, res_record=self,
            ))
        else:
            target = self._kingdee_convert_manufacturing(
                client, PLAN_FORM, plan["Id"], [sequence["Id"]],
                "SFC_OPRTPLAN2OPTRRPT", REPORT_FORM,
            )
        entry = self._kingdee_report_entry(target, step)
        if target.get("DocumentStatus") in ("A", "D", "Z"):
            client.save(REPORT_FORM, {
                "FID": target["Id"], "FDate": self._kd_date(self.end_time or self.start_time),
                "FDescription": self._kd_note_text(), "FEntity": [{
                    "FEntryID": entry["Id"], "FQuaQty": self.qty_good, "FFinishQty": self.qty_good,
                    "FFailQty": 0, "FReworkQty": 0, "FConfOptStatus": "B",
                    "FProcessStartTime": self._kd_datetime(self.start_time),
                    "FProcessEndTime": self._kd_datetime(self.end_time or self.start_time),
                    "FSubEntity": operators,
                }],
            }, res_record=self)
            target = client.get_response_data(client.view(
                REPORT_FORM, record_id=str(target["Id"]), res_record=self,
            ))
            entry = self._kingdee_report_entry(target, step)
        if (self.mo_id.product_uom_id.compare(entry.get("QuaQty", 0), self.qty_good)
                or entry.get("FailQty") or entry.get("ReworkQty")):
            raise UserError(_("The Kingdee reported quantity does not match the work report."))
        actual = sorted(((row.get("EmpinfoId") or {}).get("Number") or "",
                         row.get("F_QNBG_Combo") or "", round(row.get("F_QNBG_Qty1") or 0, 6))
                        for row in entry.get("OptRptDetail", []))
        expected = sorted((row["FEmpinfoId"]["FNumber"], row["F_QNBG_Combo"], round(row["F_QNBG_Qty1"], 6))
                          for row in operators)
        if actual != expected:
            raise UserError(_("The Kingdee operators do not match the work report."))
        result = self._kingdee_finish_manufacturing(client, mapping, target, self.qty_good)
        self.synced_to_erp = True
        return result

    def _kingdee_report_entry(self, target, step):
        entries = target.get("OptRptEntry", [])
        if (len(entries) != 1 or str(entries[0].get("OptPlanOptId")) != str(step["Id"])
                or target.get("CancelStatus") == "B"):
            raise UserError(_("The Kingdee report does not match the selected operation."))
        return entries[0]
