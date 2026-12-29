# -*- coding: utf-8 -*-

import base64
import json
import logging
import os
import sys
import threading
import time

import requests

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

PARAM_PREFIX = "sn_wsd_kingdee"

# Master data defaults that belong to an account rather than to the database: two
# companies may push to two Kingdee accounts whose catalogues impose a different
# material type, unit, category or customer prefix.
ACCOUNT_SETTINGS = {
    "erp_cls_id": "default_erp_cls_id",
    "unit_number": "default_unit_number",
    "category_number": "default_category_number",
    "customer_currency_number": "default_currency_number",
    "customer_salesman_number": "default_salesman_number",
    "customer_sales_dept_number": "default_sales_dept_number",
    "customer_prefix": "default_customer_prefix",
    "route_opt_ctrl_code": "default_route_opt_ctrl_code",
}

# Process route line control codes of ENG_OptCtrlCode in the account
# (FOptCtrlCodeId). Kept here because the account, the settings screen and the
# route push all read the same list.
ROUTE_OPT_CTRL_CODE_SELECTION = [
    ("OCC000001", "Quality + Report + Rework"),
    ("OCC000002", "Inspection Exempt + Report"),
    ("OCC000003", "Inspection Exempt + Report + Rework"),
]


class KingdeeAuthenticationError(UserError):
    """The account refused the credentials.

    Its message claims the session was lost, which is misleading: with a valid
    session the server does not check the credentials at all, so the credentials
    themselves are wrong. Retrying the call cannot fix it, which is why the
    automatic push does not schedule a retry for this failure.
    """


class KingdeeConflictError(UserError):
    """The bill is locked by another session of the account.

    Kingdee guards an object it edits with a network lock held by one user for
    one operation: while a user has the bill open in the client, a WebAPI call
    on the same bill is refused though nothing is wrong with the payload. The
    lock clears on its own when the user closes the bill, so this failure is
    worth a retry and deserves a message saying so instead of the raw refusal.
    """


# Fragments of the network control refusal, in the two Chinese variants the
# account answers with (simplified and traditional): the bill is locked by the
# "modify" business operation of another session.
CONFLICT_MARKERS = ("冲突，请稍候再使用", "衝突，請稍候再使用")

# Every default of this integration lives here: Settings → Kingdee only has to
# store what differs from these values, and callers read them through
# ``get_material_setting()`` / ``get_unit_number()`` instead of keeping their own
# copy of a default (a default that exists twice drifts).
DEFAULTS = {
    # Connection
    "lcid": 2052,                     # locale, 2052 = 简体中文
    "org_num": 0,                     # 0 = single organization account
    "connect_timeout": 120,
    "request_timeout": 120,
    # Material defaults (Settings → Kingdee → Material Defaults)
    # Unit number applied to the unit fields of a material (base, store, purchase,
    # purchase price, sale, sale price and minimum issue unit): BD_UNIT, for
    # instance "001" for 只 or "GE" for 个.
    "unit_number": "001",
    "erp_cls_id": "2",                # FErpClsID, 2 = 自制（账套现有物料实测）
    "category_number": "CHLB05_SYS",  # FCategoryID, 物料类别 产成品
    "material_group": "",             # FMaterialGroup, empty = Kingdee default
    # Process route lines pushed to Kingdee (FOptCtrlCodeId, ENG_OptCtrlCode):
    # OCC000003 = Inspection Exempt + Report + Rework. An explicitly configured
    # account/Settings value overrides the code of every pushed line; while empty,
    # an existing Kingdee line keeps its current code and a new line takes this
    # default.
    "route_opt_ctrl_code": "OCC000003",
    # Customer defaults (BD_Customer)
    "customer_currency_number": "PRE001",  # FTRADINGCURRID, 结算币别 人民币
    # Prefix of a customer number, e.g. 09 (a customer counted on its own) or
    # 01.10 (the customers of one provincial company). A new customer is numbered
    # under it unless the partner carries another prefix.
    "customer_prefix": "09",
    # This account also requires a salesman and a sales department on a customer
    # although the metadata marks neither as mandatory (verified on 2026-10-13,
    # see docs/kingdee-接入SOP.md). They stay empty on purpose: they are account
    # data to be chosen, not guessed.
    "customer_salesman_number": "",        # FSELLER, 销售员 (BD_Saler)
    "customer_sales_dept_number": "",      # FSALDEPTID, 销售部门 (BD_Department)
}

# Kingdee business objects handled by the sync mixin. Each one gets its own
# mapping; see docs/kingdee-接入SOP.md for the procedure that produces it, and
# docs/基础资料同步清单.md for the master data of the account and their order.
CUSTOMER_FORM_ID = "BD_Customer"
SUPPLIER_FORM_ID = "BD_Supplier"
CURRENCY_FORM_ID = "BD_Currency"
DEPARTMENT_FORM_ID = "BD_Department"
UOM_FORM_ID = "BD_UNIT"
STOCK_FORM_ID = "BD_STOCK"
# Bin dimensions of a warehouse (BD_FLEXVALUESDETAIL): a flex id identifies one
# combination of dimension values, while a Save payload names each dimension.
STOCK_FLEX_FORM_ID = "BD_FLEXVALUESDETAIL"
STOCK_FLEX_DIMENSIONS = (
    "FF100002", "FF100003", "FF100009", "FF100010",
    "FF100011", "FF100012", "FF100013", "FF100014",
)
BATCH_FORM_ID = "BD_BatchMainFile"
EMPLOYEE_FORM_ID = "BD_Empinfo"
JOB_FORM_ID = "HR_ORG_HRPOST"
BANK_FORM_ID = "BD_BANK"
REC_CONDITION_FORM_ID = "BD_RecCondition"
SETTLE_TYPE_FORM_ID = "BD_SETTLETYPE"
PAY_CONDITION_FORM_ID = "BD_PaymentCondition"
EXPENSE_FORM_ID = "BD_Expense"
COMMON_CONTACT_FORM_ID = "BD_CommonContact"

# Purchase prices. A price list (采购价目表) is the vendor price master file of the
# account: one document per supplier and per set of materials, with dated price
# versions. An adjustment (采购调价表) is the document that changes those prices and
# only touches the price list once it is audited **and** made effective.
PRICE_LIST_FORM_ID = "PUR_PriceCategory"
PRICE_ADJUST_FORM_ID = "PUR_PAT"

# Purchase order new change order (PUR_POXChange): the account enabled this
# change mode (254 audited and effective documents on 2026-12-28, no document of
# the legacy PUR_POChange). A change is a versioned document numbered
# ``<order number>_V001``; it carries the changed lines with their type (A add,
# B modify, C delete) and old values, and updates the purchase order when the
# operation ``TakeEffect`` makes it effective.
PURCHASE_ORDER_CHANGE_FORM_ID = "PUR_POXChange"

# ``FPaReason`` of an adjustment: assistant data of this account (group ``CGTJYY``),
# read on 2026-12-08. A plain Selection on the Odoo side, because the account keeps
# these three values as a closed list rather than as a record to create.
PRICE_ADJUST_REASONS = [
    ("TJYY01_SYS", "Regular Price Inquiry"),
    ("TJYY02_SYS", "New Product Price Inquiry"),
    ("TJYY03_SYS", "Temporary Price Inquiry"),
]

