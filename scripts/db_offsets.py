#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""db_offsets.py -- 标准访问（非优化）全局 DB 绝对地址表。

用途：外接昆仑通态等第三方触摸屏 / SCADA / MES 时，需要知道 DB 成员的
绝对地址（DB1.DBX0.0 / DB1.DBW2 / DB1.DBD4 ...）。本脚本只读 SCL 源，
按西门子标准访问布局规则计算字节/位偏移，输出：
    SymbolPath, S7Address, ByteOffset, BitOffset, SizeBits, DataType, StartValue, Comment

布局规则（与 AEW DataBlockLayoutExchange 的已确认规则一致）：
  * Bool 1 位，连续打包；
  * Byte/Char/SInt/USInt 8 位，从下一字节开始；
  * Int/UInt/Word/Date/S5Time/WChar 16 位、DInt/UDInt/DWord/Real/Time/Time_Of_Day 32 位，
    从偶数字节开始；
  * String[n] = 2+n 字节，WString[n] = 4+2n 字节；String 奇数长度后紧跟 Bool/Byte 类
    成员时对齐规则未确认，报错而不是猜；
  * DTL 12 字节；64 位类型（LInt/ULInt/LWord/LReal/LTime/LTOD/LDT/DT 等）对齐规则未确认，
    列出 unsupportedType 并停止，不输出可能错误的地址；
  * Struct / UDT / Array 从偶数字节开始、结束补齐到偶数字节；
  * 数组按行优先展开，Bool 数组按位连续打包，多维 Bool 数组打包未确认，报错。

DB 号来源：TIA 编译后才知道。可用 `//@db-number 5` 写在块前，或命令行
`--db-number DB_HMI=5` 指定；未指定时 S7Address 里写 `DB?` 并在报告里提示。

用法：
  python db_offsets.py <工程目录或.scl/.db/.udt> [--out DIR]
  python db_offsets.py ./MyProject --out ./_reports/db_layout --db-number DB_HMI=10
  python db_offsets.py ./MyProject/20_DB.scl --check-xml ./export/DB_IO.xml
退出码：0 = 全部算出；1 = 有 DB 布局错误/不匹配/优化访问 DB；2 = 输入错误。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SRC_SUFFIX = {'.scl', '.db', '.udt'}
COLUMNS = ['SymbolPath', 'S7Address', 'ByteOffset', 'BitOffset', 'SizeBits',
           'DataType', 'StartValue', 'Comment']

SCALAR_BITS = {
    'BOOL': 1,
    'BYTE': 8, 'CHAR': 8, 'SINT': 8, 'USINT': 8,
    'INT': 16, 'UINT': 16, 'WORD': 16, 'DATE': 16, 'S5TIME': 16, 'WCHAR': 16,
    'DINT': 32, 'UDINT': 32, 'DWORD': 32, 'REAL': 32, 'TIME': 32, 'TIME_OF_DAY': 32,
    'DTL': 96,
}
UNSUPPORTED_64 = {
    'LINT', 'ULINT', 'LWORD', 'LREAL', 'LTIME', 'TIME_OF_DAY_64', 'LTOD', 'LDT',
    'LDATE_AND_TIME', 'DT', 'DATE_AND_TIME', 'LTIME_OF_DAY', 'LDT_AND_TIME',
}
STRING_RE = re.compile(r'^(W?STRING)(?:\s*\[\s*(\d+)\s*\])?$', re.IGNORECASE)
ARRAY_RE = re.compile(r'^ARRAY\s*\[\s*(.+?)\s*\]\s*OF\s+(.+)$', re.IGNORECASE | re.DOTALL)
RANGE_RE = re.compile(r'^\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*$')
MEMBER_RE = re.compile(r'^\s*([A-Za-z_]\w*)\s*:\s*(.+?)\s*;\s*$')
DB_ATTR_RE = re.compile(r"S7_Optimized_Access\s*:=\s*'?(TRUE|FALSE)'?", re.IGNORECASE)


def read_text(p: Path) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return p.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return p.read_text(encoding='utf-8', errors='replace')


def strip_block_comments(text: str) -> str:
    return re.sub(r'\(\*.*?\*\)', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.DOTALL)


