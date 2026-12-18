#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scl_from_xml.py -- 把 lad_import.ps1 -Export 导出的 SimaticML XML 转回 .scl 外部源。

用途：改现有工程。
    1) powershell -File lad_import.ps1 -Export <xml目录> -Project <工程.ap19>   （只读）
    2) python scl_from_xml.py <xml目录> <输出源码目录>
    3) 改 .scl -> check_scl.py -> diff_blocks.py -> deploy_scl.py --merge ...
       同名块被覆盖；源目录里没有的块原封不动。

支持：SW.Blocks.FC / FB / OB（ProgrammingLanguage=SCL）与 GlobalDB。
      SW.Blocks.InstanceDB 只写一条 `//@instance-db DB = FB` 声明（import 仍需 --inst）。
不支持：LAD/FBD 块、UDT、受保护的块（-Export 已经把它们跳过或只导出接口）。

真机往返实测（V19 Update 4，2026-12-16）：
  - 22 个块（16 个 SCL 代码块 + 6 个全局 DB；另 1 个实例 DB 只出声明）转回
    -> deploy --merge -> 编译 0 errors；再导出比对：16 个 SCL 的代码 token 流 16/16 一致，
    接口 21/22 一致（仅 OB1 的 Title/注释不同，见下）。
  - 压力块 FB_Stress（FOR/CASE/WHILE/REPEAT/数组下标/STRING/多重背景 TON）
    与 DB_Stress（嵌套 Struct / Array / 初值）往返后 XML 规范形完全一致。

已知损耗（导出 XML 里本来就没有，转不回去）：
  - 块 Title（OB1 的 "Main Program Sweep (Cycle)" 会丢；SCL 外部源没有写 Title 的语法）
  - DB 的 NON_RETAIN / RETAIN（XML 不导出这项属性）
  - VERSION 固定写 0.1（XML 不带块头版本）
  - 块注释以 `// ` 重新写入，重导后每行可能多 1~2 个空格缩进
  - FB 静态成员里系统 FB 实例的 Version（如 TON_TIME 1.0）不写，按 TIA 默认版本
