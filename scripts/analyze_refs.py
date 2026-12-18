#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze_refs.py -- 离线程序关系与因果分析（SCL/DB/UDT 源）。

不连 TIA、不读工程数据库，直接分析源目录里的 .scl/.db/.udt：
  * 调用关系：callers / callees / callPaths / unreachable
  * 符号访问：references / accesses / writeOnly / readOnlyUnwritten / trace / impact
  * 未使用定义：unusedDefinitions（DB 成员 + 块内局部变量）
  * CASE 状态机：stateMachines（状态/转移/源码行 + Mermaid，标记无出口/无入口/跳到未定义状态）

设计边界（如实写在报告里）：
  * 只解析源文本，不解析仿真/运行语义；条件分支里的“或读或写”按字面归类；
  * 间接寻址、指针、变长数组下标表达式按基础符号处理；
  * 无法识别的外部调用（HMI、通讯）不进入调用图。

用法：
  python analyze_refs.py <目录或文件>                    # 全部报告
  python analyze_refs.py <目录> --action callers --block FB_Motor
  python analyze_refs.py <目录> --action trace --symbol DB_IO.M01Cmd
  python analyze_refs.py <目录> --action stateMachines
  python analyze_refs.py <目录> --action impact --symbol DB_IO.M01Cmd
  python analyze_refs.py <目录> --action callPaths --from OB_Main --to FB_Motor
  python analyze_refs.py <目录> --json                  # 机器可读
  python analyze_refs.py <目录> --out ./_reports/refs   # 写 refs_report.md + refs.json
退出码：0 = 分析完成（有发现不等于失败）；2 = 输入错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

SRC_SUFFIX = {'.scl', '.db', '.udt'}
RE_BLOCK = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+'
    r'(?:"([^"\n]+)"|([A-Za-z_\u4e00-\u9fff]\w*))(?:\s*:\s*\w+)?\s*$',
    re.MULTILINE)
RE_END = {
    'FUNCTION_BLOCK': re.compile(r'^\s*END_FUNCTION_BLOCK\b', re.MULTILINE),
    'FUNCTION': re.compile(r'^\s*END_FUNCTION\b(?!_BLOCK)', re.MULTILINE),
    'ORGANIZATION_BLOCK': re.compile(r'^\s*END_ORGANIZATION_BLOCK\b', re.MULTILINE),
}
RE_DB = re.compile(
    r'^\s*DATA_BLOCK\s+(?:"([^"\n]+)"|([A-Za-z_]\w*))(?:\s+"([^"\n]+)")?\s*$'
    r'(.*?)^\s*END_DATA_BLOCK\b', re.MULTILINE | re.DOTALL)
RE_UDT = re.compile(
    r'^\s*TYPE\s+(?:"([^"\n]+)"|([A-Za-z_]\w*))\s*$'
    r'(.*?)^\s*END_TYPE\b', re.MULTILINE | re.DOTALL)
RE_INST_DECL = re.compile(
    r'^\s*//@instance-db\s+"?(\w+)"?\s*=\s*"?(\w+)"?', re.MULTILINE)
RE_FIELD = re.compile(
    r'^\s*([A-Za-z_]\w*)\s*:\s*("[^"]+"|[A-Za-z_][\w\.\[\]\s]*?)\s*(?::=\s*([^;]+?))?\s*;\s*$',
    re.MULTILINE)
RE_VAR_SECTION = re.compile(
    r'^\s*(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_STAT|VAR_INST|VAR_TEMP|VAR CONSTANT|VAR)\b'
    r'(.*?)^\s*END_VAR\b', re.MULTILINE | re.DOTALL)
RE_GLOBAL = re.compile(
    r'"([A-Za-z_]\w*)"\s*\.\s*([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)')
RE_LOCAL = re.compile(r'#([A-Za-z_]\w*)(?:\.([A-Za-z_]\w*))?')
RE_PLC = re.compile(r'%([IQM])([BWD]?)(\d+)(?:\.(\d+))?', re.IGNORECASE)
RE_CALL_QUOTED = re.compile(r'"([A-Za-z_]\w*)"\s*\(')
RE_CALL_INST = re.compile(r'#([A-Za-z_]\w*)\s*\(')
RE_CALL_DB_MEMBER = re.compile(r'"([A-Za-z_]\w*)"\s*\.\s*([A-Za-z_]\w*)\s*\(')
RE_ASSIGN = re.compile(
    r'(?:"[A-Za-z_]\w*"\s*\.\s*[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*'
    r'|#[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?|%[IQM][BWD]?\d+(?:\.\d+)?)\s*:=',
    re.IGNORECASE)
RE_OUTPUT = re.compile(
    r'=>\s*("[A-Za-z_]\w*"\s*\.\s*[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*'
    r'|#[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?|%[IQM][BWD]?\d+(?:\.\d+)?)',
    re.IGNORECASE)
RE_CASE = re.compile(r'\bCASE\s+([^;\n]+?)\s+OF\b', re.IGNORECASE)
RE_LABEL = re.compile(r'^\s*([0-9A-Za-z_#."]+(?:\s*,\s*[0-9A-Za-z_#."]+)*)\s*:(?![ \t]*=)')


def read_text(p: Path) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return p.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return p.read_text(encoding='utf-8', errors='replace')


def strip_comments(text: str) -> str:
    text = re.sub(r'\(\*.*?\*\)', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.DOTALL)
    out = []
    in_block = False
    for line in text.split('\n'):
        # 简易处理 /* ... */（SCL 常用 // 与 (* *)；此处兼容一下）
        if in_block:
            if '*/' in line:
                line = line.split('*/', 1)[1]
                in_block = False
            else:
                out.append('')
                continue
        while '/*' in line:
            pre, rest = line.split('/*', 1)
            if '*/' in rest:
                line = pre + rest.split('*/', 1)[1]
            else:
                line = pre
                in_block = True
                break
        in_str = False
        cut = None
        for i, ch in enumerate(line):
            if ch == "'":
                in_str = not in_str
            elif not in_str and line.startswith('//', i):
                cut = i
                break
        out.append(line[:cut] if cut is not None else line)
    return '\n'.join(out)


