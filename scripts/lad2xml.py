#!/usr/bin/env python3
"""lad2xml.py —— 把 LAD 回路描述（JSON）转成 SimaticML XML，可直接用 Openness 导入 TIA。

为什么需要这个脚本
------------------
SCL 有文本源（.scl），LAD 没有。TIA 里 LAD 存的是 SimaticML（<FlgNet> 图结构），
外部想生成 LAD 只有这条路：生成 XML → Openness 的 Blocks.Import() 导入。

本脚本的 FlgNet 结构不是猜的，是照 D:/tia_smoke/fc_flow.xml 复现的
（那个文件导入 TIA 后编译 E=0 W=0，见 dryrun_golden.log）。

已验证可用的指令（全部来自真实导出的 XML）
----------------------------------------
  Contact（含 Negated）  Coil  SCoil  RCoil  O(或门)  A(与门)
  Eq Lt Gt Le Ge（比较）  Move（数据搬运）

未验证：定时器 TON/TOF/TP、计数器 CTU/CTD、数学指令 ADD/MUL、
       CALCULATE、移位、字逻辑。这些**不敢凭空写**（端口名和 TemplateValue 猜错就是编译错），
      要支持请先导出一个含该指令的网络 XML，再用 `export-skeleton` 提取骨架。

用法
----
    # 生成 XML
    python lad2xml.py recipe.json -o out.xml

    # 从已有 XML 提取指令骨架（用于扩展模板库）
    python lad2xml.py export-skeleton sample.xml

    # 校验 JSON 描述但不生成
    python lad2xml.py recipe.json --check

JSON 描述格式见 assets/lad_recipes.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _tiaver  # noqa: E402

NS_FLGNET = 'http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5'
NS_IFACE = 'http://www.siemens.com/automation/Openness/SW/Interface/v5'

# 已验证的比较指令
CMP_OPS = {'eq': 'Eq', 'lt': 'Lt', 'gt': 'Gt', 'le': 'Le', 'ge': 'Ge',
           'ne': 'Ne'}  # Ne 未在样例中出现，仅按命名规律推测，用时注意
CMP_VERIFIED = {'Eq', 'Lt', 'Gt', 'Le', 'Ge'}

COIL_KINDS = {'coil': 'Coil', 'set': 'SCoil', 'reset': 'RCoil'}

# 定时器类型 → 多重实例声明用的数据类型（取自 269 个真实导出块）
TIMER_DT = {'TON': 'TON_TIME', 'TOF': 'TOF_TIME', 'TP': 'TP_TIME',
            'TONR': 'TONR_TIME', 'CTU': 'CTU_INT', 'CTD': 'CTD_INT',
            'CTUD': 'CTUD_INT'}

# 数据类型 → Address Type 属性
ADDR_TYPE = {'bool': 'Bool', 'byte': 'Byte', 'word': 'Word', 'dword': 'DWord',
             'int': 'Int', 'dint': 'DInt', 'real': 'Real'}

AREA_MAP = {'i': 'Input', 'q': 'Output', 'm': 'Memory', 'pi': 'Input', 'pq': 'Output'}


# ---------------------------------------------------------------- 指令端口库
# 数据来源：TIA V19 商用模板工程（321 块）经 Openness 导出后对 269 个 XML 的实测统计。
# 有了它，端口名拼错能在本机就被拦住，而不是等 TIA 报"未知参数"。
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           os.pardir, 'assets', 'lad_instruction_schema.json')


def load_schema() -> dict:
    try:
        with open(SCHEMA_PATH, encoding='utf-8') as f:
            return json.load(f)['instructions']
    except (OSError, KeyError, json.JSONDecodeError):
        return {}          # 没有库就退化为"不校验"，不影响生成


INSTR = load_schema()


def check_ports(name: str, ports: list[str]) -> None:
    """端口名必须在实测库里出现过，否则几乎一定是拼错了。"""
    if name not in INSTR:
        raise ValueError(f'指令 {name} 不在端口库中（{len(INSTR)} 个已验证）。'
                         f'先确认大小写，或用 export-skeleton 从真实 XML 提取。')
    known = set(INSTR[name]['ports'])
    bad = [p for p in ports if p not in known]
    if bad:
        raise ValueError(f'指令 {name} 没有端口 {bad}；实测可用端口：{sorted(known)}')


# ---------------------------------------------------------------- 操作数解析
@dataclass
class Operand:
    """一个操作数：物理地址 / 全局 DB 变量 / 局部变量 / 字面量。"""
    kind: str            # 'address' | 'global' | 'local' | 'const'
    area: str = ''       # Input / Output / Memory
    dtype: str = ''      # Bool / Word / Real ...
    bit_offset: int = 0
    path: list[str] = field(default_factory=list)   # DB 符号路径
    value: str = ''
    const_type: str = 'Int'


ADDR_RE = re.compile(
    r'^%(?P<area>[IQM])(?P<width>X|B|W|D)?(?P<byte>\d+)(?:\.(?P<bit>[0-7]))?$',
    re.IGNORECASE)

WIDTH_TYPE = {'x': 'Bool', 'b': 'Byte', 'w': 'Word', 'd': 'DWord', None: 'Bool'}


def parse_operand(text: str | int | float | bool) -> Operand:
    """把 'DB_Status.EStop' / '%I1.4' / '%QW128' / 5 / '#tempVal' 解析成 Operand。

    符号路径按 '.' 拆成 Component，这是 SimaticML 表示全局 DB 变量的方式。
    """
    if isinstance(text, bool):
        return Operand(kind='const', value='TRUE' if text else 'FALSE', const_type='Bool')
    if isinstance(text, (int, float)):
        return Operand(kind='const', value=str(text),
                       const_type='Int' if isinstance(text, int) else 'Real')

    s = str(text).strip()

    m = ADDR_RE.match(s)
    if m:
        area = AREA_MAP[m.group('area').lower()]
        width = m.group('width')
        dtype = WIDTH_TYPE.get(width.lower() if width else None, 'Bool')
        byte = int(m.group('byte'))
        bit = int(m.group('bit') or 0)
        if width and width.lower() != 'x' and bit:
            raise ValueError(f'字访问不能带位号：{s}')
        return Operand(kind='address', area=area, dtype=dtype, bit_offset=byte * 8 + bit)

    if s.startswith('#'):
        return Operand(kind='local', path=s[1:].split('.'))

    if s.startswith('"'):
        # "DB_Name".Member 或 "DB_Name".Member.Sub
        head, _, tail = s.partition('"')
        s2 = head + tail
        s2 = s2.replace('"', '')
        return Operand(kind='global', path=[p for p in s2.split('.') if p])

    if '.' in s and not re.fullmatch(r'-?\d+\.\d+', s):
        return Operand(kind='global', path=[p for p in s.split('.') if p])

    # 类型化常量：T#5s / LT#1h30m / S5T#100s / B#16#0F / W#16#1234 / 16#FF
    # 这类必须走 TypedConstant，写成 LocalVariable 的话 TIA 会当成没声明过的变量。
    # 注意 '#' 开头的是局部变量，已经被上面拦掉了，这里不会误吃。
    if re.fullmatch(r'[A-Za-z0-9]*#[\w+.()\-:]+', s):
        return Operand(kind='typed', value=s)

    if re.fullmatch(r'-?\d+', s):
        return Operand(kind='const', value=s, const_type='Int')
    if re.fullmatch(r'-?\d+\.\d+', s):
        return Operand(kind='const', value=s, const_type='Real')

    raise ValueError(f'无法识别的操作数：{text!r}（DB 变量写成 DB名.字段，物理点写成 %I1.4）')


def esc(s: str) -> str:
    return (str(s).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


# ---------------------------------------------------------------- 网络构建
class Net:
    """单个网络的 FlgNet 构建器。

    UId 从 21 起、CompileUnit ID 从 10 步进 10 —— 这套编号照抄已验证的 fc_flow.xml，
    不要改，改了就不再是"验证过的配置"。
    """

    def __init__(self) -> None:
        self._uid = 21
        self.parts: list[str] = []
        self.wires: list[str] = []
        self.rail_ports: list[str] = []

    def uid(self) -> int:
        u = self._uid
        self._uid += 1
        return u

    # ---- Access 元件
    def access(self, op: Operand) -> int:
        u = self.uid()
        if op.kind == 'address':
            self.parts.append(
                f'<Access Scope="Address" UId="{u}"><Address Area="{op.area}" '
                f'Type="{op.dtype}" BitOffset="{op.bit_offset}"/></Access>')
        elif op.kind == 'global':
            comps = ''.join(f'<Component Name="{esc(c)}"/>' for c in op.path)
            self.parts.append(
                f'<Access Scope="GlobalVariable" UId="{u}"><Symbol>{comps}</Symbol></Access>')
        elif op.kind == 'local':
            comps = ''.join(f'<Component Name="{esc(c)}"/>' for c in op.path)
            self.parts.append(
                f'<Access Scope="LocalVariable" UId="{u}"><Symbol>{comps}</Symbol></Access>')
        elif op.kind == 'typed':
            self.parts.append(
                f'<Access Scope="TypedConstant" UId="{u}"><Constant>'
                f'<ConstantValue>{esc(op.value)}</ConstantValue></Constant></Access>')
        else:
            self.parts.append(
                f'<Access Scope="LiteralConstant" UId="{u}"><Constant>'
                f'<ConstantType>{op.const_type}</ConstantType>'
                f'<ConstantValue>{esc(op.value)}</ConstantValue></Constant></Access>')
        return u

    # ---- 连线
    def wire_rail(self, part_uid: int, port: str) -> None:
        self.rail_ports.append(f'<NameCon UId="{part_uid}" Name="{port}"/>')

    def wire_ident(self, acc_uid: int, part_uid: int, port: str) -> None:
        self.wires.append(
            f'<Wire UId="{self.uid()}"><IdentCon UId="{acc_uid}"/>'
            f'<NameCon UId="{part_uid}" Name="{port}"/></Wire>')

    def wire_link(self, a: tuple[int, str], b: tuple[int, str]) -> None:
        self.wires.append(
            f'<Wire UId="{self.uid()}"><NameCon UId="{a[0]}" Name="{a[1]}"/>'
            f'<NameCon UId="{b[0]}" Name="{b[1]}"/></Wire>')

    def wire_open(self, part_uid: int, port: str) -> None:
        """把端口接到一个"悬空"连接上（OpenCon）。

        有些输出端口不能留空，比如 TON 的 ET。留空的话 TIA 导入直接报
        `The connection with the name 'ET' is not connected to the object with the UID 'x'`。
        真实导出里也是这么处理的：<Wire><NameCon .../><OpenCon UId="56"/></Wire>。
        """
        self.wires.append(
            f'<Wire UId="{self.uid()}"><NameCon UId="{part_uid}" Name="{port}"/>'
            f'<OpenCon UId="{self.uid()}"/></Wire>')

    # ---- Part 元件
    def contact(self, op: Operand, negated: bool = False) -> tuple[list, tuple]:
        u = self.uid()
        a = self.access(op)
        neg = '<Negated Name="operand"/>' if negated else ''
        self.parts.append(f'<Part Name="Contact" UId="{u}">{neg}</Part>')
        self.wire_ident(a, u, 'operand')
        return [(u, 'in')], (u, 'out')

    def compare(self, op_name: str, src_type: str,
                in1: Operand, in2: Operand) -> tuple[list, tuple]:
        u = self.uid()
        a1, a2 = self.access(in1), self.access(in2)
        self.parts.append(
            f'<Part Name="{op_name}" UId="{u}">'
            f'<TemplateValue Name="SrcType" Type="Type">{src_type}</TemplateValue></Part>')
        self.wire_ident(a1, u, 'in1')
        self.wire_ident(a2, u, 'in2')
        return [(u, 'pre')], (u, 'out')

    def move(self, src: Operand, dst: Operand) -> tuple[list, tuple]:
        u = self.uid()
        a_src, a_dst = self.access(src), self.access(dst)
        self.parts.append(
            f'<Part Name="Move" UId="{u}" DisabledENO="true">'
            f'<TemplateValue Name="Card" Type="Cardinality">1</TemplateValue></Part>')
        self.wire_ident(a_src, u, 'in')
        self.wires.append(
            f'<Wire UId="{self.uid()}"><NameCon UId="{u}" Name="out1"/>'
            f'<IdentCon UId="{a_dst}"/></Wire>')
        return [(u, 'en')], (u, 'out1')

    def or_gate(self, card: int) -> tuple[list, tuple]:
        u = self.uid()
        self.parts.append(
            f'<Part Name="O" UId="{u}">'
            f'<TemplateValue Name="Card" Type="Cardinality">{card}</TemplateValue></Part>')
        return [(u, f'in{i}') for i in range(1, card + 1)], (u, 'out')

    def and_gate(self, card: int) -> tuple[list, tuple]:
        u = self.uid()
        self.parts.append(
            f'<Part Name="A" UId="{u}">'
            f'<TemplateValue Name="Card" Type="Cardinality">{card}</TemplateValue></Part>')
        return [(u, f'in{i}') for i in range(1, card + 1)], (u, 'out')

    def coil(self, kind: str, op: Operand) -> tuple[list, tuple]:
        u = self.uid()
        a = self.access(op)
        self.parts.append(f'<Part Name="{COIL_KINDS[kind]}" UId="{u}"/>')
        self.wire_ident(a, u, 'operand')
        return [(u, 'in')], (u, 'out')

    # ---- 通用指令（指令盒 / 定时器）
    def call(self, name: str,
             inputs: dict[str, Operand] | None = None,
             outputs: dict[str, Operand] | None = None,
             tv: dict[str, str] | None = None,
             instance: list[str] | None = None,
             entry_port: str | None = None,
             exit_port: str | None = None) -> tuple[list, tuple | None]:
        """放置任意一条指令。

        entry_port / exit_port 是"能流侧"的端口：左侧能流接 entry_port，
        出口从 exit_port 取。定时器是 IN → Q，指令盒是 en → eno，
        纯输出型（Scale_X 的 out 直接给变量）可以不给 exit_port。

        端口名一律过 check_ports()，拼错在生成阶段就报，不到 TIA 再发现。
        """
        inputs = inputs or {}
        outputs = outputs or {}
        tv = dict(tv or {})
        used = list(inputs) + list(outputs)
        for p in (entry_port, exit_port):
            if p:
                used.append(p)
        check_ports(name, used)

        # 可变参数的指令必须给 Card（基数），否则 TIA 报
        # "The node 'TemplateValue' with the name 'Card' ... is missing"。
        # 基数按实际用到的 in1..inN 个数推，推不出来按 2。
        spec_tv = INSTR.get(name, {}).get('template_values', {})
        if 'Card' in spec_tv and 'Card' not in tv:
            card = len([p for p in inputs if re.fullmatch(r'in\d+', p)])
            tv['Card'] = str(max(card, 2))

        u = self.uid()
        inner = ''
        if instance:
            # 多重实例：<Instance Scope="LocalVariable"><Component Name="T"/></Instance>
            iu = self.uid()
            comps = ''.join(f'<Component Name="{esc(c)}"/>' for c in instance)
            inner += f'<Instance Scope="LocalVariable" UId="{iu}">{comps}</Instance>'
        for k, v in (tv or {}).items():
            spec = INSTR.get(name, {}).get('template_values', {}).get(k)
            if spec is None:
                raise ValueError(
                    f'指令 {name} 没有模板参数 {k}；'
                    f'实测可用：{sorted(INSTR.get(name, {}).get("template_values", {}))}')
            inner += f'<TemplateValue Name="{k}" Type="{spec["type"]}">{esc(v)}</TemplateValue>'

        ver = ' Version="1.0"' if instance else ''
        self.parts.append(f'<Part Name="{name}"{ver} UId="{u}">{inner}</Part>' if inner
                          else f'<Part Name="{name}" UId="{u}"/>')

        for port, op in inputs.items():
            self.wire_ident(self.access(op), u, port)
        for port, op in outputs.items():
            a = self.access(op)
            self.wires.append(f'<Wire UId="{self.uid()}"><NameCon UId="{u}" Name="{port}"/>'
                              f'<IdentCon UId="{a}"/></Wire>')

        entries = [(u, entry_port)] if entry_port else []
        exitp = (u, exit_port) if exit_port else None
        return entries, exitp

    # ---- 输出
    def xml(self) -> str:
        rail = ''
        if self.rail_ports:
            rail = f'<Wire UId="{self.uid()}"><Powerrail/>{"".join(self.rail_ports)}</Wire>'
        return (f'<FlgNet xmlns="{NS_FLGNET}"><Parts>{"".join(self.parts)}</Parts>'
                f'<Wires>{rail}{"".join(self.wires)}</Wires></FlgNet>')


# ---------------------------------------------------------------- 表达式展开
def emit(net: Net, node: Any) -> tuple[list[tuple[int, str]], tuple[int, str]]:
    """递归展开一个布尔表达式，返回 (需要接电源/上级的入口, 出口)。

    语义对应 LAD 的图结构：
      AND = 串联，前一个的 out 接到后一个的所有入口
      OR  = 并联，各分支入口都接上级，出口汇到或门
    """
    if isinstance(node, str):
        return net.contact(parse_operand(node))

    if not isinstance(node, dict):
        raise ValueError(f'表达式节点必须是字符串或对象：{node!r}')

    # {"not": "..."} —— 常闭触点
    if 'not' in node:
        return net.contact(parse_operand(node['not']), negated=True)

    # {"contact": "...", "negated": true}
    if 'contact' in node:
        return net.contact(parse_operand(node['contact']),
                           negated=bool(node.get('negated')))

    # 比较：{"eq": [a, b], "type": "Int"}
    for key, op_name in CMP_OPS.items():
        if key in node:
            if op_name not in CMP_VERIFIED:
                raise ValueError(
                    f'比较指令 {op_name} 未在真实导出样例中出现过，'
                    f'不能保证端口名正确。已确证可用的：{sorted(CMP_VERIFIED)}')
            args = node[key]
            if not isinstance(args, list) or len(args) != 2:
                raise ValueError(f'{key} 需要两个操作数：[a, b]')
            src_type = node.get('type', 'Int')
            if src_type not in ('Int', 'DInt', 'Real'):
                raise ValueError(f'比较的 type 只支持 Int/DInt/Real，收到 {src_type}')
            return net.compare(op_name, src_type, parse_operand(args[0]), parse_operand(args[1]))

    # 逻辑门
    if 'and' in node or 'or' in node:
        key = 'and' if 'and' in node else 'or'
        items = node[key]
        if not isinstance(items, list) or len(items) < 2:
            raise ValueError(f'{key} 至少需要两项')

        results = [emit(net, it) for it in items]

        if key == 'and':
            # 串联：把前一个的出口接到后一个的所有入口
            entries = list(results[0][0])
            for i in range(1, len(results)):
                for port in results[i][0]:
                    net.wire_link(results[i - 1][1], port)
            return entries, results[-1][1]

        # 并联：各分支入口全部上抛，出口汇到一个或门
        entries = [p for e, _ in results for p in e]
        gate_entries, gate_exit = net.or_gate(len(results))
        for i, (_, exitp) in enumerate(results):
            net.wire_link(exitp, gate_entries[i])
        return entries, gate_exit

    raise ValueError(f'不认识的表达式节点：{list(node.keys())}')


def build_network(net_spec: dict, explain: bool = False) -> tuple[str, str]:
    """生成单个网络的 CompileUnit XML，返回 (xml 片段, 说明)。"""
    title = net_spec.get('title', '')
    out = net_spec.get('out')
    if not out:
        raise ValueError(f'网络「{title}」缺少 out 字段')

    net = Net()
    notes: list[str] = []

    logic = net_spec.get('logic')
    if logic is not None:
        entries, exitp = emit(net, logic)
        # 顶层入口接电源轨
        for uid, port in entries:
            net.wire_rail(uid, port)
    else:
        exitp = None

    # 判定顺序有讲究：timer 可能同时带 coil（TON 的 Q 驱动线圈），
    # 必须先看 timer，否则会被当普通线圈处理，定时器整个丢掉。
    if 'timer' in out:
        t = out['timer']
        name = t.get('kind', 'TON')
        inst = t['instance']
        if isinstance(inst, str):
            inst = [inst]
        inputs = {}
        if t.get('pt'):
            inputs['PT'] = parse_operand(t['pt'])
        outputs = {}
        if t.get('et'):
            outputs['ET'] = parse_operand(t['et'])

        ent, tm_exit = net.call(name, inputs=inputs, outputs=outputs,
                                tv={'time_type': t.get('time_type', 'Time')},
                                instance=inst, entry_port='IN', exit_port='Q')
        tu = ent[0][0] if ent else None

        if exitp and ent:
            net.wire_link(exitp, ent[0])
        elif ent:
            net.wire_rail(ent[0][0], ent[0][1])

        # ET 不能留空，没指定变量就接悬空端
        if tu is not None and not t.get('et'):
            net.wire_open(tu, 'ET')

        # Q 的去向：优先接到本网络的线圈，否则直接写变量，都没有就接悬空端
        if 'coil' in out and tm_exit:
            kind = out.get('kind', 'coil')
            coil_entries, _ = net.coil(kind, parse_operand(out['coil']))
            net.wire_link(tm_exit, coil_entries[0])
            notes.append(f'{name}({t["instance"]}) Q → {COIL_KINDS[kind]} {out["coil"]}')
        elif t.get('q') and tm_exit:
            a = net.access(parse_operand(t['q']))
            net.wires.append(f'<Wire UId="{net.uid()}"><NameCon UId="{tm_exit[0]}" '
                             f'Name="{tm_exit[1]}"/><IdentCon UId="{a}"/></Wire>')
            notes.append(f'{name}({t["instance"]}) PT={t.get("pt")} Q → {t["q"]}')
        else:
            if tu is not None:
                net.wire_open(tu, 'Q')
            notes.append(f'{name}({t["instance"]}) PT={t.get("pt")}（Q 悬空）')

    elif 'box' in out:
        b = out['box']
        name = b['name']
        kind = INSTR.get(name, {}).get('kind', 'box')
        entry_port = 'pre' if kind in ('compare', 'range') else 'en'
        exit_port = 'out' if kind in ('compare', 'range') else 'eno'

        # 比较类指令的结果要落到线圈上，所以"自己写变量"和"接线圈"只能选一个
        want_coil = 'coil' in out
        inputs = {p: parse_operand(v) for p, v in (b.get('in') or {}).items()}
        outputs = {} if want_coil else {
            p: parse_operand(v) for p, v in (b.get('out') or {}).items()}
        tv = b.get('tv') or {}

        ent, bx_exit = net.call(name, inputs=inputs, outputs=outputs, tv=tv,
                                entry_port=entry_port, exit_port=exit_port)

        if exitp and ent:
            net.wire_link(exitp, ent[0])
        elif ent:
            net.wire_rail(ent[0][0], ent[0][1])

        note = f'{name}({",".join(inputs)})'
        if want_coil and bx_exit:
            ckind = out.get('kind', 'coil')
            coil_entries, _ = net.coil(ckind, parse_operand(out['coil']))
            net.wire_link(bx_exit, coil_entries[0])
            note += f' → {COIL_KINDS[ckind]} {out["coil"]}'
        elif b.get('out'):
            note += ' → ' + ', '.join(str(v) for v in b['out'].values())
        notes.append(note)

    elif 'coil' in out:
        kind = out.get('kind', 'coil')
        if kind not in COIL_KINDS:
            raise ValueError(f'不认识的线圈类型 {kind}，可选 {list(COIL_KINDS)}')
        coil_entries, _ = net.coil(kind, parse_operand(out['coil']))
        if exitp:
            net.wire_link(exitp, coil_entries[0])
        else:
            net.wire_rail(coil_entries[0][0], coil_entries[0][1])
        notes.append(f'{COIL_KINDS[kind]} → {out["coil"]}')

    elif 'move' in out:
        mv = out['move']
        mv_entries, _ = net.move(parse_operand(mv['src']), parse_operand(mv['dst']))
        if exitp:
            net.wire_link(exitp, mv_entries[0])
        else:
            net.wire_rail(mv_entries[0][0], mv_entries[0][1])
        notes.append(f'Move {mv["src"]} → {mv["dst"]}')

    else:
        raise ValueError(f'网络「{title}」的 out 只支持 timer / box / coil / move，收到 {list(out)}')

    return net.xml(), '; '.join(notes)


# ---------------------------------------------------------------- 块骨架
def build_interface(iface: dict, btype: str = 'FC') -> str:
    """生成 <Interface> 的 Sections。

    段落顺序照抄真实导出：Input / Output / InOut / Static / Temp / Constant。
    Static 成员可带 version（定时器等多重实例声明需要，如 TON_TIME 要 Version="1.0"）。

    Return 段**只有 FC 才有**。给 FB 带上 Return 会直接被 TIA 拒绝：
    `The Openness import failed: "Return"部分对此块无效` —— 这是实测踩到的。
    """
    def section(name: str, members: list) -> str:
        if not members:
            return f'<Section Name="{name}"/>'
        inner = ''.join(
            f'<Member Name="{esc(m["name"])}" Datatype="{esc(m["type"])}"'
            + (f' Version="{m["version"]}"' if m.get('version') else '')
            + '/>'
            for m in members)
        return f'<Section Name="{name}">{inner}</Section>'

    # 三种块的接口段不一样，弄错 TIA 会明确拒绝：
    #   FC 有 Return、无 Static   —— 报 "Static"部分对此块无效
    #   FB 有 Static、无 Return   —— 报 "Return"部分对此块无效
    #   OB 两者都没有
    parts = [section('Input', iface.get('input', [])),
             section('Output', iface.get('output', [])),
             section('InOut', iface.get('inout', []))]
    if btype == 'FB':
        parts.append(section('Static', iface.get('static', [])))
    parts.append(section('Temp', iface.get('temp', [])))
    parts.append(section('Constant', iface.get('constant', [])))
    if btype == 'FC':
        parts.append('<Section Name="Return"><Member Name="Ret_Val" Datatype="'
                     + esc(iface.get('return', 'Void')) + '"/></Section>')

    return (f'<Interface><Sections xmlns="{NS_IFACE}">'
            + ''.join(parts) + '</Sections></Interface>')


def build_document(spec: dict, engineering_version: int) -> str:
    """生成完整的 SimaticML 文档。"""
    blk = spec['block']
    btype = blk.get('type', 'FC').upper()
    if btype not in ('FC', 'FB', 'OB'):
        raise ValueError(f'块类型只支持 FC/FB/OB，收到 {btype}')

    tag = {'FC': 'SW.Blocks.FC', 'FB': 'SW.Blocks.FB', 'OB': 'SW.Blocks.OB'}[btype]

    networks = spec.get('networks', [])
    if not networks:
        raise ValueError('至少需要一个网络')

    # 定时器要多重实例，实例没声明就没地方放。自动补上，省得忘了导入才报错。
    # 只处理单级实例名；多级（如 T.ALM_HH 这种 Struct 内的）留给用户自己声明。
    if btype == 'FB':
        iface = blk.setdefault('interface', {})
        static = iface.setdefault('static', [])
        declared = {m['name'] for m in static}
        for ns in networks:
            t = (ns.get('out') or {}).get('timer')
            if not t:
                continue
            inst = t['instance']
            if isinstance(inst, str):
                inst = [inst]
            if len(inst) != 1 or inst[0] in declared:
                continue
            dt = TIMER_DT.get(t.get('kind', 'TON'))
            if not dt:
                continue
            static.append({'name': inst[0], 'type': dt, 'version': '1.0'})
            declared.add(inst[0])

    iface_xml = build_interface(blk.get('interface', {}), btype)

    networks = spec.get('networks', [])
    if not networks:
        raise ValueError('至少需要一个网络')

    cu_parts = []
    cu_id = 10
    notes = []
    for ns in networks:
        try:
            flg, note = build_network(ns)
        except ValueError as e:
            raise ValueError(f'第 {cu_id // 10} 个网络：{e}') from e
        title = esc(ns.get('title', ''))
        cu_parts.append(
            f'<SW.Blocks.CompileUnit ID="{cu_id}" CompositionName="CompileUnits">'
            f'<AttributeList><NetworkSource>{flg}</NetworkSource>'
            f'<ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>'
            f'<ObjectList>'
            f'<MultilingualText ID="{cu_id + 1}" CompositionName="Comment"><ObjectList>'
            f'<MultilingualTextItem ID="{cu_id + 2}" CompositionName="Items"><AttributeList>'
            f'<Culture>zh-CN</Culture><Text/></AttributeList></MultilingualTextItem>'
            f'</ObjectList></MultilingualText>'
            f'<MultilingualText ID="{cu_id + 3}" CompositionName="Title"><ObjectList>'
            f'<MultilingualTextItem ID="{cu_id + 4}" CompositionName="Items"><AttributeList>'
            f'<Culture>zh-CN</Culture><Text>{title}</Text></AttributeList>'
            f'</MultilingualTextItem></ObjectList></MultilingualText>'
            f'</ObjectList></SW.Blocks.CompileUnit>')
        notes.append(f'  N{cu_id // 10:<2} {ns.get("title", ""):<28} {note}')
        cu_id += 10

    comment = esc(blk.get('comment', ''))
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Document>\n'
        f'  <Engineering version="V{int(engineering_version)}" />\n'
        f'  <{tag} ID="0">\n'
        '    <AttributeList>\n'
        '      <AutoNumber>false</AutoNumber>\n'
        f'      {iface_xml}\n'
        '      <MemoryLayout>Optimized</MemoryLayout>\n'
        f'      <Name>{esc(blk["name"])}</Name>\n'
        '      <Namespace/>\n'
        f'      <Number>{int(blk.get("number", 1))}</Number>\n'
        '      <ProgrammingLanguage>LAD</ProgrammingLanguage>\n'
        '      <SetENOAutomatically>false</SetENOAutomatically>\n'
        '    </AttributeList>\n'
        '    <ObjectList>\n'
        '      <MultilingualText ID="1" CompositionName="Comment">\n'
        '        <ObjectList><MultilingualTextItem ID="2" CompositionName="Items">\n'
        f'          <AttributeList><Culture>zh-CN</Culture><Text>{comment}</Text>'
        '</AttributeList>\n'
        '        </MultilingualTextItem></ObjectList>\n'
        '      </MultilingualText>\n'
        f'      {chr(10).join("      " + p for p in cu_parts)}\n'
        '    </ObjectList>\n'
        f'  </{tag}>\n'
        '</Document>\n')

    return doc, notes


# ---------------------------------------------------------------- 自检
def validate_xml(xml: str) -> None:
    """良构性自检 + 关键约束检查。生成坏 XML 比不生成更糟。

    关键区分（踩过的坑）：FlgNet 里有两类 UId
      * 定义：Access / Part / Wire 自己带的 UId
      * 引用：NameCon / IdentCon 带的 UId，指向 Part 或 Access
    把引用也算成定义，会误报"UId 重复"——每个 NameCon 都在重复它的 Part 的 UId。
    """
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise SystemExit(f'生成的 XML 不良构：{e}')

    DEF_TAGS = ('Access', 'Part', 'Wire')

    for flg in root.iter(f'{{{NS_FLGNET}}}FlgNet'):
        defined: list[str] = []
        refs: list[tuple[str, str]] = []

        for elem in flg.iter():
            tag = elem.tag.split('}')[-1]
            uid = elem.get('UId')
            if uid is None:
                continue
            if tag in DEF_TAGS:
                defined.append(uid)
            elif tag in ('NameCon', 'IdentCon'):
                refs.append((tag, uid))

        dup = {u for u in defined if defined.count(u) > 1}
        if dup:
            raise SystemExit(f'FlgNet 内 UId 重复定义：{sorted(dup)}（TIA 会拒绝导入）')

        defined_set = set(defined)
        for tag, uid in refs:
            if uid not in defined_set:
                raise SystemExit(f'{tag} 引用了不存在的 UId={uid}')


# ---------------------------------------------------------------- 骨架提取
def export_skeleton(xml_path: str) -> None:
    """从已导出的 XML 里提取指令骨架，用于扩展模板库。

    这是"技能自我扩展"的入口：遇到不支持的指令，先在 TIA 里手画一个网络、
    导出 XML，再跑这个命令，就能知道该指令的 Part 名、端口名、TemplateValue 长什么样。
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()
    seen: dict[str, dict] = {}

    for flg in root.iter(f'{{{NS_FLGNET}}}FlgNet'):
        ports: dict[str, set[str]] = {}
        for con in flg.iter():
            tag = con.tag.split('}')[-1]
            if tag == 'NameCon':
                ports.setdefault(con.get('UId'), set()).add(con.get('Name'))
        for part in flg.iter(f'{{{NS_FLGNET}}}Part'):
            name = part.get('Name')
            uid = part.get('UId')
            info = seen.setdefault(name, {'ports': set(), 'templates': set(), 'count': 0})
            info['count'] += 1
            info['ports'] |= ports.get(uid, set())
            for tv in part.iter(f'{{{NS_FLGNET}}}TemplateValue'):
                info['templates'].add(f'{tv.get("Name")}({tv.get("Type")})')

    print(f'从 {xml_path} 提取到 {len(seen)} 种指令：\n')
    for name in sorted(seen):
        i = seen[name]
        print(f'  {name:<12} 出现 {i["count"]} 次')
        print(f'    端口: {", ".join(sorted(i["ports"])) or "（无连接）"}')
        if i['templates']:
            print(f'    模板值: {", ".join(sorted(i["templates"]))}')
    print('\n要把某个指令加进模板库，按上面的端口名在 lad2xml.py 里照抄一个方法即可。')


