#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""io_audit.py -- 把 spec.json 的 IO 点表与 TIA 工程的实际硬件组态逐条比对。

为什么要有这一步：SKILL.md 里一直写着「地址必须和硬件组态一致，这个技能无法替你确认」。
可 Openness 明明读得到模块的起始地址和长度，这句免责声明就是把最贵的人工核对留给了人。

只读。只开工程、读地址、关工程，不写、不存。

用法：
  python io_audit.py --project <副本.ap19> --spec ./spec.json
  python io_audit.py --project <工程> --spec ./spec.json --report D:/reports
  python io_audit.py --from-json io.json --spec ./spec.json     # 离线：拿已导出的地址表比对

判据：有任何「地址不存在」或「类型不匹配」→ 退出码 1。
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 地址写法：I0.0 / Q1.7 / IW64 / QW80 / ID100 / IB3
ADDR_RE = re.compile(r'^([IQ])([BWDX]?)(\d+)(?:\.(\d+))?$', re.IGNORECASE)

# spec 里的字段名 -> (期望区域, 期望元素类型)
#   bit  = 位地址（I0.0 这种）
#   word = 16 位，dword = 32 位
KIND_RULE = {
    'di': ('I', 'bit', '数字量输入（DI）'),
    'do': ('Q', 'bit', '数字量输出（DO）'),
    'ai': ('I', 'word', '模拟量输入（AI）'),
    'ao': ('Q', 'word', '模拟量输出（AO）'),
}

SIZE_LETTER_BITS = {'B': 8, 'W': 16, 'D': 32}


def parse_addr(addr: str):
    """'I0.0' -> (area='I', bits=8, start_bit=0) ; 'IW64' -> ('I', 16, 512)"""
    m = ADDR_RE.match(addr.strip())
    if not m:
        return None
    area = m.group(1).upper()
    letter = (m.group(2) or '').upper()
    byte = int(m.group(3))
    bit = m.group(4)
    if bit is not None:
        # 位地址必须带大小字母以外的形式：I0.0
        return area, 1, byte * 8 + int(bit), 'bit'
    if letter in SIZE_LETTER_BITS:
        return area, SIZE_LETTER_BITS[letter], byte * 8, 'size'
    return area, None, byte * 8, 'plain'


