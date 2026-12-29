# -*- coding: utf-8 -*-
"""The synchronization console: one row per target, grouped by business module.

The console is the single entry point of the integration. A target is one data
record (``data/kingdee_sync_targets.xml``) naming a Kingdee object, an Odoo model
and a direction; the button of the row dispatches to the method that model exposes
for that object (``SYNC_METHODS`` below). Adding an entity - a currency, a supplier
- is therefore one data record, one method and one line here, never a new view,
menu or wizard.

The dispatch is keyed on the **Kingdee object** and not on the Odoo model: a partner
is both a customer and a supplier, so two console rows share ``res.partner`` and
have to land on two different methods.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_sync_mixin import KINGDEE_PENDING_STATES

_logger = logging.getLogger(__name__)

# (direction, Kingdee object, Odoo model) -> method of the Odoo model. Every method
# takes (filter_string, limit, dry_run) and returns an action (a notification). The
# model is part of the key because one Kingdee object can feed two Odoo models: the
# materials also define the material group tree mirrored by product.category.
SYNC_METHODS = {
    ("in", "BD_MATERIAL", "product.template"): "_kingdee_import_materials",
    ("out", "BD_MATERIAL", "product.template"): "_kingdee_push_materials",
    ("in", "BD_MATERIAL", "product.category"): "_kingdee_import_material_groups",
    ("out", "ENG_BOM", "mrp.bom"): "_kingdee_push_boms",
    ("in", "ENG_BOM", "mrp.bom"): "_kingdee_import_boms",
    ("in", "BD_Customer", "res.partner"): "_kingdee_import_customers",
    ("out", "BD_Customer", "res.partner"): "_kingdee_push_customers",
    ("in", "BD_Supplier", "res.partner"): "_kingdee_import_suppliers",
    ("out", "BD_Supplier", "res.partner"): "_kingdee_push_suppliers",
    ("in", "BD_Currency", "res.currency"): "_kingdee_import_currencies",
    ("in", "BD_RecCondition", "account.payment.term"): "_kingdee_import_terms",
    ("in", "BD_SETTLETYPE", "sn.wsd.kingdee.settle.type"): "_kingdee_import_settle_types",
    ("in", "BD_PaymentCondition", "sn.wsd.kingdee.pay.condition"):
        "_kingdee_import_pay_conditions",
    ("in", "BD_Expense", "sn.expense.item"): "_kingdee_import_expense_items",
    ("in", "BD_Department", "hr.department"): "_kingdee_import_departments",
    ("in", "BD_UNIT", "uom.uom"): "_kingdee_import_units",
    ("in", "BD_STOCK", "stock.location"): "_kingdee_import_stocks",
    ("in", "BD_BatchMainFile", "stock.lot"): "_kingdee_import_batches",
    ("in", "BD_Empinfo", "hr.employee"): "_kingdee_import_employees",
    ("in", "HR_ORG_HRPOST", "hr.job"): "_kingdee_import_jobs",
    # BD_BANK has no target since 20.0: res.bank was merged into res.partner.bank
    # and the bank of an account is the free text bank_name (see res_partner.py).
    # The manufacturing master data the MES core owns: an operation template is
    # referenced by every route, and a route (mes.route) carries the piece unit
    # price on its nodes (mes.route.node.piece_unit_price). The routes and their
    # prices are read from the account and pushed back with the values maintained
    # here.
    ("in", "ENG_Process", "mes.operation.template"): "_kingdee_import_operations",
    ("out", "ENG_Process", "mes.operation.template"): "_kingdee_push_operations",
    ("in", "ENG_Route", "mes.route"): "_kingdee_import_routes",
    ("out", "ENG_Route", "mes.route"): "_kingdee_push_routes",
    # The unit price (工序单价) the account keeps on the operation lines of a route:
    # it is read onto mes.route.node, matched on the route number and the
    # operation code of its nodes.
    ("in", "ENG_Route", "mes.route.node"): "_kingdee_import_piece_rates",
    # The work center keeps the account number a route line needs (the account
    # refuses a line without one); the account is read once and the numbers are
    # matched by name.
    ("in", "ENG_WorkCenter", "mrp.workcenter"): "_kingdee_import_workcenters",
    # The work center of each operation, read from the routes of the account: it
    # builds its work centers per workshop ("注塑", "金工车间") and the MES names
    # them per reporting point ("注塑报工-工作中心"), so the two names never match
    # and the link is the operation the account plans there.
    ("in", "ENG_Route", "mes.operation.template"):
        "_kingdee_import_operation_workcenters",
    # The purchase prices: a price list is the price file of a supplier, an
    # adjustment is the document that moves a price inside it.
    ("in", "PUR_PriceCategory", "sn.purchase.price.list"):
        "_kingdee_import_price_lists",
    ("out", "PUR_PriceCategory", "sn.purchase.price.list"):
        "_kingdee_push_price_lists",
    ("out", "PUR_PAT", "sn.purchase.price.adjust"):
        "_kingdee_push_price_adjusts",
}

SYNC_DIRECTION_SELECTION = [
    ("in", "Kingdee to Odoo"),
    ("out", "Odoo to Kingdee"),
]

# Business modules, the way the console groups the targets. They follow the Kingdee
# subsystems so the console keeps matching the ERP once orders and stock land.
SYNC_MODULE_SELECTION = [
    ("base", "Master Data"),
    ("sale", "Sales"),
    ("purchase", "Purchase"),
    ("stock", "Inventory"),
    ("mrp", "Manufacturing"),
]

# States of a record that still has to be sent to Kingdee (see the mixin).
SYNC_PENDING_STATES = ("not_synced", "error")


class SnWsdKingdeeSyncTarget(models.Model):
    """One entity to synchronize, in one direction."""

    _name = "sn.wsd.kingdee.sync.target"
    _description = "Kingdee Synchronization Target"
    _order = "module, sequence, id"

    name = fields.Char(string="Entity", required=True, translate=True)
    module = fields.Selection(
        SYNC_MODULE_SELECTION, string="Module", required=True, index=True,
        help="Business module the console groups this target under.",
    )
    direction = fields.Selection(
        SYNC_DIRECTION_SELECTION, string="Direction", required=True, index=True,
    )
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    model_id = fields.Many2one(
        "ir.model", string="Odoo Model", required=True, ondelete="cascade",
        help="Model the synchronization reads from or writes to.",
    )
    model_name = fields.Char(related="model_id.model", string="Model Name")
    form_id = fields.Char(
        string="Kingdee Object", required=True,
        help="Kingdee object of the business object, e.g. BD_MATERIAL. Together with "
             "the direction it selects the method a click runs.",
    )
    sync_filter = fields.Char(
        string="Kingdee Filter",
        help="Optional Kingdee FilterString used by a Kingdee to Odoo run, e.g. "
             "\"FDocumentStatus = 'C'\" to read the audited records only.",
    )
    sync_limit = fields.Integer(
        string="Batch Limit", default=0,
        help="Highest number of records one run handles. 0 uses the limit of the "
             "synchronization itself.",
    )
    implemented = fields.Boolean(
        string="Implemented", compute="_compute_implemented",
        help="Whether this object and direction are wired to a method yet. A row that "
             "is not implemented is listed so the console shows the whole master data "
             "map of the account, but it has nothing to run.",
    )
    auto_push = fields.Boolean(
        string="Automatic Push", default=False,
        help="Send a record to Kingdee as soon as it is created and whenever a field "
             "the account reads changes, instead of waiting for a manual run. Off by "
             "default: a department keeps double entry until the implementation team "
             "opens it. Failed pushes are retried by the scheduled action with a "
             "growing delay.",
    )
    linked_count = fields.Integer(
        string="Linked Records", compute="_compute_counts",
        help="Records already carrying the Kingdee number of this object.",
    )
    pending_count = fields.Integer(
        string="Pending", compute="_compute_counts",
        help="Records of this object that still have to be sent to Kingdee (never "
             "saved, or whose last attempt failed).",
    )
    last_sync_at = fields.Datetime(string="Last Call", compute="_compute_last_sync_at")

    @api.depends("direction", "form_id", "model_id")
    @api.model
    def _sn_enable_price_list_push(self):
        """Turn the automatic push of the outbound price lists on.

        Called from the module data on every upgrade: the row is created noupdate, so
        a second record with the same id would not be written. Buyers maintain the
        prices in the standard Vendor Pricelists screen, and the switch is what makes
        their edit reach the account.
        """
        targets = self.sudo().search([
            ("direction", "=", "out"),
            ("form_id", "=", "PUR_PriceCategory"),
        ])
        targets.write({"auto_push": True})
        return True

    def _compute_implemented(self):
        for target in self:
            target.implemented = (
                target.direction, target.form_id, target.model_name) in SYNC_METHODS

    @api.depends("model_id", "direction", "form_id")
    def _compute_counts(self):
        for target in self:
            target.linked_count = 0
            target.pending_count = 0
            model_name = target.model_id.model
            if not model_name or model_name not in self.env:
                continue
            model = self.env[model_name]
            if "kingdee_number" not in model._fields:
                # The model is declared but does not synchronize anything yet.
                continue
            # A model that carries several Kingdee objects narrows both counts to the
            # records of the one this row is about: a partner is both a customer and a
            # supplier, and each role has its own number and status.
            domain = model._kingdee_target_domain(target.form_id)
            number_field = model._kingdee_field("number", target.form_id)
            state_field = model._kingdee_field("state", target.form_id)
            target.linked_count = model.search_count(
                domain + [(number_field, "!=", False)])
            target.pending_count = model.search_count(
                domain + [(state_field, "in", SYNC_PENDING_STATES)])

    @api.depends("form_id", "direction")
    def _compute_last_sync_at(self):
        log = self.env["sn.wsd.kingdee.sync.log"]
        for target in self:
            target.last_sync_at = False
            if not target.form_id:
                continue
            last = log.search([
                ("form_id", "=", target.form_id),
                ("direction", "=", target.direction),
            ], order="id desc", limit=1)
            target.last_sync_at = last.create_date

    def action_sync(self):
        """Run this synchronization now, with the options stored on the row."""
        self.ensure_one()
        return self._kingdee_run_target()

    def action_preview(self):
        """Read Kingdee and report what a run would do, writing nothing."""
        self.ensure_one()
        if self.direction != "in":
            raise UserError(_(
                "Only a Kingdee to Odoo target can be previewed: the other direction "
                "writes to Kingdee."
            ))
        return self._kingdee_run_target(dry_run=True)

    def _kingdee_run_target(self, dry_run=False):
        """Dispatch to the method the target's model exposes for this object."""
        self.ensure_one()
        account = self.env["sn.wsd.kingdee.account"].sudo()._for_company(self.env.company)
        if account and not account.sync_enabled:
            raise UserError(_(
                "Synchronization is disabled for the Kingdee account "
                "%(account)s of company %(company)s. Enable it in Settings > "
                "Kingdee > Accounts before synchronizing.",
                account=account.display_name,
                company=self.env.company.name,
            ))
        method_name = SYNC_METHODS.get(
            (self.direction, self.form_id, self.model_name))
        if not method_name:
            raise UserError(_(
                "%(entity)s is declared in the synchronization console for %(object)s "
                "but its %(direction)s run is not implemented yet."
            ) % {
                "entity": self.name,
                "object": self.form_id or _("no Kingdee object"),
                "direction": dict(SYNC_DIRECTION_SELECTION)[self.direction],
            })
        handler = getattr(self.env[self.model_id.model], method_name)
        return handler(
            filter_string=self.sync_filter or "",
            limit=self.sync_limit or 0,
            dry_run=dry_run,
        )

    # ------------------------------------------------------------------
    # Scheduled retry of the automatic push
    # ------------------------------------------------------------------
    @api.model
    def _cron_push_pending_master_data(self):
        """Retry the records whose automatic push failed.

        Only the objects whose console row carries the automatic switch are touched,
        so an object the implementation team keeps on manual runs never sends a
        record behind their back. Only the records that were **already attempted**
        are retried: opening the switch does not push the backlog of records created
        before it, which stays with the console run a human starts. The delay before
        a retry grows with the number of failures (see ``AUTO_RETRY_DELAYS``), so a
        record the account keeps refusing waits for a human instead of being sent
        again every ten minutes.

        A model may carry two objects (a partner is a customer and a vendor): the
        role of the row picks the records and the object they are sent to, so the
        vendor row of the console retries the vendors and not the customers.
        """
        accounts = self.env["sn.wsd.kingdee.account"].sudo()
        if not accounts._any_sync_enabled():
            return 0
        now = fields.Datetime.now()
        total = 0
        for target in self.search([
                ("direction", "=", "out"), ("auto_push", "=", True),
                ("active", "=", True)]):
            model_name = target.model_id.model
            if model_name not in self.env:
                continue
            model = self.env[model_name]
            if "kingdee_sync_state" not in model._fields:
                continue
            state_field = model._kingdee_field("state", target.form_id)
            domain = model._kingdee_target_domain(target.form_id) + [
                (state_field, "in", KINGDEE_PENDING_STATES),
                ("kingdee_auto_push_attempts", ">", 0),
                ("kingdee_auto_push_retry_at", "<=", now),
            ]
            disabled = accounts._sync_disabled_company_ids()
            if disabled and "company_id" in model._fields:
                domain = ["|", ("company_id", "=", False),
                          ("company_id", "not in", list(disabled))] + domain
            records = model.with_context(
                kingdee_form_id=target.form_id).search(
                domain, limit=target.sync_limit or 50,
                order="kingdee_auto_push_retry_at, id")
            records = records.filtered(
                lambda record: not record._kingdee_sync_disabled())
            if not records:
                continue
            if hasattr(model, "_kingdee_roles"):
                records = records.filtered(
                    lambda record: record._kingdee_roles(target.form_id))
            if not records:
                continue
            try:
                records.with_context(
                    kingdee_form_id=target.form_id).action_kingdee_save()
            except Exception:  # noqa: BLE001 - one object must not stop the others
                _logger.exception(
                    "Scheduled Kingdee master data push failed for %s", model_name)
                continue
            total += len(records)
        return total