def line_no(text: str, pos: int) -> int:
    return text.count('\n', 0, pos) + 1


def norm_name(s: str) -> str:
    return s.strip().strip('"').lower()


def norm_symbol(raw: str) -> str:
    s = re.sub(r'\s+', '', raw)
    if s.startswith('#'):
        return '#' + s[1:].split('.')[0].lower()
    if s.startswith('"'):
        # "DB".A.B -> DB.A.B
        s = re.sub(r'^"([^"]+)"', r'\1', s)
        return s.lower()
    if s.startswith('%'):
        return s.upper()
    return s.lower()


def parse_vars(body: str, body_start_line: int) -> list[dict]:
    out = []
    for m in RE_VAR_SECTION.finditer(body):
        section = re.sub(r'\s+', ' ', m.group(1).upper())
        start_line = body_start_line + body[:m.start(2)].count('\n')
        for fm in RE_FIELD.finditer(m.group(2)):
            line = start_line + m.group(2)[:fm.start()].count('\n')
            out.append({
                'name': fm.group(1), 'type': fm.group(2).strip(),
                'init': (fm.group(3) or '').strip(), 'section': section,
                'line': line,
            })
    return out


def iter_statements(line: str):
    """行内按分号拆语句；没有分号返回整行。"""
    parts = line.split(';')
    return [p for p in parts if p.strip()] or ([line] if line.strip() else [])


