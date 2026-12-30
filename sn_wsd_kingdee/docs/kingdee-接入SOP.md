# 金蝶云星空对接 SOP（新增单据 / 基础资料必读）

> 目标：把"接一张新单据"变成一条固定工序。每张单据**只写两样东西**——识别编码与 payload
> （`_kingdee_number()` 与 `_kingdee_payload()`）；状态字段、动作、逐条错误隔离、日志、通知
> 全部由 `sn.wsd.kingdee.sync.mixin` 提供。
>
> 样板：物料 `models/product_template.py`（有子实体嵌套）、客户 `models/res_partner.py`（最小集）。

## 0. 一次性准备

| 项 | 位置 / 做法 |
| :--- | :--- |
| 凭据 | 设置 → Kingdee：`Server URL`（以 `/k3cloud/` 结尾）、`Account ID`、`User Name`、`App ID`、`App Secret` |
| 组织 | 同页 `Create Organization`（`FCreateOrgId`，多组织账套必填）、`Use Organization`（`FUseOrgId`，留空取前者） |
| 离线契约 | `odoo-kingdee/data/kingdee-openapi/`：**`fields_master.csv`（权威主索引，90,327 字段：字段名 / 必录 / 枚举 / 引用对象，**以账套为准**）**、`kingdee_api_catalog.csv`（28,595 接口）、`metadata/{formId}.json`（**平台登记版**完整字段树，仅需实体树时才用） |
| 探针（离线） | `tools/probe_form.py <formId>`：实体树、**账套必录**、引用目标、枚举取值、payload 骨架（默认读主索引；`--legacy` 才读平台版树） |
| 探针（在线，只读） | `tools/probe_live.py`：用 `odoo-bin shell < tools/probe_live.py` 跑，采真实值（枚举优先查主索引） |
| 试推（在线，**会写**） | `tools/try_save_customer.py`：直连 WebAPI 建一条 `ZZ-TEST-*` 客户 → 回读 → 删除，用来验证「元数据标的必录是否真的拦」。需 5 个 `KD_*` 环境变量（与 MCP 同名） |
| 纪律 | 测试数据一律 `ZZ-TEST-*` 前缀，验收后删除；**任何 formId/字段名都要有出处**，禁止凭命名习惯或 SDK demo 推测 |

## 1. 八步工序

| # | 步骤 | 命令 / 做法 | 产出与判据 |
| :---: | :--- | :--- | :--- |
| 1 | 定边界 | 与业务确认 | 方向（出站/入站）、对象、触发方式、幂等键、归属组织 |
| 2 | 查 formId 与操作 | `python tools/kingdee_catalog.py search 客户` → `ops BD_Customer` | 真实 formId + 操作清单（`Save/Submit/Audit/UnAudit/Delete/Push…`） |
| 3 | 查必录与字段树 | `python tools/kingdee_fields.py must BD_Customer`；`python tools/probe_form.py BD_Customer` | **账套**必录清单（含 `entityKey`、`lookUpObjectID`、枚举取值）+ payload 骨架。两个工具都读主索引 `fields_master.csv`，**不要改去读平台版 `metadata/`**（必录会偏少） |
| 4 | 只读对齐真实数据 | 改 `tools/probe_live.py` 的 `FORM_ID/FIELD_KEYS`，走 `iter_bill_query` | 字段确有值；**枚举取值**（元数据不含 options，只能实测） |
| 5 | 定嵌套结构 | 看元数据 `entityKey` | 单据头平铺、子实体按 entityKey 嵌套（实测：`FBillHead` 的字段也要平铺） |
| 6 | 可写字段探测 | 逐字段加入 payload 试 `Save`，被拒即剔除 | 一份该账套**真能写**的字段集（必录 ≠ 可写） |
| 7 | 试推 → 回读 → 删除 | `Save` → `View`/`BillQuery` 比对 → `Delete`；客户可直接跑 `python tools/try_save_customer.py`（自带 `ZZ-TEST-*` 命名、回读与自动清理） | 回读逐字段一致；测试数据不留痕 |
| 8 | 落模块 | 见下节 + 视图/动作/权限/译文/README | `-u` 零错误、表单可渲染、验收判据全过 |

**两步不能省**：第 4 步（只读对齐，否则类型/枚举错了后面全返工）与第 7 步（回读验收）。

## 2. mixin 契约：新单据要写什么

```python
class ResPartner(models.Model):
    _inherit = ["res.partner", "sn.wsd.kingdee.sync.mixin"]

    _kingdee_form_id = "BD_Customer"          # ① 金蝶业务对象

    def _kingdee_number(self):                # ② 识别编码（FNumber）
        return (self.kingdee_number or self.ref or "").strip()

    def _kingdee_payload(self, client):       # ③ 字段映射（含实体嵌套）
        return {...}
```

| 接口 | 必填 | 说明 |
| :--- | :---: | :--- |
| `_kingdee_form_id` | ✅ | 如 `BD_MATERIAL`、`BD_Customer` |
| `_kingdee_number()` | ✅ | 决定幂等：同编码 `Save` 即更新 |
| `_kingdee_payload(client)` | ✅ | 只放该账套**真能写**的字段；引用型一律 `{"FNumber": ...}` |
| `_kingdee_apply_readback(data)` | ⭕ | 回读后把额外字段写回 Odoo |
| `_kingdee_import_done(data)` | ⭕ | 导入/回写之后，写"落在**别的记录**上"的值（客户的开票银行账号是一条 `res.partner.bank`；税号要过 `base_vat` 校验，被拒只记日志不废整条） |

自动获得：`kingdee_number / kingdee_name / kingdee_master_id / kingdee_sync_state /
kingdee_last_sync_at / kingdee_sync_message / kingdee_log_ids` 状态字段、
`action_kingdee_save / submit / audit / unaudit / pull / delete`（列表批量动作同理）、
逐条 savepoint 隔离、通知、日志关联，以及 `UNIQUE(kingdee_number)` 约束。

## 3. 验收判据（每张单据都要过一遍）

| 项 | 判据 |
| :--- | :--- |
| 加载 | 本地与服务器 `-u sn_wsd_kingdee` **exit 0**、无 `ERROR/CRITICAL/Traceback` |
| 表单 | 该模型的 form 视图能渲染（可调用域会按模型解析，如 `kingdee_log_ids`） |
| 约束 | 目标表存在 `UNIQUE(kingdee_number)` 索引 |
| 重构回归 | 若动了 payload 代码：**改动前后 payload 逐字段一致**（见 §5） |
| 接口 | `Test Connection` 提示"凭据已通过 `BD_MATERIAL` 查询校验"；`Sync Logs` 无 error |
| 回读 | `Save` 后 `Refresh from Kingdee`，编码/名称/内码与该单据一致 |
| 清理 | 测试数据已在金蝶删除（表单上的 **Delete in Kingdee**），Odoo 测试记录已删 |
| 译文 | `zh_CN.po` 覆盖新串（0 未翻译、条目带 `#. module:` 注释与引用，否则 `-u` 会崩） |
| 服务 | `systemctl is-active odoo19` + 首页 200 |

## 4. 实测坑清单（都是踩过的）

