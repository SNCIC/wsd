# -*- coding: utf-8 -*-

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .kingdee_client import MATERIAL_FORM_ID
from .kingdee_sync_mixin import KINGDEE_PENDING_STATES

_logger = logging.getLogger(__name__)

# The Kingdee form id and every default (material type, category, unit, ...) come
# from kingdee_client: this module keeps no copy of them.

# Material fields whose value is fixed for this account. They were read from the
# account's own materials (BD_MATERIAL, 2026-10-13) instead of relying on the
# WebAPI defaults, so a pushed material matches the account's standard settings.
# FCurrencyId is a base data reference and uses the {"FNumber": ...} form; the
# others are plain codes (see the BD_MATERIAL metadata of the field index).
MATERIAL_PRESET_FIELDS = {
    "FUnitConvertDir": "1",                  # 换算方式
    "FCurrencyId": {"FNumber": "PRE001"},    # 币别（人民币）
    "FSNManageType": "1",                    # 业务范围
    "FSNGenerateTime": "1",                  # 序列号生成时机
    "FQuotaType": "1",                       # 配额方式
    "FReserveType": "1",                     # 预留类型
    "FPlanningStrategy": "1",                # 计划策略
    "FCheckLeadTimeType": "1",               # 检验提前期单位
    "FPlanOffsetTimeType": "1",              # 计划偏移时间单位
    "FFixLeadTimeType": "1",                 # 固定提前期单位
    "FVarLeadTimeType": "1",                 # 变动提前期单位
    "FOrderPolicy": "0",                     # 订货策略
    "FOrderIntervalTimeType": "3",           # 订货间隔时间单位
    "FIssueType": "1",                       # 发料方式
    "FOverControlMode": "3",                 # 超发控制方式
    "FStandHourUnitId": "3600",              # 工时单位（秒）
    "FBackFlushType": "1",                   # 倒冲类型
    "FFirstQCControlType": "0",              # 首检方式
    "FFeatureItem": "1",                     # 特征件
    "FSuite": "0",                           # 套件
}

# Entity each material field belongs to, taken from the BD_MATERIAL metadata
# (entityKey). The Kingdee WebAPI resolves a field through its entity, so the
# group fields must be nested under this key — sending them flat fails with
# "寻找实体上 <X> 对应的属性描述符失败，实体不存在此属性". Header fields have no
# entity and stay flat. Verified on the account: FErpClsID only saves nested.
MATERIAL_FIELD_ENTITY = {
    "FCategoryID": "SubHeadEntity",
    "FErpClsID": "SubHeadEntity",
    "FBaseUnitId": "SubHeadEntity",
    "FFeatureItem": "SubHeadEntity",
    "FSuite": "SubHeadEntity",
    "FUnitConvertDir": "SubHeadEntity1",
    "FCurrencyId": "SubHeadEntity1",
    "FSNManageType": "SubHeadEntity1",
    "FSNGenerateTime": "SubHeadEntity1",
    "FStoreUnitID": "SubHeadEntity1",
    "FSaleUnitId": "SubHeadEntity2",
    "FSalePriceUnitId": "SubHeadEntity2",
    "FQuotaType": "SubHeadEntity3",
    "FPurchaseUnitId": "SubHeadEntity3",
    "FPurchasePriceUnitId": "SubHeadEntity3",
    "FReserveType": "SubHeadEntity4",
    "FPlanningStrategy": "SubHeadEntity4",
    "FCheckLeadTimeType": "SubHeadEntity4",
    "FPlanOffsetTimeType": "SubHeadEntity4",
    "FFixLeadTimeType": "SubHeadEntity4",
    "FVarLeadTimeType": "SubHeadEntity4",
    "FOrderPolicy": "SubHeadEntity4",
    "FOrderIntervalTimeType": "SubHeadEntity4",
    "FIssueType": "SubHeadEntity5",
    "FOverControlMode": "SubHeadEntity5",
    "FMinIssueUnitId": "SubHeadEntity5",
    "FStandHourUnitId": "SubHeadEntity5",
    "FBackFlushType": "SubHeadEntity5",
    "FFirstQCControlType": "SubHeadEntity6",
    # 品牌 of the 零售特性 block, a reference to the account brand master.
    "FComBrandId_CMK": "FSubHeadEntity",
}

