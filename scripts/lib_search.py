#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lib_search.py -- 轻量组件库：列出 / 搜索 / 接口卡 / 与项目块对比 / 重建索引。

组件库位置：assets/blocks/（*.scl）与同目录 library.json。
library.json 每个条目包含：id / name / version / kind / file / blocks / pins /
deps / sha256 / bytes / lines / description。SHA256 用于发现库文件被改动。

**模板是唯一源**：assets/blocks/ 下的 FB_PID / FB_Seq / FB_Drive / HMI_Map 是
assets/template_*.scl 的逐字节同步副本（scaffold.py 与三个单测读的是模板）。
改模板后必须 `sync`；只改副本会让组件库与脚手架/单测跑的不是同一份代码。

用法：
  python lib_search.py list
  python lib_search.py search pid
  python lib_search.py card fb-pid
  python lib_search.py compare --project <SCL源目录> [--json]
  python lib_search.py rebuild
  python lib_search.py check        # 哈希 + 模板同步校验，有问题退出码 1
  python lib_search.py sync         # 模板 -> blocks/ 同步并重建索引
退出码：0 = 完成；1 = check 发现问题；2 = 输入/库错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import analyze_refs  # noqa: E402
import diff_blocks  # noqa: E402

ASSETS_DIR = HERE.parent / 'assets' / 'blocks'
LIB_JSON = ASSETS_DIR / 'library.json'
TEMPLATE_DIR = HERE.parent / 'assets'

# assets/blocks/ 下的库文件不是独立源，而是 assets/ 下模板的同步副本：
# scaffold.py 用 template_*.scl 生成控制块，tests/{pid_closed_loop,seq_unit_test,drive_unit_test}.py
# 也直接转译 template_*.scl。改模板后必须同步到这里，否则组件库与脚手架/单测跑的不是同一份代码。
TEMPLATE_SOURCES = {
    'FB_PID.scl': 'template_pid.scl',
    'FB_Seq.scl': 'template_seq.scl',
    'FB_Drive.scl': 'template_drive.scl',
    'HMI_Map.scl': 'template_hmi_map.scl',
}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _desc_from_header(text: str) -> str:
    desc = []
    for line in text.split('\n')[:80]:
        s = line.strip()
        if not s:
            if desc:
                break
            continue
        if s.startswith('//'):
            body = s.lstrip('/').strip()
            if not body or set(body) <= set('=-'):
                continue
            if re.search(r'^(Title|Comment/Function|Author|Version|v\d)', body, re.I):
                continue
            desc.append(body)
            if len(desc) >= 2:
                break
        elif re.match(r'^(FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK|TYPE)\b', s):
            continue
        elif desc:
            break
    return ' '.join(desc)[:200]


def _entry_for_file(p: Path) -> dict:
    proj = analyze_refs.Project(p)
    block_names = [b['name'] for b in sorted(proj.blocks.values(), key=lambda x: x['line'])]
    db_names = [d['name'] for d in proj.dbs.values()]
    udt_names = [u['name'] for u in proj.udts.values()]
    all_blocks = block_names + db_names + udt_names
    primary = None
    for b in sorted(proj.blocks.values(), key=lambda x: x['line']):
        if b['name'].upper().startswith(('FB_', 'FC_', 'OB_')):
            primary = b
            break
    pins = {'inputs': [], 'outputs': [], 'inouts': [], 'statics': []}
    if primary:
        for v in primary['vars']:
            sec = v.get('section', '').upper()
            item = {'name': v['name'], 'type': v.get('type', ''), 'init': v.get('init', '')}
            if 'INPUT' in sec or sec.startswith('VAR'):
                key = 'inputs' if 'INPUT' in sec else (
                    'outputs' if 'OUTPUT' in sec else (
                        'inouts' if 'IN_OUT' in sec else 'statics'))
            else:
                key = 'statics'
            pins[key].append(item)
        kind = primary['kind']
    elif block_names:
        kind = 'UNKNOWN'
    elif db_names:
        kind = 'DATA_BLOCK'
    elif udt_names:
        kind = 'TYPE'
    else:
        kind = 'UNKNOWN'
    file_blocks_lower = {n.lower() for n in block_names}
    deps = []
    for c in proj.calls:
        if c['callee'].lower() not in file_blocks_lower and c['callee'] not in deps:
            deps.append(c['callee'])
    version = '0.1'
    for m in re.finditer(r'VERSION\s*:\s*([0-9A-Za-z_.]+)', proj.raw_files.get(p.name, '')):
        version = m.group(1)
        break
    text = p.read_text(encoding='utf-8-sig', errors='replace')
    stem = p.stem.lower().replace('_', '-')
    return {
        'id': stem,
        'name': primary['name'] if primary else (all_blocks[0] if all_blocks else p.stem),
        'version': version,
        'kind': kind,
        'file': p.name,
        'blocks': all_blocks,
        'pins': pins,
        'deps': deps,
        'sha256': _sha256(p),
        'bytes': p.stat().st_size,
        'lines': len(text.splitlines()),
        'description': _desc_from_header(text),
    }