| # | 坑 | 正确做法 |
| :---: | :--- | :--- |
| 1 | `GetDataCenters` **免鉴权**，凭据错也返回 | 验凭据用最轻量业务查询（本模块已内置） |
| 2 | `TopRowCount` 是**绝对终止行号**，不是页大小 | 用 `iter_bill_query()`；手写须 `StartRow + Limit` |
| 3 | `MsgCode` 语义官方未公开 | `1` 凭据错（**重试无效**）、`4` 表单不存在、`8` 参数为空、`9` 字段名不存在 |
| 4 | 元数据「必录」≠ WebAPI「可写」；**子实体的「必录」在子实体整体不传时不触发** | 第 6 步逐字段探测；以实测为准。实测 `BD_Customer`：账套元数据标 `FTTel`（联系人子实体 `FT_BD_CUSTCONTACT`）必录，但不传联系人子实体**仍能保存成功** —— 全量 349 条现网客户的 `FTTel` 都是空的。验证脚本：`tools/try_save_customer.py` |
| 5 | 子实体字段平铺被拒（如 `FErpClsID` 会被默认成"外购"） | 按 `entityKey` 嵌套；单据头字段平铺 |
| 6 | SDK demo 的 `FUserOrgId` 已失效 | 正确为 `FUseOrgId`；字段名一律查元数据 |
| 7 | 单次查询上限 2000 行 | 分页；`page_size` 默认 2000 |
| 8 | po 条目缺 `#. module:` 注释会让 `-u` 直接 255 崩 | 译文用 `trans_export()` 生成/合并，勿手改结构 |
| 9 | 多组织：单据落错组织 | 写入必带 `FCreateOrgId`/`FUseOrgId` |
| 10 | 密钥易外泄（明文入库、日志、终端） | 不进日志；终端输出只报长度；泄露后轮换 |
| 11 | **平台版元数据 ≠ 账套元数据**：`metadata/{formId}.json` 是开放平台**登记版**。实测 `BD_Customer` 平台版只标 3 项必录，账套版**另外**标了 `FSELLER`/`FSALDEPTID`/`FTTel` | **查主索引 `fields_master.csv`（账套优先），不要只读平台版树** —— `tools/probe_form.py` 默认已改读主索引。再按第 6 步用真实 `Save` 确认「必录 ≠ 可写」，并把账套的额外要求写进 `_kingdee_check_ready()` |
| 12 | **业务规则不在元数据里**：本账套的客户**必须先提交（Submit）再审核（Audit）**，销售部门还必须是**销售类**部门（如 `ZN0801` 销售一部，`ZN01` 总经办会被当成未填） | 第 4 步顺便读几条已有单据的真实取值；第 7 步按完整生命周期（Save→Submit→Audit→Un-audit→Delete）走一遍 |
| 13 | **本库「录价含税」**：`res.company.account_price_include = tax_included`（两家公司都是），`purchase/sale order line.price_unit` 已经是含税价；金蝶 `FPrice` 是**不含税单价**。按不含税发给 `FPrice` 再 `×(1+税率)` 算 `FTaxPrice`，税就被算了两遍 —— 实测 P00270：落成单价 2.10、含税单价 2.373、税额 13.65（应为 12.08），`AllAmountExceptDisCount` 118.65、`BillAllAmount_LC` 106.57 与 105 自相矛盾。**另：金蝶把未传的 `FTaxPrice` 当成 0**，只在税率 > 0 时才写 `FTaxPrice`/`FEntryTaxRate` 会让无税订单行的含税单价为空/0 —— 实测 P00364：单价 0.64/1.00、价税合计 320/500 正确，含税单价为 0；P00365（13% 税）正常 | 单价一律由金额反推：`FPrice = price_subtotal / 数量`、`FTaxPrice = price_total / 数量`（`kingdee_bill_mixin._kd_line_unit_prices()`）；**税率 0 也要发送 `FEntryTaxRate = 0` 与 `FTaxPrice`**，不得放在 `if rate:` 里；回读用 `_kingdee_bill_amounts()` 比对金额，并用 `_kingdee_bill_unit_prices()` / `_kingdee_readback_unit_prices()` 比对逐行单价（`_kingdee_price_difference()`） |
| 14 | **创建人/修改人/审核人取自 WebAPI 登录用户**。Save 接受 `"FCreatorId": {"FUserId": "<内码>"}` 和 `"FApproverId": {"FUserId": "<内码>"}`（传账号名会静默回落成登录用户），修改人仍由会话写入；本账套多数用户 `FUserAccount` 为空，无法「按人登录」。**不同账套的 `FUserId` 不同**（如倪泽慧1：中南 `678466` / 南锦 `627976`），且 **Push 转换生成的单据（收料通知、采购入库、来料检验、发货通知）创建人是集成会话用户**，不会自动带上 `FCreatorId` | 创建人按账套映射在 `sn.wsd.kingdee.user.map`（用户表单 Kingdee 页签 / `Kingdee → User Mapping`），`Kingdee: Map Users` 按账套自动预填登录名/姓名匹配；无金蝶账号的 Odoo 用户映射到岗位账号（`Role Account`），未单独映射时取账套上的默认岗位账号（`Role Creator Kingdee User ID`），推送前 `_kingdee_bill_check_creator()` / `_kingdee_bill_check_approver()` 校验，缺失直接报错，不再回落为集成账号；转换类单据在转换后由各自对齐 Save 携带 `FCreatorId` / `FApproverId`，审核后再用 `_kingdee_ensure_approver()` 回读校正审核人。采购入库单仓位维度须按金蝶元数据里的动态字段键 `FSTOCKLOCID__FF…`（大写，嵌套在 `FStockLocId` 下）发送，大小写不匹配会被金蝶忽略并报仓位维度为空。经办人用员工类字段承载（采购员 `FPurchaserId`、仓管员 `FStockerId`、销售员 `FSalerId`）；审核人如仍被金蝶工作流覆盖，需 BOS 操作插件改 `context.UserId` 或按人登录会话 |
| 15 | **两步审批的采购单不会自动推送**：`res.company.po_double_validation = two_step`（ZONE0 中南仪表）时，`button_confirm` 只把单据置为「等待批准」，自动推送按 `state == 'purchase'` 过滤，一单都不发；真正变成采购订单的是「批准」（`button_approve`）。实测 P00327：07:50 确认（倪泽慧）→ 08:21 批准（林克腾）→ 08:29 手工点同步才发出 | `purchase.order` 的 `button_confirm` **与** `button_approve` 都挂 `_kingdee_auto_push()`；延迟推送在自己的事务里再判一次待推送状态，避免一次业务事件排两次推送 |
| 16 | **物料 `View` 的根节点是 `Number`/`Name`，不是 `FNumber`/`FName`**，引用字段嵌在 `MaterialBase`/`MaterialGroup`/`MaterialProduce` 下。按查询键直接做嵌套查找会命中 `MaterialCMK[0].FBusinessType_CMK.FNumber`（本账套为 `001`），于是「从金蝶刷新」把产品的金蝶编码改成了 `001`。实测 P00358：两行采购明细发到金蝶，第 2 行物料 `001` 不存在，金蝶只落第 1 行，接口仍返回成功；收据 `WH/IN/01188` 当时未推送，否则同样丢行 | 入站刷新前先按对象翻译键：物料用 `KINGDEE_MATERIAL_VIEW_KEYS`（`product_template.py`），客户用 `KINGDEE_VIEW_KEYS`（`res_partner.py`）；`action_kingdee_pull()` 拒绝用回读编号重命名已链接记录；产品上的 `kingdee_number` 与 `default_code` 必须一致 |
| 17 | **`Save` 默认 `IsVerifyBaseDataField=False`，解析不了的明细行被静默丢弃**：接口返回 `IsSuccess=true`、单号与内码齐全，单据却没有那一行。只比金额的对账会把它当成"金额不一致"提示，单据仍被标成 `audited` | 推送前用一次 `FNumber in (...)` 确认物料存在（`_kingdee_verify_materials()`），离线校验物料号（`_kingdee_bill_check_materials()`），回读再比对明细行数（`_kingdee_bill_entry_count()` / `_kingdee_readback_entry_count()`）；行数不符按推送失败处理，不能标 `audited` |
| 18 | **已存在的单据只带 `FBillNo` 调 `Save` 会报「违反字段唯一性要求：编码唯一」**（实测 P00364 反审核后重推；XSDD26120134 首次推送成功后 Odoo 回写撞并发更新丢失内码，手工重推也报同样错误） | 已同步单据在 `kingdee_master_id` 保存了金蝶内码，`_kingdee_bill_payload()` 在 `FID` 为数字时随报文携带 `FID`，`Save` 才会更新原单而不是试图新建；没有内码时 `_kingdee_push_one()` 捕获「编码唯一」后按编号 `View` 金蝶已有单据并自动认领（回填编号、内码并回读分录内码）；已有关联记录则带 `FID` 重发 `Save`；推送结果写回或失败标记遇到 PostgreSQL 并发更新冲突时改在新事务落库（`_kingdee_finish_push_detached()` / `_kingdee_flag_push_failure_detached()`） |
| 19 | **复制产品后改物料编码，金蝶编码不跟随**：Odoo 19 复制不会复制计算字段 `default_code`，新建钩子先自动续编（如 `J.04.001.0019`）并可能已推到金蝶；随后手工改成 `J.04.001.9999`，旧逻辑 `_kingdee_number()` 优先 `kingdee_number` 且未监听 `default_code`，金蝶保持 `0019` | 物料编码以 `default_code` 为准：`_kingdee_save_target_number()` 用作 `FNumber`，已对接物料带 `FMATERIALID` 改名（不新建）；`default_code` 加入监听并触发改码推送；复制时不立即推送自动续编编码；改码前校验 Odoo/金蝶重复及金蝶已审核状态。升级不批量修正历史不一致编码 |

## 5. 重构时的 payload 回归（工具化做法）

改 `_kingdee_payload()`（例如抽公共基类）前，先在**服务器**上把当前 payload 存成基线：

```
odoo-bin shell -c /etc/odoo19.conf -d odoo19 --no-http < <(echo "$(cat)" <<'PY'
import base64, json
out = {}
for rec in env["product.template"].search([], limit=6, order="id"):
    try:
        number, model = rec._kingdee_prepare_save()
        out[str(rec.id)] = {"number": number, "model": model}
    except Exception as err:
        out[str(rec.id)] = {"error": str(err)}
print("PAYLOAD_B64=" + base64.b64encode(json.dumps(out, ensure_ascii=False, sort_keys=True).encode()).decode())
PY
)
```

部署改动后用同一段代码再算一次，逐字节比对（序列化时 `sort_keys=True`）。本模块抽 mixin 时即用此法
证明物料 payload **零变化**。

## 6. 已对接清单

| Odoo 模型 | formId | 必录 | 推送字段 | 默认值来源 |
| :--- | :--- | :---: | :--- | :--- |
| `product.template` | `BD_MATERIAL` | 35（账套版；平台版 36，多标 `FMaterialGroup`） | 最小集：组织 ×2、`FNumber`/`FName`、7 个计量单位、属性/类别/分组 + 20 项账套固定值；新建另写默认仓库 `SubHeadEntity1.FStockId`、仓位 `FStockPlaceId`（flex 维度键 `FSTOCKPLACEID__FF…`，排在仓库之后）、`FIsBatchManage`（按 Odoo 批次/序列号追溯）与生产车间 `SubHeadEntity5.FWorkShopId`（未填时取物料清单车间映射） | `kingdee_client.DEFAULTS` + 设置页 + 物料级覆盖；**分组与存货类别默认由产品分类推导**：`FMaterialGroup` 取 `categ_id` 对应分组编号，`FCategoryID` 取 `categ_id` 的存货类别（下级继承上级），物料上的同名字段优先；新建物料必须先填 `Kingdee Warehouse`，仓位留空取仓库默认仓位 `F_QNBG_Flex`（无则占位 `A000`）；已有物料只回传已读到的仓库/仓位/车间，不切换账套的批号开关 |
| `res.partner` | `BD_Customer` | **5**（账套版；平台版仅 3）。子实体 `FTTel` 虽标必录但**已实测不强制** | **双向**：组织 ×2、`FNumber`/`FName`、`FTRADINGCURRID`（结算币别）、`FSELLER`（销售员）、`FSALDEPTID`（销售部门）；出站另写 `FTEL`/`FADDRESS`/`FTAXREGISTERCODE` 与开票发货块 `FINVOICETITLE`/`FINVOICEBANKNAME`/`FINVOICEBANKACCOUNT`/`FINVOICETEL`/`FINVOICEADDRESS`/`F_QNBG_Text`/`F_QNBG_Remark`；入站另读 `FRECCONDITIONID` | `DEFAULTS.customer_*` + 设置页 + 伙伴级覆盖；销售员/销售部门须先配置，`_kingdee_check_ready()` 会提前报错。入站落点见 §6.2 |
| `res.partner` | `BD_Supplier` | **8**（账套版），其中 4 个在子实体 `FLocationInfo`（整块不传即不触发） | **双向**：编码/名称、禁用状态、`FGroup`（供应商分组）、`FFinanceInfo.FPayCurrencyId`（结算币别）；出站另写 `FBusinessInfo.FSettleTypeId`（结算方式）、`FFinanceInfo.FPayCondition`（付款条件，取 Odoo 供应商付款条款）、`FFinanceInfo.FTaxRegisterCode`、`FBaseInfo.FAddress`/`FSOCIALCRECODE`、`FBankInfo`（创建时）、`FLocationInfo`（地点名称/通讯地址/手机/联系人）；入站写 `supplier_rank`、结算方式与供应商付款条款 | 结算方式从 `BD_SETTLETYPE` 选项表选；付款条件用 Odoo 供应商付款条款（条款上存 `kingdee_pay_condition_number`）；组织信息见 §6.2 第 6 条 |
| `res.currency` | `BD_Currency` | **4**（`FName`/`FNumber`/`FCODE`/`FRoundType`） | **仅入站**：`FCODE`（ISO 码）、`FName`、`FSYSMBOL`（符号，Odoo 19 必填） | 按 ISO 码认领已有币别；`FRoundType` 是舍入模式，不映射 |
| `hr.department` | `BD_Department` | **3** | **仅入站**：编码、名称 | 部门在 Odoo 无编码字段，仅按 `kingdee_number` 匹配 |
| `uom.uom` | `BD_UNIT` | **3**（`FName`/`FUnitGroupId`/`FRoundType`） | **仅入站**：编码、名称、换算（`relative_uom_id` + `relative_factor`） | 按名称认领；换算链**一次读取两次遍历**，只添加不拆散（见 `models/uom_uom.py`） |
| `stock.location` | `BD_STOCK` | **6** | **仅入站**：编码、名称，落为 `usage='internal'` 的库位 | 不做成 `stock.warehouse`：那边短名只有 5 字符，装不下 `02.01禁用` |
| `stock.lot` | `BD_BatchMainFile` | **5** | **仅入站**：批号、所属物料（按金蝶编码解析） | 没有物料的批号明确报错；主档是历史档案，首次同步用 `Kingdee Filter` 收窄 |
| `hr.employee` | `BD_Empinfo` | **7** | **仅入站**：编码、姓名、部门、岗位 | 部门/岗位用 `_kingdee_linked()` 按金蝶编码解析，解析不到留空 |
| `hr.job` | `HR_ORG_HRPOST` | **9** | **仅入站**：编码、名称、所属部门 | 按名称认领；账套的生效/失效日期与角色实体不读 |
| `res.bank` | `BD_BANK` | **3** | **仅入站**：编码、名称 | 按名称认领（同币别按 ISO 码、单位按名称） |
| `account.payment.term` | `BD_RecCondition` | **2**（`FName`、`FCreateOrgId`；另有 `FUseOrgId`、`FAccountTimeJudge`、`FRECMETHOD`） | **仅入站**：编码、名称、分期（`FRate` 比例、`FISPREPAID` 预收、`FODMonth`/`FODDay` 到期日） | 先按 `kingdee_number`、再按**名称**认领已有条款（本账套 7 条中文条款已手工维护，不能建重复），缺的才新建：`rate`→百分比，预收→0 天，月→30 天；`SKTJ04_SYS` 按金额分期无法表达（百分比须合计 100%），跳过留人工 |

