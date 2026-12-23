# -*- coding: utf-8 -*-
"""Fill missing translations into mes_* zh_CN.po files.

mes_wage (the only module this script rewrites nowadays):
regenerate wsd/mes_wage/i18n/zh_CN.po from an Odoo 19 export skeleton so the
terms carry real references Odoo 19 actually imports:

- python ``_()`` strings    -> ``#. odoo-python`` + ``#: code:addons/...``
- field labels / helps      -> ``#: model:ir.model.fields,...``
- view strings              -> ``#: model_terms:ir.ui.view,arch_db:...``

Flow: export the skeleton with ``odoo-bin i18n export`` (DB read-only), fill
``msgstr`` from the T dict below (entries the dict does not cover keep the
exported value / stay empty), append ``#. odoo-python`` blocks for any dict
key that is a ``_('...')`` literal in wsd/mes_wage/models/*.py yet missing
from the skeleton, then write the file back with CRLF endings (git autocrlf
checkout format — mixing LF appends with a CRLF file breaks textual dedup).

The T dicts of the retired modules are kept as data only; their po files are
no longer touched. Usage stays ``python tools/fill_translations.py`` (run
from anywhere; DB defaults to ``mes``, override with WSD_I18N_DB).
"""
import io
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[2]  # odoo-19.0 checkout root
DB = os.environ.get('WSD_I18N_DB', 'mes')
MODULE = 'mes_wage'
LANG = 'zh_CN'

SKIP = {
    'cancel', 'in_progress', 'lower_limit', 'measured_val', 'return_node_id',
    'upper_limit', 'fail', 'done', 'line', 'progress', 'scrapped',
    'https://dms.example.com/esop/...',
}

