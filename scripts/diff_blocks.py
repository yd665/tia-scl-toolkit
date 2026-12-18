#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""diff_blocks.py -- 覆盖前先看差异：工程现状 vs 源目录，只报告不写盘。

存在意义：原来只有两条路——scaffold 从零生成、lad_import.ps1 -Replace 整块覆盖。
覆盖那一步会把工程里改过的东西无声抹掉，而覆盖前没有任何视图能看清「要动哪些块」。

本脚本三张表：
  1. 新增块：源目录有、工程没有
  2. 将被覆盖的块：两边都有（附源文件行数、工程侧块号/类型/修改时间）
  3. 工程里存在但源目录没有的块：-Replace 不会删它们，但值得知道它们在那里

只读验证：跑之前和之后各算一次工程文件哈希，附在报告里。哈希不一致就明说，
不假装「只读」——Openness 打开工程可能写日志，实测过的才敢写实测。

用法：
  python diff_blocks.py --project <副本.ap19> --src ./MyProject
  python diff_blocks.py --project <工程> --src ./MyProject --report D:/rep
  python diff_blocks.py --from-json blocks.json --src ./MyProject   # 离线自测
"""
import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import _pathrules  # noqa: E402  与其它脚本共用同一套目录排除规则
from lang_plan import BLOCK_DEF  # noqa: E402  同一个块定义正则，别再抄第三份

# Openness 的块类名 -> 便于人读的类型
KIND_MAP = {
    'OB': 'OB 组织块', 'FC': 'FC 函数', 'FB': 'FB 功能块',
    'GlobalDB': 'DB 全局数据块', 'InstanceDB': 'DB 实例数据块',
    'ArrayDB': 'DB 数组数据块', 'DataBlock': 'DB 数据块',
}


def norm(name: str) -> str:
    """块名大小写不敏感（TIA 本身不区分），且去掉外部源里可能带的引号。"""
    return name.strip().strip('"').lower()


def _split_code_comment(line: str):
    """把一行拆成 (code, comment)，引号内的 // 不算注释。"""
    out_code, out_comment = [], []
    quote = ''
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if quote == "'" and ch == "'" and i + 1 < len(line) and line[i + 1] == "'":
                (out_code if not out_comment else out_comment).append("''")
                i += 2
                continue
            (out_code if not out_comment else out_comment).append(ch)
            if ch == quote:
                quote = ''
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            (out_code if not out_comment else out_comment).append(ch)
            i += 1
            continue
        if ch == '/' and i + 1 < len(line) and line[i + 1] == '/':
            out_comment.append(line[i:])
            break
        out_code.append(ch)
        i += 1
    return ''.join(out_code), ''.join(out_comment)


def _norm_code(code: str) -> str:
    """规范化代码片段：去掉空白差异，引号外的标识符与关键字转小写。"""
    out, whitespace = [], False
    quote = ''
    for ch in code:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ''
            continue
        if ch in ('"', "'"):
            if whitespace and out:
                out.append(' ')
            whitespace = False
            quote = ch
            out.append(ch)
            continue
        if ch.isspace():
            whitespace = True
            continue
        if whitespace and out:
            out.append(' ')
        whitespace = False
        out.append(ch.lower())
    # 标点前后空白不影响语义
    s = ''.join(out)
    s = re.sub(r'\s*([,;:()\[\]])\s*', r'\1', s)
    s = re.sub(r'\s*:=\s*', ':=', s)
    return s.strip()


def normalize_scl(text: str):
    """规范化 SCL 文本用于内容 diff：统一换行/空白/大小写与注释格式。"""
    lines = []
    in_block_comment = False
    for raw in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        line = raw.rstrip()
        if in_block_comment:
            if '*)' in line:
                line = line.split('*)', 1)[1]
                in_block_comment = False
            else:
                continue
        while '(*' in line:
            before, after = line.split('(*', 1)
            if '*)' in after:
                line = before + ' ' + after.split('*)', 1)[1]
            else:
                line = before
                in_block_comment = True
                break
        code, comment = _split_code_comment(line)
        nc = _norm_code(code)
        ncom = re.sub(r'\s+', ' ', comment).strip()
        if ncom:
            combined = (nc + ' ' + ncom).strip()
        else:
            combined = nc
        if combined:
            lines.append(combined)
    # 去掉首尾空行和连续重复空行
    return '\n'.join(lines) + '\n' if lines else ''