> 同一模型同步多个对象时，调度键是 **(方向, 金蝶对象)**，字段也按对象分列
> （见 `models/res_partner.py` 的 `_kingdee_form_fields`）：客户与供应商各有编码与状态，互不覆盖。

> 基础资料的整体清单、被引用次数、实施顺序与方向策略见 `docs/基础资料同步清单.md`。
> 单据（出站）见下节；报表（`GetSysReportData`）仍需先在金蝶保存查询方案。

## 6.1 单据推送（bill mixin）

单据与基础资料走两条骨架，区别只有四点（其余全部复用）：
`sn.wsd.kingdee.bill.mixin` 继承 `sn.wsd.kingdee.sync.mixin`。

| 差异 | 基础资料 | 单据 |
| :--- | :--- | :--- |
| 幂等键 | `FNumber`，编码由模型推导 | `FBillNo` = **Odoo 单据号**，重复 Save 即更新 |
| 生效方式 | 保存即生效 | 必须 `Submit → Audit` 才动库存与成本（映射行 `auto_audit`） |
| 组织 | `FCreateOrgId` / `FUseOrgId` | 单据自己的组织字段（`FStockOrgId`/`FPrdOrgId`/`FSaleOrgId`/`FPurchaseOrgId`） |
| 证明 | 回读编码/名称 | 回读 `FBillNo` + `FDocumentStatus` + 数量/金额，落 `kingdee_verified_at` |

落一张新单据只需：① 在 `sn.wsd.kingdee.bill.map` 加一行（kind + formId + 单据类型）② 在对应模型实现
`_kingdee_bill_kind()` 与 `_kingdee_bill_parts()` ③ 可选 `_kingdee_bill_required_settings()`。
触发、重试、告警、回读、日志、日报全部已有。

已接单据（映射数据见 `data/kingdee_bill_maps.xml`，单据类型来自本账套 `BOS_BillType` 实测）：

| Odoo 锚点 | kind | formId | 单据类型 | 数量字段 |
| :--- | :--- | :--- | :--- | :--- |
| `purchase.order` | `purchase_order` | `PUR_PurchaseOrder` | `CGDD01_SYS` | `FQty` |
| `stock.picking`（`in_type_id` 收货单，三步收货） | `receive_bill` | `PUR_ReceiveBill` | `SLD01_SYS` | `FActReceiveQty` |
| `qms.inspection`（`stage='iqc'`） | `inspection` | `QM_InspectBill` | `JYD001_SYS` | `FInspectQty` |
| `stock.picking`（`store_type_id` 上架单） | `receipt` | `STK_InStock` | `RKD01_SYS` | `FRealQty` |
| `stock.picking`（`sn_unstored_return_type_id`） | `vendor_return` | `PUR_MRB` | `TLD01_SYS` | `FRMREALQTY` |
| `sale.order` | `sale_order` | `SAL_SaleOrder` | `XSDD01_SYS` | `FQty` |
| `stock.picking`（`out_type_id`） | `delivery` | `SAL_OUTSTOCK` | `XSCKD01_SYS` | `FRealQty` |
| `stock.picking`（`out_type_id` + 退货单） | `sale_return` | `SAL_RETURNSTOCK` | `XSTHD01_SYS` | `FRealQty` |
| `stock.picking`（`other_in_type_id`） | `other_in` | `STK_MISCELLANEOUS` | `QTRKD01_SYS` | `FQty` |
| `stock.picking`（`other_out_type_id`） | `other_out` | `STK_MisDelivery` | `QTCKD01_SYS` | `FQty` |
| `stock.picking`（`int_type_id`） | `internal_transfer` | `STK_TransferDirect` | `ZJDB01_SYS` | `FQty` |
| `mrp.production` | `production_order` | `PRD_MO` | `SCDD03_SYS` | `FQty` |
| `mrp.production`（`subcontractor_id` 非空，委外 MO） | `subcontract_order` | `SUB_SUBREQORDER` | `WWDD01_SYS` | `FQty` |
| `purchase.order`（委外采购单） | `subcontract_purchase_order` | `PUR_PurchaseOrder` | `CGDD02_SYS` | `FQty` |
| `stock.picking`（`subcontracting_resupply_type_id` 委外发料） | `subcontract_issue` | `SUB_PickMtrl` | `WWLLD01_SYS` | `FActualQty` |
| `stock.picking`（委外收货单） | `subcontract_receive_bill` | `PUR_ReceiveBill` | `SLD03_SYS` | `FActReceiveQty` |
| `stock.picking`（委外上架单） | `subcontract_receipt` | `STK_InStock` | `RKD03_SYS` | `FRealQty` |
| `stock.picking`（`picking_type_issue_id`） | `mes_issue` | `PRD_PickMtrl` | `SCLLD01_SYS` | `FActualQty` |
| `stock.picking`（`picking_type_over_pick_id`） | `mes_over_pick` | `PRD_PickMtrl` | `SCLLD01_SYS` | `FActualQty` |
| `stock.picking`（`sn_production_return_type_id` 生产退料单） | `mes_return` | `PRD_ReturnMtrl` | `SCTLD01_SYS` | `FQty` |
| `stock.picking`（`picking_type_receipt_id`） | `mes_fg_receipt` | `PRD_INSTOCK` | `SCRKD02_SYS`（直接入库订单；汇报入库订单按源单用 `SCRKD01_SYS`） | `FRealQty` |
| `sn.purchase.expense.payable`（采购 → 订单 → Expense Payables） | `expense_payable` | `AP_Payable` | `YFD02_SYS` | 无单一数量字段：按明细行金额/单价/税率核对 |

**生产退料单（`PRD_ReturnMtrl`）**：Odoo 侧是独立单据——仓库新增作业类型
`sn_production_return_type_id`（序列码 `PRT`，内部调拨，默认源库位为预生产/线边库位、目标为库存库位），
菜单「库存 → 作业 → 生产退料单」，字段 `sn_return_production_id`（制造订单）、`sn_return_type`
（`1` 良品退料 / `2` 来料不良退料）、`sn_return_employee_id`（退料人）。可从领料单（拣取组件 `pbm_type_id`）
的退货向导创建：向导把作业类型切到生产退料单，并带入订单与收发库位；也可在菜单新建后加载订单组件。
金蝶侧必录：表头 `FPrdOrgId`、`FStockOrgId`、`FDate`、`FBillType`、`FSTOCKERID`（仓管员）、`FReturnerId`
（退料人）；明细 `FMaterialId`、`FUnitID`、`FReturnType`、`FStockId`、`FStockStatusId`、`FOwnerTypeId`/
`FOwnerId`、`FKeeperTypeId`/`FKeeperId`、`FParentOwnerTypeId`/`FParentOwnerId`、`FSrcBillType`。
推送时明细写 `FSrcBillType=PRD_PickMtrl`、`FSrcBillNo` 取领料单金蝶号，并回填
`FEntrySrcInterId` / `FEntrySrcEnteryId` / `FEntrySrcEntrySeq` / `FPPBOMEntryId`（按物料与批号匹配领料单明细），
`FMoBillNo`/`FMoId`/`FMoEntryId`/`FMoEntrySeq` 指向生产订单，批号/仓位由库存查询解析。领料单必须先推送到
金蝶，否则推送报错并停止。编号规则单据类型为 `SCTLD01_SYS`（升级 `19.0.10.82` 把旧规则里的
`SCTL01_SYS` 改正）。

**其他出入库（`STK_MISCELLANEOUS` / `STK_MisDelivery`）**：作业类型字段 `sn_issue_type_id` /
`sn_receive_type_id` 决定业务类型（`F_QNBG_Combo` / `FBizType`）与虚拟库位；其他出库单的 Odoo 退货单
自动转成其他入库单（其他入库单退货转为其他出库单）并沿用原作业类型，来源方向与单号按新单据推送。
明细批号与仓位由 `STK_Inventory` 解析为金蝶批号/仓位（`FLot` / `FStockLocId`，非批号管理物料不写批号），
表头补 `FOwnerIdHead`，明细补 `FBaseUnitId`。

采购收货链路使用金蝶下推（`Push`）保留源单关联与数量回写：

| Odoo 动作 | 金蝶转换规则 | 目标 | 说明 |
| :--- | :--- | :--- | :--- |
| 收货单校验完成 | `PUR_PurchaseOrder-PUR_ReceiveBill` | `PUR_ReceiveBill` | 从采购订单分录下推，按收货单数量对齐，删除多余分录 |
| IQC 检验提交/让步接收 | `QM_PURReceive2Inspect` | `QM_InspectBill` | 从收料通知单分录下推，再写回结果/数量/使用决策/项目状态 |
| 上架单校验完成 | `PUR_ReceiveBill-STK_InStock` | `STK_InStock` | 从收料通知单分录下推，按存储单数量与批次对齐 |

**委外（subcontracting）链路**：委外 MO 推成金蝶 `SUB_SUBREQORDER`（委外订单，保存/审核后由金蝶生成 `SUB_PPBOM` 委外用料清单）；委外采购单确认后先确保委外 MO 已审核，再用 `SUB_SUBREQORDER` → `PUR_PurchaseOrder`（`PUR_SUBREQORDER-PurchaseOrder`）下推生成 `CGDD02_SYS` 标准委外订单；委外发料单校验完成后从 `SUB_PPBOM` 用 `SUB_PPBOM_Pick` 下推 `SUB_PickMtrl`；委外收货/上架继续沿用 `PUR_PurchaseOrder-PUR_ReceiveBill` 与 `PUR_ReceiveBill-STK_InStock` 下推，目标单据类型由金蝶按源单类型生成 `SLD03_SYS` 委外收料单、`RKD03_SYS` 委外入库单。采购申请行带 `sn_subcontractor_id` 的委外请购单只在 Odoo 内部审批，不推送金蝶 `PUR_Requisition`。

`STK_InStock` 与 `QM_InspectBill` 没有 `FCloseStatus`，且这三张单据都没有 `BillClose`/`BillUnClose` 操作；
`client.bill_state()` 已按表单跳过关闭字段，取消/重开仅走 `Cancel`/`UnCancel`，工作流拒绝时直接报错。
一步仓的 `in_type_id` 仍直接保存 `STK_InStock`。

**费用应付单（`expense_payable`）**：独立采购单据适配器在 `models/expense_payable.py`（表头
`sn.purchase.expense.payable`、明细 `.line`、付款计划 `.plan`），菜单在采购 → 订单 →
Expense Payables。明细嵌套实体为 `FEntityDetail`（View 回读为 `AP_PAYABLEENTRY`，键名如
`FPrice` / `TaxPrice` / `EntryTaxRate` / `Comment`），财务块 `FsubHeadFinc`，付款计划
`FEntityPlan`。费用项目来自 `BD_Expense`（`sn.expense.item`，控制台入站同步），费用承担部门取行上
`cost_department_id`；采购员/采购部门可选项，账套样本为空。含税单价录入时按含税价/(1+税率)
反推 `FPrice`；付款计划默认一行 100% 至表头到期日，勾选按费用项目生成计划时按费用项目+承担部门拆分。
已审核副本更新前同样先 `BillUnClose`/`UnAudit`；金蝶「票到N个月」按月末到期，本单据以录入的
到期日为准。`AP_Payable` 没有 `FCloseStatus` 字段，也没有作废/关闭操作，映射行 `cancel_action=delete`：
取消先按 `FID` 校验副本（避免编号复用误删新单），再 `UnAudit → Delete`。旧版 `account.move` 供应商账单费用应付字段/菜单已移除，升级迁移把映射行改到新模型。