T = {
'mes_barcode_label': {
 "180 degrees": "180 度",
 "270 degrees clockwise": "顺时针 270 度",
 "90 degrees clockwise": "顺时针 90 度",
 "Label quantity explicitly requested on the PDA workshop print screens (finished goods receipt / raw material reprint).": "在 PDA 车间打印界面（成品入库 / 原材料补打）明确请求的标签数量。",
 "None (as designed)": "无（按设计）",
 "Number of times a PDA label has been printed for this stock move line.": "该库存移动行已通过 PDA 打印标签的次数。",
 "Operation types (BoM / MO picking types) used to scope PDA label printing for this user. Leave empty to allow viewing all workshops.": "用于限定该用户 PDA 标签打印范围的操作类型（BoM / MO 拣货类型）。留空表示允许查看所有车间。",
 "Optional separator placed between segments, e.g. \"-\".": "分段之间的可选分隔符，例如 \"-\"。",
 "Print Rotation": "打印旋转",
 "Rotate the whole label when translating CPCL to PrintServer JSON. Design the label in its natural orientation (e.g. landscape 80x60), then print rotated onto portrait-fed media (60mm head x 80mm length).": "将 CPCL 转换为 PrintServer JSON 时旋转整个标签。按自然方向（如横向 80x60）设计标签，再旋转后打印到纵向进纸的介质上（60mm 打印头 x 80mm 长度）。",
 "Use {{ variable }} placeholders such as {{ barcode }}, {{ sn }}, {{ external_sn }}, {{ product_code }}, {{ product_name }}, {{ mo_name }}, {{ material_specification }}, {{ package_code }}, {{ lot_name }}, {{ qty }}, {{ partner_name }}, {{ print_date }}.": "使用 {{ variable }} 占位符，例如 {{ barcode }}、{{ sn }}、{{ external_sn }}、{{ product_code }}、{{ product_name }}、{{ mo_name }}、{{ material_specification }}、{{ package_code }}、{{ lot_name }}、{{ qty }}、{{ partner_name }}、{{ print_date }}。",
},
'mes_core': {
 "Apply": "应用",
 "ERP lot this unit was received under when its order was manually posted to ERP (the SMT batch a DIP order consumes when claiming this unit).": "该单品的制造订单手动过账到 ERP 时收货所在的 ERP 批次（DIP 工单领用该单品时消耗的 SMT 批次）。",
 "Expired": "已过期",
 "How the component demand is being supplied:\n- Pending: draft/cancelled move, or no split context (one-step);\n- Shortage (Replenish): uncovered demand, a replacement picking is needed;\n- Mixed Supply: part lineside stock, part warehouse picking;\n- Warehouse Only / Lineside Only: single-source supply.": "组件需求的供应方式：\n- 待处理：草稿/已取消的移动，或无拆分上下文（单步）；\n- 缺料（补料）：未覆盖的需求，需要重新补货拣货；\n- 混合供应：部分线边库存、部分仓库拣货；\n- 仅仓库 / 仅线边：单一来源供应。",
 "How the crew / operator lines share the reported hours and piece quantities (defaulted from the production team).": "报工工时与计件数量在班组/操作员行之间的分配方式（默认取自生产班组）。",
 "How this order accepts serial numbers at its first station.\n\"Pre-Assigned SNs\" (set automatically when MES units are generated or SNs reserved for the order, e.g. laser printing) strictly rejects any scan whose SN is not already one of the order's units.\n\"Dynamic Claim / Auto Bind\" lets an unknown SN register itself on the order and lets a done unit from a previous (SMT) order be claimed under the same SN (one code through both orders).": "该工单在首站如何接收序列号。\n\"预分配 SN\"（生成 MES 单品或为工单预留 SN 时自动设置，如激光打印）会严格拒绝任何不属于该工单单品的 SN 扫描。\n\"动态认领 / 自动绑定\"允许未知 SN 自行注册到工单，并允许以同一 SN 认领前一（SMT）工单的完工单品（一码贯通两张工单）。",
 "Operator": "操作员",
 "Piece-rate unit price defaulted from the rate version of the process node in force on the report date.": "默认取报工日期当天生效的工序节点费率版本中的计件单价。",
 "Why does the price change?": "为什么价格会变化？",
},
'mes_eam': {
 "Availability (%)": "可用率 (%)",
 "Downtime (min)": "停机时长 (分钟)",
 "Downtime Logs": "停机记录",
 "Downtime Reason": "停机原因",
 "Duration (min)": "时长 (分钟)",
 "End Time": "结束时间",
 "Equipment Breakdown": "设备故障",
 "Line Changeover / Setup": "换线 / 设置",
 "Manufacturing Order": "制造订单",
 "Material Shortage": "物料短缺",
 "Other": "其他",
 "Quality Hold / Andon Stop": "质量暂停 / 安灯停线",
 "Start Time": "开始时间",
 "Work Report": "报工单",
},
'mes_erp_partial_sync': {
 "Receive Pallet to ERP": "收货托盘到 ERP",
},
'mes_esop': {
 "Activate": "激活",
 "Active": "生效",
 "Active ESOP Count": "生效 ESOP 数量",
 "Additional Attachments": "附加附件",
 "Company": "公司",
 "Critical Step": "关键步骤",
 "Critical quality control steps are highlighted on the board.": "关键质量控制步骤在看板上高亮显示。",
 "Describe what changed in this revision...": "描述本次修订的变更内容...",
 "Detailed operating points shown next to the illustration on the station display...": "在工位显示屏上图示旁展示的详细操作要点...",
 "Displayed as a prominent red banner on shopfloor terminals for mistake-proofing.": "在车间终端上以醒目的红色横幅显示，用于防错。",
 "Document / PDF": "文档 / PDF",
 "Document / PDF / Image": "文档 / PDF / 图片",
 "Document Type": "文档类型",
 "Draft": "草稿",
 "ESOP": "ESOP",
 "ESOP Code": "ESOP 编码",
 "ESOP Status": "ESOP 状态",
 "ESOP Step": "ESOP 步骤",
 "ESOP Steps": "ESOP 步骤",
 "ESOP Title": "ESOP 标题",
 "ESOPs": "ESOP",
 "Effective Date": "生效日期",
 "Execution order inside the ESOP. Drag the handle in the steps list to reorder.": "ESOP 内的执行顺序。在步骤列表中拖动手柄可重新排序。",
 "External Controlled URL": "外部受控 URL",
 "External Document URL": "外部文档 URL",
 "File Name": "文件名",
 "High-resolution step illustration shown on shopfloor terminals.": "在车间终端上显示的高清步骤图示。",
 "Illustration": "图示",
 "Is PDF Document": "是 PDF 文档",
 "Key Process Parameters": "关键工艺参数",
 "Main SOP File": "主 SOP 文件",
 "Material Specification": "物料规格",
 "New Version": "新版本",
 "Obsolete": "已作废",
 "Operation Instruction": "作业指导",
 "Operation Template": "工序模板",
 "Optional specific variant. When set, takes priority over template-level ESOP; leave empty to apply to all variants.": "可选的具体变体。设置后优先于模板级 ESOP；留空则应用于所有变体。",
 "Original SOP File (Optional)": "原始 SOP 文件（可选）",
 "Preview Board": "预览看板",
 "Product": "产品",
 "Product ESOP": "产品 ESOP",
 "Product ESOPs": "产品 ESOP",
 "Product Template": "产品模板",
 "Product Variant": "产品变体",
 "Quality Caution (Poka-yoke)": "质量警示（防错）",
 "Red banner shown on the station display, e.g. polarity reversal will burn the meter IC!": "在工位显示屏上显示的红色横幅，例如：极性接反会烧毁仪表 IC！",
 "Rich Text Instructions": "富文本作业指导",
 "SOP Content": "SOP 内容",
 "Search Product ESOPs": "搜索产品 ESOP",
 "Sequence": "序号",
 "Source ESOP": "源 ESOP",
 "Standard Time (Seconds)": "标准工时（秒）",
 "Status": "状态",
 "Step Title": "步骤标题",
 "Step title...": "步骤标题...",
 "Steps": "步骤",
 "Structured Steps": "结构化步骤",
 "Version": "版本",
 "Version Change Notes": "版本变更说明",
 "Work Instructions & Key Parameters": "作业指导与关键参数",
 "Work Instructions & Parameters": "作业指导与参数",
 "e.g. Load PCB panel onto SMT conveyor": "例如：将 PCB 板放入 SMT 传送带",
},
'mes_qms': {
 "Units": "件",
},
'mes_smt': {
 "Controls feeder barcode validation during SMT reel loading:\n- No Check: feeder barcode is optional and stored for traceability only.\n- Basic: feeder barcode is required and cannot be active on two slots simultaneously.\n- Strict: feeder must exist in MES Feeder Master, be available, within maintenance due date, and match the slot feeder type.": "控制 SMT 上料时的飞达条码校验：\n- 不校验：飞达条码为可选项，仅存储用于追溯。\n- 基本校验：飞达条码必填，且不能同时在两个槽位上启用。\n- 严格校验：飞达必须存在于 MES 飞达主数据中、可用、在保养到期日内，且与槽位飞达类型匹配。",
},
'mes_team': {
 "Active Members": "生效成员",
 "Assigned Work Centers": "指定工作中心",
 "Company": "公司",
 "Current On-Duty Team": "当前值班班组",
 "Day Shift": "白班",
 "Default Allocation Mode": "默认分配模式",
 "Default Shift": "默认班次",
 "Employee": "员工",
 "Equal Split": "均分",
 "Equal Split by Headcount": "按人头均分",
 "Fixed Weight": "固定权重",
 "If reported by a crew/team, select the team to auto-allocate hours and piece quantities.": "如按班组/团队报工，请选择班组以自动分配工时与计件数量。",
 "Line QC": "产线质检",
 "Load Team & Allocate": "载入班组并分配",
 "Lock this member weight: editing a weight locks it, clearing it unlocks it so the member shares the remaining percentage again.": "锁定该成员权重：编辑权重即锁定，清空即解锁，该成员将重新参与剩余百分比的分摊。",
 "Mid Shift": "中班",
 "Night Shift": "夜班",
 "On Duty": "值班中",
 "Operator": "操作员",
 "Production Team": "生产班组",
 "Production Teams": "生产班组",
 "Production team currently operating this line or station (tagged on pass logs and reports).": "当前在该产线或工位作业的生产班组（记录在过站日志与报工单上）。",
 "Proportional by Member Weight": "按成员权重比例",
 "Proportional by Worked Hours": "按工作时长比例",
 "Role": "角色",
 "Set On Duty": "设为值班",
 "Set On Duty on Assigned Lines": "在指定产线设为值班",
 "Share of the team piece-rate in percent (0 < weight <= 100). Members with a fixed weight keep their exact value; the others automatically share the remaining percentage evenly.": "团队计件分成百分比 (0 < 权重 <= 100)。固定权重的成员保持其确切值，其余成员自动均分剩余百分比。",
 "Sum of the weights of the active members. The team is the template for work report lines, so a valid team always totals 100.00%.": "生效成员权重之和。班组是报工行的模板，因此有效班组的权重合计始终为 100.00%。",
 "Team": "班组",
 "Team Code": "班组编码",
 "Team Leader": "班组长",
 "Team Members": "班组成员",
 "Team Name": "班组名称",
 "Technician": "技术员",
 "Total Weight (%)": "权重合计 (%)",
 "Weight (%)": "权重 (%)",
},
'mes_wage': {
 "%(employee)s (%(old_amount)s → %(new_amount)s): %(changes)s": "%(employee)s（%(old_amount)s → %(new_amount)s）：%(changes)s",
 "Add To": "增发对象",
 "Add Wage": "增发",
 "Adjustment %s has no lines: add at least one employee amount.": "调整单 %s 没有明细行：请至少添加一条员工金额。",
 "Adjustment Date": "调整日期",
 "Adjustment Lines": "调整明细行",
 "Adjustment Type": "调整类型",
 "After applying, redistribute the worked hours across the lines with the report allocation mode (overrides the hours typed in this wizard).": "应用后，按报工分配模式在各行之间重新分配工时（覆盖在此向导中输入的工时）。",
 "Amount": "金额",
 "Amount per Person": "每人金额",
 "Amount wrongly allocated to the overpaid employee.": "误分配给多发工资员工的金额。",
 "Apply Correction": "应用调整",
 "Cancel": "取消",
 "Cancelled": "已取消",
 "Claw Back & Redistribute": "追回并重新分配",
 "Company": "公司",
 "Confirm": "确认",
 "Confirmed": "已确认",
 "Date": "日期",
 "Day Shift": "白班",
 "Draft": "草稿",
 "Employee": "员工",
 "Employee Badge": "员工工号",
 "Excess Amount": "超发金额",
 "Excess claw-back": "超发追回",
 "Extra amount paid to each selected person.": "发放给每位所选人员的增发金额。",
 "Extra pay": "增发",
 "Fill every line with the current piece unit price of the report's process node (for cases where the node price was maintained wrong after reporting).": "以报工工序节点当前的计件单价填充所有行（适用于报工后节点价格维护错误的情况）。",
 "Generate Lines": "生成明细行",
 "Increase": "增发",
 "Increase adjustment %s must have a positive total (current total: %s).": "增发调整 %s 的合计必须为正（当前合计：%s）。",
 "Increase adjustments cannot contain negative amounts: line %s for %s is %s.": "增发调整不能包含负数金额：行 %s（%s）的金额为 %s。",
 "Last Month": "上月",
 "MO Reference": "工单参考",
 "Manufacturing Order": "制造订单",
 "Mid Shift": "中班",
 "Month": "月份",
 "Must fall within the current month: wages from closed months can no longer be adjusted.": "必须在本月内：已结账月份的工资不能再调整。",
 "New": "新建",
 "New Amount": "新金额",
 "New Unit Price": "新单价",
 "New Weight (%)": "新权重",
 "New Work Hours": "新工时",
 "Night Shift": "夜班",
 "Nothing to correct: no wage field was changed.": "无可更正：未修改任何工资字段。",
 "Normal": "正常",
 "Not Synced to ERP": "未同步到 ERP",
 "Note": "备注",
 "Old Amount": "原金额",
 "Old Unit Price": "原单价",
 "Old Weight": "原权重",
 "Old Work Hours": "原工时",
 "Only MES managers can correct reported wages.": "仅 MES 管理员可以更正已报工资。",
 "Only draft adjustments can be quick-filled.": "只有草稿状态的调整单才能快捷填充。",
 "Operator Lines": "操作员明细行",
 "Overpaid Employee": "超发员工",
 "People receiving the extra pay.": "接收增发工资的人员。",
 "People sharing the clawed-back amount equally.": "均分追回金额的人员。",
 "Person whose excess wage is clawed back.": "被追回超发工资的人员。",
 "Pick at least one employee to receive the extra pay.": "请至少选择一名接收增发工资的员工。",
 "Pick at least one employee to redistribute the excess to.": "请至少选择一名员工来接收再分配的超发金额。",
 "Piece Amount": "计件金额",
 "Piece Qty": "计件数量",
 "Piece Rate Factor": "计件系数",
 "Process Node": "工序节点",
 "Product": "产品",
 "Production Team": "生产班组",
 "Quick Fill": "快捷填充",
 "Re-run Allocation": "重新分配",
 "Reason": "原因",
 "Redistribute": "拆分再分配",
 "Redistribute To": "再分配给",
 "Redistributed share": "再分配份额",
 "Reference": "参考",
 "Refresh Unit Price from Node": "从节点刷新单价",
 "Report %s is still a draft: edit the operator lines directly instead of using the wage correction wizard.": "报工单 %s 仍是草稿：请直接编辑操作员明细行，不要使用工资更正向导。",
 "Report %s is still a draft: edit the operator lines directly.": "报工单 %s 仍是草稿：请直接编辑操作员明细行。",
 "Report Line": "报工明细行",
 "Report Reference": "报工参考",
 "Report State": "报工状态",
 "Reported Amount": "报工金额",
 "Reported Hours": "报工工时",
 "Reported Price": "报工单价",
 "Reported Weight (%)": "报工权重",
 "Reset to Draft": "重置为草稿",
 "Rework": "返工",
 "Set a positive amount per person first.": "请先设置正的每人金额。",
 "Set the overpaid employee and a positive excess amount first.": "请先设置超发员工和为正的超发金额。",
 "Signed amount: negative for the clawed-back person, positive for the people receiving the redistribution.": "带符号金额：被追回人员为负，接收再分配的人员为正。",
 "Status": "状态",
 "Sum of the line amounts; must be zero for a redistribution, and positive with no negative line for an increase.": "明细行金额合计；拆分再分配单必须为零；增发单不能有负数行且合计必须为正。",
 "Synced to ERP": "已同步到 ERP",
 "Team": "班组",
 "The line amounts of adjustment %s must add up to zero (current total: %s): what is taken from one person must be given to the others.": "调整单 %s 的明细金额合计必须为零（当前合计：%s）：从一人处扣回的金额必须分给其他人。",
 "The operator weights must add up to 100%% (current total: %s).": "操作员权重合计必须为 100%%（当前合计：%s）。",
 "This Month": "本月",
 "This Year": "本年",
 "Total": "合计",
 "Unit Price": "单价",
 "Wage Adjustment": "工资调整",
 "Wage Adjustments": "工资调整",
 "Wage adjustments only apply to the current month: the adjustment date %s is outside %s / %s.": "工资调整仅适用于当月：调整日期 %s 不在 %s / %s 范围内。",
 "Wage Correction": "工资更正",
 "Wage correction by %(user)s on report %(report)s:": "%(user)s 对报工单 %(report)s 的工资更正：",
 "Wage Detail": "工资明细",
 "Wage Pivot": "工资透视",
 "Weight (%)": "权重 (%)",
 "Wizard": "向导",
 "Work Center": "工作中心",
 "Work Hours": "工时",
 "Work Report": "报工单",
 "Year": "年份",
},
}