class Project:
    def __init__(self, root: Path):
        self.root = root
        self.files: dict[str, str] = {}
        self.raw_files: dict[str, str] = {}
        self.blocks: dict[str, dict] = {}   # lower name -> block
        self.dbs: dict[str, dict] = {}      # lower db name -> {name, fields, file, line, optimized}
        self.udts: dict[str, dict] = {}
        self.instance_owner: dict[str, str] = {}  # lower inst -> block display
        self.global_defs: dict[str, dict] = {}    # lower "db.field" -> info
        self.calls: list[dict] = []
        self.callers: dict[str, list[dict]] = defaultdict(list)
        self.callees: dict[str, list[dict]] = defaultdict(list)
        self.occ: list[dict] = []
        self.symbols: dict[str, dict] = {}  # lower canonical -> {display, scope, reads, writes, ...}
        self.state_machines: list[dict] = []
        self._load()
        self._parse_blocks()
        self._parse_dbs_udts()
        self._resolve_calls()
        self._collect_accesses()
        self._analyze_state_machines()

    # ---------------------------------------------------------------- 载入
    def _load(self):
        if self.root.is_file():
            paths = [self.root]
        else:
            paths = sorted(p for p in self.root.rglob('*')
                           if p.is_file() and p.suffix.lower() in SRC_SUFFIX)
        for p in paths:
            if p.suffix.lower() == '.db':
                try:
                    t = read_text(p)
                except OSError:
                    continue
                if not re.search(r'^\s*DATA_BLOCK\b', t, re.M):
                    continue
            else:
                try:
                    t = read_text(p)
                except OSError:
                    continue
            rel = p.name if self.root.is_file() else str(p.relative_to(self.root))
            self.raw_files[rel] = t
            self.files[rel] = strip_comments(t)

    # ---------------------------------------------------------------- 块
    def _parse_blocks(self):
        for rel, code in self.files.items():
            # 实例 DB 声明注释在剥离注释前
            for m in RE_INST_DECL.finditer(self.raw_files[rel]):
                self.instance_owner[norm_name(m.group(1))] = m.group(2)
            pos = 0
            while True:
                m = RE_BLOCK.search(code, pos)
                if not m:
                    break
                kind = m.group(1)
                name = (m.group(2) or m.group(3)).strip()
                endm = RE_END[kind].search(code, m.end())
                if not endm:
                    pos = m.end()
                    continue
                body_start = m.end()
                body = code[body_start:endm.start()]
                start_line = line_no(code, m.start())
                body_line = line_no(code, body_start)
                blk = {
                    'name': name, 'kind': kind, 'file': rel,
                    'line': start_line, 'end_line': line_no(code, endm.start()),
                    'body': body, 'body_line': body_line,
                    'vars': parse_vars(body, body_line),
                    'calls': [], 'reads': [], 'writes': [],
                }
                self.blocks.setdefault(norm_name(name), blk)
                pos = endm.end()
            # 实例 DB 也有 owner（DATA_BLOCK "DB_Dev" "FB_DeviceCycle"）
            for dm in RE_DB.finditer(code):
                inst_of = dm.group(3)
                if inst_of:
                    self.instance_owner[norm_name(dm.group(1) or dm.group(2))] = inst_of

    # ---------------------------------------------------------------- DB/UDT
    def _parse_dbs_udts(self):
        for rel, code in self.files.items():
            for m in RE_DB.finditer(code):
                name = (m.group(1) or m.group(2)).strip()
                body = m.group(4)
                start_line = line_no(code, m.start())
                opt = re.search(r"S7_Optimized_Access\s*:=\s*'?(TRUE|FALSE)'?", body, re.I)
                fields = []
                decl = re.search(r'^\s*STRUCT\b(.*?)^\s*END_STRUCT', body, re.M | re.S)
                if not decl:
                    decl = re.search(r'^\s*VAR\b(.*?)^\s*END_VAR', body, re.M | re.S)
                if decl and not m.group(3):
                    for fm in RE_FIELD.finditer(decl.group(1)):
                        fields.append({'name': fm.group(1), 'type': fm.group(2).strip(),
                                       'line': start_line + body[:decl.start(1)].count('\n')
                                               + decl.group(1)[:fm.start()].count('\n')})
                self.dbs[norm_name(name)] = {
                    'name': name, 'fields': fields, 'file': rel, 'line': start_line,
                    'instance_of': m.group(3),
                    'optimized': (opt.group(1).upper() if opt else None),
                }
                for f in fields:
                    key = norm_name(f'{name}.{f["name"]}')
                    self.global_defs[key] = {
                        'display': f'{name}.{f["name"]}', 'kind': 'db', 'db': name,
                        'member': f['name'], 'type': f['type'], 'file': rel,
                        'line': f['line'],
                    }
            for m in RE_UDT.finditer(code):
                name = (m.group(1) or m.group(2)).strip()
                body = m.group(3)
                decl = re.search(r'^\s*STRUCT\b(.*?)^\s*END_STRUCT', body, re.M | re.S)
                fields = []
                if decl:
                    for fm in RE_FIELD.finditer(decl.group(1)):
                        fields.append({'name': fm.group(1), 'type': fm.group(2).strip()})
                self.udts[norm_name(name)] = {'name': name, 'fields': fields,
                                               'file': rel, 'line': line_no(code, m.start())}

    # ---------------------------------------------------------------- 调用
    def _resolve_calls(self):
        block_names = {k: v['name'] for k, v in self.blocks.items()}
        for key, blk in self.blocks.items():
            body = blk['body']
            body_line = blk['body_line']
            local_types = {v['name'].lower(): v['type'].strip().strip('"')
                           for v in blk['vars']}
            seen_lines: dict[tuple, int] = {}
            # quoted calls
            for m in RE_CALL_QUOTED.finditer(body):
                raw = m.group(1)
                k = norm_name(raw)
                target = None
                if k in block_names:
                    target = block_names[k]
                elif k in self.dbs:
                    db = self.dbs[k]
                    owner = db.get('instance_of')
                    if not owner and k in self.instance_owner:
                        owner = self.instance_owner[k]
                    if owner:
                        target = block_names.get(norm_name(owner), owner)
                if target:
                    ln = body_line + body[:m.start()].count('\n')
                    # 同行同一个调用只记一次（RE_CALL_QUOTED 可能匹配到其他上下文，但行号足够）
                    sig = (target.lower(), ln)
                    if sig not in seen_lines:
                        seen_lines[sig] = ln
                        self._add_call(blk, target, ln, raw)
            # 实例调用 #inst(...)
            for m in RE_CALL_INST.finditer(body):
                inst = m.group(1)
                ty = local_types.get(inst.lower(), '')
                if ty and norm_name(ty) in block_names:
                    target = block_names[norm_name(ty)]
                    ln = body_line + body[:m.start()].count('\n')
                    sig = (target.lower(), ln)
                    if sig not in seen_lines:
                        seen_lines[sig] = ln
                        self._add_call(blk, target, ln, '#' + inst)
            # DB 成员多重背景实例调用："DB_Dev".M01(...) -> DB_Dev.M01 类型 FB_Motor
            for m in RE_CALL_DB_MEMBER.finditer(body):
                db_name, member = m.group(1), m.group(2)
                db = self.dbs.get(norm_name(db_name))
                if not db:
                    continue
                ftype = None
                for f in db.get('fields', []):
                    if f['name'].lower() == member.lower():
                        ftype = f.get('type', '')
                        break
                if not ftype:
                    continue
                ftype = ftype.strip().strip('"')
                base = re.sub(r'\s*\[.*$', '', ftype).strip()
                if norm_name(base) in block_names:
                    target = block_names[norm_name(base)]
                    ln = body_line + body[:m.start()].count('\n')
                    sig = (target.lower(), ln)
                    if sig not in seen_lines:
                        seen_lines[sig] = ln
                        self._add_call(blk, target, ln, f'"{db_name}".{member}')
        # 按调用行去重
        uniq = {}
        for c in self.calls:
            key = (c['caller'].lower(), c['callee'].lower(), c['line'], c['raw'])
            uniq.setdefault(key, c)
        self.calls = sorted(uniq.values(), key=lambda x: (x['caller'].lower(), x['line'], x['callee'].lower()))
        self.callers = defaultdict(list)
        self.callees = defaultdict(list)
        for c in self.calls:
            self.callers[c['callee'].lower()].append(c)
            self.callees[c['caller'].lower()].append(c)

    def _add_call(self, blk, target, ln, raw):
        if norm_name(blk['name']) == norm_name(target):
            # 递归调用也记录（impact 会用到），但调用图里标出
            pass
        c = {'caller': blk['name'], 'callee': target, 'line': ln,
             'file': blk['file'], 'raw': raw}
        blk['calls'].append(c)
        self.calls.append(c)

    # ---------------------------------------------------------------- 访问
    def _collect_accesses(self):
        for key, blk in self.blocks.items():
            body = blk['body']
            body_line = blk['body_line']
            for li, line in enumerate(body.split('\n')):
                ln = body_line + li
                if not line.strip():
                    continue
                # 语句级写目标：赋值左侧 + => 输出
                write_spans: list[tuple[int, int, str]] = []
                for st in iter_statements(line):
                    sm = re.search(re.escape(st), line)
                    base = sm.start() if sm else 0
                    for am in RE_ASSIGN.finditer(st):
                        lhs = am.group(0)[:-2].strip()
                        write_spans.append((base + am.start(), base + am.end(), lhs))
                    for om in RE_OUTPUT.finditer(st):
                        write_spans.append((base + om.start(), base + om.end(), om.group(1)))
                # 找所有符号出现位置
                found: list[tuple[int, int, str, str]] = []  # start,end,raw,scope
                for m in RE_GLOBAL.finditer(line):
                    raw = m.group(0)
                    db = m.group(1)
                    # 排除作为块名的引号引用（不是 DB 成员）
                    if norm_name(db) in self.blocks and norm_name(db) not in self.dbs:
                        continue
                    found.append((m.start(), m.end(), raw, 'global'))
                for m in RE_LOCAL.finditer(line):
                    raw = m.group(0)
                    found.append((m.start(), m.end(), raw, 'local'))
                for m in RE_PLC.finditer(line):
                    found.append((m.start(), m.end(), m.group(0), 'plc'))
                # 同一位置区间去重（#local 不会与 global 重叠）
                for start, end, raw, scope in found:
                    canon = norm_symbol(raw)
                    if scope == 'global':
                        canon = norm_symbol(raw)
                        display = canon.replace('.', '.')
                        # 规范显示：保留 DB 名与原大小写：从 raw 提取
                        dm = re.match(r'"([^"]+)"\s*\.\s*(.+)', raw)
                        display = f'{dm.group(1)}.{re.sub(r"\\s+", "", dm.group(2))}' if dm else raw
                    elif scope == 'plc':
                        display = raw.upper()
                    else:
                        display = raw.split('.')[0]
                    is_write = any(s <= start < e for s, e, _ in write_spans)
                    # 若同一符号在同一行既是写目标又在 RHS 出现，后续出现会作为 read 单独记
                    is_read = not is_write
                    if is_write:
                        # 自身同时出现在 RHS（x := x + 1）由 RHS 的出现单独记 read
                        pass
                    occ = {
                        'symbol': canon, 'display': display, 'scope': scope,
                        'block': blk['name'], 'file': blk['file'], 'line': ln,
                        'raw': raw, 'read': is_read, 'write': is_write,
                    }
                    self.occ.append(occ)
                    if is_write:
                        blk['writes'].append(occ)
                    else:
                        blk['reads'].append(occ)

        # 汇总符号
        for o in self.occ:
            s = self.symbols.setdefault(o['symbol'], {
                'symbol': o['symbol'], 'display': o['display'], 'scope': o['scope'],
                'reads': 0, 'writes': 0, 'occurrences': [],
            })
            # 显示优先用有 DB/成员原始大小写的版本（去掉 #）
            if o['scope'] != 'local' and ('?' in s['display'] or s['display'].startswith('#')):
                s['display'] = o['display']
            s['reads' if o['read'] else 'writes'] += 1
            s['occurrences'].append({
                'block': o['block'], 'file': o['file'], 'line': o['line'],
                'read': o['read'], 'write': o['write'],
            })
        # 补充只声明未访问的 DB 字段到 defs（不创建 symbol 访问）
        for o in self.occ:
            if o['scope'] == 'global':
                base = o['symbol'].split('.', 1)
                # 若使用了嵌套成员，顶层字段也视为被引用（unused 判定按字段名）
                if base[0] in self.dbs:
                    pass

    # ---------------------------------------------------------------- 状态机
    def _analyze_state_machines(self):
        for key, blk in self.blocks.items():
            lines = blk['body'].split('\n')
            body_line = blk['body_line']
            for idx, line in enumerate(lines):
                m = RE_CASE.search(line)
                if not m:
                    continue
                sel_raw = m.group(1).strip()
                sel_norm = norm_symbol(sel_raw)
                # 找匹配 END_CASE
                depth = 0
                end_idx = None
                for j in range(idx, len(lines)):
                    depth += len(re.findall(r'\bCASE\b', lines[j], re.I))
                    depth -= len(re.findall(r'\bEND_CASE\b', lines[j], re.I))
                    if j > idx and depth <= 0:
                        end_idx = j
                        break
                if end_idx is None:
                    continue
                body_lines = lines[idx + 1:end_idx]
                sm = self._parse_case(blk, sel_raw, sel_norm, body_lines,
                                      body_line + idx + 1, body_line + idx, body_line, line)
                if sm is not None:
                    self.state_machines.append(sm)

    def _const_value(self, blk, expr: str):
        e = expr.strip().strip('#')
        # 局部常量
        for v in blk['vars']:
            if v['section'] == 'VAR CONSTANT' and v['name'].lower() == e.split('.')[-1].lower() \
                    and v['init']:
                return v['init'].strip()
        mm = re.match(r'^(?:16#([0-9A-Fa-f]+)|(\d+))$', e)
        if mm:
            return str(int(mm.group(1), 16) if mm.group(1) else int(mm.group(2)))
        return None

    def _parse_case(self, blk, sel_raw, sel_norm, body_lines, first_body_line,
                    case_line, block_body_line, case_header):
        # 分支：label 行在 CASE 相对深度 0
        branches: list[dict] = []
        depth = 0
        cur = None
        for i, line in enumerate(body_lines):
            ln = first_body_line + i
            inc = len(re.findall(r'\b(IF|FOR|WHILE|CASE|REPEAT|REGION)\b', line, re.I))
            dec = len(re.findall(r'\bEND_(?:IF|FOR|WHILE|CASE|REPEAT|REGION)\b', line, re.I))
            if depth == 0:
                lm = RE_LABEL.match(line)
                if lm:
                    label = lm.group(1).strip()
                    cur = {'label': label, 'line': ln, 'lines': []}
                    branches.append(cur)
                    rest = line[lm.end():]
                    if rest.strip():
                        cur['lines'].append((ln, rest))
                    depth += inc - dec
                    continue
            if cur is not None:
                cur['lines'].append((ln, line))
            depth += inc - dec
        # 如果没有 label 分支，不是状态机
        real = [b for b in branches if b['label'].upper() != 'ELSE']
        if not real:
            return None

        def canon_state(label: str) -> str:
            label = label.strip()
            mm = re.match(r'^(?:16#([0-9A-Fa-f]+)|(\d+))$', label)
            if mm:
                return str(int(mm.group(1), 16) if mm.group(1) else int(mm.group(2)))
            return label.replace('"', '').strip()

        states = []
        for b in real:
            for part in b['label'].split(','):
                s = canon_state(part)
                if s and s not in states:
                    states.append(s)
        transitions = []
        branch_has_exit = {}
        else_targets = []
        # 找赋值到 selector 的语句（可能跨行/同一行多个）
        sel_assign = re.compile(re.escape(sel_raw).replace(r'\#', r'#') + r'\s*:=\s*([^;]+);')
        sel_assign_loose = re.compile(
            (r'#[A-Za-z_]\w*' if sel_norm.startswith('#') else r'"[^"]+"\s*\.\s*[A-Za-z_]\w*')
            + r'\s*:=\s*([^;]+);')
        for b in branches:
            st = canon_state(b['label']) if b['label'].upper() != 'ELSE' else None
            targets = []
            last_if = ''
            joined = '\n'.join(text for _, text in b['lines'])
            for ln, text in b['lines']:
                if re.search(r'\bIF\b.*\bTHEN\b', text, re.I):
                    last_if = re.sub(r'\s+', ' ', text.strip())[:70]
                # 收集赋值目标（支持一行多个语句）
                for stmt in iter_statements(text):
                    am = re.search(r'(?:#\w+|"[^"]+"\s*\.\s*[\w.]+)\s*:=\s*([^;]+)', stmt)
                    if not am:
                        continue
                    lhs = am.group(0).split(':=', 1)[0].strip()
                    if norm_symbol(lhs) != sel_norm:
                        continue
                    rhs = am.group(1).strip()
                    # 只在 RHS 是简单值/常量时当作状态转移目标；复杂表达式跳过
                    val = self._const_value(blk, rhs.split()[0] if rhs.split() else rhs)
                    if val is None:
                        if re.match(r'^(?:#\w+|\w+)$', rhs):
                            val = rhs.strip()
                        else:
                            val = rhs[:30]
                    cond = last_if if last_if else ''
                    targets.append((val, ln, cond))
            has_return = bool(re.search(r'\bRETURN\b', joined, re.I))
            if st is None:
                else_targets.extend(t[0] for t in targets)
            else:
                branch_has_exit[st] = bool(targets) or has_return
                for val, ln, cond in targets:
                    transitions.append({'from': st, 'to': val, 'line': ln,
                                        'condition': cond})
        # 初始状态：块中 CASE 之外（或声明初值）
        init_candidates = []
        for v in blk['vars']:
            if norm_symbol('#' + v['name']) == sel_norm and v['init']:
                val = self._const_value(blk, v['init'])
                if val:
                    init_candidates.append((0, val))
        blk_lines = blk['body'].split('\n')
        case_rel = case_line - block_body_line
        for i, line in enumerate(blk_lines):
            if i == case_rel:
                # CASE 行本身不取
                continue
            # 跳过 CASE 区域内的行
            if case_rel <= i <= case_rel + len(body_lines) + 1:
                continue
            for stmt in iter_statements(line):
                am = re.search(r'(?:#\w+|"[^"]+"\s*\.\s*[\w.]+)\s*:=\s*([^;]+)', stmt)
                if am and norm_symbol(am.group(0).split(':=', 1)[0]) == sel_norm:
                    val = self._const_value(blk, am.group(1).strip())
                    if val is not None:
                        init_candidates.append((block_body_line + i, val))
        init = None
        if init_candidates:
            init = sorted(init_candidates)[0][1]
        # 死端/未定义/不可达
        findings = []
        no_exit = [s for s in states if not branch_has_exit.get(s, False)]
        for s in no_exit:
            findings.append({'type': 'noExit', 'state': s,
                             'message': f'状态 {s} 的 CASE 分支里没有给状态变量赋新值，也不是 RETURN —— 可能出不去'})
        undefined = sorted({t['to'] for t in transitions
                            if t['to'] not in states and t['to'] != 'ELSE'})
        for u in undefined:
            findings.append({'type': 'undefinedState', 'state': u,
                             'message': f'转移目标 {u} 不在 CASE 分支标签里（拼写错误或漏写分支）'})
        if init is None:
            findings.append({'type': 'noEntry', 'state': '',
                             'message': '未在 CASE 外找到给状态变量赋初值的语句，入口状态未知'})
        else:
            if init not in states:
                findings.append({'type': 'undefinedState', 'state': init,
                                 'message': f'初始状态 {init} 不在 CASE 分支标签里'})
            reached = {init}
            changed = True
            while changed:
                changed = False
                for t in transitions:
                    if t['from'] in reached and t['to'] not in reached:
                        reached.add(t['to'])
                        changed = True
            for s in states:
                if s not in reached:
                    findings.append({'type': 'unreachableState', 'state': s,
                                     'message': f'状态 {s} 从初始状态 {init} 不可达（或缺少静态可判定的入口）'})
        return {
            'block': blk['name'], 'file': blk['file'], 'line': case_line,
            'selector': sel_raw, 'entry': init, 'states': states,
            'transitions': transitions, 'elseTargets': sorted(set(else_targets)),
            'findings': findings,
            'mermaid': mermaid_state(init, states, transitions),
        }

    # ---------------------------------------------------------------- 查询辅助
    def display_block(self, name: str) -> str:
        b = self.blocks.get(norm_name(name))
        return b['name'] if b else name

    def find_symbols(self, query: str) -> list[dict]:
        q = norm_symbol(query)
        if q.startswith('#'):
            return [s for k, s in self.symbols.items() if k == q]
        exact = [s for k, s in self.symbols.items() if k == q]
        if exact:
            return exact
        # 允许 DB_IO.M01Cmd 或 "DB_IO".M01Cmd；也允许只写成员名（唯一时）
        return [s for k, s in self.symbols.items() if k.endswith('.' + q) or k.split('.')[-1] == q]