**数量字段不可猜**：`FRealQty`（实收/实发）、`FQty`、`FRMREALQTY`（实退）、`FActualQty`（实发）分属
不同对象，传错字段金蝶照样返回成功但**不记账**。统一在 `kingdee_bill_mixin.QTY_FIELDS` 里维护。

**单价必须由金额反推**：本库两家公司都是「录价含税」，订单行的 `price_unit` 就是含税价，而金蝶
`FPrice` 是不含税单价、`FTaxPrice` 是含税单价。两个值都取订单行已算好的金额 ——
`kingdee_bill_mixin._kd_line_unit_prices()`（`price_subtotal / 数量` 与 `price_total / 数量`）——
**不要**再乘税率，否则税算两遍（见坑 13 的 P00270 实测）。`FEntryTaxRate` 与 `FTaxPrice` **必须
无条件发送**（税率为 0 也发 0 与含税价），否则金蝶把含税单价落成 0（坑 13 的 P00364）。回读时
`_kingdee_bill_amounts()` / `_kingdee_readback_amounts()` 会比对金蝶持有的金额，差异超过 0.01
写入 `kingdee_sync_message` 并在单据上留言；`_kingdee_bill_unit_prices()` /
`_kingdee_readback_unit_prices()` 再逐行比对 `FPrice` / `FTaxPrice`（`_kingdee_price_difference()`），
避免「推送成功但金额或单价已错」再次静默通过。

**单据上的人**：创建人由 Odoo 实际操作人决定，按**金蝶账套**映射为 `FUserID` 内码后随 Save 报文发送
（`FCreatorId`）；审核人通过 `FApproverId` 随 Save 发送并在审核后回读校正（`_kingdee_ensure_approver()`）。
库存类单据按 Odoo 验证人取人：**收货单（收料通知单/送检单）**的创建人、审核人都是 Odoo 收货单验证人
（`sn_iqc_validated_by_id`，回退 `sn_prn_validated_by_id`）；**来料检验单**的创建人、审核人取收货后质检环节
质检单（Odoo Quality Control 调拨）的验证人（缺失时才回退上游收货单验证人）；**采购入库单**创建人取 Odoo 入库单
验证人，审核人取上游收货单验证人；**生产领料单**创建人取 Odoo 制单人，审核人取 Odoo 验证人（即发料仓管员，
不是创建人）；验证人在账套无自己的映射或仅映射到岗位账号时，审核人取账套上的审核岗位账号
`Role Approver Kingdee User ID`（中南 `100094` 章金钗、南锦 `111231` 黄国祯）。采购申请、采购订单（含委外采购订单）、销售订单、发货通知单、生产订单的
审核人与创建人一致（都按各自操作人规则取人）。其他单据的操作人优先取业务字段
（采购申请 `requested_by`、采购订单 `user_id`/审核人/来源申请、生产订单 `user_id`、库存单据经办员工/来源单据、
发货通知来源销售订单），再回退 `create_uid`，跳过 OdooBot。映射在 `sn.wsd.kingdee.user.map`（用户表单 Kingdee 页签
或 `Kingdee → User Mapping`，`Kingdee: Map Users` 按账套预填）；无金蝶账号的 Odoo 用户映射到岗位账号
（`Role Account`），未单独映射时使用账套上的默认岗位账号 `Role Creator Kingdee User ID`。映射与默认岗位账号都
缺失时推送前直接报错，不再静默回落成登录用户郑庆云。Push 转换生成的收料通知单、采购入库单、来料检验单、
发货通知单，以及关联生产类的转换单据，在转换后由对齐 Save/`_kingdee_claim_creator()` 补写 `FCreatorId` /
`FApproverId` 并回读校验（创建人/审核人回填的窄范围 Save 会合并映射行 `save_options`，例如销售订单的
`InterationFlags=SAL_CHECKPRICESOURCEFB;SAL_DOWNPRICECHECK`、`IgnoreInterationFlag=true`，以免对已审核单据再次保存时被价格来源检查等交互提示拦住）。采购入库单的分录仓位维度由 `StockLocId_Id` 经 `_kingdee_stock_location_refs()` /
`_kingdee_stock_location_value()` 展开为 `FSTOCKLOCID__FF…` 动态字段（字段名大写，与元数据 Key 一致）发送。
更新分录时 `FStockLocId` 必须排在 `FStockId` 之后发送（且仓库未变时不重发 `FStockId`）：金蝶按字段顺序模拟录单，
写入仓库会触发仓库值更新清空仓位，仓位在前会被校验为「仓位维度不能为空」；`_kingdee_location_after_warehouse()` 负责保证顺序。
历史已推送单据不在本逻辑内回填。经办人另用员工类字段承载（采购员 `FPurchaserId`、仓管员 `FStockerId`、
销售员 `FSalerId`）。**本账套的采购员字段不回写**：P00283 报文带了 `FPurchaserId: {FNumber: CG0005}`，
单据上仍为空，账套现有采购订单的采购员也全空，所以手工建的采购单只靠创建人区分经办人；`FPurchaserId` 先保留，
等金蝶确认该字段是否启用。修改人仍由调用会话决定，接口无法指定（见坑 14）；本公司的「审核」就是 Odoo 的**确认**
动作，确认人记在 `purchase.order.sn_reviewer_id`（表单「审核人」，紧邻采购员）。

**三种情形会给出明确报错而不是静默失败**：单据类型未配置、生产类单据引用的 `PRD_MO` 尚未推送
（`FMoBillNo` 必须是金蝶单号）、其他出入库没有业务类型映射（`F_QNBG_Combo` / `FBizType` 均必录）。

**触发与重试**：`button_validate` / `button_confirm` 之后按映射行 `auto_push` 在**事务提交后**推送
（`cr.postcommit` + 独立游标），业务单据不会因金蝶不可用而回滚；失败的按 10 分钟→30 分钟→2 小时→
6 小时→1 天 退避，由 `Kingdee: retry failed documents` 定时任务重试（默认停用，开推前启用）。

**已推送单据修改后同步（2026-12-17，P00370/P00371）**：采购订单确认后仍可修改行税率、单价、数量等
字段（按行 `tax_ids` 没有随状态锁定），这些修改必须再送回金蝶，否则金蝶保留旧税率/旧未税金额而 Odoo
已更新。实现分四层：

| 层 | 行为 |
| :--- | :--- |
| `purchase.order` / `purchase.order.line` 的 `write` | 关注金蝶报文实际读取的字段（订单行：`product_id`、`product_qty`、`product_uom_id`、`price_unit`、`tax_ids`、`discount`、`date_planned` 等；订单头：订单编号 `name`、合同号 `contract_number`、供应商、币别、日期、公司、采购员等）；命中且订单已推送时调 `_kingdee_mark_modified()`；`qty_received`/`qty_invoiced` 等收发货字段不触发 |
| `kingdee_sync_state = modified` | 新增的待同步状态（`Modified in Odoo`），已加入 `KINGDEE_PENDING_STATES` 与 `PUSHED_STATES`；`_kingdee_mark_modified()` 递增 `kingdee_change_seq` 并当前提交后按 `auto_push` 延迟重推；映射行/账套关闭自动推送时留在 `modified`，由人工点 **Push to Kingdee** 或控制台 **Push Pending** 发送 |
| `_kingdee_prepare_existing_document()` | 采购单推送前读金蝶 `bill_state`：存在则先按状态处理——`FCloseStatus=B` 先 `BillUnClose`，`FDocumentStatus` 为 `B/C` 先 `UnAudit`（`D/A/Z` 不能反审核，直接 Save）；反审核失败时把已反关闭的单据重新 `BillClose` 再抛错。`CancelStatus=B`（已作废）明确报错 |
| 回读与并发 | Save 仍带 `FID` 更新原单并重新 `Submit → Audit`；回读除行数/未税与含税金额/单价外还比对逐行 `FEntryTaxRate`；推送结束时若 `kingdee_change_seq` 已变化（推送期间又改了单据），保持 `modified` 并再排一次推送，避免把新修改误标成 `audited` |

金蝶已审核/已关闭单据的 `Save` 必须先把单据退回可编辑状态；错误（例如已有下游收料或工作流拒绝
`UnAudit`）由推送保存点回滚并记为 `error`，重试会按金蝶当前状态继续，不会重复反审核或重复创建。
存量数据中在功能上线前已修改但未同步的单据（如 P00370/P00371）在升级后点 **Push to Kingdee** 补做即可。

**采购日期与交货日期口径（2026-12-18，P00377/P00280）**：Odoo 19 的 `purchase.order.date_order` 是「订单截止日期（Order Deadline）」，即询价单的截止日期，**不是采购日期**；采购日期取 `date_approve`（确认日期，`button_approve()` 写入），仅缺失时才回退 `date_order`。金蝶 `FDate` 与每行 `FDeliveryDate` 都先按单据业务时区（订单 `user_id` / `create_uid` 的时区，兜底 `Asia/Shanghai`；后台推送和定时重试以超级用户运行，不能依赖 `env.tz`）换算成本地日期，不能直接截 UTC 日期——采购请求向导把 `date_required` 存成本地零点，UTC 日期会早一天（P00377：本地 12-17 被判成 12-16）。金蝶还要求 `FDeliveryDate >= FDate`，采购请求要求日期早于确认日期时（P00280/P00366），报文把交货日期兜底为采购日期（`max(计划日期, 采购日期)`），不改写 Odoo 单据上的日期，重试报文保持稳定。

**取消与作废（2026-12-09）**：Odoo 侧取消（`button_cancel`）**必须同时结掉金蝶的那张单**，否则金蝶仍
是「已审核」，采购会继续下推收货、财务会照单挂应付（P00331 就是这么漏掉的）。实现分三层：

| 层 | 行为 |
| :--- | :--- |
| `purchase.order.button_cancel` | 取消后立即调 `_kingdee_auto_cancel()`；映射行 `auto_cancel` 关闭、公司没有账套、或单据从未推送过时直接跳过 |
| `_kingdee_void_document()` | 优先按金蝶内码 `FID`、否则按 `FBillNo` 读 `FDocumentStatus/FCancelStatus`（仅无关闭状态的 `STK_MISCELLANEOUS`/`STK_MisDelivery`/`AP_Payable`/`AP_OtherPayable` 不查 `FCloseStatus`），再按 `cancel_action` 执行：`cancel` 作废（拒绝对已审核单据直接作废时自动 `UnAudit → Cancel`）、`delete` 删除（先 `UnAudit`）、`close` 整单关闭 |
| `kingdee_sync_state` | 结算后写 `cancelled`，并留言说明是作废、删除还是关闭；此后**不再参与推送和定时重试** |

取消里的失败**不吞**：金蝶拒绝（已有下游收料/入库/应付、已关闭、已生成凭证）时抛出 `UserError`，
Odoo 的取消随事务回滚 —— 宁可取消不了，也不要一边取消一边已审核。确实要先取消 Odoo 的用
`with_context(sn_kingdee_skip_cancel=True)`（仅限脚本）。

