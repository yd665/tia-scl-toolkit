#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""readback_verify.py -- 覆盖导入后的回读自证（模拟 AEW 的 PlcVerifiedImport 思路）。

两种模式：
  1) SimaticML XML（lad_import.ps1 -Xml ... -EvidenceDir <dir> 自动调用）：
       python readback_verify.py --xml candidate.xml --after after.xml
     把导入候选 XML 与导入后重新导出的 XML 做规范化比较（忽略命名空间前缀、
     属性顺序、纯空白文本、空元素写法）。
  2) SCL 外部源（deploy_scl.py --verify-readback 自动调用）：
       python readback_verify.py --src <源目录> --after <GenerateSource 导出目录>
     按块名找源文件与回读文件，去掉注释/空白/{} 属性/VERSION 行后比较，
     并忽略 TIA 重新导出时丢掉的 DB 默认赋值 `字段 := FALSE;`（实测 V19 行为）。

退出码：0 = 全部一致；1 = 有差异；2 = 输入错误/无法比较。
差异只报告、保留证据，绝不自动修复或回滚。
"""
import argparse
import difflib
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

DECL_RE = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK|TYPE)\s+"?([^"\s]+)"?',
    re.MULTILINE)


def local(tag):
    return tag.split('}')[-1] if '}' in tag else tag


# ------------------------------------------------------------------ XML 模式
def xml_canonical(elem):
    """规范化：本地名 + 排序属性 + 去空白文本 + 子节点顺序保留。"""
    attrs = tuple(sorted((local(k), v) for k, v in elem.attrib.items()))
    kids = [xml_canonical(c) for c in list(elem)]
    text = (elem.text or '').strip()
    if not kids and not text:
        return (local(elem.tag), attrs, None, ())
    return (local(elem.tag), attrs, text, tuple(kids))


def xml_diff(a, b, path='', out=None, limit=12):
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if a[0] != b[0]:
        out.append(f'{path}: 标签不同 {a[0]} vs {b[0]}')
        return out
    if a[1] != b[1]:
        da, db = dict(a[1]), dict(b[1])
        for k in sorted(set(da) | set(db)):
            if da.get(k) != db.get(k):
                out.append(f'{path}/{a[0]}@{k}: {da.get(k)!r} vs {db.get(k)!r}')
                if len(out) >= limit:
                    return out
    if a[2] != b[2]:
        ta = (a[2] or '')[:80]
        tb = (b[2] or '')[:80]
        if a[3] == () and b[3] == ():  # 只有叶子文本差异才报，避免重复
            out.append(f'{path}/{a[0]} 文本: {ta!r} vs {tb!r}')
    if len(a[3]) != len(b[3]):
        out.append(f'{path}/{a[0]} 子节点数: {len(a[3])} vs {len(b[3])}')
    for i, (ca, cb) in enumerate(zip(a[3], b[3])):
        xml_diff(ca, cb, f'{path}/{a[0]}[{i}]', out, limit)
        if len(out) >= limit:
            break
    return out


def strip_document_info(root):
    """DocumentInfo 是导出时间等文档元数据（实测每次导出 Created 都变），不属于块内容。"""
    for ch in list(root):
        if local(ch.tag) == 'DocumentInfo':
            root.remove(ch)
    return root


def verify_xml(candidate: Path, after: Path) -> int:
    try:
        ca = xml_canonical(strip_document_info(ET.parse(candidate).getroot()))
        cb = xml_canonical(strip_document_info(ET.parse(after).getroot()))
    except (OSError, ET.ParseError) as e:
        print(f'XML 读取/解析失败：{e}')
        return 2
    if ca == cb:
        print(f'[xml] 回读与候选一致：{candidate.name} == {after.name}（规范化后）')
        return 0
    print(f'[xml] 回读与候选不一致：{candidate.name} vs {after.name}')
    for line in xml_diff(ca, cb):
        print('  ' + line)
    return 1


# ------------------------------------------------------------------ SCL 模式
def read_text(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', 'replace')


def strip_scl_comments(text: str) -> str:
    """去行注释与 (* *) 块注释，保留字符串字面量。"""
    out = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if c == "'":
            in_str = not in_str
            out.append(c)
            i += 1
            continue
        if not in_str and text.startswith('//', i):
            j = text.find('\n', i)
            i = n if j < 0 else j
            continue
        if not in_str and text.startswith('(*', i):
            j = text.find('*)', i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def canonical_scl(text: str) -> str:
    t = strip_scl_comments(text)
    # 去掉编译器属性 { ... }（S7_Optimized_Access 等元数据）
    t = re.sub(r'\{[^{}]*\}', ' ', t)
    # 去掉 VERSION : x 行与 TIA 回读自动补的默认 TITLE 行
    t = re.sub(r'(?im)^\s*VERSION\s*:\s*\S+\s*$', ' ', t)
    t = re.sub(r'(?im)^\s*TITLE\s*=\s*"[^"]*"\s*$', ' ', t)
    # DB 成员默认值：TIA 回读会把 `X : Bool := FALSE;` 变成 `X : Bool;` + BEGIN 里 `X := FALSE;`。
    # 先保住类型只去掉 `:= FALSE`，再去掉独立的 `X := FALSE;` 语句，避免把类型名一起吃进去。
    t = re.sub(r'(?i)(:\s*[\w"]+)\s*:=\s*false\s*;', r'\1;', t)
    t = re.sub(r'(?i)\b[\w"]+\s*:=\s*false\s*;', ' ', t)
    t = t.lower()
    # 十六进制字面量去掉前导零：16#0000 == 16#0
    t = re.sub(r'16#0*([0-9a-f]+)', lambda m: '16#' + (m.group(1).lstrip('0') or '0'), t)
    # 压缩空白：标识符内部保留单空格，标点两侧空白去掉
    t = re.sub(r'\s+', ' ', t)
    t = re.sub(r'\s*([:;,.()\[\]=<>+\-*/])\s*', r'\1', t)
    return t.strip()


def collect_src_files(args):
    out = []
    for s in args:
        p = Path(s)
        if p.is_dir():
            out.extend(sorted(q for q in p.iterdir()
                              if q.is_file() and q.suffix.lower() in ('.scl', '.db', '.udt')))
        elif p.is_file():
            out.append(p)
    seen, res = set(), []
    for p in out:
        k = str(p.resolve()).lower()
        if k not in seen:
            seen.add(k)
            res.append(p)
    return res


def verify_src(src_args, after: Path) -> int:
    src_files = collect_src_files(src_args)
    if not after.is_dir():
        print(f'回读目录不存在：{after}')
        return 2
    after_files = {}
    for p in sorted(after.iterdir()):
        if p.is_file() and p.suffix.lower() in ('.scl', '.db', '.udt'):
            after_files.setdefault(p.stem.lower(), p)
    ok = bad = missing = 0
    matched_blocks = set()
    for sf in src_files:
        text = read_text(sf)
        matches = list(DECL_RE.finditer(text))
        if not matches:
            print(f'[skip] {sf.name}: 没有块定义（可能是 //@instance-db 声明文件）')
            continue
        # 一个 .scl 里常放多个块（如 20_DB.scl 有 6 个 DB、40_FB_Device.scl 有 3 个 FB）。
        # 回读导出是按块拆成独立文件，所以必须按“本块声明到下一块声明之前”切片比较，
        # 不能拿整份多块源文件去和单个回读块比（否则除最后一个块外全部误报差异）。
        for i, m in enumerate(matches):
            name, kind = m.group(2).strip(), m.group(1)
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chunk = text[m.start():end]
            matched_blocks.add(name.lower())
            af = after_files.get(name.lower())
            if af is None:
                print(f'[MISSING] {name}（源 {sf.name}）回读目录里找不到对应文件')
                missing += 1
                continue
            ca = canonical_scl(chunk)
            cb = canonical_scl(read_text(af))
            if ca == cb:
                print(f'[MATCH] {name} ({kind}) <- {sf.name} == {af.name}')
                ok += 1
                continue
            bad += 1
            print(f'[DIFF] {name} ({kind}) 源 {sf.name} vs 回读 {af.name}')
            sm = difflib.SequenceMatcher(None, ca, cb, autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != 'equal':
                    print(f'   源: ...{ca[max(0, i1 - 30):i2 + 30]}...')
                    print(f'   读: ...{cb[max(0, j1 - 30):j2 + 30]}...')
                    break
    extra = sorted(set(after_files) - matched_blocks)
    if extra:
        print('[info] 回读目录另有未在源清单里的块（如 --inst 建的实例 DB）：' + ', '.join(extra[:20]))
    print(f'结论：一致 {ok} / 差异 {bad} / 缺失 {missing}')
    if bad or missing or ok == 0:
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description='导入后回读自证')
    ap.add_argument('--xml', help='候选 SimaticML XML')
    ap.add_argument('--src', nargs='+', help='SCL 源目录或文件，可多个')
    ap.add_argument('--after', required=True, help='回读导出的 XML 或目录')
    a = ap.parse_args()
    if a.xml:
        return verify_xml(Path(a.xml), Path(a.after))
    if a.src:
        return verify_src(a.src, Path(a.after))
    ap.error('need --xml or --src')
    return 2


if __name__ == '__main__':
    sys.exit(main())