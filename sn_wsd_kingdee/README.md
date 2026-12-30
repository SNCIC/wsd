# sn_wsd_kingdee（金蝶云星空对接）

## 功能概述

### 生产单据关联推送

在 Kingdee 账套启用「关联生产单据」后，制造订单用 `SCDD05_SYS` 保存至 `PRD_MO`，并按对应的金蝶 BOM 展开。确认前同步产品、BOM、工艺路线、车间和计量单位。已推送的制造订单修改作业类型（车间随作业类型映射）、工艺路线、BOM、数量、计量单位或计划开始时间后，Odoo 自动标记为待更新；更新已审核的金蝶生产订单时先反审核，再带 `FID` 与分录 `FEntryID` 保存并重新提交审核。更新或取消已开工的金蝶生产订单时，会先按金蝶规则删除自动生成的工序计划并反执行至计划确认。生产订单审核后自动执行至开工（业务状态 4），并校验开工状态；在 Odoo 取消制造订单会同步删除金蝶生产订单（先反执行回计划确认并反审核；金蝶拒绝时回滚 Odoo 取消）。Odoo 制造订单类型为“返工订单”时，金蝶使用返工生产单据类型 `SCDD09_SYS` 并写入 `FIsRework=True`，普通订单使用 `SCDD05_SYS`；返工订单允许不带 BOM。金蝶返工单据类型不会自动生成工序计划，此时订单先审核同步并在消息中提示，待金蝶生成并审核工序计划后再次推送即可执行至开工。制造订单定制的专属工艺路线（`*-MO-*`）在创建时自动保存到金蝶（保持可编辑，便于设计器调整后再次同步），推送该制造订单前再自动提交并审核路线，以订单产品物料编码作为路线物料。金蝶按生产订单生成用料清单后，Odoo 已完成的生产前领料调拨按用料清单分录下推至 `PRD_PickMtrl`。Odoo 生产订单上增删或修改组件后，系统会标记订单待更新并按 Odoo 实际组件同步金蝶生产用料清单（`PRD_PPBOM`）的分录与数量，再重新提交审核。金蝶侧不细分批号：领料行发送的批号按账套库存解析，Odoo 批号在金蝶同仓库有库存时沿用，否则取该物料在该仓库持有库存的批号（多为占位批号 `1`），无库存时回退该物料的唯一批号；金蝶物料未启用批号管理时不发送批号，启用批号管理的物料在缺批号时提前报错。同一用料分录的多个批号或仓库写成同一张 `PRD_PickMtrl` 的多行；Odoo 只领部分组件时只保留对应分录，其余分录由 `IsDeleteEntry` 删除；用料清单同物料同单位多条分录时按未领数量顺序分摊；启用仓位管理的仓库（如 `02.04` 板表零部件仓）按金蝶库存回填实际仓位维度 `FStockLocId`，超领直接调拨单同时写入 `FSrcStockLocId`。

工序计划优先使用金蝶已有记录。没有计划时，从生产订单按 `SFC_MO2OPTPLN` 下推。先在金蝶审核、下达工序计划，将自动入库设为「否」，再从已确认的 MES 报工的 Kingdee 页推送。金蝶按 `SFC_OPRTPLAN2OPTRRPT` 生成工序汇报，Odoo 回填合格量、加工时间及人员计件明细。报工自动推送默认关闭，通过单据映射启用。

试点覆盖两步制造的生产前领料及普通合格报工。同一用料分录的不同批号按不同调拨下推。领料数量超过金蝶用料清单未领数量（如电子料整盘领料）时，下推按未领数量生成 `PRD_PickMtrl`，超出部分按同一批号生成 `STK_TransferDirect` 直接调拨单，调入车间对应的金蝶虚仓并写入调出/调入部门；调拨单号按 `STK_TransferDirect / ZJDB01_SYS` 编号规则另分配。车间虚仓与车间部门优先取车间配置（`Kingdee Workshop Stock` / `Kingdee Workshop Department`），调出部门取金蝶账套的 `Surplus Transfer Out Department`（为空时取默认部门）。线边自有库存和返修、报废另行联测。下推响应超时或目标不唯一时，先核对同步日志及金蝶目标单据。只有记录到唯一转换结果才继续更新及审核。

通过金蝶官方的 Python 版 WebAPI SDK（`k3cloud_webapi_sdk`）对接金蝶云星空（K/3 Cloud）：

- 在“设置 → Kingdee”里维护 WebAPI 连接参数与物料默认组织
- 一键测试连接：不需要先保存设置，可直接用当前填写的参数跑一次真实业务查询（读取 1 条物料编码）来验证凭据；
  `GetDataCenters` 是免鉴权接口，凭据错也照样返回，不能用来验连
- 分页读取：`iter_bill_query()` 按金蝶语义翻页（`TopRowCount` 是绝对终止行号而非页大小，必须随偏移增长）
- **统一的同步控制台**：`Kingdee → Synchronization`（同步）下按方向分「金蝶 → Odoo」与「Odoo → 金蝶」，
  页面按模块分组列出每个同步对象，行内 **Synchronize** 直接同步（入站另有 `Preview` 预演，不写入）。
  调度键是 **(方向, 金蝶对象)** 而不是 Odoo 模型——客户与供应商共用 `res.partner`，只能靠对象区分。
  已登记但尚未实现的行会灰显且不显示按钮，控制台因此同时是**账套基础资料地图**
  （全量清单、被引用次数与实施顺序见 `docs/基础资料同步清单.md`）
- 物料主数据双向同步：`BD_MATERIAL` 的保存、提交、审核、反审核、查看，以及批量导入——带回**规格型号**、
  物料属性 / 类别 / 分组的**编码与其中文名**，自动落 Odoo 产品类别，并把物料置为**管理库存 + 按批次追溯**
- 物料默认值出站：`BD_MATERIAL` 的默认仓库（`SubHeadEntity1.FStockId`）、仓位（`FStockPlaceId`，按
  `BD_FLEXVALUESDETAIL` 维度展开为 `FSTOCKPLACEID__FF…`，并排在仓库之后发送）、启用批号管理
  （`FIsBatchManage`）与生产车间（`SubHeadEntity5.FWorkShopId`）。新建物料推送前必须在金蝶页签填写
  `Kingdee Warehouse`；仓位留空时启用仓位管理的仓库取仓库默认仓位（`F_QNBG_Flex`，无默认时取占位 `A000`）；
  批号开关取 Odoo 是否按批次/序列号追溯；车间未填写时取物料清单车间映射的金蝶部门编码。已有物料只回传
  已读到的仓库 / 仓位 / 车间，不自动切换账套的批号开关。这些字段随导入与刷新回读；修改仓库会清空本地仓位
  以便重取；推送后仅对空字段回写实际发送的仓库 / 车间 / 批号开关
