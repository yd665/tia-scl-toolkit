#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""render_doc.py -- 把 SCL/DB/UDT 源 + LAD SimaticML XML 渲染成 Markdown/Mermaid 工程文档。

离线、只读、不连 TIA：
  * 块清单与调用关系 Mermaid 流程图
  * 每个 SCL/FB/FC/OB：接口变量表 + 源码片段；CASE 状态机附 Mermaid stateDiagram
  * 每个 DB：非优化地址布局表（复用 db_offsets.py 规则）+ 字段 Mermaid classDiagram
  * 每个 UDT：字段表 + Mermaid classDiagram
  * 目录里的 LAD SimaticML XML（.xml，含 FlgNet/SW.Blocks）：按 CompileUnit/网络渲染
    基本网络框图（Part/Access/Wire -> Mermaid flowchart）。只表达连接拓扑，不还原
    梯形图几何形状；XML 无法解析时如实报错。

用法：
  python render_doc.py <目录或文件> [--out DIR] [--json]
输出（--out 给定时）：
  project_doc.md / call_graph.mmd / render_summary.json
退出码：0 = 完成（有告警不等于失败）；2 = 输入错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import analyze_refs  # noqa: E402
import db_offsets  # noqa: E402


def mermaid_safe(s: str) -> str:
    return (s or '').replace('"', "'").replace('\n', ' ').replace('\r', ' ').strip()


def md_escape(s: str) -> str:
    return str(s if s is not None else '').replace('|', '\\|').replace('\n', ' ')


def local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def build_call_graph(proj) -> str:
    lines = ['flowchart LR']
    if not proj.blocks:
        lines.append('  EMPTY["（未发现 SCL 块）"]')
        return '\n'.join(lines)
    for blk in sorted(proj.blocks.values(), key=lambda b: b['name'].lower()):
        nid = 'B_' + re.sub(r'\W', '_', blk['name'])
        kind = blk['kind'].replace('FUNCTION_BLOCK', 'FB').replace('FUNCTION', 'FC').replace(
            'ORGANIZATION_BLOCK', 'OB')
        lines.append(f'  {nid}["{mermaid_safe(blk["name"])}<br/>{kind}"]')
    seen_edges = set()
    for c in proj.calls:
        a = 'B_' + re.sub(r'\W', '_', c['caller'])
        b = 'B_' + re.sub(r'\W', '_', c['callee'])
        key = (a, b, c.get('line'))
        if key in seen_edges:
            continue
        seen_edges.add(key)
        lines.append(f'  {a} -->|L{c.get("line", "?")}| {b}')
    return '\n'.join(lines)


