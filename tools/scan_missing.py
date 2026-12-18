# -*- coding: utf-8 -*-
"""Scan mes_* modules for translatable strings missing from zh_CN.po."""
import io, re, glob, os, html, json, ast, sys
sys.stdout.reconfigure(encoding='utf-8')

def load_po_map(po):
    if not po or not os.path.exists(po):
        return set()
    lines = io.open(po, encoding='utf-8', newline='').read().splitlines()
    mapping = set(); i = 0; n = len(lines)
    while i < n:
        if lines[i].startswith('msgid '):
            block = [lines[i]]; j = i + 1
            while j < n and lines[j].startswith('"'):
                block.append(lines[j]); j += 1
            if j < n and lines[j].startswith('msgstr '):
                k = j + 1
                while k < n and lines[k].startswith('"'):
                    k += 1
                msgid = ''.join(re.findall(r'"((?:[^"\\]|\\.)*)"', ''.join(block)))
                mapping.add(msgid); i = k; continue
        i += 1
    return mapping

def is_chinese(s):
    return any('\u4e00' <= c <= '\u9fff' for c in s)

KEYS = ('string', 'help', 'label', 'placeholder', 'title', 'summary', 'name')

def py_strings(path):
    src = io.open(path, encoding='utf-8', errors='replace').read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in KEYS:
            v = node.value
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                out.append(v.value)
        # selection tuples: ('code', 'Label')
        if isinstance(node, (ast.List, ast.Tuple)):
            for item in getattr(node, 'elts', []):
                if isinstance(item, ast.Tuple) and len(item.elts) == 2:
                    lab = item.elts[1]
                    if isinstance(lab, ast.Constant) and isinstance(lab.value, str):
                        out.append(lab.value)
    return out

def xml_strings(path):
    txt = io.open(path, encoding='utf-8', errors='replace').read()
    out = []
    for attr in ('string', 'help', 'placeholder', 'title', 'alt-title', 'confirm'):
        for s in re.findall(attr + r'="([^"]*)"', txt):
            out.append(html.unescape(s))
    return out

result = {}
for m in sorted(glob.glob('mes_*')):
    pos = glob.glob(m + '/i18n/*.po')
    po = pos[0] if pos else None
    pmap = load_po_map(po)
    missing = {}
    files = []
    for sub in ('views', 'models', 'wizard', 'data', 'report'):
        for ext in ('.py', '.xml'):
            files += glob.glob(m + '/' + sub + '/*' + ext)
    for f in files:
        try:
            strs = py_strings(f) if f.endswith('.py') else xml_strings(f)
        except Exception:
            continue
        for s in strs:
            if s.strip() and len(s.strip()) > 1 and not is_chinese(s) and s not in pmap:
                missing.setdefault(s, f)
    if missing:
        result[m] = (po, sorted(missing))

for m, (po, miss) in result.items():
    print(m, '=>', len(miss), po)

with io.open('tools/missing.json', 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=1)