- 物料图片出站：Odoo 主图（`image_512`）先上传到账套的**文件服务**（用账套的登录用户密码换
  `Context.UserToken` 作为上传 token），物料写入**图片(文件服务器)**
  （`FImageFileServer` + `FImgStorageType=B`）；账套没有配置登录密码时退回**图片(数据库)**
  （`FImage1`，`FImgStorageType=A`）。只在图片变化时重发（`Sent Image` 指纹），不跟随每次保存；
  图片回读不随批量查询带出（一张图数百 KB，会把全量查询拖垮）
- 文件服务不认 WebAPI 的 App 签名，只认登录用户 token：账套上的 `Login Password` 只给文件服务用，
  不填不影响其它同步
- 物料的禁用/反禁用与 BOM 同一套规则：产品**存档**即在金蝶禁用（`Forbid`），**取消存档**时金蝶若为禁用
  则反禁用（`Enable`）；表单 Kingdee 页签的「Disable / Enable in Kingdee」按钮也会同时归档/取消归档 Odoo 记录，
  两边状态一起变，失败则两边都不变
- 客户与供应商主数据：`BD_Customer` 双向（保存 / 提交 / 审核 / 反审核 / 查看 / 删除），
  `BD_Supplier` **仅入站**。两者在 Odoo 里都是 `res.partner`，但账套**分别编号**，
  所以各有一套金蝶字段（`kingdee_number` 对 `kingdee_supplier_number`），
  入站还会写 `customer_rank` / `supplier_rank`；**推送客户时只取真正的客户**，
  本库 831 个纯供应商不会再被当作客户写进金蝶
- 基础资料入站：`BD_Currency` 币别（按 ISO 代码**认领**已有币别，不重复创建）、`BD_Department` 部门、
  `BD_UNIT` 计量单位（按名称认领，并把金蝶的单位组换算重建成 Odoo 的参考单位链条，**只添加不拆散**）、
  `BD_STOCK` 仓库（落为内部库位：Odoo 仓库的短名只有 5 字符，装不下账套的 `02.01禁用`）、
  `BD_BatchMainFile` 批号主档（必须有物料，否则明确报错）、`BD_Empinfo` 员工与 `HR_ORG_HRPOST` 岗位
  （部门/岗位按金蝶编码解析，解析不到就留空）、`BD_BANK` 银行（按名称认领）
- 物料清单（`ENG_BOM`）出站：按 `<父项物料编码>_V<主>.<次>` 编号，整棵树随表头一次 Save；**存档即禁用**——
  BOM 在 Odoo 被存档（人工存档，或 ECO 升版时废弃旧版本）后，金蝶侧走 `Forbid` 操作把该版本置为禁用
  （`FForbidStatus`），取消存档再 `Enable` 反禁用。禁用状态与单据状态（`FDocumentStatus`）相互独立，
  所以表单单独显示“金蝶已禁用”，列表的“金蝶状态”在禁用后依旧是“已审核”；也可在 Kingdee 页签手动禁用/反禁用
- 物料清单的**物料属性 / 套件 / 跳层**与 Odoo 的 BOM 类型双向对应：金蝶 BOM 页签显示的「物料属性」来自父项物料
  `BD_MATERIAL.FErpClsID`，套件标记来自 `BD_MATERIAL.FSuite`（`1=是 / 0=否`），子项跳层来自 `ENG_BOM.FTreeEntity.FISSkip`。
  入站优先按 `FSuite=1 → phantom`，否则 `FErpClsID 3 委外 → subcontract（分包（委外））`、
  `2 自制 → normal（制造该产品）`；出站修改 BOM 类型时同步更新父项产品（`phantom → FSuite=1`、
  `subcontract → FErpClsID=3 且 FSuite=0`、`normal → FErpClsID=2 且 FSuite=0`）并推送物料；
  套件 BOM 的子项指向套件时，子项行带 `FISSkip=True`（跳层），已从金蝶读到的跳层值保存在物料清单行的
  `kingdee_is_skip` 并原值回传。`FBOMUSE`（BOM用途）另存 `kingdee_bom_use`，入站读取、出站原值回传，避免把「通用」覆盖成默认值
- 子项用量按**分子 / 分母**成对同步：Odoo 的 `qty_numerator` / `qty_denominator` 与金蝶的
  `FNUMERATOR` / `FDENOMINATOR` 一一对应，**不约分也不折算成小数**——改分子只动分子、改分母只动分母；
  入站同样照搬账套的分子分母（分母为 0、非整数或超过 20000 时才回退为“用量 / 1”）
- **采购价目表**（`PUR_PriceCategory`）：表头新建 `sn.purchase.price.list`（供应商、币别、价格类型、
  价目表对象、含税标记），明细**直接落在 `product.supplierinfo`**——它本来就是 Odoo 唯一的供应商价格存储，
  `_select_seller()` 取价只读它。一条明细 = 物料 + 计价单位 + 数量段 + 生效/失效日期 + 单价/含税单价/税率，
  与金蝶「同一物料多条按日期分段的历史价」同构，所以采购订单选供应商后**自动带出行单价**，无需任何取价代码。
  入站把账套 1435 张价目表读进来，出站按编号 `Save` → `Submit` → `Audit`（同编号即更新，重试幂等）。
  新增/改价明细须先由采购员「提交审核」、采购经理「审核」，审核通过即自动推送金蝶
  （见 `docs/基础资料同步清单.md` §8.4）
- **采购调价表**（`PUR_PAT`）：`sn.purchase.price.adjust` 复刻金蝶的三段生命周期——
  草稿 → **生效** → 推送（`Save` → `Submit` → `Audit` → **`Effectitve`**）。生效时按调价类型写价目表：
  `A` 新增价格（新价格从明细日期起，原价格当日失效）、`B` 修改现行价格、`D` 删除（失效日期收到调价日），
  与账套保留日期分段的做法一致
- **价格只能通过调价单变动**：属于价目表的 `supplierinfo` 行被采购订单改价时**不会**被直接改写，
  而是生成一张调价草稿（`sn.purchase.price.adjust`），生效后才同时改 Odoo 与金蝶；手工维护的
  普通供应商价格（无价目表）保持原有回写行为
- 物料推送的单位不再只靠设置页的默认值：按 **物料上的编码 → 产品自身单位的金蝶编码 → 设置页**
  三级取值。物料级优先是为了**不改动账套里已有物料的单位**；产品单位这一级才是替代硬编码的那一级
- 新单据只需实现字段映射与 payload（`_kingdee_number()` / `_kingdee_payload()`），状态、动作、
  逐条错误隔离、日志与通知由 `sn.wsd.kingdee.sync.mixin` 提供，工序见 `docs/kingdee-接入SOP.md`