class HardwareSpace:
    """从 Openness 导出的原始数据里推出「合法地址集合」。

    规则（与 TIA 的组态语义一致）：
      - 数字量：模块的 Address 给起始字节与位数；通道数才是真正可用的点数，
        所以 16 位长度只接了 14 个通道时，I1.6/I1.7 不算合法。
      - 模拟量：Address 的长度按通道数均分，得到每个通道的元素位宽（16 或 32）。
    """

    def __init__(self, payload: dict):
        self.payload = payload
        self.digital = {'I': set(), 'Q': set()}       # 位号集合
        self.analog = {'I': [], 'Q': []}               # [(起始位, 位宽, 模块名)]
        self.warnings = []
        self.items_seen = 0
        self._build()

    def _build(self):
        for dev in self.payload.get('devices', []):
            for item in dev.get('items', []):
                self.items_seen += 1
                chans = item.get('channels', []) or []
                addrs = item.get('addresses', []) or []
                for a in addrs:
                    io = a.get('io', '')
                    if io not in ('Input', 'Output'):
                        continue
                    area = 'I' if io == 'Input' else 'Q'
                    start = int(a.get('start', 0))
                    length = int(a.get('length', 0))
                    if length <= 0:
                        continue
                    same = [c for c in chans if c.get('io') == io]
                    dig = [c for c in same if str(c.get('type', '')).lower() == 'digital']
                    ana = [c for c in same if str(c.get('type', '')).lower() == 'analog']
                    if dig:
                        base = start * 8
                        for i in range(len(dig)):
                            self.digital[area].add(base + i)
                        if len(dig) < length:
                            self.warnings.append(
                                f'{item.get("name")}（{io}）组态范围 {length} 位，'
                                f'实际只有 {len(dig)} 个数字量通道：'
                                f'{area}{start}.0 起的后 {length - len(dig)} 位不可用')
                    if ana:
                        if length % len(ana) != 0:
                            self.warnings.append(
                                f'{item.get("name")}（{io}）范围 {length} 位无法被 '
                                f'{len(ana)} 个模拟量通道整除，按 16 位/通道取整处理')
                        elem = length // len(ana)
                        if elem not in (16, 32):
                            elem = 16
                        for i in range(len(ana)):
                            self.analog[area].append((start * 8 + i * elem, elem,
                                                      item.get('name', '')))

    # ---- 查询
    def has_bit(self, area, bit_index):
        return bit_index in self.digital[area]

    def analog_match(self, area, start_bit, want_bits):
        """返回 (状态, 说明)。状态：hit / size / miss"""
        for s, width, name in self.analog[area]:
            if s == start_bit:
                if width == want_bits:
                    return 'hit', f'{name} 的 {width} 位通道'
                return 'size', f'{name} 在该地址是 {width} 位，不是 {want_bits} 位'
        return 'miss', ''

    def describe(self, area):
        """给人看的可用范围摘要。"""
        bits = sorted(self.digital[area])
        analog = sorted(self.analog[area])
        parts = []
        if bits:
            parts.append('数字量 ' + _ranges_to_text(bits, area, bitmode=True))
        if analog:
            words = [f'{area}W{s // 8}' + ('（双字）' if w == 32 else '')
                     for s, w, _ in analog]
            parts.append('模拟量 ' + '、'.join(words))
        if not parts:
            return f'{area} 区：该工程没有任何可用地址'
        return f'{area} 区：' + '；'.join(parts)


def _ranges_to_text(nums, area, bitmode=True):
    """[0,1,2,9,10] -> 'I0.0–I0.2、I1.1–I1.2'"""
    if not nums:
        return '（无）'
    out = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append((start, prev))
        start = prev = n
    out.append((start, prev))
    segs = []
    for a, b in out:
        sa = f'{area}{a // 8}.{a % 8}'
        sb = f'{area}{b // 8}.{b % 8}'
        segs.append(sa if a == b else f'{sa}–{sb}')
    return '、'.join(segs)


def audit(spec: dict, hw: HardwareSpace, rows: list | None = None):
    hits, misses, mismatches = [], [], []
    io = spec.get('io', {}) or {}
    if rows is None:
        rows = []

    for key, (want_area, want_kind, label) in KIND_RULE.items():
        for ent in io.get(key, []) or []:
            addr = str(ent.get('addr', '')).strip()
            name = ent.get('name', '')
            desc = ent.get('desc', '')
            rec = f'{addr:8s} {label:14s} {name}（{desc}）'
            row = {'kind': key.upper(), 'addr': addr, 'name': name, 'desc': desc,
                   'status': '', 'reason': '', 'required_area': want_area,
                   'required_bits': 1 if want_kind == 'bit' else 16}
            rows.append(row)
            parsed = parse_addr(addr)
            if not parsed:
                mismatches.append(f'{rec} —— 地址写法无法识别')
                row.update(status='mismatch', reason='地址写法无法识别')
                continue
            area, bits, start_bit, form = parsed

            if area != want_area:
                mismatches.append(
                    f'{rec} —— 区域写错：{label} 应在 {want_area} 区，这里写成 {area} 区')
                row.update(status='mismatch',
                           reason=f'区域写错：应在 {want_area} 区，这里写成 {area} 区')
                continue

            if want_kind == 'bit':
                if bits != 1:
                    mismatches.append(
                        f'{rec} —— 类型不匹配：{label} 是位信号，应写 {want_area}0.0 这种位地址，'
                        f'不是字/字节地址')
                    row.update(status='mismatch',
                               reason=f'类型不匹配：位信号应写 {want_area}0.0 这种位地址')
                    continue
                if hw.has_bit(area, start_bit):
                    hits.append(rec)
                    row.update(status='hit', reason=f'{label} 在硬件组态范围内')
                else:
                    reason = (f'该点不存在：{area}{start_bit // 8}.{start_bit % 8} '
                              f'不在组态范围内（{hw.describe(area)}）')
                    misses.append(f'{rec} —— {reason}')
                    row.update(status='missing', reason=reason)
                continue

            # 模拟量：期望 16 位
            want_bits = 16 if want_kind == 'word' else 32
            row['required_bits'] = want_bits
            if form == 'bit':
                mismatches.append(
                    f'{rec} —— 类型不匹配：{label} 应按字寻址（如 {area}W{start_bit // 8}），'
                    f'位地址拿不到模拟量')
                row.update(status='mismatch',
                           reason=f'类型不匹配：应按字寻址（如 {area}W{start_bit // 8}）')
                continue
            if bits is not None:
                want_bits = bits
                row['required_bits'] = want_bits
            status, why = hw.analog_match(area, start_bit, want_bits)
            if status == 'hit':
                hits.append(rec)
                row.update(status='hit', reason=f'模拟量通道匹配（{why}）')
            elif status == 'size':
                mismatches.append(f'{rec} —— 类型不匹配：{why}')
                row.update(status='mismatch', reason=f'类型不匹配：{why}')
            else:
                reason = (f'该点不存在：{area} 区没有起始于 {addr} 的模拟量通道'
                          f'（{hw.describe(area)}）')
                misses.append(f'{rec} —— {reason}')
                row.update(status='missing', reason=reason)

    return hits, misses, mismatches


