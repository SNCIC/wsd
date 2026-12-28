# -*- coding: utf-8 -*-
"""One row per Kingdee account (data center).

Why a model and not more system parameters: the WebAPI credentials identify **one
account**, and the migration run of December 2026 works against two of them (the
test account used to prove a document, the production account that receives it).
The parameters of the module are global, so a second account could only be reached
by editing them by hand and clearing the session cache - a switch nobody can audit.

A row carries the five credentials of the WebAPI login **and** the values this
account imposes on the documents: the organizations, the owner and keeper types,
the stock statuses and the default employee numbers. Those are account data, not
code: a field that is mandatory here is refused there, and guessing one is exactly
what ``docs/kingdee-接入SOP.md`` forbids.

A row without company is available to every company; a company bound to a row uses
it for all its calls. No row at all is the previous behaviour: the credentials are
read from the system parameters (Settings -> Kingdee), so an existing database keeps
working after the upgrade.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .kingdee_client import ROUTE_OPT_CTRL_CODE_SELECTION

# Owner and keeper type of a stock document whose goods belong to the organization
# itself. The other options of the account are a supplier and a customer, which this
# integration never books (MES goods belong to the company until they are shipped).
OWNER_TYPE_SELECTION = [
    ("BD_OwnerOrg", "Business Organization"),
    ("BD_Supplier", "Supplier"),
    ("BD_Customer", "Customer"),
]

KEEPER_TYPE_SELECTION = [
    ("BD_KeeperOrg", "Business Organization"),
    ("BD_Supplier", "Supplier"),
    ("BD_Customer", "Customer"),
]


class SnWsdKingdeeAccount(models.Model):
    """Credentials and account wide defaults of one Kingdee data center."""

    _name = "sn.wsd.kingdee.account"
    _description = "Kingdee Account"
    _order = "sequence, id"

    name = fields.Char(
        string="Account", required=True,
        help="Label of the data center, e.g. ZNDB Production or ZNDB Test.",
    )
    code = fields.Char(
        string="Code", required=True, index=True,
        help="Short code used in messages, e.g. ZNDB-PROD.",
    )
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    sync_enabled = fields.Boolean(
        string="Synchronization Enabled",
        default=True,
        help="Global switch of this Kingdee account. Off closes every "
             "synchronization with the account for its companies: no automatic "
             "push, no scheduled retry, no manual push, refresh, import or "
             "numbering read. Historical links and documents are kept.",
    )
    is_test = fields.Boolean(
        string="Test Account",
        help="Marks the account used to prove a document before it reaches the "
             "production account. A test account is never used by the scheduled "
             "push.",
    )
    company_ids = fields.Many2many(
        "res.company", "sn_wsd_kingdee_account_company_rel",
        "account_id", "company_id", string="Companies", required=True,
        help="Companies whose calls go to this account. Mandatory: the catalogue of a "
             "company is its own, so an account that names no company could be used by "
             "the other one and write one data center into the other company.",
    )
    note = fields.Text(string="Notes")

    # ------------------------------------------------------------------
    # Creator of the documents
    # ------------------------------------------------------------------
    role_creator_kingdee_id = fields.Char(
        string="Role Creator Kingdee User ID",
        help="FUserId of the shared role account used as creator of a "
             "document when its Odoo operator has no Kingdee user mapping on this "
             "account. The mapping of the user wins over this default.",
    )
    role_creator_name = fields.Char(
        string="Role Creator Name",
        help="Display name of the role account above, kept for reference.",
    )

    # ------------------------------------------------------------------
    # Approver of material issues
    # ------------------------------------------------------------------
    role_approver_kingdee_id = fields.Char(
        string="Role Approver Kingdee User ID",
        help="FUserId of the shared warehouse keeper account used as approver "
             "of a material issue when its Odoo validator has no Kingdee user "
             "mapping of its own on this account, or is mapped to a shared role "
             "account. The material issue approver is its warehouse keeper, not "
             "its creator.",
    )
    role_approver_name = fields.Char(
        string="Role Approver Name",
        help="Display name of the warehouse keeper account above, kept for "
             "reference.",
    )

    # ------------------------------------------------------------------
    # Credentials (same five values the WebAPI login needs)
    # ------------------------------------------------------------------
    server_url = fields.Char(
        string="Server URL", required=True,
        help="Kingdee K/3 Cloud base URL, it must end with /k3cloud/.",
    )
    acct_id = fields.Char(string="Account ID", required=True)
    user_name = fields.Char(string="User Name", required=True)
    app_id = fields.Char(string="App ID", required=True)
    app_secret = fields.Char(
        string="App Secret", required=True,
        help="Stored unencrypted: keep this model restricted to administrators.",
    )
    login_password = fields.Char(
        string="Login Password",
        help="Password of the login user, used by the file service of the account "
             "alone: a material picture is uploaded there and the material points at "
             "the returned file. The WebAPI itself authenticates with the App ID and "
             "its secret, so an account without a password still synchronizes "
             "everything except pictures. Stored unencrypted: keep this model "
             "restricted to administrators.",
    )
    lcid = fields.Integer(string="Locale ID", default=2052)
    org_num = fields.Integer(
        string="Organization Number", default=0,
        help="0 for an account that is not multi-organization.",
    )
    connect_timeout = fields.Integer(string="Connection Timeout (s)", default=120)
    request_timeout = fields.Integer(string="Request Timeout (s)", default=120)

    # ------------------------------------------------------------------
    # Organizations of the documents
    # ------------------------------------------------------------------
    create_org_number = fields.Char(
        string="Create Organization", required=True,
        help="Organization number used as the create/use organization of a record "
             "and as the business organization of the stock documents (FStockOrgId, "
             "FPrdOrgId, FSaleOrgId, FPurchaseOrgId).",
    )
    use_org_number = fields.Char(
        string="Use Organization",
        help="Defaults to the create organization.",
    )
    send_create_org_id = fields.Boolean(
        string="Send CreateOrgId",
        help="Injects CreateOrgId in the parameters of Save. Off by default: a bill "
             "carries its own organization fields, and an unknown parameter is "
             "refused by the account.",
    )

    # ------------------------------------------------------------------
    # Account values of the documents
    # ------------------------------------------------------------------
    owner_type = fields.Selection(
        OWNER_TYPE_SELECTION, string="Owner Type", default="BD_OwnerOrg", required=True,
    )
    keeper_type = fields.Selection(
        KEEPER_TYPE_SELECTION, string="Keeper Type", default="BD_KeeperOrg", required=True,
    )
    stock_status_number = fields.Char(
        string="Available Stock Status", default="KCZT01_SYS", required=True,
        help="BD_StockStatus written on the lines of a stock document in good "
             "condition (KCZT01_SYS is 可用 in this account).",
    )
    quarantine_stock_status_number = fields.Char(
        string="Inspection Stock Status", default="KCZT02_SYS",
        help="Stock status of the goods waiting for a quality decision (KCZT02_SYS "
             "is 待检).",
    )
    frozen_stock_status_number = fields.Char(
        string="Frozen Stock Status", default="KCZT03_SYS",
        help="Stock status of a batch the quality department froze (KCZT03_SYS is "
             "冻结).",
    )
    default_currency_number = fields.Char(
        string="Default Currency", default="PRE001",
        help="Currency written on a document whose currency carries no Kingdee "
             "number (PRE001 is 人民币 in this account).",
    )
    # ------------------------------------------------------------------
    # Master data defaults of the catalogue
    # ------------------------------------------------------------------
    default_erp_cls_id = fields.Char(
        string="Default Material Type",
        help="FErpClsID written on a material this account creates (2 is 自制 in "
             "this account). Each material can override it.",
    )
    default_unit_number = fields.Char(
        string="Default Material Unit",
        help="BD_UNIT number applied to the unit fields of a material (001 is 个 in "
             "this account). Each material can override it.",
    )
    default_category_number = fields.Char(
        string="Default Material Category",
        help="BD_MATERIALCATEGORY number of a material (CHLB05_SYS is 外购件 in this "
             "account).",
    )
    default_customer_prefix = fields.Char(
        string="Default Customer Prefix",
        help="Prefix given to the number of a new customer of this account, e.g. 09.",
    )
    default_supplier_group_id = fields.Many2one(
        "sn.wsd.supplier.group", string="Default Supplier Group",
        ondelete="restrict",
        help="Group a supplier created without one is filed under, so the supplier "
             "code rule can number it. Defaults to 99 (Other).",
    )
    default_employee_number = fields.Char(
        string="Default Employee",
        help="BD_NEWSTAFF number used for the acceptance and picker fields when the "
             "document names no employee.",
    )
    default_stocker_number = fields.Char(
        string="Default Warehouse Keeper",
        help="BD_WAREHOUSEWORKERS number used for the keeper field when the document "
             "names no employee.",
    )
    default_department_number = fields.Char(
        string="Default Department",
        help="BD_Department number used for the department fields when the document "
             "carries no department.",
    )
    surplus_transfer_out_department_number = fields.Char(
        string="Surplus Transfer Out Department",
        help="BD_Department number written as the issuing department (FOUTDEPTID) of "
             "the direct transfer that moves an over-issued quantity to the workshop "
             "store, e.g. ZN0203. Empty falls back to the default department.",
    )
    default_salesman_number = fields.Char(
        string="Default Salesman",
        help="BD_Saler number required by a sales order when the Odoo user has no "
             "salesman linked.",
    )
    default_sales_dept_number = fields.Char(
        string="Default Sales Department",
        help="BD_Department number required by a delivery when the order names no "
             "sales department.",
    )
    linked_manufacturing = fields.Boolean(string="Linked Manufacturing Documents")

    auto_push_bills = fields.Boolean(
        string="Automatic Push",
        default=True,
        help="Push a document as soon as it is done, instead of waiting for the "
             "scheduled action. Each document type has its own switch.",
    )
    auto_push_delivery_notice = fields.Boolean(
        string="Push Delivery Notices",
        default=False,
        help="Save, submit and audit a sales delivery notice when the sales staff "
             "sends it to the warehouse. The outbound the keeper then validates "
             "names the notice as its source; the notice is a document of its own "
             "in both systems.",
    )
    auto_audit_contacts = fields.Boolean(
        string="Audit Contacts after Save",
        default=True,
        help="Submit and audit a customer or a vendor right after saving it, so the "
             "account can use it in its documents (a draft master record cannot be "
             "picked on an order). A record already audited keeps its state.",
    )
    default_route_opt_ctrl_code = fields.Selection(
        ROUTE_OPT_CTRL_CODE_SELECTION,
        string="Process Route Control Code",
        default="OCC000003",
        help="Control code (FOptCtrlCodeId, ENG_OptCtrlCode) written on the "
             "operation lines of a process route pushed to Kingdee. When set it "
             "overrides every pushed line; when empty an existing Kingdee line "
             "keeps its current code and a new line takes OCC000003 "
             "(Inspection Exempt + Report + Rework).",
    )
    route_submit_after_save = fields.Boolean(
        string="Submit Routes after Save",
        default=False,
        help="Submit a process route as soon as it is saved, instead of leaving it "
             "as a draft for the user to submit.\n"
             "Off by default: an account that binds an approval workflow to the "
             "route (流程模板 工艺路线审核) starts a workflow instance on Submit. An "
             "instance started through the WebAPI cannot resolve its initiator, it "
             "hangs, and the bill then refuses both the audit and the un-audit "
             "('不支持通过WebAPI接口进行传统审批'). The approval belongs to the "
             "account: save the route here, then submit and audit it in Kingdee.",
    )

    _code_uniq = models.Constraint("UNIQUE(code)", "The account code must be unique.")

    @api.constrains("app_secret", "acct_id")
    def _check_credentials(self):
        for account in self:
            if account.app_secret and len(account.app_secret) < 16:
                raise ValidationError(_(
                    "The app secret of %s looks too short to be a Kingdee secret."
                ) % account.name)

    # ------------------------------------------------------------------
    # Resolution
    # ------------------------------------------------------------------
    @api.model
    def _for_company(self, company):
        """Account the calls of ``company`` go to (empty when none is configured).

        Only an account naming the company is returned. A row that names no company
        used to be the fallback of every company, which made the account of a data
        center depend on which company the caller happened to run in: it stays
        available only while it is the **single** active account of the database (a
        database configured before this model existed), and is refused as soon as a
        second account exists, because it would then be impossible to tell which
        data center a company writes to.
        """
        specific = self.search([
            ("active", "=", True), ("company_ids", "in", company.ids),
        ], limit=1)
        if specific:
            return specific
        if self.search_count([("active", "=", True)]) > 1:
            return self.browse()
        return self.search([
            ("active", "=", True), ("company_ids", "=", False),
        ], limit=1)

    @api.model
    def _check_company(self, company):
        """Refuse a call when ``company`` is not bound to an account of a multi-account
        database.

        Returns the account of ``company`` (empty when the database has none at all,
        where the credentials still come from the system parameters). Raises as soon
        as an account exists, because a company without one would otherwise fall back
        to another company's data center.
        """
        account = self._for_company(company)
        if account:
            if not account.sync_enabled:
                raise UserError(_(
                    "Synchronization is disabled for the Kingdee account "
                    "%(account)s of company %(company)s. Enable it in Settings > "
                    "Kingdee > Accounts before synchronizing.",
                    account=account.display_name,
                    company=company.name,
                ))
            return account
        if not self.search_count([("active", "=", True)]):
            return self.browse()
        bound = self.search([("active", "=", True)])
        raise ValidationError(_(
            "No Kingdee account is bound to the company %(company)s. The database has "
            "%(accounts)s; bind this company to its own account in Settings > Kingdee > "
            "Accounts before synchronizing: a company that borrows the account of "
            "another one writes its data into the wrong data center.",
            company=company.name,
            accounts=", ".join(bound.mapped("code")),
        ))

    @api.model
    def _sync_disabled_for_company(self, company=None):
        """Whether the Kingdee account of ``company`` is closed to synchronization.

        A company without an account row keeps the legacy system-parameter behavior
        and is not considered disabled here.
        """
        company = company or self.env.company
        account = self.sudo()._for_company(company)
        return bool(account and not account.sync_enabled)

    @api.model
    def _sync_disabled_company_ids(self):
        """Companies whose account has synchronization turned off."""
        return set(self.sudo().search([
            ("active", "=", True), ("sync_enabled", "=", False),
        ]).mapped("company_ids").ids)

    @api.model
    def _any_sync_enabled(self):
        """Whether at least one account (or the legacy parameters) may synchronize."""
        accounts = self.sudo().search([("active", "=", True)])
        if accounts:
            return any(accounts.mapped("sync_enabled"))
        return bool(self.env["ir.config_parameter"].sudo().get_param(
            "sn_wsd_kingdee.enabled"))

    @api.model
    def _production(self):
        """Account used by the scheduled push: the active account that is not a test."""
        return self.search([("active", "=", True), ("is_test", "=", False)], limit=1)

    def _to_config(self):
        """Configuration mapping read by ``sn.wsd.kingdee.client``."""
        self.ensure_one()
        return {
            "server_url": (self.server_url or "").strip(),
            "acct_id": (self.acct_id or "").strip(),
            "user_name": (self.user_name or "").strip(),
            "app_id": (self.app_id or "").strip(),
            "app_secret": (self.app_secret or "").strip(),
            "lcid": self.lcid or 2052,
            "org_num": self.org_num or 0,
            "connect_timeout": self.connect_timeout or 120,
            "request_timeout": self.request_timeout or 120,
        }

    def _stock_status_for(self, lot=None):
        """Stock status of a batch: available, waiting for a decision or frozen.

        The quality hold of the batch is what the account records in its stock
        status, so a blocked batch leaves the available stock instead of being
        counted twice.
        """
        self.ensure_one()
        hold = getattr(lot, "sn_hold_state", False) if lot else False
        if hold == "blocked":
            return self.frozen_stock_status_number or "KCZT03_SYS"
        if hold == "sealed":
            return self.quarantine_stock_status_number or "KCZT02_SYS"
        return self.stock_status_number or "KCZT01_SYS"

    def _org_number(self, kind="create"):
        self.ensure_one()
        if kind == "use":
            return (self.use_org_number or self.create_org_number or "").strip()
        return (self.create_org_number or "").strip()

    @api.depends("code", "name")
    def _compute_display_name(self):
        for account in self:
            account.display_name = "%s (%s)" % (account.code, account.name)
