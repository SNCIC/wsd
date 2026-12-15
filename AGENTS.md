# AGENTS.md — wsd（Odoo 19 MES）开发规范

## 仓库与环境

- **代码仓**：`wsd/`（`github.com/SNCIC/wsd`，主分支 `dev-zhao-v2`），挂载在 `D:\workspace\odoo\odoo-19.0`。**业务逻辑直接以源码为准。**
- **核心架构**：自研内核为 `mes_*` 七模块（核心 `mes_core`），外围 `sn_wsd_*` 均桥接在 `mes_core` 上。**严禁在任何无 `__manifest__.py` 的旧 `sn_wsd_*` 退役空壳目录中开发或排查。**
- **运行环境**：主仓库 `.venv`（Python 3.12）；Docker PostgreSQL（127.0.0.1:5432，库 `mes`，用户 `odoo19`）；常驻服务 8069（`odoo.local.conf`，日志 `odoo_detached_out.log` / `odoo_detached_err.log`）。

## 升级与测试（提速核心：升级与测试严格分离）

`mes_core` 被近 40 个模块依赖，**严禁在日常跑单测时携带 `-u mes_core`**。

```bash
cd D:/workspace/odoo/odoo-19.0

# 1. 日常调 Python 逻辑 / 跑单测（不带 -u，10~20 秒出结果）
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe odoo-bin -c odoo.local.conf -d mes \
  --test-enable --test-tags /mes_core:TestClass.test_method \
  --http-port=8199 --stop-after-init

# 2. 升级模块（仅改了字段/XML/security/data/manifest/.po 时，全部改完后统一跑 1 次）
.venv/Scripts/python.exe odoo-bin -c odoo.local.conf -d mes -u MOD --stop-after-init

# 3. 整模块全套测试（仅用户明确要求或内核大改动交付前跑，不带 -u）
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe odoo-bin -c odoo.local.conf -d mes \
  --test-enable --test-tags /MOD --http-port=8199 --stop-after-init
```

- **加字段 / 改视图 / 改文案**：改完后统一跑 1 次 `-u MOD` + 重启 8069 即可，**不跑测试**。
- **改 Python 业务逻辑**：直接跑不带 `-u` 的单用例命令验证；全套测试留到交付前。
- **必带参数**：跑测试必带 `MSYS_NO_PATHCONV=1`（防 Git Bash 路径转换导致跑 0 用例）和 `--http-port=8199`（防常驻 8069 抢 HttpCase 请求导致假红）。
- **升级后报字段未定义/缺失记录**：重启 detached 8069 服务（内存旧注册表问题）。
- **admin（uid=1）语言**：必须保持 `en_US`（测试断言英文文案）；看中文另开普通用户。

## 硬性开发规则

1. **源码全英文，翻译按需补**：Python `string`/`help`/`Selection`/`UserError`、XML `string`、菜单 name、JS 文本禁中文（注释/docstring/commit 允许中文）。**日常开发默认不修改 `.po`、不导出翻译、不跑 `--i18n-overwrite`**；仅用户明确要求“补翻译”时处理：视图/菜单用 `model_terms:` 前缀、Python `_()` 带 `#. odoo-python`、严禁整文件 Read 大 `.po` 或用 shell 重定向读写，统一用 `polib` 脚本保持 UTF-8 + CRLF，改完后统一执行 1 次 `-u MOD --i18n-overwrite`。
2. **多公司三件套**（自定义模型）：① `company_id` 含 default；② 唯一约束带 `company_id`；③ 跨公司关联字段 `check_company=True`。
3. **不做降级兼容**：不为老旧数据写兼容分支。
4. **Odoo 19 语法红线**：`<list>` 替代 `<tree>`；条件属性直接写 `invisible="state == 'draft'"`（禁 `attrs`/`states`）；DB 约束用 `models.Constraint`（禁 `_sql_constraints`）；关系操作用 `Command.link()/clear()/delete()`；Kanban 模板包在 `<t t-name="card">`；序列等基建 data 加 `noupdate="1"`。
5. **禁止 onchange 回填 readonly 字段**：前端保存会丢弃修改（`record.js _getChanges`）。派生落库一律 `compute + store`（NOT NULL 加 `required=True, precompute=True`）。
6. **交互与依赖边界**：原生视图做不了的直接上 OWL（事件用连字符 `t-on-click`，先例见 `mes_core/static/src/pda_workbench/`、`route_designer/`）；勿破坏 `sn_wsd_barcode` 路由；不新增 `web_gantt`/`web_enterprise` 等企业版依赖。
7. **OpenSpec（仅用户指定时执行）**：修改已归档功能需新开 openspec 变更写 MODIFIED 增量（禁直接改 `specs/`），场景覆盖用 `spec-test-coverage` skill。
8. **远程操作（仅用户指定时执行）**：服务器信息取 `%USERPROFILE%\.ssh`，动态 SQL/Python/密码严禁拼进 SSH 参数（本地生成 → Base64 → SSH stdin → 远程 `base64 -d` 执行）；生产 API 用 `wsd-json2` skill，旧 Oracle 查数用 `mes-db-query` skill。
9. **排障与 API**：报错先过 `wsd-debug` skill；Odoo 19 API 查 `odoo-19` skill。

## Git 纪律

- `wsd/`（`dev-zhao-v2`）：改动提交并推送。
- `AGENTS.md` 在 `.git/info/exclude` 本地排除，不入库。