def mermaid_state(init, states, transitions) -> str:
    def sid(s):
        return 'S_' + re.sub(r'[^0-9A-Za-z_\u4e00-\u9fff]', '_', str(s))
    lines = ['stateDiagram-v2']
    if init:
        lines.append(f'    [*] --> {sid(init)}')
    seen = set()
    for t in transitions:
        a, b = sid(t['from']), sid(t['to'])
        if (a, b) in seen:
            continue
        seen.add((a, b))
        lbl = (t.get('condition') or '').replace('\n', ' ').replace(':', '：')[:40]
        lines.append(f'    {a} --> {b}' + (f': {lbl}' if lbl else ''))
    for s in states:
        if s != init and not any(t['to'] == s for t in transitions):
            lines.append(f'    {sid(s)}')
    return '\n'.join(lines)


def block_depths_calls(proj: Project):
    return proj.callers, proj.callees


def find_paths(proj: Project, src: str, dst: str, max_depth=12):
    s, d = norm_name(src), norm_name(dst)
    results = []

    def dfs(cur, path, seen):
        if len(path) > max_depth:
            return
        if cur == d:
            results.append(list(path))
            return
        for c in proj.callees.get(cur, []):
            nxt = norm_name(c['callee'])
            if nxt in seen:
                continue
            seen.add(nxt)
            path.append(c)
            dfs(nxt, path, seen)
            path.pop()
            seen.remove(nxt)

    dfs(s, [], {s})
    return results