- 每次调用都落库到“金蝶同步日志”，含请求/响应报文、耗时、错误信息；**失败的日志用独立事务写入，不会因为后续报错回滚而丢失**
- 错误按金蝶 `MsgCode` 给出可操作提示（`1` 凭据错且重试无效、`4` 表单不存在、`8` 参数为空、`9` 字段名不存在）
- 定时任务刷新已对接物料（默认关闭）
- 物料表单新增“Kingdee”页签，可查看同步状态与相关日志

> **子实体字段必须嵌套**：Material 的子实体字段（`SubHeadEntity`、`SubHeadEntity1`…
> `SubHeadEntity6`）平铺发送会被 WebAPI 拒绝——报"寻找实体上 X 对应的属性描述符失败，
> 实体不存在此属性"；必须按元数据 `entityKey` 嵌套，单据头字段（`FCreateOrgId` /
> `FUseOrgId` / `FNumber` / `FName` / `FMaterialGroup`）才平铺。字段与实体的对应见
> `models/product_template.py` 的 `MATERIAL_FIELD_ENTITY`。特别注意 `FErpClsID`（物料属性）
> 平铺一定被拒且会被金蝶默认成 `1`（外购），必须嵌套在 `SubHeadEntity` 里才能写入 2=自制。

> **字段标识来源：** 任何 `formId` / `fieldKey` 一律以本地离线金蝶知识库为准
> （`odoo-kingdee/data/kingdee-openapi`）：
> **`fields_master.csv` 查字段名 / 必录 / 枚举 / 引用对象 —— 该表把实际账套元数据合并到
> 平台登记版之上，「必录」以账套为准**；`kingdee_api_catalog.csv` 查 formId 与操作；
> 只有在需要完整实体树时才读 `metadata/{formId}.json`（那是**平台登记版**）。
> **禁止凭命名习惯或 SDK 自带 demo 推测：** demo 里的 `FUserOrgId` 已失效，
> 正确为 `FUseOrgId`；本文档字段名均按该索引校正过。

> ⚠️ **平台版元数据 ≠ 账套元数据，两者的「必录」会不一致。** 实测 `BD_Customer`：
> 平台版 `metadata/BD_Customer.json` 只标 `FName` / `FCreateOrgId` / `FTRADINGCURRID` 必录，
> 而账套版**另外**标了 `FSELLER`（销售员）/ `FSALDEPTID`（销售部门）/ `FTTel`（固定电话）。
> **只读平台版会漏掉账套的强制字段**，只能等 `Save` 被拒才发现。查必录请用主索引
> （`python tools/kingdee_fields.py must <formId>`；`tools/probe_form.py` 默认也读主索引，
> 加 `--legacy` 才读平台版树）。

> **默认值只有一个来源**：连接与物料的默认值（`lcid`、`org_num`、超时、单位、物料属性、
> 物料类别、物料分组）集中在 `models/kingdee_client.py` 的 `DEFAULTS`；设置页只存与默认值不同的部分，
> 调用方一律通过 `get_unit_number()` / `get_setting()` 读取，不要在别处再抄一份。

## 依赖

- Odoo：19.0
- Odoo 模块：`base`、`web`、`product`（含 `uom`）、`hr`（部门基础资料用）。
  **依赖按需增加**：仓库落地时才加 `stock`，会计科目类落地时才加 `account`，
  这样「在控制台加一行」永远不会顺手拖进一个应用
- Python（Odoo 必装）：`requests`
- 金蝶 WebAPI SDK：本地 wheel，**不在 PyPI 上**，随本模块一起分发：
  `sn_wsd_kingdee/SDK_Python3.0_V8.2.0/python_sdk_v8.2.0/kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl`

> ⚠️ **发行名 ≠ 导入名：** wheel 的文件名/发行名是 `kingdee.cdp.webapi.sdk`，但它装出来的可导入包是 **`k3cloud_webapi_sdk`** （wheel 内的 `top_level.txt` 即此）。
> 所以 `pip show kingdee.cdp.webapi.sdk` 有输出 **不等于** 代码可用；真正的判据是能 import k3cloud_webapi_sdk。代码里的导入是 `from k3cloud_webapi_sdk.main import K3CloudApiSdk` （与官方 demo 一致），**不要** 照着 wheel 文件名去改导入。

SDK 采用懒加载（`models/kingdee_client.py`），因此**未安装 wheel 时模块也能正常安装和配置**，只有在真正调用接口时才会报出带安装命令的错误提示。

`kingdee.cdp.webapi.sdk` 为 MIT 许可，声明依赖 `requests`、`urllib3`。

### SDK 目录里哪些要部署

| 内容 | 部署需要吗 | 说明 |
| :--- | :--- | :--- |
| `python_sdk_v8.2.0/kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl` | **需要** | 运行时依赖的安装来源，随仓库一起带上即可保证任何新机器都能确定性安装 |
| `python_sdk_demo/` | 不需要 | 官方示例（含 `.idea`、`.pytest_cache`），仅供开发查接口用法 |
| `Python3.0SDK使用说明.docx` | 不需要 | 官方文档 |
| `python_sdk_demo/conf.ini` | **禁止部署** | 内含体验环境的真实 `AppID` / `AppSecret` / `AcctID`；已在仓库根 `.gitignore` 忽略（`**/SDK_Python3.0_V8.2.0/python_sdk_demo/conf.ini`），`git clone/pull` 不会带出 |

> 运行时真正被 import 的是**装在 Odoo 解释器里的包**，而不是这个目录本身；目录只是“安装来源”。

## 部署（正式环境）

Odoo **不会**自动安装本地 wheel（`external_dependencies` 只能从 PyPI 安装），必须手动装进**运行 Odoo 的那个解释器**。顺序：同步代码 → 停服务 → 装 SDK → 升级模块 → 起服务 → 验收。

### 1. 同步代码

把 `myaddons` 同步到服务器的 addons 目录（例：`/opt/odoo/odoo19/myaddons`）。若服务器是 git 仓库：

```
cd /opt/odoo/odoo19/myaddons
git fetch && git merge --ff-only origin/main
```

### 2. 安装 SDK（关键：用 Odoo 自己的解释器）

先查出 Odoo 实际使用的解释器，**不要** 用裸 `python3` / `pip` （极易装到别的环境）：

```
ps -eo pid,user,args | grep -i odoo | head      # 例：/opt/odoo/venv/bin/python3 …/odoo-bin -c /etc/odoo19.conf
systemctl cat odoo19 | grep -i exec             # 容器部署则看 docker inspect <容器> | grep -i cmd
```

用同一个解释器安装模块内的 wheel，并立即自检：