**工作流单据只能关闭，不能反审核/删除**（P00331 实测，2026-12-09）：本账套的已审核单据关联了审批
工作流，`UnAudit` 报「已关联工作流实例，不支持通过WebAPI接口进行传统审批」，`Delete` 报「只能删除
暂存或创建或重新审核状态的数据」——与 `docs/基础资料同步清单.md` 第 11/12 条对价目表的结论一致。
因此 `cancel` / `delete` 被金蝶以工作流理由拒绝时，`_kingdee_void_document()` **降级为 `BillClose`
整单关闭**（业务操作，工作流不拦），并把降级原因写进 `kingdee_sync_message`，不再阻断 Odoo 的取消；
真正删除仍要财务在金蝶客户端做：反审核（必要时先撤销工作流）→ 删除。

反向动作：取消后「设为草稿」走 `_kingdee_reopen_document()`，按金蝶现状 `Uncancel`（反作废）→
`BillUnClose`（整单反关闭）→ `UnAudit`，把金蝶单退回可编辑状态并置 `not_synced`，下次确认重新 `Save`；
金蝶拒绝反作废时同样抛错，Odoo 保持取消，让用户新建单据。

`Cancel`、`Uncancel`、`BillClose`、`BillUnClose` 都不是 SDK 的命名方法，和 `Forbid` 一样走
`ExcuteOperation(opNumber=...)`（见 `kingdee_client.bill_action()`）。**单据读状态不能用 `FNumber`**：
单据对象的号字段是 `FBillNo`，用 `FNumber` 查会被账套拒绝（「元数据中标识为FNumber的字段不存在」），
所以 `document_status(..., number_field=...)` 由 `_kingdee_status_number_field()` 决定。

历史上已经漏同步的单据由采购订单表单 Kingdee 页签的 **Cancel in Kingdee** 按钮补做（批量亦可）。

**日常入口**：`Kingdee → Documents`（每种单据一行：单据类型、待推/失败计数、一键 Push Pending）、
`Kingdee → Push Report`（每日成功率，由同步日志生成）、`Kingdee → Stock Alignment`（与
`STK_Inventory` 按物料/仓库/批次/库存状态对齐，兼作期初库存导入）。

**同步控制台**：所有同步从 `Kingdee → Synchronization`（同步）进入，按方向分两个子菜单，
页面是 `sn.wsd.kingdee.sync.target` 的清单，按模块分组，行内按钮点了直接同步（不弹向导）。
调度规则在 `models/kingdee_sync_target.py` 的 `SYNC_METHODS`：`(方向, Odoo 模型) -> 该模型的方法`，
每个方法签名统一为 `(filter_string, limit, dry_run)`。**加一个对象 = 一条数据 + 一个方法 + 一行登记**，
不需要新视图、新菜单或新向导。

| 方向 / 入口 | 机制 | 范围 |
| :--- | :--- | :--- |
| 金蝶 → Odoo（控制台 `Synchronize` / `Preview`） | `BillQuery` 分页 → mixin `_kingdee_import_records()` | 批量；`Preview` 走 `dry_run`，零写入 |
| Odoo → 金蝶（控制台 `Synchronize`） | 逐条 `Save`（mixin `action_kingdee_save`，逐条 savepoint） | 只发 `not_synced` / `error`，一封顶（物料 200、客户 50） |
| 金蝶 → Odoo（表单 `Refresh from Kingdee`） | `View` → 钩子 `_kingdee_apply_readback()` | 一条 |

入站骨架放在 mixin，具体模型只声明三个类属性：`_kingdee_query_fields`（查询字段，点号记法）、
`_kingdee_value_map`（金蝶键→Odoo 字段）、`_kingdee_number_field`（除 `kingdee_number` 外的第二匹配键），
外加可选钩子 `_kingdee_import_extra_values()`。入站**写的是「出站读得到的字段」**，
故「导入后再推送」逐字段不变；记录名称只在新建时写入。

### 其他入库单和其他出库单反验证

- 反验证仅在公司金蝶连接可用、账套自动推送和当前单据映射的完成时推送已启用时检查金蝶。排除推送的单据直接走 Odoo 库存反验证。
- 已同步的其他入库单与其他出库单分别使用 `STK_MISCELLANEOUS` 和 `STK_MisDelivery`。按原单号查询 `FID,FBillNo,FDocumentStatus,FCancelStatus`。两种表单不支持查询 `FCloseStatus`。
- 对已审核或审核中的原单按 `FID` 调用 `UnAudit`，并回读原单状态。反审核失败时回滚本次 Odoo 库存冲回。若远端已经成功但本地因超时未完成，重试时根据回读状态继续。
- 反验证后的 Odoo 原单恢复为草稿，原过账记录和冲回单留在反验证历史。重新验证后，按推送配置通过 `Save` 携带原 `FID` 更新同一张金蝶单据，并按审核配置提交、审核。冲回单和原过账记录排除在金蝶推送之外。

## 6.2 客户资料入站（`BD_Customer` → `res.partner`）

`docs/基础资料同步清单.md` 的客户行之外，这里记下每个业务字段落到哪、为什么这样落：

| 金蝶字段（Key） | 中文 | Odoo 落点 | 说明 |
| :--- | :--- | :--- | :--- |
| `FTRADINGCURRID.FCODE` | 结算币别 | `res.partner.sn_settlement_currency_id` | 按 **ISO 码**认领 `res.currency`；金蝶编码（`PRE001`）与 Odoo `res.currency.kingdee_number` 并不可靠对齐 |
| `FRECCONDITIONID.FNumber/.FName` | 收款条件 | `property_payment_term_id` + `sn_rec_condition_number`/`sn_rec_condition_name` | 先按 `kingdee_number`、再按**名称**认领（本账套已有 7 条同名中文条款，认领后回写编码）；都没有时保留编码/名称，由控制台 `Receivable Conditions` 补齐（见 §6 表） |
| `FINVOICETITLE` | 发票抬头 | `sn_invoice_title` | 直写 |
| `FINVOICEBANKNAME` | 开户银行 | `sn_invoice_bank_name`（文本）+ `bank_ids.bank_id` | 银行名是"总行+支行"自由文本，只认**名称完全一致**的 `res.bank`，**不新建银行** |
| `FINVOICEBANKACCOUNT` | 银行账号 | `res.partner.bank`（`bank_ids`） | 幂等键 = 客户 + 账号（Odoo 的 `sanitized_acc_number` 唯一约束）；`_kingdee_import_done()` 写入 |
| `FINVOICETEL` / `FTEL` | 电话 | `phone` | `FTEL` 优先，空则 `FINVOICETEL`（实测 `FTEL` 大量为空） |
| `FINVOICEADDRESS` / `FADDRESS` | 地址 | `street` | `FADDRESS` 优先，空则 `FINVOICEADDRESS`；整段写入，不拆省市 |
| `FINVOICETEL` | 开票联系电话 | `sn_invoice_phone` | 直写，与 `phone` 并存 |
| `FINVOICEADDRESS` | 开票通讯地址 | `sn_invoice_address` | 直写 |
| `F_QNBG_Text` | 发货代号 | `sn_delivery_code` | **账套自定义字段**（不是平台字段），Key 来自表单元数据 |
| `F_QNBG_Remark` | 发货地址 | `sn_delivery_address` | 同上 |
| `FTAXREGISTERCODE` | 纳税登记号 | `vat` | 走 `_kingdee_import_done()`：`base_vat` 拒绝格式时只记日志 |
| `FSELLER.FName` | 销售员 | `user_id`（仅当为空时） | 金蝶销售员≠Odoo 用户（本库 `胡茜茜` 无用户账号），按**姓名**认领，认不到留 `kingdee_salesman_*` |

**四条实测边界（2026-11-25）**：

1. **子实体字段用裸 FieldKey**：`FT_BD_CUSTBANK.FBANKCODE` 会报 `MsgCode 9`，要写 `FBANKCODE`；
   一个客户多个银行账户会返回**多行**，与"一行一客户"的导入循环冲突，所以客户主查询只取单据头。
2. **地址/电话主要在开票块**：抽样的 349 条客户里 `FTEL`/`FADDRESS` 多为空格，`FINVOICETEL`/`FINVOICEADDRESS` 才有值。
3. **View 与 BillQuery 的键名不同**：`View` 返回表单属性名（`TRADINGCURRID.Number`、`INVOICETITLE`、`TEL`），
   `BillQuery` 返回发送的 FieldKeys（`FTRADINGCURRID.FNumber`、`FINVOICETITLE`、`FTEL`）。
   回读（`Refresh from Kingdee`）用 `KINGDEE_VIEW_KEYS` 做翻译，否则回读只会写同步状态。
   `View` **不带币别 ISO 码**，所以回读不覆盖结算币别（保留导入值）。
4. **出站 payload 扩到开票/发货块（19.0.9.80）**：客户的开票发货字段平铺在表头
   （`T_BD_CUSTOMER_F` / `T_BD_CUSTOMER`），与导入读取的键是同一套，所以 Save 直接更新；
   地址/电话/税号/发票抬头/开户行/银行账号/发货代号/发货地址都随 payload 回写。供应商的
   分组在 `FGroup`、地址与统一社会信用代码在 `FBaseInfo`、税号在 `FFinanceInfo`、银行在
   `FBankInfo` 分录（创建时写一次，更新时不重发，避免重复追加分录）。
5. **保存后审核、删除前反审核（19.0.9.80）**：未审核的主数据在金蝶单据里选不到，所以联系
   人 Save 后自动 `Submit → Audit`（账套上的 `auto_audit_contacts` 可关）。是否提交/审核
   **以金蝶返回的 `FDocumentStatus` 为准**：本地状态可能滞后（金蝶已审核、Odoo 还显示未同步），
   而金蝶拒绝提交一张已审核的单据。已审核再 Save 只更新，不重复提交。金蝶只允许删除暂存/
   创建/重新审核的记录，所以删除已审核记录前先 `UnAudit`。从金蝶导入（没有 `kingdee_master_id`）
   的记录删除时只 `Forbid`，不删除。
6. **供应商的结算方式、付款条件与组织信息（19.0.9.84）**：结算方式是
   `FBusinessInfo.FSettleTypeId`，从 `BD_SETTLETYPE`（23 条）镜像的
   `sn.wsd.kingdee.settle.type` 选；付款条件是 `FFinanceInfo.FPayCondition`，但**不在联系人
   上重复一套条件**：供应商用 Odoo 官方付款条款（`property_supplier_payment_term_id`），条款
   上存 `kingdee_pay_condition_number`（与收款的 `kingdee_number` 分开，两套编号 001 含义
   不同）。`BD_PaymentCondition` 入站时按编号/名称认领条款，缺的按名称新建（每月 30 天、
   100%），「多到期日（按金额）」无法表达，跳过。
   组织信息 `FLocationInfo`：地点名称=公司名称、通讯地址=明细地址（`street` + `street2` 合并）、
   手机=联系人电话（公司电话为空时取第一个人联系人的电话）；分录的「联系人」必录，所以首次
   推送会创建一个 `BD_CommonContact`（公司本身作为联系人，编号如 `CXR000233`），编号存回
   伙伴的 `kingdee_contact_number` 复用。只在账套没有组织信息时补一条；**本模块自己建的分录**
   （联系人编号与伙伴记录一致、无旧联系人、名称为公司名）每次保存原地更新手机/地址；从金蝶
   导入的分录（有真实联系人/仓库地址）绝不覆盖。
