# -*- coding: utf-8 -*-
"""Kingdee work center link of a manufacturing work center.

A process route of the account needs a work center on every operation line
(``FWorkCenterId``): the account refuses a line of a normal production route
without one. Route pushes take that work center from the account's own planning
or from the Kingdee work center number of the operation template; the number
stored here ties the account's work center to this one, so an imported route
line can link it as its internal mirror.

The account is read only: a work center keeps its name and its identity here,
only the number that ties it to the account is filled, and only when it is
empty.
"""

from odoo import _, api, fields, models

from .kingdee_sync_mixin import KINGDEE_FORBIDDEN_STATUS

# Suffixes the MES adds to a reporting point the account names after the workshop
# ("注塑报工-工作中心" here, "注塑" there). Dropped before the two names are
# compared; the list is ordered longest first.
WORKCENTER_SUFFIXES = ("-工作中心", "_工作中心", "工作中心")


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
        # The account names a work center after the workshop ("注塑车间") while the
        # MES names a reporting point ("注塑报工-工作中心"): the names are compared
        # without the suffix and the spaces, and only a name the account spells
        # once is bound. A disabled work center never wins.
        candidates = {}
        for row in client.iter_bill_query(
                "ENG_WorkCenter", "FNumber,FName,FForbidStatus",
                filter_string=filter_string):
            number = (row.get("FNumber") or "").strip()
            name = (row.get("FName") or "").strip()
            if not number:
                continue
            summary["workcenters"] += 1
            if (row.get("FForbidStatus") or "").strip() == KINGDEE_FORBIDDEN_STATUS:
                summary["skipped"] += 1
                continue
            candidates.setdefault(self._kingdee_workcenter_key(name), []).append(
                number)
        for workcenter in workcenters:
            if (workcenter.kingdee_workcenter_number or "").strip():
                summary["skipped"] += 1
                continue
            numbers = candidates.get(self._kingdee_workcenter_key(workcenter.name)) or []
            if len(numbers) != 1:
                summary["skipped"] += 1
                continue
            summary["matched"] += 1
            if not dry_run:
                workcenter.write({"kingdee_workcenter_number": numbers[0]})
            summary["updated"] += 1

    @api.model
    def _kingdee_workcenter_key(self, name):
        """Comparable form of a work center name (see the import above)."""
        key = (name or "").strip().replace(" ", "").replace("\u3000", "")
        for suffix in WORKCENTER_SUFFIXES:
            if key.endswith(suffix):
                key = key[: -len(suffix)]
                break
        return key.casefold()
