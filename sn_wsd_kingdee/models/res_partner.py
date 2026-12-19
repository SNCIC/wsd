# -*- coding: utf-8 -*-
"""Kingdee partner synchronization for ``res.partner``.

The whole skeleton (state, actions, log, notifications, inbound import) comes from
``sn.wsd.kingdee.sync.mixin``; this file declares the two roles a partner plays in
the account and their field mappings. See ``docs/kingdee-接入SOP.md`` for how a
mapping was established and ``docs/基础资料同步清单.md`` for the master data map of
the account.

Odoo keeps a customer and a vendor in the same model (``customer_rank`` /
``supplier_rank``) and so does Kingdee: a partner may be a customer, a vendor or
both, and the account numbers the two independently. The partner therefore carries
**two** Kingdee links, declared per object in ``_kingdee_form_fields``, which is what
keeps the customer run and the vendor run apart. Without it the 831 vendors of this
database would be sent to Kingdee as customers.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import COMMON_CONTACT_FORM_ID, CUSTOMER_FORM_ID, SUPPLIER_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL, KINGDEE_PENDING_STATES, KINGDEE_SYNC_STATES

_logger = logging.getLogger(__name__)

# Customer fields read from Kingdee, in the BillQuery notation. They come from the
# account field index (fields_master.csv, BD_Customer); a reference is read through
# .FNumber (the form the payload sends) and .FName, so the screen can show the code
# and what it stands for. The ISO code of the currency (.FCODE) is read beside the
# number because Odoo knows a currency by its ISO code, never by the Kingdee number
# (see ``_kingdee_currency`` below).
#
# Two groups of fields describe the invoicing side of the customer rather than the
# account number: the invoicing block (FINVOICETITLE / FINVOICEBANKNAME /
# FINVOICEBANKACCOUNT / FINVOICETEL / FINVOICEADDRESS, stored by the account in
# T_BD_CUSTOMER_F) and the two fields this account added to the form:
# ``F_QNBG_Text`` (发货代号, the delivery code) and ``F_QNBG_Remark`` (发货地址, the
# delivery site). Both are account-level customisations, not platform fields: their
# keys were read from the form metadata, never guessed from a naming habit.
KINGDEE_CUSTOMER_FIELDS = (
    "FNumber",
    "FName",
    "FDocumentStatus",
    "FTRADINGCURRID.FNumber",
    "FTRADINGCURRID.FCODE",
    "FTRADINGCURRID.FName",
    "FSELLER.FNumber",
    "FSELLER.FName",
    "FSALDEPTID.FNumber",
    "FSALDEPTID.FName",
    "FRECCONDITIONID.FNumber",
    "FRECCONDITIONID.FName",
    "FTEL",
    "FADDRESS",
    "FINVOICETITLE",
    "FINVOICEBANKNAME",
    "FINVOICEBANKACCOUNT",
    "FINVOICETEL",
    "FINVOICEADDRESS",
    "FTAXREGISTERCODE",
    "F_QNBG_Text",
    "F_QNBG_Remark",
)

# Vendor fields read from Kingdee (fields_master.csv, BD_Supplier: 119 fields, 8 of
# them mandatory). Besides the number, the name, the state and the settlement block,
# the vendor carries the supplier group, the tax number, the address/phone of its
# organization entry, its bank accounts and its contacts. The sub-entity fields are
# plain FieldKeys (``FAddress``, ``FBankCode``...), the references keep their
# ``.FNumber`` / ``.FName`` suffix (see docs/kingdee-接入SOP.md §6.2).
KINGDEE_SUPPLIER_FIELDS = (
    "FNumber",
    "FName",
    "FDocumentStatus",
    "FForbidStatus",
    "FGroup.FNumber",
    "FGroup.FName",
    "FAddress",
    "FRegisterAddress",
    "FSOCIALCRECODE",
    "FPayCurrencyId.FNumber",
    "FPayCurrencyId.FName",
    "FSettleTypeId.FNumber",
    "FSettleTypeId.FName",
    "FPayCondition.FNumber",
    "FPayCondition.FName",
    "FTaxRegisterCode",
    "FLocName",
    "FLocAddress",
    "FLocTel",
    "FLocMobile",
    "FLocNewContact.FNumber",
    "FBankCode",
    "FOpenBankName",
    "FBankHolder",
    "FBankIsDefault",
    "FContact",
    "FContactNumber",
    "FPost",
    "FTel",
    "FMobile",
    "FEMail",
    "FContactIsDefault",
)

# Inbound field mapping (Kingdee field -> Odoo field). It holds the values the
# outbound payload derives from a partner, so a customer imported here can be pushed
# back without any value changing, plus the names of the codes for the screen.
#
# The invoicing block and the two account-level delivery fields land on the fields
# ``sn_wsd_partner`` declares. They are written only when that module is installed
# (``_kingdee_base_values()`` skips a field the model does not carry), so this
# integration still runs on a database without it.
KINGDEE_CUSTOMER_VALUE_MAP = {
    "FTRADINGCURRID.FNumber": "kingdee_currency_number",
    "FTRADINGCURRID.FName": "kingdee_currency_name",
    "FSELLER.FNumber": "kingdee_salesman_number",
    "FSELLER.FName": "kingdee_salesman_name",
    "FSALDEPTID.FNumber": "kingdee_sales_dept_number",
    "FSALDEPTID.FName": "kingdee_sales_dept_name",
    "FRECCONDITIONID.FNumber": "sn_rec_condition_number",
    "FRECCONDITIONID.FName": "sn_rec_condition_name",
    "FINVOICETITLE": "sn_invoice_title",
    "FINVOICEBANKNAME": "sn_invoice_bank_name",
    "FINVOICETEL": "sn_invoice_phone",
    "FINVOICEADDRESS": "sn_invoice_address",
    "F_QNBG_Text": "sn_delivery_code",
    "F_QNBG_Remark": "sn_delivery_address",
}

# Vendor mapping. Only the values with a one-to-one Odoo field live here; the
# supplier group, the address/phone, the tax number and the bank/contact records
# are resolved in ``_kingdee_import_extra_values()`` / ``_kingdee_import_done()``.
KINGDEE_SUPPLIER_VALUE_MAP = {
    "FPayCurrencyId.FNumber": "kingdee_supplier_currency_number",
    "FPayCurrencyId.FName": "kingdee_supplier_currency_name",
}

# The invoicing and delivery block a customer carries, Kingdee key -> Odoo field.
# The import reads these keys and writes the fields, so the payload sends them
# back: what the user edits on the contact reaches the account. They are flat on
# the header of the form (T_BD_CUSTOMER_F / T_BD_CUSTOMER), never an entry.
KINGDEE_CUSTOMER_TEXT_FIELDS = (
    ("FTEL", "phone"),
    ("FADDRESS", "street"),
    ("FINVOICETITLE", "sn_invoice_title"),
    ("FINVOICEBANKNAME", "sn_invoice_bank_name"),
    ("FINVOICETEL", "sn_invoice_phone"),
    ("FINVOICEADDRESS", "sn_invoice_address"),
    ("F_QNBG_Text", "sn_delivery_code"),
    ("F_QNBG_Remark", "sn_delivery_address"),
)


# BillQuery answers the FieldKeys it was sent ("FTRADINGCURRID.FNumber"), a View
# answers the **property names of the form** ("TRADINGCURRID" with a nested
# "Number", "INVOICETITLE" without the F prefix, "TEL", "ADDRESS"). The read-back
# ("Refresh from Kingdee") is a View, so the keys it stores are translated here;
# without this table a View would answer nothing and the read-back would write
# nothing but the synchronization state.
#
# ``FTRADINGCURRID.FCODE`` has no counterpart in a View: the currency entity of
# the form carries the number and the name only, never the ISO code. The settlement
# currency therefore keeps the value the import wrote when a record is refreshed.
KINGDEE_VIEW_KEYS = {
    "FNumber": "Number",
    "FName": "Name",
    "FDocumentStatus": "DocumentStatus",
    "FTRADINGCURRID.FNumber": "TRADINGCURRID.Number",
    "FTRADINGCURRID.FName": "TRADINGCURRID.Name",
    "FSELLER.FNumber": "SELLER.Number",
    "FSELLER.FName": "SELLER.Name",
    "FSALDEPTID.FNumber": "SALDEPTID.Number",
    "FSALDEPTID.FName": "SALDEPTID.Name",
    "FRECCONDITIONID.FNumber": "RECCONDITIONID.Number",
    "FRECCONDITIONID.FName": "RECCONDITIONID.Name",
    "FTEL": "TEL",
    "FADDRESS": "ADDRESS",
    "FINVOICETITLE": "INVOICETITLE",
    "FINVOICEBANKNAME": "INVOICEBANKNAME",
    "FINVOICEBANKACCOUNT": "INVOICEBANKACCOUNT",
    "FINVOICETEL": "INVOICETEL",
    "FINVOICEADDRESS": "INVOICEADDRESS",
}

# Number of records one "push to Kingdee" click sends at most: the outbound
# direction writes to the shared account, so a click must stay bounded.
PUSH_BATCH_LIMIT = 50


class ResPartner(models.Model):
    _name = "res.partner"
    _inherit = ["res.partner", "sn.wsd.kingdee.sync.mixin"]

    # A partner defaults to a customer for single-object methods; the vendor path is
    # selected per call through ``kingdee_form_id`` (see ``_kingdee_active_form``).
    _kingdee_form_id = CUSTOMER_FORM_ID
    _kingdee_number_field = "ref"
    _kingdee_query_fields = KINGDEE_CUSTOMER_FIELDS
    _kingdee_value_map = KINGDEE_CUSTOMER_VALUE_MAP
    # A contact is often shared by the companies of a group (one customer called by
    # both), and the catalogue of this database was built that way: an import may
    # still adopt a partner without company rather than duplicating it. A partner
    # bound to a company stays unreachable from the other one, as on every model.
    _kingdee_share_company_records = True

    # Two companies may push to two Kingdee accounts, whose customer files are
    # independent: the same number can exist in both, so uniqueness is per company.
    _kingdee_number_unique = models.Constraint(
        "UNIQUE(company_id, kingdee_number)",
        "The Kingdee number must be unique per company.",
    )
    _kingdee_form_fields = {
        SUPPLIER_FORM_ID: {
            "number": "kingdee_supplier_number",
            "name": "kingdee_supplier_name",
            "master_id": "kingdee_supplier_master_id",
            "state": "kingdee_supplier_state",
            "last_sync": "kingdee_supplier_last_sync_at",
            "message": "kingdee_supplier_message",
        },
    }

    @classmethod
    def _kingdee_query_fields_for(cls, form_id=None):
        """FieldKeys read from the account: the two objects carry different fields."""
        if cls._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            return KINGDEE_SUPPLIER_FIELDS
        return KINGDEE_CUSTOMER_FIELDS

    @classmethod
    def _kingdee_value_map_for(cls, form_id=None):
        """Kingdee key -> Odoo field, per object."""
        if cls._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            return KINGDEE_SUPPLIER_VALUE_MAP
        return KINGDEE_CUSTOMER_VALUE_MAP

    @classmethod
    def _kingdee_data_from_view(cls, data, form_id=None):
        """Normalise a View answer to the BillQuery key shape.

        A View answers the property names of the form, a query the FieldKeys it was
        sent; ``KINGDEE_VIEW_KEYS`` translates the second into the first, so a
        read-back fills the same values an import does (see the table above).
        """
        if cls._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            return cls._kingdee_supplier_view_data(data)
        values = {}
        for key in cls._kingdee_query_fields_for(form_id):
            view_key = KINGDEE_VIEW_KEYS.get(key, key)
            values[key] = cls._kingdee_text(cls._kingdee_nested_value(data, view_key))
        return values

    @classmethod
    def _kingdee_supplier_view_data(cls, data):
        """Normalise a View answer of BD_Supplier to the query key shape.

        The same property name appears in several entries of the vendor form
        (``Address`` in the base info and in the organization entry, ``Name``,
        ``Tel``, ``Mobile``...), so the generic nested lookup cannot tell them
        apart: the View entities (``SupplierBase``, ``SupplierBusiness``,
        ``SupplierFinance``, ``SupplierLocation``, ``SupplierBank``,
        ``SupplierContact``) are read explicitly here. The full bank and contact
        entries are put beside the flat keys so a refresh mirrors every entry.
        """
        text = cls._kingdee_text
        data = data or {}

        def entries(name):
            value = data.get(name)
            if isinstance(value, dict):
                return [value]
            return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

        def first_where(items, key, preferred=None):
            if preferred:
                for item in items:
                    if item.get(preferred) and item.get(key):
                        return item
            for item in items:
                if item.get(key):
                    return item
            return items[0] if items else {}

        def reference_number(value):
            if isinstance(value, dict):
                return text(value.get("Number") or value.get("FNumber"))
            return text(value)

        values = {key: "" for key in KINGDEE_SUPPLIER_FIELDS}
        values["FNumber"] = text(data.get("Number") or data.get("FNumber"))
        values["FName"] = text(data.get("Name") or data.get("FName"))
        values["FDocumentStatus"] = text(data.get("DocumentStatus") or data.get("FDocumentStatus"))
        values["FForbidStatus"] = text(data.get("ForbidStatus") or data.get("FForbidStatus"))
        group = data.get("FGroup") or data.get("Group") or {}
        if isinstance(group, dict):
            values["FGroup.FNumber"] = text(group.get("Number") or group.get("FNumber"))
            values["FGroup.FName"] = text(group.get("Name") or group.get("FName"))

        base = entries("SupplierBase") or entries("FBaseInfo")
        base = base[0] if base else {}
        values["FAddress"] = text(base.get("Address") or base.get("FAddress"))
        values["FRegisterAddress"] = text(base.get("RegisterAddress") or base.get("FRegisterAddress"))
        values["FSOCIALCRECODE"] = text(base.get("SOCIALCRECODE") or base.get("FSOCIALCRECODE"))

        business = entries("SupplierBusiness") or entries("FBusinessInfo")
        business = business[0] if business else {}
        settle = business.get("SettleTypeId") or business.get("FSettleTypeId") or {}
        if isinstance(settle, dict):
            values["FSettleTypeId.FNumber"] = text(settle.get("Number") or settle.get("FNumber"))
            values["FSettleTypeId.FName"] = text(settle.get("Name") or settle.get("FName"))

        finance = entries("SupplierFinance") or entries("FFinanceInfo")
        finance = finance[0] if finance else {}
        currency = finance.get("PayCurrencyId") or finance.get("FPayCurrencyId") or {}
        if isinstance(currency, dict):
            values["FPayCurrencyId.FNumber"] = text(currency.get("Number") or currency.get("FNumber"))
            values["FPayCurrencyId.FName"] = text(currency.get("Name") or currency.get("FName"))
        values["FTaxRegisterCode"] = text(
            finance.get("TaxRegisterCode") or finance.get("FTaxRegisterCode"))
        condition = finance.get("PayCondition") or finance.get("FPayCondition") or {}
        if isinstance(condition, dict):
            values["FPayCondition.FNumber"] = text(condition.get("Number") or condition.get("FNumber"))
            values["FPayCondition.FName"] = text(condition.get("Name") or condition.get("FName"))

        locations = entries("SupplierLocation") or entries("FLocationInfo")
        location = first_where(locations, "Address", preferred="IsDefaultSupply")
        if not location and locations:
            location = locations[0]
        values["FLocName"] = text(location.get("Name") or location.get("FLocName"))
        values["FLocAddress"] = text(location.get("Address") or location.get("FLocAddress"))
        values["FLocTel"] = text(location.get("Tel") or location.get("FLocTel"))
        values["FLocMobile"] = text(location.get("Mobile") or location.get("FLocMobile"))
        values["FLocNewContact.FNumber"] = reference_number(
            location.get("NEWCONTACTID") or location.get("FLocNewContact")
            or location.get("ContactId") or location.get("FLocContact"))

        banks = []
        for bank in entries("SupplierBank") or entries("FBankInfo"):
            account = text(bank.get("BankCode") or bank.get("FBankCode"))
            if not account:
                continue
            banks.append({
                "FBankCode": account,
                "FOpenBankName": text(bank.get("OpenBankName") or bank.get("FOpenBankName")),
                "FBankHolder": text(bank.get("BankHolder") or bank.get("FBankHolder")),
                "FBankIsDefault": bool(bank.get("IsDefault") or bank.get("FBankIsDefault")),
            })
        values["_kingdee_supplier_banks"] = banks
        bank = first_where(banks, "FBankCode", preferred="FBankIsDefault")
        for key in ("FBankCode", "FOpenBankName", "FBankHolder", "FBankIsDefault"):
            values[key] = bank.get(key, False) if bank else (False if key == "FBankIsDefault" else "")

        contacts = []
        for contact in entries("SupplierContact") or entries("FSupplierContact"):
            name = text(contact.get("Contact") or contact.get("FContact"))
            if not name:
                continue
            contacts.append({
                "FContact": name,
                "FContactNumber": text(
                    contact.get("ContactNumber") or contact.get("FContactNumber")
                    or contact.get("CONTACTNUMBER")),
                "FPost": text(contact.get("FPost") or contact.get("Post")),
                "FTel": text(contact.get("Tel") or contact.get("FTel")),
                "FMobile": text(contact.get("Mobile") or contact.get("FMobile")),
                "FEMail": text(contact.get("EMail") or contact.get("FEMail")),
                "FContactIsDefault": bool(
                    contact.get("IsDefault") or contact.get("FContactIsDefault")),
            })
        values["_kingdee_supplier_contacts"] = contacts
        contact = first_where(contacts, "FContact", preferred="FContactIsDefault")
        for key in ("FContact", "FContactNumber", "FPost", "FTel", "FMobile", "FEMail",
                    "FContactIsDefault"):
            values[key] = contact.get(key, False) if contact else (False if key == "FContactIsDefault" else "")
        return values

    kingdee_customer_prefix = fields.Char(
        string="Customer Code Prefix", copy=False,
        default=lambda self: self.env["sn.wsd.kingdee.client"].get_setting(
            "customer_prefix"),
        help="Prefix of the customer number, the way the account groups its customers: "
             "09 for a customer counted on its own (09.59), 01.10 for the customers of "
             "one provincial company (01.10.05). It defaults to the prefix configured "
             "in Settings (Kingdee); a customer created with a prefix and no number "
             "takes the next two-digit serial of that prefix.",
    )
    kingdee_currency_number = fields.Char(
        string="Kingdee Settle Currency", copy=False,
        help="Kingdee currency number (BD_Currency, e.g. PRE001) sent as the settlement "
             "currency (FTRADINGCURRID) of the customer. The default from Settings "
             "(Kingdee) is used when empty.",
    )
    kingdee_currency_name = fields.Char(
        string="Kingdee Currency Name", copy=False, readonly=True,
        help="Name the account gives to the currency above (FTRADINGCURRID), so the "
             "screen shows the code and what it stands for. Read from Kingdee.",
    )
    kingdee_salesman_number = fields.Char(
        string="Kingdee Salesman", copy=False,
        help="Kingdee salesman number (BD_Saler, e.g. 001) sent as FSELLER. This account "
             "refuses a customer without it. The default from Settings (Kingdee) is used "
             "when empty.",
    )
    kingdee_salesman_name = fields.Char(
        string="Kingdee Salesman Name", copy=False, readonly=True,
        help="Name the account gives to the salesman above (FSELLER), so the screen shows "
             "the code and what it stands for. Read from Kingdee.",
    )
    kingdee_sales_dept_number = fields.Char(
        string="Kingdee Sales Department", copy=False,
        help="Kingdee department number (BD_Department) sent as FSALDEPTID. This account "
             "refuses a customer without it. The default from Settings (Kingdee) is used "
             "when empty.",
    )
    kingdee_sales_dept_name = fields.Char(
        string="Kingdee Department Name", copy=False, readonly=True,
        help="Name the account gives to the department above (FSALDEPTID), so the screen "
             "shows the code and what it stands for. Read from Kingdee.",
    )

    # ------------------------------------------------------------------
    # Vendor link (BD_Supplier)
    # ------------------------------------------------------------------
    kingdee_supplier_number = fields.Char(
        string="Kingdee Supplier Number", copy=False, index=True,
        help="Number (FNumber) of this partner in Kingdee BD_Supplier. The account "
             "numbers its customers and its vendors independently, so a partner that is "
             "both keeps the two numbers side by side.",
    )
    kingdee_supplier_name = fields.Char(
        string="Kingdee Supplier Name", copy=False, readonly=True,
        help="Name (FName) the account gives to the vendor above.",
    )
    kingdee_supplier_master_id = fields.Char(
        string="Kingdee Supplier Master ID", copy=False, readonly=True,
    )
    kingdee_supplier_state = fields.Selection(
        KINGDEE_SYNC_STATES, string="Kingdee Supplier Status",
        default="not_synced", copy=False, readonly=True,
        help="Synchronization state of the vendor link, kept apart from the customer "
             "one: the two are read and sent independently.",
    )
    kingdee_supplier_last_sync_at = fields.Datetime(
        string="Kingdee Supplier Last Sync", copy=False, readonly=True,
    )
    kingdee_supplier_message = fields.Text(
        string="Kingdee Supplier Message", copy=False, readonly=True,
    )
    kingdee_supplier_currency_number = fields.Char(
        string="Kingdee Supplier Currency", copy=False,
        help="Settlement currency of the vendor in Kingdee (FPayCurrencyId of "
             "BD_Supplier, a BD_Currency number such as PRE001). Read from Kingdee.",
    )
    kingdee_supplier_currency_name = fields.Char(
        string="Kingdee Supplier Currency Name", copy=False, readonly=True,
        help="Name the account gives to the vendor currency above.",
    )
    kingdee_settle_type_id = fields.Many2one(
        "sn.wsd.kingdee.settle.type", string="Kingdee Settlement Method",
        copy=False, ondelete="restrict",
        help="Settlement method of the vendor (FBusinessInfo.FSettleTypeId). The "
             "list is the account's own (23 methods: 电汇, 银行承兑汇票…), mirrored "
             "by the synchronization console.",
    )
    kingdee_contact_number = fields.Char(
        string="Kingdee Contact", copy=False, readonly=True,
        help="Number of the contact (BD_CommonContact) this module created for the "
             "vendor's organization entry: the entry of the account requires a "
             "contact, so the company is filed as its own contact.",
    )

    _kingdee_supplier_number_unique = models.Constraint(
        "UNIQUE(kingdee_supplier_number)",
        "The Kingdee supplier number must be unique.",
    )

    # ------------------------------------------------------------------
    # Numbering
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Number and push a new customer and/or supplier.

        Odoo tells the two roles apart through the ranks: the "Customers" menu
        creates a contact with ``customer_rank=1`` and the "Vendors" menu with
        ``supplier_rank=1`` (account/views/partner_view.xml:315,330). A partner a
        supplier group is filed under is a supplier too, whatever its rank.

        A customer takes the next number of its prefix (09.78, 05.11.92); a
        supplier takes the next number of its group (01.742, 10.002.685), rendered
        by ``sn_wsd_partner`` after the group counter has been moved to the
        highest serial the account already uses. A plain contact - an employee
        address, a delivery contact under a customer - plays no role: it is
        neither numbered nor pushed.
        """
        for vals in vals_list:
            self._kingdee_prepare_supplier_vals(vals)
        partners = super().create(vals_list)
        if self.env.context.get("default_company_id") is False:
            return partners
        if self.env.context.get("sn_kingdee_syncing"):
            return partners
        for partner, vals in zip(partners, vals_list):
            if vals.get("company_id") is False:
                # Explicitly shared partner (e.g. res.company.create's company partner):
                # never bind it to the caller's company or number it.
                continue
            roles = partner._kingdee_roles()
            if CUSTOMER_FORM_ID in roles and not (partner.kingdee_number or "").strip():
                if not partner.company_id:
                    # A customer belongs to a company: its Kingdee account is the
                    # one of that company, and a shared partner could not be
                    # pushed anywhere.
                    partner.company_id = self.env.company.id
                number = partner._kingdee_allocate_number()
                if number:
                    partner.kingdee_number = number
            if SUPPLIER_FORM_ID in roles and not (
                    partner.kingdee_supplier_number or "").strip():
                if not partner.company_id:
                    partner.company_id = self.env.company.id
                # The reference is the supplier number; ``sn_wsd_partner`` has
                # rendered it in ``super().create()`` when a group is filed.
                partner._kingdee_ensure_supplier_code()
        for form_id in (CUSTOMER_FORM_ID, SUPPLIER_FORM_ID):
            partners.filtered(
                lambda partner: partner._kingdee_roles(form_id)
            )._kingdee_defer_save(form_id=form_id)
        return partners

    @api.model
    def _kingdee_prepare_supplier_vals(self, vals):
        """File a supplier created without a group under the fallback group.

        A contact created from the Vendors menu carries ``supplier_rank=1`` and no
        group, and the supplier code rule has nothing to render without one. The
        account names the fallback (Settings > Kingdee > Accounts, "Other" by
        default), so the supplier is numbered without the user knowing the rule.
        """
        if vals.get("ref") or vals.get("supplier_categ_id"):
            return
        if not ((vals.get("supplier_rank") or 0) > 0
                or vals.get("kingdee_supplier_number")):
            return
        group = self.env["sn.wsd.kingdee.client"].default_supplier_group()
        if group:
            vals["supplier_categ_id"] = group.id

    def _kingdee_ensure_supplier_code(self):
        """Give this supplier its reference when it became one after creation.

        The rule of ``sn_wsd_partner`` runs on create only, so a contact turned
        into a supplier afterwards (a rank written by a purchase order, a group
        picked on the form) would carry no number and could not be pushed.
        """
        self.ensure_one()
        if (self.kingdee_supplier_number or "").strip():
            return
        reference = (self.ref or "").strip()
        if reference and reference != (self.kingdee_number or "").strip():
            # The supplier rule already rendered the reference on create; a
            # reference equal to the customer number belongs to the other role.
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_supplier_number": reference,
            })
            return
        if not getattr(self, "supplier_categ_id", False):
            group = self.env["sn.wsd.kingdee.client"].default_supplier_group()
            if group:
                self.supplier_categ_id = group
        rule = self.env["sn.code.rule"]._find_rule(self)
        if not rule:
            return
        self._kingdee_raise_supplier_counter(rule, self)
        reference = rule.render(self)
        if reference:
            self.with_context(sn_kingdee_syncing=True).write({
                "ref": reference,
                "kingdee_supplier_number": reference,
            })

    def _kingdee_prepare_supplier_link(self):
        """Make this contact a vendor Kingdee can identify, then save it there.

        A price list can only be pushed once its supplier exists in Kingdee. A
        contact picked in the price list may have been created without the supplier
        role (a quick entry from a field that did not carry the supplier search
        mode), so the role, the supplier group and the number are settled here, and
        the supplier is saved to the account when it is not there yet. Called
        before the price list save, outside its savepoint: a supplier created in
        the account must not vanish here if the price list is refused afterwards.
        """
        self.ensure_one()
        if "supplier_rank" in self._fields and not self.supplier_rank:
            self.with_context(sn_kingdee_syncing=True).write({"supplier_rank": 1})
        if not (self.kingdee_supplier_number or "").strip():
            self.with_context(
                sn_kingdee_syncing=True,
                sn_kingdee_numbering=True,
            )._kingdee_ensure_supplier_code()
        if not (self.kingdee_supplier_number or "").strip():
            raise UserError(_(
                "Vendor %s has no Kingdee supplier number: set its supplier group or "
                "internal reference before synchronizing.",
                self.display_name,
            ))
        if self.kingdee_supplier_state not in ("saved", "submitted", "audited"):
            self.with_context(
                kingdee_form_id=SUPPLIER_FORM_ID,
            ).action_kingdee_save()
            self.invalidate_recordset()
            if self.kingdee_supplier_state == "error":
                raise UserError(_(
                    "Vendor %(vendor)s could not be saved to Kingdee: %(error)s",
                    vendor=self.display_name,
                    error=self.kingdee_supplier_message or _("Unknown error"),
                ))
            if not (self.kingdee_supplier_number or "").strip():
                raise UserError(_(
                    "Vendor %s could not be synchronized to Kingdee.",
                    self.display_name,
                ))
        return True

    def _kingdee_customer_prefix(self):
        """Prefix the next customer number is taken under."""
        self.ensure_one()
        prefix = (self.kingdee_customer_prefix or "").strip().strip(".")
        if not prefix:
            prefix = (self.env["sn.wsd.kingdee.client"].get_setting("customer_prefix")
                      or "").strip().strip(".")
        return prefix

    def _kingdee_allocate_number(self):
        """Next customer number of this partner's prefix.

        The account is the reference: the highest serial it already uses under
        the prefix is read first, then the serials Odoo holds, and the next one is
        taken. The width follows the account (09 -> two digits, 01.01 -> four),
        so a number never breaks the series the account has been using. A prefix
        whose serials are all taken is refused instead of growing a digit.
        """
        self.ensure_one()
        prefix = self._kingdee_customer_prefix()
        if not prefix:
            return False
        # One writer at a time per prefix: two customers created in parallel would
        # otherwise read the same highest serial and be numbered twice.
        self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (prefix,))
        client = self.env["sn.wsd.kingdee.client"]
        if self.company_id:
            client = client.with_company(self.company_id)
        numbers = []
        if client.is_enabled():
            try:
                numbers = client.bill_numbers(CUSTOMER_FORM_ID)
            except Exception as error:  # noqa: BLE001 - numbering must not block
                _logger.warning(
                    "Kingdee unreachable while numbering %s: %s",
                    self.display_name, error)
        highest, padding = client.number_series(
            CUSTOMER_FORM_ID, prefix, numbers=numbers)

        pattern = self._kingdee_like(prefix) + ".%"
        partners = self.with_context(active_test=False).search([
            "|", ("kingdee_number", "=like", pattern), ("ref", "=like", pattern)])
        head = prefix + "."
        padding = padding or 2
        local_codes = set()
        local = 0
        for partner in partners:
            # The reference of a supplier is a supplier code, which may start with
            # the same two digits as a customer prefix (09 is a customer group and
            # the 09 supplier group 委外加工): only the reference of a partner
            # without the supplier role belongs to the customer series.
            codes = [(partner.kingdee_number or "").strip()]
            if not partner._kingdee_roles(SUPPLIER_FORM_ID):
                codes.append((partner.ref or "").strip())
            for code in codes:
                if not code.startswith(head):
                    continue
                tail = code[len(head):]
                if "." in tail or not tail.isdigit() or tail.strip("9") == "":
                    continue
                if len(tail) != padding:
                    # A longer tail is another series of the account (a supplier
                    # code 09.716 is not the customer 09.71).
                    continue
                local_codes.add(code)
                local = max(local, int(tail))
        highest = max(highest, local)
        limit = 10 ** padding - 1
        taken = set(numbers) | local_codes
        serial = highest + 1
        while True:
            if serial > limit:
                raise UserError(_(
                    "The customer prefix %(prefix)s is full: its %(count)s serials "
                    "are taken. Number this customer under another prefix.",
                    prefix=prefix, count=limit))
            number = "%s%s" % (head, str(serial).zfill(padding))
            if number not in taken:
                return number
            serial += 1

    @api.model
    def _kingdee_like(self, value):
        """Escape the LIKE wildcards of a literal prefix."""
        value = value.replace("\\", "\\\\")
        value = value.replace("%", "\\%")
        return value.replace("_", "\\_")

    @api.model
    def _assign_supplier_codes(self, vals_list):
        """Move the group counter to the account series before the code renders.

        ``sn_wsd_partner`` renders ``<group code>.<serial>`` from its counter.
        The account may already hold serials Odoo never saw (a supplier created in
        Kingdee after the last import), so the counter is raised to the highest
        serial of the account first: the number given here continues the series
        instead of colliding with it.
        """
        for vals in vals_list:
            if vals.get("ref") or not vals.get("supplier_categ_id"):
                continue
            candidate = self.new(vals)
            rule = self.env["sn.code.rule"]._find_rule(candidate)
            if rule:
                self._kingdee_raise_supplier_counter(rule, candidate)
        return super()._assign_supplier_codes(vals_list)

    @api.model
    def _kingdee_raise_supplier_counter(self, rule, candidate):
        """Raise the counter of the candidate's group to the account series."""
        seed = self.env["sn.supplier.code.seed"]
        segment = seed._supplier_seq_segment(rule)
        if not segment:
            return
        group = candidate.supplier_categ_id
        code = (group.code or "").strip() if group else ""
        if not code:
            return
        client = self.env["sn.wsd.kingdee.client"]
        if candidate.company_id:
            client = client.with_company(candidate.company_id)
        numbers = []
        if client.is_enabled():
            try:
                numbers = client.bill_numbers(SUPPLIER_FORM_ID)
            except Exception as error:  # noqa: BLE001 - numbering must not block
                _logger.warning(
                    "Kingdee unreachable while numbering supplier %s: %s",
                    candidate.name, error)
        account_max, _padding = client.number_series(
            SUPPLIER_FORM_ID, code, numbers=numbers)
        floor = max(account_max, seed.group_max_tail(rule, candidate))
        key = segment._sequence_key(candidate)
        # Written in SQL on purpose: the counter engine reads the value with a raw
        # ``UPDATE ... RETURNING`` and does not flush the ORM cache first, so an
        # ORM write here would stay in the cache and the engine would still read
        # the old row (giving a number another record already holds).
        self.env.cr.execute("""
            INSERT INTO sn_code_counter (segment_id, key, value)
            VALUES (%s, %s, %s)
            ON CONFLICT (segment_id, key)
            DO UPDATE SET value = GREATEST(sn_code_counter.value, EXCLUDED.value)
        """, (segment.id, key, floor))
        self.env["sn.code.counter"].invalidate_model(["value"])
        padding = max(segment.padding or 1, 1)
        limit = 10 ** padding - 1
        if floor >= limit:
            raise UserError(_(
                "The supplier group %(group)s is full: its %(count)s serials are "
                "taken. File this supplier under a sub-group.",
                group=group.display_name, count=limit))

    # ------------------------------------------------------------------
    # Roles and automatic push
    # ------------------------------------------------------------------
    def _kingdee_roles(self, form_id=None):
        """Kingdee objects this partner plays a role in.

        ``customer_rank`` / ``supplier_rank`` are the intent Odoo records (the two
        menus set them on create). A supplier group, or a link already
        established, settles the role as well. A plain contact plays none.
        """
        self.ensure_one()
        roles = set()
        if (self.kingdee_number or "").strip() or (self.customer_rank or 0) > 0:
            roles.add(CUSTOMER_FORM_ID)
        if ((self.kingdee_supplier_number or "").strip()
                or (self.supplier_rank or 0) > 0
                or getattr(self, "supplier_categ_id", False)):
            roles.add(SUPPLIER_FORM_ID)
        if form_id:
            return self._kingdee_form(form_id) in roles
        return roles

    def _kingdee_is_customer(self):
        """Whether the partner plays the customer role (see ``_kingdee_roles``)."""
        return CUSTOMER_FORM_ID in self._kingdee_roles()

    def _kingdee_watched_fields(self, form_id=None):
        """Fields whose change has to be sent to the object ``form_id``.

        They are the fields the payload reads: a write touching none of them
        changes nothing the account knows.
        """
        if self._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            return ("name", "ref", "street", "street2", "phone", "vat",
                    "supplier_categ_id", "kingdee_supplier_currency_number",
                    "kingdee_settle_type_id", "property_supplier_payment_term_id",
                    "bank_ids")
        return (
            "name", "ref", "street", "phone", "vat",
            "kingdee_currency_number", "kingdee_salesman_number",
            "kingdee_sales_dept_number",
            "sn_invoice_title", "sn_invoice_phone", "sn_invoice_address",
            "sn_invoice_bank_name", "sn_delivery_code", "sn_delivery_address",
            "bank_ids",
        )

    def write(self, vals):
        """Number a new role, and send the record again when a field changes."""
        result = super().write(vals)
        if self.env.context.get("sn_kingdee_syncing"):
            return result
        if any(field in vals for field in (
                "customer_rank", "supplier_rank", "supplier_categ_id")):
            self._kingdee_number_new_roles()
        for form_id in (CUSTOMER_FORM_ID, SUPPLIER_FORM_ID):
            records = self.filtered(lambda partner: partner._kingdee_roles(form_id))
            if not records:
                continue
            if any(field in vals for field in records._kingdee_watched_fields(form_id)):
                records._kingdee_auto_push_after_write(vals, form_id=form_id)
        return result

    def _kingdee_number_new_roles(self):
        """Number the partners that have just acquired a role, then send them."""
        if self.env.context.get("sn_kingdee_numbering"):
            # Filing the fallback group is a write of its own: it must not run the
            # numbering a second time (it would consume a serial and overwrite it).
            return
        records = self.with_context(sn_kingdee_numbering=True)
        for partner in records:
            roles = partner._kingdee_roles()
            if not roles:
                continue
            if not partner.company_id:
                partner.company_id = self.env.company.id
            if CUSTOMER_FORM_ID in roles and not (
                    partner.kingdee_number or "").strip():
                number = partner._kingdee_allocate_number()
                if number:
                    partner.kingdee_number = number
            if SUPPLIER_FORM_ID in roles and not (
                    partner.kingdee_supplier_number or "").strip():
                partner._kingdee_ensure_supplier_code()
        for form_id in (CUSTOMER_FORM_ID, SUPPLIER_FORM_ID):
            records.filtered(
                lambda partner: partner._kingdee_roles(form_id)
            )._kingdee_defer_save(form_id=form_id)

    # ------------------------------------------------------------------
    # Kingdee hooks
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Number of the partner in the object the run targets.

        A customer is identified by its customer number and a vendor by its supplier
        number; both fall back to the partner reference, which is where the imported
        catalogues keep the number of either role.
        """
        self.ensure_one()
        if self._kingdee_active_form() == SUPPLIER_FORM_ID:
            return (self.kingdee_supplier_number or self.ref or "").strip()
        return (self.kingdee_number or self.ref or "").strip()

    def _kingdee_check_ready(self):
        """Refuse early when a field this account requires is not configured.

        The **platform** metadata marks only ``FName`` / ``FCreateOrgId`` /
        ``FTRADINGCURRID`` as mandatory, but the **account** metadata marks
        ``FSELLER`` (销售员) and ``FSALDEPTID`` (销售部门) as mandatory too — both
        are ``必录=Y`` in ``fields_master.csv`` (the account-first master index),
        and the account rejects a customer without them. The two sources disagree
        on this form, so read the master index rather than the registration tree;
        checking it here shows an actionable message instead of the Kingdee one.
        """
        self.ensure_one()
        if self._kingdee_active_form() == SUPPLIER_FORM_ID:
            # A vendor carries no salesman and no sales department.
            return
        client = self.env["sn.wsd.kingdee.client"]
        missing = []
        if not self._kingdee_salesman(client):
            missing.append(_("Kingdee Salesman"))
        if not self._kingdee_sales_dept(client):
            missing.append(_("Kingdee Sales Department"))
        if missing:
            raise UserError(_(
                "Set these values in Settings (Kingdee) or on the partner before "
                "synchronizing: %s. This account refuses a customer without them."
            ) % ", ".join(missing))

    def _kingdee_salesman(self, client):
        return ((self.kingdee_salesman_number or "").strip()
                or client.get_setting("customer_salesman_number"))

    def _kingdee_sales_dept(self, client):
        return ((self.kingdee_sales_dept_number or "").strip()
                or client.get_setting("customer_sales_dept_number"))

    def _kingdee_save_record(self):
        """Save the contact, then leave it usable in the account.

        A draft master record cannot be picked on a sales or purchase document, so
        a contact saved by this module is submitted and audited (account switch
        ``auto_audit_contacts``, on by default). What to do next is read from the
        **account**, not from the local state: a record audited there and never
        read back carries no audit locally, and a Submit of an audited record is
        refused by Kingdee.
        """
        self.ensure_one()
        form = self._kingdee_active_form()
        result = super()._kingdee_save_record()
        client = self.env[CLIENT_MODEL]
        number = self._kingdee_number()
        if not number or not client.auto_audit_contacts():
            return result
        status = client.document_status(form, number)
        if status == "C":
            self._kingdee_mark_done("audited", _("Saved to Kingdee."), number=number)
            return result
        if status == "B":
            client.bill_action("Audit", form, numbers=[number], res_record=self)
        elif status:
            # A created, a draft or a record to re-audit: it still has to be
            # submitted before it can be audited.
            client.bill_action("Submit", form, numbers=[number], res_record=self)
            client.bill_action("Audit", form, numbers=[number], res_record=self)
        else:
            # The account did not answer a status: the save is what counts.
            return result
        self._kingdee_mark_done(
            "audited", _("Saved and audited in Kingdee."), number=number)
        return result

    def _kingdee_payload(self, client):
        """Return the Save payload of the object the run targets."""
        self.ensure_one()
        if self._kingdee_active_form() == SUPPLIER_FORM_ID:
            return self._kingdee_supplier_payload(client)
        number = self._kingdee_number()
        currency = ((self.kingdee_currency_number or "").strip()
                    or client.get_setting("customer_currency_number"))
        payload = {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or "").strip() or number,
            "FTRADINGCURRID": {"FNumber": currency},
        }
        salesman = self._kingdee_salesman(client)
        if salesman:
            payload["FSELLER"] = {"FNumber": salesman}
        sales_dept = self._kingdee_sales_dept(client)
        if sales_dept:
            payload["FSALDEPTID"] = {"FNumber": sales_dept}
        # The invoicing and delivery block of the form is flat on the header
        # (T_BD_CUSTOMER_F / T_BD_CUSTOMER), so the same keys the import reads are
        # the keys the Save updates. The import mirrors them into Odoo, which makes
        # sending them back safe: an empty value here is an empty value there.
        for key, field_name in KINGDEE_CUSTOMER_TEXT_FIELDS:
            if field_name in self._fields:
                payload[key] = (self[field_name] or "").strip()
        # The communication address is the detailed address: street and the
        # second line carry one address on the form, and a value typed in the
        # second line alone must not leave the account empty.
        payload["FADDRESS"] = self._kingdee_detail_address()
        vat = (self.vat or "").strip() if "vat" in self._fields else ""
        if vat:
            # A tax number base_vat refused never reached the record, so only a
            # value Odoo really holds is sent; an empty one leaves the account's.
            payload["FTAXREGISTERCODE"] = vat
        # The invoicing account is always sent, empty included: removing the bank
        # account of a contact must empty the block, and the import mirrors the
        # account into ``bank_ids`` so an empty Odoo value is an empty one there.
        payload["FINVOICEBANKACCOUNT"] = self._kingdee_invoice_bank_account()
        master_id = (self.kingdee_master_id or "").strip()
        if master_id.isdigit():
            # An update is matched by the internal id of the account.
            payload["FCUSTID"] = int(master_id)
        return payload

    def _kingdee_invoice_bank_account(self):
        """Account number of the invoicing bank of the contact.

        The import stores it as a ``res.partner.bank`` of the contact, one per
        linked customer (the account keeps a single invoicing account), so the
        first one is what the invoicing block shows.
        """
        if "bank_ids" not in self._fields:
            return ""
        bank = self.bank_ids.filtered(lambda item: (item.acc_number or "").strip())[:1]
        return (bank.acc_number or "").strip() if bank else ""

    def _kingdee_supplier_payload(self, client):
        """Return the vendor Save payload.

        The account metadata marks ``FName``, ``FCreateOrgId``, ``FUseOrgId`` and the
        settlement currency of the finance block (``FFinanceInfo.FPayCurrencyId``) as
        mandatory. The group (``FGroup``) is what the number is taken under, the
        address and the tax number live in ``FBaseInfo`` / ``FFinanceInfo``, and the
        banks are entries (``FBankInfo``). The location block is left out: its fields
        are mandatory inside the entry only, and the account keeps its suppliers
        without one.
        """
        self.ensure_one()
        number = self._kingdee_number()
        currency = ((self.kingdee_supplier_currency_number or "").strip()
                    or client.get_setting("customer_currency_number")
                    or "PRE001")
        vat = (self.vat or "").strip() if "vat" in self._fields else ""
        payload = {
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or "").strip() or number,
            "FFinanceInfo": {"FPayCurrencyId": {"FNumber": currency}},
        }
        group = getattr(self, "supplier_categ_id", False)
        if group and (group.code or "").strip():
            payload["FGroup"] = {"FNumber": group.code.strip()}
        detail = self._kingdee_detail_address()
        base = {}
        if detail:
            base["FAddress"] = detail
        if vat:
            base["FSOCIALCRECODE"] = vat
            payload["FFinanceInfo"]["FTaxRegisterCode"] = vat
        if base:
            payload["FBaseInfo"] = base
        settle_type = getattr(self, "kingdee_settle_type_id", False)
        if settle_type and not settle_type.active:
            raise UserError(_(
                "The settlement method %(method)s is not audited in Kingdee: the "
                "account clears a reference to it. Pick another one on the contact.",
                method=settle_type.name))
        if settle_type and (settle_type.kingdee_number or "").strip():
            payload["FBusinessInfo"] = {
                "FSettleTypeId": {"FNumber": settle_type.kingdee_number.strip()},
            }
        pay_number = self._kingdee_pay_condition_number(
            getattr(self, "property_supplier_payment_term_id", False))
        if pay_number:
            payload["FFinanceInfo"]["FPayCondition"] = {"FNumber": pay_number}
        master_id = (self.kingdee_supplier_master_id or "").strip()
        if master_id.isdigit():
            payload["FSupplierId"] = int(master_id)
            location = self._kingdee_supplier_location(client, detail)
            if location:
                payload["FLocationInfo"] = [location]
        else:
            # The bank entries are sent when the supplier is created: a Save
            # without entry ids would append the same accounts again on update.
            banks = self._kingdee_supplier_banks()
            if banks:
                payload["FBankInfo"] = banks
            location = self._kingdee_supplier_location(client, detail)
            if location:
                payload["FLocationInfo"] = [location]
        return payload

    def _kingdee_detail_address(self):
        """Detailed address of the contact: the two lines of the form joined."""
        parts = []
        for field_name in ("street", "street2"):
            if field_name in self._fields:
                value = (self[field_name] or "").strip()
                if value:
                    parts.append(value)
        return " ".join(parts)

    def _kingdee_supplier_location(self, client, detail):
        """The organization entry of the vendor, filled from the contact.

        The entry of the account marks the name, the address, the mobile and the
        contact as mandatory, so the company itself is filed as its contact (its
        ``BD_CommonContact`` number is created once and stored on the partner).
        The name and the address follow the contact - the name is the company's,
        the address is its detailed address.

        An entry the account already holds keeps its identity: the one this module
        filed (its contact number is stored on the partner, no old contact and the
        company name) is updated in place, so a phone or an address edited here
        reaches it; an entry read from the account (a real contact person, a
        warehouse address) is never touched.
        """
        if not detail:
            return {}
        number = (self.kingdee_supplier_number or "").strip()
        if (self.kingdee_supplier_master_id or "").strip().isdigit():
            answer = client.view(SUPPLIER_FORM_ID, number=number, res_record=self)
            data = client.get_response_data(answer)
            locations = data.get("SupplierLocation") or []
            if locations:
                entry = locations[0]
                contact = entry.get("NEWCONTACTID") or {}
                contact_number = ""
                if isinstance(contact, dict):
                    contact_number = str(contact.get("Number") or "").strip()
                own = (self.kingdee_contact_number or "").strip()
                if contact_number and not own:
                    # The entry already exists (a first save that failed after
                    # the account call, or an entry typed in Kingdee): keep the
                    # contact number for the cleanup of a later delete.
                    self.with_context(sn_kingdee_syncing=True).write({
                        "kingdee_contact_number": contact_number,
                    })
                managed = (
                    own
                    and contact_number == own
                    and not entry.get("ContactId")
                    and (entry.get("Name") or "").strip() == (self.name or "").strip()
                )
                if managed:
                    # The entry was filed by this module: keep its mobile and
                    # address in step with the contact. An entry read from the
                    # account carries a real contact person (ContactId set) and is
                    # never touched.
                    return {
                        "FLocationId": entry.get("Id"),
                        "FLocName": (self.name or "").strip() or contact_number,
                        "FLocAddress": detail,
                        "FLocMobile": self._kingdee_contact_phone() or "-",
                        "FLocNewContact": {"FNumber": contact_number},
                        "FLocIsUsed": True,
                        "FIsDefaultSupply": True,
                    }
                return {}
        contact = (self.kingdee_contact_number or "").strip()
        if not contact:
            contact = self._kingdee_create_common_contact(client, detail)
        if not contact:
            return {}
        return {
            "FLocName": (self.name or "").strip() or contact,
            "FLocAddress": detail,
            "FLocMobile": self._kingdee_contact_phone() or "-",
            "FLocNewContact": {"FNumber": contact},
            "FLocIsUsed": True,
            "FIsDefaultSupply": True,
        }

    def _kingdee_create_common_contact(self, client, detail):
        """Create the contact the organization entry points at, once.

        ``BD_CommonContact`` numbers are assigned by the account (CXR000232); the
        number is stored on the partner so the next save reuses it instead of
        filing another contact. Its mobile is the phone of the contact.
        """
        phone = self._kingdee_contact_phone() or "-"
        payload = {
            "FName": (self.name or "").strip() or detail,
            "FCompanyType": "BD_Supplier",
            "FMobile": phone,
            "FBizLocation": (self.name or "").strip(),
            "FBizAddress": detail,
            "FIsDefaultConsignee": True,
        }
        answer = client.save(COMMON_CONTACT_FORM_ID, payload, res_record=self)
        result = client.get_result(answer)
        contact = str(result.get("Number") or "").strip() if result else ""
        if not contact:
            raise UserError(_(
                "Kingdee did not return the number of the contact created for %s.",
                self.display_name))
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_contact_number": contact,
        })
        return contact

    def _kingdee_supplier_banks(self):
        """The bank entries of the vendor, in the shape the account expects."""
        if "bank_ids" not in self._fields:
            return []
        rows = []
        for bank in self.bank_ids:
            account = (bank.acc_number or "").strip()
            if not account:
                continue
            row = {
                "FBankCode": account,
                "FBankHolder": (self.name or "").strip(),
            }
            bank_name = (bank.bank_id.name or "").strip() if bank.bank_id else ""
            if bank_name:
                row["FOpenBankName"] = bank_name
            rows.append(row)
        if rows:
            rows[0]["FIsDefault"] = True
        return rows

    def _kingdee_unlink_targets(self):
        """A partner may hold a customer record and a vendor record in the account."""
        self.ensure_one()
        targets = []
        if (self.kingdee_number or "").strip():
            targets.append((CUSTOMER_FORM_ID, self.kingdee_number, self.company_id))
        if (self.kingdee_supplier_number or "").strip():
            targets.append((SUPPLIER_FORM_ID, self.kingdee_supplier_number, self.company_id))
        return targets

    def _kingdee_delete_action(self, form_id):
        """Delete a customer Odoo created; forbid one the account already had.

        A record pushed by this module carries the internal id the account
        answered (``kingdee_master_id``), so removing it here removes what Odoo
        created. A record read from the account carries none: deleting it would
        erase a trail the account owns, so it is only disabled there and stays
        visible to the account's own audits.
        """
        form = self._kingdee_form(form_id)
        master_id = (self.kingdee_master_id if form == CUSTOMER_FORM_ID
                     else self.kingdee_supplier_master_id)
        return "Delete" if (master_id or "").strip() else "Forbid"

    @api.model
    def _kingdee_base_values(self, data, form_id=None):
        """Bind a contact created from the account to the company it comes from.

        A contact without company is reachable from every company, and the push of
        a company-less contact goes through the account of whichever company the
        caller runs in. The import therefore stamps the company of the account on
        the record it creates; an existing (possibly shared) record keeps its own.
        """
        values = super()._kingdee_base_values(data, form_id=form_id)
        if not self and "company_id" in self._fields:
            values["company_id"] = self.env.company.id
        return values

    @api.model
    def _kingdee_find_record(self, number, form_id=None, data=None):
        """Adopt an existing contact by its exact name when its number is new.

        The same company is a customer and a vendor of another one, and the
        account numbers the two roles independently: ``浙江国巨`` is customer
        03.11.03 here and vendor 01.013 there. Matching only the number would
        create a second contact with the same name, so a single exact name match
        in the company of the run is adopted into the role being imported. Two
        matches are refused instead of guessed.
        """
        record = super()._kingdee_find_record(number, form_id=form_id, data=data)
        if record:
            return record
        name = ((data or {}).get("FName") or "").strip()
        if not name:
            return record
        number_field = self._kingdee_field("number", form_id)
        candidates = self.with_context(active_test=False).search(
            self._kingdee_company_domain() + [("name", "=", name)])
        if len(candidates) > 1:
            # Prefer the record of the company being imported over a shared one,
            # and an active record over an archived one: the same name may be a
            # shared contact of the group and a record of the company.
            owned = candidates.filtered(
                lambda item: item.company_id == self.env.company)
            if len(owned) == 1:
                candidates = owned
            else:
                active = candidates.filtered("active")
                if len(active) == 1:
                    candidates = active
        if len(candidates) == 1 and not candidates[number_field]:
            return candidates
        if candidates:
            raise UserError(_(
                "The contact '%(name)s' already carries the Kingdee number "
                "%(linked)s: importing %(number)s would have to overwrite it. "
                "Link the account number on the right contact first (ids: %(ids)s)."
            ) % {
                "name": name,
                "number": number,
                "linked": candidates[number_field] or "-",
                "ids": ", ".join(str(item.id) for item in candidates),
            })
        return record

    @api.model
    def _kingdee_target_domain(self, form_id=None):
        """Partners one console row applies to: a vendor is not a customer.

        The old rule took every partner carrying a reference, which would have sent
        the 831 vendors to Kingdee as customers. The role is read from the Odoo rank
        (``account``) or from the link already established with that object.
        """
        form = self._kingdee_form(form_id)
        if form == SUPPLIER_FORM_ID:
            domain = [("kingdee_supplier_number", "!=", False)]
            if "supplier_rank" in self._fields:
                return ["|", ("supplier_rank", ">", 0)] + domain
            return domain
        domain = [("kingdee_number", "!=", False)]
        if "customer_rank" in self._fields:
            return ["|", ("customer_rank", ">", 0)] + domain
        return domain

    @api.model
    def _kingdee_import_extra_values(self, data, form_id=None):
        """Mark the role the imported partner plays in Odoo, and derive the rest.

        A partner read from BD_Supplier is a vendor: without the rank it would be a
        plain contact (invisible to a purchase order) and a later customer run would
        try to send it to Kingdee as a customer. Odoo only carries the two ranks when
        ``account`` is installed, so they are written only when they are there.

        A customer row also carries values that land on another Odoo object than the
        one of the same name (a currency, a payment term, a user) and a phone and an
        address that fall back to the invoicing block; see
        ``_kingdee_customer_values()``.
        """
        values = {}
        if self._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            if "supplier_rank" in self._fields:
                values["supplier_rank"] = max(self.supplier_rank or 0, 1)
            settle_type = self._kingdee_option(
                "sn.wsd.kingdee.settle.type", (data or {}).get("FSettleTypeId.FNumber"))
            if settle_type:
                values["kingdee_settle_type_id"] = settle_type.id
            term = self._kingdee_vendor_term(data)
            if term:
                values["property_supplier_payment_term_id"] = term.id
            group = self._kingdee_supplier_group(data)
            if group:
                values["supplier_categ_id"] = group.id
            address = self._kingdee_supplier_address(data)
            if address:
                values["street"] = address
            phone = self._kingdee_supplier_phone(data)
            if phone:
                values["phone"] = phone
            return values
        if "customer_rank" in self._fields:
            values["customer_rank"] = max(self.customer_rank or 0, 1)
        values.update(self._kingdee_customer_values(data))
        return values

    @api.model
    def _kingdee_option(self, model_name, number):
        """Record of a mirrored reference list standing for a Kingdee number."""
        number = (number or "").strip()
        if not number:
            return self.env[model_name].browse()
        return self.env[model_name].sudo().search(
            [("kingdee_number", "=", number)], limit=1)

    @api.model
    def _kingdee_supplier_group(self, data):
        """Odoo supplier group standing for the ``FGroup`` of a vendor row.

        The account groups its vendors by a two-level code (01, 10.002...), the
        same code ``sn.wsd.supplier.group`` carries, so the group is claimed by
        code first and by its exact name second. A group the account has and Odoo
        does not yet is created so the vendor can be filed under it.
        """
        code = ((data or {}).get("FGroup.FNumber") or "").strip()
        name = ((data or {}).get("FGroup.FName") or "").strip()
        Group = self.env["sn.wsd.supplier.group"].sudo().with_context(active_test=False)
        group = Group.browse()
        if code:
            group = Group.search([("code", "=", code)], limit=1)
        if not group and name:
            group = Group.search([("name", "=", name)], limit=1)
        if not group and code:
            group = Group.create({"code": code, "name": name or code})
        return group

    @api.model
    def _kingdee_supplier_address(self, data):
        """Detailed address of a vendor row: organization entry first, base info next."""
        for key in ("FLocAddress", "FAddress", "FRegisterAddress"):
            value = ((data or {}).get(key) or "").strip()
            if value:
                return value
        return ""

    @api.model
    def _kingdee_supplier_phone(self, data):
        """Phone of a vendor row: organization entry first, contact next."""
        for key in ("FLocTel", "FLocMobile", "FTel", "FMobile"):
            value = ((data or {}).get(key) or "").strip()
            if value:
                return value
        return ""

    @api.model
    def _kingdee_vendor_term(self, data):
        """Odoo payment term of the vendor condition a Kingdee row carries.

        The vendor payment terms of the contact is the only place the condition is
        chosen; the account list is not duplicated here. A term is claimed by the
        number stored on it, then by its exact name, and the number is written on
        it so the next run and the push find it. A condition without a term (the
        amount-based one) leaves the vendor payment terms empty.
        """
        number = ((data or {}).get("FPayCondition.FNumber") or "").strip()
        name = ((data or {}).get("FPayCondition.FName") or "").strip()
        Term = self.env["account.payment.term"].sudo()
        term = Term.browse()
        if number:
            term = Term.search([("kingdee_pay_condition_number", "=", number)], limit=1)
        if not term and name:
            term = Term.search([
                ("name", "=", name), ("kingdee_pay_condition_number", "=", False)],
                limit=1)
            if not term:
                term = Term.search([("name", "=", name)], limit=1)
        if term and number and not term.kingdee_pay_condition_number:
            term.write({"kingdee_pay_condition_number": number})
        return term

    def _kingdee_pay_condition_number(self, term):
        """Kingdee number of the payment condition an Odoo term stands for."""
        if not term:
            return ""
        number = (term.kingdee_pay_condition_number or "").strip()
        if number:
            return number
        name = (term.name or "").strip()
        if not name:
            return ""
        condition = self.env["sn.wsd.kingdee.pay.condition"].sudo().search(
            [("name", "=", name)], limit=1)
        if not condition:
            return ""
        term.sudo().write({"kingdee_pay_condition_number": condition.kingdee_number})
        return condition.kingdee_number

    def _kingdee_contact_phone(self):
        """Phone of the contact the account reads: the partner, then its people.

        The organization entry asks for a mobile; the phone of the contact is the
        value it stands for. A company whose own phone is empty falls back to the
        phone of its first person, which is the contact a buyer filled in.
        """
        phone = (self.phone or "").strip()
        if not phone and "mobile" in self._fields:
            phone = (self.mobile or "").strip()
        if phone:
            return phone
        person = self.child_ids.filtered(lambda item: not item.is_company)[:1]
        if person:
            return (person.phone or person.mobile or "").strip()
        return ""

    def _kingdee_customer_values(self, data):
        """Odoo values of a customer row that are not a straight field mapping.

        * the settlement currency is a ``res.currency`` claimed by ISO code;
        * the receivable condition is an ``account.payment.term`` claimed by the
          Kingdee number an administrator stores on it;
        * the salesman is an Odoo user claimed by name, and only when the partner
          has none yet (a hand-picked salesman is never overwritten);
        * the phone and the address fall back to the invoicing block: in this
          account FTEL / FADDRESS are mostly empty while FINVOICETEL /
          FINVOICEADDRESS carry the real value (349 customers read on 2026-11-25).
        """
        values = {}
        currency = self._kingdee_currency(data)
        if currency and "sn_settlement_currency_id" in self._fields:
            values["sn_settlement_currency_id"] = currency.id
        term = self._kingdee_payment_term(data)
        if term and "property_payment_term_id" in self._fields:
            values["property_payment_term_id"] = term.id
        salesman = self._kingdee_salesman_user(data)
        if salesman and "user_id" in self._fields and not self.user_id:
            values["user_id"] = salesman.id
        phone = (data or {}).get("FTEL") or (data or {}).get("FINVOICETEL")
        if phone:
            values["phone"] = phone
        address = (data or {}).get("FADDRESS") or (data or {}).get("FINVOICEADDRESS")
        if address:
            values["street"] = address
        return values

    def _kingdee_currency(self, data):
        """Odoo currency standing for the settlement currency of a row.

        The account numbers its currencies (PRE001 for 人民币) and Odoo names them
        by ISO code (CNY), and the two do not agree: the Kingdee number stored on
        an Odoo currency is whatever the currency run wrote, which is not the
        number this customer references. The ISO code (``FCODE``) is the value the
        two sides share, so it is what the currency is claimed by.
        """
        code = ((data or {}).get("FTRADINGCURRID.FCODE") or "").strip()
        if not code:
            return self.env["res.currency"].browse()
        return self.env["res.currency"].with_context(active_test=False).search(
            [("name", "=", code)], limit=1)

    def _kingdee_payment_term(self, data):
        """Odoo payment term standing for the receivable condition of a row.

        The condition is claimed by its **number** first and by its **name** second:
        this account keeps the seven expressible conditions as Odoo terms named
        exactly like the account ones (``票后1个月``, ``100%预收``…), and those terms
        carried no Kingdee number until the import touched them. A term claimed by
        name gets the number stored on it, so the next run finds it by number.

        A condition no term stands for leaves the field empty (the number and the
        name stay on ``sn_rec_condition_number`` / ``sn_rec_condition_name``); the
        ``Receivable Conditions`` run of the console creates the missing terms, and
        the amount-based condition the account also carries is left to the
        accountant because Odoo cannot express it.
        """
        number = ((data or {}).get("FRECCONDITIONID.FNumber") or "").strip()
        if not number:
            return self.env["account.payment.term"].browse()
        Term = self.env["account.payment.term"].sudo()
        term = Term.search([("kingdee_number", "=", number)], limit=1)
        if term:
            return term
        name = ((data or {}).get("FRECCONDITIONID.FName") or "").strip()
        if not name:
            return Term.browse()
        term = Term.search([("name", "=", name), ("kingdee_number", "=", False)], limit=1)
        if not term:
            term = Term.search([("name", "=", name)], limit=1)
        if term:
            term._kingdee_link_number(number)
        return term

    def _kingdee_salesman_user(self, data):
        """Odoo user the salesman of a row stands for, when the account has one.

        The account salesmen (BD_Saler) are not Odoo users: ``胡茜茜`` has no user
        account in this database. The name is the only value the two share, so it
        is what a user is claimed by; a customer whose salesman has no user keeps
        the Kingdee number and name the mapping already stores.
        """
        name = ((data or {}).get("FSELLER.FName") or "").strip()
        if not name:
            return self.env["res.users"].browse()
        return self.env["res.users"].with_context(active_test=False).search(
            [("name", "=", name)], limit=1)

    def _kingdee_import_done(self, data, form_id=None):
        """Store what a row carries beside the contact itself.

        A customer's invoicing bank account and tax number, and a vendor's banks,
        contacts and tax number, land on other records or go through a validation
        (``base_vat`` refuses a format it does not know): they cannot travel in the
        values written on the contact without risking the whole row, so they run
        once the contact exists.
        """
        form = self._kingdee_form(form_id)
        if form == CUSTOMER_FORM_ID:
            self._kingdee_store_invoice_bank(data)
            self._kingdee_store_vat(data, form_id=form)
        elif form == SUPPLIER_FORM_ID:
            self._kingdee_store_supplier_banks(data)
            self._kingdee_store_supplier_contacts(data)
            self._kingdee_store_vat(data, form_id=form)

    def _kingdee_store_invoice_bank(self, data):
        """Link the invoicing bank account of the row to the contact.

        The number identifies the account inside the contact (Odoo keeps
        ``sanitized_acc_number`` unique per partner), which makes a second run
        update the same record instead of adding another one. The bank name the
        account carries is the branch the customer banks at, while ``res.bank``
        holds the bank itself: only an exact match is claimed and no bank is
        created, otherwise every customer branch would become a bank.
        """
        account = ((data or {}).get("FINVOICEBANKACCOUNT") or "").strip()
        if not account:
            return
        bank_name = ((data or {}).get("FINVOICEBANKNAME") or "").strip()
        Bank = self.env["res.partner.bank"].with_context(
            sn_skip_supplier_finance_check=True).sudo()
        existing = Bank.search([
            ("partner_id", "=", self.id),
            ("acc_number", "=", account),
        ], limit=1)
        bank = (self.env["res.bank"].search([("name", "=", bank_name)], limit=1)
                if bank_name else self.env["res.bank"].browse())
        if existing:
            if bank and existing.bank_id != bank:
                existing.write({"bank_id": bank.id})
            return
        Bank.create({
            "partner_id": self.id,
            "acc_number": account,
            "bank_id": bank.id if bank else False,
        })

    def _kingdee_store_supplier_banks(self, data):
        """Link the bank accounts of a vendor row to the contact.

        The account number is the identity inside the partner (one bank account
        per partner and number), so a second run updates the same record. The
        branch name is the free text ``FOpenBankName``: only a ``res.bank`` of the
        exact same name is claimed, none is created (same rule as a customer's
        invoicing bank).
        """
        rows = (data or {}).get("_kingdee_supplier_banks")
        if not rows:
            account = ((data or {}).get("FBankCode") or "").strip()
            if account:
                rows = [{
                    "FBankCode": account,
                    "FOpenBankName": (data or {}).get("FOpenBankName") or "",
                    "FBankHolder": (data or {}).get("FBankHolder") or "",
                }]
        if not rows:
            return
        BankAccount = self.env["res.partner.bank"].with_context(
            sn_skip_supplier_finance_check=True, sn_kingdee_syncing=True).sudo()
        Bank = self.env["res.bank"].sudo()
        for row in rows:
            account = ((row or {}).get("FBankCode") or "").strip()
            if not account:
                continue
            try:
                with self.env.cr.savepoint():
                    existing = BankAccount.search([
                        ("partner_id", "=", self.id),
                        ("acc_number", "=", account),
                    ], limit=1)
                    bank_name = ((row.get("FOpenBankName") or "").strip())
                    bank = (Bank.search([("name", "=", bank_name)], limit=1)
                            if bank_name else Bank.browse())
                    if existing:
                        if bank and existing.bank_id != bank:
                            existing.write({"bank_id": bank.id})
                        continue
                    BankAccount.create({
                        "partner_id": self.id,
                        "acc_number": account,
                        "bank_id": bank.id if bank else False,
                    })
            except Exception as err:  # noqa: BLE001 - reported, the row must be kept
                _logger.warning(
                    "Kingdee supplier bank %s refused for partner %s: %s",
                    account, self.id, err)

    def _kingdee_store_supplier_contacts(self, data):
        """Create or complete the child contacts a vendor row carries.

        A vendor contact of the account (``FSupplierContact``) is a person child
        of the vendor; its Kingdee contact number is kept in the child's
        reference so a second run finds the same child instead of adding another
        one. Values the account leaves empty do not clear what Odoo already holds.
        """
        rows = (data or {}).get("_kingdee_supplier_contacts")
        if not rows:
            name = ((data or {}).get("FContact") or "").strip()
            if name:
                rows = [{
                    "FContact": name,
                    "FContactNumber": (data or {}).get("FContactNumber") or "",
                    "FPost": (data or {}).get("FPost") or "",
                    "FTel": (data or {}).get("FTel") or "",
                    "FMobile": (data or {}).get("FMobile") or "",
                    "FEMail": (data or {}).get("FEMail") or "",
                }]
        if not rows:
            return
        Partner = self.env["res.partner"].with_context(
            sn_kingdee_syncing=True).sudo()
        for row in rows:
            name = ((row or {}).get("FContact") or "").strip()
            if not name:
                continue
            number = ((row.get("FContactNumber") or "").strip())
            try:
                with self.env.cr.savepoint():
                    domain = [("parent_id", "=", self.id), ("is_company", "=", False)]
                    contact = Partner.browse()
                    if number:
                        contact = Partner.search(domain + [("ref", "=", number)], limit=1)
                    if not contact:
                        contact = Partner.search(domain + [("name", "=", name)], limit=1)
                    values = {}
                    if number:
                        values["ref"] = number
                    phone = ((row.get("FTel") or "").strip()
                             or (row.get("FMobile") or "").strip())
                    if phone:
                        values["phone"] = phone
                    position = ((row.get("FPost") or "").strip())
                    if position:
                        values["function"] = position
                    email = ((row.get("FEMail") or "").strip())
                    if email:
                        values["email"] = email
                    if contact:
                        updates = {
                            key: value for key, value in values.items()
                            if (contact[key] or "") != value
                        }
                        if updates:
                            contact.write(updates)
                    else:
                        values.update({
                            "name": name,
                            "parent_id": self.id,
                            "is_company": False,
                        })
                        if self.company_id:
                            values["company_id"] = self.company_id.id
                        Partner.create(values)
            except Exception as err:  # noqa: BLE001 - reported, the row must be kept
                _logger.warning(
                    "Kingdee supplier contact %s refused for partner %s: %s",
                    name, self.id, err)

    def _kingdee_store_vat(self, data, form_id=None):
        """Store the tax number of the row, tolerating a format Odoo refuses.

        ``base_vat`` validates ``vat`` against the country format and raises for a
        number it does not know; a rejected number is reported and dropped rather
        than failing the record, whose other values have been written already.
        A vendor carries it as the finance block's tax register code, with the
        social credit code of the base info as fallback.
        """
        if self._kingdee_form(form_id) == SUPPLIER_FORM_ID:
            vat = ((data or {}).get("FTaxRegisterCode")
                   or (data or {}).get("FSOCIALCRECODE") or "").strip()
        else:
            vat = ((data or {}).get("FTAXREGISTERCODE") or "").strip()
        if not vat or "vat" not in self._fields:
            return
        try:
            with self.env.cr.savepoint():
                self.with_context(sn_kingdee_syncing=True).write({"vat": vat})
        except Exception as err:  # noqa: BLE001 - reported, the row must be kept
            _logger.warning(
                "Kingdee tax number %s refused for partner %s: %s", vat, self.id, err,
            )

    # ------------------------------------------------------------------
    # Synchronization entries (called by the sync console)
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_customers(self, filter_string="", limit=0, update_existing=True,
                                  create_missing=True, include_disabled=False,
                                  dry_run=False):
        """Read the Kingdee customers and create or update the matching partners."""
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            update_existing=update_existing,
            create_missing=create_missing,
            include_disabled=include_disabled,
            dry_run=dry_run,
            form_id=CUSTOMER_FORM_ID,
        )
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Customers"))

    @api.model
    def _kingdee_import_suppliers(self, filter_string="", limit=0, update_existing=True,
                                  create_missing=True, include_disabled=False,
                                  dry_run=False):
        """Read the Kingdee vendors and create or update the matching partners.

        Matching goes through ``kingdee_supplier_number`` first and the partner
        reference second, the same way a customer is matched, so an existing vendor
        list gets linked instead of duplicated.
        """
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            update_existing=update_existing,
            create_missing=create_missing,
            include_disabled=include_disabled,
            dry_run=dry_run,
            form_id=SUPPLIER_FORM_ID,
        )
        return self._kingdee_import_notification(
            summary, dry_run=dry_run, entity=_("Suppliers"))

    @api.model
    def _kingdee_push_customers(self, filter_string="", limit=0, dry_run=False):
        """Save the customers that can be identified and are not in sync yet.

        Only one batch is sent per call (see ``PUSH_BATCH_LIMIT``): this direction
        writes to the shared Kingdee account, so a click must stay bounded. Only the
        partners that **are** customers are taken, see ``_kingdee_target_domain()``.
        """
        partners = self.search(
            self._kingdee_target_domain(CUSTOMER_FORM_ID)
            + [("kingdee_sync_state", "in", KINGDEE_PENDING_STATES)],
            limit=limit or PUSH_BATCH_LIMIT, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s customer(s) to send.") % len(partners))
        if not partners:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every customer is already in sync."))
        return partners.action_kingdee_save()

    @api.model
    def _kingdee_push_suppliers(self, filter_string="", limit=0, dry_run=False):
        """Save the vendors that can be identified and are not in sync yet.

        Same rules as the customer run: one bounded batch per call, and only the
        partners that **are** vendors (see ``_kingdee_target_domain()``). The whole
        batch runs with the vendor object in the context, so the payload and the
        fields the result is written to are the vendor ones.
        """
        partners = self.search(
            self._kingdee_target_domain(SUPPLIER_FORM_ID)
            + [("kingdee_supplier_state", "in", KINGDEE_PENDING_STATES)],
            limit=limit or PUSH_BATCH_LIMIT, order="id")
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s vendor(s) to send.") % len(partners))
        if not partners:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every vendor is already in sync."))
        return partners.with_context(kingdee_form_id=SUPPLIER_FORM_ID).action_kingdee_save()


class SnSupplierCodeSeed(models.AbstractModel):
    """Read the supplier serials the account holds, not only the references.

    ``sn_wsd_partner`` seeds a group counter from the references on file. Imported
    suppliers keep their number there too, but a supplier pushed from Odoo may
    carry it only on ``kingdee_supplier_number`` (a dual role contact keeps its
    customer code on ``ref``), so both are read to find the largest serial.
    """

    _inherit = "sn.supplier.code.seed"

    @api.model
    def group_max_tail(self, rule, partner):
        max_tail = super().group_max_tail(rule, partner)
        group = partner.supplier_categ_id
        code = (group.code or "").strip() if group else ""
        if not code:
            return max_tail
        separator = rule.separator or ""
        prefix = "%s%s" % (code, separator)
        pattern = self._like_literal(prefix) + "%"
        numbers = self.env["res.partner"].sudo().search([
            ("kingdee_supplier_number", "=like", pattern),
        ]).mapped("kingdee_supplier_number")
        for number in numbers:
            number = (number or "").strip()
            if not number.startswith(prefix):
                continue
            tail = number[len(prefix):]
            if separator:
                tail = tail.split(separator)[0]
            if tail.isdigit():
                max_tail = max(max_tail, int(tail))
        return max_tail


class ResPartnerBank(models.Model):
    """A bank account of a contact is part of what the account reads.

    The invoicing block of a customer carries one bank account
    (``FINVOICEBANKACCOUNT``) and the bank entries of a vendor carry theirs, so a
    new or changed ``res.partner.bank`` has to send its contact again. The write is
    deferred like every other push: the account must never roll back a bank a user
    just added.
    """

    _inherit = "res.partner.bank"

    def _kingdee_sync_partner_bank(self, partners):
        if self.env.context.get("sn_kingdee_syncing"):
            return
        partners = partners.exists()
        for form_id in (CUSTOMER_FORM_ID, SUPPLIER_FORM_ID):
            records = partners.filtered(
                lambda partner: partner._kingdee_roles(form_id)
                and partner._kingdee_auto_push_enabled(form_id))
            if records:
                records._kingdee_defer_save(force=True, form_id=form_id)

    @api.model_create_multi
    def create(self, vals_list):
        banks = super().create(vals_list)
        self._kingdee_sync_partner_bank(banks.partner_id)
        return banks

    def write(self, vals):
        result = super().write(vals)
        self._kingdee_sync_partner_bank(self.partner_id)
        return result

    def unlink(self):
        partners = self.partner_id
        result = super().unlink()
        self._kingdee_sync_partner_bank(partners)
        return result