def text_from_project_block(b: dict):
    """从工程 JSON 块对象里取源码文本（支持 source/text/scl 字段）。"""
    for k in ('source', 'text', 'scl', 'content'):
        v = b.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return None


def content_diff_text(src_text: str, proj_text: str, max_lines: int = 120):
    """生成规范化 SCL 内容 unified diff。返回 (diff_lines, added, removed)。"""
    a = normalize_scl(src_text).splitlines()
    b = normalize_scl(proj_text).splitlines()
    diff = list(difflib.unified_diff(b, a, fromfile='project', tofile='source', lineterm='', n=2))
    added = sum(1 for l in diff if l.startswith('+') and not l.startswith('+++'))
    removed = sum(1 for l in diff if l.startswith('-') and not l.startswith('---'))
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f'...（截断，共 {len(diff)} 行差异）']
    return diff, added, removed


def scan_src(src: Path):
    """扫源目录里的块定义，返回 {norm_name: info}。

    与 lang_plan.split_blocks 的区别：这里 **保留 DATA_BLOCK/TYPE**——覆盖前必须
    知道 DB 会不会被动，而 lang_plan 是为「选控制块语言」服务的，DB 与它无关。
    """
    files = []
    skipped = []
    if src.is_file():
        files = [src]
    else:
        for p in sorted(list(src.rglob('*.scl')) + list(src.rglob('*.db')) + list(src.rglob('*.udt'))):
            why = _pathrules.dir_reason(p, src) or _pathrules.file_reason(p)
            if why:
                skipped.append(f'{p.relative_to(src)}（{why}）')
                continue
            files.append(p)

    out = {}
    for f in files:
        try:
            # GenerateSource 输出的 .scl/.db 带 UTF-8 BOM，utf-8 硬读会留下 \ufeff 导致块行匹配失败
            code = f.read_text(encoding='utf-8-sig', errors='replace')
        except OSError as e:
            skipped.append(f'{f.name}（读取失败：{e}）')
            continue
        lines = code.split('\n')
        marks = []
        for i, line in enumerate(lines):
            m = BLOCK_DEF.match(line)
            if m:
                kind = m.group(1).upper()
                name = m.group(2) or m.group(3)
                marks.append((i, name, kind))
        for idx, (start, name, kind) in enumerate(marks):
            end = marks[idx + 1][0] if idx + 1 < len(marks) else len(lines)
            body = [l for l in lines[start:end] if l.strip()]
            raw_text = '\n'.join(lines[start:end])
            out[norm(name)] = {
                'name': name,
                'kind': kind,
                'lines': len(body),
                'file': str(f),
                'start_line': start + 1,
                'text': raw_text,
                'norm': normalize_scl(raw_text),
            }
    return out, sorted({str(f) for f in files}), skipped


def project_files_hash(project: Path):
    """工程哈希：.ap19 本身 + 同名目录下所有文件（System/、IM/、Log/ 都在里面）。"""
    def one(p: Path):
        h = hashlib.md5()
        with open(p, 'rb') as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()

    parts = {}
    if project.exists():
        parts[project.name] = one(project)
    side = project.parent / project.stem
    if side.is_dir():
        for p in sorted(side.rglob('*')):
            if p.is_file():
                try:
                    parts[str(p.relative_to(project.parent))] = one(p)
                except OSError as e:
                    parts[str(p.relative_to(project.parent))] = f'unreadable: {e}'
    bundle = hashlib.md5()
    for k in sorted(parts):
        bundle.update(f'{k}={parts[k]}\n'.encode())
    return bundle.hexdigest(), parts