7. **供应商入站补齐分组、税号、地址电话、银行与子联系人**：`BD_Supplier`
   主查询除编码/名称/状态/结算信息外，还平铺读取 `FGroup.FNumber/FName`、
   `FAddress/FRegisterAddress/FSOCIALCRECODE`、`FTaxRegisterCode`、`FLocName/FLocAddress/
   FLocTel/FLocMobile/FLocNewContact.FNumber`、`FBankCode/FOpenBankName/FBankHolder`、
   `FContact/FContactNumber/FPost/FTel/FMobile/FEMail`。落点：
   - `FGroup` 按 code、再按名称认领 `sn.wsd.supplier.group`，账套有而 Odoo 没有时建组；
   - 地址 `FLocAddress` 优先（空则 `FAddress`）落 `street`；电话 `FLocTel/FLocMobile`
     优先（空则 `FTel/FMobile`）落 `phone`；
   - `FTaxRegisterCode`（空则 `FSOCIALCRECODE`）落 `vat`，沿用 `_kingdee_store_vat()`
     的 savepoint，格式被拒只记日志；
   - `FBankCode/FOpenBankName` 落 `res.partner.bank`（幂等键=伙伴+账号；银行名只认同名
     `res.bank`，不新建）；`FContact/...` 落供应商子联系人（编号存子联系人 `ref`，按编号
     或名称幂等更新，空字段不清 Odoo 已有值）；
   - 这些写入都在导入/刷新的事务中带 `sn_kingdee_syncing`，不反向触发推送。
   **View 刷新与 BillQuery 导入的差异**：`ResPartner._kingdee_supplier_view_data()` 按
   `SupplierBase/SupplierBusiness/SupplierFinance/SupplierLocation/SupplierBank/
   SupplierContact` 逐实体解析（同名属性 `Address/Name/Tel/Mobile` 不混淆），并把全部银行、
   联系人分录放入内部键，点 `Refresh Supplier` 会补齐所有分录；控制台导入的 `BillQuery`
   平铺字段按主查询每供应商取主分录（多分录时按多行逐条幂等合并）。
   另修正 `action_kingdee_pull()`/`_kingdee_apply_readback()`：读取与回写统一用
   `_kingdee_active_form()`，避免供应商刷新误写客户字段。

## 6.3 工艺路线（ENG_Route）推送生命周期

一张金蝶工艺路线按 `FNumber`/`FID` **唯一**：MES 的"版本"只是本地复制件，版本 3 推送上去是
**覆盖**同一张 RT 单，金蝶不会多出一个版本。所以"版本"的正确性完全靠下面这几条规则守住：

工艺类型 `FProcessType` 是金蝶的必录字段：`M` = 物料、`G` = 物料组、`C` = 通用工序集（无物料）。
本端路线未绑定产品时推成 `C`；手工编码（如 `SMT01`）的路线第一次推送会先取本公司账套下一个
`RT` 号并回写 `code`，与控制台推送分配号码的方式一致。

| 场景 | 行为 |
| :--- | :--- |
| 金蝶已有该单，表头（名称、生效日期、失效日期）与工序序列/描述/单价均与本地一致 | **一个请求都不发**（不反审核、不 Save），只按 `FDocumentStatus` 刷新状态。"创建新版本"只是换了版本号时，点保存不会动金蝶；只改生效/失效日期时不再被跳过，会正常 UnAudit + Save |
| 节点作业在金蝶不存在 | 推送前先在本公司账套创建作业（`ENG_Process`）并回查确认；作业模板属于**别的公司**（不同 `AcctID` 是不同账套）或金蝶拒绝创建时，**整条路线不推送**并报出原因——否则金蝶会把它存成"没有作业的工序行"，既不能排产也看不出来 |
| 金蝶 `C`（已审核）且内容有差异 | `UnAudit` → `Save`（不再 `Submit`，见下一行）；审核本身仍留在金蝶 |
| 金蝶 `D`（重新审核）/ `A`（创建） | 直接 `Save`。**`D` 不是已审核**：金蝶对 `D` 拒绝 `UnAudit`（报"数据未提交或未审核，不允许反审核"），2026-12-07 RT000176 就是卡在这里 |
| 反审核成功但 `Save` 被拒（网络互斥锁：另一用户正在编辑该单） | 直接抛错（不再自动 `Submit` + `Audit` 恢复，见下一行） |
| **账套给工艺路线绑定了审批流程** | 只 `Save`，**不 `Submit`**。`Submit` 会发起「工艺路线审核」流程实例；WebAPI 发起的实例解析不到发起人（`参与人变量维度解析不到参与人:发起人`）而挂起，单据从此既不能审核也不能反审核（`不支持通过WebAPI接口进行传统审批`），只能在流程管理中心终止。2026-12-07 中南 RT000176/RT000579/RT000580、南锦 RT204260 均如此。需要接口提交时在账套上打开 `Submit Routes after Save` |
| 本地节点单价为 0、金蝶该行有价 | 保留金蝶单价、不清零（0 表示"本端没有维护"，不是"单价为 0"） |
| 金蝶已有该单 | payload 沿用金蝶的 `FEFFECTDATE`/`FExpireDate`，推送不会把生效日期改成今天；只有新建单才按计件价版本取窗口 |
| 本地路线未绑定产品（通用路线） | 金蝶已有同号单：保持它的类型（`M` 物料 / `G` 物料组 / `C` 通用工序集）与物料，只回写工序与单价；金蝶没有同号单：按 `FProcessType=C`（通用工序集）新建，**不写 `FMATERIALID`**。绑定了 2 个及以上物料的路线不能新建，报错要求先绑定一个物料 |
| `Refresh from Kingdee`（表单按钮） | 按 `FDocumentStatus` 回写状态：`C`→已审核、`B`→已提交、其余→已保存。新建版本只有这样才能拿到"已审核"从而"应用"；控制台入站导入只认 `C`，且只更新 active 版本，不会替代这个动作 |

排查入口：表单"金蝶"页签的历史记录、`Kingdee → Sync Logs`（按 `api_name` = `UnAudit`/`Save`/`Submit`/`ExecuteBillQuery` 过滤）。

## 6.4 生产车间 → 物料清单的作业类型（ENG_Route 之外的一条入站链路）

金蝶**物料**的生产页签有"生产车间"（`BD_MATERIAL.FWorkShopId`，引用 `BD_Department`，如 `ZN0305 生产部—SMT车间`）。这条数据落到：

| 落点 | 说明 |
| :--- | :--- |
| `product.template.kingdee_workshop_number/_name` | 金蝶读回，只读展示；物料按公司归属，两个账套各读各的 |
| `product.template.sn_operation_type_id` | 按该车间在**本公司**的映射算出的作业类型（`stock.picking.type`，`code = mrp_operation`） |
| `mrp.bom.picking_type_id`（作业类型） | 物料导入时回写到该产品的**所有非虚拟** BOM；新建 BOM 也按产品的作业类型默认（`mrp.bom.create`） |

映射配在**作业类型**上（库存 → 配置 → 作业类型 → 制造类单据类型）：
`Kingdee Workshops`（金蝶车间编码，多个用逗号分隔）+ `Default for a Kingdee Workshop`（本公司默认，只能有一个）。
解析顺序：车间编码命中某个作业类型 → 用它；没命中 → 用本公司的默认作业类型；物料没有车间 → 不动 BOM 已有的值。

**两个账套必须分开配**：中南（AcctID `6528c3d653ecff`）与浙江南锦（`673f21eb8b58c4`）是同一个服务器上两个独立账套，部门编码、车间、作业类型都各自一套；查找一律限定在 `product.company_id` 内，跨公司不会命中。

**副作用要知道**：`mrp.bom.picking_type_id` 是标准字段，Odoo 建制造订单时取 BOM 的这个值（`mrp_production.py:347`），由此决定 MO 的**源/目标库位**（`:372-376`，即该作业类型的预生产/后生产库位），`_bom_find(picking_type=…)`（`mrp_bom.py:379`）也会按它筛选 BOM。改映射后重跑一次物料同步即可回填，历史 MO 不受影响。

## 6.5 销售订单（SAL_SaleOrder）推送

| 项 | 取值 / 来源 |
| :--- | :--- |
| 单据类型 | 基础值 `XSDD01_SYS`（映射行 `sn.wsd.kingdee.bill.map` 的 kind=`sale_order`）；订单类型映射字段 `order_type_bill_types` 覆盖：MES 订单类型 `consignment`（寄售销售订单）→ `XSDD02_SYS`（金蝶寄售销售订单），`toll`（受托加工订单）→ `XSDD03_SYS`（金蝶受托加工销售），其余类型沿用基础值 |
| 组织 | 表头 `FSaleOrgId`、分录 `FSettleOrgIds` 取账套 `Create Organization`（本账套 100） |
| 客户 | `FCustId` = 客户 `kingdee_number`；必填检查要求非空，不再回退 ref / 名称 |
| 销售员 | `FSalerId` = 客户 `kingdee_salesman_number`（**BD_Saler**，如 `XS1005_GW000002_1`）；用户级覆盖、账套默认依次兜底。**不能用员工 `kingdee_number`（BD_Empinfo，如 `XS1005`）**，两套目录对同一个人编号不同，金蝶会把员工号当成不存在的销售员 |
| 金额 | 分录 `FAmount` = 不含税金额、`FAllAmount` = 价税合计；`FEntryAmount` 不是该对象字段。单价仍由金额反推（`_kd_line_unit_prices`） |
| 要货日期 | 行 `sn_delivery_date` → 订单 `commitment_date` → `date_order` |
| 备注 | 表头 `FNote` = 订单“摘要” `sn_summary`（如“宁-9809”）；摘要为空时**不写备注**（不再写 `Odoo sale.order <单号>` 追溯文本，金蝶单号本身就是 Odoo 单号）；行备注同样不写追溯文本 |
| 回读 | `View` 返回 `SaleOrderEntry.Amount/AllAmount`，与 Odoo 金额比对，差异写入同步消息并留言 |

**取消与重开**：`action_cancel` 同时结掉金蝶副本（按映射行 `cancel_action` 作废/删除/关闭，工作流拦截时降级整单关闭），`action_draft` 反作废/反关闭/反审核后重开；已取消单不参与任何推送。

**整单关闭（2026-12-28）**：销售订单在金蝶的整单关闭/反关闭操作码是 `YLBillClose` / `YLUnBillClose`，不是采购订单的 `BillClose` / `BillUnClose`（S00225 实测 `BillClose` 报「销售订单没有此接口」）；`kingdee_bill_mixin.BILL_CLOSE_OPERATIONS` 按表单区分，`_kingdee_set_closed()` 统一走 `ExcuteOperation`。Odoo 销售订单表单新增 **Close Entire Order / Reopen Entire Order**：关闭会取消未完成的出库、标记 `sn_closed`，再对已推送金蝶的订单调 `YLBillClose`；关闭后整单不能再创建/下发/验证发货通知、订单行锁定、推送与自动重推跳过；反关闭调 `YLUnBillClose` 并恢复。若仍有 `draft`/`confirmed` 发货通知则拒绝关闭，需先取消通知。整单关闭是业务操作，不反审核，不受审批工作流和已有下游单据拦截。行级取消在金蝶对应 `YLTerminate` / `YLUnTerminate`（需按分录传 `PkEntryIds`），尚未接入自动同步。

**更新已审核订单**：Save 前先反审核（已关闭先反关闭），并且分录携带 `FEntryID` 更新原分录，避免金蝶生成“变更”版本后重建分录内码；金蝶因已有下游单据拒绝反审核时，推送直接报错，不强行变更。发货通知单下推前会重新读取销售订单当前分录内码，确保 `FSOEntryId` 与“上查”关联有效。