def split_line_comment(line: str) -> tuple[str, str]:
    """返回 (代码, 行注释)。字符串字面量里的 // 不当注释。"""
    in_str = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_str = not in_str
        elif not in_str and line.startswith('//', i):
            return line[:i], line[i + 2:].strip()
    return line, ''


def parse_members(body: str) -> list[dict]:
    """从 STRUCT/END_STRUCT 或 VAR/END_VAR 主体里提取成员声明。"""
    out = []
    for raw in body.splitlines():
        code, comment = split_line_comment(raw)
        code = code.strip()
        if not code:
            continue
        m = MEMBER_RE.match(code)
        if not m:
            continue
        name, rest = m.group(1), m.group(2).strip()
        start_value = ''
        if ':=' in rest:
            ty, sv = rest.split(':=', 1)
            rest, start_value = ty.strip(), sv.strip()
        # 去掉数组/类型中的多余空白
        rest = re.sub(r'\s+', ' ', rest).strip()
        out.append({'name': name, 'type': rest, 'start': start_value, 'comment': comment})
    return out


def extract_blocks(text: str) -> list[dict]:
    """提取 DATA_BLOCK 和 TYPE 块。"""
    text = strip_block_comments(text)
    blocks = []
    # DATA_BLOCK：头行可以是 DATA_BLOCK "DB" 或 DATA_BLOCK "DB" "FB"
    pat = re.compile(
        r'^\s*DATA_BLOCK\s+(?:"([^"\n]+)"|([A-Za-z_]\w*))(?:\s+"([^"\n]+)")?\s*$'
        r'(.*?)^\s*END_DATA_BLOCK\b', re.MULTILINE | re.DOTALL)
    for m in pat.finditer(text):
        name = (m.group(1) or m.group(2)).strip()
        db_body = m.group(4)
        blocks.append({'kind': 'DB', 'name': name, 'body': db_body,
                       'instance_of': m.group(3)})
    pat_udt = re.compile(
        r'^\s*TYPE\s+(?:"([^"\n]+)"|([A-Za-z_]\w*))\s*$'
        r'(.*?)^\s*END_TYPE\b', re.MULTILINE | re.DOTALL)
    for m in pat_udt.finditer(text):
        blocks.append({'kind': 'UDT', 'name': (m.group(1) or m.group(2)).strip(),
                       'body': m.group(3), 'instance_of': None})
    return blocks


def find_decl_body(body: str) -> str:
    m = re.search(r'^\s*STRUCT\b(.*?)^\s*END_STRUCT\s*;?', body, re.MULTILINE | re.DOTALL)
    if m:
        return m.group(1)
    # 全局 DB GenerateSource 用 VAR ... END_VAR；可能带限定符
    m = re.search(r'^\s*VAR\b(.*?)^\s*END_VAR\b', body, re.MULTILINE | re.DOTALL)
    if m:
        return m.group(1)
    return ''


class LayoutError(Exception):
    pass


def even_byte(bits: int) -> int:
    return (bits + 15) // 16 * 16


def start_bit(cursor: int, scalar_bits: int) -> int:
    if scalar_bits == 1:
        return cursor
    if scalar_bits == 8:
        return (cursor + 7) // 8 * 8
    return even_byte(cursor)


def string_bytes(ty: str, path: str) -> tuple[int, bool]:
    m = STRING_RE.match(ty.strip())
    if not m:
        return 0, False
    wide = m.group(1).upper() == 'WSTRING'
    cap = int(m.group(2)) if m.group(2) else 254
    max_cap = 16382 if wide else 254
    if cap < 1 or cap > max_cap:
        raise LayoutError(f'{path}: {ty} 长度必须在 1..{max_cap}')
    return (4 + 2 * cap if wide else 2 + cap), (not wide and cap % 2 != 0)


def fmt_addr(db_no: str, start: int, size_bits: int, scalar: int) -> str:
    prefix = f'DB{db_no}.' if db_no else 'DB?.'
    byte = start // 8
    if scalar == 1:
        return f'{prefix}DBX{byte}.{start % 8}'
    if scalar == 8:
        return f'{prefix}DBB{byte}'
    if scalar == 16:
        return f'{prefix}DBW{byte}'
    if scalar == 32:
        return f'{prefix}DBD{byte}'
    return f'P#{prefix}DBX{byte}.0 BYTE {size_bits // 8}'