def run_openness(project: str, out_json: Path, timeout=900):
    ps1 = HERE / 'diff_blocks.ps1'
    if not ps1.exists():
        print(f'缺少 {ps1}', file=sys.stderr)
        return None
    cmd = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1),
           '-Project', project, '-Out', str(out_json)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        print('找不到 powershell.exe（Openness 需要 Windows PowerShell 5.1）', file=sys.stderr)
        return None
    except subprocess.TimeoutExpired:
        print(f'读工程超时（{timeout}s）', file=sys.stderr)
        return None
    out = r.stdout.decode('gbk', 'replace')
    for line in out.splitlines():
        if line.startswith(('OPEN:', 'BLOCK_EXPORT_OK', 'FATAL', '  [')):
            print('  ' + line)
    if r.returncode != 0 or not out_json.exists():
        print(r.stderr.decode('gbk', 'replace').strip(), file=sys.stderr)
        return None
    return True


def build_tables(payload: dict, src_blocks: dict, proj_src_blocks: dict | None = None):
    proj_blocks = {}
    for b in payload.get('blocks', []):
        proj_blocks[norm(b.get('name', ''))] = b

    new, overwrite, only_proj = [], [], []
    content_diffs = []
    for k, s in sorted(src_blocks.items()):
        p = proj_blocks.get(k)
        if p is None:
            new.append(s)
        else:
            overwrite.append((s, p))
            ptxt = None
            if proj_src_blocks and k in proj_src_blocks:
                ptxt = proj_src_blocks[k].get('text')
            if not ptxt:
                ptxt = text_from_project_block(p)
            if ptxt is not None and s.get('text') is not None:
                diff, added, removed = content_diff_text(s['text'], ptxt)
                content_diffs.append({
                    'name': s['name'], 'status': 'same' if not diff else 'changed',
                    'diff': diff, 'added': added, 'removed': removed,
                })
            else:
                content_diffs.append({
                    'name': s['name'], 'status': 'unavailable',
                    'diff': [], 'added': 0, 'removed': 0,
                })
    for k, p in sorted(proj_blocks.items()):
        if k not in src_blocks:
            only_proj.append(p)
    return new, overwrite, only_proj, content_diffs


def fmt_proj_block(p: dict) -> str:
    props = p.get('props', {}) or {}
    kind = KIND_MAP.get(p.get('kind', ''), p.get('kind', ''))
    num = props.get('Number', '?')
    bits = [f'块号 {num}', kind]
    mod = props.get('ModifiedDate') or props.get('LastModified')
    if mod:
        bits.append(f'工程内修改 {mod}')
    lang = props.get('ProgrammingLanguage')
    if lang:
        bits.append(f'语言 {lang}')
    return ' / '.join(str(b) for b in bits if b)