```
PY=/opt/odoo/venv/bin/python3                   # ← 换成上一步查到的解释器
$PY -m pip install /opt/odoo/odoo19/myaddons/sn_wsd_kingdee/SDK_Python3.0_V8.2.0/python_sdk_v8.2.0/kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl
$PY -c "import sys, k3cloud_webapi_sdk; print('SDK_OK', k3cloud_webapi_sdk.__file__, sys.executable)"
```

Windows 开发机：

```
.venv\Scripts\python.exe -m pip install "myaddons\sn_wsd_kingdee\SDK_Python3.0_V8.2.0\python_sdk_v8.2.0\kingdee.cdp.webapi.sdk-8.2.0-py3-none-any.whl"
```

### 3. 升级模块并重启

```
systemctl stop odoo19
su - odoo -s /bin/bash -c "/opt/odoo/venv/bin/python3 /opt/odoo/odoo19/odoo-bin -c /etc/odoo19.conf -d <数据库名> -u sn_wsd_kingdee --stop-after-init --no-http"
systemctl start odoo19
```

（服务用户以 systemd 单元里的 `User=` 为准；`-d` 取实际库名，本例 `odoo19`。）

### 4. 验收

1. 设置 → Kingdee：填好 `Server URL / Account ID / User Name / App ID / App Secret` → 点 **Test Connection**，成功会提示
   “连接成功：凭据已通过 `BD_MATERIAL` 查询校验（读取 N 行）”，该结论来自真实业务查询（`GetDataCenters` 免鉴权，不作凭据判据）
2. 取一个物料点 **Save to Kingdee**，到 `Kingdee → Sync Logs` 看请求/响应报文
3. 若报“组织”相关错误，再补 `Organization Number`（该账套的组织编码）与 `Create Organization`

### 5. 排查「运行 Odoo 的解释器未安装金蝶 WebAPI SDK（No module named 'k3cloud_webapi_sdk'）」

该提示只说明**运行 Odoo 的解释器 import 不到这个包**。提示末尾会直接给出**可复制的安装命令**（由 `sys.executable` 与模块内 wheel 的绝对路径拼成），先照抄执行；若仍失败，再按序核查：

1. 用 `ps -eo pid,user,args | grep -i odoo` 找到真正的解释器（如 `/opt/odoo/venv/bin/python3`）
2. 用它验证：`<该解释器> -c "import k3cloud_webapi_sdk"`，再用 `-m pip show kingdee.cdp.webapi.sdk` 对照
3. 常见原因：装进了别的 venv / 系统 python；`pip install --user` 装到了另一个用户（Odoo 以 `odoo` 运行）；装在容器外而 Odoo 在容器内；Debian/Ubuntu 24.04 的 `externally-managed-environment` 拦截（实际未装成功）；装完没重启服务
4. 用同一解释器重装后（多 worker 时确认全部重启）执行 `systemctl restart odoo19`

## 金蝶侧准备

1. 在金蝶云星空产品中打开「第三方系统登录授权」，创建应用并记下 **应用ID / 应用密钥 / 授权用户**
2. 在 `open.kingdee.com` 的同一授权项中取得 **数据中心标识（AcctID，即账套ID）**
3. 确认 WebAPI 服务已开通，并将 Odoo 服务器出口 IP 加入白名单
4. 确认服务地址：公有云/体验环境 `https://apiexp.open.kingdee.com/k3cloud/`；私有云为 `https://<域名>/k3cloud/`，必须以 `/k3cloud/` 结尾
5. 单据字段名（`FNumber`、`FName` 等）需查阅金蝶 WebAPI 文档或产品内的接口示例，SDK 本身不携带字段元数据

## Odoo 侧配置

进入 `设置 → Kingdee`：

| 配置项 | 说明 |
| :--- | :--- |
| Server URL | 金蝶环境地址，以 `/k3cloud/` 结尾 |
| Account ID | 数据中心标识（AcctID） |
| User Name | 授权的金蝶用户 |
| App ID / App Secret | 第三方系统登录授权的应用 ID 与密钥 |
| Organization Number | 组织编码，启用多组织时才需要 |
| Locale ID | 账套语系，默认 2052 |
| Connection / Request Timeout | 连接与读取超时（秒） |
| Create Organization | 物料创建组织（`FCreateOrgId`），**必填** |
| Material Unit | 物料计量单位：金蝶 `BD_UNIT` 编码（如 `001`=只、`GE`=个），写入物料的基准/库存/采购/销售等 7 个单位字段；留空按 `001` |
| Use Organization | 物料使用组织（`FUseOrgId`），留空则取创建组织 |
| Customer Currency | 客户结算币别（`FTRADINGCURRID`，如 `PRE001`），留空按 `PRE001` |
| Customer Salesman & Department | 本账套要求客户必填销售员（`FSELLER`）与销售部门（`FSALDEPTID`），部门须为销售类部门（如 `ZN0801` 销售一部） |
| Scheduled Material Refresh | 允许定时任务刷新已对接物料 |

配置完成后点 **Test Connection**，成功会提示“凭据已通过 `BD_MATERIAL` 查询校验（读取 N 行）”。

> 注意：`App Secret` 保存在 `ir.config_parameter` 中，数据库内为明文，请把设置页权限限制在管理员范围内。

## 用户操作

### 1）把物料推送到金蝶

进入 `库存/销售 → 产品`，打开某个产品：

1. 物料编码以产品的内部参考（`default_code`）为准，金蝶 `FNumber` 跟着它走；`Kingdee Number` 为只读回显的金蝶当前编码，`Kingdee Unit` 留空则取 `设置 → Kingdee → Material Defaults` 里配置的物料计量单位
2. 点击 **Save to Kingdee** → 状态变为 `Saved`
3. 需要走审批流时依次点 **Submit** → **Audit**；需要退回时点 **Un-audit**
4. 点击 **Refresh from Kingdee** 可按物料编码回读金蝶侧的编码/名称/内码
5. 复制产品时自动续编的编码不会立即推送；把内部参考改成自定义编码保存后，带金蝶内码更新原物料编码。修改已对接物料的编码时会先校验编码不与 Odoo/金蝶重复，已提交或已审核的物料需先反审核

批量操作：在“产品”列表勾选多行 → `动作` 菜单 → `Kingdee: Save Materials / Audit Materials / Refresh Materials`。

### 2）把客户推送到金蝶

打开某个客户（`销售 → 客户`），切到 **Kingdee** 页签：

1. `Kingdee Number` 留空则取客户的 `参考`（`ref`），两者都空时报错提示
2. 先在 `设置 → Kingdee` 配置 `Customer Currency` 与 `Customer Salesman & Department`
   （本账套要求客户必须有销售员 `FSELLER` 与销售部门 `FSALDEPTID`，否则推送被拒），也可在客户上覆盖
3. 点 **Save to Kingdee** → `Saved`；本账套的客户必须先提交（Submit）再审核（Audit），否则审核会被拒绝
4. **Refresh from Kingdee** 按客户编码回读；**Delete in Kingdee** 删除金蝶侧记录并清空对接状态

