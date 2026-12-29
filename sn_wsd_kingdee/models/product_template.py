# -*- coding: utf-8 -*-

import base64
import hashlib
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.binary import BinaryValue

from .kingdee_client import (
    DEPARTMENT_FORM_ID,
    MATERIAL_FORM_ID,
    STOCK_FLEX_DIMENSIONS,
    STOCK_FLEX_FORM_ID,
    STOCK_FORM_ID,
    KingdeeAuthenticationError,
)
from .kingdee_sync_mixin import KINGDEE_PENDING_STATES, KINGDEE_SYNCED_STATES
from .product_category import KINGDEE_INVENTORY_CATEGORY_SELECTION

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
    "FGROSSWEIGHT": "SubHeadEntity",
    "FNETWEIGHT": "SubHeadEntity",
    "FUnitConvertDir": "SubHeadEntity1",
    "FCurrencyId": "SubHeadEntity1",
    "FSNManageType": "SubHeadEntity1",
    "FSNGenerateTime": "SubHeadEntity1",
    "FStoreUnitID": "SubHeadEntity1",
    "FStockId": "SubHeadEntity1",
    "FIsBatchManage": "SubHeadEntity1",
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
    "FDefaultRouting": "SubHeadEntity5",
    "FWorkShopId": "SubHeadEntity5",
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
    "FSuite",
    "FCategoryID.FNumber",
    "FCategoryID.FName",
    "FMaterialGroup.FNumber",
    "FMaterialGroup.FName",
    "FBaseUnitId.FNumber",
    "FBaseUnitId.FName",
    "FStockId.FNumber",
    "FStockId.FName",
    "FStockPlaceId",
    "FIsBatchManage",
    "FWorkShopId.FNumber",
    "FWorkShopId.FName",
    "FDefaultRouting.FNumber",
    "FGROSSWEIGHT",
    "FNETWEIGHT",
)

# A material ``View`` answers the property names of the form while a query answers
# the FieldKeys it was sent: the root of a material is ``Number`` / ``Name``, not
# ``FNumber`` / ``FName``, and the references live under ``MaterialBase``,
# ``MaterialGroup`` or ``MaterialProduce``. Feeding the query key to the nested
# lookup unchanged made ``FNumber`` resolve to the first nested ``FNumber`` of the
# answer -- ``MaterialCMK[0].FBusinessType_CMK.FNumber`` ("001") on the materials
# of this account -- and a "Refresh from Kingdee" then renamed the product
# (P00358, see the SOP). The table mirrors the one ``res.partner`` keeps for the
# same reason.
KINGDEE_MATERIAL_VIEW_KEYS = {
    "FNumber": "Number",
    "FName": "Name",
    "FDocumentStatus": "DocumentStatus",
    "FForbidStatus": "ForbidStatus",
    "FErpClsID": "ErpClsID",
    "FSuite": "Suite",
    "FCategoryID.FNumber": "CategoryID.Number",
    "FCategoryID.FName": "CategoryID.Name",
    "FMaterialGroup.FNumber": "MaterialGroup.Number",
    "FMaterialGroup.FName": "MaterialGroup.Name",
    "FBaseUnitId.FNumber": "BaseUnitId.Number",
    "FBaseUnitId.FName": "BaseUnitId.Name",
    "FStockId.FNumber": "StockId.Number",
    "FStockId.FName": "StockId.Name",
    "FStockPlaceId": "StockPlaceId.Id",
    "FIsBatchManage": "IsBatchManage",
    "FWorkShopId.FNumber": "WorkShopId.Number",
    "FWorkShopId.FName": "WorkShopId.Name",
    "FDefaultRouting.FNumber": "DefaultRouting.Number",
    "FGROSSWEIGHT": "GROSSWEIGHT",
    "FNETWEIGHT": "NETWEIGHT",
}

# Inbound field mapping (Kingdee field -> Odoo field). It holds the values the
# outbound payload derives from a record, so a material imported here can be pushed
# back without any value changing, plus the descriptive ones the Kingdee page
# shows. ``material_specification`` is owned by ``mes_core`` (the unified
# specification of the MES, mapped to Kingdee's ``FSpecification``); it is written
# only when the field is there (see ``_kingdee_base_values`` in the mixin).
KINGDEE_MATERIAL_VALUE_MAP = {
    "FErpClsID": "kingdee_erp_cls_id",
    "FSuite": "kingdee_suite",
    "FCategoryID.FNumber": "kingdee_category_number",
    "FCategoryID.FName": "kingdee_category_name",
    "FMaterialGroup.FNumber": "kingdee_material_group",
    "FMaterialGroup.FName": "kingdee_material_group_name",
    "FBaseUnitId.FNumber": "kingdee_unit_number",
    "FBaseUnitId.FName": "kingdee_unit_name",
    "FWorkShopId.FNumber": "kingdee_workshop_number",
    "FWorkShopId.FName": "kingdee_workshop_name",
    "FSpecification": "material_specification",
    "FMnemonicCode": "mnemonic_code",
}

# Values every imported material gets on top of the mapping: the catalogue is
# inventory managed and traced by lot. The account keeps its own batch management
# flag (FIsBatchManage) per material, which is stored on ``kingdee_batch_managed``;
# a new material pushed from here takes whether Odoo traces it by lot or serial,
# so a lot traced in Odoo never lands unmanaged in the account.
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

# Kingdee FSuite (套件): 1 yes makes the material a kit whose components are
# planned and issued directly instead of the kit itself; 0 no.
KINGDEE_SUITE_SELECTION = [
    ("0", "No"),
    ("1", "Yes"),
]

# Number of already linked materials refreshed by the scheduled job.
CRON_BATCH_SIZE = 50

# Number of records one "push to Kingdee" click sends at most. The catalogue counts
# thousands of products: sending all of them on every click would be thousands of
# WebAPI calls, so a run only takes what is not in sync yet.
PUSH_BATCH_LIMIT = 200