# Kingdee business object used for materials (basic data). It doubles as the
# cheapest object to prove the credentials with: ``GetDataCenters`` is served
# without authentication (it answers even with a wrong app secret), so it cannot
# be used to test a connection.
MATERIAL_FORM_ID = "BD_MATERIAL"
CREDENTIAL_CHECK_FORM_ID = MATERIAL_FORM_ID
CREDENTIAL_CHECK_FIELD = "FNumber"

# Kingdee caps a single query at 2000 rows.
MAX_BILL_QUERY_PAGE_SIZE = 2000

# An AttachmentUpload call carries base64 content: 1 MiB leaves room for the JSON
# wrapper and matches the chunking the account documents for large attachments.
ATTACHMENT_CHUNK_SIZE = 1024 * 1024

# The Kingdee WebAPI SDK ships as a local wheel inside this module (it is not
# published on PyPI):
#   <this module>/SDK_Python3.0_V8.2.0/python_sdk_v8.2.0/kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl
# It is imported lazily so this module stays installable and configurable before
# the wheel is deployed on the server. Note the wheel's distribution name
# (kingdee.cdp.webapi.sdk) differs from the package it installs
# (k3cloud_webapi_sdk), so `pip show` is not a valid check.
SDK_WHEEL_RELATIVE_PATH = (
    "SDK_Python3.0_V8.2.0/python_sdk_v8.2.0/"
    "kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl"
)
MODULE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sdk_wheel_path():
    """Absolute path of the wheel shipped with this module."""
    return os.path.normpath(os.path.join(MODULE_ROOT, SDK_WHEEL_RELATIVE_PATH))


def sdk_install_hint():
    """Copy-pasteable install command for the interpreter that runs Odoo.

    Installing into another environment is the usual reason for the missing
    SDK, so the hint names ``sys.executable`` and the wheel of this module
    instead of a relative path that only makes sense on a developer machine.
    """
    executable = '"%s"' % sys.executable
    wheel = sdk_wheel_path()
    if os.path.isfile(wheel):
        return '%s -m pip install "%s"' % (executable, wheel)
    return '%s -m pip install <path to %s>  (the wheel is normally shipped in %s)' % (
        executable, os.path.basename(SDK_WHEEL_RELATIVE_PATH), MODULE_ROOT,
    )

REQUIRED_CONFIG = (
    ("server_url", "Server URL"),
    ("acct_id", "Account ID"),
    ("user_name", "User Name"),
    ("app_id", "App ID"),
    ("app_secret", "App Secret"),
)

# A Kingdee session (session cookie) belongs to one set of credentials, so SDK
# instances are cached per credential tuple. The lock protects the cache because
# Odoo serves requests from several threads.
_SDK_CACHE = {}
_SDK_CACHE_LOCK = threading.Lock()

# Payloads stored on the sync log are truncated to keep the table reasonable.
LOG_PAYLOAD_LIMIT = 20000