批量操作：在客户列表勾选多行 → `动作` 菜单 → `Kingdee: Save / Audit / Refresh Customers`。

### 金蝶用户映射与单据创建人

菜单 `Kingdee → User Mapping`（或在用户表单的 **Kingdee** 页签）按金蝶账套维护 Odoo 用户与金蝶用户的对应关系：

1. `Kingdee User ID` 填金蝶 `BOS_User` 的 `FUserID` 内码；同一 Odoo 用户在中南、南锦两个账套的 `FUserID` 可能不同，需分别维护
2. 在用户列表勾选后执行 `动作 → Kingdee: Map Users`，会按各账套的登录名（其次姓名）自动预填尚未映射的用户
3. 没有金蝶登录账号的 Odoo 用户，映射到金蝶岗位账号并勾选 `Role Account`（例如计划员映射到「生产计划员」、物控人员映射到「物料信息员」）；账套上 `Role Creator Kingdee User ID` 配置默认岗位账号，用户未单独映射时使用
4. 推送前会校验操作人能否解析出金蝶用户，缺失直接报错，不再静默落成集成账号
5. 创建人按实际操作人写入，审核人（`FApproverId`）按业务规则写入并在审核后回读校正；库存类单据：收料通知单/送检单的创建人和审核人取 Odoo 收货单验证人，来料检验单的创建人和审核人取收货后质检环节质检单的验证人，采购入库单创建人取入库单验证人、审核人取上游收货单验证人，生产领料单创建人取 Odoo 制单人、审核人取 Odoo 验证人（仓管员，无独立映射或仅岗位映射时取账套的 `Role Approver Kingdee User ID`）；采购申请、采购订单、销售订单、发货通知单、生产订单的审核人与创建人一致；修改人仍由金蝶 WebAPI 会话用户写入

### 3）同步控制台

所有同步都从这一个入口出发：菜单 `Kingdee → Synchronization` 下按方向分两个子菜单。

| 菜单 | 做什么 |
| :--- | :--- |
| `Kingdee to Odoo` （金蝶 → Odoo） | 从金蝶读回 Odoo |
| `Odoo to Kingdee` （Odoo → 金蝶） | 把 Odoo 推送到金蝶 |

两个页面是同一张**同步对象清单**，默认按「模块」分组，一行一个同步对象（当前是物料与客户）。
每行一个 **Synchronize** 按钮，点了直接同步、不弹向导；入站行另有 **Preview** 按钮，
只读金蝶并报出「预计新建 / 更新 / 跳过」多少条，不写任何数据。

行上的配置（点开该行修改）：

| 字段 | 说明 |
| :--- | :--- |
| `Module` | 分组归属：基础资料 / 销售 / 采购 / 库存 / 生产 |
| `Kingdee Filter` | 入站时的金蝶 `FilterString`，如 `FDocumentStatus = 'C'` 只读已审核；留空读全部 |
| `Batch Limit` | 单次上限，`0` 表示用同步自身的上限（导入不限；推送默认一封顶，见下） |
| `Linked Records` / `Pending` | 已对接条数 / 仍需推送条数 |
| `Last Call` | 该对象最近一次调用时间（取同步日志） |

> ⚠️ **推送方向会写入共享的金蝶账套。** 所以一次只发一批（物料 200 条、客户 50 条），且只挑
> 「从未保存 / 上次失败」的记录，不会把整本目录重推一遍。首次使用先点 `Preview` 看清要发多少条。

**加一个同步对象** = 一条数据（`data/kingdee_sync_targets.xml`）+ 该模型上对应方向的一个方法
（在 `models/kingdee_sync_target.py` 的 `SYNC_METHODS` 里登记一行），不需要新视图、新菜单或新向导。

匹配与去重（`_kingdee_find_material()` 逐条判定，顺序如下）：

| 情形 | 结果 |
| :--- | :--- |
| 已有产品的 `Kingdee Number` == 物料编码 | **更新**，不新建 |
| 某产品 `Kingdee Number` 为空、但其 **内部参考** 等于物料编码 | **关联** 该产品并补写 `Kingdee Number`，不新建 |
| 内部参考等于物料编码，但该产品已对接 **另一个** 金蝶编码 | **拒绝** 并报错，不新建（计入「失败」） |
| 以上都不中 | **新建** |
| 金蝶已禁用（`FForbidStatus = B`） | 默认**跳过**（不会归档 Odoo 产品） |
| `Kingdee Number` 相同的两条 | 由数据库 `UNIQUE(company_id, kingdee_number)` 兜底，同公司内插不进去 |

> ⚠️ **唯一的重复风险是「内部参考没填」。** 匹配键是物料编码，**不是名称**：若 Odoo 里已有的产品
> 内部参考为空（或填的不是金蝶编码），导入会为这些物料**新建**产品，结果是同名的两条。
> 首次导入前务必先 `Preview`，或先把既有产品的内部参考整理成与金蝶编码一致。
>
> 另一个边界：若两条 Odoo 产品的内部参考都与同一物料编码相同，只有**第一条**会被关联，另一条保持原样
> ——既不重复创建，也不会被接管，需要人工改掉它的内部参考。

导入结束后弹通知汇总「新建 / 更新 / 跳过 / 失败」条数，失败的逐条原因也在通知里（最多 5 条），
完整的请求与响应报文在 `Kingdee → Sync Logs`。

### 4）排查问题

进入 `Kingdee → Sync Logs`：

- 默认按时间倒序，错误行标红；可用「Errors」筛选
- 打开某条日志可看到完整的请求/响应报文与错误信息
- 通过“关联记录”列或 `Open Related Record` 按钮跳回对应产品

### 5）多公司：两个公司，两个账套

数据库里有两个公司时，**每个公司必须绑定它自己的账套**（`设置 → Kingdee → 账套` 的 `Companies`）：

- 账套行的 `Companies` 是**必填**的。调用前会校验「当前公司是否绑定了账套」，没有绑定直接报错，
  **不会**再退回系统参数（`ir.config_parameter`）里那套凭据——那等于借用另一个公司的账套，
  会把自己的数据写进错误的数据中心。
- 只有在**全库只有一个账套行**时（旧库尚未拆分账套），无公司的账套行才作为该库的全局配置生效。
- 同步日志（`Kingdee → Sync Logs`）新增 **Kingdee Account** 列与分组，每次调用都能回答
  “这条记录去了哪个账套”，不必只看公司。
- 同一物料/客户编码在两个公司是**两条独立记录**：导入只在当前公司内匹配
  （`_kingdee_company_domain()`），不会“认领”另一个公司的同编码记录；
  共享（`company_id` 为空）的记录默认也不参与匹配，只有客户（`res.partner`）例外。
