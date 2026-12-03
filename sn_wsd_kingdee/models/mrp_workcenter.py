# -*- coding: utf-8 -*-
"""Kingdee work center link of a manufacturing work center.

A process route of the account needs a work center on every operation line
(``FWorkCenterId``): the account refuses a line of a normal production route
without one. The MES core keeps the allowed work centers of a process node on
the node itself (``mes.route.node.workcenter_ids``), so the account number is
stored here and filled on the work center form, the way a route push finds it
without asking the account.

The account is read only: a work center keeps its name and its identity here,
only the number that ties it to the account is filled, and only when it is
empty.
"""

from odoo import _, api, fields, models


class MrpWorkcenter(models.Model):
    _inherit = "mrp.workcenter"

    kingdee_workcenter_number = fields.Char(
        string="Kingdee Work Center",
        copy=False,
        index=True,
        help="Number (FNumber) of the work center the account plans this work "
             "center under, e.g. WC000003. A route line pushed to the account "
             "needs one: it is reused from the account line when it exists, else "
             "taken from the first allowed work center of the node that carries "
             "it.",
    )

    # ------------------------------------------------------------------
    # Console entry point: fill the number from the account
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_workcenters(self, filter_string="", limit=0,
                                    dry_run=False, **kwargs):
        """Match the work centers with the work centers of the account.

        The account is read only: a work center keeps its name and its identity
        here, only the number that ties it to the account is filled, and only
        when it is empty. The match is on the exact name, which is how the two
        sides spell a work center the same way ("SMT 1号线").
        """
        summary = {"matched": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": [], "workcenters": 0}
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
                    self._kingdee_import_company_workcenters(
                        company, client, filter_string, dry_run, summary)
            except Exception as error:  # noqa: BLE001
                summary["failed"] += 1
                summary["errors"].append("%s: %s" % (company.name, error))
        message = _(
            "Work centers: %(workcenters)s read, %(matched)s matched, "
            "%(updated)s number(s) written, %(failed)s company(ies) failed."
        ) % summary
        if summary["errors"]:
            message += "\n" + "\n".join(summary["errors"][:10])
            return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
                _("Kingdee"), message, kind="warning", sticky=True)
        return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_notify(
            _("Kingdee"), message)

    @api.model
    def _kingdee_import_company_workcenters(self, company, client,
                                            filter_string, dry_run, summary):
        workcenters = self.with_company(company).search(
            [("company_id", "=", company.id)])
        for row in client.iter_bill_query(
                "ENG_WorkCenter", "FNumber,FName",
                filter_string=filter_string):
            number = (row.get("FNumber") or "").strip()
            name = (row.get("FName") or "").strip()
            if not number:
                continue
            summary["workcenters"] += 1
            workcenter = workcenters.filtered(
                lambda item: (item.name or "").strip() == name)[:1]
            if not workcenter or workcenter.kingdee_workcenter_number:
                summary["skipped"] += 1
                continue
            summary["matched"] += 1
            if not dry_run:
                workcenter.write({"kingdee_workcenter_number": number})
            summary["updated"] += 1
