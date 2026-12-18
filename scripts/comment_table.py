#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""comment_table.py -- SCL/DB/UDT 注释 ↔ CSV 导出与回写（默认 dry-run）。

导出：
  python comment_table.py export <源目录或文件> --out <输出目录>
  生成 comments.csv（File,Block,Kind,Line,Symbol,Signature,Comment）与
  comment_report.json（counts / skipped / missingTypes）。

回写：
  python comment_table.py apply <comments.csv> --src <源目录或文件>          # 默认 dry-run
  python comment_table.py apply <comments.csv> --src <源目录或文件> --apply  # 真写，先备份
  --apply 会先把要改的源文件备份到 <src>/_comment_backup_<时间戳>/ 或 CSV 所在目录。
  匹配顺序：File + Block + Line + Signature 精确命中；否则在同一 Block 内按
  Symbol + Signature 唯一匹配（防行号漂移）；仍找不到或签名不一致则 skipped，
  绝不按行号盲改。

边界：只处理行尾 // 注释与整行 // 注释；(* ... *) 块注释原样保留不导出。
退出码：0 = 成功（含 dry-run）；1 = apply 有跳过项；2 = 输入错误。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

SRC_SUFFIX = {'.scl', '.db', '.udt'}
BLOCK_DEF = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK|TYPE)\s+'
    r'(?:"([^"\n]+)"|([A-Za-z_\u4e00-\u9fff]\w*))', re.IGNORECASE)
DECL_RE = re.compile(
    r'^\s*([A-Za-z_]\w*)\s*:\s*([^;:=]+?)\s*(?::=\s*[^;]+?)?\s*;')
ASSIGN_RE = re.compile(r'^\s*([#"]?[A-Za-z_][\w."\[\]]*)\s*:=')
SCALAR_TYPES = {
    'bool', 'byte', 'sint', 'usint', 'int', 'uint', 'word', 'dword', 'dint', 'udint',
    'lreal', 'real', 'lword', 'ulword', 'sin', 'string', 'wstring', 'char', 'wchar',
    'time', 'ltime', 'date', 'time_of_day', 'tod', 'dtl', 'void', 'variant',
}


def read_with_encoding(p: Path) -> tuple[str, str, bool]:
    raw = p.read_bytes()
    has_bom = raw.startswith(b'\xef\xbb\xbf')
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return raw.decode(enc), ('utf-8' if enc == 'utf-8-sig' else enc), has_bom
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace'), 'utf-8', False