- 新物料的号段分配（`_kingdee_allocate_number()`）按公司计数并加公司维度的锁，
  两个公司各自的流水互不影响。
- 账套行的 **Synchronization Enabled**（`sync_enabled`，默认开启）是**该账套的总开关**，
  只影响该账套绑定的公司：关闭后自动推送、定时重试、附件上传、手工推送/刷新、同步控制台、
  库存对比、单据编号读取金蝶最大流水号以及联系人/供应商编号读取金蝶编码等全部停止，
  业务单据和主数据仍可正常保存在 Odoo（状态保持 `Not Synchronized`）。历史金蝶单号与同步日志保留；
  重新开启后按既有重试/推送规则恢复。设置路径：`设置 → Kingdee → 账套`（列表与表单均显示该开关）。
  **南锦账套（浙江南锦电气有限公司）明确不走同步**：`sync_enabled=False`，Odoo 侧的归档/取消归档、禁用/启用按钮
  都不会调用金蝶，金蝶侧数据保持原样。

### 6）物料对账（Audit / Reconcile）

产品列表的 `动作` 菜单新增两项（仅系统管理员）：

| 动作 | 作用 |
| :--- | :--- |
| `Kingdee: Compare Materials` | **只读**对账：读取当前公司账套的全部物料，逐条比较 规格型号 / 助记码 / 物料分组 / 物料类别 / 计量单位 / 物料属性，报告「不一致 / 本库没有 / 账套中已无该编码」的条数与样例 |
| `Kingdee: Reconcile Materials` | 对**选中的**物料按账套重新读取并对齐（不新建产品）；只写账套拥有的那几项 |

整本目录对齐（一次性维护，从服务器 shell 执行，避免一个网页请求跑十几分钟）：

```bash
/opt/odoo/venv/bin/python /opt/odoo/odoo19/odoo-bin shell -c /etc/odoo/odoo-erp.conf -d odoo_erp --no-http <<'PY'
company = env["res.company"].search([("name", "like", "中南")], limit=1)
model = env["product.template"].with_company(company)
print(model._kingdee_audit_materials(sample=20))
print(model._kingdee_reconcile_materials(commit_every=200))
PY
```

`_kingdee_reconcile_materials()` 不新建产品：账套里有、本库没有的物料只在对账报告里列出来，
由人来决定是否导入。账套里**已禁用**的物料同样会对齐字段（只读它的分组/类别/单位/属性，
不会归档也不会重新启用产品）。

### 7）启用定时刷新（可选）

1. 在 `设置 → Kingdee` 勾选 `Scheduled Material Refresh` 并保存
2. 进入 `设置 → 技术 → 计划任务`，找到 `Kingdee: refresh linked materials`，把“有效”打开
3. 该任务每次取 50 条已对接物料，按上次同步时间从早到晚刷新

### 8）采购价目表与采购调价

菜单在**采购**应用里（不在 Kingdee 菜单下，采购员直接就能用）：

| 菜单 | 路径 |
| :--- | :--- |
| 采购价目表 | `采购 → 产品 → 采购价目表` |
| 采购调价表 | `采购 → 订单 → 采购调价表` |

**第一次把账套的价目表读进来**：`Kingdee → Synchronization → Kingdee to Odoo`，
在 `Purchase Price Lists` 行点 **Preview** 看要建多少张，再点 **Synchronize**。
前置条件是供应商与物料都已同步——明细靠物料编码、表头靠供应商编码定位，缺一个就逐条报
「…不在 Odoo」而不是建一条空价格。

**上线前的试推**：`python tools/try_save_price_list.py`（需 5 个 `KD_*` 环境变量，与 MCP 同名）。
它建一张 `ZZ-TEST-*` 价目表、回读比对、再删掉；价目表不是默认表、有效期 2099 年，所以中途失败也取不到价。

> ⚠️ **审核后就删不掉了**：本账套的已审核单据关联了工作流实例，WebAPI 既不能反审核也不能删除。
> 所以脚本**默认不审核**；要验证审核与生效就加 `--audit --with-adjust`，但之后必须在金蝶客户端手工删。
> 实测（2026-12-08）：`Save`/`Submit`/`Audit` 均成功；调价单**审核后即已生效**，再调 `Effectitve`
> 返回「已生效」（模块按良性处理）。

**日常维护（主要方式）**：采购员在**采购 → 配置 → 供应商价格表**里新增、修改、删除价格行即可，
保存后会自动同步到金蝶——价格行会挂到该供应商的价目表（没有就自动建一张），提交后按
`Save`（带金蝶内码）→ 需要时 `Submit`/`Audit` 重存整张价目表，新增的行随之加上、删掉的行随之移除。
前置条件：`Kingdee → 同步 → Odoo 到金蝶` 里 `Purchase Price Lists` 行的 **自动推送** 开关要打开
（数据里已默认打开），且供应商有金蝶编码。

**需要留痕的调价**：要保留「谁在什么时候把价格从多少调到多少」，就开一张采购调价表：
明细里只选**供应商价格**（下拉可直接搜物料或供应商，显示「物料 · 单位 · 单价 · 有效期」），
价目表、物料、单位、数量段、调前单价与含税价、有效期都会自动带出；再填**调后单价**、选调价类型
（默认「新增」＝从今天起改用新价，原价当日失效），点 **生效** → 价格写进价目表 → 自动推送金蝶
（`Save` → `Submit` → `Audit` → 生效）。

**采购订单改价**：订单确认时若发现行价与价目表不同，系统不会直接改写价目表，
而是**生成一张调价草稿**（`采购 → 订单 → 采购调价表`），由人确认后生效——这是金蝶的规矩，
也是 Odoo 与金蝶不会分叉的原因。手工维护的普通供应商价格（产品表单「供应商」页签、
没有价目表的行）仍按原逻辑回写。

### 9）采购费用应付单（费用应付单 → AP_Payable / YFD02_SYS）

菜单在 **采购 → 订单 → Expense Payables**，是 Odoo 里的独立采购单据
`sn.purchase.expense.payable`（明细 `sn.purchase.expense.payable.line`、付款计划
`sn.purchase.expense.payable.plan`），不改动 `account.move` 供应商账单。确认后按映射行推送到金蝶
`AP_Payable`（单据类型 `YFD02_SYS` 费用应付单，业务类型 `FY`）。