def report(payload, src_blocks, new, overwrite, only_proj, skipped,
           hash_before, hash_after, out_dir, elapsed, src_label='(空)',
           content_diffs=None):
    content_diffs = content_diffs or []
    lines = []
    lines.append('=' * 72)
    lines.append('覆盖前差异报告：工程现状 vs 源目录')
    lines.append('=' * 72)
    lines.append(f'工程  ：{payload.get("project", "")}')
    lines.append(f'PLC   ：{payload.get("plcName", "")}')
    lines.append(f'源目录：{src_label}')
    lines.append(f'工程块：{len(payload.get("blocks", []))} 个　源目录块：{len(src_blocks)} 个'
                 f'　耗时 {elapsed:.1f}s')
    lines.append('')

    lines.append(f'【1】新增块（工程里没有，导入后会创建）：{len(new)} 个')
    for s in new:
        lines.append(f'  + {s["name"]:28s} {s["kind"]:14s} {s["lines"]:4d} 行  '
                     f'{Path(s["file"]).name}:{s["start_line"]}')
    if not new:
        lines.append('  （无）')
    lines.append('')

    lines.append(f'【2】将被覆盖的块（两边都有）：{len(overwrite)} 个')
    for s, p in overwrite:
        lines.append(f'  ~ {s["name"]:28s} 源 {s["lines"]:4d} 行  ->  {fmt_proj_block(p)}')
    if not overwrite:
        lines.append('  （无）')
    lines.append('  说明：工程侧没有「源码行数」这个概念——TIA 编译后不保留文本行号，')
    lines.append('        所以这里只给源文件行数与工程侧块号/类型/修改时间，供人工核对。')
    lines.append('')

    changed = [d for d in content_diffs if d['status'] == 'changed']
    same = [d for d in content_diffs if d['status'] == 'same']
    unavail = [d for d in content_diffs if d['status'] == 'unavailable']
    lines.append(f'【2b】同名块规范化 SCL 内容差异：可比 {len(same) + len(changed)} 个'
                 f'（有差异 {len(changed)} / 相同 {len(same)} / 无工程源码 {len(unavail)}）')
    if unavail and not (same or changed):
        lines.append('  工程侧没有拿到块源码文本，未做内容差异。取法：')
        lines.append('  1) 先用 scl_export.ps1 导出工程源码，再加 --project-src <导出目录>；')
        lines.append('  2) 或在 --from-json 的 blocks[] 里给每个块加 "source": "<SCL 文本>"。')
    elif unavail:
        lines.append('  以下块缺工程侧源码，未比对：' +
                     '、'.join(d['name'] for d in unavail[:20]))
    for d in changed:
        lines.append(f'  ≠ {d["name"]}  +{d["added"]} / -{d["removed"]}')
        for dl in d['diff']:
            lines.append('      ' + dl)
    if changed:
        lines.append('')
    for d in same:
        lines.append(f'  = {d["name"]} 规范化后逐行相同')
    lines.append('')

    lines.append(f'【3】工程里存在、源目录没有的块（-Replace 不会删，但要知道）：'
                 f'{len(only_proj)} 个')
    for p in only_proj:
        lines.append(f'  = {p.get("name", ""):28s} {fmt_proj_block(p)}')
    if not only_proj:
        lines.append('  （无）')
    lines.append('')

    if skipped:
        lines.append(f'【跳过】{len(skipped)} 个源文件未参与比对：')
        for s in skipped[:30]:
            lines.append(f'  ! {s}')
        if len(skipped) > 30:
            lines.append(f'  ...共 {len(skipped)} 条')
        lines.append('')

    lines.append('只读自证')
    if not hash_before and not hash_after:
        lines.append('  离线模式（--from-json）：没有接触工程，不做只读自证。')
    else:
        lines.append(f'  跑前工程哈希：{hash_before}')
        lines.append(f'  跑后工程哈希：{hash_after}')
        if hash_before == hash_after:
            lines.append('  结论：前后一致——本次确实没有改动工程文件。')
        else:
            lines.append('  结论：前后不一致。Openness 打开工程时可能写了日志/缓存，')
            lines.append('        这不是本脚本写的块，但「只读」这句话这次不能算数，请人工核对差异。')
    lines.append('')
    lines.append(f'合计：新增 {len(new)} / 覆盖 {len(overwrite)} / 仅工程有 {len(only_proj)}')

    text = '\n'.join(lines)
    print(text)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / 'diff_blocks.txt').write_text(text + '\n', encoding='utf-8')
        (out_dir / 'summary.txt').write_text(
            f'new: {len(new)}\noverwrite: {len(overwrite)}\nonly_in_project: {len(only_proj)}\n'
            f'content_changed: {sum(1 for d in content_diffs if d["status"] == "changed")}\n'
            f'content_same: {sum(1 for d in content_diffs if d["status"] == "same")}\n'
            f'content_unavailable: {sum(1 for d in content_diffs if d["status"] == "unavailable")}\n'
            f'skipped: {len(skipped)}\nreadonly_hash_before: {hash_before}\n'
            f'readonly_hash_after: {hash_after}\n'
            f'readonly_verified: {hash_before == hash_after}\n'
            f'project: {payload.get("project", "")}\n', encoding='utf-8')
        print(f'\n[report] {out_dir}')
    return text


