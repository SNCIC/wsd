# -*- coding: utf-8 -*-
"""Standard operations read from the account (ENG_Process).

The account owns its operations: they are referenced by every process route it
holds and by the production orders built on them, so this module only mirrors
them here and pushes back the names the users maintain.

**A name is the link, not the code.** Odoo numbers an operation template its own
way while the account numbers it ``PRC000015``: matching on the number would
duplicate every operation the MES already knows. A row is therefore adopted
through its exact name first (``_kingdee_adopt_domain``) and only an operation
the account has and Odoo does not is created, with the account number as its
code (``mes.operation.template.code``, unique per company).

The four fields read are the ones the account exposes on every operation: the
number, the name and the two statuses. Nothing else is needed to resolve a
route, and a mirror of 45 fields would be a second copy of the account.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES

OPERATION_FORM_ID = "ENG_Process"

# Fields read from the account (fields_master.csv, ENG_Process: 45 fields).
KINGDEE_OPERATION_FIELDS = ("FNumber", "FName", "FDocumentStatus", "FForbidStatus")


class MesOperationTemplate(models.Model):
    """A standard operation of the account, mirrored as an operation template."""

    _name = "mes.operation.template"
    _inherit = ["mes.operation.template", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = OPERATION_FORM_ID
    _kingdee_query_fields = KINGDEE_OPERATION_FIELDS
    # Nothing in Odoo mirrors the account number of an operation: the code is the
    # MES numbering, so the link is stored on ``kingdee_number`` and nothing else.
    _kingdee_number_field = None
    # An operation is read from the account and pushed back: its name is maintained
    # in the MES once the catalogue is loaded.
    _kingdee_inbound_only = False

    @api.model
    def _kingdee_adopt_domain(self, data, number):
        """Adopt the operation of the account that already carries this name.

        The account names an operation the way the shop floor does ("贴片",
        "波峰焊"); the MES names it the same way and numbers it differently. A
        name is therefore what ties an existing template to its account row, so
        importing the account list does not create a second operation per name.
        """
        name = (data.get("FName") or "").strip()
        return [("name", "=", name)] if name else []

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        self.ensure_one()
        return (self.kingdee_number or self.code or "").strip()

    def _kingdee_check_ready(self):
        self.ensure_one()
        if not (self.name or "").strip():
            raise UserError(_("The operation has no name."))

    def _kingdee_payload(self, client):
        """Save payload of an operation, with the account's own defaults."""
        self.ensure_one()
        now = fields.Datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        return {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": self._kingdee_number(),
            "FName": (self.name or "").strip(),
            "FEffectDate": now,
            "FExpireDate": "9999-12-31T00:00:00",
            "FDataAcOrder": "E",
            "FFeatureFlag": "A",
            "FDefectTypeId": {"FNumber": client.get_setting(
                "process_defect_type") or "QXLX000001_SYS"},
        }

    @api.model
    def _kingdee_push_operations(self, filter_string="", limit=0, dry_run=False,
                                 **kwargs):
        """Send the operations changed here, and the ones whose push failed."""
        domain = [
            "|",
            ("kingdee_sync_state", "in", list(KINGDEE_PENDING_STATES)),
            ("kingdee_number", "=", False),
        ]
        operations = self.search(domain, limit=limit or 50, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s operation(s) to send.") % len(operations))
        if not operations:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every operation is already in sync."))
        return operations.action_kingdee_save()

    # ------------------------------------------------------------------
    # Console entry point
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_operations(self, filter_string="", limit=0, dry_run=False,
                                   include_disabled=False, **kwargs):
        """Read the operations of the account and mirror them here.

        A row linked by its number is updated, a row whose name matches an
        operation here is adopted (the number is stored on it) and a row Odoo has
        no operation for is created with the account number as its code.
        """
        client = self.env[CLIENT_MODEL]
        summary = {"created": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": []}
        handled = 0
        for data in client.iter_bill_query(
                OPERATION_FORM_ID, ",".join(KINGDEE_OPERATION_FIELDS),
                filter_string=filter_string):
            number = (data.get("FNumber") or "").strip()
            if not number:
                continue
            if limit and handled >= limit:
                break
            handled += 1
            forbidden = self._kingdee_is_forbidden(data)
            if forbidden and not include_disabled:
                summary["skipped"] += 1
                continue
            try:
                record = self._kingdee_find_record(number, data=data)
            except UserError as error:
                summary["failed"] += 1
                summary["errors"].append("%s: %s" % (number, error))
                continue
            if dry_run:
                summary["updated" if record else "created"] += 1
                continue
            name = (data.get("FName") or "").strip() or number
            values = {
                "kingdee_number": number,
                "kingdee_name": name,
                "kingdee_forbidden": forbidden,
                "kingdee_sync_state": self._kingdee_sync_state(data),
                "kingdee_last_sync_at": fields.Datetime.now(),
                "kingdee_sync_message": _("Imported from Kingdee."),
            }
            if record:
                record.write(values)
                summary["updated"] += 1
            else:
                values.update({"code": number, "name": name})
                self.create(values)
                summary["created"] += 1
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Operations"))