def _addr_span(addr: str):
    """把 spec 地址展开成 (area, start_bit, end_bit, kind)。"""
    p = parse_addr(addr)
    if not p:
        return None
    area, bits, start, form = p
    if bits is None:
        bits = 16  # 没写大小写字母，按字处理与 spec 约定一致
    return area, start, start + (bits or 1) - 1


def build_address_conflicts(spec: dict) -> list[dict]:
    """spec 内部地址冲突：完全相同地址被多条占用，或同区位区间重叠。"""
    entries = []
    io = spec.get('io', {}) or {}
    for key, (want_area, _wk, label) in KIND_RULE.items():
        for ent in io.get(key, []) or []:
            addr = str(ent.get('addr', '')).strip()
            span = _addr_span(addr)
            if not span:
                continue
            entries.append({
                'kind': key.upper(), 'addr': addr, 'name': ent.get('name', ''),
                'desc': ent.get('desc', ''), 'area': span[0],
                'start': span[1], 'end': span[2],
            })
    conflicts = []
    for i, a in enumerate(entries):
        for b in entries[i + 1:]:
            if a['area'] != b['area']:
                continue
            if a['end'] < b['start'] or b['end'] < a['start']:
                continue
            same = a['addr'].upper() == b['addr'].upper()
            overlap = max(a['start'], b['start']) <= min(a['end'], b['end'])
            if not overlap:
                continue
            # 同一地址不同写法/相同地址重复也属于冲突
            conflicts.append({
                'Area': a['area'],
                'StartBit': max(a['start'], b['start']),
                'EndBit': min(a['end'], b['end']),
                'Address': a['addr'],
                'RelatedAddress': b['addr'],
                'Name': a['name'],
                'RelatedName': b['name'],
                'Kind': a['kind'],
                'RelatedKind': b['kind'],
                'Reason': ('完全相同地址被两条点表占用' if same
                           else '位区间重叠（字/双字与位地址可能互相覆盖）'),
            })
    return conflicts