首次使用前先在 `Kingdee → Synchronization → Kingdee to Odoo` 对 **Expense Items**
点 `Preview` 再 `Synchronize`，把账套的 `BD_Expense` 费用项目读入 Odoo
（账套实测 40 条）。建单时填供应商、业务日期/到期日、结算币别、付款条件、采购部门/采购员、
立账类型、发票状态/号码、备注；勾选框对应金蝶 `FISTAX`（按含税单价录入）、`FISPRICEEXCLUDETAX`
（价外税）、`FISTAXINCOST`（税额计入成本）、`FIsGeneratePlanByCostItem`（按费用项目生成计划）。
明细行填写 **Expense Item**（费用项目编码）、费用承担部门（只能选已有金蝶编码 `kingdee_number` 的部门，
没有编码的部门需先在 `Kingdee → Synchronization` 同步/维护部门编码）、可选物料/计价单位、数量、单价/含税单价、
税率、折扣率与备注；`费用信息` 页签维护结算方式、本位币、汇率类型/汇率和到期日计算日期；
`付款计划` 页签按到期日生成一行 100% 付款计划（勾选按费用项目生成计划时按费用项目+承担部门拆分）。

- 单据状态为 `draft`（草稿，可编辑）→ `Confirm`（确认，锁定）→ 自动/手动推送到金蝶；
  `Save → Submit → Audit` 后回读核对状态、明细行数、未税/含税金额、逐行单价与税率；
  失败按现有退避重试并写同步日志/留言。
- 勾选含税单价录入时，按含税单价 ÷ (1+税率) 反推金蝶 `FPrice` 并发送 `FTaxPrice`（不重复计税）；
  未勾选时按 `单价 × (1+税率)` 反算含税单价。本位币金额按汇率换算，财务块使用供应商的结算方式
  （`FSettleTypeID`）、公司本位币、`HLTX01_SYS` 固定汇率类型。
- 确认后的单据取消会按映射行 `cancel_action` 结掉金蝶副本（`AP_Payable` 没有作废/关闭操作，映射为 `delete`：
  先反审核再删除）；按金蝶内码 `FID` 校验副本，编号被复用也不会误删同号新单；取消后可 `Reset to Draft`
  重新编辑；
  已推送副本再次确认前会先处理 `BillUnClose` / `UnAudit`（工作流拒绝时按现有策略提示）。
- 付款条件只作为 `FPayConditon` 发送；到期日与付款计划以单据上的到期日为准（与账套样本一致：
  一行 100%、到期日=表头到期日）。采购员/采购部门为可选项，账套样本为空。

### 10）采购收货、质检与入库（三步收货自动同步）

三步收货按金蝶的单据链自动推送，单据均由金蝶 `Push` 下推生成，保留源单关联与数量回写：

| Odoo 动作 | 自动推送 | 金蝶单据 | 转换规则 |
| :--- | :--- | :--- | :--- |
| 收货单（`in_type_id`）校验完成 | 是 | `PUR_ReceiveBill` 收料通知单（`SLD01_SYS`） | `PUR_PurchaseOrder-PUR_ReceiveBill` |
| IQC 检验提交 / 让步接收 | 是 | `QM_InspectBill` 检验单（`JYD001_SYS`） | `QM_PURReceive2Inspect` |
| 上架单（`store_type_id`）校验完成 | 是 | `STK_InStock` 采购入库单（`RKD01_SYS`） | `PUR_ReceiveBill-STK_InStock` |

- 前置条件：采购订单已推送金蝶（有金蝶内码/单号）、供应商与物料有金蝶编码、仓库/库位已映射金蝶仓库编码。
- 收料通知单：从采购订单分录下推，按收货单实际数量对齐并删除多余分录；表头货主按账套实测为
  `BD_Supplier` + 供应商编码，分录库存状态取账套「Inspection Stock Status」（默认 `KCZT02_SYS` 待检）。
- 多张金蝶采购订单映射：同一 Odoo 采购订单可关联多张金蝶采购订单；分录映射 `kingdee_entries` 可携带
  `kingdee_master_id` / `kingdee_number` 指向各自源采购订单。收货单按分录所属的源采购订单分别下推、对齐
  收料通知单，多张通知单记录在 `kingdee_receive_links`；来料检验与采购入库按物料自动选择或拆分对应通知单。
- 检验单：只推送 `stage='iqc'` 的来料检验；结果映射为 `pass → 1/A`、`fail → 2/F（判退）`、
  `concession → 2/B（让步接收）`；写回检验数量、合格/不合格数量、使用决策，并把检验项目状态/结果置为一致
  （项目本身由金蝶质检方案带出，Odoo 不重建 `QM_InspectItem`）。重置检验后待重新判定再更新。
- 采购入库单：从收料通知单分录下推，按上架单实际数量与批次对齐；同一收料分录多个批次时，首个批次更新原分录，
  其余批次追加新分录并写入源单字段。
- 自动推送开关：采购订单、收料通知单、检验单、入库单的映射行 `auto_push` 已启用；失败按退避策略重试。
- 取消/重开：这三张单据没有 `BillClose` 操作，`STK_InStock` 与 `QM_InspectBill` 也没有 `FCloseStatus`；
  取消走 `Cancel`/`UnCancel`，工作流拒绝时直接报错，不再尝试关闭。
- 一步仓（`reception_steps='one_step'`）没有独立的质检/上架单，收货单仍按原逻辑直接保存为 `STK_InStock`。

### 10.1）委外（Subcontracting）同步

委外 MO（`subcontractor_id` 非空）推为金蝶委外订单 `SUB_SUBREQORDER`（`WWDD01_SYS`）；委外采购单确认后从该委外订单下推生成标准委外订单 `PUR_PurchaseOrder`（`CGDD02_SYS`，规则 `PUR_SUBREQORDER-PurchaseOrder`）；委外发料单（`subcontracting_resupply_type_id`）校验完成后从 `SUB_PPBOM` 下推 `SUB_PickMtrl`（`WWLLD01_SYS`，规则 `SUB_PPBOM_Pick`）；委外收货/入库沿用采购收货下推规则，由金蝶按源单类型生成 `SLD03_SYS` 委外收料单与 `RKD03_SYS` 委外入库单。带 `sn_subcontractor_id` 的委外请购单只留在 Odoo 审批，不推 `PUR_Requisition`。
- 文档修改后按项目规范同步更新了 `docs/kingdee-接入SOP.md` 的已接单据表。

## 已知边界

- 已实现物料（`BD_MATERIAL`）与客户（`BD_Customer`）。其它单据（销售订单、采购订单、生产订单等）按 `docs/kingdee-接入SOP.md` 走一遍，再复用 `sn.wsd.kingdee.client` 的方法：`save` / `batch_save` / `bill_action` / `execute_bill_query` / `bill_query` / `iter_bill_query` / `view` / `get_sys_report_data` / `execute`，把 `FormId` 与字段换成目标单据即可；分页一律用 `iter_bill_query()`，因为金蝶的 `TopRowCount` 是绝对终止行号（须为 `StartRow + Limit`），写成页大小会让第二页之后的数据错乱
- **物料分组由同步控制台的 `Material Groups` 行维护**（`product.category`，读的是 `BD_MATERIAL` 的
  `FMaterialGroup`：账套里分组不是独立业务对象，`BD_MATERIALGROUP` 会报「业务对象不存在」）。分类名按
  `<分组编码>(<分组名>)`，分组编码存在 `kingdee_group_number`；新建一个分组会连带补建它的上级
  （`B.53.001` → `B.53` → `B`），已存在但挂错父级的分类会被放回编码隐含的父级。**运行前先切到该账套对应的公司**：
  分类挂在各公司的目录根下。物料导入遇到 Odoo 还没有的分组时，也按同样的规则建分类再挂产品，
  所以新增分组不会再落在根节点上