# matches _('...') / _("...") single-string literals (first argument)
PY_STRING_RE = re.compile(r"""_\(\s*(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""")


def _unquote(literal):
    body = literal.strip()[1:-1]
    out, i = [], 0
    while i < len(body):
        ch = body[i]
        if ch == '\\' and i + 1 < len(body):
            nxt = body[i + 1]
            out.append({'n': '\n', 't': '\t', 'r': '\r'}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def export_skeleton(tmp_path):
    """Run ``odoo-bin i18n export`` (read-only DB) into tmp_path."""
    cmd = [
        sys.executable, str(ROOT / 'odoo-bin'), 'i18n', 'export',
        '-c', str(ROOT / 'odoo.local.conf'), '-d', DB,
        '-l', LANG, '-o', str(tmp_path), MODULE,
    ]
    env = dict(os.environ, MSYS_NO_PATHCONV='1')
    print('running:', ' '.join(cmd))
    subprocess.run(cmd, check=True, env=env, cwd=str(ROOT))


def scan_python_strings():
    """Return {source string: 'addons/<module>/<relpath>'} for _() literals
    in the module's models/*.py (fallback when the skeleton lacks a term)."""
    found = {}
    models_dir = ROOT / 'wsd' / MODULE / 'models'
    for py in sorted(models_dir.glob('*.py')):
        text = py.read_text(encoding='utf-8')
        rel = f'addons/{MODULE}/models/{py.name}'
        for match in PY_STRING_RE.finditer(text):
            src = _unquote(match.group(0)[match.group(0).find('(') + 1:])
            if any(c.isalpha() for c in src):
                found.setdefault(src, rel)
    return found


def rebuild_mes_wage_po():
    trans = T[MODULE]
    with tempfile.TemporaryDirectory() as tmpdir:
        skeleton_path = Path(tmpdir) / f'{MODULE}_{LANG}.po'
        export_skeleton(skeleton_path)
        po = polib.pofile(str(skeleton_path))

    in_skeleton = {entry.msgid for entry in po}
    filled = kept = 0
    for entry in po:
        zh = trans.get(entry.msgid)
        if zh is not None and entry.msgid not in SKIP:
            entry.msgstr = zh
            filled += 1
        else:
            kept += 1

    # fallback: dict keys that are _() literals in models/*.py but are not
    # in the export skeleton get appended as odoo-python code entries
    appended = 0
    for src, relpath in sorted(scan_python_strings().items()):
        if src in in_skeleton or src not in trans or src in SKIP:
            continue
        po.append(polib.POEntry(
            msgid=src,
            msgstr=trans[src],
            comment=f'module: {MODULE}\nodoo-python',
            occurrences=[(f'code:{relpath}', '0')],
        ))
        appended += 1

    # write back with the git-autocrlf checkout format (uniform CRLF)
    target = ROOT / 'wsd' / MODULE / 'i18n' / f'{LANG}.po'
    text = str(po)
    if not text.endswith('\n'):
        text += '\n'
    text = text.replace('\r\n', '\n').replace('\n', '\r\n')
    with io.open(target, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    print(f'{MODULE}: skeleton {len(po)} entries, filled from T: {filled}, '
          f'kept export value: {kept}, appended code blocks: {appended}')
    print(f'written: {target}')


if __name__ == '__main__':
    rebuild_mes_wage_po()