# ---------------------------------------------------------------- 入口
def main() -> int:
    ap = argparse.ArgumentParser(description='LAD JSON → SimaticML XML')
    ap.add_argument('spec', help='回路描述 JSON 文件')
    ap.add_argument('-o', '--output', help='输出 XML 路径（缺省与输入同名）')
    ap.add_argument('--check', action='store_true', help='只校验不写文件')
    ap.add_argument('--skeleton', action='store_true',
                    help='把 spec 当成已导出的 XML，提取指令骨架')
    ap.add_argument('--version', default='',
                    help='目标 TIA Portal 版本（如 V19）。缺省从本机已装 Portal 探测；'
                         '探测不到就报错，不静默用某个默认版本')
    args = ap.parse_args()

    if args.skeleton:
        export_skeleton(args.spec)
        return 0

    try:
        eng_ver = _tiaver.resolve_engineering_version(args.version)
    except (ValueError, RuntimeError) as e:
        print(f'版本解析失败：{e}', file=sys.stderr)
        return 2

    try:
        with open(args.spec, encoding='utf-8') as f:
            spec = json.load(f)
    except json.JSONDecodeError as e:
        print(f'JSON 解析失败：{e}', file=sys.stderr)
        return 2

    try:
        xml, notes = build_document(spec, eng_ver)
    except (ValueError, KeyError) as e:
        print(f'描述有误：{e}', file=sys.stderr)
        return 2

    validate_xml(xml)

    print(f'Engineering 版本：V{eng_ver}（{"显式 --version" if args.version else "本机探测"}）')
    print(f'块 {spec["block"]["name"]}  {len(spec.get("networks", []))} 个网络')
    for n in notes:
        print(n)

    if args.check:
        print('\n--check 模式，未写文件')
        return 0

    out = args.output or re.sub(r'\.json$', '', args.spec) + '.xml'
    with open(out, 'w', encoding='utf-8') as f:
        f.write(xml)
    print(f'\n已写入 {out}')
    print('导入：powershell -File lad_import.ps1 -Xml <该文件> -Project <ap19 路径>')
    return 0


if __name__ == '__main__':
    sys.exit(main())
