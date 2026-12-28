# -*- coding: utf-8 -*-
"""Ledger of the files attached to a Kingdee document.

Uploading a bill attachment is not idempotent: the account creates another copy
under the same name on every call. The ledger keeps the checksum last uploaded
and the ids returned by the account, so a retry of a document push, a later
attachment upload or the scheduled retry skips a file the account already holds.

The Kingdee attachment panel is bound to the bill by its internal id, not by its
number alone: the ledger therefore belongs to the document (``res_model`` /
``res_id``) and to the Kingdee object (``form_id``).
"""

import logging
from datetime import timedelta

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

# Back-off of a failed attachment upload, in minutes, indexed on the attempt.
ATTACHMENT_RETRY_DELAYS = (10, 30, 120, 360, 1440)


class SnWsdKingdeeAttachment(models.Model):
    """One attachment of an Odoo document mirrored on its Kingdee copy."""

    _name = "sn.wsd.kingdee.attachment"
    _description = "Kingdee Document Attachment"
    _rec_name = "attachment_id"
    _order = "id desc"

    attachment_id = fields.Many2one(
        "ir.attachment", string="Attachment", required=True,
        ondelete="cascade", index=True,
    )
    res_model = fields.Char(string="Related Model", required=True, index=True)
    res_id = fields.Integer(string="Related Record ID", required=True, index=True)
    form_id = fields.Char(string="Kingdee Object", required=True)
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, index=True,
        default=lambda self: self.env.company,
    )
    checksum = fields.Char(string="Checksum", size=40, readonly=True)
    file_size = fields.Integer(string="File Size", readonly=True)
    kingdee_file_id = fields.Char(string="Kingdee File ID", readonly=True)
    kingdee_attachment_id = fields.Char(string="Kingdee Attachment ID", readonly=True)
    state = fields.Selection(
        selection=[
            ("pending", "Pending"),
            ("synced", "Synced"),
            ("error", "Error"),
        ],
        string="Status", required=True, default="pending", index=True,
    )
    error_message = fields.Text(string="Error", readonly=True)
    attempts = fields.Integer(string="Attempts", default=0, readonly=True)
    next_retry_at = fields.Datetime(string="Next Retry", readonly=True)
    synced_at = fields.Datetime(string="Synced At", readonly=True)

    _sn_wsd_kingdee_attachment_uniq = models.Constraint(
        "UNIQUE(res_model, res_id, attachment_id, form_id)",
        "This attachment is already tracked for the document in Kingdee.",
    )

    @api.model
    def _cron_push_pending_attachments(self, limit=200):
        """Retry the attachments of pushed documents that have not been sent yet."""
        if not self.env["sn.wsd.kingdee.account"].sudo()._any_sync_enabled():
            return True
        now = fields.Datetime.now()
        rows = self.search([
            ("state", "in", ("pending", "error")),
            "|", ("next_retry_at", "=", False), ("next_retry_at", "<=", now),
        ], order="id asc", limit=limit)
        seen = set()
        for row in rows:
            key = (row.res_model, row.res_id)
            if key in seen:
                continue
            seen.add(key)
            model = self.env.get(row.res_model)
            if model is None or not hasattr(model, "_kingdee_sync_attachments"):
                continue
            record = model.browse(row.res_id).exists()
            if not record:
                continue
            if self.env["sn.wsd.kingdee.account"].sudo()._sync_disabled_for_company(
                    row.company_id) or record._kingdee_sync_disabled():
                continue
            try:
                record._kingdee_sync_attachments(retry_only=True)
            except Exception:  # noqa: BLE001 - one document must not stop the others
                _logger.exception(
                    "Kingdee attachment retry failed for %s %s",
                    row.res_model, row.res_id)
        return True