# ---------------------------------------------------------------------------
# Inbound (Kingdee to Odoo)
# ---------------------------------------------------------------------------
# Material fields read from Kingdee, written in the BillQuery notation. Every key
# comes from the account field index (fields_master.csv, BD_MATERIAL): the header
# entity FBillHead carries FNumber, FName, FSpecification, FDocumentStatus,
# FForbidStatus and FMaterialGroup, SubHeadEntity carries FErpClsID, FCategoryID
# and FBaseUnitId. A reference is read through .FNumber (the form the payload
# sends) and .FName, so the screen can show the code and what it stands for.
KINGDEE_MATERIAL_FIELDS = (
    "FNumber",
    "FName",
    "FSpecification",
    "FMnemonicCode",
    "FDocumentStatus",
    "FForbidStatus",
    "FErpClsID",
    "FCategoryID.FNumber",
    "FCategoryID.FName",
    "FMaterialGroup.FNumber",
    "FMaterialGroup.FName",
    "FBaseUnitId.FNumber",
    "FBaseUnitId.FName",
)

# Inbound field mapping (Kingdee field -> Odoo field). It holds the values the
# outbound payload derives from a record, so a material imported here can be pushed
# back without any value changing, plus the descriptive ones the Kingdee page
# shows. ``material_specification`` is owned by sn_wsd_mrp: it is written only when
# that module is installed (see ``_kingdee_base_values`` in the mixin).
KINGDEE_MATERIAL_VALUE_MAP = {
    "FErpClsID": "kingdee_erp_cls_id",
    "FCategoryID.FNumber": "kingdee_category_number",
    "FCategoryID.FName": "kingdee_category_name",
    "FMaterialGroup.FNumber": "kingdee_material_group",
    "FMaterialGroup.FName": "kingdee_material_group_name",
    "FBaseUnitId.FNumber": "kingdee_unit_number",
    "FBaseUnitId.FName": "kingdee_unit_name",
    "FSpecification": "material_specification",
    "FMnemonicCode": "mnemonic_code",
}

# Values every imported material gets on top of the mapping: the catalogue is
# inventory managed and traced by lot. Kingdee's 启用批号管理 (FIsBatchManage) is
# True on every material of this account (2000 of 2000 sampled on 2026-10-13) and
# the whole Odoo catalogue is is_storable / tracking=lot, so the import follows it
# instead of leaving Odoo's default (not storable, no tracking, which is also what
# silently blocks lot traceability).
KINGDEE_MATERIAL_IMPORT_VALUES = {
    "is_storable": True,
    "tracking": "lot",
}

# Kingdee FErpClsID (物料属性). It is a Selection so the screen shows a readable
# option instead of a bare code; Odoo refuses a value a Selection does not list,
# therefore an unknown code is reported and skipped rather than stored.
KINGDEE_ERP_CLS_SELECTION = [
    ("1", "Purchased"),
    ("2", "Self-made"),
    ("3", "Subcontract"),
    ("4", "Feature"),
    ("5", "Virtual"),
    ("6", "Service"),
    ("7", "One-off"),
    ("9", "Configuration"),
    ("10", "Asset"),
    ("11", "Expense"),
    ("12", "Model"),
    ("13", "Product Series"),
]

# Number of already linked materials refreshed by the scheduled job.
CRON_BATCH_SIZE = 50

# Number of records one "push to Kingdee" click sends at most. The catalogue counts
# thousands of products: sending all of them on every click would be thousands of
# WebAPI calls, so a run only takes what is not in sync yet.
PUSH_BATCH_LIMIT = 200