def transitive_callers(proj: Project, block: str):
    start = norm_name(block)
    seen, order = set(), []
    stack = [start]
    while stack:
        cur = stack.pop()
        for c in proj.callers.get(cur, []):
            p = norm_name(c['caller'])
            if p not in seen:
                seen.add(p)
                order.append(proj.blocks.get(p, {}).get('name', c['caller']))
                stack.append(p)
    return sorted(set(order), key=str.lower)


def transitive_callees(proj: Project, block: str):
    start = norm_name(block)
    seen, order = set(), []
    stack = [start]
    while stack:
        cur = stack.pop()
        for c in proj.callees.get(cur, []):
            nxt = norm_name(c['callee'])
            if nxt not in seen:
                seen.add(nxt)
                order.append({'block': proj.blocks.get(nxt, {}).get('name', c['callee']),
                              'via': proj.blocks.get(cur, {}).get('name', cur),
                              'line': c['line']})
                stack.append(nxt)
    return order


def build_report(proj: Project) -> dict:
    # summary
    kinds = defaultdict(int)
    for b in proj.blocks.values():
        kinds[b['kind']] += 1
    unreachable = sorted(
        [b['name'] for k, b in proj.blocks.items()
         if b['kind'] != 'ORGANIZATION_BLOCK' and not proj.callers.get(k)],
        key=str.lower)
    write_only, read_only, unused_defs = [], [], []
    for k, s in sorted(proj.symbols.items()):
        if s['scope'] not in ('global', 'plc'):
            continue
        if s['writes'] > 0 and s['reads'] == 0:
            write_only.append({'symbol': s['display'], 'writes': s['writes']})
        if s['reads'] > 0 and s['writes'] == 0:
            read_only.append({'symbol': s['display'], 'reads': s['reads']})
    # DB 字段未引用
    for dk, db in proj.dbs.items():
        if db.get('instance_of'):
            continue
        for f in db['fields']:
            full = norm_name(f'{db["name"]}.{f["name"]}')
            refs = [s for k, s in proj.symbols.items()
                    if k == full or k.startswith(full + '.')]
            if not refs:
                unused_defs.append({'kind': 'dbField', 'name': f'{db["name"]}.{f["name"]}',
                                    'file': db['file'], 'line': f.get('line', 0)})
    # 局部变量未使用
    for bk, blk in proj.blocks.items():
        names_used = {m.group(1).lower() for m in RE_LOCAL.finditer(blk['body'])}
        for v in blk['vars']:
            if v['name'].lower() not in names_used:
                unused_defs.append({'kind': 'localVar', 'name': f'{blk["name"]}.#{v["name"]}',
                                    'file': blk['file'], 'line': v['line']})
    # 符号访问汇总
    blocks_access = {}
    for bk, blk in proj.blocks.items():
        rd = defaultdict(int)
        wr = defaultdict(int)
        for o in blk['reads']:
            rd[o['display']] += 1
        for o in blk['writes']:
            wr[o['display']] += 1
        blocks_access[blk['name']] = {
            'reads': dict(sorted(rd.items())),
            'writes': dict(sorted(wr.items())),
        }
    state_machines = []
    for sm in proj.state_machines:
        state_machines.append(sm)
    return {
        'root': str(proj.root),
        'stats': {
            'files': len(proj.files), 'blocks': len(proj.blocks),
            'kinds': dict(kinds), 'dbs': len(proj.dbs), 'udts': len(proj.udts),
            'calls': len(proj.calls), 'symbols': len(proj.symbols),
        },
        'blocks': [
            {'name': b['name'], 'kind': b['kind'], 'file': b['file'],
             'line': b['line'], 'calls': sorted({c['callee'] for c in b['calls']})}
            for b in sorted(proj.blocks.values(), key=lambda x: x['name'].lower())
        ],
        'calls': proj.calls,
        'unreachable': unreachable,
        'writeOnly': write_only,
        'readOnlyUnwritten': read_only,
        'unusedDefinitions': unused_defs,
        'accesses': blocks_access,
        'stateMachines': state_machines,
        'symbols': {k: {kk: vv for kk, vv in v.items() if kk != 'occurrences'}
                    for k, v in proj.symbols.items()},
    }