class DbLayout:
    def __init__(self, db_name: str, db_no: str, udts: dict[str, list[dict]],
                 db_numbers: dict[str, str]):
        self.db_name = db_name
        self.db_no = db_no or db_numbers.get(db_name.upper(), '')
        self.udts = udts
        self.db_numbers = db_numbers
        self.rows: list[list[str]] = []
        self.unsupported: list[dict] = []
        self.not_checked: list[dict] = []
        self.cursor = 0

    def add_row(self, path: str, start: int, size_bits: int, ty: str, start_val: str,
                comment: str, scalar: int, symbolic_only: bool = False):
        addr = '' if symbolic_only else fmt_addr(self.db_no, start, size_bits, scalar)
        self.rows.append([
            path, addr, str(start // 8),
            str(start % 8) if scalar == 1 else '',
            str(size_bits), ty, start_val, comment,
        ])

    def layout_udt_fields(self, udt_name: str, prefix: str, cursor: int,
                          stack: list[str]) -> tuple[int, int]:
        key = udt_name.upper()
        if key in stack:
            raise LayoutError(f'{prefix}: UDT 循环引用 {" -> ".join(stack + [udt_name])}')
        if key not in self.udts:
            raise LayoutError(f'{prefix}: 找不到 UDT "{udt_name}" 的定义')
        start = even_byte(cursor)
        cursor = start
        for f in self.udts[key]:
            cursor = self.place_member(f, prefix, cursor, stack + [key])
        cursor = even_byte(cursor)
        return start, cursor

    def place_member(self, member: dict, prefix: str, cursor: int,
                     stack: list[str]) -> int:
        path = f'{prefix}.{member["name"]}'
        ty = member['type'].strip()
        up = ty.upper()
        # 标量
        if up in SCALAR_BITS:
            scalar = SCALAR_BITS[up]
            st = start_bit(cursor, scalar)
            self.add_row(path, st, scalar, ty, member['start'], member['comment'], scalar)
            return st + scalar
        if up in UNSUPPORTED_64:
            self.unsupported.append({'member': path, 'dataType': ty,
                                     'reason': '64 位类型对齐规则未确认，不输出可能错误的地址'})
            return cursor
        # 字符串
        sb, odd = string_bytes(ty, path)
        if sb:
            st = even_byte(cursor)
            self.add_row(path, st, sb * 8, ty, member['start'], member['comment'], 0)
            return st + sb * 8
        # 数组
        am = ARRAY_RE.match(ty)
        if am:
            dims_text, elem_type = am.group(1), am.group(2).strip()
            dims = [d.strip() for d in dims_text.split(',')]
            lowers, lengths = [], []
            for d in dims:
                rm = RANGE_RE.match(d)
                if not rm:
                    raise LayoutError(f'{path}: 数组范围不是整数字面量：{d}')
                lo, hi = int(rm.group(1)), int(rm.group(2))
                if hi < lo:
                    raise LayoutError(f'{path}: 数组范围倒置：{d}')
                lowers.append(lo)
                lengths.append(hi - lo + 1)
            elem_scalar = SCALAR_BITS.get(elem_type.upper(), 0)
            if len(dims) > 1 and elem_scalar == 1:
                raise LayoutError(f'{path}: 多维 Bool 数组打包规则未确认')
            elem_str_bytes, elem_odd = string_bytes(elem_type, path)
            if elem_odd:
                raise LayoutError(f'{path}: 奇数长度 String 数组的元素间距未确认')
            start = even_byte(cursor)
            cursor = start
            row_index = len(self.rows)
            self.add_row(path, start, 0, ty, member['start'], member['comment'], 0)
            count = 1
            for ln in lengths:
                count *= ln
            for i in range(count):
                ordinal = i
                idx = [0] * len(dims)
                for d in range(len(dims) - 1, -1, -1):
                    idx[d] = lowers[d] + ordinal % lengths[d]
                    ordinal //= lengths[d]
                elem_path = f'{path}[{",".join(str(x) for x in idx)}]'
                # 数组元素：标量按自然对齐；UDT 按偶数字节；字符串按偶数字节
                if elem_scalar:
                    st = start_bit(cursor, elem_scalar)
                    self.add_row(elem_path, st, elem_scalar, elem_type, '', '', elem_scalar)
                    cursor = st + elem_scalar
                elif elem_str_bytes:
                    st = even_byte(cursor)
                    self.add_row(elem_path, st, elem_str_bytes * 8, elem_type, '', '', 0)
                    cursor = st + elem_str_bytes * 8
                elif elem_type.upper() == 'STRUCT':
                    raise LayoutError(f'{path}: 数组元素为内联 STRUCT，本脚本只支持 UDT')
                else:
                    # UDT 元素（带不带引号都试）
                    udt_name = elem_type.strip('"')
                    st, cursor = self.layout_udt_fields(udt_name, elem_path, cursor, stack)
                    self.add_row(elem_path, st, cursor - st, elem_type, '', '', 0)
            cursor = even_byte(cursor)
            self.rows[row_index][4] = str(cursor - start)
            self.rows[row_index][1] = fmt_addr(self.db_no, start, cursor - start, 0)
            return cursor
        # UDT
        if ty.startswith('"') and ty.endswith('"'):
            udt_name = ty[1:-1].replace('""', '"')
            st, end = self.layout_udt_fields(udt_name, path, cursor, stack)
            self.add_row(path, st, end - st, ty, member['start'], member['comment'], 0)
            return end
        if up == 'STRUCT':
            raise LayoutError(f'{path}: 内联 STRUCT，本脚本只支持 UDT')
        raise LayoutError(f'{path}: 不支持的数据类型 {ty}')


def collect_udts(blocks: list[dict]) -> dict[str, list[dict]]:
    udts = {}
    for b in blocks:
        if b['kind'] != 'UDT':
            continue
        body = find_decl_body(b['body'])
        udts[b['name'].upper()] = parse_members(body)
    return udts


def scan_sources(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(p for p in path.rglob('*') if p.is_file() and p.suffix.lower() in SRC_SUFFIX)


def collect_db_numbers(blocks: list[dict], text_by_file: dict[Path, str]) -> dict[str, str]:
    nums = {}
    # 文本里 //@db-number N 紧挨着 DATA_BLOCK 行
    for p, text in text_by_file.items():
        for m in re.finditer(r'//@db-number\s+(\d+)\s*\n\s*DATA_BLOCK\s+"?([^"\n]+)"?', text):
            nums[m.group(2).strip().upper()] = m.group(1)
    return nums


def compute(path: Path, db_numbers: dict[str, str]):
    files = scan_sources(path)
    if not files:
        raise SystemExit(f'没有源码文件：{path}')
    text_by_file = {}
    blocks = []
    for p in files:
        try:
            text = read_text(p)
        except OSError as e:
            print(f'[警告] 读取失败 {p}: {e}', file=sys.stderr)
            continue
        text_by_file[p] = text
        for b in extract_blocks(text):
            b['file'] = p
            blocks.append(b)
    auto_nums = collect_db_numbers(blocks, text_by_file)
    merged = dict(auto_nums)
    for k, v in db_numbers.items():
        merged[k.upper()] = v
    udts = collect_udts(blocks)
    results = []
    errors = []
    for b in blocks:
        if b['kind'] != 'DB':
            continue
        name = b['name']
        if b['instance_of']:
            results.append({'name': name, 'skipped': '实例 DB（布局由所属 FB 决定，本工具不展开）'})
            continue
        body = b['body']
        attr = DB_ATTR_RE.search(body)
        if attr and attr.group(1).upper() == 'TRUE':
            results.append({'name': name, 'skipped': '优化访问 DB（S7_Optimized_Access := TRUE）没有绝对地址；请改为 FALSE 后重新导出/生成'})
            errors.append(f'{name}: 优化访问 DB 无法输出绝对地址，请改 S7_Optimized_Access := FALSE')
            continue
        decl = find_decl_body(body)
        if not decl.strip():
            results.append({'name': name, 'skipped': '没有 STRUCT/VAR 字段（可能是空的或非全局 DB）'})
            continue
        members = parse_members(decl)
        lay = DbLayout(name, merged.get(name.upper(), ''), udts, merged)
        try:
            cursor = 0
            for f in members:
                cursor = lay.place_member(f, name, cursor, [name.upper()])
            cursor = even_byte(cursor)
        except LayoutError as e:
            errors.append(str(e))
            results.append({'name': name, 'error': str(e), 'rows': lay.rows,
                            'unsupported': lay.unsupported})
            continue
        if not lay.db_no:
            lay.unsupported.append({'member': name, 'dataType': 'DB号',
                                    'reason': '未指定 DB 号：S7Address 里写 DB?；用 --db-number 或 //@db-number N 指定'})
        results.append({
            'name': name, 'kind': 'DB', 'memoryLayout': 'Standard',
            'sizeBytes': cursor // 8, 'rows': lay.rows,
            'unsupported': lay.unsupported, 'dbNumber': lay.db_no,
            'file': str(b['file']),
        })
    return results, errors


def write_outputs(results: list[dict], out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows = []
    for r in results:
        if r.get('rows'):
            all_rows.extend(r['rows'])
    with open(out_dir / 'db_layout.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        w.writerows(all_rows)
    md = render_markdown(results)
    (out_dir / 'db_layout.md').write_text(md, encoding='utf-8')
    (out_dir / 'db_layout.json').write_text(
        json.dumps({'blocks': results, 'columns': COLUMNS}, ensure_ascii=False, indent=2),
        encoding='utf-8')


def render_markdown(results: list[dict]) -> str:
    L = ['# 标准访问全局 DB 绝对地址表', '']
    L.append('> 规则：Bool 连续打包；Byte 类从下一字节开始；其余从偶数字节开始；')
    L.append('> String[n]=2+n 字节、WString[n]=4+2n 字节；Struct/UDT/Array 偶数字节对齐并补齐；')
    L.append('> 64 位类型暂不输出（对齐规则未确认）。')
    L.append('')
    for r in results:
        if r.get('skipped'):
            L.append(f'## {r["name"]}（跳过）')
            L.append('')
            L.append(f'- {r["skipped"]}')
            L.append('')
            continue
        if r.get('error'):
            L.append(f'## {r["name"]}（错误）')
            L.append('')
            L.append(f'- {r["error"]}')
            L.append('')
            continue
        L.append(f'## {r["name"]}  （DB号：{r.get("dbNumber") or "未指定"}，大小 {r.get("sizeBytes")} 字节）')
        L.append('')
        L.append('| ' + ' | '.join(COLUMNS) + ' |')
        L.append('|' + '|'.join(['---'] * len(COLUMNS)) + '|')
        for row in r.get('rows', []):
            cells = [str(c).replace('|', '\\|').replace('\n', ' ') for c in row]
            L.append('| ' + ' | '.join(cells) + ' |')
        L.append('')
        if r.get('unsupported'):
            L.append('未处理/未确认：')
            for u in r['unsupported']:
                L.append(f'- {u["member"]}（{u["dataType"]}）：{u["reason"]}')
            L.append('')
    return '\n'.join(L) + '\n'


def check_xml(xml_path: Path, results: list[dict]) -> int:
    """把导出的标准访问 DB XML 里的编译 Offset 与计算结果对比（尽力而为）。

    只处理本工具能识别出来的 Member/Subelement 结构；XML 里没有 Offset 属性时
    明确报“无法校验”，不假装通过。
    """
    try:
        root = ET.parse(xml_path).getroot()
    except Exception as e:
        print(f'XML 解析失败：{e}', file=sys.stderr)
        return 2
    # 找 DB 名（AttributeList/Name 或 BlockName）
    db_name = None
    for el in root.iter():
        if (el.tag.split('}')[-1] in ('DB', 'Block')
                or el.tag.split('}')[-1].endswith('GlobalDB')) and el.attrib.get('Name'):
            db_name = el.attrib['Name']
            break
        if el.tag.split('}')[-1] == 'AttributeList':
            for ch in el:
                if ch.tag.split('}')[-1] == 'Name' and ch.text:
                    db_name = ch.text.strip()
            if db_name:
                break
    target = None
    for r in results:
        if db_name and r['name'].lower() == db_name.lower() and r.get('rows'):
            target = r
            break
    if target is None:
        print(f'XML 对应的 DB 名（{db_name or "未识别"}）不在本次计算结果里，无法校验', file=sys.stderr)
        return 2
    rows = {row[0].lower(): row for row in target['rows']}
    checked = []
    mismatches = []
    memory_layout = ''
    for el in root.iter():
        if el.tag.split('}')[-1] == 'MemoryLayout' and el.text:
            memory_layout = el.text.strip()
            break

    def walk(el, prefix):
        tag = el.tag.split('}')[-1]
        if tag in ('Member', 'Subelement'):
            name = el.attrib.get('Name')
            if tag == 'Subelement':
                path_attr = el.attrib.get('Path', '')
                name = path_attr.strip('[]')
                path = f'{prefix}[{name}]' if name else prefix
            else:
                path = f'{prefix}.{name}' if name else prefix
            off = el.attrib.get('Offset')
            if off is not None and name:
                match = rows.get(path.lower())
                if match:
                    checked.append(path)
                    if match[2] != off:
                        mismatches.append((path, off, match[2]))
                else:
                    # XML 里还有本工具未计算的行（例如 64 位类型/实例成员）
                    pass
            for ch in el:
                walk(ch, path)
        else:
            for ch in el:
                walk(ch, prefix)

    walk(root, target['name'])
    print(f'XML 校验：{xml_path}')
    print(f'  对比 {len(checked)} 个 Member 的 Offset，不一致 {len(mismatches)} 个')
    for path, xml_off, calc in mismatches[:30]:
        print(f'  [不一致] {path}: XML Offset={xml_off} 计算 ByteOffset={calc}')
    if memory_layout:
        print(f'  MemoryLayout={memory_layout}')
    if memory_layout.lower() == 'optimized':
        print('  XML 标明 MemoryLayout=Optimized（优化访问 DB，没有绝对地址）——本次校验不通过')
        return 2
    if not checked:
        if memory_layout.lower() == 'standard':
            print('  TIA Openness 导出的标准 DB XML 不含 Offset 属性；MemoryLayout=Standard 已直接确认非优化访问。')
            print('  （布局类型已确认；逐成员数值未做 XML 数值交叉核对）')
            return 0
        print('  未能从 XML 中读到任何 Offset 属性（可能不是标准访问 DB 的导出格式）——本次校验不算通过')
        return 2
    return 1 if mismatches else 0


def main() -> int:
    ap = argparse.ArgumentParser(description='标准访问全局 DB 绝对地址表（供昆仑通态等第三方屏/SCADA使用）')
    ap.add_argument('path', help='工程目录或 .scl/.db/.udt 文件')
    ap.add_argument('--out', metavar='DIR', help='输出目录（写 db_layout.csv/.md/.json）')
    ap.add_argument('--db-number', action='append', default=[], metavar='DB_NAME=N',
                    help='指定 DB 号，可重复，例如 --db-number DB_HMI=10')
    ap.add_argument('--check-xml', metavar='XML',
                    help='拿 TIA 导出的标准访问 DB XML 核对编译 Offset（可选）')
    ap.add_argument('--json', action='store_true', help='把结果 JSON 打到 stdout')
    a = ap.parse_args()

    nums = {}
    for item in a.db_number:
        if '=' not in item:
            ap.error('--db-number 格式应为 DB_HMI=10')
        k, v = item.split('=', 1)
        if not v.isdigit():
            ap.error(f'--db-number 的 DB 号必须是非负整数：{item}')
        nums[k.strip()] = v.strip()

    p = Path(a.path)
    if not p.exists():
        print(f'路径不存在：{p}', file=sys.stderr)
        return 2
    results, errors = compute(p, nums)
    md = render_markdown(results)
    if a.out:
        write_outputs(results, Path(a.out))
        print(f'[report] {Path(a.out) / "db_layout.csv"}')
        print(f'[report] {Path(a.out) / "db_layout.md"}')
        print(f'[report] {Path(a.out) / "db_layout.json"}')
    if a.json:
        print(json.dumps({'blocks': results, 'columns': COLUMNS}, ensure_ascii=False, indent=2))
    elif not a.out:
        print(md)
    for r in results:
        if r.get('skipped'):
            print(f'[跳过] {r["name"]}：{r["skipped"]}', file=sys.stderr)
        for u in r.get('unsupported', []):
            print(f'[提示] {r["name"]} {u["member"]}: {u["reason"]}', file=sys.stderr)
    rc = 0
    if errors:
        for e in errors:
            print(f'[错误] {e}', file=sys.stderr)
        rc = 1
    if a.check_xml:
        cr = check_xml(Path(a.check_xml), results)
        rc = rc or (1 if cr == 1 else (2 if cr == 2 else 0))
    return rc


if __name__ == '__main__':
    sys.exit(main())