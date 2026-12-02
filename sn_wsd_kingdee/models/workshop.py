# -*- coding: utf-8 -*-
"""Kingdee department link of a manufacturing workshop.

A process route of the account names the department it is booked under
(``FProDepartmentId``, 生产车间) and the MES keeps its own workshops. The account
number is the only stable link between the two — the names differ ("生产部—SMT车间"
against "SMT车间") — so it is stored here and filled on the workshop form.

The route import reads this field and never writes a workshop of its own: an
imported route lands on the workshop a human mapped, so a typo in the mapping
skips the route instead of inventing a second workshop.
"""

from odoo import _, api, fields, models


class SnMrpWorkshop(models.Model):
    _inherit = "sn.mrp.workshop"

    kingdee_department_number = fields.Char(
        string="Kingdee Department",
        copy=False,
        index=True,
        help="Number (FNumber) of the department the account books this workshop "
             "under, e.g. ZN0304. A process route is imported only when the "
             "production department it names is mapped to a workshop.",
    )
    kingdee_workcenter_number = fields.Char(
        string="Kingdee Work Center",
        copy=False,
        index=True,
        help="Number (FNumber) of the work center the account plans this workshop "
             "under, e.g. WC000003. A route line needs one: the account refuses a "
             "line of a normal production route without it.",
    )

    # ------------------------------------------------------------------
    # Console entry point: fill the two numbers from the account
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_workshops(self, filter_string="", limit=0, dry_run=False,
                                  **kwargs):
        """Match the workshops with the departments and work centers of the account.

        The account is read only: a workshop keeps its name and its identity here,
        only the two numbers that tie it to the account are filled, and only when
        they are empty. The work center is the one whose department is the workshop
        department, which is how the account itself files them.
        """
        summary = {"created": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": [], "departments": 0, "workcenters": 0}
        for company in self.env["res.company"].search([("active", "=", True)]):
            model = self.with_company(company)
            client = model.env["sn.wsd.kingdee.client"]
            try:
                if not client.is_enabled():
                    continue
            except Exception as error:  # noqa: BLE001
                summary["errors"].append("%s: %s" % (company.name, error))
                continue
            try:
                with self.env.cr.savepoint():
                    self._kingdee_import_company_workshops(
                        company, client, filter_string, dry_run, summary)
            except Exception as error:  # noqa: BLE001
                summary["failed"] += 1
                summary["errors"].append("%s: %s" % (company.name, error))
        message = _(
            "Workshops: %(departments)s department(s) and %(workcenters)s work "
            "center(s) matched, %(updated)s number(s) written, %(failed)s "
            "company(ies) failed.") % summary
        if summary["errors"]:
            message += "\n" + "\n".join(summary["errors"][:10])
            return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
                _("Kingdee"), message, kind="warning", sticky=True)
        return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
            _("Kingdee"), message)

    @api.model
    def _kingdee_import_company_workshops(self, company, client, filter_string,
                                          dry_run, summary):
        workshops = self.with_company(company).search([("company_id", "=", company.id)])
        for row in client.iter_bill_query(
                "BD_Department", "FNumber,FName", filter_string=filter_string):
            number = (row.get("FNumber") or "").strip()
            name = (row.get("FName") or "").strip()
            if not number:
                continue
            summary["departments"] += 1
            workshop = workshops.filtered(lambda w: (w.name or "").strip() == name)[:1]
            if not workshop or workshop.kingdee_department_number:
                continue
            if not dry_run:
                workshop.write({"kingdee_department_number": number})
            summary["updated"] += 1
        for row in client.iter_bill_query(
                "ENG_WorkCenter", "FNumber,FDeptID.FNumber",
                filter_string=filter_string):
            workcenter = (row.get("FNumber") or "").strip()
            department = (row.get("FDeptID.FNumber") or "").strip()
            if not workcenter or not department:
                continue
            summary["workcenters"] += 1
            for workshop in workshops.filtered(
                    lambda w: w.kingdee_department_number == department):
                if workshop.kingdee_workcenter_number:
                    continue
                if not dry_run:
                    workshop.write({"kingdee_workcenter_number": workcenter})
                summary["updated"] += 1