def fmt_block_list(proj: Project, names):
    return ', '.join(proj.blocks.get(norm_name(n), {}).get('name', n) for n in names)


def render_all(proj: Project, rep: dict, action: str = 'all') -> tuple[str, dict]:
    L = []
    data = {}

    def head(t):
        L.append('')
        L.append('## ' + t)
        L.append('')

    st = rep['stats']
    if action in ('all', 'summary'):
        L.append('# 离线程序关系与因果分析报告')
        L.append('')
        L.append(f'- 目录：`{rep["root"]}`')
        L.append(f'- 文件 {st["files"]} 个 | 块 {st["blocks"]} 个（' +
                 '、'.join(f'{k} {v}' for k, v in sorted(st['kinds'].items())) +
                 f'）| DB {st["dbs"]} 个 | UDT {st["udts"]} 个')
        L.append(f'- 调用边 {st["calls"]} 条 | 符号 {st["symbols"]} 个')
        L.append('')
        L.append('> 边界：本报告是源文本静态分析，不连 TIA；间接寻址/宏/未知外部调用不进入调用图。')
        data['summary'] = st
        data['blocks'] = rep['blocks']
        data['calls'] = rep['calls']
    if action in ('all', 'blocks') or action == 'summary':
        head('块与调用')
        for b in rep['blocks']:
            cal = ', '.join(b['calls']) if b['calls'] else '（无）'
            L.append(f'- `{b["name"]}` ({b["kind"]}, {b["file"]}:{b["line"]}) → {cal}')
    if action in ('all', 'unreachable'):
        head(f'未被调用的块（unreachable） {len(rep["unreachable"])} 个')
        for n in rep['unreachable']:
            L.append(f'- `{n}`')
        if not rep['unreachable']:
            L.append('（无）')
        L.append('')
        L.append('> OB 组织块不在此列；被 HMI/外部通讯直接访问的块也可能显示为无调用者，需人工确认。')
        data['unreachable'] = rep['unreachable']
    if action in ('all', 'writeOnly'):
        head(f'只写不读的全局符号（writeOnly） {len(rep["writeOnly"])} 个')
        for x in rep['writeOnly']:
            L.append(f'- `{x["symbol"]}`（写 {x["writes"]} 次）')
        if not rep['writeOnly']:
            L.append('（无）')
        data['writeOnly'] = rep['writeOnly']
    if action in ('all', 'readOnlyUnwritten'):
        head(f'只读不写的全局符号（readOnlyUnwritten） {len(rep["readOnlyUnwritten"])} 个')
        for x in rep['readOnlyUnwritten']:
            L.append(f'- `{x["symbol"]}`（读 {x["reads"]} 次）')
        if not rep['readOnlyUnwritten']:
            L.append('（无）')
        L.append('')
        L.append('> 注意：%I 输入区本来就只读（由硬件写）；也可能由 HMI/外部通讯写入 DB，需人工确认。')
        data['readOnlyUnwritten'] = rep['readOnlyUnwritten']
    if action in ('all', 'unusedDefinitions'):
        head(f'未使用定义（unusedDefinitions） {len(rep["unusedDefinitions"])} 个')
        for x in rep['unusedDefinitions']:
            L.append(f'- `{x["name"]}`（{x["kind"]}，{x["file"]}:{x["line"]}）')
        if not rep['unusedDefinitions']:
            L.append('（无）')
        data['unusedDefinitions'] = rep['unusedDefinitions']
    if action in ('all', 'accesses'):
        head('各块读写符号（accesses）')
        for bn, acc in rep['accesses'].items():
            if not acc['reads'] and not acc['writes']:
                continue
            L.append(f'### {bn}')
            if acc['reads']:
                L.append('- 读：' + '、'.join(f'`{k}`×{v}' for k, v in acc['reads'].items()))
            if acc['writes']:
                L.append('- 写：' + '、'.join(f'`{k}`×{v}' for k, v in acc['writes'].items()))
            L.append('')
        data['accesses'] = rep['accesses']
    if action in ('all', 'stateMachines'):
        head(f'CASE 状态机（stateMachines） {len(rep["stateMachines"])} 个')
        if not rep['stateMachines']:
            L.append('（未发现 CASE 状态机）')
        for sm in rep['stateMachines']:
            L.append(f'### {sm["block"]}  ·  选择器 `{sm["selector"]}`  '
                     f'（{sm["file"]}:{sm["line"]}）')
            L.append('')
            L.append(f'- 入口：{sm["entry"] or "未知"}')
            L.append(f'- 状态：{", ".join(sm["states"])}')
            L.append(f'- 转移：{len(sm["transitions"])} 条')
            if sm['elseTargets']:
                L.append(f'- ELSE 分支目标：{", ".join(sm["elseTargets"])}')
            if sm['findings']:
                L.append('- 发现：')
                for f in sm['findings']:
                    L.append(f'  - [{f["type"]}] {f["message"]}')
            else:
                L.append('- 发现：无（入口/出口/目标均在静态可判定范围内）')
            L.append('')
            L.append('```mermaid')
            L.append(sm['mermaid'])
            L.append('```')
            L.append('')
        data['stateMachines'] = rep['stateMachines']

    # 单个动作
    if action == 'callers':
        L.append('')
    return '\n'.join(L).strip() + '\n', data