**修改自动重推**：`sale.order` 监听报文字段（客户、币别、订单日期、交期、销售员、订单类型、摘要、公司），`sale.order.line` 监听产品、数量、单位、单价、折扣、税、要货日期、顺序与显示类型；对已确认（`state = sale`）且已推送的订单修改这些字段或增删明细行时，调用 `_kingdee_mark_modified()` 置为 `modified` 并递增 `kingdee_change_seq`，事务提交后自动重推（映射行或账套关闭自动推送时保留 `modified`，由人工 **Push Pending** 发送）；带 `sn_kingdee_syncing` 上下文的写入不触发。回读同样比对行数、逐行税率、金额与单价；单价容差按金额舍入取 `PRICE_READBACK_TOLERANCE = 0.011`，避免含税价反推不含税单价的分位舍入差被误报（如 `122.12 / 6 = 20.353333` 与 `23 / 1.13 = 20.353982`）。

**价格来源检查与最低限价控制（2026-12-11 实测 S00206、2026-12-16 实测 S00243）**：本账套对销售订单启用了“价格来源检查”和“最低限价控制”，当行单价与客户价目表不一致或低于最低限价时，`Save` 返回交互提示“存在记录不符合价格来源检查控制条件，是否继续操作？”/“存在记录不符合限价控制条件，是否继续操作？”，接口无法弹窗确认，单据因此推送失败。映射行 `save_options` 固定为：

```json
{"IgnoreInterationFlag": "true", "InterationFlags": "SAL_CHECKPRICESOURCEFB;SAL_DOWNPRICECHECK"}
```

即忽略交互并放行这两项检查；价格以 Odoo 计算为准。S00243 的三行单价 15 低于当时生效价目表（如 `XSJMB0103`）的最低限价 16，触发了最低限价交互。映射行属于 `noupdate="1"` 数据，已有数据库需依赖 `migrations/19.0.10.34/post-migrate.py` 合并 `save_options`（或在界面修改映射行）。若账套还启用负库存（`STK_InvCheckResult`）交互，按同样方式把标识加到 `InterationFlags`（分号分隔）。

**历史单不补推**：启用同步前已存在的单据勾选“不推送金蝶”（`kingdee_skip_push`），自动推送、控制台 `Push Pending` 与定时重试都会跳过，控制台的待推计数也不再包含它们；确需推送某一张时，在单据“金蝶”页签取消勾选即可。ZONE0 于 2026-12-10 启用，启用前已有的销售订单全部按此处理（金蝶已由销售员手工录入同内容的单，重复推送会产生双份）。

**订单类型映射**：销售订单推送的 `FBillTypeID` 先读映射行 `order_type_bill_types`（JSON，键为 `sale.order.sn_order_type` 的取值），未命中时回退 `bill_type_number`。当前账套配置 `{"consignment": "XSDD02_SYS", "toll": "XSDD03_SYS"}`：寄售销售订单推成金蝶寄售销售订单，受托加工订单推成金蝶受托加工销售，标准销售订单推标准销售订单 `XSDD01_SYS`。映射行属 `noupdate="1"` 数据，已有数据库依次由 `migrations/19.0.10.78/post-migrate.py` 补写 `consignment`、`migrations/19.0.10.135/post-migrate.py` 补写 `toll`；可在 `Kingdee → Documents` 的 Sales Order 行调整。

**合同附件推送**：销售订单“合同”页签的 `contract_attachment_ids`（合同 PDF，包括上传与生成的文件）在订单推送成功后调用金蝶 WebAPI `DynamicFormService.AttachmentUpload`，以单据头附件绑定到 `SAL_SaleOrder`（`FormId=SAL_SaleOrder`，`InterId=kingdee_master_id`，`BillNO=kingdee_number`；表头附件不带 `Entrykey`/`EntryinterId`）。大文件按 1 MiB 分块（首块不传 `FileId`，后续块携带首块返回的 `FileId`，最后一块 `IsLast=true`）。每个附件在 `sn.wsd.kingdee.attachment` 记录 `checksum`、`FileId` 与金蝶附件内码，已同步且内容未变化的文件不重复上传（该接口重复上传同名文件会生成多个附件）；上传失败只记台账并留言，不回滚订单推送，也不重新反审核订单。订单已推送后再上传/生成合同附件，由 `sale.order.write` 在事务提交后自动补推；也可在订单“金蝶”页签点击 `Sync Attachments`，或使用列表服务器动作 `Kingdee: Sync Sales Order Attachments`。定时重试任务 `Kingdee: retry document attachments` 默认关闭，按需在计划任务中启用。附件上传前需确认账套附件存储为文件服务器/云存储（该接口不支持数据库存储的附件），且测试确认已审核单据可上传附件。`XSDD26120157` 等历史已推送订单升级后点一次 `Sync Attachments` 即可补推已有合同附件。

### 6.5.1 发货通知单 + 销售出库单（一对）

通知单在两个系统里都是**独立单据**：Odoo 的 `sn.delivery.notice`（销售发货通知单，编号 `DN/00001`）对应金蝶 `SAL_DELIVERYNOTICE`；仓库校验通知单后，其出库单 `stock.picking` 对应 `SAL_OUTSTOCK`，源单指向通知单。实测本账套的出库单都由通知单下推（XSCKD26120083：源单类型 `SAL_DELIVERYNOTICE`、源单编号 `FHTZD26120075`、订单号 `XSDD26120102`）。

| 单据 | Odoo 锚点 | formId | 触发 | 关键字段 |
| :--- | :--- | :--- | :--- | :--- |
| 发货通知单 | `sn.delivery.notice` | `SAL_DELIVERYNOTICE` | 销售“发送给仓库”（`action_confirm`），受账套 `Push Delivery Notices` 控制；用金蝶**下推**生成 | 用通知单涉及的销售订单内码（`sale.order.kingdee_id`，回读时保存）与分录内码（`sale.order.line.kingdee_entry_id`）调用转换规则 `SaleOrder-DeliveryNotice`；单号由金蝶生成（`FHTZD...`）并写回 `kingdee_number` 和 Odoo 单号 `name`；多张订单合并成一张通知单 |
| 销售出库单 | `stock.picking`（出库） | `SAL_OUTSTOCK` | 仓库校验通知单、出库单 done 时 | 行 `FRealQty` 实发、`FLot` 批号、`FStockStatusID` 库存状态、`FOwnerTypeID/FOwnerID` 货主；`FSoorDerno`=订单号，`FSrcBillNo`=该出库行所属通知单的金蝶号、`FSrcType=SAL_DELIVERYNOTICE` |

- **必须下推，不能独立 Save**：金蝶的订单“已通知数量/发货通知单”读的是转换生成的关联表（`T_SAL_DELIVERYNOTICEENTRY_LK`）。独立 `Save` 的通知单即使带 `FSOEntryId` 也不建关联，订单看不到通知单（2026-12-12 实测 DN/00015：`SOEntryId` 已写、`DeliQty` 仍为 0；改为下推后 `DeliQty` 立即变为 1/150/6）。
- 金蝶下推按订单行与**订购数量**生成且忽略 `EntryIds`，会把订单整单未通知明细带到通知单；推送在审核前按 Odoo 通知单对齐：保存保留分录（`FEntity`）并传 `IsDeleteEntry="True"` 删除通知单未包含的多余分录，只对已有分录传 `FEntryID + FQty` 调减为通知单数量（保留金蝶价格）；金蝶订单剩余可通知数量不足时拒绝推送，回读时再校验分录集合、物料与数量一致。Odoo 若只选部分行或部分数量，不再需要在金蝶里手工调整。
- 通知单的销售员取客户 `kingdee_salesman_number`（**BD_Saler**），销售部门取客户 `kingdee_sales_dept_number`（回退账套 `default_sales_dept_number`）：两者都是账套必录。
- 出库单的源单号来自**出库行所属的通知单**（`sn.delivery.notice.line.move_id` → `notice.kingdee_number`），不再由出库单自己生成通知单。
- 仓库按**出库行库位链**解析 `kingdee_stock_number`（库位 Kingdee 页签的“Kingdee Warehouse Number”，优先于入站主数据关联的 `kingdee_number`）；未维护编码时省略，由金蝶按物料默认仓库，正式使用前应把 Odoo 发货库位与 `BD_STOCK` 对齐（如 `板表成品仓一仓` → `05.02`）。多个 Odoo 库位可映射到同一金蝶仓库（如仓库根、线边仓、待用区），因此映射字段不加唯一约束。
- 通知单被取消时同步结掉金蝶副本（作废/删除/关闭）；通知单已有金蝶单号时重试只走提交/审核，不重复下推。

**启用方式（2026-12-11）**：账套打开 `Push Delivery Notices`，并在 `Kingdee → Documents` 激活 `Sales Delivery Notice` 映射行。销售出库单的 `Sales Delivery` 映射行保持归档——两个系统的批号与库存尚未对齐（Odoo 批号 `20261130`，金蝶该物料库存挂在批号“1”），按 Odoo 批号推出库单会因该批次无库存被拒。待批号/库存对齐后，再激活该行并补库位 `kingdee_stock_number`，出库单才会自动推送。

## 6.6 单据编号规则（金蝶编码规则）

所有会推送到金蝶的单据，Odoo 新建时的单号按金蝶编码规则生成，Odoo 的 `name`（价目表为 `kingdee_number`）与推送的 `FBillNo`/`FNumber` 保持同一字符串。规则与计数器位于 `Kingdee → Numbering Rules`：

* `sn.wsd.kingdee.number.rule`：按金蝶对象 `form_id` + 单据类型 `bill_type_number` + 公司（可留空为全局）配置前缀、日期格式/日期来源、流水号位数、重置周期（按月/不重置）和承载编号的金蝶字段（`FBillNo`/`FNumber`）。
* `sn.wsd.kingdee.number.counter`：按规则、公司、周期保存已分配的最大流水号及是否已与金蝶对齐。
* 计数器首次使用（以及每隔 24 小时）会读取金蝶该系列已有最大号并对齐，避免与金蝶中直接创建的单据撞号；金蝶不可达时先使用本地计数器并标记为未对齐，下次自动重试。规则表单的 **Sync Counters from Kingdee** 可手工重新对齐。

已内置规则（实测 2026-12-19，两个账套一致、各自独立计数）：