def build_hardware_without_tags(spec: dict, hw: HardwareSpace) -> list[dict]:
    covered_bits = {'I': set(), 'Q': set()}
    covered_analog = {'I': set(), 'Q': set()}
    io = spec.get('io', {}) or {}
    for key in KIND_RULE:
        for ent in io.get(key, []) or []:
            span = _addr_span(str(ent.get('addr', '')).strip())
            if not span:
                continue
            area, start, end = span
            for bit in range(start, end + 1):
                covered_bits[area].add(bit)
            covered_analog[area].add(start)
    out = []
    for area in ('I', 'Q'):
        for bit in sorted(hw.digital[area]):
            if bit not in covered_bits[area]:
                out.append({
                    'Area': area,
                    'Address': f'{area}{bit // 8}.{bit % 8}',
                    'WidthBits': 1,
                    'Module': '数字量',
                    'Reason': '硬件组态可用，但 spec 点表未覆盖',
                })
        for start, width, name in sorted(hw.analog[area]):
            if start not in covered_analog[area]:
                out.append({
                    'Area': area,
                    'Address': f'{area}W{start // 8}' + ('（双字）' if width == 32 else ''),
                    'WidthBits': width,
                    'Module': name,
                    'Reason': '硬件组态可用，但 spec 点表未覆盖',
                })
    return out


# ---------------------------------------------------------------- xlsx（纯标准库）
def _xml_escape(s) -> str:
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;').replace("'", '&apos;'))