class ProductTemplate(models.Model):
    _name = "product.template"
    _inherit = ["product.template", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = MATERIAL_FORM_ID
    _kingdee_query_fields = KINGDEE_MATERIAL_FIELDS
    _kingdee_value_map = KINGDEE_MATERIAL_VALUE_MAP
    _kingdee_number_field = "default_code"

    # Two companies may push to two Kingdee accounts, whose catalogues are
    # independent: the same number can exist in both, so uniqueness is per company.
    _kingdee_number_unique = models.Constraint(
        "UNIQUE(company_id, kingdee_number)",
        "The Kingdee number must be unique per company.",
    )

    kingdee_material_group = fields.Char(
        string="Kingdee Material Group", copy=False,
        help="Optional material group number (FMaterialGroup) applied when saving to Kingdee.",
    )
    kingdee_number_segment = fields.Selection(
        [(str(digit), str(digit)) for digit in range(10)],
        string="Number Segment", default="0", copy=False,
        help="Leading digit of the fourth number segment, chosen when the material is "
             "created: E.16.001.0126 is segment 0 serial 126, P.03.002.6140 is segment 6 "
             "serial 140. The account uses it to tell the sources of a group apart "
             "(0 self-made, 4 purchased, 9 general ...), so the serial is allocated "
             "inside the segment, not across the whole group.",
    )
    kingdee_unit_number = fields.Char(
        string="Kingdee Unit", copy=False,
        help="Kingdee unit number (BD_UNIT, e.g. 001 or GE) applied to this material's "
             "base, store, purchase and sale unit fields. The unit configured in "
             "Settings (Kingdee > Material Defaults) is used when empty.",
    )
    kingdee_erp_cls_id = fields.Selection(
        KINGDEE_ERP_CLS_SELECTION,
        string="Kingdee Material Type", copy=False,
        help="Kingdee material type (FErpClsID): 1 purchased, 2 self-made, 3 subcontract "
             "(the options of the account). The default from Settings is used when empty.",
    )
    kingdee_category_number = fields.Char(
        string="Kingdee Material Category", copy=False,
        help="Kingdee material category number (FCategoryID), e.g. CHLB05_SYS (产成品) or "
             "CHLB03_SYS (自制半成品). The default from Settings is used when empty.",
    )
    kingdee_category_name = fields.Char(
        string="Kingdee Category Name", copy=False, readonly=True,
        help="Name the account gives to the category above (FCategoryID), so the screen "
             "shows the code and what it stands for. Read from Kingdee.",
    )
    kingdee_material_group_name = fields.Char(
        string="Kingdee Group Name", copy=False, readonly=True,
        help="Name the account gives to the material group (FMaterialGroup), so the screen "
             "shows the code and what it stands for. Read from Kingdee.",
    )
    kingdee_unit_name = fields.Char(
        string="Kingdee Unit Name", copy=False, readonly=True,
        help="Name the account gives to the unit (BD_UNIT), so the screen shows the code "
             "and what it stands for. Read from Kingdee.",
    )

    # ------------------------------------------------------------------
    # Kingdee hooks
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Material number: the Kingdee number, else the internal reference."""
        self.ensure_one()
        return (self.kingdee_number or self.default_code or "").strip()

    def _kingdee_unit(self, client):
        """Kingdee unit number applied to the unit fields of the material.

        Three levels, the most specific one first:

        1. ``kingdee_unit_number`` — what the material carries in the account. It is
           written by the import (``FBaseUnitId``) or typed by hand, so it is the
           account's own value: sending anything else would **change the unit of an
           existing material**, which Kingdee may refuse once the material has
           transactions.
        2. the Kingdee number of the product's **own** unit (``BD_UNIT`` is
           synchronized, so a unit carries the number it has in the account). This is
           the level that removes the need for the Setting.
        3. the number from Settings, which is what every product without a link used
           before this field existed.
        """
        self.ensure_one()
        return ((self.kingdee_unit_number or "").strip()
                or (self.uom_id.kingdee_number or "").strip()
                or client.get_unit_number())

    def _kingdee_payload(self, client):
        """Return the material Save payload.

        Header fields are sent flat, the group fields are nested under the entity
        the metadata declares for them; see ``MATERIAL_FIELD_ENTITY``.
        """
        self.ensure_one()
        number = self._kingdee_number()
        # Kingdee requires the unit fields on a material: they are what links it
        # to BD_UNIT. The same unit is applied to the base, store, purchase and
        # sale fields unless the product overrides it.
        unit = self._kingdee_unit(client)
        erp_cls = ((self.kingdee_erp_cls_id or "").strip()
                   or client.get_setting("erp_cls_id"))
        category = ((self.kingdee_category_number or "").strip()
                    or client.get_setting("category_number"))
        group = ((self.kingdee_material_group or "").strip()
                 or client.get_setting("material_group"))
        values = dict(MATERIAL_PRESET_FIELDS)
        values.update({
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or "").strip() or number,
            "FErpClsID": erp_cls,
            "FCategoryID": {"FNumber": category},
            "FBaseUnitId": {"FNumber": unit},
            "FStoreUnitID": {"FNumber": unit},
            "FPurchaseUnitId": {"FNumber": unit},
            "FPurchasePriceUnitId": {"FNumber": unit},
            "FSaleUnitId": {"FNumber": unit},
            "FSalePriceUnitId": {"FNumber": unit},
            "FMinIssueUnitId": {"FNumber": unit},
        })
        if group:
            # The platform metadata marks FMaterialGroup as mandatory, the account
            # metadata does not (fields_master.csv: 必录 empty for this field, which
            # is why the master index counts 35 mandatory fields here and the
            # platform tree counts 36). Sending it is safe and keeps the material in
            # the configured group; when nothing is configured it is left out and
            # Kingdee applies the default of the account.
            values["FMaterialGroup"] = {"FNumber": group}
        # 规格型号: the header field the account shows beside the name. It is sent
        # only when the material carries one, so a blank value never erases what the
        # account already holds.
        specification = (self.material_specification or "").strip() \
            if "material_specification" in self._fields else ""
        if specification:
            values["FSpecification"] = specification
        # 品牌: a reference to the brand master of the account, plus the free text
        # the account also keeps beside it. The brand master carries the name as its
        # number (created once from the Odoo brand list).
        brand = (self.brand_id.name or "").strip() if self.brand_id else ""
        if brand:
            values["F_PP"] = brand
            values["FComBrandId_CMK"] = {"FNumber": brand}
        # 助记码: the search code the warehouse types.
        mnemonic = (self.mnemonic_code or "").strip() \
            if "mnemonic_code" in self._fields else ""
        if mnemonic:
            values["FMnemonicCode"] = mnemonic
        master_id = (self.kingdee_master_id or "").strip()
        if master_id.isdigit():
            # An update is matched by the internal id of the account; sending only
            # the number would make Kingdee try to create a second material.
            values["FMATERIALID"] = int(master_id)
        payload = {}
        for field, value in values.items():
            entity = MATERIAL_FIELD_ENTITY.get(field)
            if entity:
                payload.setdefault(entity, {})[field] = value
            else:
                payload[field] = value
        return payload

    def _kingdee_import_extra_values(self, data, form_id=None):
        """How an imported material is managed, and which category it belongs to.

        ``self`` is the product being written, or an empty recordset when the
        material is new to Odoo (see ``_kingdee_import_extra_values`` in the mixin).
        ``form_id`` is accepted because the mixin passes it to every model: a
        material has a single Kingdee object, so it is not used here.
        """
        values = dict(KINGDEE_MATERIAL_IMPORT_VALUES)
        if not self:
            # A material read from the account of a company belongs to that company:
            # two accounts hold two independent catalogues.
            values["company_id"] = self.env.company.id
        number = (data.get("FNumber") or "").strip()
        parts = number.split(".")
        if len(parts) == 4 and parts[3][:1].isdigit():
            # The segment is the source digit of the fourth number segment, so an
            # imported material shows the one its number already carries.
            values["kingdee_number_segment"] = parts[3][0]
        # The Odoo category is a local catalogue: it is filled when the product has
        # none, never reassigned behind the back of whoever classified it.
        category = self._kingdee_category(
            data.get("FMaterialGroup.FNumber"), data.get("FMaterialGroup.FName"))
        if category and not self.categ_id:
            values["categ_id"] = category.id
        return values

    @api.model
    def _kingdee_category(self, group_number, group_name=None):
        """Odoo category of a Kingdee material group (``FMaterialGroup``).

        The Odoo catalogue mirrors the Kingdee material groups: a category is named
        ``<group number>(<name>)``. The category of the current company wins: each
        company keeps its own tree, and an import into the second account must not
        file its materials under the first one. A group the catalogue does not know
        yet is created with its ancestors (see ``models/product_category.py``), so a
        group the account added later never lands beside the top level categories.
        An empty recordset means "no group": a material without a group keeps the
        category it already has.
        """
        group = (group_number or "").strip()
        if not group:
            return self.env["product.category"]
        category = self.env["product.category"]
        found = category._kingdee_group_search(group)
        if found:
            return found
        return category._kingdee_group_category(group, group_name)

    # ------------------------------------------------------------------
    # Synchronization entries (called by the sync console)
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_import_materials(self, filter_string="", limit=0, update_existing=True,
                                  create_missing=True, include_disabled=False,
                                  dry_run=False):
        """Read the Kingdee materials and create or update the matching products."""
        # The group tree is the catalogue the materials are filed under: a group added
        # since the last run is mirrored, name included, before the materials land in
        # it. A tree the account refuses to list must not block the materials, so the
        # import goes on and the categories are the only thing left behind.
        try:
            with self.env.cr.savepoint():
                self.env["product.category"]._kingdee_import_material_groups(
                    filter_string=filter_string, dry_run=dry_run)
        except Exception:  # noqa: BLE001 - reported, the materials still import
            _logger.warning(
                "Kingdee material groups could not be refreshed before the import",
                exc_info=True)
        summary = self._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            update_existing=update_existing,
            create_missing=create_missing,
            include_disabled=include_disabled,
            dry_run=dry_run,
        )
        return self._kingdee_import_notification(summary, dry_run=dry_run)

    @api.model
    def _kingdee_push_materials(self, filter_string="", limit=0, dry_run=False):
        """Save the products that are not in sync yet to Kingdee, oldest first.

        A click only takes what is pending: re-sending the whole catalogue would be
        thousands of WebAPI calls.
        """
        products = self.search(
            [("kingdee_sync_state", "in", KINGDEE_PENDING_STATES)],
            limit=limit or PUSH_BATCH_LIMIT,
            order="id",
        )
        if dry_run:
            return self._kingdee_notify(_("Kingdee"), _(
                "Preview push to Kingdee: %s product(s) to send.") % len(products))
        if not products:
            return self._kingdee_notify(_("Kingdee"), _(
                "Push to Kingdee: every product is already in sync."))
        return products.action_kingdee_save()

    # ------------------------------------------------------------------
    # Numbering
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Give a new material its Kingdee number when its group is known.

        The account numbers a material ``<group>.<segment><serial>``: the fourth
        segment carries a source digit followed by a three-digit serial, e.g.
        ``E.16.001.0126`` (segment 0, the 126th) or ``P.03.002.6140`` (segment 6,
        the 140th). A material created with its group and no internal reference
        therefore takes the next serial of its own segment. An explicitly given
        reference always wins, and a material without a group keeps Odoo's empty
        reference instead of receiving an invented number.

        The number is written **before** creation because the material code is
        mandatory at that point (``sn_wsd_mrp`` refuses a product without one);
        it is then written again when the variant did not carry it, since the
        template reads the reference of its variant.
        """
        for vals in vals_list:
            if not vals.get("company_id"):
                # A material belongs to a company: its Kingdee account is the one of
                # that company, and a shared product could not be pushed anywhere.
                vals["company_id"] = self.env.company.id
            if (vals.get("default_code") or "").strip():
                continue
            group = (vals.get("kingdee_material_group") or "").strip()
            if not group:
                continue
            vals["default_code"] = self._kingdee_allocate_number(
                group, vals.get("kingdee_number_segment"))
        templates = super().create(vals_list)
        for template, vals in zip(templates, vals_list):
            number = (vals.get("default_code") or "").strip()
            if number and template.default_code != number:
                template.default_code = number
        if templates._kingdee_auto_push_enabled():
            templates._kingdee_defer_save()
        return templates

    @api.model
    def _kingdee_allocate_number(self, group, segment=None):
        """Next number of a material group and segment."""
        group = (group or "").strip()
        segment = (segment or "0").strip()
        if not group or not segment.isdigit():
            return False
        prefix = "%s.%s" % (group, segment)
        # One writer at a time per prefix: two materials created in parallel would
        # otherwise read the same highest serial and be numbered twice.
        self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (prefix,))
        codes = self.with_context(active_test=False).search([
            ("default_code", "=like", self._kingdee_like(prefix) + "%"),
        ]).mapped("default_code")
        highest = 0
        for code in codes:
            code = (code or "").strip()
            if not code.startswith(prefix):
                continue
            tail = code[len(prefix):]
            if len(tail) == 3 and tail.isdigit():
                highest = max(highest, int(tail))
        if highest >= 999:
            raise UserError(_(
                "Segment %(segment)s of the material group %(group)s is full: its "
                "999 serials are taken. Pick another segment for the new material.",
                segment=segment, group=group))
        return "%s%03d" % (prefix, highest + 1)

    @api.model
    def _kingdee_like(self, value):
        """Escape the LIKE wildcards of a literal prefix."""
        value = value.replace("\\", "\\\\")
        value = value.replace("%", "\\%")
        return value.replace("_", "\\_")

    # ------------------------------------------------------------------
    # Automatic push
    # ------------------------------------------------------------------
    def _kingdee_watched_fields(self):
        """Fields of a material the account reads (see ``_kingdee_payload``)."""
        return ("name", "uom_id", "kingdee_material_group", "kingdee_unit_number",
                "kingdee_erp_cls_id", "kingdee_category_number",
                "material_specification", "brand_id", "mnemonic_code")

    def _kingdee_apply_payload(self, payload):
        """Keep the values the run sent when the record left them empty.

        The unit, type, category and group of a material are sent with the default
        of the account when the material carries none; writing them back is what
        makes the Kingdee tab show what the account actually holds.
        """
        def sent(field):
            entity = MATERIAL_FIELD_ENTITY.get(field)
            value = (payload.get(entity) or {}).get(field) if entity else payload.get(field)
            return (value or {}).get("FNumber") if isinstance(value, dict) else value

        values = {}
        for field, odoo_field in (
                ("FMaterialGroup", "kingdee_material_group"),
                ("FBaseUnitId", "kingdee_unit_number"),
                ("FErpClsID", "kingdee_erp_cls_id"),
                ("FCategoryID", "kingdee_category_number")):
            value = sent(field)
            if value and not (self[odoo_field] or "").strip():
                values[odoo_field] = value
        if not (self.kingdee_name or "").strip():
            name = (payload.get("FName") or "").strip()
            if name:
                values["kingdee_name"] = name
        number = (self.default_code or "").strip()
        parts = number.split(".")
        if (len(parts) == 4 and parts[3][:1].isdigit()
                and parts[3][0] != "0"
                and (self.kingdee_number_segment or "0") == "0"):
            values["kingdee_number_segment"] = parts[3][0]
        if values:
            self.with_context(sn_kingdee_syncing=True).write(values)
        return True

    @api.onchange("kingdee_erp_cls_id")
    def _onchange_kingdee_number_segment(self):
        """Suggest the segment the account files a purchased material under.

        Only when the segment still carries its default: a segment the
        implementation team picked by hand is left alone. Self-made and the other
        types keep 0, which is where the base serial of a group lives.
        """
        if (self.kingdee_number_segment or "0") != "0":
            return
        if self.kingdee_erp_cls_id == "1":
            self.kingdee_number_segment = "4"

    def write(self, vals):
        """Send the material again when a field the account reads has changed."""
        result = super().write(vals)
        if "uom_id" in vals:
            self._kingdee_carry_unit_number()
        self._kingdee_auto_push_after_write(vals)
        return result

    def _kingdee_carry_unit_number(self):
        """Follow a change of the Odoo unit of measure.

        The account owns its unit list and the material keeps the number it holds
        there (``001`` is 只, ``GE`` is 个). Picking another Odoo unit means picking
        the account unit it converts to, so the number of the new unit replaces the
        old one before the payload is built; a unit without a Kingdee number leaves
        the material as it is.
        """
        for product in self:
            number = (product.uom_id.kingdee_number or "").strip()
            if number and (product.kingdee_unit_number or "").strip() != number:
                product.with_context(sn_kingdee_syncing=True).write(
                    {"kingdee_unit_number": number})
        return True

    # ------------------------------------------------------------------
    # Scheduled job
    # ------------------------------------------------------------------
    @api.model
    def _cron_kingdee_pull_materials(self):
        """Refresh the materials already linked to Kingdee, oldest sync first."""
        client = self.env["sn.wsd.kingdee.client"]
        if not client.is_enabled():
            _logger.info("Kingdee material refresh skipped: the integration is disabled.")
            return False
        products = self.search(
            [("kingdee_number", "!=", False)],
            limit=CRON_BATCH_SIZE,
            order="kingdee_last_sync_at asc, id asc",
        )
        if not products:
            _logger.info("Kingdee material refresh skipped: no linked material found.")
            return False
        products.action_kingdee_pull()
        return True


class ProductProduct(models.Model):
    """Kingdee material actions on the product variants.

    The Kingdee page of the product form also shows up on ``product.product``:
    the variant form is a primary view built on the template form
    (``product.product_normal_form_view`` inherits
    ``product.product_template_form_view``), so its buttons are validated
    against ``product.product``. The variant does not inherit the template's
    methods in Odoo 19 (``_inherits`` only delegates the fields), therefore
    every action is exposed here and delegated to the template, where the
    whole synchronization state lives.
    """

    _inherit = "product.product"

    def action_kingdee_save(self):
        return self.product_tmpl_id.action_kingdee_save()

    def action_kingdee_submit(self):
        return self.product_tmpl_id.action_kingdee_submit()

    def action_kingdee_audit(self):
        return self.product_tmpl_id.action_kingdee_audit()

    def action_kingdee_unaudit(self):
        return self.product_tmpl_id.action_kingdee_unaudit()

    def action_kingdee_pull(self):
        return self.product_tmpl_id.action_kingdee_pull()

    def action_kingdee_delete(self):
        return self.product_tmpl_id.action_kingdee_delete()