| 金蝶对象 / 单据类型 | 前缀与格式 |
| :--- | :--- |
| `PUR_PurchaseOrder` / `CGDD01_SYS` | `CGDD` + `YYMM` + 4 位，按月 |
| `SAL_SaleOrder` / `XSDD01_SYS` | `XSDD` + `YYMM` + 4 位，按月 |
| `STK_InStock` / `RKD01_SYS` | `CGRK` + `YYMM` + 4 位，按月 |
| `PUR_MRB` / `TLD01_SYS` | `CGTL` + `YYMM` + 4 位，按月 |
| `SAL_OUTSTOCK` / `XSCKD01_SYS` | `XSCKD` + `YYMM` + 4 位，按月 |
| `SAL_RETURNSTOCK` / `XSTHD01_SYS` | `XSTHD` + `YYMM` + 4 位，按月 |
| `STK_MISCELLANEOUS` / `QTRKD01_SYS` | `QTRK` + `YYMM` + 4 位，按月 |
| `STK_MisDelivery` / `QTCKD01_SYS` | `QTCK` + `YYMM` + 4 位，按月 |
| `STK_TransferDirect` / `ZJDB01_SYS` | `ZJDB` + `YYMM` + 4 位，按月 |
| `PRD_MO` / `SCDD03_SYS` | `MO` + `YYMM` + 4 位，按月 |
| `PRD_PickMtrl` / `SCLLD01_SYS` | `SOUT` + `YYMM` + 4 位，按月；领料与超领共用同一规则与计数器 |
| `PRD_ReturnMtrl` / `SCTLD01_SYS` | `SCTL` + `YYMM` + 4 位，按月 |
| `PRD_INSTOCK` / `SCRKD01_SYS`、`SCRKD02_SYS` | `SCRK` + `YYMM` + 4 位，按月 |
| `SFC_OperationReport` / `GXHB01_SYS` | `GXHB` + 创建日期 `YYMM` + 5 位，不重置 |
| `AP_Payable` / `YFD02_SYS` | `AP` + 单据日期 `YYMM` + 5 位，不重置 |
| `PUR_PriceCategory`（`FNumber`） | `CGJM` + 6 位，不重置 |
| `PUR_PAT` | `CGTJ` + 4 位，不重置 |

补充约定：

* 发货通知单仍由金蝶下推转换生成 `FHTZD...`；转换成功后同步写回 Odoo 的 `kingdee_number` 和 `name`。
* **采购订单编号（2026-12-26）**：`purchase.order` 创建即按 `PUR_PurchaseOrder / CGDD01_SYS` 规则取号（`CGDD` + `YYMM` + 4 位，编号日期取 `date_order`，确认/审核日期跨月不再改号），请购转采购不再跳过取号。下推转换生成的 `PUR_PurchaseOrder` 若自身编号与 Odoo 编号不同，转换后在未审核/未关闭状态带 `FID` 执行 `Save(FBillNo=Odoo 编号)` 并回读校验，两边保持同一单号；金蝶单据类型须允许手工修改单据编号，否则推送明确报错并保留转换单号，订单编号不在推送后变更。
* **采购订单改号与合同号同步（2026-12-26）**：采购用户（`purchase.group_purchase_user`）及采购管理员可修改已确认订单编号（**Change Number** 向导或直接修改 `name`）；已推送订单改号时同步更新 `kingdee_number`、标记 `modified`，按已推送单据更新流程先反审核/反关闭再 `Save(FID + 新 FBillNo)` 写回金蝶；`contract_number` 通过分录 `FContractNo`（合同单号）发送，修改同样触发重新推送。
* 只对已绑定启用金蝶账套的公司生效；未配置金蝶账套的公司保留原 Odoo 序列。
* 历史已同步到金蝶的单据不回改单号；尚未推送（或推送失败）的旧单在首次成功 Save 前会自动按新规则重新编号；旧 MES 领料/成品入库/超领/退料的 `sn.code.rule` 规则在升级 `19.0.10.44` 时归档，不再参与取号。
* 修改规则前缀、位数或重置周期后，建议在规则表单点一次 **Sync Counters from Kingdee** 对齐现有金蝶最大号。

## 采购订单补齐请购单与下推转换（19.0.10.85）

采购订单推送金蝶前会在 `purchase_order.py` 的 `_kingdee_prepare_generated_requisitions()` 校验每个产品行的可转换数量：

- 已同步来源请购单：读取金蝶 `PUR_Requisition` 的 `ReqEntry`，以 `RemainQty`（缺失时按 `ApproveQty - OrderQty`）判断该分录剩余可下推数量。
- `kingdee_skip_push=True` 的历史请购单：只要已有金蝶单号/内码、已审核且对应分录剩余数量足够，仍可作为下推来源；不再一律拦截。
- 无请购分配、来源请购分录剩余不足、或来源被排除且金蝶无可下推数量时：创建补请购单（状态 `in_progress`，`origin` 为采购订单号，请购行标记 `sn_kingdee_generated_order_line_id`），把它通过正常 `PUR_Requisition` 流程推送到金蝶，再把采购行的 `purchase_request_lines` 与 `purchase.request.allocation` 迁到补请购行，最后和原有可用请购分录一起下推生成采购订单。
- 自动生成的请购单跳过“同日同物料已有请购单”的重复拦截；补请购单保存后若采购订单推送事务回滚，下次重试会重新生成补请购单，并通过 `FNote` 中的 `SNKG-*` 标记（或编号唯一兜底）认领金蝶已存在的补请购单，避免金蝶重复建单。
- 已被金蝶请购单或采购订单占用的旧请购行保留历史，不修改旧请购单；采购行迁移后其 `purchased_qty` 自动按新的分配重新计算。
- **下推成功但 Save 失败的重试（19.0.10.89）**：保留金蝶目标单号/内码后再次推送时，不再重新生成补请购单或迁移采购行分配，而是读取原目标订单并按最新请购分录内码做映射；若金蝶目标订单已不存在或已作废，先清除本地目标标识再重新下推。
- **已存在下游单据的请购单（19.0.10.89）**：采购订单推送前若来源请购单本地状态不是已审核（如 modified/error），先查询金蝶是否已有非作废的下推采购订单；已有下游时不再尝试 `UnAudit` 更新请购单，而是读取金蝶当前分录内码、把本地状态同步为已审核后继续下推。无下游时才走正常更新流程。
- **分录内码刷新（19.0.10.89）**：判断请购分录可下推数量及匹配采购订单分录前，都会从金蝶请购单回读最新分录内码并写回 `purchase.request.line.kingdee_entry_id`，避免请购单重存换号后把可用分录误判为无剩余数量。
- **下推校验失败转草稿（19.0.10.91）**：请购单已有下游单据时不能反审核修改到货日期或缺建议供应商的分录；金蝶下推改用 `IsDraftWhenSaveFail=true`，校验失败时先生成无编号的草稿目标单，再用编号规则分配订单号，按采购订单的采购日期、计划交货日期、供应商与数量带 `FID`/`FEntryID` 保存，随后提交审核。不会为已有请购单再生成补请购单，原请购分录按实际订单数量回写。
- **已有请购单不生成补请购单（19.0.10.92）**：采购行只要引用了已有请购单，就只从该请购单转换；若该请购单在金蝶剩余可下推数量不足或无法转换，直接报错让业务调整采购订单/请购单，不再创建补请购单。补请购单仅用于采购行完全没有请购来源的情况。
- **库存推送的批号、仓位与已有入库单兜底（19.0.10.119）**：
  - 批次管理物料在金蝶无批号主数据时，`_kingdee_create_default_batch()` 自动创建占位批号 `1`（`BD_BatchMainFile`，业务类型库存、生效），避免首次入库 Push 报“启用了批号，批号为空”。
  - 补写收料通知单分录仓库时，若仓库启用仓位管理，同步写入该仓库默认仓位组合（`_kingdee_fg_receipt_location()` 取 `F_QNBG_Flex` 对应 `FStockLocId` 动态字段），且仓库字段在前。
  - 下推库存前先按来源收料通知单查找已存在的 `STK_InStock`；若其分录来源已覆盖本次收料分录且数量/批号匹配，直接认领该单据并继续提交审核，不再重复 Push（人工在金蝶先建的入库单也能被接管）。
- **同一 Odoo 采购订单映射多张金蝶采购订单（19.0.10.132）**：历史采购订单可能对应多张金蝶采购订单（如 `P00101` 同时对应 `CGDD26050134` 与 `CGDD26060250`）。订单行 `kingdee_entries` 可带 `kingdee_master_id` / `kingdee_number` 指明分录所属源采购订单；收货单按分录所属的源采购订单分别下推、对齐收料通知单，多张通知单存入 `kingdee_receive_links`，后续 IQC 检验与采购入库按物料选择或拆分对应通知单。
- **来料检验反写单补审（19.0.10.133）**：Odoo 推送检验结果时在审核前把分录质检状态写成「质检完成」，金蝶审核会提示「不能从质检完成执行至质检完成」，检验单虽已审核，但自动生成的检验反写单 `QM_QCWriteBack` 会停在「重新审核(D)」或「审核中(B)」，导致之后反审检验单被拒（提示先提交审核检验反写单）。`_kingdee_push_one()` 审核后调用 `_kingdee_audit_writebacks()`，按分录 `QCFormId`/`QCBillNo` 找到反写单并提交、审核；若收料通知单已回写数量而被金蝶以「检验关联数量小于检验数量」拒绝，不阻断检验单推送，错误写入同步消息 `kingdee_sync_message` 提示人工处理。
- **已有已审核检验单的复用（19.0.10.111）**：一张金蝶检验单 `QM_InspectBill` 可包含同一收料通知单多条物料分录，而 Odoo 按物料/批次拆成多张 `qms.inspection`。后续检验单查找已有检验单时，若金蝶单据已审核且对应分录的检验结果、检验/合格/不合格数量、使用决策、处置数量已与 Odoo 一致，`_kingdee_apply_inspection()` 直接复用该单据和分录回写本地身份/状态，不再尝试 `UnAudit` 重写整张已审核检验单（金蝶会以“采购收料单接收数量将小于关联入库数量”拒绝）；不一致时才走原更新流程。
- **金蝶备注不再写入 Odoo 追溯文本（19.0.10.110）**：所有单据同步不再把 `Odoo <model> <单号>` 写入金蝶备注/说明字段（表头 `FNote`/`FDescription`、分录 `FEntryNote`/`FNoteEntry`/`FEntrynote`）；只保留业务字段本身（销售订单摘要、请购单来源/说明、单据行备注、检验 `FMemo`、费用应付单 `FAP_Remark`、价目表/BOM 备注等），业务字段为空时不写。`_kd_note_text()` / `_kingdee_note_trace()` 及各处追溯回退已删除。
- **质检中转作业单不再误报推送失败（19.0.10.125）**：三步收货中的质检移库（操作类型 `qc_type_id`）只是 Odoo 内部环节，金蝶侧由收料通知单与采购入库单体现。`stock.picking.action_kingdee_push()` 会先过滤这类无金蝶单据种类的作业单：只选中质检单时返回提示而非失败，混选时只推送其余可推送单据，不再把质检单标成错误状态。
- **库存下推转换丢批号的草稿兜底（19.0.10.124）**：`PUR_ReceiveBill` 下推 `STK_InStock` 时，若来源分录的批号主档从未入库（如批号无入库日期），金蝶转换会丢弃目标分录的 `FLot` 并以“启用了批号，批号为空”失败。`_kingdee_push_down_stock_in()` 捕获该错误后改用 `IsDraftWhenSaveFail=true` 生成草稿入库单，`_kingdee_fill_converted_stock_in_lots()` 按来源分录（`FInStockEntry_Link.SId` 对应收料分录）回填 `FLot` 并 `Save` 草稿使其取号，随后沿用正常流程回填创建人、审核人并提交审核。
- **多张请购单合一张采购订单与已有下游请购单的就地对齐（19.0.10.108）**：金蝶一次转换可以把多张请购单的分录合并成一张采购订单（按供应商/日期分组相同即可，已实测 `CGDD26120142` 同时关联 `CGSQ26120045` 与 `CGSQ26120070` 的分录）。已有下游采购订单的请购单虽然不能反审核，但已审核单据仍可直接 `Save` 修改剩余分录的 `FSuggestSupplierId` / `FArrivalDate`（保持已审核状态），因此 `_kingdee_align_for_conversion()` 在下游已存在时改为直接保存对齐剩余分录，不再静默跳过，避免因旧供应商/过期交期导致一次转换被拆成多张草稿采购订单而匹配失败。