def build_lad_xml_doc(xml_path: Path) -> tuple[list[str], int, list[str]]:
    """渲染一个 LAD SimaticML XML。返回 (markdown lines, network count, errors)。"""
    out: list[str] = []
    errors: list[str] = []
    try:
        tree = ET.parse(xml_path)
    except Exception as e:  # noqa: BLE001
        return out, 0, [f'{xml_path.name}: XML 解析失败：{e}']
    root = tree.getroot()
    compile_units = [el for el in root.iter() if local(el.tag) == 'SW.Blocks.CompileUnit']
    if not compile_units:
        compile_units = [el for el in root.iter() if local(el.tag) == 'CompileUnit']
    # 文件名/块名
    title = xml_path.stem
    for el in root.iter():
        if local(el.tag) == 'Name' and (el.text or '').strip():
            title = el.text.strip()
            break
    out.append(f'### LAD 块 `{title}`（{xml_path.name}）')
    out.append('')
    if not compile_units:
        out.append('- 未找到 CompileUnit 网络节点（可能不是 LAD SimaticML，或为其它语言导出）。')
        out.append('')
        return out, 0, errors

    for ci, cu in enumerate(compile_units, 1):
        ns_el = next((el for el in cu.iter() if local(el.tag) == 'NetworkSource'), None)
        net_no = ci
        for el in cu.iter():
            if local(el.tag) == 'Number' and (el.text or '').strip().isdigit():
                net_no = int(el.text.strip())
                break
        net_title = ''
        for el in cu.iter():
            if local(el.tag) == 'Title':
                txt = ''.join(el.itertext()).strip()
                if txt:
                    net_title = txt
                break
        out.append(f'#### 网络 {net_no}' + (f'：{md_escape(net_title)}' if net_title else ''))
        out.append('')
        if ns_el is None:
            out.append('- 无 NetworkSource（空网络 / 仅注释）')
            out.append('')
            continue
        parts = {}
        accesses = {}
        for el in ns_el.iter():
            lt = local(el.tag)
            if lt == 'Part':
                uid = el.get('UId') or el.get('Uid') or str(len(parts) + 1)
                name = el.get('Name') or el.get('name') or 'Part'
                parts[uid] = f'{name}#{uid}'
            elif lt == 'Access':
                uid = el.get('UId') or el.get('Uid') or f'A{len(accesses) + 1}'
                scope = el.get('Scope') or ''
                comps = [c.get('Name') for c in el.iter() if local(c.tag) == 'Component' and c.get('Name')]
                addr = next((a.text.strip() for a in el.iter()
                             if local(a.tag) == 'Address' and (a.text or '').strip()), '')
                if comps:
                    label = '.'.join(comps)
                elif addr:
                    label = addr
                else:
                    label = scope or 'Access'
                accesses[uid] = f'{label}#{uid}'
        # 给 Part 尽量补上其操作数引用
        part_operand: dict[str, str] = {}
        for el in ns_el.iter():
            if local(el.tag) == 'Wire':
                for ch in el:
                    if local(ch.tag) in ('IdentCon', 'NameCon'):
                        uid = ch.get('UId') or ch.get('Uid')
                        if uid in parts and uid not in part_operand:
                            part_operand[uid] = local(ch.tag)
        nodes = {}
        for uid, label in parts.items():
            nodes[uid] = label
        for uid, label in accesses.items():
            nodes.setdefault(uid, label)

        m = ['flowchart LR']
        nid_map = {}
        idx = 0
        for uid in list(parts) + [u for u in accesses if u not in parts]:
            idx += 1
            nid = f'N{idx}'
            nid_map[uid] = nid
            m.append(f'  {nid}["{mermaid_safe(nodes[uid])}"]')
        m.append('  PWR(["电源轨"])')
        edge_count = 0
        wires = [el for el in ns_el.iter() if local(el.tag) == 'Wire']
        for wi, w in enumerate(wires, 1):
            ends = []
            for ch in w:
                lt = local(ch.tag)
                uid = ch.get('UId') or ch.get('Uid')
                if lt == 'Powerrail':
                    ends.append('PWR')
                elif lt in ('IdentCon', 'NameCon') and uid in nid_map:
                    ends.append(nid_map[uid])
                elif lt == 'OpenCon':
                    oid = f'OPEN{wi}'
                    if oid not in nid_map:
                        nid_map[oid] = oid
                        m.append(f'  {oid}(["开路/未连"])')
                    ends.append(oid)
            # 去重保持顺序
            uniq = []
            for e in ends:
                if e not in uniq:
                    uniq.append(e)
            for k in range(len(uniq) - 1):
                m.append(f'  {uniq[k]} --- {uniq[k + 1]}')
                edge_count += 1
        if not parts and not wires:
            out.append('- 未能从 NetworkSource 提取 Part/Wire 结构')
        else:
            out.append(f'- 元件 {len(parts)} 个 / 操作数 {len(accesses)} 个 / 连线 {len(wires)} 组')
            out.append('')
            out.append('```mermaid')
            out.extend(m)
            out.append('```')
        out.append('')
    return out, len(compile_units), errors


