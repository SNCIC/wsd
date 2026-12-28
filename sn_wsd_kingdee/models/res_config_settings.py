# -*- coding: utf-8 -*-

import logging

from odoo import _, fields, models

from .kingdee_client import CREDENTIAL_CHECK_FORM_ID, ROUTE_OPT_CTRL_CODE_SELECTION

_logger = logging.getLogger(__name__)


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    kingdee_enabled = fields.Boolean(
        string="Scheduled Material Refresh",
        config_parameter="sn_wsd_kingdee.enabled",
        help="Allow the scheduled action to refresh the materials already linked to Kingdee.",
    )
    kingdee_server_url = fields.Char(
        string="Server URL",
        config_parameter="sn_wsd_kingdee.server_url",
        help="Kingdee K/3 Cloud base URL, it must end with /k3cloud/.",
    )
    kingdee_acct_id = fields.Char(
        string="Account ID",
        config_parameter="sn_wsd_kingdee.acct_id",
        help="Data center identifier (AcctID) of the third party login authorization.",
    )
    kingdee_user_name = fields.Char(
        string="User Name",
        config_parameter="sn_wsd_kingdee.user_name",
        help="Kingdee user granted for the WebAPI calls.",
    )
    kingdee_app_id = fields.Char(
        string="App ID",
        config_parameter="sn_wsd_kingdee.app_id",
    )
    kingdee_app_secret = fields.Char(
        string="App Secret",
        config_parameter="sn_wsd_kingdee.app_secret",
        help="Stored unencrypted in the system parameters, keep it restricted to administrators.",
    )
    kingdee_lcid = fields.Integer(
        string="Locale ID",
        config_parameter="sn_wsd_kingdee.lcid",
        default=2052,
        help="Account locale, 2052 for Simplified Chinese.",
    )
    kingdee_org_num = fields.Integer(
        string="Organization Number",
        config_parameter="sn_wsd_kingdee.org_num",
        default=0,
        help="Organization number, only relevant when multi-organization is enabled.",
    )
    kingdee_connect_timeout = fields.Integer(
        string="Connection Timeout (s)",
        config_parameter="sn_wsd_kingdee.connect_timeout",
        default=120,
    )
    kingdee_request_timeout = fields.Integer(
        string="Request Timeout (s)",
        config_parameter="sn_wsd_kingdee.request_timeout",
        default=120,
    )
    kingdee_create_org_number = fields.Char(
        string="Create Organization",
        config_parameter="sn_wsd_kingdee.create_org_number",
        help="Organization number (FCreateOrgId) used when a material is created in Kingdee.",
    )
    kingdee_use_org_number = fields.Char(
        string="Use Organization",
        config_parameter="sn_wsd_kingdee.use_org_number",
        help="Organization number (FUseOrgId) of the material. Defaults to the create organization.",
    )
    kingdee_erp_cls_id = fields.Char(
        string="Material Type",
        config_parameter="sn_wsd_kingdee.erp_cls_id",
        help="Default Kingdee material type code (FErpClsID) applied to a material, e.g. "
             "2 for self-made or 3 for subcontract (values observed in this account). "
             "Each product can override it.",
    )
    kingdee_category_number = fields.Char(
        string="Material Category",
        config_parameter="sn_wsd_kingdee.category_number",
        help="Default Kingdee material category number (FCategoryID), e.g. CHLB05_SYS "
             "(产成品) or CHLB03_SYS (自制半成品). Each product can override it.",
    )
    kingdee_material_group = fields.Char(
        string="Material Group",
        config_parameter="sn_wsd_kingdee.material_group",
        help="Default Kingdee material group number (FMaterialGroup). When empty the field "
             "is not sent and Kingdee applies the default of the account.",
    )
    kingdee_unit_number = fields.Char(
        string="Material Unit",
        config_parameter="sn_wsd_kingdee.unit_number",
        help="Kingdee unit number (BD_UNIT, e.g. 001 or GE) applied to the base, store, "
             "purchase and sale unit fields of a material. It can be overridden on "
             "each product. Defaults to 001 when empty.",
    )

    kingdee_route_opt_ctrl_code = fields.Selection(
        ROUTE_OPT_CTRL_CODE_SELECTION,
        string="Process Route Control Code",
        default="OCC000003",
        config_parameter="sn_wsd_kingdee.route_opt_ctrl_code",
        help="Control code (FOptCtrlCodeId) written on the operation lines of a "
             "process route pushed to Kingdee. When set it overrides every pushed "
             "line; when empty an existing Kingdee line keeps its current code and "
             "a new line takes OCC000003 (Inspection Exempt + Report + Rework).",
    )
    kingdee_customer_currency_number = fields.Char(
        string="Customer Currency",
        config_parameter="sn_wsd_kingdee.customer_currency_number",
        help="Default Kingdee currency number (BD_Currency, e.g. PRE001) sent as the "
             "settlement currency (FTRADINGCURRID) of a customer. Each partner can "
             "override it. Defaults to PRE001 when empty.",
    )

    kingdee_customer_prefix = fields.Char(
        string="Customer Code Prefix",
        config_parameter="sn_wsd_kingdee.customer_prefix",
        help="Prefix of the number given to a new customer: 09 counts a customer on "
             "its own (09.59), 01.10 counts the customers of one provincial company "
             "(01.10.05). Each partner can override it. Defaults to 09 when empty.",
    )

    kingdee_customer_salesman_number = fields.Char(
        string="Customer Salesman",
        config_parameter="sn_wsd_kingdee.customer_salesman_number",
        help="Kingdee salesman number (BD_Saler) this account requires on a customer "
             "(FSELLER). Each partner can override it.",
    )
    kingdee_customer_sales_dept_number = fields.Char(
        string="Customer Sales Department",
        config_parameter="sn_wsd_kingdee.customer_sales_dept_number",
        help="Kingdee department number (BD_Department) this account requires on a "
             "customer (FSALDEPTID). Each partner can override it.",
    )
    sn_po_change_enabled = fields.Boolean(
        string="Purchase Order Change Orders",
        related="company_id.sn_po_change_enabled", readonly=False,
        help="Require confirmed purchase orders to be changed through a change "
             "order instead of editing their lines directly.",
    )
    sn_po_change_manual_effect = fields.Boolean(
        string="Make Purchase Order Changes Effective Manually",
        related="company_id.sn_po_change_manual_effect", readonly=False,
        help="Approval of a change order no longer makes it effective directly.",
    )

    def _kingdee_settings_config(self):
        """Return the credentials currently typed in the settings form."""
        self.ensure_one()
        return {
            "server_url": (self.kingdee_server_url or "").strip(),
            "acct_id": (self.kingdee_acct_id or "").strip(),
            "user_name": (self.kingdee_user_name or "").strip(),
            "app_id": (self.kingdee_app_id or "").strip(),
            "app_secret": (self.kingdee_app_secret or "").strip(),
            "lcid": self.kingdee_lcid or 2052,
            "org_num": self.kingdee_org_num or 0,
            "connect_timeout": self.kingdee_connect_timeout or 120,
            "request_timeout": self.kingdee_request_timeout or 120,
        }

    def action_kingdee_test_connection(self):
        """Check the WebAPI credentials without leaving the settings screen.

        The check runs a real business query: ``GetDataCenters`` is served without
        authentication, so it answers even when the app secret is wrong and
        cannot be used to prove the credentials.
        """
        self.ensure_one()
        client = self.env["sn.wsd.kingdee.client"]
        try:
            # The form values are used directly: the settings may not be saved yet.
            rows = client.test_connection(override=self._kingdee_settings_config())
        except Exception as err:  # noqa: BLE001 - surfaced to the user as a notification
            _logger.warning("Kingdee connection test failed: %s", err)
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "type": "danger",
                    "title": _("Kingdee"),
                    "message": str(err),
                    "sticky": True,
                },
            }

        count = len(rows) if isinstance(rows, (list, tuple)) else 0
        message = _(
            "Connection succeeded: the credentials were accepted by a %(form)s query "
            "(%(count)s row(s) read)."
        ) % {"form": CREDENTIAL_CHECK_FORM_ID, "count": count}
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("Kingdee"),
                "message": message,
                "sticky": False,
            },
        }

    def action_kingdee_clear_cache(self):
        """Drop the cached Kingdee sessions, e.g. after rotating the app secret."""
        self.ensure_one()
        self.env["sn.wsd.kingdee.client"].clear_sdk_cache()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("Kingdee"),
                "message": _("Cached Kingdee sessions cleared."),
                "sticky": False,
            },
        }