class SnWsdKingdeeClient(models.AbstractModel):
    """Thin, logged wrapper around the Kingdee ``k3cloud_webapi_sdk`` client."""

    _name = "sn.wsd.kingdee.client"
    _description = "Kingdee Cloud Galaxy WebAPI Client"

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def _get_param(self, key, default=None):
        # 20.0 only keeps the typed ir.config_parameter API: an unset key reads as
        # ``default`` (``""`` when none is given), as get_param returned False.
        return self.env["ir.config_parameter"].sudo().get_str(
            "%s.%s" % (PARAM_PREFIX, key), "" if default is None else default,
        )

    def _get_bool_param(self, key, default=False):
        return self.env["ir.config_parameter"].sudo().get_bool(
            "%s.%s" % (PARAM_PREFIX, key), default,
        )

    def _get_int_param(self, key, default=0):
        # get_int returns ``default`` for a missing or non-integer value (the
        # invalid one is logged by ir.config_parameter itself).
        return self.env["ir.config_parameter"].sudo().get_int(
            "%s.%s" % (PARAM_PREFIX, key), default,
        )

    def _get_account(self):
        """Kingdee account of the current company (empty when none is configured).

        The credentials of a data center live on ``sn.wsd.kingdee.account``; the
        system parameters are kept as the fallback of a database that was configured
        before the model existed, so an upgrade never disconnects an account.
        """
        return self.env["sn.wsd.kingdee.account"].sudo()._for_company(self.env.company)

    def _check_account(self):
        """Account of the current company, refusing an ambiguous one.

        Called before every call to the account: a company that is not bound to an
        account of a multi-account database must never borrow the credentials of
        another company, which is what writes one catalogue into the other.
        """
        return self.env["sn.wsd.kingdee.account"].sudo()._check_company(self.env.company)

    def is_enabled(self):
        """Whether the current company has an enabled Kingdee account to talk to."""
        accounts = self.env["sn.wsd.kingdee.account"].sudo()
        if accounts.search_count([("active", "=", True)]):
            account = self._get_account()
            return bool(account and account.sync_enabled)
        return self._get_bool_param("enabled")

    def get_default_org(self, kind):
        """Return the default organization number used to create/use a material.

        :param str kind: either ``create`` or ``use``
        """
        if kind not in ("create", "use"):
            raise ValueError("kind must be 'create' or 'use'")
        account = self._get_account()
        if account:
            value = (account._org_number(kind) or "").strip()
            if value:
                return value
        value = (self._get_param("%s_org_number" % kind) or "").strip()
        if kind == "use" and not value:
            value = (self._get_param("create_org_number") or "").strip()
        return value

    def get_unit_number(self):
        """Return the Kingdee unit number applied to a material's unit fields."""
        return self.get_setting("unit_number")

    def default_supplier_group(self):
        """Supplier group a supplier created without one is filed under.

        The account decides it (``sn.wsd.kingdee.account``), then the system
        parameter, then the ``99`` group the account keeps for its catch-all
        suppliers. Without a group the supplier code rule cannot render a number.
        """
        account = self._get_account()
        if account and account.default_supplier_group_id:
            return account.default_supplier_group_id
        code = (self._get_param("default_supplier_group") or "").strip() or "99"
        groups = self.env["sn.wsd.supplier.group"].sudo()
        if "code" not in groups._fields:
            return groups.browse()
        return groups.search([("code", "=", code)], limit=1)

    def auto_audit_contacts(self):
        """Whether a saved customer or vendor is submitted and audited."""
        account = self._get_account()
        if account:
            return bool(account.auto_audit_contacts)
        return True

    def get_setting(self, key, default=None):
        """Return a default of the integration (unit_number, erp_cls_id, ...).

        The value configured on the account of the current company wins, then the
        value configured in Settings, ``DEFAULTS`` is the fallback and an explicit
        ``default`` overrides both, so a caller never needs its own copy of a
        default and two accounts may impose different master data values.
        """
        account = self._get_account()
        if account:
            field_name = ACCOUNT_SETTINGS.get(key)
            if field_name:
                value = (account[field_name] or "").strip()
                if value:
                    return value
        value = (self._get_param(key) or "").strip()
        if value:
            return value
        if default is not None:
            return default
        return DEFAULTS.get(key, "")

    def get_configured_setting(self, key):
        """Return only the value explicitly configured for a setting.

        The account of the current company wins over Settings; an empty account
        field falls back to the system parameter. Nothing is returned when neither
        is set, which lets a caller distinguish an explicit choice from the
        built-in default of ``DEFAULTS``.
        """
        account = self._get_account()
        if account:
            field_name = ACCOUNT_SETTINGS.get(key)
            if field_name:
                value = (account[field_name] or "").strip()
                if value:
                    return value
        return (self._get_param(key) or "").strip()

    def _get_config(self, override=None):
        # The account of the company, never the one of another company: every call
        # goes through here, so this is where the binding is enforced.
        account = self._check_account()
        if account:
            config = account._to_config()
        else:
            config = {
                "server_url": (self._get_param("server_url") or "").strip(),
                "acct_id": (self._get_param("acct_id") or "").strip(),
                "user_name": (self._get_param("user_name") or "").strip(),
                "app_id": (self._get_param("app_id") or "").strip(),
                "app_secret": (self._get_param("app_secret") or "").strip(),
                "lcid": self._get_int_param("lcid", DEFAULTS["lcid"]) or DEFAULTS["lcid"],
                "org_num": self._get_int_param("org_num", DEFAULTS["org_num"]),
                "connect_timeout": (self._get_int_param(
                    "connect_timeout", DEFAULTS["connect_timeout"])
                    or DEFAULTS["connect_timeout"]),
                "request_timeout": (self._get_int_param(
                    "request_timeout", DEFAULTS["request_timeout"])
                    or DEFAULTS["request_timeout"]),
            }
        for key, value in (override or {}).items():
            if value not in (None, "", False):
                config[key] = value
        return config

    def _check_config(self, config):
        missing = [label for key, label in REQUIRED_CONFIG if not config.get(key)]
        if missing:
            raise UserError(
                _("Kingdee integration is not configured yet. Missing: %s") % ", ".join(missing)
            )
        return config

    # ------------------------------------------------------------------
    # SDK instance
    # ------------------------------------------------------------------
    def _get_sdk(self, override=None, force_refresh=False):
        try:
            from k3cloud_webapi_sdk.main import K3CloudApiSdk
        except ImportError as err:
            raise UserError(
                _(
                    "The Kingdee WebAPI SDK is not installed for the interpreter "
                    "running Odoo (%(error)s).\n"
                    "Install the wheel shipped with this module and restart Odoo:\n"
                    "%(hint)s"
                ) % {"error": err, "hint": sdk_install_hint()}
            ) from err

        config = self._check_config(self._get_config(override=override))
        cache_key = (
            config["server_url"], config["acct_id"], config["user_name"],
            config["app_id"], config["app_secret"], config["lcid"], config["org_num"],
        )
        with _SDK_CACHE_LOCK:
            sdk = None if force_refresh else _SDK_CACHE.get(cache_key)
            if sdk is None:
                sdk = K3CloudApiSdk(config["server_url"], timeout=config["request_timeout"])
                sdk.InitConfig(
                    config["acct_id"],
                    config["user_name"],
                    config["app_id"],
                    config["app_secret"],
                    config["server_url"],
                    lcid=config["lcid"],
                    org_num=config["org_num"],
                    connect_timeout=config["connect_timeout"],
                    request_timeout=config["request_timeout"],
                )
                if not sdk.initialize:
                    raise UserError(
                        _("The Kingdee SDK refused the configuration, please review the "
                          "credentials in Settings and check the server log.")
                    )
                _SDK_CACHE[cache_key] = sdk
            return sdk

    def clear_sdk_cache(self):
        """Drop every cached session, e.g. after the credentials were changed."""
        with _SDK_CACHE_LOCK:
            _SDK_CACHE.clear()

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _as_json(raw, api_name):
        """Decode the answer of the SDK.

        The SDK returns the response body as ``str``. On a few error paths it
        returns the exception instance instead of raising it, which is handled
        here so the caller always gets a usable error message.
        """
        if isinstance(raw, BaseException):
            raise UserError(_("Kingdee %(api)s failed: %(error)s") % {"api": api_name, "error": raw})
        if not isinstance(raw, str):
            raise UserError(
                _("Kingdee %(api)s returned an unexpected %(kind)s instead of a JSON string.")
                % {"api": api_name, "kind": type(raw).__name__}
            )
        text = raw.strip()
        if not text:
            raise UserError(_("Kingdee %(api)s returned an empty response.") % {"api": api_name})
        try:
            return json.loads(text)
        except ValueError:
            raise UserError(
                _("Kingdee %(api)s returned a non JSON response: %(body)s")
                % {"api": api_name, "body": text[:1000]}
            ) from None

    @staticmethod
    def _response_status(payload):
        """Return the ``ResponseStatus`` mapping of a dynamic form service answer.

        Most services answer ``{"Result": {"ResponseStatus": {...}}}``, a few put
        the flags directly under ``Result``. ``None`` is returned for the flat
        answers of the query services (``ExecuteBillQuery``, ``BillQuery``).
        """
        if not isinstance(payload, dict):
            return None
        result = payload.get("Result")
        if not isinstance(result, dict):
            return None
        status = result.get("ResponseStatus")
        if isinstance(status, dict):
            return status
        if "IsSuccess" in result:
            return result
        return None

    @staticmethod
    def _status_error(status):
        messages = []
        errors = status.get("Errors")
        if isinstance(errors, list):
            for error in errors:
                if not isinstance(error, dict):
                    continue
                message = error.get("Message") or error.get("FieldName") or ""
                if message:
                    messages.append(str(message))
        if not messages:
            messages.append(str(status.get("Message") or _("Unknown error")))
        return " | ".join(dict.fromkeys(messages))

    # ``MsgCode`` values that deserve a hint of their own. They are not in the
    # official documentation but are stable in practice: 1 = authentication
    # failed, 4 = the form does not exist, 8 = a required parameter is empty,
    # 9 = a field name does not exist.
    AUTH_MSG_CODE = "1"

    @classmethod
    def msg_code_hint(cls, msg_code, message=""):
        """Return an actionable hint for a Kingdee ``MsgCode`` (empty when unknown).

        The same code covers different situations: code 4 is returned both for an
        unknown form id and for a referenced base data number the account cannot
        resolve ("请选择价目表"), and code 8 is returned both for an empty required
        parameter and for a number that does not exist on a ``View``. The message
        tells the two apart, so the hint follows the answer instead of blaming the
        form id or an empty parameter.
        """
        code = str(msg_code or "").strip()
        text = str(message or "")
        missing_number = any(token in text for token in (
            "传递的编码值不存在", "编码值不存在"))
        if code == cls.AUTH_MSG_CODE:
            # The message of this failure claims the session was lost, which is
            # misleading: with a valid session the server does not check the
            # credentials at all, so the credentials themselves are wrong and
            # retrying or clearing the session never fixes it.
            return _("the credentials were refused, check App ID, App Secret and User Name "
                     "(retrying will not help)")
        if code == "4":
            if missing_number or "请选择价目表" in text or "数据不存在" in text:
                return _("Kingdee could not find the referenced number or record: "
                         "synchronize it before pushing this document")
            return _("the form or the referenced data does not exist in the account")
        if code == "8":
            if missing_number:
                return _("the number does not exist in Kingdee yet: push the record "
                         "before refreshing it")
            return _("a required parameter is empty")
        if code == "9":
            # Observed in two situations: an unknown field name, and a number that
            # does not exist (e.g. deleting a bill whose Save had failed).
            return _("Kingdee could not resolve the object or the field, check that the "
                     "number exists and that the field names are right")
        return ""

    @classmethod
    def is_authentication_error(cls, status):
        """Tell whether a failed answer is a credential problem (retrying is useless)."""
        return str((status or {}).get("MsgCode") or "").strip() == cls.AUTH_MSG_CODE

    @classmethod
    def is_conflict(cls, message):
        """Tell whether an error text is the network lock refusal of a bill."""
        return any(marker in (message or "") for marker in CONFLICT_MARKERS)

    @classmethod
    def _error_message(cls, status):
        """Error text of a failed call, enriched with the ``MsgCode`` hint."""
        message = cls._status_error(status)
        hint = cls.msg_code_hint(status.get("MsgCode"), message)
        return "%s (%s)" % (message, hint) if hint else message

    @classmethod
    def _check_success(cls, payload, api_name):
        status = cls._response_status(payload)
        if status is None:
            return payload
        is_success = status.get("IsSuccess")
        if is_success is None or is_success in (True, 1, "1", "true", "True"):
            return payload
        if cls.is_authentication_error(status):
            raise KingdeeAuthenticationError(
                _("Kingdee %(api)s failed: %(message)s")
                % {"api": api_name, "message": cls._error_message(status)}
            )
        message = cls._error_message(status)
        if cls.is_conflict(message):
            raise KingdeeConflictError(
                _("Kingdee %(api)s was refused because the record is being used in "
                  "another Kingdee session: close it there and retry in a moment. "
                  "(%(message)s)")
                % {"api": api_name, "message": message}
            )
        raise UserError(
            _("Kingdee %(api)s failed: %(message)s")
            % {"api": api_name, "message": message}
        )

    @staticmethod
    def get_result(payload):
        """Return the ``Result`` mapping of a dynamic form service answer."""
        if not isinstance(payload, dict):
            return {}
        result = payload.get("Result")
        return result if isinstance(result, dict) else {}

    @classmethod
    def get_response_data(cls, payload):
        """Return the record of a ``View`` answer.

        This account answers a ``View`` with the fields of the record directly under
        ``Result.Result``; other objects wrap them in a ``NeedReturnData`` list. Both
        shapes are accepted: reading only the wrapper made every read-back return
        nothing, which the audit of a document reported as "saved, but the read-back
        returned nothing" and left ``kingdee_verified_at`` empty.
        """
        inner = cls.get_result(payload).get("Result")
        if not isinstance(inner, dict):
            inner = cls.get_result(payload)
        data = inner.get("NeedReturnData")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        return inner if inner.get("Id") or inner.get("FBillNo") or inner.get("BillNo") else {}

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    @staticmethod
    def _dump(value, limit=LOG_PAYLOAD_LIMIT):
        if value in (None, False, ""):
            return False
        if isinstance(value, str):
            text = value
        else:
            try:
                text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
            except (TypeError, ValueError):
                text = str(value)
        if len(text) > limit:
            text = text[:limit] + "\n... (truncated)"
        return text

    def _create_log(self, env, api_name, form_id, direction, success, error, payload,
                    request_payload, duration_ms, res_record):
        # The account the call went to, so a log line answers "which data center"
        # and not only "which company was selected".
        account = env["sn.wsd.kingdee.account"].sudo()._for_company(env.company)
        vals = {
            "api_name": api_name,
            "form_id": form_id or False,
            "direction": direction,
            "state": "success" if success else "error",
            "error_message": error or False,
            "request_payload": self._dump(request_payload),
            "response_payload": self._dump(payload),
            "duration_ms": duration_ms,
            "user_id": self.env.uid,
            "company_id": self.env.company.id,
            "account_id": account.id or False,
        }
        if res_record:
            record = res_record[:1]
            vals["res_model"] = record._name
            vals["res_id"] = record.id
        # Written as superuser: the log is read only for an internal user, and a
        # push started from a document must not lose its trail. ``user_id`` keeps
        # the author of the call.
        env["sn.wsd.kingdee.sync.log"].sudo().create(vals)

    def _store_log(self, api_name, *, form_id=None, direction="out", success=True, error=None,
                   payload=None, request_payload=None, duration_ms=0, res_record=None,
                   force_new_cursor=False):
        """Store one call on the sync log.

        Failures are written through a dedicated cursor: the business error
        raised afterwards rolls the caller transaction back, and an error log
        that disappears with it would be useless.
        """
        if force_new_cursor:
            try:
                # The cursor context manager commits on a clean exit (odoo/orm/registry.py).
                with self.pool.cursor() as cr:
                    self._create_log(
                        self.env(cr=cr, su=True), api_name, form_id, direction, success,
                        error, payload, request_payload, duration_ms, res_record,
                    )
            except Exception:  # noqa: BLE001 - logging must never mask the original error
                _logger.exception("Unable to store the Kingdee sync log entry for %s", api_name)
            return
        try:
            self._create_log(
                self.env, api_name, form_id, direction, success, error, payload,
                request_payload, duration_ms, res_record,
            )
        except Exception:  # noqa: BLE001
            _logger.exception("Unable to store the Kingdee sync log entry for %s", api_name)

    # ------------------------------------------------------------------
    # Generic call
    # ------------------------------------------------------------------
    def _call(self, api_name, call, *, form_id=None, direction="out", res_record=None,
              request_payload=None, durable_success=False):
        """Run one WebAPI call, store it on the sync log and validate the answer."""
        started = time.monotonic()

        def elapsed():
            return int((time.monotonic() - started) * 1000)

        try:
            raw = call()
        except UserError as err:
            self._store_log(
                api_name, form_id=form_id, direction=direction, success=False,
                error=str(err.args[0]) if err.args else str(err),
                request_payload=request_payload, duration_ms=elapsed(),
                res_record=res_record, force_new_cursor=True,
            )
            raise
        except Exception as err:  # noqa: BLE001 - transport errors from requests/urllib3
            self._store_log(
                api_name, form_id=form_id, direction=direction, success=False, error=str(err),
                request_payload=request_payload, duration_ms=elapsed(),
                res_record=res_record, force_new_cursor=True,
            )
            raise UserError(
                _("Kingdee %(api)s request failed: %(error)s") % {"api": api_name, "error": err}
            ) from err

        try:
            payload = self._as_json(raw, api_name)
            self._check_success(payload, api_name)
        except UserError as err:
            self._store_log(
                api_name, form_id=form_id, direction=direction, success=False,
                error=str(err.args[0]) if err.args else str(err),
                request_payload=request_payload, duration_ms=elapsed(),
                res_record=res_record, force_new_cursor=True,
            )
            raise

        self._store_log(
            api_name, form_id=form_id, direction=direction, success=True, payload=payload,
            request_payload=request_payload, duration_ms=elapsed(), res_record=res_record,
            force_new_cursor=durable_success,
        )
        return payload

    # ------------------------------------------------------------------
    # Dynamic form services
    # ------------------------------------------------------------------
    def save(self, form_id, model, res_record=None, **options):
        """Create or update a bill. ``model`` holds the field values keyed by
        Kingdee field name, e.g. ``{"FNumber": "M001", "FName": "Bolt"}``."""
        payload = {
            "NeedUpDateFields": [],
            "NeedReturnFields": [],
            "IsDeleteEntry": "True",
            "SubSystemId": "",
            "IsVerifyBaseDataField": "False",
            "IsEntryBatchFill": "True",
            "ValidateFlag": "True",
            "NumberSearch": "True",
            "IsAutoAdjustField": "False",
            "InterationFlags": "",
            "IgnoreInterationFlag": "",
            "IsControlPrecision": "False",
            "Model": model,
        }
        payload.update(options)
        return self._call(
            "Save", lambda: self._get_sdk().Save(form_id, payload), form_id=form_id,
            res_record=res_record, request_payload=payload,
        )

    def push(self, source_form, source_id, entry_ids, rule, target_form, res_record,
             draft_when_save_fail=False):
        payload = {
            "Ids": str(source_id),
            "Numbers": [],
            "EntryIds": ",".join(map(str, entry_ids)),
            "RuleId": rule,
            "TargetFormId": target_form,
            "TargetBillTypeId": "",
            "TargetOrgId": 0,
            "IsEnableDefaultRule": "false",
            "IsDraftWhenSaveFail": "true" if draft_when_save_fail else "false",
            "CustomParams": {},
        }
        return self._call(
            "Push", lambda: self._get_sdk().Push(source_form, payload),
            form_id=source_form, res_record=res_record, request_payload=payload,
            durable_success=True,
        )

    def batch_save(self, form_id, models, res_record=None, **options):
        payload = {
            "NumberSearch": "True",
            "ValidateFlag": "True",
            "IsDeleteEntry": "True",
            "IsEntryBatchFill": "True",
            "NeedUpDateFields": [],
            "NeedReturnFields": [],
            "SubSystemId": "",
            "InterationFlags": "",
            "Model": models,
            "BatchCount": 0,
            "IsVerifyBaseDataField": "False",
            "IsAutoAdjustField": "False",
            "IgnoreInterationFlag": "False",
            "IsControlPrecision": "False",
            "ValidateRepeatJson": "False",
        }
        payload.update(options)
        return self._call(
            "BatchSave", lambda: self._get_sdk().BatchSave(form_id, payload), form_id=form_id,
            res_record=res_record, request_payload=payload,
        )

    def bill_action(self, api_name, form_id, numbers=None, ids=None, res_record=None):
        """Run a workflow action: Submit, Audit, UnAudit, Delete, Forbid, Enable,
        Cancel, Uncancel, BillClose or BillUnClose.

        ``Forbid`` (禁用) and ``Enable`` (反禁用) are business operations rather than
        workflow steps, and the account serves them through ``ExcuteOperation``: the
        same body, a different service (``Forbid``/``Enable`` are not methods of the
        SDK entry point, unlike ``Submit``/``Audit``/``UnAudit``/``Delete``).

        ``Effectitve`` is the same kind of operation and is served the same way. The
        spelling is the one the account itself publishes in its metadata (采购调价表
        operation 生效): it is a typo of the account, and "fixing" it here would make
        the call fail. ``TakeEffect`` is the effective operation of the purchase order
        new change order (``PUR_POXChange``), spelled that way in the account
        metadata.

        ``Cancel`` (void), ``Uncancel`` (un-void), ``BillClose`` (close the whole
        document) and ``BillUnClose`` (un-close it) are business operations of a
        document, not workflow steps either, and the SDK has no named method for
        them: they run through ``ExcuteOperation`` like ``Forbid``. The account
        publishes all four in the operations of ``PUR_PurchaseOrder``.

        ``CancelAssign`` (撤销) withdraws a submitted document that waits for its
        audit; it is a named method of the SDK like ``UnAudit``.
        """
        if api_name not in ("Submit", "Audit", "UnAudit", "Delete", "Forbid", "Enable",
                            "Effectitve", "TakeEffect", "Cancel", "Uncancel", "BillClose",
                            "BillUnClose", "CancelAssign"):
            raise ValueError("Unsupported bill action: %s" % api_name)
        payload = {
            "CreateOrgId": 0,
            "Numbers": numbers or [],
            "Ids": ids or "",
            "SelectedPostId": 0,
            "NetworkCtrl": "",
            "IgnoreInterationFlag": "",
        }
        if api_name in ("Forbid", "Enable", "Effectitve", "TakeEffect"):
            payload["PkEntryIds"] = []
            return self._call(
                api_name,
                lambda: self._get_sdk().ExcuteOperation(form_id, api_name, payload),
                form_id=form_id, res_record=res_record, request_payload=payload,
            )
        if api_name in ("Cancel", "Uncancel", "BillClose", "BillUnClose"):
            return self._call(
                api_name,
                lambda: self._get_sdk().ExcuteOperation(form_id, api_name, payload),
                form_id=form_id, res_record=res_record, request_payload=payload,
            )
        if api_name == "Audit":
            payload["IsVerifyProcInst"] = ""
        return self._call(
            api_name, lambda: getattr(self._get_sdk(), api_name)(form_id, payload),
            form_id=form_id, res_record=res_record, request_payload=payload,
        )

    def execute_operation(self, form_id, operation, numbers=None, ids=None,
                          pk_entry_ids=None, res_record=None):
        """Run a business operation of a form (``ExcuteOperation``).

        ``operation`` is the operation number published by the form metadata
        (``ToStart``, ``ToRelease``, ``UnDoToRelease``, ...). ``pk_entry_ids``
        carries the bill and entry correspondence Kingdee requires for the
        operations that act on entries:
        ``[{"Id": "<bill id>", "EntryIds": "<entry id>,<entry id>"}]``.
        """
        payload = {
            "CreateOrgId": 0,
            "Numbers": numbers or [],
            "Ids": ids or "",
            "SelectedPostId": 0,
            "NetworkCtrl": "",
            "IgnoreInterationFlag": "",
            "PkEntryIds": pk_entry_ids or [],
        }
        return self._call(
            operation,
            lambda: self._get_sdk().ExcuteOperation(form_id, operation, payload),
            form_id=form_id, res_record=res_record, request_payload=payload,
        )

    def view(self, form_id, number=None, record_id=None, create_org_id=0, is_sort_by_seq="false",
             res_record=None):
        """Read one bill back.

        :param res_record: record the read-back is logged against, so the sync
            log of a "Refresh from Kingdee" points at the record it refreshed.
        """
        payload = {
            "CreateOrgId": create_org_id,
            "Number": number or "",
            "Id": record_id or "",
            "IsSortBySeq": is_sort_by_seq,
        }
        return self._call(
            "View", lambda: self._get_sdk().View(form_id, payload), form_id=form_id,
            direction="in", res_record=res_record, request_payload=payload,
        )

    # ------------------------------------------------------------------
    # File service (the picture of a material)
    # ------------------------------------------------------------------
    def file_service_token(self):
        """Token the file service of the account validates, or empty.

        The WebAPI authenticates a call with the App ID and its signature, but the
        file service does not read those headers: it validates ``Context.UserToken``,
        which only a login with the **user password** returns. The password is
        therefore needed for the file service alone; an account without one keeps
        working for every other call.
        """
        account = self._get_account()
        if not account or not account.sync_enabled:
            return ""
        password = (account.login_password or "").strip() if account else ""
        if not password:
            return ""
        url = (account.server_url or "").rstrip("/") + (
            "/Kingdee.BOS.WebApi.ServicesStub.AuthService.ValidateUser.common.kdsvc")
        body = {"parameters": [account.acct_id, account.user_name, password,
                               account.lcid or 2052]}
        timeout = self._get_int_param("request_timeout") or 30
        try:
            response = requests.post(url, json=body, timeout=timeout)
            data = response.json()
        except (requests.RequestException, ValueError) as err:
            raise UserError(_(
                "Kingdee login for the file service failed: %(error)s",
            ) % {"error": err}) from err
        if int(data.get("LoginResultType") or 0) != 1:
            raise UserError(_(
                "Kingdee refused the login of %(user)s for the file service: %(message)s",
            ) % {"user": account.user_name, "message": data.get("Message") or ""})
        return ((data.get("Context") or {}).get("UserToken") or "").strip()

    def upload_file(self, filename, data, form_id=None, res_record=None):
        """Upload a file to the file service; return the id the account keeps.

        The picture column of the account (图片(文件服务器)) stores that id, so the
        picture is uploaded first and the material then points at it.
        """
        token = self.file_service_token()
        if not token:
            return ""
        account = self._get_account()
        base = (account.server_url or "").rstrip("/")
        url = base + "/FileUpLoadServices/FileService.svc/upload2attachment/"
        params = {"fileName": filename, "fileId": "", "last": "true",
                  "dbid": account.acct_id, "token": token}
        request_payload = {"fileName": filename, "size": len(data)}
        started = time.monotonic()

        def elapsed():
            return int((time.monotonic() - started) * 1000)

        try:
            response = requests.post(url, params=params, data=data, timeout=120)
            payload = response.json().get("Upload2AttachmentResult") or {}
        except (requests.RequestException, ValueError) as err:
            self._store_log(
                "UploadFile", form_id=form_id, direction="out", success=False,
                error=str(err), request_payload=request_payload, duration_ms=elapsed(),
                res_record=res_record, force_new_cursor=True,
            )
            raise UserError(_(
                "Kingdee file upload failed: %(error)s",
            ) % {"error": err}) from err
        if not payload.get("Success"):
            message = payload.get("Message") or ""
            self._store_log(
                "UploadFile", form_id=form_id, direction="out", success=False,
                error=message, request_payload=request_payload, duration_ms=elapsed(),
                res_record=res_record,
            )
            raise UserError(_(
                "Kingdee refused the file %(name)s: %(message)s",
            ) % {"name": filename, "message": message})
        file_id = (payload.get("FileId") or "").strip()
        self._store_log(
            "UploadFile", form_id=form_id, direction="out", success=True,
            payload={"FileId": file_id, "FileName": filename, "FileSize": len(data)},
            request_payload=request_payload, duration_ms=elapsed(), res_record=res_record,
        )
        return file_id

    def upload_bill_attachment(self, form_id, inter_id, bill_no, filename, data,
                               res_record=None, chunk_size=ATTACHMENT_CHUNK_SIZE):
        """Upload a bill header attachment and bind it to a Kingdee document.

        The new ``AttachmentUpload`` service joins the file and the bill in one
        call (the older file service ``upload_file`` only returns a file id for
        a field such as the material picture). The response carries the file id
        used by a later download or chunk and the attachment internal id.

        A file larger than the chunk size is sent in several parts: the first
        part carries no ``FileId``, the following parts reuse the id returned by
        the first part, and only the last part sets ``IsLast``. The account is
        not idempotent here: uploading the same content twice creates two
        attachments under the same name, so callers keep a ledger of what was
        sent (``sn.wsd.kingdee.attachment``).
        """
        if not data:
            return "", None
        data = bytes(data)
        filename = (filename or "attachment").replace("/", "-").replace("\\", "-")
        chunk_size = max(int(chunk_size or ATTACHMENT_CHUNK_SIZE), 1)
        file_id = ""
        attachment_id = None
        result = {}
        for start in range(0, len(data), chunk_size):
            chunk = data[start:start + chunk_size]
            payload = {
                "FileName": filename,
                "FormId": form_id,
                "InterId": str(inter_id),
                "BillNO": bill_no,
                "AliasFileName": filename,
                "IsLast": start + len(chunk) >= len(data),
                "SendByte": base64.b64encode(chunk).decode("ascii"),
            }
            if file_id:
                payload["FileId"] = file_id
            answer = self._call(
                "AttachmentUpload",
                lambda payload=payload: self._get_sdk().AttachmentUpload(payload),
                form_id=form_id, res_record=res_record,
                request_payload={
                    "FileName": filename,
                    "FormId": form_id,
                    "InterId": str(inter_id),
                    "BillNO": bill_no,
                    "IsLast": payload["IsLast"],
                    "FileSize": len(chunk),
                },
            )
            result = self.get_result(answer)
            file_id = (result.get("FileId") or file_id or "").strip()
            entities = ((result.get("ResponseStatus") or {}).get("SuccessEntitys") or [])
            if entities and isinstance(entities[0], dict):
                attachment_id = entities[0].get("Id") or attachment_id
        return file_id, attachment_id

    def execute_bill_query(self, form_id, field_keys, filter_string="", order_string="",
                           top_row_count=0, start_row=0, limit=MAX_BILL_QUERY_PAGE_SIZE,
                           sub_system_id="", override=None):
        """One query page, as positional rows (ordered like ``field_keys``).

        ``TopRowCount`` is an **absolute terminating row number**, not a page
        size: for the second page it must be ``start_row + limit``. Prefer
        :meth:`iter_bill_query`, which pages the correct way.

        :param dict override: credentials used instead of the stored settings.
        """
        payload = self._bill_query_payload(
            form_id, field_keys, filter_string, order_string, top_row_count, start_row,
            limit, sub_system_id,
        )
        return self._call(
            "ExecuteBillQuery",
            lambda: self._get_sdk(override=override).ExecuteBillQuery(payload),
            form_id=form_id, direction="in", request_payload=payload,
        )

    def bill_query(self, form_id, field_keys, filter_string="", order_string="",
                   top_row_count=0, start_row=0, limit=MAX_BILL_QUERY_PAGE_SIZE,
                   sub_system_id="", override=None):
        """One query page, rows as mappings (field names included)."""
        payload = self._bill_query_payload(
            form_id, field_keys, filter_string, order_string, top_row_count, start_row,
            limit, sub_system_id,
        )
        return self._call(
            "BillQuery", lambda: self._get_sdk(override=override).BillQuery(payload),
            form_id=form_id, direction="in", request_payload=payload,
        )

    @staticmethod
    def _bill_query_payload(form_id, field_keys, filter_string, order_string,
                            top_row_count, start_row, limit, sub_system_id):
        return {
            "FormId": form_id,
            "FieldKeys": field_keys,
            "FilterString": filter_string,
            "OrderString": order_string,
            "TopRowCount": top_row_count,
            "StartRow": start_row,
            "Limit": limit,
            "SubSystemId": sub_system_id,
        }

    @staticmethod
    def query_rows(payload, field_keys=""):
        """Normalise a query answer into a list of mappings.

        ``BillQuery`` answers with mappings, ``ExecuteBillQuery`` with positional
        rows; both are accepted, positional rows are named with ``field_keys``.
        """
        if isinstance(payload, list):
            raw = payload
        elif isinstance(payload, dict):
            raw = payload.get("Result") or []
        else:
            raw = []
        if not isinstance(raw, list):
            raw = []
        keys = [key.strip() for key in (field_keys or "").split(",") if key.strip()]
        rows = []
        for row in raw:
            if isinstance(row, dict):
                rows.append(row)
            elif isinstance(row, list) and keys:
                rows.append(dict(zip(keys, row)))
            else:
                rows.append({"value": row})
        return rows

    def iter_bill_query(self, form_id, field_keys, filter_string="", order_string="",
                        page_size=MAX_BILL_QUERY_PAGE_SIZE, sub_system_id="", override=None):
        """Yield every row of a query, paging the way Kingdee expects.

        ``StartRow`` is the offset and ``TopRowCount`` grows with it — it is an
        absolute end row, not a page size, which is the trap that makes every
        page after the first one come back wrong.
        """
        try:
            size = int(page_size or MAX_BILL_QUERY_PAGE_SIZE)
        except (TypeError, ValueError):
            size = MAX_BILL_QUERY_PAGE_SIZE
        size = max(1, min(size, MAX_BILL_QUERY_PAGE_SIZE))
        offset = 0
        while True:
            payload = self.bill_query(
                form_id, field_keys, filter_string=filter_string, order_string=order_string,
                top_row_count=offset + size, start_row=offset, limit=size,
                sub_system_id=sub_system_id, override=override,
            )
            rows = self.query_rows(payload, field_keys)
            for row in rows:
                yield row
            if len(rows) < size:
                return
            offset += size

    # ------------------------------------------------------------------
    # Numbering
    #
    # A master record is identified by its number, and the account numbers its
    # customers and suppliers with a series it owns: the prefix names the group
    # (09, 01.10, 10.002) and the trailing segment is a serial with the width
    # the account already uses under that prefix. A number allocated here has
    # to continue that series, so the account is read before a number is given
    # - an Odoo-only count collides with a record created directly in Kingdee
    # (09.75 was given to a customer while the account already held it).
    # ------------------------------------------------------------------
    def bill_numbers(self, form_id):
        """Every number (``FNumber``) the account holds for one object."""
        numbers = []
        for row in self.iter_bill_query(form_id, "FNumber", order_string="FNumber"):
            number = str(row.get("FNumber") or "").strip()
            if number:
                numbers.append(number)
        return numbers

    def missing_bill_numbers(self, form_id, numbers, number_field="FNumber"):
        """Numbers of ``form_id`` the account does not hold.

        One ``in (...)`` query instead of one query per number. ``Save`` accepts a
        document whose reference points at a record the account does not know and
        silently drops the entry (a purchase order of P00358 saved one of its two
        lines), so a document checks its references here before it is sent.
        """
        wanted = sorted({
            (number or "").strip() for number in numbers if (number or "").strip()
        })
        if not wanted:
            return []
        escaped = ", ".join("'%s'" % number.replace("'", "''") for number in wanted)
        payload = self.bill_query(
            form_id, number_field,
            filter_string="%s in (%s)" % (number_field, escaped),
        )
        found = {
            str(row.get(number_field) or "").strip()
            for row in self.query_rows(payload, number_field)
        }
        return [number for number in wanted if number not in found]

    @staticmethod
    def number_parts(number, separator="."):
        """Split a number into the series prefix and its trailing segment.

        ``09.77`` -> ``("09", "77")``, ``01.01.0005`` -> ``("01.01", "0005")``.
        """
        text = (number or "").strip()
        if not text or separator not in text:
            return "", text
        head, _, tail = text.rpartition(separator)
        return head, tail

    def number_series(self, form_id, prefix, separator=".", numbers=None):
        """Highest serial and its width under ``prefix`` in the account.

        A trailing segment of all nines is the reserved catch-all code of the
        account (``01.01.9999`` 其他零星客户), not a serial of the series, so
        it never moves the next number. A segment carrying a separator belongs
        to a deeper series (``10.002.592`` is not a serial of ``10``).
        """
        head = (prefix or "").strip().strip(separator)
        if not head:
            return 0, 0
        prefix_text = head + separator
        highest, padding = 0, 0
        for number in numbers if numbers is not None else self.bill_numbers(form_id):
            if not number.startswith(prefix_text):
                continue
            tail = number[len(prefix_text):]
            if separator in tail or not tail.isdigit():
                continue
            if tail.strip("9") == "":
                continue
            highest = max(highest, int(tail))
            padding = max(padding, len(tail))
        return highest, padding

    def number_taken(self, form_id, number, numbers=None):
        """Whether the account already holds ``number`` for that object."""
        text = (number or "").strip()
        if not text:
            return False
        return text in set(numbers if numbers is not None else self.bill_numbers(form_id))

    def document_status(self, form_id, number, number_field="FNumber"):
        """``FDocumentStatus`` the account holds for ``number`` (empty if none).

        ``A`` created, ``B`` submitted, ``C`` audited, ``D`` to re-audit, ``Z``
        draft. The account refuses to delete an audited or a submitted record, so
        a delete has to un-audit it first.

        ``number_field`` is the field the number is stored in: master data answers
        to ``FNumber``, a document to ``FBillNo``. A document carries no ``FNumber``
        at all, and the account refuses a query that names one.
        """
        text = (number or "").strip()
        if not text:
            return ""
        field = (number_field or "FNumber").strip()
        filter_string = "%s = '%s'" % (field, text.replace("'", "''"))
        payload = self.bill_query(
            form_id, "%s,FDocumentStatus" % field, filter_string=filter_string, limit=1)
        rows = self.query_rows(payload, "%s,FDocumentStatus" % field)
        if not rows:
            return ""
        return str(rows[0].get("FDocumentStatus") or "").strip()

    def bill_state(self, form_id, number, record_id=None):
        """Lifecycle of one document, as the account holds it.

        Returns ``{"id", "number", "status", "cancelled", "closed"}``, or an empty dict
        when the account does not hold the document at all. ``status`` is
        ``FDocumentStatus`` (``A`` created, ``B`` submitted, ``C`` audited, ``D`` to
        re-audit, ``Z`` draft); ``cancelled`` is ``FCancelStatus`` (``B`` voided) and
        ``closed`` is ``FCloseStatus`` (``B`` closed). The two flags are independent
        of the status: a voided or a closed document keeps the status it had.

        Read by internal id (``FID``) when the document carries one: a document
        number may be reused after its document is deleted (AP_Payable reuses
        ``AP...`` numbers), and looking up a reused number would return a different
        document. Without an id, read by number through ``FBillNo``.
        """
        text = (number or "").strip()
        record_id = str(record_id or "").strip()
        if not text and not record_id.isdigit():
            return {}
        base_keys = "FID,FBillNo,FDocumentStatus,FCancelStatus"
        keys = base_keys
        # Only order-like documents carry a whole-document close state; reading
        # FCloseStatus on a stock or production document is refused by the account
        # (unknown field) and would fail every status read. An unknown object still
        # falls back to the four common fields when the account rejects the column.
        if form_id not in (
                "STK_MISCELLANEOUS", "STK_MisDelivery", "AP_Payable", "AP_OtherPayable",
                "STK_InStock", "QM_InspectBill", "PRD_MO", "PRD_PickMtrl",
                "PRD_ReturnMtrl", "PRD_INSTOCK", "STK_TransferDirect", "PUR_MRB",
                "SAL_OUTSTOCK", "SAL_RETURNSTOCK", "SAL_DELIVERYNOTICE",
                "SFC_OperationReport", "PUR_PriceCategory", "PUR_PAT"):
            keys = base_keys + ",FCloseStatus"
        if record_id.isdigit():
            filter_string = "FID = %s" % record_id
        else:
            filter_string = "FBillNo = '%s'" % text.replace("'", "''")
        try:
            payload = self.bill_query(form_id, keys, filter_string=filter_string, limit=1)
        except UserError as error:
            if keys == base_keys or "FCloseStatus" not in str(error):
                raise
            keys = base_keys
            payload = self.bill_query(form_id, keys, filter_string=filter_string, limit=1)
        rows = self.query_rows(payload, keys)
        if not rows:
            return {}
        row = rows[0]
        return {
            "id": row.get("FID"),
            "number": str(row.get("FBillNo") or text).strip(),
            "status": str(row.get("FDocumentStatus") or "").strip(),
            "cancelled": str(row.get("FCancelStatus") or "").strip() == "B",
            "closed": str(row.get("FCloseStatus") or "").strip() == "B",
        }

    def query_material_groups(self, form_id=MATERIAL_FORM_ID):
        """Every node of the material group tree of the account.

        ``QueryGroupInfo`` is a group operation of the material object, not a form of
        its own: it answers the whole tree - number, name and parent of each node,
        the groups no material uses included. The name is what tells ``B.03`` from
        ``B.03(垫圈)``, so the Odoo catalogue is named from here.
        """
        payload = {
            "FormId": form_id,
            "GroupFieldKey": "FMaterialGroup",
            "GroupPkIds": "",
            "Ids": "",
        }
        answer = self._call(
            "QueryGroupInfo",
            lambda: self._get_sdk().QueryGroupInfo(payload),
            form_id=form_id, direction="in", request_payload=payload,
        )
        result = answer.get("Result") if isinstance(answer, dict) else None
        rows = (result or {}).get("NeedReturnData") or []
        groups = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            number = str(row.get("FNUMBER") or "").strip()
            if not number:
                continue
            groups.append({
                "number": number,
                "name": str(row.get("FNAME") or "").strip(),
                "parent": row.get("FPARENTID") or 0,
                "id": row.get("FID"),
            })
        return groups

    def allocate(self, form_id, pk_ids, target_org_ids, auto_submit_audit="false", res_record=None):
        payload = {
            "PkIds": pk_ids,
            "TOrgIds": target_org_ids,
            "IsAutoSubmitAndAudit": auto_submit_audit,
        }
        return self._call(
            "Allocate", lambda: self._get_sdk().Allocate(form_id, payload), form_id=form_id,
            res_record=res_record, request_payload=payload,
        )

    def cancel_allocate(self, form_id, pk_ids, target_org_ids, res_record=None):
        payload = {"PkIds": pk_ids, "TOrgIds": target_org_ids}
        return self._call(
            "CancelAllocate", lambda: self._get_sdk().CancelAllocate(form_id, payload),
            form_id=form_id, res_record=res_record, request_payload=payload,
        )

    def get_sys_report_data(self, form_id, data):
        """Fetch a system report (account balance, stock report, ...).

        The report must already exist in Kingdee: its ``SchemeId`` is part of
        the request payload.
        """
        return self._call(
            "GetSysReportData", lambda: self._get_sdk().GetSysReportData(form_id, data),
            form_id=form_id, direction="in", request_payload=data,
        )

    def switch_org(self, org_number):
        """Switch the current organization of the session.

        Warning: this changes the state of the cached SDK session, therefore it
        also affects every other caller sharing the same credentials. Prefer
        setting the ``Organization Number`` parameter instead, which is applied
        when the session is created.
        """
        payload = {"OrgNumber": org_number}
        return self._call("SwitchOrg", lambda: self._get_sdk().SwitchOrg(payload),
                          request_payload=payload)

    def execute(self, service_name, data=None):
        """Call any Kingdee service that has no dedicated wrapper.

        :param str service_name: full service stub name, e.g.
            ``Kingdee.K3.SCM.WebApi.ServicesStub.StockReportQueryService.GetReportData,
            Kingdee.K3.SCM.WebApi.ServicesStub``
        """
        stub = service_name.split(",", 1)[0]
        return self._call(
            stub.rsplit(".", 1)[-1] or stub,
            lambda: self._get_sdk().Execute(service_name, data or {}),
            direction="in", request_payload=data,
        )

    # ------------------------------------------------------------------
    # Connectivity
    # ------------------------------------------------------------------
    def get_data_centers(self, override=None):
        """Return the data centers declared for the configured account.

        Warning: this service is **not authenticated** — it answers even with a
        wrong app secret, so it proves nothing about the credentials.
        """
        return self._call(
            "GetDataCenters",
            lambda: self._get_sdk(override=override).GetDataCenters(),
        )

    def test_connection(self, override=None):
        """Prove the credentials with the lightest business call available.

        A fresh session is created (a cached one may belong to other credentials)
        and one ``BD_MATERIAL`` number is read. Returns the rows of that query and
        raises a ``UserError`` describing what went wrong when the credentials,
        the URL or the SDK are not usable.
        """
        self._get_sdk(override=override, force_refresh=True)
        return self.execute_bill_query(
            CREDENTIAL_CHECK_FORM_ID, CREDENTIAL_CHECK_FIELD,
            top_row_count=1, limit=1, override=override,
        )