def main():
    ap = argparse.ArgumentParser(
        description='覆盖前差异报告：工程块 vs 源目录（只读，不写工程）')
    ap.add_argument('--project', help='.ap19 工程（只读打开）')
    ap.add_argument('--src', required=True, help='源目录或单个 .scl')
    ap.add_argument('--from-json', help='用已导出的块列表 JSON，不连 TIA（离线自测用）')
    ap.add_argument('--project-src', metavar='DIR',
                    help='可选：scl_export.ps1 导出的工程源码目录，用做同名块规范化 SCL 内容 diff')
    ap.add_argument('--diff-lines', type=int, default=120,
                    help='每个块内容 diff 最多显示多少行（默认 120）')
    ap.add_argument('--json-out', help='块列表导出文件（默认临时文件）')
    ap.add_argument('--report', metavar='DIR',
                    help='报告目录（默认 _reports/diff_HHMMSS）')
    ap.add_argument('--strict', action='store_true',
                    help='把「将被覆盖」也当问题：有覆盖就退出码 3（给流水线用）')
    a = ap.parse_args()

    if not a.project and not a.from_json:
        ap.error('--project 与 --from-json 至少给一个')

    src = Path(a.src)
    if not src.exists():
        print(f'源目录不存在：{src}', file=sys.stderr)
        return 2
    src_blocks, src_files, skipped = scan_src(src)
    if not src_blocks:
        print(f'源目录里没有任何块定义（FUNCTION/FUNCTION_BLOCK/ORGANIZATION_BLOCK/DATA_BLOCK）',
              file=sys.stderr)
        if skipped:
            print('被跳过的文件：', file=sys.stderr)
            for s in skipped[:20]:
                print('  ' + s, file=sys.stderr)
        return 2
    print(f'源目录：{len(src_files)} 个 .scl，识别 {len(src_blocks)} 个块'
          + (f'，跳过 {len(skipped)} 个文件' if skipped else ''))

    t0 = time.time()
    hash_before = hash_after = ''
    if a.from_json:
        jp = Path(a.from_json)
        if not jp.exists():
            print(f'JSON 不存在：{jp}', file=sys.stderr)
            return 2
        payload = json.loads(jp.read_text(encoding='utf-8'))
    else:
        project = Path(a.project).resolve()
        if not project.exists():
            print(f'工程不存在：{project}', file=sys.stderr)
            return 2
        hash_before, _ = project_files_hash(project)
        jp = Path(a.json_out) if a.json_out else Path(tempfile.gettempdir()) / \
            f'diff_blocks_{datetime.now():%Y%m%d_%H%M%S}.json'
        if run_openness(str(project), jp) is None:
            print('读取工程失败，没有可比对的数据。', file=sys.stderr)
            print('  1) 确认 .ap19 与其同名目录（System/、IM/）都在；', file=sys.stderr)
            print('  2) 确认 powershell.exe 是 5.1。', file=sys.stderr)
            return 2
        payload = json.loads(jp.read_text(encoding='utf-8'))
        hash_after, _ = project_files_hash(project)

    proj_src_blocks = None
    if a.project_src:
        psrc = Path(a.project_src)
        if not psrc.exists():
            print(f'工程源码目录不存在：{psrc}', file=sys.stderr)
            return 2
        proj_src_blocks, _pf, pskipped = scan_src(psrc)
        print(f'工程源码：{len(proj_src_blocks)} 个块'
              + (f'，跳过 {len(pskipped)} 个文件' if pskipped else ''))

    new, overwrite, only_proj, content_diffs = build_tables(payload, src_blocks, proj_src_blocks)
    out_dir = Path(a.report) if a.report else \
        Path.cwd() / '_reports' / f'diff_{datetime.now():%Y%m%d_%H%M%S}'
    text = report(payload, src_blocks, new, overwrite, only_proj, skipped,
                  hash_before, hash_after, out_dir, time.time() - t0,
                  src_label=str(src.resolve()), content_diffs=content_diffs)

    if a.from_json:
        print('\n（离线模式：数据来自 %s，未连 TIA）' % a.from_json)
    if not a.json_out and not a.from_json:
        try:
            jp.unlink()
        except OSError:
            pass
    if a.strict and overwrite:
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