"""
import os
import re
import sys
import xml.etree.ElementTree as ET


def L(tag):
    return tag.split('}')[-1] if '}' in tag else tag


def qname(name):
    """SCL 标识符按需加引号。"""
    if re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', name or ''):
        return name
    return '"' + name + '"'


def has_quotes(comp):
    for ch in comp:
        if L(ch.tag) == 'BooleanAttribute' and ch.attrib.get('Name') == 'HasQuotes':
            return (ch.text or '').strip().lower() == 'true'
    return False


class Conv:
    def __init__(self, kind):
        self.kind = kind  # FC / FB / OB / DB

    # ---------- symbols (Component may carry array subscripts as children) ----------
    def comp_out(self, comp, out):
        nm = comp.attrib.get('Name', '')
        out.append('"%s"' % nm if has_quotes(comp) else nm)
        for ch in comp:
            if L(ch.tag) == 'BooleanAttribute':
                continue
            self.emit(ch, out)

    def sym_out(self, sym, out):
        for ch in sym:
            ln = L(ch.tag)
            if ln == 'Component':
                self.comp_out(ch, out)
            elif ln == 'Token':
                out.append(ch.attrib.get('Text', ''))
            elif ln == 'Symbol':
                self.sym_out(ch, out)
            else:
                self.emit(ch, out)

    # ---------- token stream ----------
    def emit_all(self, nodes, out):
        for n in nodes:
            self.emit(n, out)

    def emit(self, n, out):
        ln = L(n.tag)
        if ln == 'Blank':
            out.append(' ' * int(n.attrib.get('Num', '1')))
        elif ln == 'NewLine':
            out.append('\n' * int(n.attrib.get('Num', '1')))
        elif ln == 'Token':
            out.append(n.attrib.get('Text', ''))
        elif ln == 'LineComment':
            txt = ''.join((x.text or '') for x in n if L(x.tag) == 'Text')
            out.append('//' + txt)
        elif ln == 'Text':
            out.append(n.text or '')  # REGION label (LineComment 的 Text 在上面已消费)
        elif ln == 'Access':
            self.emit_access(n, out)
        elif ln == 'Parameter':
            out.append(n.attrib.get('Name', ''))
            self.emit_all(list(n), out)
        elif ln == 'NamelessParameter':
            self.emit_all(list(n), out)
        elif ln == 'Instruction':
            nm = n.attrib.get('Name')
            if nm:
                out.append(nm)
            self.emit_all(list(n), out)
        elif ln == 'StructuredText':
            self.emit_all(list(n), out)
        else:
            raise ValueError('unknown token-stream element: ' + ln)

    def emit_access(self, n, out):
        scope = n.attrib.get('Scope', '')
        kids = list(n)
        if scope == 'Call':
            for k in kids:
                if L(k.tag) == 'CallInfo':
                    self.emit_callinfo(k, out)
                else:
                    self.emit(k, out)
            return
        tmp = []
        for k in kids:
            ln = L(k.tag)
            if ln == 'Symbol':
                self.sym_out(k, tmp)
            elif ln == 'Constant':
                cv = None
                for c2 in k:
                    if L(c2.tag) == 'ConstantValue':
                        cv = c2.text or ''
                tmp.append(k.attrib.get('Name', '') if cv is None else cv)
        text = ''.join(tmp)
        if scope in ('LocalVariable', 'LocalConstant'):
            # FC 的返回值在 SCL 源里就是 `#FC名`；写成 "FC名" 会报 Invalid assignment（实测）
            out.append('#' + text if not text.startswith('#') else text)
        else:
            out.append(text)

    def emit_callinfo(self, ci, out):
        inst = None
        for k in ci:
            if L(k.tag) == 'Instance':
                inst = k
                break
        if inst is not None:
            sc = inst.attrib.get('Scope', 'LocalVariable')
            tmp = []
            self.sym_out(inst, tmp)
            path = ''.join(tmp)
            out.append(('#' + path) if sc == 'LocalVariable' else path)
        else:
            nm = ci.attrib.get('Name', '')
            if nm:
                out.append('"%s"' % nm)
        for k in ci:
            if L(k.tag) == 'Instance':
                continue
            self.emit(k, out)

    # ---------- interface ----------
    def render_member(self, m, ind, out_lines):
        name = qname(m.attrib.get('Name', ''))
        dt = m.attrib.get('Datatype', '')
        comment = ''
        start = None
        nested = [c for c in m if L(c.tag) == 'Member']
        for c in m:
            ln = L(c.tag)
            if ln == 'Comment':
                for t in c.iter():
                    if L(t.tag) == 'MultiLanguageText':
                        comment = (t.text or '').strip()
                        break
            elif ln == 'StartValue':
                start = (c.text or '').strip()
        if nested:
            out_lines.append('%s%s : %s' % (ind, name, dt if dt else 'Struct'))
            for c in nested:
                self.render_member(c, ind + '   ', out_lines)
            out_lines.append('%sEND_STRUCT;%s' % (
                ind, ('   // ' + comment.replace('\n', ' ')) if comment else ''))
            return
        line = '%s%s : %s' % (ind, name, dt)
        if start is not None and start != '':
            line += ' := %s' % start
        line += ';'
        if comment:
            line += '   // ' + comment.replace('\n', ' ')
        out_lines.append(line)

    def render_section(self, sec, out_lines):
        if self.kind == 'DB':
            return
        sname = sec.attrib.get('Name', '')
        members = [c for c in sec if L(c.tag) == 'Member']
        members = [m for m in members if m.attrib.get('Informative') != 'true']
        if not members:
            return
        KEY = {'Input': 'VAR_INPUT', 'Output': 'VAR_OUTPUT', 'InOut': 'VAR_IN_OUT',
               'Temp': 'VAR_TEMP', 'Constant': 'VAR CONSTANT'}
        if self.kind == 'FB' and sname == 'Static':
            head = 'VAR'
        else:
            head = KEY.get(sname)
        if not head:
            return
        out_lines.append(head)
        for m in members:
            self.render_member(m, '   ', out_lines)
        out_lines.append('END_VAR')


def convert_file(path):
    root = ET.parse(path).getroot()
    blk = None
    for c in root:
        if L(c.tag).startswith('SW.Blocks'):
            blk = c
            break
    if blk is None:
        raise ValueError('no SW.Blocks.* element in ' + os.path.basename(path))
    kind = L(blk.tag).split('.')[-1]  # FC / FB / OB / GlobalDB / InstanceDB
    if kind == 'InstanceDB':
        nm = ''
        of = ''
        for a in blk.iter():
            if L(a.tag) == 'Name' and not nm:
                nm = (a.text or '').strip()
            elif L(a.tag) == 'InstanceOfName' and not of:
                of = (a.text or '').strip()
        if not (nm and of):
            raise ValueError('InstanceDB without name / InstanceOfName')
        return ('//@instance-db %s = %s\n'
                '// instance DB: generated by Openness, not by SCL source.\n'
                '// deploy: python deploy_scl.py ... --inst %s=%s\n' % (nm, of, nm, of))
    if kind == 'GlobalDB':
        kind = 'DB'

    al = None
    ol = None
    for c in blk:
        if L(c.tag) == 'AttributeList':
            al = c
        elif L(c.tag) == 'ObjectList':
            ol = c
    attrs = {}
    iface = None
    for a in al:
        if L(a.tag) == 'Interface':
            for s in a:
                if L(s.tag).endswith('Sections'):
                    iface = s
        else:
            attrs[L(a.tag)] = (a.text or '').strip()
    lang = attrs.get('ProgrammingLanguage', '')
    name = attrs.get('Name', '')
    if kind not in ('DB', 'FC', 'FB', 'OB'):
        raise ValueError('%s: block kind %s not supported' % (name, kind))
    if kind != 'DB' and lang != 'SCL':
        raise ValueError('%s: ProgrammingLanguage=%s is not SCL (LAD/FBD not supported)' % (name, lang))

    sections = {}
    if iface is not None:
        for s in iface:
            if L(s.tag) == 'Section':
                sections[s.attrib.get('Name', '')] = s

    conv = Conv(kind)
    title = ''
    comment = ''
    code_units = []
    if ol is not None:
        for c in ol:
            ln = L(c.tag)
            if ln == 'MultilingualText':
                cn = c.attrib.get('CompositionName', '')
                txt = ''
                for t in c.iter():
                    if L(t.tag) == 'Text':
                        txt = t.text or ''
                        break
                if cn == 'Comment':
                    comment = txt
                elif cn == 'Title':
                    title = txt
            elif ln == 'SW.Blocks.CompileUnit':
                code_units.append(c)

    hdr = []
    if comment.strip():
        for line in comment.splitlines():
            hdr.append('// ' + line)
    if title.strip():
        for line in title.splitlines():
            hdr.append('// ' + line)

    opt = 'TRUE' if attrs.get('MemoryLayout', 'Optimized') == 'Optimized' else 'FALSE'

    head = []
    if kind == 'FB':
        head.append('FUNCTION_BLOCK "%s"' % name)
        head.append("{ S7_Optimized_Access := '%s' }" % opt)
        head.append('VERSION : 0.1')
        for sname in ('Input', 'Output', 'InOut', 'Static', 'Temp', 'Constant'):
            if sname in sections:
                conv.render_section(sections[sname], head)
        head.append('BEGIN')
    elif kind == 'FC':
        ret = 'Void'
        rs = sections.get('Return')
        if rs is not None:
            for m in rs:
                if L(m.tag) == 'Member':
                    ret = m.attrib.get('Datatype', 'Void')
        head.append('FUNCTION "%s" : %s' % (name, ret))
        head.append("{ S7_Optimized_Access := '%s' }" % opt)
        head.append('VERSION : 0.1')
        for sname in ('Input', 'Output', 'InOut', 'Temp', 'Constant'):
            if sname in sections:
                conv.render_section(sections[sname], head)
        head.append('BEGIN')
    elif kind == 'OB':
        head.append('ORGANIZATION_BLOCK "%s"' % name)
        head.append("{ S7_Optimized_Access := '%s' }" % opt)
        head.append('VERSION : 0.1')
        for sname in ('Temp', 'Constant'):
            if sname in sections:
                conv.render_section(sections[sname], head)
        head.append('BEGIN')
    elif kind == 'DB':
        head.append('DATA_BLOCK "%s"' % name)
        head.append("{ S7_Optimized_Access := '%s' }" % opt)
        head.append('VERSION : 0.1')
        head.append('   STRUCT')
        st = sections.get('Static')
        if st is not None:
            for m in st:
                if L(m.tag) == 'Member':
                    conv.render_member(m, '      ', head)
        head.append('   END_STRUCT;')
        head.append('BEGIN')
        head.append('END_DATA_BLOCK')
        return ('\n'.join(hdr) + '\n\n' if hdr else '') + '\n'.join(head) + '\n'

    tok = []
    for cu in code_units:
        ns = None
        for c in cu.iter():
            if L(c.tag) == 'StructuredText':
                ns = c
                break
        if ns is None:
            continue
        conv.emit_all(list(ns), tok)
    end = {'FB': 'END_FUNCTION_BLOCK', 'FC': 'END_FUNCTION', 'OB': 'END_ORGANIZATION_BLOCK'}[kind]
    tail = ''.join(tok)
    if tail and not tail.endswith('\n'):
        tail += '\n'
    return ('\n'.join(hdr) + '\n' if hdr else '') + '\n'.join(head) + '\n' + tail + end + '\n'


def main():
    if len(sys.argv) < 3:
        print('usage: scl_from_xml.py <xml_dir_or_file> <out_dir>')
        raise SystemExit(2)
    src = sys.argv[1]
    dst = sys.argv[2]
    os.makedirs(dst, exist_ok=True)
    if os.path.isdir(src):
        files = [os.path.join(src, f) for f in sorted(os.listdir(src)) if f.lower().endswith('.xml')]
    else:
        files = [src]
    ok = 0
    skipped = 0
    for f in files:
        try:
            body = convert_file(f)
        except Exception as e:
            print('[SKIP] %s : %s' % (os.path.basename(f), e))
            skipped += 1
            continue
        base = os.path.splitext(os.path.basename(f))[0] + '.scl'
        with open(os.path.join(dst, base), 'w', encoding='utf-8', newline='\r\n') as fh:
            fh.write(body)
        ok += 1
        print('[OK] %s -> %s (%d chars)' % (os.path.basename(f), base, len(body)))
    print('converted=%d skipped=%d' % (ok, skipped))


if __name__ == '__main__':
    main()