def rebuild() -> dict:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    entries = []
    for p in sorted(ASSETS_DIR.glob('*.scl')):
        entries.append(_entry_for_file(p))
    payload = {'schemaVersion': 1, 'libraryDir': 'assets/blocks', 'entries': entries}
    LIB_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
                        encoding='utf-8')
    return payload


def load_library(rebuild_if_missing: bool = True) -> dict:
    if not LIB_JSON.exists():
        if rebuild_if_missing:
            return rebuild()
        raise FileNotFoundError(f'缺少组件库索引：{LIB_JSON}')
    return json.loads(LIB_JSON.read_text(encoding='utf-8'))


def find_entry(lib: dict, ident: str) -> dict | None:
    key = ident.strip().lower()
    for e in lib.get('entries', []):
        if e['id'].lower() == key or e['name'].lower() == key or e['file'].lower() == key:
            return e
    return None


def verify_hashes(lib: dict) -> list[str]:
    problems = []
    for e in lib.get('entries', []):
        p = ASSETS_DIR / e['file']
        if not p.exists():
            problems.append(f'{e["id"]}: 文件不存在 {e["file"]}')
        elif _sha256(p) != e.get('sha256'):
            problems.append(f'{e["id"]}: SHA256 与 library.json 不一致（库文件被改动，需 rebuild）')
    return problems


def verify_template_sync() -> list[str]:
    """检查 blocks/ 副本与 assets/ 模板是否逐字节一致（模板是唯一源）。"""
    problems = []
    for block_name, tpl_name in sorted(TEMPLATE_SOURCES.items()):
        tpl = TEMPLATE_DIR / tpl_name
        blk = ASSETS_DIR / block_name
        if not tpl.exists():
            problems.append(f'{block_name}: 模板缺失 {tpl}')
            continue
        if not blk.exists():
            problems.append(f'{block_name}: 副本缺失（应从 {tpl_name} 同步）')
            continue
        if _sha256(tpl) != _sha256(blk):
            problems.append(f'{block_name}: 与模板 {tpl_name} 内容不一致（改过模板或改过副本，需 sync）')
    return problems


def sync_from_templates() -> list[str]:
    """把模板逐字节复制到 blocks/（只动映射表里的四个文件），返回实际复制的文件名。"""
    copied = []
    for block_name, tpl_name in sorted(TEMPLATE_SOURCES.items()):
        tpl = TEMPLATE_DIR / tpl_name
        blk = ASSETS_DIR / block_name
        if not tpl.exists():
            continue
        if blk.exists() and _sha256(tpl) == _sha256(blk):
            continue
        blk.write_bytes(tpl.read_bytes())
        copied.append(f'{tpl_name} -> {block_name}')
    return copied


def print_card(e: dict) -> None:
    print(f'组件 {e["id"]}  |  {e["name"]}  |  {e["kind"]}  v{e["version"]}')
    print(f'文件 {e["file"]}  ({e["lines"]} 行, {e["bytes"]} 字节)  sha256={e["sha256"][:16]}…')
    if e.get('description'):
        print(f'说明：{e["description"]}')
    print(f'包含块：{", ".join(e.get("blocks", [])) or "（无）"}')
    print(f'依赖：{", ".join(e.get("deps", [])) or "（无外部块依赖）"}')
    pins = e.get('pins') or {}
    for key, label in (('inputs', '输入'), ('outputs', '输出'), ('inouts', '输入输出'),
                       ('statics', '静态/内部')):
        items = pins.get(key) or []
        print(f'\n[{label}] {len(items)} 个')
        for it in items:
            init = f' := {it["init"]}' if it.get('init') else ''
            print(f'  - {it["name"]} : {it["type"]}{init}')