def _col_letter(idx: int) -> str:
    s = ''
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def _sheet_xml(headers: list[str], rows: list[dict], key_map: list[tuple[str, str]],
               col_widths: dict[str, int] | None = None) -> str:
    """key_map: [(header, row_key)]；数值自动写成 number 单元格。"""
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if col_widths:
        out.append('<cols>')
        for i, h in enumerate(headers, 1):
            w = col_widths.get(h)
            if w:
                out.append(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>')
        out.append('</cols>')
    out.append('<sheetData>')
    # header style s=1
    out.append('<row r="1">')
    for ci, h in enumerate(headers, 1):
        out.append(f'<c r="{_col_letter(ci)}1" t="inlineStr" s="1"><is><t>{_xml_escape(h)}</t></is></c>')
    out.append('</row>')
    for ri, row in enumerate(rows, 2):
        out.append(f'<row r="{ri}">')
        for ci, (header, key) in enumerate(key_map, 1):
            v = row.get(key, '')
            ref = f'{_col_letter(ci)}{ri}'
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                out.append(f'<c r="{ref}" t="inlineStr"><is><t>{_xml_escape(v)}</t></is></c>')
        out.append('</row>')
    out.append('</sheetData></worksheet>')
    return ''.join(out)


def write_xlsx(out_path: Path, sheets: list[tuple[str, list[str], list[tuple[str, str]], list[dict],
                                             dict[str, int] | None]]):
    import zipfile
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as z:
        overrides = [
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        for i in range(1, len(sheets) + 1):
            overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        z.writestr('[Content_Types].xml',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   + ''.join(overrides) + '</Types>')
        z.writestr('_rels/.rels',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   '</Relationships>')
        sheet_tags, rels = [], []
        for i, (name, headers, key_map, rows, widths) in enumerate(sheets, 1):
            sheet_tags.append(f'<sheet name="{_xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
            rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
            z.writestr(f'xl/worksheets/sheet{i}.xml',
                       _sheet_xml(headers, rows, key_map, widths))
        rels.append(f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
        # 保证 workbook.xml.rels 排在最后引用样式
        z.writestr('xl/workbook.xml',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}"><sheets>'
                   + ''.join(sheet_tags) + '</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + ''.join(rels) + '</Relationships>')
        z.writestr('xl/styles.xml',
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<styleSheet xmlns="{ns}">'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                   '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
                   '<borders count="1"><border/></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                   '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
                   '</cellXfs></styleSheet>')


def write_audit_exports(out_dir: Path, spec: dict, hw: HardwareSpace,
                        rows: list[dict], hits, misses, mismatches):
    import csv
    out_dir.mkdir(parents=True, exist_ok=True)
    conflicts = build_address_conflicts(spec)
    tags_no_hw = [{ 'Kind': r['kind'], 'Addr': r['addr'], 'Name': r['name'], 'Desc': r['desc'],
                    'Status': r['status'], 'Reason': r['reason'] }
                  for r in rows if r['status'] != 'hit']
    hw_no_tags = build_hardware_without_tags(spec, hw)
    # 三份 CSV
    def dump_csv(name, headers, data):
        with open(out_dir / name, 'w', encoding='utf-8-sig', newline='') as fh:
            w = csv.DictWriter(fh, fieldnames=headers, extrasaction='ignore')
            w.writeheader()
            for d in data:
                w.writerow(d)
    dump_csv('address-conflicts.csv',
             ['Area', 'StartBit', 'EndBit', 'Address', 'RelatedAddress', 'Name',
              'RelatedName', 'Kind', 'RelatedKind', 'Reason'], conflicts)
    dump_csv('tags-without-hardware.csv',
             ['Kind', 'Addr', 'Name', 'Desc', 'Status', 'Reason'], tags_no_hw)
    dump_csv('hardware-without-tags.csv',
             ['Area', 'Address', 'WidthBits', 'Module', 'Reason'], hw_no_tags)

    # xlsx
    io_rows = [{
        'Kind': r['kind'], 'Addr': r['addr'], 'Name': r['name'], 'Desc': r['desc'],
        'Status': r['status'], 'Reason': r['reason'],
        'RequiredArea': r['required_area'], 'RequiredBits': r['required_bits'],
    } for r in rows]
    summary_rows = [
        {'Metric': '工程', 'Value': hw.payload.get('project', '')},
        {'Metric': '点表', 'Value': spec.get('project', {}).get('name', '')},
        {'Metric': 'IO 条目总数', 'Value': len(rows)},
        {'Metric': '命中', 'Value': len(hits)},
        {'Metric': '地址不存在', 'Value': len(misses)},
        {'Metric': '类型不匹配', 'Value': len(mismatches)},
        {'Metric': '地址冲突', 'Value': len(conflicts)},
        {'Metric': '有标签无硬件', 'Value': len(tags_no_hw)},
        {'Metric': '有硬件无标签', 'Value': len(hw_no_tags)},
        {'Metric': 'I 区可用范围', 'Value': hw.describe('I')},
        {'Metric': 'Q 区可用范围', 'Value': hw.describe('Q')},
    ]
    sheets = [
        ('IOList', ['Kind', 'Addr', 'Name', 'Desc', 'Status', 'Reason',
                    'RequiredArea', 'RequiredBits'],
         [('Kind', 'Kind'), ('Addr', 'Addr'), ('Name', 'Name'), ('Desc', 'Desc'),
          ('Status', 'Status'), ('Reason', 'Reason'),
          ('RequiredArea', 'RequiredArea'), ('RequiredBits', 'RequiredBits')],
         io_rows, {'Addr': 12, 'Name': 22, 'Desc': 30, 'Reason': 50}),
        ('AddressConflicts', ['Area', 'StartBit', 'EndBit', 'Address', 'RelatedAddress',
                              'Name', 'RelatedName', 'Kind', 'RelatedKind', 'Reason'],
         [('Area', 'Area'), ('StartBit', 'StartBit'), ('EndBit', 'EndBit'),
          ('Address', 'Address'), ('RelatedAddress', 'RelatedAddress'),
          ('Name', 'Name'), ('RelatedName', 'RelatedName'), ('Kind', 'Kind'),
          ('RelatedKind', 'RelatedKind'), ('Reason', 'Reason')],
         conflicts, {'Name': 20, 'RelatedName': 20, 'Reason': 44}),
        ('TagsWithoutHardware', ['Kind', 'Addr', 'Name', 'Desc', 'Status', 'Reason'],
         [('Kind', 'Kind'), ('Addr', 'Addr'), ('Name', 'Name'), ('Desc', 'Desc'),
          ('Status', 'Status'), ('Reason', 'Reason')],
         tags_no_hw, {'Addr': 12, 'Name': 22, 'Desc': 30, 'Reason': 50}),
        ('HardwareWithoutTags', ['Area', 'Address', 'WidthBits', 'Module', 'Reason'],
         [('Area', 'Area'), ('Address', 'Address'), ('WidthBits', 'WidthBits'),
          ('Module', 'Module'), ('Reason', 'Reason')],
         hw_no_tags, {'Address': 14, 'Module': 24, 'Reason': 40}),
        ('Summary', ['Metric', 'Value'],
         [('Metric', 'Metric'), ('Value', 'Value')],
         summary_rows, {'Metric': 18, 'Value': 70}),
    ]
    xlsx_path = out_dir / 'io-list.xlsx'
    write_xlsx(xlsx_path, sheets)
    return xlsx_path, conflicts, tags_no_hw, hw_no_tags


def print_report(spec, hw, hits, misses, mismatches, out_path, elapsed):
    total = len(hits) + len(misses) + len(mismatches)
    lines = []
    lines.append('=' * 68)
    lines.append('IO 点表 ↔ 硬件组态 比对')
    lines.append('=' * 68)
    lines.append(f'工程  ：{hw.payload.get("project", "")}')
    lines.append(f'点表  ：{spec.get("project", {}).get("name", "")}'
                 f'  IO 条目 {total} 条')
    lines.append(f'扫描  ：{hw.items_seen} 个设备项，耗时 {elapsed:.1f}s')
    lines.append('')
    lines.append('工程实际可用范围')
    for area in ('I', 'Q'):
        lines.append(f'  {hw.describe(area)}')
    if hw.warnings:
        lines.append('')
        lines.append('组态读取提示')
        for w in hw.warnings:
            lines.append(f'  [提示] {w}')
    lines.append('')
    lines.append(f'命中 {len(hits)} 条')
    for h in hits:
        lines.append(f'  [OK]   {h}')
    if mismatches:
        lines.append('')
        lines.append(f'类型不匹配 {len(mismatches)} 条')
        for m in mismatches:
            lines.append(f'  [类型] {m}')
    if misses:
        lines.append('')
        lines.append(f'地址不存在 {len(misses)} 条')
        for m in misses:
            lines.append(f'  [缺失] {m}')
    lines.append('')
    bad = len(misses) + len(mismatches)
    if bad == 0:
        lines.append(f'结论：通过（{len(hits)}/{total} 条与组态一致）')
    else:
        lines.append(f'结论：不通过（{bad}/{total} 条有问题：'
                     f'{len(misses)} 条地址不存在，{len(mismatches)} 条类型不匹配）')
    text = '\n'.join(lines)
    print(text)
    if out_path:
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / 'io_audit.txt').write_text(text + '\n', encoding='utf-8')
        (out_path / 'summary.txt').write_text(
            f'errors: {bad}\nchecked: {total}\nhits: {len(hits)}\n'
            f'missing: {len(misses)}\ntype_mismatch: {len(mismatches)}\n'
            f'elapsed: {elapsed:.1f} s\nproject: {hw.payload.get("project", "")}\n',
            encoding='utf-8')
        print(f'\n[report] {out_path}')
    return bad


def run_openness(project: str, out_json: Path, timeout=900):
    ps1 = HERE / 'io_audit.ps1'
    if not ps1.exists():
        print(f'缺少 {ps1}', file=sys.stderr)
        return None
    cmd = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1),
           '-Project', project, '-Out', str(out_json)]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        print('找不到 powershell.exe（需要 Windows PowerShell 5.1，'
              'Openness 在 pwsh 7 下加载会报 ISponsor 缺失）', file=sys.stderr)
        return None
    except subprocess.TimeoutExpired:
        print(f'读工程超时（{timeout}s）', file=sys.stderr)
        return None
    out = r.stdout.decode('gbk', 'replace')
    err = r.stderr.decode('gbk', 'replace')
    for line in out.splitlines():
        if line.startswith(('OPEN:', 'IO_EXPORT_OK', 'FATAL', '  [')):
            print('  ' + line)
    if r.returncode != 0 or not out_json.exists():
        if err.strip():
            print(err.strip(), file=sys.stderr)
        return None
    return time.time() - t0


def main():
    ap = argparse.ArgumentParser(
        description='把 spec.json 的 IO 点表与 TIA 工程硬件组态比对（只读）')
    ap.add_argument('--spec', required=True, help='spec.json（含 io.di/do/ai/ao）')
    ap.add_argument('--project', help='.ap19 工程（只读打开）')
    ap.add_argument('--from-json', help='用已导出的地址 JSON 比对，不连 TIA（离线自测用）')
    ap.add_argument('--json-out', help='地址导出文件（默认临时文件）')
    ap.add_argument('--report', metavar='DIR',
                    help='报告目录（默认不落盘；给了就写 io_audit.txt + summary.txt）')
    ap.add_argument('--xlsx', action='store_true',
                    help='额外导出 io-list.xlsx + address-conflicts.csv / '
                         'tags-without-hardware.csv / hardware-without-tags.csv')
    ap.add_argument('--keep-json', action='store_true', help='保留中间 JSON，便于排查')
    a = ap.parse_args()

    if not a.project and not a.from_json:
        ap.error('--project 与 --from-json 至少给一个')

    spec_path = Path(a.spec)
    if not spec_path.exists():
        print(f'spec 不存在：{spec_path}', file=sys.stderr)
        return 2
    spec = json.loads(spec_path.read_text(encoding='utf-8'))

    t0 = time.time()
    elapsed_export = 0.0
    if a.from_json:
        jp = Path(a.from_json)
        if not jp.exists():
            print(f'JSON 不存在：{jp}', file=sys.stderr)
            return 2
        payload = json.loads(jp.read_text(encoding='utf-8'))
    else:
        jp = Path(a.json_out) if a.json_out else Path(tempfile.gettempdir()) / \
            f'io_audit_{datetime.now():%Y%m%d_%H%M%S}.json'
        el = run_openness(a.project, jp)
        if el is None:
            print('读取工程失败，没有可比对的数据。', file=sys.stderr)
            print('  1) 确认工程路径指向 .ap19 且其同名目录（System/、IM/）完整；', file=sys.stderr)
            print('  2) 确认 powershell.exe 是 5.1（不是 pwsh 7）。', file=sys.stderr)
            return 2
        elapsed_export = el
        payload = json.loads(jp.read_text(encoding='utf-8'))

    hw = HardwareSpace(payload)
    if hw.items_seen == 0:
        print('工程里没有任何带地址的设备项——可能只建了空项目。', file=sys.stderr)
        return 2

    rows: list[dict] = []
    hits, misses, mismatches = audit(spec, hw, rows)
    out_dir = Path(a.report) if a.report else None
    if out_dir is None and (not a.from_json or a.xlsx):
        out_dir = Path.cwd() / '_reports' / f'io_audit_{datetime.now():%Y%m%d_%H%M%S}'
    bad = print_report(spec, hw, hits, misses, mismatches, out_dir, time.time() - t0)
    if a.xlsx and out_dir is not None:
        xlsx_path, conflicts, tags_no_hw, hw_no_tags = write_audit_exports(
            out_dir, spec, hw, rows, hits, misses, mismatches)
        print(f'\n[xlsx] {xlsx_path}')
        print(f'  address-conflicts.csv          {len(conflicts)} 条')
        print(f'  tags-without-hardware.csv      {len(tags_no_hw)} 条')
        print(f'  hardware-without-tags.csv      {len(hw_no_tags)} 条')
    if a.from_json:
        print(f'\n（离线模式：数据来自 {a.from_json}，未连 TIA；'
              f'仅验证比对规则，不代表工程现场）')

    if not a.keep_json and not a.json_out and not a.from_json:
        try:
            jp.unlink()
        except OSError:
            pass
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
