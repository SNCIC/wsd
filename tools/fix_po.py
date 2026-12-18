# -*- coding: utf-8 -*-
"""Fix appended PO blocks: ensure blank-line separation, remove duplicate msgids (keep first)."""
import io, glob, os, re

def parse(path):
    lines = io.open(path, encoding='utf-8', newline='').read().splitlines(keepends=True)
    return lines

def fix(path):
    lines = parse(path)
    # 1) ensure the appended block starts after a blank line
    # find entries: collect (start,end,msgid_line_numbers)
    entries = []
    i = 0; n = len(lines)
    while i < n:
        if lines[i].startswith('msgid '):
            start = i
            block = [lines[i]]; j = i + 1
            while j < n and lines[j].startswith('"'):
                block.append(lines[j]); j += 1
            if j < n and lines[j].startswith('msgstr '):
                k = j + 1
                while k < n and lines[k].startswith('"'):
                    k += 1
                entries.append((start, k, ''.join(block)))
                i = k
                continue
        i += 1
    # dedupe by msgid: keep first, drop later
    seen = set()
    drop_ranges = []
    for (s, e, mid) in entries:
        if mid in seen:
            drop_ranges.append((s, e))
        else:
            seen.add(mid)
    # remove from end to start
    for s, e in sorted(drop_ranges, reverse=True):
        # also swallow a preceding blank line
        ps = s
        if ps > 0 and lines[ps-1].strip() == '':
            ps -= 1
        # swallow a following blank line
        pe = e
        if pe < len(lines) and lines[pe].strip() == '':
            pe += 1
        del lines[ps:pe]
        print(path, 'removed duplicate entry at lines', s+1, '-', e)
    # ensure no two consecutive entries without blank separation, and file ends with newline
    out = []
    for idx, l in enumerate(lines):
        out.append(l)
    text = ''.join(out)
    if not text.endswith('\n'):
        text += '\n'
    # insert blank line between an entry ending (msgstr or continuation) and a following msgid line if missing
    fixed = []
    for idx, l in enumerate(lines):
        prev = lines[idx-1] if idx > 0 else ''
        if l.startswith('msgid ') and idx > 0 and prev.strip() != '' and not prev.startswith('#'):
            fixed.append('\n')
        fixed.append(l)
    if fixed and not fixed[-1].endswith('\n'):
        fixed[-1] = fixed[-1].rstrip('\r') + '\r\n' if fixed[-1].rstrip('\n').endswith('\r') else fixed[-1].rstrip('\n') + '\n'
    with io.open(path, 'w', encoding='utf-8', newline='') as f:
        f.writelines(fixed)

for m in ['mes_barcode_label','mes_core','mes_eam','mes_erp_partial_sync','mes_esop','mes_qms','mes_smt','mes_team','mes_wage']:
    po = os.path.join(m, 'i18n', 'zh_CN.po')
    fix(po)
print('done')