# Route synchronization states that mean the route exists in the account. A
# material may only reference a route the account holds, so a route still waiting
# for its push (not_synced / error / cancelled) is left out of the material payload
# instead of making the Save fail on an unknown reference.
KINGDEE_MATERIAL_ROUTE_STATES = ("saved", "submitted", "audited")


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
        help="Material group number (FMaterialGroup) applied when saving to Kingdee. "
             "When empty the group of the product category is used.",
    )
    kingdee_forbidden_by_archive = fields.Boolean(
        string="Disabled by Archive",
        copy=False,
        readonly=True,
        help="The material was disabled in Kingdee because it is archived here. Only "
             "such a material is enabled again when it is unarchived: a material the "
             "team disabled by hand stays disabled.",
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
    kingdee_image_hash = fields.Char(
        string="Sent Image", copy=False, readonly=True,
        help="Fingerprint of the material picture last sent to Kingdee. The account "
             "stores it in its database (FImage1, storage type A); the picture is only "
             "sent again when it changes.",
    )
    kingdee_specification_pending = fields.Boolean(
        string="Specification Waiting for Kingdee", copy=False, readonly=True,
        help="Whether the material specification was changed in Odoo and has not been "
             "sent to Kingdee yet. An inbound read keeps the local specification while "
             "this flag is set.",
    )
    kingdee_erp_cls_id = fields.Selection(
        KINGDEE_ERP_CLS_SELECTION,
        string="Kingdee Material Type", copy=False,
        help="Kingdee material type (FErpClsID): 1 purchased, 2 self-made, 3 subcontract "
             "(the options of the account). The default from Settings is used when empty.",
    )
    kingdee_suite = fields.Selection(
        KINGDEE_SUITE_SELECTION,
        string="Kingdee Kit", copy=False,
        help="Kingdee kit flag (FSuite): 1 yes, 0 no. Follows a kit (phantom) BoM of "
             "the product so the account skips that level; read from Kingdee so a push "
             "keeps the value the account holds.",
    )
    kingdee_category_number = fields.Selection(
        KINGDEE_INVENTORY_CATEGORY_SELECTION,
        string="Kingdee Material Category", copy=False,
        help="Kingdee inventory category number (FCategoryID), e.g. CHLB05_SYS (产成品) "
             "or CHLB03_SYS (自制半成品). When empty the inventory category of the "
             "product category is used, then the default from Settings.",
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
    kingdee_stock_number = fields.Char(
        string="Kingdee Warehouse", copy=False,
        help="BD_STOCK number of the default warehouse of the material (FStockId), "
             "e.g. 05.01, or the warehouse name, e.g. 智能仪表成品仓. A name is "
             "resolved to its code in the account when the product is saved. Read "
             "from Kingdee. A new material needs a warehouse before it can be "
             "pushed; an empty value of an existing material leaves its warehouse "
             "untouched in Kingdee.",
    )
    kingdee_stock_name = fields.Char(
        string="Kingdee Warehouse Name", copy=False, readonly=True,
        help="Name the account gives to the warehouse above (FStockId), so the screen "
             "shows the code and what it stands for. Read from Kingdee.",
    )
    kingdee_stock_place_id = fields.Char(
        string="Kingdee Bin", copy=False,
        help="Internal id of the default bin of the material (FStockPlaceId, a "
             "BD_FLEXVALUESDETAIL id), or the bin name (e.g. A000) as the warehouse "
             "shows it. A name is resolved to its id in the account when the product "
             "is saved. Read from Kingdee; leave it empty to use the default bin of "
             "the Kingdee warehouse when the material is pushed. A bin is only "
             "written for a warehouse that manages bins.",
    )
    kingdee_stock_place_name = fields.Char(
        string="Kingdee Bin Name", copy=False, readonly=True,
        help="Name of the bin above in its warehouse (the bin dimension values, "
             "e.g. A000), so the screen shows the bin a human recognises instead "
             "of its internal id. Read from Kingdee or set when the bin is chosen.",
    )
    kingdee_batch_managed = fields.Boolean(
        string="Kingdee Batch Management", copy=False, readonly=True,
        help="Whether the account manages batches for the material (FIsBatchManage). "
             "Read from Kingdee. A new material pushed from here takes whether Odoo "
             "traces it by lot or serial; an existing material keeps the flag the "
             "account holds.",
    )
    kingdee_workshop_number = fields.Char(
        string="Kingdee Workshop", copy=False,
        help="Production workshop of the material in the account (FWorkShopId, a "
             "BD_Department number such as ZN0305), or the department name, e.g. "
             "生产部—智能仪表一车间. A name is resolved to its code in the account "
             "when the product is saved. Read from Kingdee; a new material without "
             "one takes the workshop of its bill of materials.",
    )
    kingdee_workshop_name = fields.Char(
        string="Kingdee Workshop Name", copy=False, readonly=True,
        help="Name the account gives to the workshop above, so the screen shows the "
             "code and what it stands for. Read from Kingdee.",
    )
    kingdee_default_route_number = fields.Char(
        string="Kingdee Default Route", copy=False, readonly=True,
        help="Process route number the account holds as the default route of this "
             "material (BD_MATERIAL.FDefaultRouting). The Odoo default MES route is "
             "resolved from this number, not inferred from a route's material.",
    )
    sn_operation_type_id = fields.Many2one(
        "stock.picking.type",
        string="Operation Type (Workshop)",
        compute="_compute_sn_operation_type",
        store=True,
        check_company=True,
        help="Operation type the workshop of this material manufactures with. The "
             "bills of materials of the product take it, so an order built on one "
             "runs on that operation type and on its locations.",
    )

    @api.depends("kingdee_workshop_number", "company_id")
    def _compute_sn_operation_type(self):
        PickingType = self.env["stock.picking.type"].sudo()
        for product in self:
            product.sn_operation_type_id = PickingType._kingdee_for_workshop(
                product.kingdee_workshop_number,
                product.company_id or self.env.company)

    def _sn_apply_bom_operation_type(self):
        """Give the bills of materials of these products the operation type of their workshop.

        The account states the workshop of a material; a bill of materials carries
        the operation type that manufactures it, and an order built on the bill runs
        with that type (its source and destination locations included). Only a
        product the account maps to a type is touched: a product without a workshop
        keeps the type its bills already carry.
        """
        Bom = self.env["mrp.bom"].sudo().with_context(active_test=False)
        for product in self:
            picking_type = product.sn_operation_type_id
            if not picking_type:
                continue
            boms = Bom.search([
                ("product_tmpl_id", "=", product.id),
                ("company_id", "=", product.company_id.id),
                ("type", "!=", "phantom"),
            ])
            for bom in boms:
                if bom.picking_type_id != picking_type:
                    bom.write({"picking_type_id": picking_type.id})

    # ------------------------------------------------------------------
    # Kingdee hooks
    # ------------------------------------------------------------------
    def _kingdee_number(self):
        """Number the account currently holds for this material.

        It is the link used by ``View``, Submit, Audit, Delete and the master id
        read-back. The number a Save sends is ``_kingdee_save_target_number()``:
        the internal reference of the material wins there, so editing that code
        renames the material in the account instead of leaving the old number.
        """
        self.ensure_one()
        return (self.kingdee_number or self.default_code or "").strip()

    def _kingdee_save_target_number(self):
        """Material number (``FNumber``) the next Save sends.

        The internal reference maintained here is the source of the material
        code, so a copy whose automatically allocated code was replaced by hand
        sends the typed code with the account master id. An empty reference
        falls back to the number the account already holds, never sending an
        empty ``FNumber``.
        """
        self.ensure_one()
        return (self.default_code or "").strip() or self._kingdee_number()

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

    def _kingdee_group_number(self):
        """Material group (``FMaterialGroup``) the material is filed under.

        The Odoo catalogue mirrors the group tree, so the category is the source of
        the group: a product whose own ``kingdee_material_group`` is empty takes the
        group its category stands for. That is what lets a material created from the
        product form be numbered and filed without anybody copying the number into
        the Kingdee tab.
        """
        self.ensure_one()
        group = (self.kingdee_material_group or "").strip()
        if group:
            return group
        return self.categ_id._kingdee_effective_group_number() if self.categ_id else ""

    def _kingdee_category_code(self):
        """Inventory category (``FCategoryID``) sent with the material.

        Own value first, then the one its category carries (or inherits from the
        group above it). Both are the account's values: the Odoo category is seeded
        from the materials of the group, never guessed from the group number.
        """
        self.ensure_one()
        code = (self.kingdee_category_number or "").strip()
        if code:
            return code
        return (self.categ_id._kingdee_effective_category_number()
                if self.categ_id else "")

    def _kingdee_material_existing(self):
        """Whether the account already holds this material.

        A Kingdee number or internal id means a Save updates a material the account
        knows; anything else is a creation, which is where the defaults of Odoo are
        written to the material.
        """
        self.ensure_one()
        return bool((self.kingdee_number or "").strip()
                    or (self.kingdee_master_id or "").strip())

    @staticmethod
    def _kingdee_material_bool(value):
        """Boolean of a Kingdee flag, in either the query or the View shape."""
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in ("1", "true", "b", "yes")

    @staticmethod
    def _kingdee_flex_reference(value):
        """Positive flex id of a Kingdee value, ``0`` when empty or not an id."""
        try:
            number = int(str(value or "").strip())
        except (TypeError, ValueError):
            return 0
        return number if number > 0 else 0

    def _kingdee_material_batch_managed(self):
        """Whether a material created here manages batches in Kingdee.

        Odoo traces a material by lot or serial while the account keeps batches on
        its own flag: a new material takes the Odoo tracking so the lots sent by
        the documents are accepted. An existing material is never switched here:
        the account owns its flag once it has stock or transactions.
        """
        self.ensure_one()
        return self.tracking in ("lot", "serial")

    def _kingdee_bom_workshop_number(self):
        """Kingdee workshop (BD_Department number) of the product's bills.

        A workshop is mapped on ``sn.mrp.workshop.kingdee_department_number`` and
        named on the bill of materials. The workshop is only derived when the bills
        agree on one; several different workshops leave the field to the user.
        """
        self.ensure_one()
        boms = self.env["mrp.bom"].sudo().with_context(active_test=False).search([
            ("product_tmpl_id", "=", self.id),
            ("type", "!=", "phantom"),
        ])
        numbers = set()
        for bom in boms:
            workshop = bom.x_workshop_id
            number = ((workshop.kingdee_department_number or "").strip()
                      if workshop else "")
            if number:
                numbers.add(number)
        if len(numbers) == 1:
            return next(iter(numbers))
        if numbers:
            return ""
        picking_numbers = set()
        for bom in boms:
            if bom.picking_type_id:
                picking_numbers |= (
                    self.env["stock.picking.type"]._kingdee_workshop_numbers(
                        bom.picking_type_id))
        if len(picking_numbers) == 1:
            return next(iter(picking_numbers))
        return ""

    def _kingdee_material_workshop_number(self):
        """Workshop written on the material (``FWorkShopId``).

        The value of the material wins (read from Kingdee, or picked here). A new
        material without one takes the workshop of its bill of materials; an
        existing material without one is left as the account holds it.
        """
        self.ensure_one()
        number = (self.kingdee_workshop_number or "").strip()
        if number:
            return number
        if self._kingdee_material_existing():
            return ""
        return self._kingdee_bom_workshop_number()

    @api.model
    def _kingdee_stock_place_parts(self, client, flex_id):
        """Bin dimension values of a ``BD_FLEXVALUESDETAIL`` id.

        The account identifies a bin by one flex value id while a Save payload
        names its dimensions (``FSTOCKPLACEID__FF100012: {"FNumber": "A000"}``).
        The dimensions come from ``STOCK_FLEX_DIMENSIONS``, the set of the account.
        """
        number = self._kingdee_flex_reference(flex_id)
        if not number:
            return {}
        keys = "FID," + ",".join("%s.FNumber" % dim for dim in STOCK_FLEX_DIMENSIONS)
        parts = {}
        for row in client.iter_bill_query(
                STOCK_FLEX_FORM_ID, keys,
                filter_string="FID in (%s)" % number, page_size=1):
            try:
                row_id = int(row.get("FID"))
            except (TypeError, ValueError):
                continue
            if row_id != number:
                continue
            for dim in STOCK_FLEX_DIMENSIONS:
                value = str(row.get("%s.FNumber" % dim) or "").strip()
                if value:
                    parts[dim] = {"FNumber": value}
            break
        return parts

    @api.model
    def _kingdee_warehouse_view_data(self, client, warehouse_number):
        """Current Kingdee warehouse (``BD_STOCK`` View), refused when unknown."""
        data = client.get_response_data(client.view(
            STOCK_FORM_ID, number=warehouse_number))
        if not data.get("Id"):
            raise UserError(_(
                "Kingdee did not find the warehouse %s.") % warehouse_number)
        return data

    @api.model
    def _kingdee_warehouse_place_parts(self, client, warehouse_number):
        """Default bin dimensions of a Kingdee warehouse, empty without bins.

        When the warehouse enables bin management the default bin
        (``F_QNBG_Flex``, the account's warehouse default bin) is used; without
        one the placeholder ``A000`` (or the first bin of the dimension) is taken,
        the bin the existing documents of the account carry. A warehouse that
        does not manage bins returns nothing.
        """
        data = self._kingdee_warehouse_view_data(client, warehouse_number)
        if not data.get("IsOpenLocation"):
            return {}
        default_id = data.get("F_QNBG_Flex_Id") or (
            data.get("F_QNBG_Flex") or {}).get("Id")
        parts = self._kingdee_stock_place_parts(client, default_id)
        if parts:
            return parts
        parts = {}
        for item in data.get("StockFlexItem") or []:
            flex = item.get("FlexId") or {}
            try:
                flex_id = int(flex.get("Id") or 0)
            except (TypeError, ValueError):
                flex_id = 0
            if flex_id <= 0:
                continue
            numbers = []
            for detail in item.get("StockFlexDetail") or []:
                number = str(
                    (detail.get("FlexEntryId") or {}).get("Number") or "").strip()
                if number:
                    numbers.append(number)
            if not numbers:
                continue
            value = "A000" if "A000" in numbers else numbers[0]
            parts["FF%06d" % flex_id] = {"FNumber": value}
        return parts

    @api.model
    def _kingdee_warehouse_bin_dimensions(self, data):
        """Bin dimensions of a warehouse View, with the values each one allows.

        Returns a list of ``(flex_field, allowed_values)`` in the order of the
        warehouse form, e.g. ``[("FF100011", ["A000", "B-2", ...])]``. Empty
        when the warehouse does not manage bins.
        """
        if not data.get("IsOpenLocation"):
            return []
        dimensions = []
        for item in data.get("StockFlexItem") or []:
            flex = item.get("FlexId") or {}
            field = (flex.get("FlexNumber") or "").strip()
            if not field:
                try:
                    flex_id = int(flex.get("Id") or 0)
                except (TypeError, ValueError):
                    flex_id = 0
                if flex_id <= 0:
                    continue
                field = "FF%06d" % flex_id
            allowed = []
            for detail in item.get("StockFlexDetail") or []:
                value = str(
                    (detail.get("FlexEntryId") or {}).get("Number") or "").strip()
                if value and value not in allowed:
                    allowed.append(value)
            dimensions.append((field, allowed))
        return dimensions

    @api.model
    def _kingdee_stock_place_rows(self, client, warehouse_number):
        """Bins of a Kingdee warehouse as ``{"code": fid, "name": ..., "values": [...]}``.

        A bin is a combination of the warehouse bin dimensions; this reads the
        ``BD_FLEXVALUESDETAIL`` rows that match every dimension of the warehouse
        and names each one by its dimension values joined with ``/`` (the single
        dimension warehouses show the value itself, e.g. ``A000``).
        """
        data = self._kingdee_warehouse_view_data(client, warehouse_number)
        dimensions = self._kingdee_warehouse_bin_dimensions(data)
        if not dimensions:
            return []
        fields = ["FID"] + ["%s.FNumber" % field for field, _allowed in dimensions]
        conditions = []
        for field, allowed in dimensions:
            if allowed:
                quoted = ", ".join(
                    "'%s'" % value.replace("'", "''") for value in allowed)
                conditions.append("%s.FNumber in (%s)" % (field, quoted))
            else:
                conditions.append("%s.FNumber <> ''" % field)
        key_string = ",".join(fields)
        rows = []
        seen = set()
        for row in client.iter_bill_query(
                STOCK_FLEX_FORM_ID, key_string,
                filter_string=" and ".join(conditions),
                order_string="FID ASC", page_size=500):
            code = str(row.get("FID") or "").strip()
            if not code or code in seen:
                continue
            values = []
            for field, allowed in dimensions:
                value = str(row.get("%s.FNumber" % field) or "").strip()
                if not value or (allowed and value not in allowed):
                    values = []
                    break
                values.append(value)
            if not values:
                continue
            seen.add(code)
            rows.append({"code": code, "name": "/".join(values), "values": values})
        return rows

    @api.model
    def _kingdee_resolve_code_or_name(self, client, form_id, kind_label, value):
        """Resolve a Kingdee master value given as code or name to ``(code, name)``.

        The account owns its warehouses and departments; a user may type either
        the code (``05.01``, ``ZN0304``) or the name (``智能仪表成品仓``,
        ``生产部—智能仪表一车间``). A code match wins, then an enabled exact name
        match; a name shared by several records is refused with their codes so the
        user can pick the right one instead of the first row being sent.
        """
        value = (value or "").strip()
        if not value:
            return False, False
        escaped = value.replace("'", "''")
        fields = "FNumber,FName,FForbidStatus"
        rows = client.query_rows(
            client.bill_query(
                form_id, fields,
                filter_string="FNumber = '%s' or FName = '%s'" % (escaped, escaped),
                limit=100,
            ),
            fields,
        )

        def number(row):
            return (row.get("FNumber") or "").strip()

        def name(row):
            return (row.get("FName") or "").strip()

        def enabled(row):
            return (row.get("FForbidStatus") or "").strip() != "B"

        code_rows = [
            row for row in rows
            if number(row).lower() == value.lower()
        ]
        if code_rows:
            active = [row for row in code_rows if enabled(row)]
            if active:
                return number(active[0]), name(active[0])
            raise UserError(_(
                "The Kingdee %(kind)s %(value)s is disabled: pick an enabled one.",
                kind=kind_label, value=value))
        name_rows = [row for row in rows if name(row) == value]
        active = [row for row in name_rows if enabled(row)]
        if len(active) == 1:
            return number(active[0]), name(active[0])
        if len(active) > 1:
            matches = ", ".join(
                "%s (%s)" % (number(row), name(row)) for row in active)
            raise UserError(_(
                "The Kingdee %(kind)s name %(value)s matches several records "
                "(%(matches)s): enter the code instead.",
                kind=kind_label, value=value, matches=matches))
        if name_rows:
            raise UserError(_(
                "The Kingdee %(kind)s %(value)s is disabled: pick an enabled one.",
                kind=kind_label, value=value))
        raise UserError(_(
            "Kingdee did not find the %(kind)s %(value)s by its code or name.",
            kind=kind_label, value=value))

    @api.model
    def _kingdee_resolve_stock_place(self, client, warehouse_number, value):
        """Resolve a bin given as ``BD_FLEXVALUESDETAIL`` id or bin name.

        The name is the dimension value(s) shown by the warehouse (``A000``, or
        ``A/000`` for a two-dimension warehouse). Returns ``(id, name)``.
        """
        value = (value or "").strip()
        warehouse_number = (warehouse_number or "").strip()
        if not value:
            return False, False
        if not warehouse_number:
            raise UserError(_(
                "Fill in the Kingdee warehouse before the Kingdee bin."))
        if value.isdigit():
            parts = self._kingdee_stock_place_parts(client, value)
            if parts:
                return value, self._kingdee_place_name_from_parts(parts) or value
        rows = self._kingdee_stock_place_rows(client, warehouse_number)
        if not rows:
            raise UserError(_(
                "The Kingdee warehouse %(warehouse)s has no bin or does not manage bins.",
                warehouse=warehouse_number))
        wanted = [part.strip().lower() for part in value.split("/") if part.strip()]
        matches = []
        for row in rows:
            folded = [item.lower() for item in row["values"]]
            if len(wanted) == len(folded):
                if wanted == folded:
                    matches.append(row)
            elif len(wanted) == 1 and wanted[0] in folded:
                matches.append(row)
        if len(matches) == 1:
            return matches[0]["code"], matches[0]["name"]
        if len(matches) > 1:
            listed = ", ".join(
                "%s (%s)" % (row["code"], row["name"]) for row in matches)
            raise UserError(_(
                "The bin %(value)s of Kingdee warehouse %(warehouse)s matches "
                "several bins (%(matches)s): enter the bin id instead.",
                value=value, warehouse=warehouse_number, matches=listed))
        raise UserError(_(
            "Kingdee warehouse %(warehouse)s has no bin named %(value)s.",
            warehouse=warehouse_number, value=value))

    def _kingdee_place_name_from_parts(self, parts):
        """Display name of a bin from its dimension parts (``A000``)."""
        names = [
            parts[dim]["FNumber"] for dim in STOCK_FLEX_DIMENSIONS
            if dim in parts
        ]
        return "/".join(names)

    def _kingdee_material_place_fields(self, client, warehouse_number):
        """Save keys of the material bin (``FStockPlaceId``), empty when none.

        A bin read from Kingdee is sent back as its dimension values; a new
        material without one takes the default bin of its warehouse when the
        warehouse manages bins. The caller must put ``FStockId`` before these keys:
        writing the warehouse clears the bin in the account.
        """
        self.ensure_one()
        place = (self.kingdee_stock_place_id or "").strip()
        if place:
            parts = self._kingdee_stock_place_parts(client, place)
            if not parts:
                raise UserError(_(
                    "The Kingdee bin %(bin)s of %(product)s has no bin dimension: "
                    "refresh the material from Kingdee or clear the bin.",
                ) % {"bin": place, "product": self.display_name})
        elif not warehouse_number:
            return {}
        else:
            parts = self._kingdee_warehouse_place_parts(client, warehouse_number)
        if not parts:
            return {}
        return {
            "FSTOCKPLACEID__%s" % dim: value for dim, value in parts.items()
        }

    def _kingdee_resolve_reference_vals(self, vals):
        """Turn warehouse, bin and workshop names typed by a user into account codes.

        The Kingdee tab keeps the account code (and the name beside it), but a
        user may type the name (``智能仪表成品仓``, ``A000``, ``生产部—智能仪表一车间``).
        The name is resolved against the account when the record is written so the
        stored pair stays canonical and the push sends codes Kingdee accepts.
        """
        fields = {"kingdee_stock_number", "kingdee_stock_place_id",
                  "kingdee_workshop_number"}
        if (not fields & set(vals)
                or self.env.context.get("sn_kingdee_syncing")
                or self.env.context.get("sn_kingdee_skip_reference_resolve")):
            return vals
        client = self.env["sn.wsd.kingdee.client"]
        sample = self[:1]
        if "company_id" in self._fields and sample.company_id:
            client = sample.with_company(sample.company_id).env["sn.wsd.kingdee.client"]
        if not client.is_enabled():
            return vals
        values = dict(vals)
        stored_names = {
            "kingdee_stock_number": (
                (sample.kingdee_stock_number or "").strip(),
                (sample.kingdee_stock_name or "").strip(),
            ),
            "kingdee_workshop_number": (
                (sample.kingdee_workshop_number or "").strip(),
                (sample.kingdee_workshop_name or "").strip(),
            ),
        }
        for field, name_field, form_id, kind in (
                ("kingdee_stock_number", "kingdee_stock_name",
                 STOCK_FORM_ID, _("warehouse")),
                ("kingdee_workshop_number", "kingdee_workshop_name",
                 DEPARTMENT_FORM_ID, _("workshop"))):
            if field not in vals:
                continue
            raw = (vals.get(field) or "").strip()
            stored_code, stored_name = stored_names[field]
            if not raw:
                values[field] = False
                values[name_field] = False
            elif raw == stored_code and stored_name:
                values[field] = stored_code
                values[name_field] = stored_name
            elif raw == stored_name and stored_code:
                values[field] = stored_code
                values[name_field] = stored_name
            else:
                try:
                    code, name = self._kingdee_resolve_code_or_name(
                        client, form_id, kind, raw)
                except UserError:
                    raise
                except Exception as err:  # noqa: BLE001 - keep raw input if offline
                    _logger.warning(
                        "Could not resolve Kingdee %s %s: %s", kind, raw, err)
                else:
                    values[field] = code
                    values[name_field] = name
        if "kingdee_stock_place_id" in vals:
            raw = (vals.get("kingdee_stock_place_id") or "").strip()
            stored_id = (sample.kingdee_stock_place_id or "").strip()
            stored_name = (sample.kingdee_stock_place_name or "").strip()
            if not raw:
                values["kingdee_stock_place_id"] = False
                values["kingdee_stock_place_name"] = False
            elif raw == stored_id and stored_name:
                values["kingdee_stock_place_id"] = stored_id
                values["kingdee_stock_place_name"] = stored_name
            elif raw == stored_name and stored_id:
                values["kingdee_stock_place_id"] = stored_id
                values["kingdee_stock_place_name"] = stored_name
            else:
                warehouse = (
                    values.get("kingdee_stock_number", sample.kingdee_stock_number)
                    or "").strip()
                if not warehouse:
                    raise UserError(_(
                        "Fill in the Kingdee warehouse before the Kingdee bin."))
                try:
                    place_id, name = self._kingdee_resolve_stock_place(
                        client, warehouse, raw)
                except UserError:
                    raise
                except Exception as err:  # noqa: BLE001 - keep raw input if offline
                    _logger.warning(
                        "Could not resolve Kingdee bin %s: %s", raw, err)
                else:
                    values["kingdee_stock_place_id"] = place_id
                    values["kingdee_stock_place_name"] = name
        return values

    def _kingdee_normalize_reference_fields(self):
        """Resolve names stored before the write rule existed, right before a push.

        A record written before the name resolution, or imported with a name in
        the code field, would send that name as a reference and Kingdee answers
        "传递的编码值不存在". Resolving it here keeps the push working and stores
        the canonical code and name pair.
        """
        self.ensure_one()
        client = self.env["sn.wsd.kingdee.client"]
        updates = {}
        stock = (self.kingdee_stock_number or "").strip()
        stock_name = (self.kingdee_stock_name or "").strip()
        if stock and (not stock_name or stock_name == stock):
            number, name = self._kingdee_resolve_code_or_name(
                client, STOCK_FORM_ID, _("warehouse"), stock)
            if number != stock:
                updates["kingdee_stock_number"] = number
            if name:
                updates["kingdee_stock_name"] = name
            stock = number
        workshop = (self.kingdee_workshop_number or "").strip()
        workshop_name = (self.kingdee_workshop_name or "").strip()
        if workshop and (not workshop_name or workshop_name == workshop):
            number, name = self._kingdee_resolve_code_or_name(
                client, DEPARTMENT_FORM_ID, _("workshop"), workshop)
            if number != workshop:
                updates["kingdee_workshop_number"] = number
            if name:
                updates["kingdee_workshop_name"] = name
        place = (self.kingdee_stock_place_id or "").strip()
        place_name = (self.kingdee_stock_place_name or "").strip()
        if place and (not place_name or not place.isdigit()):
            place_id, name = self._kingdee_resolve_stock_place(client, stock, place)
            if place_id != place:
                updates["kingdee_stock_place_id"] = place_id
            if name:
                updates["kingdee_stock_place_name"] = name
        if updates:
            self.with_context(sn_kingdee_syncing=True).write(updates)
        return True

    def _kingdee_check_ready(self):
        """Refuse a new material without its default warehouse.

        Kingdee defaults the warehouse of several documents from the material
        (``FStockId``); pushing a material without one leaves those documents
        without a warehouse and, in a warehouse that manages bins, without a bin.
        """
        super()._kingdee_check_ready()
        self.ensure_one()
        if (not self._kingdee_material_existing()
                and not (self.kingdee_stock_number or "").strip()):
            raise UserError(_(
                "Please fill in the Kingdee warehouse (Kingdee tab) of %s before "
                "pushing it to Kingdee.") % self.display_name)

    def _kingdee_payload(self, client):
        """Return the material Save payload.

        Header fields are sent flat, the group fields are nested under the entity
        the metadata declares for them; see ``MATERIAL_FIELD_ENTITY``.

        A material the account already holds (it carries a Kingdee number or id) only
        receives the values this record owns. The defaults of Settings are what a
        **new** material is created with; sending them over an existing one changes
        its category, group, type or unit in the account, which the account may accept
        silently (its classification no longer matches) or refuse once the material has
        transactions. An empty value of an existing material is therefore left out of
        the payload instead of being replaced by a default.
        """
        self.ensure_one()
        number = self._kingdee_save_target_number()
        existing = self._kingdee_material_existing()
        # Kingdee requires the unit fields on a new material: they are what links it
        # to BD_UNIT. The same unit is applied to the base, store, purchase and
        # sale fields unless the product overrides it.
        unit = ((self.kingdee_unit_number or "").strip() if existing
                else self._kingdee_unit(client))
        erp_cls = (self.kingdee_erp_cls_id or "").strip()
        if not erp_cls and not existing:
            erp_cls = client.get_setting("erp_cls_id")
        suite = (self.kingdee_suite or "").strip()
        if not suite and not existing:
            suite = "0"
        category = self._kingdee_category_code()
        if not category and not existing:
            category = client.get_setting("category_number")
        group = self._kingdee_group_number()
        if not group and not existing:
            group = client.get_setting("material_group")
        values = dict(MATERIAL_PRESET_FIELDS)
        values.update({
            "FCreateOrgId": {"FNumber": client.get_default_org("create")},
            "FUseOrgId": {"FNumber": client.get_default_org("use")},
            "FNumber": number,
            "FName": (self.name or "").strip() or number,
        })
        if erp_cls:
            values["FErpClsID"] = erp_cls
        if suite:
            values["FSuite"] = suite
        if category:
            values["FCategoryID"] = {"FNumber": category}
        if unit:
            for field in ("FBaseUnitId", "FStoreUnitID", "FPurchaseUnitId",
                          "FPurchasePriceUnitId", "FSaleUnitId", "FSalePriceUnitId",
                          "FMinIssueUnitId"):
                values[field] = {"FNumber": unit}
        if group:
            # The platform metadata marks FMaterialGroup as mandatory, the account
            # metadata does not (fields_master.csv: 必录 empty for this field, which
            # is why the master index counts 35 mandatory fields here and the
            # platform tree counts 36). Sending it keeps the material in its group;
            # when nothing is known it is left out and Kingdee keeps its own.
            values["FMaterialGroup"] = {"FNumber": group}
        # 规格型号: the header field the account shows beside the name. A material
        # the account already holds receives the Odoo value even when it is empty:
        # a specification cleared in the MES has to clear the one kept there. A new
        # material still omits an empty value, since there is nothing to erase.
        specification = (self.material_specification or "").strip() \
            if "material_specification" in self._fields else ""
        if specification or self._kingdee_has_account_copy():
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
        # 重量: Odoo keeps one weight per product (kg, see product.weight_in_lbs),
        # while the account keeps gross and net weight separately. Both take the
        # single Odoo value; zero means not set and is left out like the other
        # optional fields so a blank value never erases what the account holds.
        weight = self.weight or 0.0
        if weight:
            values["FGROSSWEIGHT"] = weight
            values["FNETWEIGHT"] = weight
        # 默认工艺路线: reference to the active mes.route by its Kingdee route
        # number (ENG_Route FNumber, SubHeadEntity5.FDefaultRouting). A route not
        # yet in the account or belonging to another company is left out rather
        # than sending a reference Kingdee cannot resolve.
        default_route = self.mes_default_route_id
        if (default_route and default_route.state == "active"
                and not default_route.is_mo_override
                and default_route.kingdee_sync_state in KINGDEE_MATERIAL_ROUTE_STATES
                and (not default_route.company_id or not self.company_id
                     or default_route.company_id == self.company_id)):
            route_number = (default_route._kingdee_number() or "").strip()
            if route_number:
                values["FDefaultRouting"] = {"FNumber": route_number}
        # 图片: the account shows a material picture from its file server or from its
        # database. The WebAPI only writes the database one, so the picture is
        # uploaded to the file service first (the account validates the user token of
        # a login, see ``file_service_token()``) and the material points at the
        # returned file id (图片(文件服务器)); an account without a login password
        # keeps the picture in its database (FImage1, storage type A). It travels
        # only when it changed: a picture is tens of kilobytes and would otherwise
        # ride on every save of the material.
        image = self._kingdee_material_image()
        if image and self._kingdee_image_hash(image) != (self.kingdee_image_hash or ""):
            raw = base64.b64decode(image + "=" * (-len(image) % 4))
            file_id = client.upload_file(
                "%s.jpg" % ((self.default_code or "").strip() or self.id),
                raw, form_id=MATERIAL_FORM_ID, res_record=self)
            if file_id:
                values["FImgStorageType"] = "B"
                values["FImageFileServer"] = file_id
                # Clear the database copy: the account shows the storage its type
                # names, and a leftover FImage1 makes the material form fall back
                # to 图片(数据库).
                values["FImage1"] = ""
            else:
                values["FImgStorageType"] = "A"
                values["FImage1"] = image
        # Warehouse, bin and batch flag: the material defaults the account uses to
        # fill FStockId, FStockPlaceId and the batch flag of its documents. A new
        # material takes its warehouse, the default bin of that warehouse (when
        # bins are managed) and whether Odoo traces it by lot; an existing material
        # sends back what it holds, and its batch flag is never switched from here.
        # The warehouse key must precede the bin keys: writing the warehouse clears
        # the bin in the account.
        stock_number = (self.kingdee_stock_number or "").strip()
        if stock_number:
            values["FStockId"] = {"FNumber": stock_number}
        values.update(self._kingdee_material_place_fields(client, stock_number))
        if not existing:
            values["FIsBatchManage"] = self._kingdee_material_batch_managed()
        # Production workshop: the workshop of the material, from the material
        # itself or the workshop of its bill of materials for a new one.
        workshop_number = self._kingdee_material_workshop_number()
        if workshop_number:
            values["FWorkShopId"] = {"FNumber": workshop_number}
        master_id = (self.kingdee_master_id or "").strip()
        if master_id.isdigit():
            # An update is matched by the internal id of the account; sending only
            # the number would make Kingdee try to create a second material.
            values["FMATERIALID"] = int(master_id)
        payload = {}
        for field, value in values.items():
            entity = MATERIAL_FIELD_ENTITY.get(field)
            if not entity and field.startswith("FSTOCKPLACEID__"):
                entity = "SubHeadEntity1"
            if entity:
                payload.setdefault(entity, {})[field] = value
            else:
                payload[field] = value
        return payload

    @api.model
    def _kingdee_image_hash(self, image):
        """Fingerprint of a picture, to tell whether the account already has it."""
        return hashlib.sha1(image.encode("utf-8")).hexdigest()

    def _kingdee_material_image(self):
        """Base64 of the material picture, as the account stores it in its database.

        ``image_512`` is the thumbnail the account shows in its lists and forms, and
        keeps the Save payload small. Since 20.0 an Image field reads as a
        ``BinaryValue`` holding the raw picture, encoded once here; a raw or base64
        bytes/str value is still accepted, so every shape yields exactly one base64
        layer.
        """
        self.ensure_one()
        value = self.image_512 or self.image_1920
        if not value:
            return ""
        if isinstance(value, BinaryValue):
            return value.to_base64()
        if isinstance(value, bytes):
            if value.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n",
                                 b"GIF87a", b"GIF89a", b"RIFF")):
                return base64.b64encode(value).decode("ascii")
            try:
                value = value.decode("ascii")
            except UnicodeDecodeError:
                return base64.b64encode(value).decode("ascii")
        value = value.strip()
        if value.startswith("data:") and ";base64," in value:
            value = value.split(";base64,", 1)[1].strip()
        return "".join(value.split())

    @classmethod
    def _kingdee_data_from_view(cls, data, form_id=None):
        """Normalise a material ``View`` answer to the BillQuery key shape.

        A View answers ``Number`` / ``Name`` at its root and nests the entity
        values, so the query keys are translated through
        ``KINGDEE_MATERIAL_VIEW_KEYS`` before the lookup: read unchanged, a nested
        ``FNumber`` of the answer would stand for the material number (see the
        table above).
        """
        values = {}
        for key in cls._kingdee_query_fields_for(form_id):
            view_key = KINGDEE_MATERIAL_VIEW_KEYS.get(key, key)
            values[key] = cls._kingdee_text(cls._kingdee_nested_value(data, view_key))
        return values

    def _kingdee_prepare_save(self):
        """Save a material that already exists in the account by its id.

        An update is matched by ``FMATERIALID``; without it the account answers "a
        material with the same number already exists" and the push fails. The whole
        catalogue was linked by number (the import never reads an id), so the id is
        read back the first time a material is pushed instead of asking a human to
        refresh thousands of records by hand.

        A material whose internal reference was changed keeps its account identity
        (``kingdee_number``, master id) and is sent with the new ``FNumber``, so the
        account renames that material instead of creating another one. The new code
        is checked against the local catalogue and the account before saving.
        """
        self.ensure_one()
        old_number = (self.kingdee_number or "").strip()
        target_number = self._kingdee_save_target_number()
        if old_number and not (self.kingdee_master_id or "").strip():
            self._kingdee_read_master_id()
        if old_number and target_number and target_number != old_number:
            self._kingdee_check_material_rename(old_number, target_number)
        self._kingdee_normalize_reference_fields()
        return super()._kingdee_prepare_save()

    def _kingdee_check_material_rename(self, old_number, new_number):
        """Refuse a material code change the account or the catalogue cannot take."""
        self.ensure_one()
        domain = [("default_code", "=", new_number), ("id", "!=", self.id)]
        if self.company_id:
            domain.append(("company_id", "=", self.company_id.id))
        duplicate = self.with_context(active_test=False).search(domain, limit=1)
        if duplicate:
            raise UserError(_(
                "The material code %(number)s is already used by %(product)s.",
                number=new_number, product=duplicate.display_name))
        client = self.env["sn.wsd.kingdee.client"]
        rows = client.query_rows(
            client.bill_query(
                self._kingdee_active_form(), "FNumber,FDocumentStatus",
                filter_string="FNumber in ('%s', '%s')" % (
                    old_number.replace("'", "''"),
                    new_number.replace("'", "''"),
                ),
                limit=2,
            ),
            "FNumber,FDocumentStatus",
        )
        for row in rows:
            number = (row.get("FNumber") or "").strip()
            status = (row.get("FDocumentStatus") or "").strip()
            if number == new_number:
                raise UserError(_(
                    "The material code %(number)s already exists in Kingdee: "
                    "enter another material code.", number=new_number))
            if number == old_number and status in ("B", "C", "D"):
                raise UserError(_(
                    "The Kingdee material %(number)s is submitted or audited "
                    "(status %(status)s): un-audit it before changing its code.",
                    number=old_number, status=status))

    def _kingdee_read_master_id(self):
        """Store the internal id the account gives to this material, when it has one.

        A number the account does not hold yet is not an error: the caller then saves
        the material as a new one, which is what a first push does.
        """
        self.ensure_one()
        client = self.env["sn.wsd.kingdee.client"]
        number = self._kingdee_number()
        try:
            payload = client.view(self._kingdee_active_form(), number=number, res_record=self)
            result = client.get_result(payload)
        except KingdeeAuthenticationError:
            raise
        except Exception as err:  # noqa: BLE001 - an unknown material, not a failure
            _logger.info(
                "Kingdee material %s could not be read back before saving: %s", number, err)
            return False
        inner = result.get("Result") if isinstance(result.get("Result"), dict) else {}
        master_id = result.get("Id") or inner.get("Id")
        if not master_id:
            return False
        self.with_context(sn_kingdee_syncing=True).write({
            "kingdee_master_id": str(master_id),
        })
        return master_id

    @api.model
    def _kingdee_material_weight(self, data):
        """Weight of an imported material (kg), net weight first.

        Odoo keeps one weight per product, the account keeps the net weight
        and the gross weight separately (both equal the Odoo weight when pushed
        from here, see ``_kingdee_payload``). Zero or empty leaves the Odoo
        weight untouched, so a material without a weight in the account never
        erases the value maintained here.
        """
        for key in ("FNETWEIGHT", "FGROSSWEIGHT"):
            try:
                weight = float(data.get(key) or 0.0)
            except (TypeError, ValueError):
                continue
            if weight > 0.0:
                return weight
        return 0.0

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
        route_number = (data.get("FDefaultRouting.FNumber") or "").strip()
        if "kingdee_default_route_number" in self._fields:
            values["kingdee_default_route_number"] = route_number or False
        # Material defaults of the warehouse, the bin, the batch flag and the
        # workshop: the account is their master, so an empty value clears the
        # local copy instead of keeping a stale number a later push would send
        # back to the account.
        values["kingdee_stock_number"] = (
            (data.get("FStockId.FNumber") or "").strip() or False)
        values["kingdee_stock_name"] = (
            (data.get("FStockId.FName") or "").strip() or False)
        place_id = self._kingdee_flex_reference(data.get("FStockPlaceId"))
        values["kingdee_stock_place_id"] = str(place_id) if place_id else False
        if not place_id or not self or (
                (self.kingdee_stock_place_id or "").strip() != str(place_id)):
            values["kingdee_stock_place_name"] = False
        values["kingdee_batch_managed"] = self._kingdee_material_bool(
            data.get("FIsBatchManage"))
        values["kingdee_workshop_number"] = (
            (data.get("FWorkShopId.FNumber") or "").strip() or False)
        values["kingdee_workshop_name"] = (
            (data.get("FWorkShopId.FName") or "").strip() or False)
        suite = data.get("FSuite")
        if suite not in (None, False, ""):
            values["kingdee_suite"] = (
                "1" if str(suite).strip().lower() in ("1", "true", "yes") else "0")
        weight = self._kingdee_material_weight(data)
        if weight:
            values["weight"] = weight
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
    def _kingdee_default_route(self, route_number):
        """Resolve a Kingdee default route number to an active standard route.

        The account keeps the default route on the material (FDefaultRouting) and
        it may be a generic route or a route of another material, so the number is
        the authoritative link. A route not mirrored here yet, or not active, leaves
        the Odoo default empty instead of guessing one from the route's material.
        """
        number = (route_number or "").strip()
        if not number:
            return self.env["mes.route"].browse()
        Route = self.env["mes.route"].sudo()
        company = self.company_id if self else self.env.company
        domain = [
            ("code", "=", number),
            ("is_mo_override", "=", False),
            ("state", "=", "active"),
        ]
        route = Route.search(domain + [("company_id", "=", company.id)], limit=1)
        if not route:
            route = Route.search(domain + [("company_id", "=", False)], limit=1)
        return route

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
    # Reconciliation with the account
    # ------------------------------------------------------------------
    # (Odoo field, Kingdee key) compared by an audit. They are the values the account
    # owns: the ones the payload reads back, so "the two sides agree" means "a push
    # would not change anything". The Odoo product name is left out on purpose: it is
    # written to the account and the account's own name is kept on ``kingdee_name``.
    RECONCILE_FIELDS = (
        ("material_specification", "FSpecification"),
        ("mnemonic_code", "FMnemonicCode"),
        ("kingdee_material_group", "FMaterialGroup.FNumber"),
        ("kingdee_category_number", "FCategoryID.FNumber"),
        ("kingdee_unit_number", "FBaseUnitId.FNumber"),
        ("kingdee_erp_cls_id", "FErpClsID"),
        ("kingdee_suite", "FSuite"),
        ("kingdee_default_route_number", "FDefaultRouting.FNumber"),
    )

    @api.model
    def _kingdee_audit_materials(self, filter_string="", limit=0, company=None, sample=10):
        """Compare the linked products of a company with its Kingdee account.

        Read only. Every material of the account is matched the same way an import
        matches it (number, inside the company), and the values of
        ``RECONCILE_FIELDS`` are compared. A product the account does not list any more
        is reported too, since its number can no longer be pushed.

        :return dict: counters ``read`` / ``matched`` / ``different`` / ``missing`` /
            ``orphans``, the first ``sample`` differences and orphan numbers.
        """
        model = self.with_company(company) if company else self
        client = model.env["sn.wsd.kingdee.client"]
        if not client.is_enabled():
            raise UserError(_(
                "The Kingdee integration is not configured for %s.", model.env.company.name))
        pairs = [
            (odoo_field, key) for odoo_field, key in model.RECONCILE_FIELDS
            if odoo_field in model._fields
        ]
        summary = {"read": 0, "matched": 0, "different": 0, "missing": 0, "orphans": 0,
                   "errors": [], "details": [], "orphan_numbers": []}
        numbers = set()
        rows = client.iter_bill_query(
            model._kingdee_form_id,
            ",".join(model._kingdee_query_fields_for()),
            filter_string=(filter_string or "").strip(),
            order_string="FNumber",
        )
        for row in rows:
            if limit and summary["read"] >= limit:
                break
            summary["read"] += 1
            data = model._kingdee_data_from_row(row)
            number = (data.get("FNumber") or "").strip()
            if not number:
                continue
            numbers.add(number)
            try:
                record = model._kingdee_find_record(number, data=data)
            except Exception as err:  # noqa: BLE001 - reported, the audit goes on
                summary["errors"].append("%s: %s" % (number, err))
                continue
            if not record:
                summary["missing"] += 1
                continue
            summary["matched"] += 1
            differences = []
            for odoo_field, key in pairs:
                account_value = (data.get(key) or "").strip()
                odoo_value = (record[odoo_field] or "").strip()
                if account_value != odoo_value:
                    differences.append((odoo_field, odoo_value, account_value))
            if differences:
                summary["different"] += 1
                if len(summary["details"]) < sample:
                    summary["details"].append((number, record.display_name, differences))
        linked = model.search(
            model._kingdee_company_domain() + [("kingdee_number", "!=", False)])
        for product in linked:
            if (product.kingdee_number or "").strip() not in numbers:
                summary["orphans"] += 1
                if len(summary["orphan_numbers"]) < sample:
                    summary["orphan_numbers"].append(product.kingdee_number)
        return summary

    @api.model
    def _kingdee_reconcile_materials(self, filter_string="", limit=0, company=None,
                                     commit_every=0, dry_run=False):
        """Align the products of a company with its account, **without creating any**.

        The account is the reference for the values it owns (specification, mnemonic
        code, category, group, unit, material type), so a run makes the two sides agree
        again after a manual edit or an import of the wrong account. No product is
        created: a material the catalogue does not hold is reported by the audit
        (``_kingdee_audit_materials``) and stays out of this repair.

        A material the account keeps disabled is aligned as well: the run reads its
        link values, it never archives or re-enables the product.

        :param int commit_every: commit every N rows. For a catalogue wide run started
            from the shell, so the transaction does not hold the products for minutes.
        """
        model = self.with_company(company) if company else self
        return model._kingdee_import_records(
            filter_string=filter_string,
            limit=limit,
            update_existing=True,
            create_missing=False,
            include_disabled=True,
            dry_run=dry_run,
            commit_every=commit_every,
        )

    @api.model
    def _kingdee_audit_action(self):
        """Menu action: audit the materials of the current company."""
        summary = self._kingdee_audit_materials()
        company = self.env.company.name
        counts = {
            "company": company,
            "read": summary["read"],
            "matched": summary["matched"],
            "different": summary["different"],
            "missing": summary["missing"],
            "orphans": summary["orphans"],
        }
        lines = [_(
            "%(company)s: %(read)s material(s) read, %(matched)s linked here, "
            "%(different)s differ, %(missing)s unknown here, %(orphans)s linked to a "
            "number the account does not list.") % counts]
        for number, name, differences in summary["details"][:5]:
            lines.append("%s (%s): %s" % (number, name, ", ".join(
                "%s %r -> %r" % (field, odoo_value, account_value)
                for field, odoo_value, account_value in differences)))
        if summary["orphan_numbers"]:
            lines.append(_("Not in the account: %s") % ", ".join(summary["orphan_numbers"]))
        if summary["errors"]:
            lines.append(_("Errors: %s") % "; ".join(summary["errors"][:3]))
        return self._kingdee_notify(
            _("Kingdee"), "\n".join(lines),
            kind="danger" if summary["different"] or summary["errors"] else "success",
            sticky=bool(summary["different"] or summary["errors"]),
        )

    def action_kingdee_reconcile(self):
        """Read the selected materials again and align them with the account.

        Only the values the account owns are written, and no product is created. The
        run follows the selection: aligning a whole catalogue is a maintenance
        operation, run once from the shell (``_kingdee_reconcile_materials``) and
        checked with the audit action.
        """
        totals = {"created": 0, "updated": 0, "skipped": 0, "failed": 0}
        notices = []
        if not self:
            return self._kingdee_notify(
                _("Kingdee"), _("Select the materials to reconcile with Kingdee first."),
                kind="warning",
            )
        for company, records in self.grouped("company_id").items():
            numbers = [number for number in records.mapped("kingdee_number") if number]
            if not numbers:
                continue
            model = records.with_company(company)
            filter_string = "FNumber in (%s)" % ",".join(
                "'%s'" % number.replace("'", "''") for number in numbers)
            summary = model._kingdee_import_records(
                filter_string=filter_string, update_existing=True, create_missing=False)
            for key in totals:
                totals[key] += summary[key]
            notices.extend(summary["errors"])
        message = _(
            "Reconcile with Kingdee: %(updated)s material(s) aligned, %(skipped)s "
            "skipped, %(failed)s failed.") % totals
        if notices:
            message += "\n" + "\n".join(notices[:5])
        return self._kingdee_notify(
            _("Kingdee"), message, kind="danger" if notices else "success",
            sticky=bool(notices),
        )

    # ------------------------------------------------------------------
    # Numbering
    # ------------------------------------------------------------------
    def copy(self, default=None):
        """Duplicate without pushing the automatically allocated code.

        Odoo 19 does not copy the computed internal reference, so the create hook
        allocates the next serial for the copy. The copy is usually adjusted by
        hand (a code that does not follow the serial sequence), so the push waits
        for the code the user saves instead of creating the material in the
        account with a number that is immediately replaced.
        """
        return super(ProductTemplate, self.with_context(
            sn_kingdee_skip_auto_push=True)).copy(default=default)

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
        what the account identifies a material by; it is then written again when
        the variant did not carry it, since the template reads the reference of
        its variant.
        """
        for vals in vals_list:
            if not vals.get("company_id"):
                # A material belongs to a company: its Kingdee account is the one of
                # that company, and a shared product could not be pushed anywhere.
                vals["company_id"] = self.env.company.id
            if (vals.get("default_code") or "").strip():
                continue
            group = (vals.get("kingdee_material_group") or "").strip()
            if not group and isinstance(vals.get("categ_id"), int):
                # The Odoo category mirrors the group tree of the account, so the
                # number is allocated from the group the category stands for: a
                # material created from the product form needs nothing typed in the
                # Kingdee tab.
                group = self.env["product.category"].browse(
                    vals["categ_id"])._kingdee_effective_group_number()
            if not group:
                continue
            vals["default_code"] = self._kingdee_allocate_number(
                group, vals.get("kingdee_number_segment"))
        templates = super().create(vals_list)
        for template, vals in zip(templates, vals_list):
            number = (vals.get("default_code") or "").strip()
            if number and template.default_code != number:
                template.default_code = number
        if (templates._kingdee_auto_push_enabled()
                and not self.env.context.get("sn_kingdee_skip_auto_push")):
            templates._kingdee_defer_save()
        return templates

    @api.model
    def _kingdee_allocate_number(self, group, segment=None):
        """Next number of a material group and segment.

        The serial is allocated inside the **company**: two companies hold two
        catalogues whose numbers are independent (J.04.001.0002 is a solder paste in
        one and a solder sheet in the other), so counting the other company's serials
        would skip numbers and could hand out one already used there.
        """
        group = (group or "").strip()
        segment = (segment or "0").strip()
        if not group or not segment.isdigit():
            return False
        company = self.env.company
        prefix = "%s.%s" % (group, segment)
        # One writer at a time per prefix and company: two materials created in
        # parallel would otherwise read the same highest serial and be numbered twice.
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            ("%s@%s" % (prefix, company.id),),
        )
        domain = [("default_code", "=like", self._kingdee_like(prefix) + "%")]
        if "company_id" in self._fields:
            domain.append(("company_id", "=", company.id))
        codes = self.with_context(active_test=False).search(domain).mapped("default_code")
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
    def _kingdee_watched_fields(self, form_id=None):
        """Fields of a material the account reads (see ``_kingdee_payload``).

        ``categ_id`` is watched because the category is where the group and the
        inventory category of a material come from: moving a product to another
        category moves it to another group in the account. A material is one
        object, so ``form_id`` is not needed.
        """
        return ("default_code", "name", "uom_id", "categ_id",
                "kingdee_material_group", "kingdee_unit_number", "kingdee_erp_cls_id",
                "kingdee_suite",
                "kingdee_category_number", "material_specification", "brand_id",
                "mnemonic_code", "image_1920", "weight", "mes_default_route_id",
                "kingdee_stock_number", "kingdee_stock_place_id",
                "kingdee_workshop_number")

    def _kingdee_apply_payload(self, payload):
        """Keep the values the run sent when the record left them empty.

        The unit, type, category and group of a material are sent with the default
        of the account when the material carries none; writing them back is what
        makes the Kingdee tab show what the account actually holds.

        A group or an inventory category that came from the product **category** is
        not written back: the category stays the source of that value, so a product
        moved to another category is pushed to the group the new category stands for
        instead of staying pinned to the old one.
        """
        def sent(field):
            entity = MATERIAL_FIELD_ENTITY.get(field)
            value = (payload.get(entity) or {}).get(field) if entity else payload.get(field)
            return (value or {}).get("FNumber") if isinstance(value, dict) else value

        from_category = {}
        if self.categ_id:
            from_category = {
                "kingdee_material_group": self.categ_id._kingdee_effective_group_number(),
                "kingdee_category_number": self.categ_id._kingdee_effective_category_number(),
            }
        values = {}
        for field, odoo_field in (
                ("FMaterialGroup", "kingdee_material_group"),
                ("FBaseUnitId", "kingdee_unit_number"),
                ("FErpClsID", "kingdee_erp_cls_id"),
                ("FSuite", "kingdee_suite"),
                ("FCategoryID", "kingdee_category_number")):
            value = sent(field)
            if not value or (self[odoo_field] or "").strip():
                continue
            if from_category.get(odoo_field) == value:
                continue
            values[odoo_field] = value
        if not (self.kingdee_name or "").strip():
            name = (payload.get("FName") or "").strip()
            if name:
                values["kingdee_name"] = name
        stock_number = sent("FStockId")
        if stock_number and not (self.kingdee_stock_number or "").strip():
            values["kingdee_stock_number"] = stock_number
        workshop_number = sent("FWorkShopId")
        if workshop_number and not (self.kingdee_workshop_number or "").strip():
            values["kingdee_workshop_number"] = workshop_number
        batch_area = payload.get("SubHeadEntity1") or {}
        if "FIsBatchManage" in batch_area:
            values["kingdee_batch_managed"] = bool(batch_area.get("FIsBatchManage"))
        route_number = sent("FDefaultRouting")
        if (route_number and "kingdee_default_route_number" in self._fields
                and (self.kingdee_default_route_number or "").strip() != route_number):
            values["kingdee_default_route_number"] = route_number
        number = (self.default_code or "").strip()
        parts = number.split(".")
        if (len(parts) == 4 and parts[3][:1].isdigit()
                and parts[3][0] != "0"
                and (self.kingdee_number_segment or "0") == "0"):
            values["kingdee_number_segment"] = parts[3][0]
        if values:
            self.with_context(sn_kingdee_syncing=True).write(values)
        image = payload.get("FImage1") or payload.get("FImageFileServer")
        if image:
            # Remember the picture that was sent (a database image or the id of the
            # file just uploaded): it only travels again when it changes, instead of
            # riding on every save of the material.
            current = self._kingdee_material_image()
            if current:
                self.with_context(sn_kingdee_syncing=True).write({
                    "kingdee_image_hash": self._kingdee_image_hash(current),
                })
        if self.kingdee_specification_pending:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_specification_pending": False,
            })
        return True

    def _kingdee_has_account_copy(self):
        """Whether the account already holds a material this record may update.

        A synchronized state or a master id means a Save updates the material the
        account knows; a record that merely carries a derived number and was never
        synchronized is still a creation and keeps the "blank never erases" rule.
        """
        self.ensure_one()
        return bool((self.kingdee_master_id or "").strip()
                    or self.kingdee_sync_state in KINGDEE_SYNCED_STATES
                    or self.kingdee_sync_state == "modified")

    def _kingdee_base_values(self, data, form_id=None):
        """Keep a specification changed here instead of the account's older one."""
        values = super()._kingdee_base_values(data, form_id=form_id)
        if self and self.kingdee_specification_pending:
            values.pop("material_specification", None)
        return values

    def _kingdee_import_done(self, data, form_id=None):
        """Keep a pending specification marked for its push after a read-back."""
        result = super()._kingdee_import_done(data, form_id=form_id)
        if self and "mes_default_route_id" in self._fields:
            route_number = (data.get("FDefaultRouting.FNumber") or "").strip()
            route = self._kingdee_default_route(route_number)
            for variant in self.product_variant_ids:
                if variant.mes_default_route_id != route:
                    variant.with_context(sn_kingdee_syncing=True).write({
                        "mes_default_route_id": route.id or False,
                    })
        if self and self.kingdee_specification_pending:
            self.with_context(sn_kingdee_syncing=True).write({
                "kingdee_sync_state": "modified",
                "kingdee_sync_message": _("Changed in Odoo: waiting to update Kingdee."),
                "kingdee_auto_push_attempts": 0,
                "kingdee_auto_push_retry_at": False,
            })
        return result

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

    def _kingdee_mark_specification_changed(self):
        """Flag linked materials whose specification changed here for the next push."""
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        records = self.filtered(lambda record: record._kingdee_has_account_copy())
        if not records:
            return False
        records.with_context(sn_kingdee_syncing=True).write({
            "kingdee_specification_pending": True,
            "kingdee_sync_state": "modified",
            "kingdee_sync_message": _("Changed in Odoo: waiting to update Kingdee."),
            "kingdee_auto_push_attempts": 0,
            "kingdee_auto_push_retry_at": False,
        })
        return True

    def _kingdee_defer_specification_push(self):
        """Send a changed specification after the commit, material switch or not.

        The specification is a value the account reads; a material the account
        already holds is sent as soon as it changes here, so clearing or editing it
        does not wait for a manual click on Materials. A configured account is
        required, which ``require_auto_push=False`` checks.
        """
        if (self.env.context.get("sn_kingdee_syncing")
                or self.env.context.get("sn_kingdee_no_auto_push")):
            return False
        records = self.filtered(lambda record: record.kingdee_specification_pending)
        if not records:
            return False
        return records._kingdee_defer_save(force=False, require_auto_push=False)

    def _kingdee_mark_material_code_changed(self):
        """Flag linked materials whose internal reference differs from the account.

        The internal reference is the material code the account receives (see
        ``_kingdee_save_target_number``), so changing it has to send the renamed
        material. A material without an account copy or without an existing
        Kingdee number is left to its normal creation push.
        """
        if self.env.context.get("sn_kingdee_syncing"):
            return False
        records = self.filtered(
            lambda record: record._kingdee_has_account_copy()
            and (record.kingdee_number or "").strip()
            and (record.default_code or "").strip()
            and (record.default_code or "").strip()
            != (record.kingdee_number or "").strip())
        if not records:
            return False
        records.with_context(sn_kingdee_syncing=True).write({
            "kingdee_sync_state": "modified",
            "kingdee_sync_message": _("Material code changed in Odoo: waiting to update Kingdee."),
            "kingdee_auto_push_attempts": 0,
            "kingdee_auto_push_retry_at": False,
        })
        return True

    def _kingdee_defer_code_push(self):
        """Send a changed material code after the commit, material switch or not.

        The material code is the identity value the account reads; when a linked
        material's reference differs from its Kingdee number it is sent as soon
        as it changes here, as long as an account is configured.
        """
        if (self.env.context.get("sn_kingdee_syncing")
                or self.env.context.get("sn_kingdee_skip_auto_push")
                or self.env.context.get("sn_kingdee_no_auto_push")):
            return False
        records = self.filtered(
            lambda record: record._kingdee_has_account_copy()
            and (record.kingdee_number or "").strip()
            and (record.default_code or "").strip()
            and (record.default_code or "").strip()
            != (record.kingdee_number or "").strip())
        if not records:
            return False
        return records._kingdee_defer_save(force=False, require_auto_push=False)

    def write(self, vals):
        """Send the material again when a field the account reads has changed."""
        vals = self._kingdee_resolve_reference_vals(vals)
        specification_changed = False
        if "material_specification" in vals:
            specification = (vals.get("material_specification") or "").strip()
            specification_changed = any(
                (record.material_specification or "").strip() != specification
                for record in self)
        if "kingdee_stock_number" in vals and "kingdee_stock_place_id" not in vals:
            # A bin belongs to one warehouse: changing the warehouse drops the bin
            # read from the old one so the push resolves the bin of the new one.
            stock_number = (vals.get("kingdee_stock_number") or "").strip()
            if any((record.kingdee_stock_number or "").strip() != stock_number
                   for record in self):
                vals = dict(vals)
                vals["kingdee_stock_place_id"] = False
                vals["kingdee_stock_place_name"] = False
        if (not self.env.context.get("sn_kingdee_template_writing")
                and {"default_code", "mes_default_route_id", "weight"} & set(vals)):
            result = super(ProductTemplate, self.with_context(
                sn_kingdee_template_writing=True)).write(vals)
        else:
            result = super().write(vals)
        if "uom_id" in vals:
            self._kingdee_carry_unit_number()
        if {"kingdee_workshop_number", "company_id"} & set(vals):
            # The workshop the account states drives the operation type of the bills
            # of materials: the bill is what a manufacturing order is built on.
            self._sn_apply_bom_operation_type()
        if specification_changed:
            self._kingdee_mark_specification_changed()
        if "default_code" in vals:
            self._kingdee_mark_material_code_changed()
        auto_pushed = False
        if not self.env.context.get("sn_kingdee_skip_auto_push"):
            auto_pushed = self._kingdee_auto_push_after_write(vals)
        if specification_changed and not auto_pushed:
            self._kingdee_defer_specification_push()
        if "default_code" in vals and not auto_pushed:
            self._kingdee_defer_code_push()
        if "active" in vals:
            # Archiving is not a field the account reads: it moves the disable state
            # (FForbidStatus), a business operation of its own.
            self._kingdee_defer_visibility()
        return result

    # ------------------------------------------------------------------
    # Archived materials: disabling the material in the account
    # ------------------------------------------------------------------
    def _kingdee_visibility_target(self):
        """Operation matching the archive flag of the material.

        A material archived here is no longer issued, so the account must stop
        proposing it: it is disabled there. Unarchiving gives it back to production,
        so a material **this module** disabled for that reason is enabled again; one
        the team disabled by hand, here or in the account, is left alone
        (``kingdee_forbidden_by_archive`` tells them apart).
        """
        if not self.active:
            return "Forbid"
        return "Enable" if self.kingdee_forbidden_by_archive else None

    def _kingdee_save_record(self):
        """Disable an archived material instead of saving it again.

        The manual push, the push after a write and the scheduled retry all land
        here: sending an archived material again would only refresh one the account
        should no longer propose.
        """
        if (self._kingdee_visibility_target() == "Forbid"
                and (self.kingdee_number or "").strip()):
            self._kingdee_apply_visibility("Forbid", by_archive=True)
            return
        super()._kingdee_save_record()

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
        if not self.env["sn.wsd.kingdee.account"].sudo()._any_sync_enabled():
            _logger.info("Kingdee material refresh skipped: the integration is disabled.")
            return False
        domain = [
            ("kingdee_number", "!=", False),
            ("kingdee_specification_pending", "=", False),
        ]
        disabled = self.env["sn.wsd.kingdee.account"].sudo()._sync_disabled_company_ids()
        if disabled:
            domain.append(("company_id", "not in", list(disabled)))
        products = self.search(
            domain,
            limit=CRON_BATCH_SIZE,
            order="kingdee_last_sync_at asc, id asc",
        )
        if not products:
            _logger.info("Kingdee material refresh skipped: no linked material found.")
            return False
        products.action_kingdee_pull()
        return True

    # ------------------------------------------------------------------
    # Pickers (warehouse, bin, workshop from the live account)
    # ------------------------------------------------------------------
    def action_kingdee_pick_stock(self):
        return self._kingdee_open_picker("stock")

    def action_kingdee_pick_place(self):
        return self._kingdee_open_picker("place")

    def action_kingdee_pick_workshop(self):
        return self._kingdee_open_picker("workshop")

    def _kingdee_open_picker(self, kind):
        """Open the live option list of the account for one reference field."""
        self.ensure_one()
        record = self.with_company(self.company_id) if self.company_id else self
        client = record.env["sn.wsd.kingdee.client"]
        if not client.is_enabled():
            raise UserError(_(
                "Kingdee synchronization is not enabled for this company."))
        warehouse_number = False
        if kind == "place":
            warehouse = (self.kingdee_stock_number or "").strip()
            if not warehouse:
                raise UserError(_(
                    "Fill in the Kingdee warehouse before selecting the Kingdee bin."))
            warehouse_number, _name = self._kingdee_resolve_code_or_name(
                client, STOCK_FORM_ID, _("warehouse"), warehouse)
        picker = self.env["sn.wsd.kingdee.picker"].create({
            "product_tmpl_id": self.id,
            "kind": kind,
            "warehouse_number": warehouse_number,
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Select in Kingdee"),
            "res_model": "sn.wsd.kingdee.picker",
            "res_id": picker.id,
            "view_mode": "form",
            "target": "new",
        }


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

    def copy(self, default=None):
        """Duplicate through the template without pushing the generated code."""
        return super(ProductProduct, self.with_context(
            sn_kingdee_skip_auto_push=True)).copy(default=default)

    def write(self, vals):
        """Push the template when a variant form changes a material field."""
        if self.product_tmpl_id and (
                {"kingdee_stock_number", "kingdee_stock_place_id",
                 "kingdee_workshop_number"} & set(vals)):
            vals = self.product_tmpl_id[:1]._kingdee_resolve_reference_vals(vals)
        result = super().write(vals)
        if (self.env.context.get("sn_kingdee_template_writing")
                or self.env.context.get("sn_kingdee_syncing")):
            return result
        watched = {name: vals[name] for name in (
            "default_code", "mes_default_route_id", "weight",
            "kingdee_stock_number", "kingdee_stock_place_id",
            "kingdee_workshop_number") if name in vals}
        if watched:
            for template in self.product_tmpl_id:
                if "default_code" in watched:
                    template._kingdee_mark_material_code_changed()
                auto_pushed = False
                if not self.env.context.get("sn_kingdee_skip_auto_push"):
                    auto_pushed = template._kingdee_auto_push_after_write(watched)
                if "default_code" in watched and not auto_pushed:
                    template._kingdee_defer_code_push()
        return result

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

    def action_kingdee_pick_stock(self):
        return self.product_tmpl_id.action_kingdee_pick_stock()

    def action_kingdee_pick_place(self):
        return self.product_tmpl_id.action_kingdee_pick_place()

    def action_kingdee_pick_workshop(self):
        return self.product_tmpl_id.action_kingdee_pick_workshop()