def specific_action(proj: Project, a) -> tuple[int, str, dict]:
    action = a.action
    L = []
    data = {}
    if action == 'callers':
        if not a.block:
            print('--action callers 需要 --block <块名>', file=sys.stderr)
            return 2, '', {}
        blk = proj.display_block(a.block)
        cs = proj.callers.get(norm_name(blk), [])
        L.append(f'# callers({blk})')
        L.append('')
        if not cs:
            L.append('（没有直接调用者）')
        for c in cs:
            L.append(f'- `{c["caller"]}` 调用 `{blk}`（{c["file"]}:{c["line"]}）')
        L.append('')
        L.append('传递调用者：' + (', '.join(transitive_callers(proj, blk)) or '（无）'))
        data = {'block': blk, 'direct': cs,
                'transitive': transitive_callers(proj, blk)}
    elif action == 'callees':
        if not a.block:
            print('--action callees 需要 --block <块名>', file=sys.stderr)
            return 2, '', {}
        blk = proj.display_block(a.block)
        cs = proj.callees.get(norm_name(blk), [])
        L.append(f'# callees({blk})')
        L.append('')
        if not cs:
            L.append('（没有调用其它块）')
        for c in cs:
            L.append(f'- `{blk}` 调用 `{c["callee"]}`（{c["file"]}:{c["line"]}，原文 `{c["raw"]}(`）')
        data = {'block': blk, 'direct': cs,
                'transitive': transitive_callees(proj, blk)}
    elif action == 'callPaths':
        if not a.src or not a.dst:
            print('--action callPaths 需要 --from <块> --to <块>', file=sys.stderr)
            return 2, '', {}
        paths = find_paths(proj, a.src, a.dst)
        L.append(f'# callPaths({a.src} → {a.dst})')
        L.append('')
        if not paths:
            L.append('（无路径；可能没有直接/间接调用关系）')
        for i, p in enumerate(paths[:30], 1):
            seq = [a.src] + [c['callee'] for c in p]
            L.append(f'{i}. ' + ' → '.join(f'`{x}`' for x in seq) +
                     '   (' + ', '.join(f'{c["file"]}:{c["line"]}' for c in p) + ')')
        data = {'from': a.src, 'to': a.dst,
                'paths': [[a.src] + [c['callee'] for c in p] for p in paths]}
    elif action in ('references', 'trace', 'impact'):
        if action in ('references', 'trace') and not a.symbol:
            print(f'--action {action} 需要 --symbol <符号，如 DB_IO.M01Cmd>', file=sys.stderr)
            return 2, '', {}
        if action == 'impact' and not (a.symbol or a.block):
            print('--action impact 需要 --symbol 或 --block', file=sys.stderr)
            return 2, '', {}
        if a.symbol:
            sy = proj.find_symbols(a.symbol)
            L.append(f'# {action}({a.symbol})')
            L.append('')
            if not sy:
                L.append('（没有找到这个符号的读写记录；检查 DB/字段拼写）')
                return 0, '\n'.join(L) + '\n', {'found': False}
            sym = sy[0]
            occ = sorted(sym['occurrences'], key=lambda x: (x['file'], x['line']))
            writers = [o for o in occ if o['write']]
            readers = [o for o in occ if o['read']]
            L.append(f'- 符号：`{sym["display"]}`（读 {sym["reads"]} / 写 {sym["writes"]}）')
            L.append('- 写入位置：')
            for o in writers or [None]:
                L.append(f'  - {o["block"]}（{o["file"]}:{o["line"]}）' if o else '  （无）')
            L.append('- 读取位置：')
            for o in readers or [None]:
                L.append(f'  - {o["block"]}（{o["file"]}:{o["line"]}）' if o else '  （无）')
            if action == 'trace':
                touched = sorted({o['block'] for o in occ})
                L.append('- 相关块的传递调用者（谁可能触发这些读写）：')
                ups = set()
                for b in touched:
                    ups |= set(transitive_callers(proj, b))
                for u in sorted(ups, key=str.lower):
                    L.append(f'  - `{u}`')
                if not ups:
                    L.append('  （无）')
            if action == 'impact':
                touched = sorted({o['block'] for o in occ})
                ups = set()
                for b in touched:
                    ups |= set(transitive_callers(proj, b))
                L.append('- 影响面：')
                L.append('  - 直接读写块：' + (', '.join(f'`{b}`' for b in touched) or '（无）'))
                L.append('  - 间接调用链上的块：' + (', '.join(f'`{b}`' for b in sorted(ups, key=str.lower)) or '（无）'))
            data = {'symbol': sym['display'], 'occurrences': occ,
                    'writers': writers, 'readers': readers}
        else:
            blk = proj.display_block(a.block)
            ups = transitive_callers(proj, blk)
            downs = transitive_callees(proj, blk)
            L.append(f'# impact({blk})')
            L.append('')
            L.append('- 直接调用者：' + (', '.join(f'`{c["caller"]}`' for c in proj.callers.get(norm_name(blk), [])) or '（无）'))
            L.append('- 传递调用者（改这个块会影响谁）：' + (', '.join(f'`{x}`' for x in ups) or '（无）'))
            L.append('- 它调用的块（下游）：' + (', '.join(f'`{x["block"]}`' for x in downs) or '（无）'))
            data = {'block': blk, 'callers': ups, 'callees': downs}
    else:
        print(f'未知 action：{action}', file=sys.stderr)
        return 2, '', {}
    return 0, '\n'.join(L).strip() + '\n', data