def render(root: Path) -> tuple[str, dict, dict[str, str]]:
    proj = analyze_refs.Project(root)
    db_results, db_notes = {}, []
    try:
        results, notes = db_offsets.compute(root, {})
        for r in results:
            db_results[r['name'].lower()] = r
        db_notes = list(notes)
    except SystemExit as e:
        db_results, db_notes = {}, [str(e)]
    except Exception as e:  # noqa: BLE001
        db_notes = [f'DB 地址布局计算失败：{e}']

    lines: list[str] = []
    lines.append(f'# 工程文档：`{root.name}`')
    lines.append('')
    lines.append(f'- 根目录：`{root}`')
    lines.append(f'- 文件 {len(proj.files)} 个｜块 {len(proj.blocks)} 个｜DB {len(proj.dbs)} 个｜'
                 f'UDT {len(proj.udts)} 个｜调用边 {len(proj.calls)} 条')
    if db_notes:
        lines.append('- DB 布局提示：' + '；'.join(db_notes[:10]))
    lines.append('')

    lines.append('## 1. 块清单')
    lines.append('')
    if proj.blocks:
        lines.append('| 块名 | 类型 | 位置 | 变量数 | 调用目标 |')
        lines.append('|---|---|---|---:|---|')
        for b in sorted(proj.blocks.values(), key=lambda x: x['name'].lower()):
            callees = sorted({c['callee'] for c in b['calls']})
            lines.append(f'| {md_escape(b["name"])} | {md_escape(b["kind"])} | '
                         f'`{b["file"]}:{b["line"]}` | {len(b["vars"])} | '
                         f'{md_escape(", ".join(callees))} |')
    else:
        lines.append('（未发现 FUNCTION/FUNCTION_BLOCK/ORGANIZATION_BLOCK 块）')
    lines.append('')

    lines.append('## 2. 调用关系图')
    lines.append('')
    call_graph = build_call_graph(proj)
    lines.append('```mermaid')
    lines.append(call_graph)
    lines.append('```')
    lines.append('')

    lines.append('## 3. 块详情（SCL）')
    lines.append('')
    for b in sorted(proj.blocks.values(), key=lambda x: (x['kind'] != 'ORGANIZATION_BLOCK',
                                                          x['name'].lower())):
        lines.append(f'### `{b["name"]}`（{b["kind"]}）')
        lines.append('')
        lines.append(f'- 位置：`{b["file"]}:{b["line"]}`；接口变量 {len(b["vars"])} 个')
        if b['vars']:
            lines.append('')
            lines.append('| 区段 | 变量 | 类型 | 初值 | 行 |')
            lines.append('|---|---|---|---|---:|')
            for v in b['vars']:
                lines.append(f'| {md_escape(v.get("section", ""))} | {md_escape(v["name"])} | '
                             f'{md_escape(v.get("type", ""))} | {md_escape(v.get("init", ""))} | '
                             f'{v.get("line", "")} |')
        lines.append('')
        lines.append('```scl')
        lines.append(f'{b["kind"]} "{b["name"]}"')
        lines.append(b['body'].strip('\n'))
        lines.append(f'END_{b["kind"]}')
        lines.append('```')
        lines.append('')
        sms = [s for s in proj.state_machines
               if str(s.get('block', '')).lower() == b['name'].lower()]
        for sm in sms:
            lines.append(f'状态机（`{sm.get("selector")}`，入口 `{sm.get("entry")}`）：')
            lines.append('')
            if sm.get('mermaid'):
                lines.append('```mermaid')
                lines.append(sm['mermaid'])
                lines.append('```')
                lines.append('')
            for f in sm.get('findings', []):
                lines.append(f'- ⚠ {f.get("type")}：{f.get("message")}')
            if sm.get('findings'):
                lines.append('')

    lines.append('## 4. 数据块 DB（非优化地址布局）')
    lines.append('')
    if not proj.dbs:
        lines.append('（未发现 DATA_BLOCK）')
        lines.append('')
    for d in sorted(proj.dbs.values(), key=lambda x: x['name'].lower()):
        lines.append(f'### `{d["name"]}`')
        lines.append('')
        lines.append(f'- 位置：`{d["file"]}:{d["line"]}`；优化访问：'
                     f'{d.get("optimized") or "未声明（按非优化处理）"}'
                     + (f'；实例自 `{d.get("instance_of")}`' if d.get('instance_of') else ''))
        r = db_results.get(d['name'].lower())
        if r and r.get('rows'):
            lines.append('')
            lines.append('| SymbolPath | S7Address | ByteOffset | BitOffset | SizeBits | DataType | StartValue | Comment |')
            lines.append('|---|---|---:|---:|---:|---|---|---|')
            for row in r['rows']:
                lines.append(
                    f'| {md_escape(row.get("SymbolPath", ""))} | {md_escape(row.get("S7Address", ""))} | '
                    f'{row.get("ByteOffset", "")} | {row.get("BitOffset", "")} | {row.get("SizeBits", "")} | '
                    f'{md_escape(row.get("DataType", ""))} | {md_escape(row.get("StartValue", ""))} | '
                    f'{md_escape(row.get("Comment", ""))} |')
        elif d.get('fields'):
            lines.append('')
            lines.append('| 字段 | 类型 |')
            lines.append('|---|---|')
            for f in d['fields']:
                lines.append(f'| {md_escape(f["name"])} | {md_escape(f.get("type", ""))} |')
        if d.get('fields'):
            lines.append('')
            lines.append('```mermaid')
            lines.append('classDiagram')
            cid = 'DB_' + re.sub(r'\W', '_', d['name'])
            lines.append(f'  class {cid} {{')
            for f in d['fields']:
                t = re.sub(r'[^A-Za-z0-9_\[\]]', '_', str(f.get('type', 'unknown')))
                lines.append(f'    {t} {f["name"]}')
            lines.append('  }')
            lines.append('```')
        lines.append('')

    lines.append('## 5. 用户自定义类型 UDT')
    lines.append('')
    if not proj.udts:
        lines.append('（未发现 TYPE ... END_TYPE）')
        lines.append('')
    for u in sorted(proj.udts.values(), key=lambda x: x['name'].lower()):
        lines.append(f'### `{u["name"]}`')
        lines.append('')
        lines.append(f'- 位置：`{u["file"]}:{u["line"]}`')
        if u.get('fields'):
            lines.append('')
            lines.append('| 字段 | 类型 |')
            lines.append('|---|---|')
            for f in u['fields']:
                lines.append(f'| {md_escape(f["name"])} | {md_escape(f.get("type", ""))} |')
            lines.append('')
            lines.append('```mermaid')
            lines.append('classDiagram')
            cid = 'UDT_' + re.sub(r'\W', '_', u['name'])
            lines.append(f'  class {cid} {{')
            for f in u['fields']:
                t = re.sub(r'[^A-Za-z0-9_\[\]]', '_', str(f.get('type', 'unknown')))
                lines.append(f'    {t} {f["name"]}')
            lines.append('  }')
            lines.append('```')
        lines.append('')

    lines.append('## 6. LAD XML 基本网络框图')
    lines.append('')
    xml_files = []
    if root.is_file():
        if root.suffix.lower() == '.xml':
            xml_files = [root]
    else:
        xml_files = sorted(p for p in root.rglob('*.xml')
                           if 'SimaticML' in p.read_text(encoding='utf-8', errors='ignore')[:4000]
                           or 'FlgNet' in p.read_text(encoding='utf-8', errors='ignore')[:4000])
    xml_errors: list[str] = []
    xml_networks = 0
    if not xml_files:
        lines.append('（目录内未发现 LAD SimaticML XML；SCL/DB/UDT 已在上文渲染）')
        lines.append('')
    for xf in xml_files:
        xlines, nnet, xerr = build_lad_xml_doc(xf)
        lines.extend(xlines)
        xml_networks += nnet
        xml_errors.extend(xerr)
    if xml_errors:
        lines.append('### XML 解析告警')
        lines.append('')
        for e in xml_errors:
            lines.append(f'- {e}')
        lines.append('')

    summary = {
        'root': str(root),
        'blocks': len(proj.blocks),
        'dbs': len(proj.dbs),
        'udts': len(proj.udts),
        'calls': len(proj.calls),
        'state_machines': len(proj.state_machines),
        'lad_xml_files': len(xml_files),
        'lad_networks': xml_networks,
        'xml_errors': xml_errors,
        'db_notes': db_notes,
    }
    return '\n'.join(lines).rstrip() + '\n', summary, {'call_graph.mmd': call_graph + '\n'}


