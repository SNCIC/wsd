# -*- coding: utf-8 -*-
"""Shared skeleton of the Odoo records synchronized with Kingdee.

A concrete model only declares **what** is sent (the Kingdee business object and
the field mapping); the state fields, the actions, the per record error
isolation, the notifications and the sync log binding come from here.

Hooks to implement on the concrete model:

``_kingdee_form_id``
    Kingdee business object identifier, e.g. ``"BD_MATERIAL"``.
``_kingdee_number()``
    Number (``FNumber``) identifying the record in Kingdee.
``_kingdee_payload(client)``
    ``Save`` payload: the field mapping, nested per Kingdee entity.
``_kingdee_apply_readback(data)``
    Optional; stores extra values returned by a read-back.

See ``docs/kingdee-接入SOP.md`` for the procedure that produces those two
methods.
"""

import logging
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import KingdeeAuthenticationError

_logger = logging.getLogger(__name__)

CLIENT_MODEL = "sn.wsd.kingdee.client"

# Back-off of a failed automatic push, in minutes, indexed on the attempt number.
# The last step waits a day: a record the account keeps refusing waits for a human
# instead of being sent again every ten minutes.
AUTO_RETRY_DELAYS = (10, 30, 120, 360, 1440)
# Kingdee refuses a document dated in a closed period ("...成本关账日期2026-12-31...").
# Retrying before the period reopens only repeats the error, so the retry waits for
# the first day after the closing date (Kingdee server time, China).
CLOSED_PERIOD_PATTERN = re.compile(r"关账日期\s*(\d{4})-(\d{1,2})-(\d{1,2})")
KINGDEE_TIMEZONE = ZoneInfo("Asia/Shanghai")
SYNC_LOG_MODEL = "sn.wsd.kingdee.sync.log"

# FDocumentStatus of a Kingdee record -> synchronization state. The five values of
# the account are Z (draft), A (created), B (under review), C (audited) and D
# (re-audited); anything but B and C is a record that simply exists in Kingdee.
KINGDEE_DOCUMENT_STATE = {
    "B": "submitted",
    "C": "audited",
}

# FForbidStatus of a record: A (enabled) or B (disabled).
KINGDEE_FORBIDDEN_STATUS = "B"

# States of a record that still has to be sent to Kingdee: one that was never saved
# there, one whose last attempt failed, and a pushed document that was modified in
# Odoo and has to be sent again.
KINGDEE_PENDING_STATES = ("not_synced", "error", "modified")

# States of a record that exists in Kingdee and may be referenced by another
# document pushed there (a price adjustment referencing a price list, for one).
KINGDEE_SYNCED_STATES = ("saved", "submitted", "audited")

# Synchronization states, shared by every synchronized model: ``kingdee_sync_state``
# and the state field a model declares per Kingdee object when it carries several.
# ``modified`` is a pushed document whose Odoo values changed after the push: the
# account holds an older copy and the update has to be sent. ``cancelled`` is a
# document whose Odoo side was cancelled and whose account copy was voided, deleted
# or closed: it is settled, never pushed again.
KINGDEE_SYNC_STATES = [
    ("not_synced", "Not Synchronized"),
    ("saved", "Saved"),
    ("submitted", "Submitted"),
    ("audited", "Audited"),
    ("modified", "Modified in Odoo"),
    ("cancelled", "Cancelled"),
    ("error", "Error"),
]