- **推送字段为最小集** （`FCreateOrgId` / `FUseOrgId` / `FNumber` / `FName` / 计量单位 7 项 / 可选 `FMaterialGroup`）。计量单位取 `Material Unit`（默认 `001`），可用物料的 `Kingdee Unit` 覆盖；**账套版**元数据里 `BD_MATERIAL` 另有 35 个「必录」字段（`FErpClsID` 物料属性、`FCategoryID` 物料类别、`FStandHourUnitId` 工时单位、`FInvPtyId` 辅助属性等；**平台版多标了 `FMaterialGroup`**，账套版并未标它必录），WebAPI 会给出默认值，如需按管控口径推送请在 `product.template._kingdee_prepare_save()` 中补齐。**账套里已存在的物料只发本记录自己的值**：空的分类 / 分组 / 物料属性 / 单位不再回落到设置里的默认值（那会改掉账套里真实物料的分类、分组与单位，账套对已审核物料的单位会直接拒绝），默认值只用于**新建**物料；推送前若物料还没有金蝶内码，会先用 `View` 读回内码再 Save，不再每次都当作新建而报“已存在相同编码”
- **规格型号（`material_specification` ↔ `BD_MATERIAL.FSpecification`）**：MES 修改或清空规格型号后，对账套中已有的物料（已同步状态或带金蝶内码）会在提交后自动 Save，不依赖 Materials 行的「自动推送」开关；清空时发送 `FSpecification: ""` 覆盖金蝶旧值（新建/未同步物料仍跳过空值）。物料进入待推送状态时会置 `kingdee_specification_pending` 并标记 `Modified in Odoo`；从金蝶刷新、批量导入与定时拉取不会用旧值覆盖尚未推送的本地规格型号
- **物料编码（`default_code` ↔ `BD_MATERIAL.FNumber`）**：内部参考是物料编码的来源；已对接物料修改编码后，按金蝶内码 `FMATERIALID` 将新 `FNumber` 写回原物料（不新建）。复制产品不会把自动续编的编码立即推送，等用户改好编码保存后再推送；修改编码会校验 Odoo 同公司与其他物料的重复及金蝶已存在同编码，金蝶侧状态为已提交/已审核时提示先反审核。升级不批量修正历史不一致编码
- 金蝶报表类接口（科目余额表、库存报表等）需要**先在金蝶中保存查询方案**，把方案 ID 放进请求参数
- 金蝶 SDK 内部使用 `verify=False` 并关闭了 `InsecureRequestWarning`，即不校验服务端证书
- SDK 实例按凭据缓存复用会话（含 Cookie），非线程安全，多线程下共用同一实例存在竞态；如需更高并发请自行在客户端层加锁
- 金蝶没有提供 Odoo 侧的回调入口：**所有同步都由 Odoo 发起**，出站是逐条 **Save** （表单按钮或列表动作），
  入站是 **Refresh from Kingdee** 单条回读与 **Kingdee → Import Materials** 批量拉取，不存在金蝶推送 Odoo 的通道
- **入站只写「出站读得到的字段」**：导入与 `Refresh from Kingdee` 只写 `Kingdee Number` / `Kingdee Name` /
  物料属性 / 物料类别 / 物料分组 / 计量单位（外加同步状态），也就是 `_kingdee_payload()` 取值的那几项——
  这样「从金蝶导入 → 再推回金蝶」逐字段不变。物料名称只在**新建**时写入，已有产品的改名不会被导入覆盖，
  金蝶侧的 `FName` 记在 `Kingdee Name`；`Kingdee Unit` 存的是金蝶单位编码（`BD_UNIT`），不会去改 Odoo 的计量单位
- 导入不写 `Kingdee Master ID`：账套字段索引里 `BD_MATERIAL` 没有可查询的主键字段（不猜字段名），
  对产品点一次 `Refresh from Kingdee` 即可补上
- 导入读取的字段清单集中在 `models/product_template.py` 的 `KINGDEE_MATERIAL_FIELDS`：
  `FNumber` / `FName` / `FDocumentStatus` / `FForbidStatus` / `FErpClsID` /
  `FCategoryID.FNumber` / `FMaterialGroup.FNumber` / `FBaseUnitId.FNumber`。若该账套拒绝其中某个点号字段，
  金蝶会以 `MsgCode 9` 报错，把该字段从常量里去掉即可（字段名一律以账套索引为准，不得凭习惯推测）
- 客户侧：账套元数据把 `FTTel`（联系人子实体 `FT_BD_CUSTCONTACT`）标为必录，但**实测不强制** ——
  不传联系人子实体照样能保存成功（全量 349 条现网客户的 `FTTel` 均为空）。因此本模块的客户
  payload 不含联系人子实体。验证脚本：`tools/try_save_customer.py`
- **BOM 与物料的存档与禁用是一对操作，不是一次 Save**：`active` 不在 `_kingdee_watched_fields()` 里，
  存档不会重发 Save，而是调用 `Forbid`（`ExcuteOperation`）。**存档自动禁用，取消存档时金蝶若为禁用则自动反禁用**
  （发之前先查 `FForbidStatus`，已是启用状态就跳过）。**手工按钮「Disable / Enable in Kingdee」同样会归档/取消归档
  Odoo 记录**：先调金蝶，成功后再改 `active`，金蝶拒绝时整个操作回滚，两边不会只改一边。
  禁用**不受控制台“自动推送”开关约束**（那个开关管的是账套读取的字段，存档不在其中）：只要金蝶连接可用，
  存档即同步禁用。重复存档、手工在账套里禁用过、ECO 多次升版都不会报“未禁用不能反禁用”；已被金蝶引用的 BOM
  被账套拒绝时，金蝶原文会写进“金蝶消息”并按退避策略重试，重试走的也是 `Forbid` 而不是 Save。
  控制台的出站同步**只推待同步单据**，不会顺带把历史存档的 BOM 批量禁用。
  **金蝶已禁用的 BOM 默认不导入**（与暂存单据一样跳过），避免把废弃版本重新激活。
  **账套总开关关闭时（`sync_enabled=False`，如南锦账套）完全不走同步**：Odoo 内归档/取消归档不会调用金蝶，
  按钮会提示账套同步已关闭