def split_line_comment(line: str) -> tuple[str, str | None]:
    """返回 (code, comment_without_strip)。comment 含 // 前导，无注释返回 None。"""
    quote = ''
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if quote == "'" and ch == "'" and i + 1 < len(line) and line[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = ''
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        if ch == '/' and i + 1 < len(line) and line[i + 1] == '/':
            return line[:i], line[i:]
        i += 1
    return line, None


def norm_sig(code: str) -> str:
    return re.sub(r'\s+', ' ', code.strip())


def collect_files(root: Path):
    files, skipped = [], []
    if root.is_file():
        files = [root]
    else:
        for p in sorted(root.rglob('*')):
            if not p.is_file():
                continue
            if p.suffix.lower() in SRC_SUFFIX:
                if p.suffix.lower() == '.db':
                    txt, _e, _b = read_with_encoding(p)
                    if not re.search(r'^\s*DATA_BLOCK\b', txt, re.M):
                        skipped.append({'file': str(p), 'reason': '普通 .db，不是 TIA DB 源码'})
                        continue
                files.append(p)
            elif p.suffix.lower() in {'.xlsx', '.pdf', '.png', '.jpg', '.zip', '.ap19'}:
                skipped.append({'file': str(p), 'reason': '非 SCL/DB/UDT 源码'})
    return files, skipped


def export_comments(root: Path, out_dir: Path) -> int:
    files, skipped = collect_files(root)
    base = root.parent if root.is_file() else root
    rows = []
    missing_types: list[str] = []
    known_types = set()
    # 先收集用户定义类型名（UDT / FB / DB）
    file_texts = {}
    for p in files:
        txt, enc, bom = read_with_encoding(p)
        file_texts[p] = (txt, enc, bom)
        for m in BLOCK_DEF.finditer(txt):
            known_types.add((m.group(2) or m.group(3)).strip().lower())
    known_types.update(SCALAR_TYPES)

    for p in files:
        txt, _enc, _bom = file_texts[p]
        rel = str(p.relative_to(base)) if p != base else p.name
        block = ''
        for lineno, line in enumerate(txt.split('\n'), 1):
            bm = BLOCK_DEF.match(line)
            if bm:
                block = (bm.group(2) or bm.group(3)).strip()
            code, comment = split_line_comment(line)
            if comment is None:
                continue
            ctext = comment[2:].strip()
            sig = norm_sig(code)
            symbol = ''
            kind = 'standalone' if not sig else 'other'
            if sig:
                dm = DECL_RE.match(code)
                if dm:
                    symbol = dm.group(1)
                    kind = 'declaration'
                    typ = dm.group(2).strip().strip('"')
                    base_t = re.sub(r'\[\s*\d*\s*\]', '', typ).strip().lower()
                    if base_t.startswith(('array', 'struct')):
                        base_t = ''
                    if base_t and base_t not in known_types and not any(
                            base_t.startswith(x) for x in ('string', 'wstring')):
                        missing_types.append(f'{rel}:{lineno} {symbol}: {typ}')
                else:
                    am = ASSIGN_RE.match(code)
                    if am:
                        symbol = am.group(1)
                        kind = 'assignment'
                    elif sig.startswith('//'):
                        kind = 'standalone'
            rows.append({
                'File': rel, 'Block': block, 'Kind': kind, 'Line': lineno,
                'Symbol': symbol, 'Signature': sig, 'Comment': ctext,
            })
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / 'comments.csv'
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=['File', 'Block', 'Kind', 'Line', 'Symbol',
                                           'Signature', 'Comment'])
        w.writeheader()
        w.writerows(rows)
    report = {
        'root': str(root),
        'filesScanned': len(files),
        'commentRows': len(rows),
        'counts': {
            k: sum(1 for r in rows if r['Kind'] == k)
            for k in sorted({r['Kind'] for r in rows})
        },
        'skipped': skipped,
        'missingTypes': sorted(set(missing_types)),
    }
    (out_dir / 'comment_report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'[comment_table] 导出 {csv_path}')
    print(f'  文件 {len(files)} 个 / 注释 {len(rows)} 行 / 跳过 {len(skipped)} 个 / '
          f'未识别类型 {len(report["missingTypes"])} 条')
    for m in report['missingTypes'][:20]:
        print('  ! missingType: ' + m)
    return 0


def _load_sources(root: Path, needed_files: set[str]):
    """按 CSV 的 File 相对路径找到源文件。"""
    base = root.parent if root.is_file() else root
    out = {}
    for p in sorted(base.rglob('*')) if base.is_dir() else [base]:
        if not p.is_file() or p.suffix.lower() not in SRC_SUFFIX:
            continue
        rel = str(p.relative_to(base)) if p != base else p.name
        if rel in needed_files:
            txt, enc, bom = read_with_encoding(p)
            out[rel] = {'path': p, 'text': txt, 'enc': enc, 'bom': bom}
    return out


def apply_comments(csv_path: Path, root: Path, do_apply: bool) -> int:
    if not csv_path.exists():
        print(f'CSV 不存在：{csv_path}', file=sys.stderr)
        return 2
    with open(csv_path, 'r', encoding='utf-8-sig', newline='') as fh:
        rows = list(csv.DictReader(fh))
    needed = {r.get('File', '') for r in rows}
    sources = _load_sources(root, needed)
    base = root.parent if root.is_file() else root

    # 按文件分组处理，只改 Comment 相对 CSV 的变化
    by_file: dict[str, list[dict]] = {}
    for r in rows:
        by_file.setdefault(r.get('File', ''), []).append(r)
    changed_files = {}
    skipped_rows = []
    unchanged = 0
    for rel, frows in by_file.items():
        if rel not in sources:
            for r in frows:
                skipped_rows.append({'file': rel, 'line': r.get('Line'), 'reason': '源文件不存在'})
            continue
        info = sources[rel]
        lines = info['text'].split('\n')
        # 既有注释表：按 Signature 建索引
        line_meta = []
        block = ''
        for i, line in enumerate(lines):
            bm = BLOCK_DEF.match(line)
            if bm:
                block = (bm.group(2) or bm.group(3)).strip()
            code, comment = split_line_comment(line)
            line_meta.append({
                'idx': i, 'block': block, 'code': code, 'sig': norm_sig(code),
                'comment': comment, 'symbol': '',
            })
            if comment is not None:
                dm = DECL_RE.match(code)
                if dm:
                    line_meta[-1]['symbol'] = dm.group(1)
                else:
                    am = ASSIGN_RE.match(code)
                    if am:
                        line_meta[-1]['symbol'] = am.group(1)
        used_idx = set()
        for r in frows:
            csv_comment = (r.get('Comment') or '').strip()
            sig = norm_sig(r.get('Signature') or '')
            target = None
            try:
                ln = int(r.get('Line') or 0)
            except ValueError:
                ln = 0
            if 1 <= ln <= len(line_meta):
                cand = line_meta[ln - 1]
                if cand['sig'] == sig and cand['comment'] is not None and cand['idx'] not in used_idx:
                    target = cand
            if target is None:
                cands = [m for m in line_meta if m['sig'] == sig and m['comment'] is not None
                         and m['block'].lower() == (r.get('Block') or '').lower()
                         and m['symbol'].lower() == (r.get('Symbol') or '').lower()
                         and m['idx'] not in used_idx]
                if len(cands) == 1:
                    target = cands[0]
                elif len(cands) > 1 and ln:
                    target = min(cands, key=lambda m: abs(m['idx'] + 1 - ln))
            if target is None:
                skipped_rows.append({'file': rel, 'line': r.get('Line'),
                                     'symbol': r.get('Symbol'),
                                     'reason': '签名/行号无法匹配（源码已改动？）'})
                continue
            used_idx.add(target['idx'])
            cur = (target['comment'] or '')[2:].strip()
            if cur == csv_comment:
                unchanged += 1
                continue
            orig = lines[target['idx']]
            new_comment = f'  // {csv_comment}' if csv_comment else ''
            if target['comment'] is not None:
                lines[target['idx']] = target['code'].rstrip() + new_comment
            else:
                lines[target['idx']] = orig.rstrip() + new_comment
        new_text = '\n'.join(lines)
        if new_text != info['text']:
            changed_files[rel] = (info, new_text)

    changed = sum(1 for rel in changed_files
                  for r in by_file.get(rel, [])
                  if True)  # 汇总按文件展示，行变更数另算
    # 更准确统计变更行数
    change_lines = 0
    for rel, (info, new_text) in changed_files.items():
        old = info['text'].split('\n')
        new = new_text.split('\n')
        change_lines += sum(1 for a, b in zip(old, new) if a != b)

    result = {
        'mode': 'apply' if do_apply else 'dry-run',
        'csv': str(csv_path),
        'filesChanged': len(changed_files),
        'linesChanged': change_lines,
        'unchanged': unchanged,
        'skipped': skipped_rows,
    }
    print(f'[comment_table] {"APPLY" if do_apply else "DRY-RUN"}：'
          f'{len(changed_files)} 个文件 / {change_lines} 行待改 / '
          f'未变 {unchanged} 行 / 跳过 {len(skipped_rows)} 行')
    for rel, (info, _new) in sorted(changed_files.items()):
        print(f'  改：{rel}')
    for s in skipped_rows[:20]:
        print(f'  ! 跳过 {s["file"]}:{s.get("line")} {s.get("reason")}')

    if do_apply and changed_files:
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_root = base / f'_comment_backup_{stamp}'
        backup_root.mkdir(parents=True, exist_ok=True)
        for rel, (info, new_text) in changed_files.items():
            bdst = backup_root / rel
            bdst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(info['path'], bdst)
            data = new_text.encode('utf-8-sig' if info['bom'] or info['enc'] == 'utf-8'
                                   else info['enc'], errors='replace')
            info['path'].write_bytes(data)
        result['backupDir'] = str(backup_root)
        print(f'  备份：{backup_root}')
    if do_apply:
        (csv_path.parent / 'comment_apply_report.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 1 if (do_apply and skipped_rows) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description='SCL/DB/UDT 注释表导出/回写')
    sub = ap.add_subparsers(dest='cmd')
    ep = sub.add_parser('export', help='导出注释 CSV')
    ep.add_argument('path')
    ep.add_argument('--out', required=True)
    ap_ = sub.add_parser('apply', help='从 CSV 回写注释（默认 dry-run）')
    ap_.add_argument('csv')
    ap_.add_argument('--src', required=True, help='源目录或源文件（与导出时一致的根）')
    ap_.add_argument('--apply', action='store_true', help='真正写入（默认只预览）')
    a = ap.parse_args()
    if a.cmd == 'export':
        root = Path(a.path).expanduser().resolve()
        if not root.exists():
            print(f'路径不存在：{root}', file=sys.stderr)
            return 2
        return export_comments(root, Path(a.out).expanduser().resolve())
    if a.cmd == 'apply':
        root = Path(a.src).expanduser().resolve()
        if not root.exists():
            print(f'路径不存在：{root}', file=sys.stderr)
            return 2
        return apply_comments(Path(a.csv).expanduser().resolve(), root, a.apply)
    ap.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())