def cmd_compare(a) -> int:
    lib = load_library()
    proj_root = Path(a.project).expanduser().resolve()
    if not proj_root.exists():
        print(f'项目目录不存在：{proj_root}', file=sys.stderr)
        return 2
    src_blocks, _files, _skipped = diff_blocks.scan_src(proj_root)
    rows = []
    for e in lib.get('entries', []):
        lib_blocks, _f, _s = diff_blocks.scan_src(ASSETS_DIR / e['file'])
        for blk_key, b in sorted(lib_blocks.items()):
            proj_b = src_blocks.get(blk_key)
            if proj_b is None:
                status = 'missing'
            elif proj_b.get('norm') == b.get('norm'):
                status = 'same'
            else:
                status = 'changed'
            rows.append({'library': e['id'], 'block': b['name'], 'status': status,
                         'library_file': e['file'],
                         'project_file': proj_b.get('file') if proj_b else None})
    counts = {k: sum(1 for r in rows if r['status'] == k) for k in ('same', 'changed', 'missing')}
    if a.json:
        print(json.dumps({'project': str(proj_root), 'rows': rows, 'counts': counts},
                         ensure_ascii=False, indent=2))
        return 0
    print(f'组件库 vs 项目：{proj_root}')
    for st, label in (('same', '相同'), ('changed', '有差异'), ('missing', '项目缺此块')):
        items = [r for r in rows if r['status'] == st]
        print(f'\n[{label}] {len(items)} 个')
        for r in items:
            pf = f'  ← {Path(r["project_file"]).name}' if r.get('project_file') else ''
            print(f'  {r["block"]:24s} ({r["library"]}){pf}')
    print(f'\n合计：相同 {counts["same"]} / 有差异 {counts["changed"]} / 缺失 {counts["missing"]}')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description='轻量组件库查询 / 对比 / 重建')
    sub = ap.add_subparsers(dest='cmd')
    sub.add_parser('list', help='列出组件库所有条目')
    sp = sub.add_parser('search', help='按关键词搜索')
    sp.add_argument('query')
    cp = sub.add_parser('card', help='显示组件接口卡')
    cp.add_argument('id')
    cmp_p = sub.add_parser('compare', help='组件库与项目块对比')
    cmp_p.add_argument('--project', required=True)
    cmp_p.add_argument('--json', action='store_true')
    sub.add_parser('rebuild', help='重新扫描 assets/blocks 并生成 library.json')
    sub.add_parser('check', help='校验 library.json 哈希 + blocks/ 副本与 assets/ 模板是否同步（有问题退出码 1）')
    sub.add_parser('sync', help='把 assets/ 模板逐字节同步到 assets/blocks/ 并重建 library.json')
    a = ap.parse_args()
    if not a.cmd:
        ap.print_help()
        return 2
    if a.cmd == 'rebuild':
        lib = rebuild()
        print(f'[lib] 已重建 {LIB_JSON}：{len(lib["entries"])} 个条目')
        return 0
    if a.cmd == 'sync':
        copied = sync_from_templates()
        if copied:
            for c in copied:
                print(f'[sync] {c}')
        else:
            print('[sync] 副本已与模板一致，无需复制')
        lib = rebuild()
        print(f'[lib] 已重建 {LIB_JSON}：{len(lib["entries"])} 个条目')
        return 0
    if a.cmd == 'check':
        try:
            lib = load_library()
        except Exception as ex:  # noqa: BLE001
            print(f'读取组件库失败：{ex}', file=sys.stderr)
            return 2
        problems = verify_hashes(lib) + verify_template_sync()
        if problems:
            print('[!] 组件库一致性问题：')
            for p in problems:
                print('  - ' + p)
            print('\n修法：模板是唯一源，改模板后跑 `lib_search.py sync`；'
                  '只改了副本则把改动搬回模板再 sync。')
            return 1
        print(f'[check] 通过：{len(lib.get("entries", []))} 个条目哈希一致，'
              f'{len(TEMPLATE_SOURCES)} 个副本与模板逐字节一致')
        return 0
    try:
        lib = load_library()
    except Exception as ex:  # noqa: BLE001
        print(f'读取组件库失败：{ex}', file=sys.stderr)
        return 2
    if a.cmd == 'compare':
        return cmd_compare(a)
    if a.cmd == 'list':
        for e in lib.get('entries', []):
            print(f'{e["id"]:14s} {e["name"]:20s} {e["kind"]:16s} v{e["version"]:5s} '
                  f'{e["lines"]:4d}行  deps={",".join(e.get("deps", [])) or "-"}')
        problems = verify_hashes(lib)
        if problems:
            print('\n[!] 哈希告警：')
            for p in problems:
                print('  - ' + p)
        drift = verify_template_sync()
        if drift:
            print('\n[!] 与模板不同步（模板是唯一源，跑 `lib_search.py sync`）：')
            for p in drift:
                print('  - ' + p)
        return 0
    if a.cmd == 'search':
        q = a.query.lower()
        hits = [e for e in lib.get('entries', [])
                if q in json.dumps(e, ensure_ascii=False).lower()]
        if not hits:
            print(f'未找到匹配 “{a.query}” 的组件')
            return 0
        for e in hits:
            print(f'{e["id"]:14s} {e["name"]:20s} {e["kind"]:16s} '
                  f'{(e.get("description") or "")[:80]}')
        return 0
    if a.cmd == 'card':
        e = find_entry(lib, a.id)
        if not e:
            print(f'组件不存在：{a.id}（可用：{", ".join(x["id"] for x in lib.get("entries", []))}）',
                  file=sys.stderr)
            return 2
        print_card(e)
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())