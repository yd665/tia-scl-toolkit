#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lib_extract.py -- 从轻量组件库按依赖闭包提取组件到目标目录。

闭包规则：目标条目 + 它的 deps（按块名/id 在 library.json 中查找）递归；
把涉及的库文件复制到 --out 目录，并写 _lib_manifest.json（含 SHA256 与缺失依赖）。
只复制文件，不改源项目，不连 TIA。

用法：
  python lib_extract.py --id fb-pid --out ./_vendor_blocks
退出码：0 = 全部依赖闭合；1 = 有缺失依赖（文件仍已复制，manifest 里列出）；2 = 参数错误。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lib_search  # noqa: E402


def resolve_entry(lib: dict, dep: str):
    e = lib_search.find_entry(lib, dep)
    if e:
        return e
    low = dep.strip().lower()
    for x in lib.get('entries', []):
        if any(b.lower() == low for b in x.get('blocks', [])):
            return x
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description='组件库依赖闭包提取')
    ap.add_argument('--id', required=True, help='组件 id / 名称 / 文件名')
    ap.add_argument('--out', required=True, help='提取目标目录')
    ap.add_argument('--force', action='store_true', help='覆盖目标目录已存在文件')
    a = ap.parse_args()
    try:
        lib = lib_search.load_library()
    except Exception as ex:  # noqa: BLE001
        print(f'读取组件库失败：{ex}', file=sys.stderr)
        return 2
    start = resolve_entry(lib, a.id)
    if not start:
        print(f'组件不存在：{a.id}', file=sys.stderr)
        return 2
    out = Path(a.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    seen, order, missing = set(), [], []
    stack = [start]
    while stack:
        e = stack.pop(0)
        if e['id'] in seen:
            continue
        seen.add(e['id'])
        order.append(e)
        for dep in e.get('deps', []):
            de = resolve_entry(lib, dep)
            if de:
                if de['id'] not in seen:
                    stack.append(de)
            else:
                missing.append({'dependency': dep, 'requiredBy': e['id']})
    copied = []
    for e in order:
        src = lib_search.ASSETS_DIR / e['file']
        dst = out / e['file']
        if not src.exists():
            missing.append({'dependency': e['file'], 'requiredBy': e['id'], 'reason': '库文件缺失'})
            continue
        if dst.exists() and not a.force:
            if dst.read_bytes() != src.read_bytes():
                print(f'目标文件已存在且内容不同：{dst}（加 --force 覆盖）', file=sys.stderr)
                return 2
        else:
            shutil.copy2(src, dst)
        copied.append({'id': e['id'], 'file': e['file'], 'sha256': e['sha256']})
    manifest = {
        'requested': a.id,
        'resolved': start['id'],
        'components': [e['id'] for e in order],
        'files': copied,
        'missingDependencies': missing,
    }
    (out / '_lib_manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'[lib_extract] {out}')
    print(f'  组件 {len(order)} 个：{", ".join(e["id"] for e in order)}')
    print(f'  文件 {len(copied)} 个：{", ".join(c["file"] for c in copied)}')
    if missing:
        print('  [!] 缺失依赖：')
        for m in missing:
            print(f'      - {m["dependency"]}（{m.get("requiredBy")} 需要）')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())