def main() -> int:
    ap = argparse.ArgumentParser(description='SCL/DB/UDT + LAD XML 渲染 Markdown/Mermaid 工程文档')
    ap.add_argument('path', help='源目录或单个 .scl/.db/.udt/.xml 文件')
    ap.add_argument('--out', metavar='DIR', help='输出目录（写 project_doc.md 等）')
    ap.add_argument('--json', action='store_true', help='stdout 只输出摘要 JSON')
    a = ap.parse_args()
    root = Path(a.path).expanduser().resolve()
    if not root.exists():
        print(f'路径不存在：{root}', file=sys.stderr)
        return 2
    md, summary, extra = render(root)
    if a.out:
        out = Path(a.out).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / 'project_doc.md').write_text(md, encoding='utf-8')
        for fn, txt in extra.items():
            (out / fn).write_text(txt, encoding='utf-8')
        (out / 'render_summary.json').write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'[render_doc] {out / "project_doc.md"}')
        print(f'  blocks={summary["blocks"]} dbs={summary["dbs"]} udts={summary["udts"]} '
              f'stateMachines={summary["state_machines"]} ladXml={summary["lad_xml_files"]} '
              f'networks={summary["lad_networks"]} xmlErrors={len(summary["xml_errors"])}')
    if a.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    elif not a.out:
        print(md)
    return 0


if __name__ == '__main__':
    sys.exit(main())