class SnWsdKingdeeSyncMixin(models.AbstractModel):
    """Kingdee synchronization skeleton (state, actions, log, notifications)."""

    _name = "sn.wsd.kingdee.sync.mixin"
    _description = "Kingdee Synchronized Record"

    # Kingdee business object identifier; the concrete model sets it.
    _kingdee_form_id = None

    # Inbound declaration. A model that can also be read from Kingdee sets these
    # two; the skeleton of ``_kingdee_import_records()`` needs nothing else.
    # FieldKeys of the query, in the BillQuery notation (``FCategoryID.FNumber``).
    _kingdee_query_fields = ()
    # Kingdee key -> Odoo field, for the values such a row carries.
    _kingdee_value_map = {}
    # Odoo field that identifies a record beside ``kingdee_number``: the internal
    # reference for a product, the reference for a partner. ``None`` when the Kingdee
    # number is mirrored on no Odoo field at all (a currency is identified by its ISO
    # code, a department by its name), in which case ``kingdee_number`` is the only
    # link and nothing else is filled on creation.
    _kingdee_number_field = "default_code"

    # Kingdee object -> the Odoo fields storing **its** synchronization state, for a
    # model that talks to several Kingdee objects. A partner is both a customer and a
    # supplier: the account numbers them independently, so each role keeps its own
    # number, name and status apart (see ``res_partner.py``). Any key left out falls
    # back to ``KINGDEE_DEFAULT_FIELDS``.
    _kingdee_form_fields = {}

    # Whether the object is only read from Kingdee. Such a model keeps the number,
    # the state and the log so the console can show what was imported, but nothing
    # is ever written back: the push, the lifecycle actions (submit, audit, forbid)
    # and the deletion in the account are refused. A process route and a standard
    # operation are maintained in the account and mirrored here, never the reverse.
    _kingdee_inbound_only = False

    KINGDEE_DEFAULT_FIELDS = {
        "number": "kingdee_number",
        "name": "kingdee_name",
        "master_id": "kingdee_master_id",
        "state": "kingdee_sync_state",
        "last_sync": "kingdee_last_sync_at",
        "message": "kingdee_sync_message",
    }

    kingdee_number = fields.Char(
        string="Kingdee Number",
        copy=False,
        index=True,
        help="Number (FNumber) of this record in Kingdee. While it is empty the model "
             "derives one from the Odoo data: the internal reference for a product, "
             "the reference for a partner.",
    )
    kingdee_name = fields.Char(
        string="Kingdee Name",
        copy=False,
        readonly=True,
        help="Name (FName) as returned by Kingdee.",
    )
    kingdee_master_id = fields.Char(string="Kingdee Master ID", copy=False, readonly=True)
    kingdee_sync_state = fields.Selection(
        selection=KINGDEE_SYNC_STATES,
        string="Kingdee Status",
        default="not_synced",
        copy=False,
        readonly=True,
    )
    kingdee_last_sync_at = fields.Datetime(
        string="Kingdee Last Sync", copy=False, readonly=True,
    )
    kingdee_sync_message = fields.Text(
        string="Kingdee Message", copy=False, readonly=True,
    )
    kingdee_forbidden = fields.Boolean(
        string="Disabled in Kingdee",
        copy=False,
        readonly=True,
        help="Whether the account holds the record as disabled (FForbidStatus). "
             "The disable state is independent of the document status: a bill stays "
             "audited when it is disabled.",
    )
    kingdee_auto_push_attempts = fields.Integer(
        string="Automatic Push Attempts", default=0, copy=False, readonly=True,
        help="Failed automatic pushes since the last success. The delay before the "
             "scheduled retry grows with it.",
    )
    kingdee_auto_push_retry_at = fields.Datetime(
        string="Automatic Push Retry", copy=False, readonly=True,
        help="A failed automatic push is retried by the scheduled action from this "
             "time. Empty means the record waits for its next change or for a human.",
    )
    kingdee_log_ids = fields.One2many(
        SYNC_LOG_MODEL,
        "res_id",
        string="Kingdee Logs",
        domain=lambda self: [("res_model", "=", self._name)],
        readonly=True,
    )

    _kingdee_number_unique = models.Constraint(
        "UNIQUE(kingdee_number)",
        "The Kingdee number must be unique.",
    )

    # ------------------------------------------------------------------
    # Which Kingdee object a call applies to
    # ------------------------------------------------------------------
    def _kingdee_state_label(self, state):
        """Label of a Kingdee status in the language of the environment, for
        the chatter: the stored key (``audited``) is not meant to be read."""
        selection = dict(self._fields["kingdee_sync_state"]._description_selection(self.env)) \
            if "kingdee_sync_state" in self._fields else {}
        return selection.get(state, state or "")

    def _kd_currency_number(self, currency=None):
        """Kingdee number (``BD_Currency.FNumber``) of a currency of this record.

        A currency imported from the account keeps its number (``PRE001`` for the
        company currency of this account). The company currency without one falls
        back to the default currency of the account; a foreign currency without a
        Kingdee number yields an empty string so the caller reports it instead of
        silently pricing the document in the default currency.
        """
        company = getattr(self, "company_id", False) or self.env.company
        currency = currency or company.currency_id or self.env.company.currency_id
        number = (getattr(currency, "kingdee_number", False) or "").strip() if currency else ""
        if number:
            return number
        if currency and currency != company.currency_id:
            return ""
        account = self.env["sn.wsd.kingdee.account"].sudo()._for_company(company)
        return (account.default_currency_number if account else "") or "PRE001"

    @classmethod
    def _kingdee_form(cls, form_id=None):
        """Kingdee object a call applies to: the given one, else the model's own.

        A model bound to a single object never passes ``form_id``; a model bound to
        several (``res.partner``) passes it on every entry point, which is what keeps
        the customer run and the supplier run apart.
        """
        return form_id or cls._kingdee_form_id

    def _kingdee_active_form(self):
        """Object a push of this record targets.

        A model bound to several objects runs one object at a time: the console
        entry that started the run names it in the context, and every write of the
        result goes to the fields of that object (a partner keeps its customer link
        and its vendor link apart).
        """
        return self.env.context.get("kingdee_form_id") or self._kingdee_form_id

    @classmethod
    def _kingdee_query_fields_for(cls, form_id=None):
        """FieldKeys read from ``form_id`` (overridden per object)."""
        return cls._kingdee_query_fields

    @classmethod
    def _kingdee_value_map_for(cls, form_id=None):
        """Kingdee key -> Odoo field for ``form_id`` (overridden per object)."""
        return cls._kingdee_value_map

    @classmethod
    def _kingdee_field(cls, key, form_id=None):
        """Odoo field storing ``key`` of ``form_id``.

        ``key`` is one of ``KINGDEE_DEFAULT_FIELDS``: the field a number, a name or a
        status is written to. A model bound to several Kingdee objects declares its
        own set per object in ``_kingdee_form_fields``; anything else gets the
        ``kingdee_*`` fields every synchronized record already carries.

        The object is read from the attribute and not through ``_kingdee_form()``:
        a document resolves its object from the mapping row of the *record*, so it
        overrides that hook as an instance method, and asking a class for it raises.
        A document then falls back to the ``kingdee_*`` fields, which are exactly
        the ones it carries.
        """
        form = form_id or cls._kingdee_form_id
        return (cls._kingdee_form_fields.get(form) or {}).get(
            key, cls.KINGDEE_DEFAULT_FIELDS[key])

    @api.model
    def _kingdee_target_domain(self, form_id=None):
        """Odoo records a console row of ``form_id`` applies to.

        Empty means the whole model (a material, a currency). A model carrying
        several Kingdee objects narrows it here, so the counts of each console row
        describe that row and not the model.
        """
        return []

    def _kingdee_record_number(self, data, number):
        """Identity of the Odoo record a Kingdee row describes.

        Default: the Kingdee number itself, which is what ``kingdee_number`` stores and
        what makes a run idempotent. A model whose Kingdee object is not identified by
        its number alone overrides this: a batch number repeats across materials, so
        the identity of a lot is the material **and** the batch.
        """
        return number

    def _kingdee_adopt_domain(self, data, number):
        """Domain of an existing Odoo record a Kingdee row describes.

        Default: the Odoo field that mirrors the Kingdee number (``default_code`` for
        a product, ``ref`` for a partner). A model whose Kingdee number is mirrored
        nowhere matches on the value that identifies the record instead — a currency
        is known by its ISO code, not by its Kingdee number.
        """
        if not self._kingdee_number_field:
            return []
        return [(self._kingdee_number_field, "=", number)]

    @api.model
    def _kingdee_linked(self, model_name, number, field="kingdee_number", company=None):
        """Odoo record of ``model_name`` synchronized with ``number``, if any.

        Resolves a reference of the account (``FPostDept`` -> a department, ``FPost``
        -> a position) through the Kingdee number of the object it points at. An empty
        recordset means that object is not synchronized yet: the caller then leaves the
        link empty rather than guessing one.

        The link stays inside the company of the caller when the target model has one:
        two data centers number their departments independently, so a number of the
        other company would otherwise link an employee to the wrong department. A
        shared record (a payment term without company) stays reachable: linking it
        writes nothing on it.
        """
        number = (number or "").strip()
        if not number:
            return self.env[model_name].browse()
        model = self.env[model_name]
        domain = [(field, "=", number)]
        if "company_id" in model._fields:
            domain = ["|", ("company_id", "=", (company or self.env.company).id),
                      ("company_id", "=", False)] + domain
        return model.search(domain, limit=1)

    # ------------------------------------------------------------------
    # Hooks
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Return the number (``FNumber``) identifying this record in Kingdee.

        ``kingdee_number`` wins; the concrete model decides what to derive from
        the Odoo data when it is empty.
        """
        self.ensure_one()
        return (self.kingdee_number or "").strip()

    def _kingdee_status_number_field(self):
        """Kingdee field holding the number in a status query.

        Master data answers to ``FNumber``; a document answers to ``FBillNo`` and
        carries no ``FNumber`` at all (the account refuses the query otherwise).
        """
        return "FNumber"

    def _kingdee_payload(self, client):
        """Return the ``Save`` payload (field mapping, nested per entity)."""
        raise NotImplementedError("_kingdee_payload() must be implemented")

    def _kingdee_check_ready(self):
        """Refuse early when a value the account requires is not configured.

        Optional hook: raise a ``UserError`` with an actionable message instead of
        letting Kingdee answer with its own. An account may require fields the
        metadata does not mark as mandatory, so this is where that knowledge goes.
        """
        return None

    def _kingdee_import_extra_values(self, data, form_id=None):
        """Extra Odoo values a read row carries, on top of ``_kingdee_value_map``.

        Optional hook. ``self`` is the record being written, or an empty recordset
        when the record is new to Odoo, so a hook can tell the two apart. ``form_id``
        is the Kingdee object being read, which a model bound to several of them
        needs to tell its roles apart.
        """
        return {}

    def _kingdee_import_done(self, data, form_id=None):
        """Hook run on the record once an import has written it.

        Optional hook for the values a read row carries on **other** records: a
        customer carries its bank account as a ``res.partner.bank`` of its own, so
        the account cannot travel in the values written on the contact. ``self`` is
        the record that was just created or updated, so a hook can search beside it.

        Called by ``_kingdee_import_row()`` (create and update) and by
        ``_kingdee_apply_readback()``, never by a preview run.
        """
        return None

    def _kingdee_sync_state(self, data):
        """Synchronization state matching the FDocumentStatus of a read record."""
        return KINGDEE_DOCUMENT_STATE.get(data.get("FDocumentStatus"), "saved")

    def _kingdee_is_forbidden(self, data):
        """Whether the record is disabled (FForbidStatus) in Kingdee."""
        return data.get("FForbidStatus") == KINGDEE_FORBIDDEN_STATUS

    def _kingdee_can_store(self, field_name, value):
        """Whether the account value can be stored on the Odoo field.

        Odoo raises on a value a Selection does not list and Kingdee is free to add
        a code, so an unknown one is reported and skipped instead of failing the
        whole record.
        """
        field = self._fields[field_name]
        if field.type != "selection":
            return True
        if value in dict(field.get_description(self.env)["selection"]):
            return True
        _logger.warning(
            "Kingdee sent %s=%r for %s, which is not one of its options: not stored.",
            field_name, value, self._name,
        )
        return False

    # ------------------------------------------------------------------
    # Inbound: reading the answer of Kingdee
    # ------------------------------------------------------------------
    @staticmethod
    def _kingdee_text(value):
        """Text of one value of a Kingdee answer.

        A ``View`` answer returns a translated field as a locale list
        (``[{"Key": 2052, "Value": "..."}]``) and a reference as a mapping, a query
        answer returns plain strings; the three shapes are normalised here so the
        callers only ever deal with text.
        """
        if value is None or value is False:
            return ""
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and item.get("Value") not in (None, ""):
                    return str(item["Value"]).strip()
            return ""
        if isinstance(value, dict):
            for key in ("Value", "FNumber", "Number"):
                if value.get(key) not in (None, ""):
                    return str(value[key]).strip()
            return ""
        return str(value).strip()

    @classmethod
    def _kingdee_mappings(cls, data):
        """Yield every mapping of a nested Kingdee answer, outermost first.

        ``View`` holds the values nested per entity (``SubHeadEntity``, ...), so a
        field has to be searched at any depth. Walking breadth first means the root
        wins, which is where the header fields are.
        """
        queue = [data] if isinstance(data, dict) else []
        while queue:
            node = queue.pop(0)
            yield node
            for value in node.values():
                if isinstance(value, dict):
                    queue.append(value)
                elif isinstance(value, list):
                    queue.extend(item for item in value if isinstance(item, dict))

    @classmethod
    def _kingdee_nested_value(cls, data, key):
        """Value of ``key`` in a ``View`` answer (values nested per entity).

        ``key`` uses the query notation: the first segment names the field, an
        optional second one the property to read on it (``FCategoryID.FNumber``).
        """
        field, _, prop = key.partition(".")
        for mapping in cls._kingdee_mappings(data):
            if field not in mapping:
                continue
            value = mapping[field]
            if not prop:
                return value
            if isinstance(value, dict):
                return value.get(prop)
        return None

    @classmethod
    def _kingdee_row_value(cls, row, key):
        """Value of ``key`` in a query row.

        ``BillQuery`` keys a row with the ``FieldKeys`` exactly as they were sent
        (``FCategoryID.FNumber``), and ``query_rows()`` gives the positional rows of
        ``ExecuteBillQuery`` the same shape. Nothing is ever guessed from the bare
        field name: an unexpected answer shape yields an empty value rather than the
        value of another field (``FNumber`` is also the last segment of the
        reference keys, so a bare name would be ambiguous).
        """
        return row.get(key)

    @classmethod
    def _kingdee_data_from_row(cls, row, form_id=None):
        """Normalise a query row to the ``_kingdee_query_fields_for()`` key shape."""
        return {
            key: cls._kingdee_text(cls._kingdee_row_value(row, key))
            for key in cls._kingdee_query_fields_for(form_id)
        }

    @classmethod
    def _kingdee_data_from_view(cls, data, form_id=None):
        """Normalise a ``View`` answer to the same key shape."""
        return {
            key: cls._kingdee_text(cls._kingdee_nested_value(data, key))
            for key in cls._kingdee_query_fields_for(form_id)
        }

    @api.model
    def _kingdee_base_values(self, data, form_id=None):
        """Odoo values of the mapped fields a read row carries.

        The mapped fields are the ones the payload derives its values from, so a
        record imported here can be pushed back unchanged.
        """
        values = {}
        for key, field_name in self._kingdee_value_map_for(form_id).items():
            if field_name not in self._fields:
                # A field another module owns is written only when it is there, so
                # this integration also works on a bare database.
                continue
            value = data.get(key)
            if value and self._kingdee_can_store(field_name, value):
                values[field_name] = value
        return values

    def _kingdee_apply_readback(self, data, form_id=None):
        """Store what a ``View`` of this record answered.

        Called by ``action_kingdee_pull()``, which already stored the number, the
        name and the master id: this adds the field values and the real status, so
        "Refresh from Kingdee" refreshes the record itself and not only its
        synchronization state.
        """
        self.ensure_one()
        form_id = form_id or self._kingdee_active_form()
        flat = self._kingdee_data_from_view(data, form_id=form_id)
        values = self._kingdee_base_values(flat, form_id=form_id)
        values.update(self._kingdee_import_extra_values(flat, form_id=form_id))
        values[self._kingdee_field("state", form_id)] = self._kingdee_sync_state(flat)
        self.write(values)
        self._kingdee_import_done(flat, form_id=form_id)

    # ------------------------------------------------------------------
    # Inbound: import (Kingdee to Odoo)
    # ------------------------------------------------------------------
    # Whether the records of this model may be shared by every company. A contact is
    # often shared (one customer called by two companies), a material never is: the
    # catalogue of a company is its own, and its Kingdee number is unique per company.
    _kingdee_share_company_records = False

    @api.model
    def _kingdee_company_domain(self):
        """Company condition of a record search, on a company specific model.

        The catalogue of a company is its own: two companies may hold the same Kingdee
        number (a material is unique per company), so a search that ignores the company
        adopts the record of the other one and writes the values of the account into it.
        A model without ``company_id`` (a unit of measure, a currency) is shared and
        keeps a global search. A shared record of a company specific model is only
        reachable on the models that opt in with ``_kingdee_share_company_records``:
        writing one account's values into a record every company reads is exactly the
        cross-company corruption this domain exists to prevent.
        """
        if "company_id" not in self._fields:
            return []
        domain = [("company_id", "=", self.env.company.id)]
        if self._kingdee_share_company_records:
            domain = ["|"] + domain + [("company_id", "=", False)]
        return domain

    @api.model
    def _kingdee_find_record(self, number, form_id=None, data=None):
        """Record already linked to ``number`` in the object ``form_id``.

        The link is the number field of that object (``kingdee_number`` for a model
        bound to a single object). A record that only carries the number on its own
        identifying value is adopted, which is how an existing catalogue gets linked.
        A record whose identifying value collides with a number already used by
        another one is a conflict: importing it would create a second record, so it
        is refused instead.

        The search stays inside the current company when the model has one: the same
        Kingdee number of two companies is two records, not one record to overwrite.
        """
        # Archived records are searched too: Odoo ships most of its currencies
        # archived, and a record that already carries the number must be found rather
        # than duplicated by a create.
        searchable = self.with_context(active_test=False)
        number_field = self._kingdee_field("number", form_id)
        record = searchable.search(
            self._kingdee_company_domain() + [(number_field, "=", number)], limit=1)
        if record:
            return record
        domain = self._kingdee_adopt_domain(data or {}, number)
        if not domain:
            # The number is mirrored nowhere: there is nothing to adopt.
            return self.browse()
        record = searchable.search(self._kingdee_company_domain() + domain, limit=1)
        if not record or not record[number_field]:
            return record
        raise UserError(_(
            "The reference %(number)s is used by '%(record)s', which is already linked "
            "to the Kingdee number %(linked)s: importing %(number)s would create a "
            "second record."
        ) % {
            "number": number,
            "record": record.name,
            "linked": record[number_field],
        })

    @api.model
    def _kingdee_import_row(self, row, update_existing=True, create_missing=True,
                            include_disabled=False, dry_run=False, form_id=None):
        """Create or update one record from a Kingdee row of ``form_id``.

        Returns ``"created"``, ``"updated"`` or ``"skipped"`` (a record the caller
        asked not to touch). With ``dry_run`` the decision is returned and nothing is
        written, which is what a preview reports. The name of an existing record is
        left alone: it is pushed to Kingdee by the payload, so Odoo owns it, and the
        Kingdee name is kept beside the number.
        """
        number_field = self._kingdee_field("number", form_id)
        name_field = self._kingdee_field("name", form_id)
        state_field = self._kingdee_field("state", form_id)
        data = self._kingdee_data_from_row(row, form_id=form_id)
        number = data.get("FNumber")
        if not number:
            raise UserError(_("Kingdee returned a record without a number."))
        # The identity the record is matched and stored by: the number, unless the
        # object is identified by more than it (see ``_kingdee_record_number()``).
        number = self._kingdee_record_number(data, number)
        forbidden = self._kingdee_is_forbidden(data)
        if forbidden and not include_disabled:
            return "skipped"
        record = self._kingdee_find_record(number, form_id=form_id, data=data)
        if record and not update_existing:
            return "skipped"
        if not record and not create_missing:
            return "skipped"
        if dry_run:
            # Nothing has been written before this point, so the decision alone is
            # the whole answer and no record has to be touched.
            return "updated" if record else "created"
        values = record._kingdee_base_values(data, form_id=form_id)
        values.update(record._kingdee_import_extra_values(data, form_id=form_id))
        values[state_field] = self._kingdee_sync_state(data)
        values[self._kingdee_field("last_sync", form_id)] = fields.Datetime.now()
        values[self._kingdee_field("message", form_id)] = (
            _("Imported from Kingdee, where the record is disabled.")
            if forbidden else _("Imported from Kingdee.")
        )
        name = data.get("FName")
        if name:
            values[name_field] = name
        if record:
            if not record[number_field]:
                # The record was adopted through its reference: record the link now,
                # otherwise nothing would ever tie the two together.
                values[number_field] = number
            record.write(values)
            record._kingdee_import_done(data, form_id=form_id)
            return "updated"
        values[number_field] = number
        values[name_field] = name or number
        if self._kingdee_number_field:
            values[self._kingdee_number_field] = number
        # A hook that owns the Odoo name of a new record (a currency is named by its
        # ISO code, not by the Kingdee number) has its value kept.
        values.setdefault("name", name or number)
        record = self.create(values)
        record._kingdee_import_done(data, form_id=form_id)
        return "created"

    @api.model
    def _kingdee_import_records(self, filter_string="", limit=0, update_existing=True,
                                create_missing=True, include_disabled=False,
                                dry_run=False, form_id=None, commit_every=0):
        """Read the Kingdee records of ``form_id`` and sync the matching Odoo ones.

        Every record runs inside its own savepoint: a row Kingdee or Odoo refuses is
        reported and does not stop the run, the same isolation ``_kingdee_run()``
        gives to the outbound actions.

        :param str filter_string: Kingdee ``FilterString``, e.g. ``FDocumentStatus = 'C'``.
        :param int limit: highest number of records read (0 reads them all).
        :param bool dry_run: report what the run would do without writing anything.
            A preview classifies as if both write switches were on, so its counts
            describe a full import.
        :param str form_id: Kingdee object to read, when the model is bound to several.
        :param int commit_every: commit every N rows (0 keeps one transaction). For a
            catalogue wide run started from the shell, so the products are not held by
            one transaction for minutes.
        :return dict: counters ``read`` / ``created`` / ``updated`` / ``skipped`` /
            ``failed``, and the first failures under ``errors``.
        """
        client = self.env[CLIENT_MODEL]
        rows = client.iter_bill_query(
            self._kingdee_form(form_id),
            ",".join(self._kingdee_query_fields_for(form_id)),
            filter_string=(filter_string or "").strip(),
            order_string="FNumber",
        )
        return self._kingdee_import_row_list(
            rows,
            limit=limit,
            update_existing=update_existing,
            create_missing=create_missing,
            include_disabled=include_disabled,
            dry_run=dry_run,
            form_id=form_id,
            commit_every=commit_every,
        )

    @api.model
    def _kingdee_import_row_list(self, rows, limit=0, update_existing=True,
                                 create_missing=True, include_disabled=False,
                                 dry_run=False, form_id=None, commit_every=0):
        """Sync one Odoo record per row of ``rows``, with the counters of a run.

        Split from :meth:`_kingdee_import_records` so a model can read the rows once
        and walk them twice: a unit of measure, for instance, converts to another one
        that may only appear later in the answer (see ``models/uom_uom.py``).
        """
        if dry_run:
            update_existing = create_missing = True
        # Same reason as in ``_kingdee_run``: what the import writes comes from the
        # account and must not be sent back to it by the automatic push.
        self = self.with_context(sn_kingdee_syncing=True)
        summary = {"read": 0, "created": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": []}
        for row in rows:
            if limit and summary["read"] >= limit:
                break
            summary["read"] += 1
            number = self._kingdee_text(self._kingdee_row_value(row, "FNumber"))
            try:
                with self.env.cr.savepoint():
                    outcome = self._kingdee_import_row(
                        row,
                        update_existing=update_existing,
                        create_missing=create_missing,
                        include_disabled=include_disabled,
                        dry_run=dry_run,
                        form_id=form_id,
                    )
            except Exception as err:  # noqa: BLE001 - reported, the run must go on
                summary["failed"] += 1
                _logger.warning(
                    "Kingdee import failed for %s %s: %s", self._name, number or "?", err,
                )
                if len(summary["errors"]) < 5:
                    summary["errors"].append(_("%(number)s: %(message)s") % {
                        "number": number or "?", "message": err,
                    })
                continue
            summary[outcome] += 1
            if commit_every and not dry_run and summary["read"] % int(commit_every) == 0:
                # A catalogue wide run started from the shell: committing keeps the
                # transaction (and the locks on the products) short. The caller asked
                # for it explicitly, so its own transaction is committed as well.
                self.env.cr.commit()
                _logger.info(
                    "Kingdee import of %s: committed after %s rows",
                    self._name, summary["read"],
                )
        return summary

    @api.model
    def _kingdee_import_notification(self, summary, dry_run=False, entity=None):
        """Notification reporting the outcome of an import or of a preview run.

        ``entity`` names what was read when the Odoo model name is not enough: the
        two rows of ``res.partner`` would both report "Contact" otherwise.
        """
        # ``_description`` is the English class attribute: the translated model name
        # is the one on ir.model.
        model = self.env["ir.model"]._get(self._name)
        counts = {
            "entity": entity or (model.name if model else self._description),
            "created": summary["created"],
            "updated": summary["updated"],
            "skipped": summary["skipped"],
        }
        if dry_run:
            done = _("Preview %(entity)s: %(created)s to create, %(updated)s to update, "
                     "%(skipped)s skipped.")
            failed = _("Preview %(entity)s: %(created)s to create, %(updated)s to update, "
                       "%(skipped)s skipped, %(failed)s failed.\n%(details)s")
        else:
            done = _("Import %(entity)s from Kingdee: %(created)s created, %(updated)s "
                     "updated, %(skipped)s skipped.")
            failed = _("Import %(entity)s from Kingdee: %(created)s created, %(updated)s "
                       "updated, %(skipped)s skipped, %(failed)s failed.\n%(details)s")
        if not summary["failed"]:
            return self._kingdee_notify(_("Kingdee"), done % counts)
        details = "\n".join(summary["errors"])
        return self._kingdee_notify(
            _("Kingdee"),
            failed % dict(counts, failed=summary["failed"], details=details),
            kind="danger",
            sticky=True,
        )

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _kingdee_mark_done(self, state, message, number=None, master_id=None, name=None):
        form = self._kingdee_active_form()
        values = {
            self._kingdee_field("state", form): state,
            self._kingdee_field("last_sync", form): fields.Datetime.now(),
            self._kingdee_field("message", form): message,
            "kingdee_auto_push_attempts": 0,
            "kingdee_auto_push_retry_at": False,
        }
        if number:
            values[self._kingdee_field("number", form)] = number
        if master_id:
            values[self._kingdee_field("master_id", form)] = str(master_id)
        if name:
            values[self._kingdee_field("name", form)] = name
        self.write(values)

    def _kingdee_mark_failed(self, error, retry=True):
        """Flag the record as failed.

        ``retry`` is False for a failure a retry cannot fix (the account refused
        the credentials): the record then waits for a human instead of being sent
        again by the scheduled action.
        """
        now = fields.Datetime.now()
        form = self._kingdee_active_form()
        values = {
            self._kingdee_field("state", form): "error",
            self._kingdee_field("last_sync", form): now,
            self._kingdee_field("message", form): str(error),
        }
        reopen_at = self._kingdee_closed_period_retry_at(str(error))
        if reopen_at:
            values[self._kingdee_field("message", form)] = _(
                "Kingdee has closed the period up to %(closed)s, so it refuses this "
                "operation today. It is sent again automatically on %(reopen)s.\n%(error)s",
            ) % {
                "closed": reopen_at[1],
                "reopen": reopen_at[1] + timedelta(days=1),
                "error": error,
            }
        if len(self) == 1:
            attempts = (self.kingdee_auto_push_attempts or 0) + 1
            values["kingdee_auto_push_attempts"] = attempts
            if retry and reopen_at:
                values["kingdee_auto_push_retry_at"] = max(
                    reopen_at[0], now + timedelta(minutes=AUTO_RETRY_DELAYS[0]))
            elif retry:
                delay = AUTO_RETRY_DELAYS[
                    min(attempts, len(AUTO_RETRY_DELAYS)) - 1]
                values["kingdee_auto_push_retry_at"] = now + timedelta(minutes=delay)
            else:
                values["kingdee_auto_push_retry_at"] = False
        self.write(values)

    @api.model
    def _kingdee_closed_period_retry_at(self, message):
        """When Kingdee refused because a period is closed, the time to retry.

        Returns ``(retry_at, closing_date)`` with ``retry_at`` a naive UTC datetime
        30 minutes into the day after the closing date (Kingdee server time), or
        ``None`` for any other error.
        """
        match = CLOSED_PERIOD_PATTERN.search(message or "")
        if not match:
            return None
        try:
            closed = date(*(int(part) for part in match.groups()))
        except ValueError:
            return None
        local = datetime.combine(closed + timedelta(days=1), time(0, 30),
                                 tzinfo=KINGDEE_TIMEZONE)
        retry_at = local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        return retry_at, closed

    @api.model
    def _kingdee_notify(self, title, message, kind="success", sticky=False):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": kind,
                "title": title,
                "message": message,
                "sticky": sticky,
            },
        }

    def _kingdee_notify_result(self, label, success, failures):
        if not failures:
            return self._kingdee_notify(
                _("Kingdee"),
                _("%(label)s: %(count)s record(s) processed.") % {"label": label, "count": success},
            )
        details = "\n".join(failures[:5])
        if len(failures) > 5:
            details += "\n..."
        return self._kingdee_notify(
            _("Kingdee"),
            _("%(label)s: %(done)s succeeded, %(failed)s failed.\n%(details)s") % {
                "label": label, "done": success, "failed": len(failures), "details": details,
            },
            kind="danger",
            sticky=True,
        )

    def _kingdee_run(self, label, worker):
        """Run ``worker(record)`` on every record of the recordset.

        Each record runs inside its own savepoint so that a rejection from
        Kingdee (or a constraint error) cannot poison the whole batch. Failures
        are reported through a notification instead of an exception: the
        ``kingdee_sync_state`` written for the other records must survive.
        """
        disabled = self.filtered(lambda record: record._kingdee_sync_disabled())
        if disabled:
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account of %(company)s. "
                "Enable it in Settings > Kingdee > Accounts before synchronizing.",
                company=disabled[0]._kingdee_company().display_name,
            ))
        success, failures = 0, []
        for record in self:
            # The synchronization writes the very fields the automatic push watches
            # (a name, a unit, a category): flag the write so it does not schedule a
            # push of what was just read back from the account.
            record = record.with_context(sn_kingdee_syncing=True)
            if "company_id" in record._fields and record.company_id:
                # The account follows the company of the record, not the company of
                # the user running the run: two companies of the database may push to
                # two different Kingdee data centers.
                record = record.with_company(record.company_id)
            try:
                with self.env.cr.savepoint():
                    worker(record)
            except Exception as err:  # noqa: BLE001 - reported to the user, not raised
                message = str(err)
                _logger.warning(
                    "Kingdee %s failed for %s: %s", label, record.display_name, message,
                )
                failures.append(
                    _("%(name)s: %(message)s") % {"name": record.display_name, "message": message}
                )
                try:
                    with self.env.cr.savepoint():
                        record._kingdee_mark_failed(
                            message,
                            retry=not isinstance(err, KingdeeAuthenticationError))
                except Exception:  # noqa: BLE001
                    _logger.exception(
                        "Unable to flag the Kingdee error on %s", record.display_name,
                    )
            else:
                success += 1
        return self._kingdee_notify_result(label, success, failures)

    # ------------------------------------------------------------------
    # Automatic push
    # ------------------------------------------------------------------
    def _kingdee_watched_fields(self, form_id=None):
        """Fields whose change has to be sent to Kingdee again.

        A model that pushes automatically names the fields its payload reads. A
        write touching none of them changes nothing the account knows, so it is
        not worth a WebAPI call; a write touching one of them is.

        ``form_id`` is the object being written, for a model bound to several of
        them; a model bound to one object ignores it.
        """
        return ()

    @api.model
    def _kingdee_auto_push_target(self, form_id=None):
        """Console row that turns the automatic push on for this object."""
        return self.env["sn.wsd.kingdee.sync.target"].sudo().search([
            ("direction", "=", "out"),
            ("form_id", "=", self._kingdee_form(form_id)),
            ("model_id", "=", self.env["ir.model"]._get_id(self._name)),
            ("auto_push", "=", True),
            ("active", "=", True),
        ], limit=1)

    def _kingdee_company(self):
        """Company whose Kingdee account this record synchronizes with."""
        if self and "company_id" in self._fields and self.company_id:
            return self.company_id
        return self.env.company

    def _kingdee_sync_disabled(self):
        """Whether the Kingdee account of the record's company is turned off."""
        return self.env["sn.wsd.kingdee.account"].sudo()._sync_disabled_for_company(
            self._kingdee_company())

    @api.model
    def _kingdee_auto_push_enabled(self, form_id=None):
        """Whether creating or changing a record should send it to Kingdee.

        Two conditions, both needed: the integration is configured for the company
        of the record (an account whose synchronization is switched off never
        pushes), and the console row of the object carries the automatic switch.
        The switch is off by default so a department stays on double entry until
        the implementation team opens it.
        """
        companies = self.env.company
        if self and "company_id" in self._fields:
            companies = self.mapped("company_id") or self.env.company
        client = self.env[CLIENT_MODEL]
        accounts = self.env["sn.wsd.kingdee.account"].sudo()
        if not any(
                client.with_company(company).is_enabled()
                and not accounts._sync_disabled_for_company(company)
                for company in companies):
            return False
        return bool(self._kingdee_auto_push_target(form_id))

    def _kingdee_defer_save(self, force=False, form_id=None, require_auto_push=True):
        """Save the records to Kingdee once the current transaction commits.

        Same rule as a document push: the account must never be able to roll back a
        business write, and a rolled back write must never leave a record behind in
        the account, so the push runs in its own transaction after the commit.

        ``force`` is what a change of a synchronized field passes: the record is
        already in sync, so it is not pending, and only an explicit push sends the
        new values. Without it, the run re-checks the state it finds: a form save
        that creates a record and then writes it again queues two pushes, and the
        second one finds the record in sync and does nothing.

        ``form_id`` names the object to push for a model that carries two of them
        (a partner is a customer and a vendor): the payload, the state and the
        number field all follow it.

        ``require_auto_push`` is the console switch of the object. A model may set
        it to ``False`` for a change that must reach a record the account already
        holds (the material specification): only a configured account is needed
        then, not an enabled automatic push target.
        """
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        if require_auto_push:
            if not self._kingdee_auto_push_enabled(form_id):
                # The integration is not configured, or the object is kept on manual
                # runs: a business write must never fail on the account's account.
                return False
        client = self.env[CLIENT_MODEL]
        records = self.filtered(
            lambda record: not record._kingdee_sync_disabled()
            and client.with_company(record._kingdee_company()).is_enabled())
        if not records:
            return False
        state_field = self._kingdee_field("state", form_id)
        if not force:
            records = records.filtered(
                lambda record: record[state_field] in KINGDEE_PENDING_STATES)
        if not records:
            return False
        model_name = self._name
        ids = records.ids
        registry = self.env.registry
        context = dict(self.env.context)
        if form_id:
            context["kingdee_form_id"] = form_id
        context.pop("sn_kingdee_syncing", None)

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, context)
                    pending = env[model_name].browse(ids)
                    if not force:
                        pending = pending.filtered(
                            lambda record: record[state_field] in KINGDEE_PENDING_STATES)
                    if pending:
                        pending.action_kingdee_save()
            except Exception:  # noqa: BLE001 - never break the caller
                _logger.exception(
                    "Deferred Kingdee push failed for %s %s", model_name, ids)

        self.env.cr.postcommit.add(_run)
        return True

    def _kingdee_auto_push_after_write(self, vals, form_id=None):
        """Send the record again when a field the account reads has changed."""
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        watched = self._kingdee_watched_fields(form_id)
        if not watched or not any(field in vals for field in watched):
            return False
        if not self._kingdee_auto_push_enabled(form_id):
            return False
        # A record still waiting for its first push stays non-forced: the run then
        # re-checks the state, which is what keeps a create followed by a write in
        # the same save from sending the record twice.
        state_field = self._kingdee_field("state", form_id)
        force = all(record[state_field] not in KINGDEE_PENDING_STATES
                    for record in self)
        return self._kingdee_defer_save(force=force, form_id=form_id)

    def _kingdee_apply_payload(self, payload):
        """Store what was actually sent, so the Kingdee tab shows it.

        A field left empty on the record is sent with the default of the account or
        of the settings; without writing it back the tab shows an empty unit, type
        or category while the account holds the default. Only empty fields are
        filled, a value chosen by a human always wins.
        """
        return False

    def _kingdee_defer_visibility(self):
        """Align the disable state of the account once the transaction commits.

        Same rule as a push: the account must never be able to roll back the write
        that archived the record, and a rolled back write must never leave a record
        disabled in the account.

        The console's automatic push switch does not gate this: it covers the fields
        the account reads, and archiving is not one of them. The disable state is
        kept in step as soon as the integration is configured, otherwise an archived
        version would stay enabled in the account for good.
        """
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        client = self.env[CLIENT_MODEL]
        records = self.filtered(
            lambda record: (record.kingdee_number or "").strip()
            and not record._kingdee_sync_disabled()
            and client.with_company(record._kingdee_company()).is_enabled())
        if not records:
            return False
        model_name = self._name
        ids = records.ids
        registry = self.env.registry

        def _run():
            try:
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    pending = env[model_name].browse(ids).filtered(
                        lambda record: (record.kingdee_number or "").strip())
                    if pending:
                        pending._kingdee_sync_visibility()
            except Exception:  # noqa: BLE001 - never break the caller
                _logger.exception(
                    "Deferred Kingdee disable failed for %s %s", model_name, ids)

        self.env.cr.postcommit.add(_run)
        return True

    # ------------------------------------------------------------------
    # Disable state (FForbidStatus)
    # ------------------------------------------------------------------
    def _kingdee_visibility_target(self):
        """Operation that makes the account match the local visibility.

        ``None`` for an object whose disable state is not synchronized. A model
        that mirrors its archived flag returns ``"Forbid"`` (disable) or
        ``"Enable"`` (re-enable).
        """
        return None

    def _kingdee_archive_mirrored(self):
        """Whether ``active`` is the Odoo side of Kingdee's disable state.

        A mirrored record keeps its archive flag and the account's disable state
        as one state: archiving disables it there, unarchiving enables it again,
        and the manual disable/enable buttons move both sides together.
        """
        return False

    def _kingdee_visibility_api(self, api_name):
        """Kingdee operation number serving a disable or an enable request.

        ``"Forbid"``/``"Enable"`` on most objects. A price list is the exception:
        the account publishes the two operations of ``PUR_PriceCategory`` under the
        numbers ``UnEffective`` (禁用) and ``Effective`` (取消禁用), whose wording
        says the opposite of what they do, so the translation lives in the model.
        """
        return api_name

    def _kingdee_read_forbidden(self, number):
        """Whether the account holds ``number`` as disabled, ``None`` when unknown.

        ``FForbidStatus`` is ``B`` (disabled) or ``A`` (enabled), a state
        independent of the document status. ``None`` means the account does not
        hold that number at all, so there is nothing to disable or enable.
        """
        client = self.env[CLIENT_MODEL]
        payload = client.bill_query(
            self._kingdee_active_form(), "FNumber,FForbidStatus",
            filter_string="FNumber = '%s'" % (number or "").replace("'", "''"),
            limit=1)
        rows = client.query_rows(payload, "FNumber,FForbidStatus")
        if not rows or not rows[0].get("FNumber"):
            return None
        return str(rows[0].get("FForbidStatus") or "").strip() == KINGDEE_FORBIDDEN_STATUS

    def _kingdee_apply_visibility(self, api_name, by_archive=False):
        """Disable or enable the record in the account, at most once.

        The call is skipped when the account already holds the wanted state: an
        archive clicked twice, or a bill disabled by hand, must not make the account
        answer that there is nothing to disable.

        ``by_archive`` records why the record was disabled, so that a model can
        re-enable it when the reason goes away without ever touching a record its
        team disabled on purpose.
        """
        self.ensure_one()
        if self._kingdee_inbound_only:
            raise UserError(_(
                "%s is imported from Kingdee: its disable state is not driven from "
                "here.", self.display_name))
        number = (self.kingdee_number or "").strip()
        if not number:
            raise UserError(_(
                "The record has no Kingdee number: it does not exist in the account yet."))
        current = self._kingdee_read_forbidden(number)
        if current is None:
            raise UserError(_(
                "Kingdee does not hold %(number)s: there is nothing to %(action)s.") % {
                    "number": number,
                    "action": _("disable") if api_name == "Forbid" else _("enable"),
                })
        forbidden = api_name == "Forbid"
        if current == forbidden:
            self._kingdee_mark_visibility(forbidden, by_archive=by_archive)
            return False
        self.env[CLIENT_MODEL].bill_action(
            self._kingdee_visibility_api(api_name), self._kingdee_active_form(),
            numbers=[number], res_record=self)
        self._kingdee_mark_visibility(forbidden, by_archive=by_archive)
        return True

    def _kingdee_sync_visibility(self):
        """Make the account match the archived state of every record.

        A record the account does not hold yet, and an object whose disable state
        is not synchronized, are left alone: archiving a bill that was never sent
        must not create it in the account only to disable it there.
        """
        for record in self:
            target = record._kingdee_visibility_target()
            if not target or not (record.kingdee_number or "").strip():
                continue
            if record._kingdee_sync_disabled():
                continue
            record = record.with_context(sn_kingdee_syncing=True)
            if "company_id" in record._fields and record.company_id:
                # The account follows the company of the record, as in ``_kingdee_run``.
                record = record.with_company(record.company_id)
            if not record.env[CLIENT_MODEL].is_enabled():
                continue
            try:
                with self.env.cr.savepoint():
                    record._kingdee_apply_visibility(
                        target, by_archive=target == "Forbid")
            except Exception as error:  # noqa: BLE001 - one record must not stop the batch
                _logger.warning(
                    "Kingdee %s failed for %s: %s", target, record.display_name, error)
                with self.env.cr.savepoint():
                    record._kingdee_mark_failed(str(error))

    def _kingdee_mark_visibility(self, forbidden, by_archive=False):
        """Store the disable state of the account without touching the status.

        Disabling a bill does not move its document status: the account keeps it
        audited, so the status read before the call stays what it was. A model that
        remembers why the record was disabled (``kingdee_forbidden_by_archive``)
        gets that reason written as well.
        """
        form = self._kingdee_active_form()
        values = {
            "kingdee_forbidden": forbidden,
            self._kingdee_field("last_sync", form): fields.Datetime.now(),
            self._kingdee_field("message", form): (
                _("Disabled in Kingdee.") if forbidden else _("Enabled in Kingdee.")),
            "kingdee_auto_push_attempts": 0,
            "kingdee_auto_push_retry_at": False,
        }
        if "kingdee_forbidden_by_archive" in self._fields:
            values["kingdee_forbidden_by_archive"] = bool(by_archive) and forbidden
        self.write(values)

    def _kingdee_unlink_targets(self):
        """Objects to delete in the account when this record is deleted.

        A record that disappears from Odoo must not survive in the account. The
        number is what identifies the record there, so a record linked by its number
        is concerned even when it was read from the account and never saved by this
        module (a master id only exists after a save).
        """
        self.ensure_one()
        if self._kingdee_inbound_only:
            return []
        if not (self.kingdee_number or "").strip():
            return []
        return [(self._kingdee_active_form(), self.kingdee_number, self.company_id)]

    def _kingdee_delete_action(self, form_id):
        """Kingdee operation used when this record is deleted.

        ``Delete`` removes the bill, ``Forbid`` disables it and keeps its trail. A
        model whose account held the record before Odoo pushed it overrides this
        to keep the history the account owns.
        """
        return "Delete"

    def unlink(self):
        """Delete the record in the account, then here.

        The account call runs after ``super().unlink()`` succeeded and raises when
        the account refuses: the transaction then rolls the Odoo deletion back, so
        the two sides never diverge half way. Pass ``sn_kingdee_skip_delete`` in the
        context when the account record is already gone (clean-up scripts).
        """
        targets = []
        if not self.env.context.get("sn_kingdee_skip_delete"):
            for record in self:
                for form_id, number, company in record._kingdee_unlink_targets():
                    targets.append((
                        form_id, number, company,
                        record._kingdee_delete_action(form_id)))
        result = super().unlink()
        checked = {}
        for form_id, number, company, action in targets:
            client = self.env[CLIENT_MODEL].with_company(company or self.env.company)
            if not client.is_enabled():
                # The company has no account to talk to: nothing to remove there.
                continue
            if form_id not in checked:
                checked[form_id] = client.bill_numbers(form_id)
            if not client.number_taken(form_id, number, numbers=checked[form_id]):
                # Never pushed, or already deleted: nothing to remove there.
                continue
            if action == "Delete":
                status = client.document_status(
                    form_id, number, number_field=record._kingdee_status_number_field())
                if status in ("B", "C"):
                    # The account only deletes a record that is not audited nor
                    # submitted: un-audit (and un-submit) it first.
                    client.bill_action("UnAudit", form_id, numbers=[number])
            client.bill_action(action, form_id, numbers=[number])
        return result

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _kingdee_prepare_save(self):
        """Return ``(number, model)`` ready for ``client.save()``.

        The payload is built by the concrete model through ``_kingdee_payload()``,
        the identification and the pre-flight checks are shared.
        """
        self.ensure_one()
        if self._kingdee_inbound_only:
            raise UserError(_(
                "%s is imported from Kingdee: it is never written back to the "
                "account.", self.display_name))
        client = self.env[CLIENT_MODEL]
        if not client.get_default_org("create"):
            raise UserError(_(
                "Configure the default Kingdee organization in Settings (Kingdee) "
                "before synchronizing records."
            ))
        self._kingdee_ensure_numbering()
        number = self._kingdee_save_target_number()
        if not number:
            raise UserError(_(
                "%s has no Kingdee number and none could be derived from its Odoo "
                "data, it cannot be identified in Kingdee."
            ) % self.display_name)
        self._kingdee_check_ready()
        return number, self._kingdee_payload(client)

    def _kingdee_ensure_numbering(self):
        """Hook aligning the record number with a Kingdee numbering rule."""
        return False

    def _kingdee_save_target_number(self):
        """Number (FNumber/FBillNo) the next Save sends for this record.

        Defaults to the number the record is known by in Kingdee. A model whose
        own data owns that number overrides this hook so an edited code is sent
        as the new number (a material takes its internal reference).
        """
        self.ensure_one()
        return self._kingdee_number()

    def action_kingdee_save(self):
        """Create or update the record in Kingdee."""
        return self._kingdee_run(
            _("Save to Kingdee"), lambda record: record._kingdee_save_record())

    def _kingdee_save_record(self):
        """Save one record, the way its current state asks for.

        A model whose archived flag is mirrored to the account overrides this to
        disable the record instead of saving it again: the manual push, the push
        after a write and the scheduled retry then all agree.
        """
        # The client of the record, not of the caller: the account follows the
        # company of the record (see ``_kingdee_run``).
        client = self.env[CLIENT_MODEL]
        number, model = self._kingdee_prepare_save()
        payload = client.save(self._kingdee_active_form(), model, res_record=self)
        result = client.get_result(payload)
        name = model.get("FName") if isinstance(model, dict) else None
        self._kingdee_mark_done(
            "saved", _("Saved to Kingdee."),
            number=number, master_id=result.get("Id"), name=name,
        )
        self._kingdee_apply_payload(model)

    def action_kingdee_submit(self):
        return self._kingdee_bill_action("Submit", "submitted", _("Submitted in Kingdee."))

    def action_kingdee_audit(self):
        """Audit the record, submitting it first when the account requires it.

        An un-audited record comes back to a state the account will not audit
        directly ("请先提交后，再进行审核"): the submit is the step the user would
        otherwise have to know about.
        """
        drafts = self.filtered(
            lambda record: record.kingdee_sync_state in ("not_synced", "saved"))
        if drafts:
            result = drafts.action_kingdee_submit()
            failed = drafts.filtered(lambda record: record.kingdee_sync_state == "error")
            if failed:
                return result
        return self._kingdee_bill_action("Audit", "audited", _("Audited in Kingdee."))

    def action_kingdee_unaudit(self):
        return self._kingdee_bill_action("UnAudit", "saved", _("Un-audited in Kingdee."))

    def _kingdee_bill_action(self, api_name, state, message):
        def worker(record):
            if record._kingdee_inbound_only:
                raise UserError(_(
                    "%s is imported from Kingdee: its lifecycle is not driven from "
                    "here.", record.display_name))
            client = record.env[CLIENT_MODEL]
            number = record._kingdee_number()
            if not number:
                raise UserError(_("The record has no Kingdee number to identify it in Kingdee."))
            client.bill_action(api_name, record._kingdee_active_form(), numbers=[number], res_record=record)
            record._kingdee_mark_done(state, message, number=number)

        return self._kingdee_run(_("Kingdee %s") % api_name, worker)

    def action_kingdee_forbid(self):
        """Disable the record in Kingdee; a mirrored record is archived here too.

        The account call runs first, inside a savepoint: when Kingdee rejects it,
        the Odoo archive is rolled back as well, so the two sides never drift.
        """
        return self._kingdee_run(
            _("Disable in Kingdee"),
            lambda record: record._kingdee_forbid_sync())

    def _kingdee_forbid_sync(self):
        self.ensure_one()
        mirrored = self._kingdee_archive_mirrored()
        self._kingdee_apply_visibility("Forbid", by_archive=mirrored)
        if mirrored and self.active:
            self.with_context(sn_kingdee_syncing=True).write({"active": False})

    def action_kingdee_enable(self):
        """Re-enable a disabled record in Kingdee; a mirrored record is unarchived."""
        return self._kingdee_run(
            _("Enable in Kingdee"),
            lambda record: record._kingdee_enable_sync())

    def _kingdee_enable_sync(self):
        self.ensure_one()
        self._kingdee_apply_visibility("Enable")
        if self._kingdee_archive_mirrored() and not self.active:
            self.with_context(sn_kingdee_syncing=True).write({"active": True})

    def _kingdee_pull_check_exists(self, client, number):
        """Hook called before ``View`` by ``action_kingdee_pull()``.

        A record created here carries a number from the first moment on (its own
        sequence), so a draft that was never saved in Kingdee still has a number
        and the ``View`` would fail with a cryptic "the code value does not
        exist". A model that can be refreshed only once it exists in the account
        overrides this to check the account first and raise an actionable message.
        """
        return True

    def action_kingdee_pull(self):
        """Refresh the values stored on the record from Kingdee."""
        def worker(record):
            client = record.env[CLIENT_MODEL]
            number = record._kingdee_number()
            if not number:
                raise UserError(_("The record has no Kingdee number to identify it in Kingdee."))
            record._kingdee_pull_check_exists(client, number)
            form_id = record._kingdee_active_form()
            payload = client.view(form_id, number=number, res_record=record)
            result = client.get_result(payload)
            inner = result.get("Result") if isinstance(result.get("Result"), dict) else {}
            data = client.get_response_data(payload)
            # A View answers the property names of the form, not the FieldKeys a
            # query was sent: the answer is normalised with the same key table an
            # import uses, so the number and the name are read the same way.
            flat = record._kingdee_data_from_view(data, form_id=form_id)
            master_id = result.get("Id") or inner.get("Id")
            read_number = (flat.get("FNumber") or "").strip()
            if read_number and read_number != number and (record.kingdee_number or "").strip():
                # A refresh never renames a record already linked in the account:
                # a number that comes back different is a mistake of this module
                # and must not be stored. A nested FNumber of the material answer
                # once replaced the number of the product with "001" and every
                # later purchase order of it lost that line in Kingdee (P00358).
                raise UserError(_(
                    "Kingdee answered the read-back of %(asked)s with the number "
                    "%(read)s: the record was not refreshed.",
                ) % {"asked": number, "read": read_number})
            record._kingdee_mark_done(
                "saved", _("Refreshed from Kingdee."),
                number=read_number or number,
                master_id=master_id,
                name=flat.get("FName"),
            )
            record._kingdee_apply_readback(data, form_id=form_id)

        return self._kingdee_run(_("Refresh from Kingdee"), worker)

    def action_kingdee_delete(self):
        """Delete the record in Kingdee and forget the link here.

        Meant for the test data of an integration trial (see the SOP): the Odoo
        record keeps its values so it can still be inspected, only the Kingdee
        state is reset.
        """
        def worker(record):
            client = record.env[CLIENT_MODEL]
            number = record._kingdee_number()
            if not number:
                raise UserError(_("The record has no Kingdee number to identify it in Kingdee."))
            client.bill_action("Delete", record._kingdee_form_id, numbers=[number], res_record=record)
            record.write({
                "kingdee_sync_state": "not_synced",
                "kingdee_last_sync_at": fields.Datetime.now(),
                "kingdee_sync_message": _("Deleted in Kingdee."),
                "kingdee_master_id": False,
                "kingdee_name": False,
            })

        return self._kingdee_run(_("Delete in Kingdee"), worker)