def main() -> int:
    ap = argparse.ArgumentParser(description='离线程序关系与因果分析（SCL/DB/UDT）')
    ap.add_argument('path', help='工程目录或单个源文件')
    ap.add_argument('--action', default='all',
                    choices=['all', 'summary', 'blocks', 'callers', 'callees', 'callPaths',
                             'unreachable', 'references', 'accesses', 'writeOnly',
                             'readOnlyUnwritten', 'trace', 'impact', 'unusedDefinitions',
                             'stateMachines'],
                    help='分析动作（默认 all：完整 Markdown 报告）')
    ap.add_argument('--block', help='块名（callers/callees/impact）')
    ap.add_argument('--symbol', help='符号名（references/trace/impact，如 DB_IO.M01Cmd）')
    ap.add_argument('--from', dest='src', help='callPaths 起点块')
    ap.add_argument('--to', dest='dst', help='callPaths 终点块')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--out', metavar='DIR', help='写 refs_report.md / refs.json 到目录')
    a = ap.parse_args()

    p = Path(a.path)
    if not p.exists():
        print(f'路径不存在：{p}', file=sys.stderr)
        return 2
    proj = Project(p)
    if not proj.blocks and not proj.dbs and not proj.udts:
        print('没有识别到任何块/DB/UDT 定义', file=sys.stderr)
        return 2
    rep = build_report(proj)
    if a.action in ('all', 'summary'):
        text, data = render_all(proj, rep, 'all' if a.action == 'all' else 'summary')
        payload = {'root': rep['root'], 'stats': rep['stats'], 'data': data}
    else:
        rc, text, data = specific_action(proj, a)
        if rc:
            return rc
        payload = {'root': rep['root'], 'stats': rep['stats'], 'action': a.action, 'data': data}
    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(text)
    if a.out:
        od = Path(a.out)
        od.mkdir(parents=True, exist_ok=True)
        (od / 'refs_report.md').write_text(text, encoding='utf-8')
        (od / 'refs.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                                      encoding='utf-8')
        print(f'[report] {od / "refs_report.md"}', file=sys.stderr)
        print(f'[report] {od / "refs.json"}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())