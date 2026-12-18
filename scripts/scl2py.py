#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCL → Python 转译器  v1.0

把 SCL 的 FB/FC 转成可执行的 Python 类，用于在 PC 上跑单元测试，不需要
TIA Portal、不需要 PLCSIM、不需要许可证。

设计取舍（照搬 core-engineering/siemens-plc-tools 的原则）
-----------------------------------------------------------
1. **不支持就带行号报错，绝不静默降级**。宁可测试跑不起来，也不要给出
   一个"看起来通过了"的假结果。
2. **只覆盖纯逻辑**。扫描周期由测试代码按固定 dt 推进，硬件时序、
   通信、OB 调度都不在范围内。
3. **DB 用 Python 对象模拟**，字段名与 SCL 一致，测试里可以直接读写。

支持范围
--------
块类型      FUNCTION_BLOCK / FUNCTION
变量区      VAR_INPUT / VAR_OUTPUT / VAR_IN_OUT / VAR / VAR_TEMP / VAR CONSTANT
语句        IF / ELSIF / ELSE、CASE、FOR、WHILE、REPEAT、RETURN、赋值、块调用
表达式      算术 + - * / MOD、比较 = <> < > <= >=、逻辑 AND OR XOR NOT、括号
类型        Bool / Int / DInt / Word / DWord / Real / LReal / Time / Array
定时器      TON / TOF / TONR（用扫描周期 dt 推进）
类型转换    INT_TO_REAL / REAL_TO_INT / WORD_TO_INT 等常见组合

明确不支持（会报 UnsupportedSCL 并给出行号）
    RD_SYS_T 等系统 FB、=> 输出参数、字符串函数、数组切片、位切片、VARIANT

用法
----
    python scl2py.py <源文件或目录> -o <输出目录>
    python scl2py.py 30_FB.scl -o _gen --show FB_PI
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# 同目录模块：目录/文件排除规则与 check_scl 共用一份。
# 以前两个脚本各写一套（一个 startswith('_') 一刀切、一个只排 _bak 前缀），
# 同一台机器上给出不同答案，属于最难查的不一致。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pathrules  # noqa: E402


# ============================================================ 异常

class UnsupportedSCL(Exception):
    """遇到无法转译的 SCL 结构。带行号，绝不静默跳过。"""

    def __init__(self, message: str, lineno: int = 0, snippet: str = ''):
        self.lineno = lineno
        self.snippet = snippet
        loc = f'第 {lineno} 行' if lineno else '未知行'
        detail = f'\n    源码: {snippet.strip()[:100]}' if snippet else ''
        super().__init__(f'[{loc}] {message}{detail}')


# ============================================================ 词法工具

def strip_comments(text: str) -> str:
    """去掉 (* *) 与 // 注释，保留换行以便行号对齐。"""
    text = re.sub(r'\(\*.*?\*\)', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.DOTALL)
    out = []
    for line in text.split('\n'):
        res, in_str, i = [], False, 0
        while i < len(line):
            c = line[i]
            if c == "'":
                in_str = not in_str
                res.append(c)
            elif c == '/' and i + 1 < len(line) and line[i + 1] == '/' and not in_str:
                break
            else:
                res.append(c)
            i += 1
        out.append(''.join(res))
    return '\n'.join(out)


def split_top_level(text: str, sep: str = ';') -> list[str]:
    """按分隔符切分，跳过括号与字符串内部。"""
    parts, buf, depth, in_str = [], [], 0, False
    for ch in text:
        if ch == "'":
            in_str = not in_str
            buf.append(ch)
        elif in_str:
            buf.append(ch)
        elif ch == '(':
            depth += 1
            buf.append(ch)
        elif ch == ')':
            depth -= 1
            buf.append(ch)
        elif ch == sep and depth == 0:
            parts.append(''.join(buf))
            buf = []
        else:
            buf.append(ch)
    if ''.join(buf).strip():
        parts.append(''.join(buf))
    return parts


# ============================================================ 数据结构

@dataclass
class SclVar:
    name: str
    type: str
    init: str | None = None
    section: str = 'stat'          # input / output / inout / stat / temp / constant


@dataclass
class SclBlock:
    kind: str                       # FUNCTION_BLOCK / FUNCTION
    name: str
    return_type: str | None = None
    vars: list[SclVar] = field(default_factory=list)
    body: str = ''
    body_line: int = 1              # body 首行在源文件中的行号


@dataclass
class SclDB:
    name: str
    fields: dict[str, tuple[str, str | None]] = field(default_factory=dict)   # 名 -> (类型, 初值)


# ============================================================ 类型映射

# SCL 类型 -> Python 默认值与转换表达式
PY_DEFAULT = {
    'bool': 'False',
    'int': '0', 'dint': '0', 'sint': '0', 'lint': '0',
    'usint': '0', 'uint': '0', 'udint': '0', 'ulint': '0',
    'byte': '0', 'word': '0', 'dword': '0', 'lword': '0',
    'real': '0.0', 'lreal': '0.0',
    'time': '0.0', 'ltime': '0.0',
    'char': "''", 'string': "''", 'wstring': "''",
}

TIMER_TYPES = {
    # SCL 里定时器实例有两种写法，都要认：
    #   TON / TOF / TONR          —— 老式的直接类型
    #   TON_TIME / TOF_TIME / TP_TIME / IEC_TIMER  —— TIA 里声明实例的写法
    'ton', 'tof', 'tonr',
    'ton_time', 'tof_time', 'tonr_time', 'tp_time', 'iec_timer',
}

# 整数类型。用于判定 `/` 是整除还是真除——SCL 的除法结果类型由操作数决定，
# 见 Transpiler._int_div。
INT_TYPES = {'int', 'dint', 'sint', 'uint', 'udint', 'usint',
             'byte', 'word', 'dword', 'lword', 'char'}

# DB 字段类型表：{db名小写: {字段名小写: 类型小写}}，transpile 前填好。
# 整数除法判定和位访问掩码都要用。键必须小写——SCL 大小写不敏感。
DB_FIELD_TYPES: dict[str, dict[str, str]] = {}

# 类型 -> 位宽。位访问 `.%Xn` 的掩码按这个来，不能一刀切 16 位
# （Word/DWord/LWord 同写法，16 位掩码会把 DWord 高 16 位清零）。
BIT_WIDTH = {
    'byte': 8, 'sint': 8, 'usint': 8, 'char': 8,
    'word': 16, 'int': 16, 'uint': 16,
    'dword': 32, 'dint': 32, 'udint': 32, 'real': 32,
    'lword': 64, 'lint': 64, 'ulint': 64, 'lreal': 64,
}


def _type_bits(t: str | None) -> int | None:
    """类型字符串 -> 位宽；查不到返回 None（不掩码，绝不静默砍位）。"""
    return BIT_WIDTH.get(t.lower()) if t else None

# 系统 FB：依赖真实运行时（系统时钟、硬件计数），离线无法建模。
# 遇到就整块跳过并说明原因，而不是生成一个会 NameError 的坏产物。
SYS_FB = re.compile(
    r'\b(RD_SYS_T|RD_LOC_T|WR_SYS_T|WR_LOC_T|R_TRIG|F_TRIG|CTU|CTD|CTUD|RTC|'
    r'GETIO|SETIO|GETIO_PART|SETIO_PART)\s*\(',
    re.IGNORECASE,
)

# 类型转换函数：SCL 名 -> Python 表达式
CONVERSIONS = {
    'INT_TO_REAL': 'float', 'DINT_TO_REAL': 'float', 'SINT_TO_REAL': 'float',
    'REAL_TO_INT': 'int', 'REAL_TO_DINT': 'int', 'LREAL_TO_REAL': 'float',
    'INT_TO_DINT': 'int', 'DINT_TO_INT': 'int', 'WORD_TO_INT': 'int',
    'INT_TO_WORD': 'int', 'DWORD_TO_DINT': 'int', 'DINT_TO_DWORD': 'int',
    'BOOL_TO_INT': 'int', 'INT_TO_BOOL': 'bool', 'REAL_TO_WORD': 'int',
    'TIME_TO_DINT': 'int', 'DINT_TO_TIME': 'float',
}

# 数学/选择函数。名字直接映射会构建出能跑但**语义错**的产物时，用下划线
# 包装函数兜住参数顺序（LIMIT 是 LIMIT(MN,IN,MX)，Python 习惯 min/max 反着来）。
MATH_FUNCS = {
    'ABS': 'abs', 'SQRT': 'math.sqrt', 'SQR': '_sqr',
    'LN': 'math.log', 'EXP': 'math.exp', 'EXPT': '_expt',
    'SIN': 'math.sin', 'COS': 'math.cos', 'TAN': 'math.tan',
    'ASIN': 'math.asin', 'ACOS': 'math.acos', 'ATAN': 'math.atan',
    'MIN': 'min', 'MAX': 'max',
    'LIMIT': '_limit', 'SEL': '_sel',
    'ROUND': '_round', 'TRUNC': 'int', 'CEIL': 'math.ceil',
    'FLOOR': 'math.floor', 'FRAC': '_frac',
}


# ============================================================ 解析器

def parse_vars(block_body: str, base_line: int) -> tuple[list[SclVar], str]:
    """从块头里抽取所有 VAR 区，返回 (变量表, BEGIN 之后的语句体)。"""
    vars_: list[SclVar] = []

    begin = re.search(r'^\s*BEGIN\b', block_body, re.MULTILINE)
    header = block_body[:begin.start()] if begin else block_body
    body = block_body[begin.end():] if begin else ''

    section_map = {
        'VAR_INPUT': 'input', 'VAR_OUTPUT': 'output', 'VAR_IN_OUT': 'inout',
        'VAR_TEMP': 'temp', 'VAR_CONSTANT': 'constant', 'VAR_STAT': 'stat',
        'VAR_INST': 'stat', 'VAR': 'stat',
    }

    for m in re.finditer(
        r'^\s*(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR_CONSTANT|VAR_STAT|VAR_INST|VAR)\b'
        r'(.*?)^\s*END_VAR',
        header, re.MULTILINE | re.DOTALL,
    ):
        section = section_map[m.group(1)]
        chunk = m.group(2)

        # 逐行解析 `name : Type := init;`，跳过属性块 { ... } 与空行
        chunk = re.sub(r'\{[^}]*\}', '', chunk)
        for line in chunk.split('\n'):
            line = line.strip().rstrip(';')
            if not line or line.startswith('//'):
                continue
            vm = re.match(r'^([A-Za-z_]\w*)\s*:\s*(.+?)(?:\s*:=\s*(.+))?$', line)
            if not vm:
                continue
            name, typ, init = vm.group(1), vm.group(2).strip(), vm.group(3)
            vars_.append(SclVar(name=name, type=typ, init=init, section=section))

    body_line = base_line + block_body[:begin.end()].count('\n') if begin else base_line
    return vars_, body, body_line


def parse_blocks(code: str) -> list[SclBlock]:
    """抽取所有 FB / FC。"""
    blocks: list[SclBlock] = []

    for m in re.finditer(
        r'^\s*FUNCTION_BLOCK\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_FUNCTION_BLOCK',
        code, re.MULTILINE | re.DOTALL,
    ):
        name = m.group(1).strip()
        head_line = code[:m.start()].count('\n') + 1
        vars_, body, body_line = parse_vars(m.group(2), head_line)
        blocks.append(SclBlock('FUNCTION_BLOCK', name, None, vars_, body, body_line))

    for m in re.finditer(
        r'^\s*FUNCTION\s+"?([^"\n]+?)"?\s*(?::\s*(\w+))?\s*$(.*?)^\s*END_FUNCTION',
        code, re.MULTILINE | re.DOTALL,
    ):
        name = m.group(1).strip()
        ret = m.group(2)
        head_line = code[:m.start()].count('\n') + 1
        vars_, body, body_line = parse_vars(m.group(3), head_line)
        blocks.append(SclBlock('FUNCTION', name, ret, vars_, body, body_line))

    return blocks


def parse_dbs(code: str) -> list[SclDB]:
    """抽取所有全局 DATA_BLOCK 的字段与初值。"""
    dbs: list[SclDB] = []

    for m in re.finditer(
        r'^\s*DATA_BLOCK\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_DATA_BLOCK',
        code, re.MULTILINE | re.DOTALL,
    ):
        name, body = m.group(1).strip(), m.group(2)
        db = SclDB(name)
        body = re.sub(r'\{[^}]*\}', '', body)
        for line in body.split('\n'):
            line = line.strip().rstrip(';')
            if not line or line.upper() in ('STRUCT', 'END_STRUCT', 'NON_RETAIN', 'RETAIN'):
                continue
            if line.upper().startswith(('VERSION', 'BEGIN', 'END_DATA')):
                continue
            vm = re.match(r'^([A-Za-z_]\w*)\s*:\s*(.+?)(?:\s*:=\s*(.+))?$', line)
            if vm:
                db.fields[vm.group(1)] = (vm.group(2).strip(), vm.group(3))
        dbs.append(db)

    return dbs


# ============================================================ 转译器

class Transpiler:
    def __init__(self, block: SclBlock):
        self.b = block
        self.lines: list[str] = []
        self.indent = 2          # 方法体缩进（类内两级）
        # 键必须全小写：SCL 大小写不敏感，而查询方用 .lower() 取键。
        # 早先保留声明时大小写做键，PascalCase 变量（UpperA）就查不到类型，
        # 整数除法保护静默失效（7/2 生成 3.5 而不是 3.0）。
        self.var_types: dict[str, str] = {v.name.lower(): v.type.lower() for v in block.vars}
        self.timers: set[str] = {
            v.name for v in block.vars if v.type.lower() in TIMER_TYPES
        }
        # 多重背景字段：变量名 -> 被实例化的 FB 名（类型是带引号的块名）。
        # 这些字段不能在 __init__ 里直接构造：SCL_<FB> 类可能还没定义，
        # 而且类型只对得上"已成功转译"的块。改成 __getattr__ 延迟实例化。
        self.instances: dict[str, str] = {
            v.name: v.type.strip('"') for v in block.vars
            if re.fullmatch(r'"[A-Za-z_]\w*"', v.type.strip())
        }
        self.case_depth = 0
        self.is_fc = block.kind == 'FUNCTION'   # FC 用块名本身作返回值
        self.tmpn = 0             # => 输出参数需要临时变量承接返回值

        # SCL 大小写不敏感，Python 敏感。把 #kp 与 #Kp 统一到声明时的大小写，
        # 否则同一个变量会被拆成两个，测试结果完全失真。
        self.name_map: dict[str, str] = {v.name.lower(): v.name for v in block.vars}

    # ---------------------------------------------------- 表达式
    def expr(self, text: str, condition: bool = False) -> str:
        s = text.strip()
        if not s:
            return 'True'

        # 时间字面量 T#1s / T#500ms / T#1h30m
        def time_lit(m):
            total, body = 0.0, m.group(1)
            for num, unit in re.findall(r'([0-9.]+)\s*(ms|s|m|h|d)', body):
                total += float(num) * {'ms': 0.001, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[unit]
            return repr(total)

        s = re.sub(r'\b(?:T|LT|TIME|LTIME)#([0-9a-zA-Z.]+)', time_lit, s)

        # 布尔字面量
        s = re.sub(r'\bTRUE\b', 'True', s, flags=re.IGNORECASE)
        s = re.sub(r'\bFALSE\b', 'False', s, flags=re.IGNORECASE)

        # 十六进制 / 二进制
        s = re.sub(r'\b(?:WORD|DWORD|BYTE|INT|DINT)?#?16#([0-9A-Fa-f_]+)',
                   lambda m: str(int(m.group(1).replace('_', ''), 16)), s)
        s = re.sub(r'\b(?:WORD|DWORD|BYTE|INT|DINT)?#?2#([01_]+)',
                   lambda m: str(int(m.group(1).replace('_', ''), 2)), s)

        # 类型转换函数（SCL 大小写不敏感，real_to_int 与 REAL_TO_INT 等价）
        for scl, py in CONVERSIONS.items():
            s = re.sub(rf'\b{scl}\s*\(', f'{py}(', s, flags=re.IGNORECASE)

        # 数学函数。放在变量替换之前——函数名不带 #，但 `#x` 替换成 self.x 之后
        # 再改函数名一样能中，顺序无关；真正要看的是别把 `#MIN` 当函数。
        for scl, py in MATH_FUNCS.items():
            s = re.sub(rf'\b{scl}\s*\(', f'{py}(', s, flags=re.IGNORECASE)

        # 块调用（FC）："FC_X"(...) -> self.c_FC_X(...)
        s = re.sub(r'"([^"]+)"\s*\(', r'self.c_\1(', s)

        # DB 字段："DB_X".Field -> g_DB_X.Field
        s = re.sub(r'"([^"]+)"\s*\.', r'g_\1.', s)

        # FC 的返回值用块名本身赋值，转成 self._ret。
        # TIA 外部源里正确写法是 `#FC_X := ...;`（局部变量前缀），
        # 老 V5 手册写的 `"FC_X" :=` / `FC_X :=` 在 TIA 会报 "Invalid assignment"。
        # 两种写法都认，是为了能转译历史工程。
        if self.is_fc:
            s = re.sub(rf'"{re.escape(self.b.name)}"(?!\s*[.(])', 'self._ret', s)
            s = re.sub(rf'#{re.escape(self.b.name)}\b(?!\s*[.(])', 'self._ret', s)

        # 物理地址 %I0.0 / %IW96 / %Q0.7 / %MW100 -> 过程映像读写
        def repl_io(m):
            area, size, addr, bit = m.group(1), m.group(2), m.group(3), m.group(4)
            if bit is not None:
                return f"IO.read_bit('{area}', {addr}, {bit})"
            return f"IO.read_word('{area}', '{size}', {addr})"

        s = re.sub(r'%([IQM])([BWD]?)(\d+)(?:\.(\d))?', repl_io, s)

        # 位访问： #Stw1.%X0 与 #Stw1.0 在 SCL 里等价，都是取第 0 位。
        # 必须在 repl_var 之前替换，否则 `#Stw1` 先变成 self.Stw1，剩下 `.0` 是非法语法。
        def repl_bit(m):
            raw = m.group(1)
            canonical = self.name_map.get(raw.lower(), raw)
            w = _type_bits(self.var_types.get(raw.lower()))
            warg = f', {w}' if w else ''
            return f'_get_bit(self, {canonical!r}, {int(m.group(2))}{warg})'

        s = re.sub(r'#([A-Za-z_]\w*)\s*\.\s*(?:%X)?(\d+)\b', repl_bit, s)

        # DB 字段的位读取："DB_X".Field.%X3 / "DB_X".Field.3（此时 DB 名已变 g_DB_X）
        # 这条路径早先完全缺失，生成的 `g_DB_X.Field.3` 是非法 Python。
        def repl_db_bit(m):
            db, fld, bit = m.group(1), m.group(2), int(m.group(3))
            w = _type_bits(DB_FIELD_TYPES.get(db.lower(), {}).get(fld.lower()))
            warg = f', {w}' if w else ''
            return f'_get_bit(g_{db}, {fld!r}, {bit}{warg})'

        s = re.sub(r'\bg_([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*\.\s*(?:%X)?(\d+)\b',
                   repl_db_bit, s)

        # 块局部变量 #x -> self.X（按声明时的大小写归一化）
        def repl_var(m):
            raw = m.group(1)
            canonical = self.name_map.get(raw.lower(), raw)
            return f'self.{canonical}'

        s = re.sub(r'#([A-Za-z_]\w*)', repl_var, s)

        # 运算符
        s = re.sub(r'\bAND\b', 'and', s, flags=re.IGNORECASE)
        s = re.sub(r'\bOR\b', 'or', s, flags=re.IGNORECASE)
        s = re.sub(r'\bXOR\b', '^', s, flags=re.IGNORECASE)
        s = re.sub(r'\bNOT\b', 'not', s, flags=re.IGNORECASE)
        s = re.sub(r'\bMOD\b', '%', s, flags=re.IGNORECASE)
        s = s.replace('<>', '!=')

        # 比较运算符。SCL 的赋值用 :=，所以表达式里单独的 = 一定是"等于比较"，
        # 不需要区分是否在条件里——早先只在 IF 条件里转换，导致
        # `#x := (NOT #a) AND (#b = 1)` 生成 `self.b = 1` 的非法 Python。
        s = re.sub(r'(?<![<>=!:])=(?![=>])', '==', s)

        # 整数除法必须放在运算符替换之后、比较替换之前的位置不重要，
        # 但必须在 #var -> self.var 之后，否则拿不到变量名去查类型。
        s = self._int_div(s)

        return s

    def _int_div(self, s: str) -> str:
        """把 SCL 的整数除法翻成截断除法。

        这是真实存在的语义陷阱，S7-SCL 手册"技巧与秘诀 / 两整数相除"明确写出：
            Fraction := Dividend / Divisor;      // 都是 Int，Fraction 是 Real
        编译器会生成 `INT_TO_REAL(Dividend / Divisor)` —— **先整除再转 Real**。

        所以 7/2 在 PLC 里是 3.0。而 Python 的 `/` 是真除法，得 3.5。
        直接照搬会让测试拿到一个"看起来合理"的错值，静默假通过。

        覆盖面（每一条都对应一个真实踩过的坑）：
        - 大小写：类型表键全小写，UpperA / uppera 都能查到
        - 括号：( #a + #b ) / 2 也按整数除法
        - 字面量：2.5 不能被拆成 2 和 5；'2 / 4' 字符串里不许动
        - 链式：a / b / c 从左到右依次截断
        - DB 字段：g_DB.Num.A / g_DB.Num.B 按字段类型判定
        类型不明的变量除法不包装，但打 [整数除法] 提示，不静默。
        """

        def atom_type(tok: str) -> str | None:
            """单个操作数的类型；None = 查不到（不是变量/整数字面量）。"""
            m = re.fullmatch(r'self\.([A-Za-z_]\w*)', tok)
            if m:
                t = self.var_types.get(m.group(1).lower())
                return t if t else None
            m = re.fullmatch(r'g_([A-Za-z_]\w*)((?:\.\w+)+)', tok)
            if m:
                # parse_dbs 把嵌套 STRUCT 成员平铺登记，查最后一段即可
                fld = m.group(2).split('.')[-1].lower()
                t = DB_FIELD_TYPES.get(m.group(1).lower(), {}).get(fld)
                return t if t else None
            if re.fullmatch(r'\d+', tok):
                return 'int'
            return None          # 含小数点的字面量 / 括号组，由调用方展开

        def is_int(operand: str) -> bool:
            """操作数整体是不是"全是整数"。任何实数原子或未知都 → False。"""
            if operand.startswith('('):
                inner = operand[1:-1]
                # 括号里出现函数调用 → 结果类型不受我们控制，不当整数
                if re.search(r'[A-Za-z_]\w*\s*\(', inner):
                    return False
                atoms = re.findall(
                    r'self\.[A-Za-z_]\w*|g_[A-Za-z_]\w*(?:\.\w+)+|\d+(?:\.\d+)?', inner)
                return bool(atoms) and all(
                    (atom_type(a) or 'real') == 'int' for a in atoms)
            t = atom_type(operand)
            return t == 'int'

        def is_name(operand: str) -> bool:
            return (operand.startswith('self.') or operand.startswith('g_')) \
                and not operand.startswith('(')

        # 字符串字面量先摘出来，'2 / 4' 不是除法
        holders: list[str] = []

        def stash(m: re.Match) -> str:
            holders.append(m.group(0))
            return f'@STR{len(holders) - 1}@'

        s = re.sub(r"'[^']*'", stash, s)

        # 操作数：括号组 / 块内变量 / DB 字段 / 数字字面量（小数点必须整体吃掉，
        # 否则 2.5 / 2 会被拆成 2 和 5，生成 `2._idiv(5, 2)` 这种非法 Python）
        operand = (r'(\([^()]+\)|self\.[A-Za-z_]\w*'
                   r'|g_[A-Za-z_]\w*(?:\.\w+)+|\d+(?:\.\d+)?)')
        pat = re.compile(operand + r'\s*/\s*' + operand)

        # 用占位符防止二次包裹（_idiv(a, b) 再被 _idiv(...)），
        # 同时把结果登记成整数变量，链式 a / b / c 才能继续包。
        saved: dict[str, tuple[str, str]] = {}
        n = 0

        def wrap(m: re.Match) -> str:
            nonlocal n
            a, b = m.group(1), m.group(2)
            if is_int(a) and is_int(b):
                key = f'_tdiv{n}'
                saved[key] = (a, b)
                self.var_types[key] = 'int'
                n += 1
                return f'self.{key}'
            # 两侧都是变量却判不了类型 → 显式提示，不静默当实数
            if is_name(a) or is_name(b):
                for side in (a, b):
                    if is_name(side) and atom_type(side) is None:
                        print(f'[整数除法] {self.b.name}: 无法判定 {side} 的类型，'
                              f'{a} / {b} 按实数除法生成，请人工核对',
                              file=sys.stderr)
                        break
            return m.group(0)

        for _ in range(8):                     # 处理 a / b / c 串联与嵌套括号
            new = pat.sub(wrap, s)
            if new == s:
                break
            s = new

        # 展开占位符：递归替换，嵌套链（a/b/c）从外到内逐层还原
        while True:
            m = re.search(r'self\.(_tdiv\d+)\b', s)
            if not m:
                break
            key = m.group(1)
            a, b = saved[key]
            s = re.sub(rf'self\.{key}\b', f'_idiv({a}, {b})', s, count=1)
            self.var_types.pop(key, None)

        # 还原字符串
        for i, raw in enumerate(holders):
            s = s.replace(f'@STR{i}@', raw)
        return s

    # ---------------------------------------------------- 语句
    def emit(self, text: str) -> None:
        self.lines.append('    ' * self.indent + text)

    def translate(self) -> str:
        units = self._split_units(self.b.body)

        for text, lineno in units:
            try:
                self._statement(text, lineno)
            except UnsupportedSCL:
                raise
            except Exception as e:                        # noqa: BLE001
                raise UnsupportedSCL(f'转译失败：{e}', lineno, text) from e

        if self.indent != 2:
            raise UnsupportedSCL(
                f'块结构未闭合（缩进残留 {self.indent - 2} 层），检查 IF/CASE/FOR 是否缺结束语句',
                self.b.body_line)

        return '\n'.join(self.lines)

    def _split_units(self, body: str) -> list[tuple[str, int]]:
        """按行 + 分号拆分语句单元，保留行号。

        两件必须做对的事：
        1. SCL 允许 `IF x THEN a := 1; END_IF;` 单行写法，要把结构关键字与
           其后的语句切开，否则缩进转换会错。
        2. 表达式可以跨行书写（`#x := #a` 换行 `* (#b - #c) / #d;`），
           必须把续行合并，否则会拆出半截表达式。
        """
        units: list[tuple[str, int]] = []
        buf = ''
        buf_line = 0

        for lineno, raw in enumerate(body.split('\n'), 1):
            line = raw.strip()
            if not line:
                continue
            if not buf:
                buf_line = lineno
            buf = f'{buf} {line}'.strip() if buf else line

            if not self._is_complete(buf):
                continue                       # 续行，继续累积

            for part in split_top_level(buf, ';'):
                part = part.strip()
                if part:
                    units.extend(self._split_struct(part, buf_line))
            buf = ''
            buf_line = 0

        if buf.strip():
            units.append((buf.strip(), buf_line or 1))

        return units

    @staticmethod
    def _is_complete(text: str) -> bool:
        """判断累积的文本是否构成一条完整语句。"""
        if text.count('(') > text.count(')'):
            return False                       # 括号未闭合
        if text.rstrip().endswith(';'):
            return True

        complete_patterns = (
            r'^IF\b.*\bTHEN$', r'^ELSIF\b.*\bTHEN$', r'^ELSE$',
            r'^END_IF$', r'^END_CASE$', r'^END_FOR$', r'^END_WHILE$',
            r'^END_REPEAT$', r'^END_REGION$', r'^REPEAT$', r'^RETURN$',
            r'^CASE\b.*\bOF$', r'^FOR\b.*\bDO$', r'^WHILE\b.*\bDO$',
            r'^UNTIL\b.*$', r'^REGION\b.*$',
            r'^[0-9A-Fa-fx#,\.\s]+:$',          # CASE 标签，如 `0:` / `1, 2:`
        )
        return any(re.match(p, text, re.IGNORECASE) for p in complete_patterns)

    def _split_struct(self, text: str, lineno: int) -> list[tuple[str, int]]:
        """把 `IF cond THEN stmt` 拆成 `IF cond THEN` + `stmt`。"""
        # 注意：不要把 REGION / END_REGION 放进来。
        # 它是整条语句，没有"头 + 体"要拆；早先误加了一条只含一个捕获组的正则，
        # 于是只要源码里出现 REGION 就 IndexError 崩掉（而这正是我们推荐的写法）。
        patterns = [
            r'^(IF\b.*?\bTHEN)\s+(.+)$',
            r'^(ELSIF\b.*?\bTHEN)\s+(.+)$',
            r'^(ELSE)\s+(.+)$',
            r'^(FOR\b.*?\bDO)\s+(.+)$',
            r'^(WHILE\b.*?\bDO)\s+(.+)$',
            r'^(REPEAT)\s+(.+)$',
        ]
        for pat in patterns:
            m = re.match(pat, text, re.IGNORECASE | re.DOTALL)
            if m:
                head = m.group(1).strip()
                rest = m.group(2).strip()
                out = [(head, lineno)]
                if rest:
                    out.extend(self._split_struct(rest, lineno))
                return out
        return [(text, lineno)]

    def _statement(self, text: str, lineno: int) -> None:
        s = text.strip()
        up = s.upper()

        # ---- 明确拒绝：系统 FB。宁可整块跳过，也不生成坏代码
        # 注意：=> 不再整条拒绝。它只在"块调用"里有意义（把输出参数接到目标），
        # 由 _named_args 拆成 关键字参数 + 赋值语句 两部分。早先在这里一刀切，
        # 等于把所有用 => 接输出的正常块全判死，而那恰恰是西门子推荐的写法。
        sys_hit = SYS_FB.search(s)
        if sys_hit:
            raise UnsupportedSCL(
                f'系统 FB {sys_hit.group(1)} 未建模，无法离线测试'
                f'（它的时间/计数依赖真实运行时）', lineno, s)

        # ---- 结构：REGION 直接跳过（纯注释性质）
        if up.startswith('REGION'):
            return
        if up.startswith('END_REGION'):
            return

        # ---- IF
        m = re.match(r'^IF\b(.*?)\bTHEN$', s, re.IGNORECASE | re.DOTALL)
        if m:
            self.emit(f'if {self.expr(m.group(1), condition=True)}:')
            self.indent += 1
            return

        m = re.match(r'^ELSIF\b(.*?)\bTHEN$', s, re.IGNORECASE | re.DOTALL)
        if m:
            self.indent -= 1
            self.emit(f'elif {self.expr(m.group(1), condition=True)}:')
            self.indent += 1
            return

        if up == 'ELSE':
            self.indent -= 1
            self.emit('else:')
            self.indent += 1
            return

        if up.startswith('END_IF'):
            self.indent -= 1
            return

        # ---- CASE
        m = re.match(r'^CASE\b(.*?)\bOF$', s, re.IGNORECASE | re.DOTALL)
        if m:
            self._case_var = self.expr(m.group(1))
            self._case_first = True
            self._case_open = True
            return

        if up.startswith('END_CASE'):
            if getattr(self, '_case_open', False):
                if self._case_first:            # 没有任何分支，补一个空 if
                    self.emit(f'if True:')
                    self.indent += 1
                    self.emit('pass')
                    self.indent -= 1
                self._case_open = False
            return

        # CASE 标签：`0:` / `1, 2:` / `16#FF:`
        m = re.match(r'^([0-9A-Fa-fx#,\.\s]+?)\s*:\s*$', s)
        if m and getattr(self, '_case_open', False) and not s.startswith(':='):
            labels = [x.strip() for x in m.group(1).split(',') if x.strip()]
            conds = []
            for lab in labels:
                val = self.expr(lab)
                conds.append(f'{self._case_var} == {val}')
            joined = ' or '.join(conds)
            if self._case_first:
                self.emit(f'if {joined}:')
                self._case_first = False
            else:
                self.indent -= 1
                self.emit(f'elif {joined}:')
            self.indent += 1
            return

        # CASE 里的 ELSE
        if up == 'ELSE' and getattr(self, '_case_open', False):
            if self._case_first:
                self.emit('if True:')
                self._case_first = False
            else:
                self.indent -= 1
                self.emit('else:')
            self.indent += 1
            return

        # ---- FOR
        m = re.match(r'^FOR\s+#?([A-Za-z_]\w*)\s*:=\s*(.*?)\s+TO\s+(.*?)\s+DO$',
                     s, re.IGNORECASE | re.DOTALL)
        if m:
            var, lo, hi = m.group(1), self.expr(m.group(2)), self.expr(m.group(3))
            self.emit(f'for self.{var} in range(int({lo}), int({hi}) + 1):')
            self.indent += 1
            return

        if up.startswith('END_FOR'):
            self.indent -= 1
            return

        # ---- WHILE
        m = re.match(r'^WHILE\b(.*?)\bDO$', s, re.IGNORECASE | re.DOTALL)
        if m:
            self.emit(f'while {self.expr(m.group(1), condition=True)}:')
            self.indent += 1
            return

        if up.startswith('END_WHILE'):
            self.indent -= 1
            return

        # ---- REPEAT ... UNTIL
        if up == 'REPEAT':
            self.emit('while True:')
            self.indent += 1
            return

        m = re.match(r'^UNTIL\b(.*)$', s, re.IGNORECASE | re.DOTALL)
        if m:
            self.emit(f'if {self.expr(m.group(1), condition=True)}:')
            self.indent += 1
            self.emit('break')
            self.indent -= 1
            return

        if up.startswith('END_REPEAT'):
            self.indent -= 1
            return

        # ---- RETURN
        # SCL 的 RETURN 只结束本块执行，输出变量仍然有效；Python 的裸 return
        # 会返回 None，测试侧读不到输出。所以必须带上返回值。
        if up.startswith('RETURN'):
            if self.is_fc:
                self.emit('return self._ret')
            else:
                self.emit('return {k: getattr(self, k) for k in self.OUTPUTS}')
            return

        # ---- 多重背景调用： #M01(Cmd := x, Out => y)
        # 这是 TIA 里调用"声明在本 FB Static 段的实例"的标准写法。
        # 之前只认 "DB_Dev".M01(...) 那种写法，而那种写法 TIA 编译器根本不接受，
        # 骨架改成 #M01(...) 之后这里必须同步跟上，否则整条会掉进赋值分支变成语法垃圾。
        m = re.match(r'^#?([A-Za-z_]\w*)\s*\((.*)\)$', s, re.DOTALL)
        if m and m.group(1) in self.instances:
            inst = m.group(1)
            kw, outs = self._named_args(m.group(2))
            call = f'self.{inst}.execute({kw})'
            if outs:
                tmp = f'_mb{self.tmpn}'
                self.tmpn += 1
                self.emit(f'{tmp} = {call}')
                for port, target in outs:
                    self.emit(f'{self.expr(target)} = {tmp}[{port!r}]')
            else:
                self.emit(call)
            return

        # ---- 定时器调用： #Inst(IN := x, PT := T#1s, Q => #y);
        if m and m.group(1) in self.timers:
            inst = m.group(1)
            kw, outs = self._named_args(m.group(2))
            self.emit(f'self.{inst}.call({kw}, dt=self._dt)')
            # FB 的输出参数在 Python 侧就是实例自己的属性，直接搬过去
            for port, target in outs:
                self.emit(f'{self.expr(target)} = self.{inst}.{port}')
            return

        # ---- 多重背景调用： "DB_Dev".M01(Cmd := x, Out => y)
        # TIA 里设备实例通常放在一个 DB 里（DB_Dev），调用写成 DB 名 + 实例名。
        # 不认这个形式的话，整条会被当成"未知表达式"，生成语法垃圾。
        m = re.match(r'^"([^"]+)"\s*\.\s*([A-Za-z_]\w*)\s*\((.*)\)$', s, re.DOTALL)
        if m:
            dbname, inst, args = m.group(1), m.group(2), m.group(3)
            kw, outs = self._named_args(args)
            call = f'g_{dbname}.{inst}.execute({kw})'
            if outs:
                tmp = f'_mb{self.tmpn}'
                self.tmpn += 1
                self.emit(f'{tmp} = {call}')
                for port, target in outs:
                    self.emit(f'{self.expr(target)} = {tmp}[{port!r}]')
            else:
                self.emit(call)
            return

        # ---- FC 调用（有返回值时由赋值分支处理）
        m = re.match(r'^"([^"]+)"\s*\((.*)\)$', s, re.DOTALL)
        if m:
            fname = m.group(1)
            kw, outs = self._named_args(m.group(2))
            if outs:
                # FC 的输出参数拿不到"引用"，只能先接返回值再逐个赋给目标。
                # 返回值是 execute() 里拼的输出字典，键就是端口名。
                tmp = f'_r{self.tmpn}'
                self.tmpn += 1
                self.emit(f'{tmp} = self.c_{fname}({kw})')
                for port, target in outs:
                    self.emit(f'{self.expr(target)} = {tmp}[{port!r}]')
            else:
                self.emit(f'self.c_{fname}({kw})')
            return

        # ---- 赋值
        if ':=' in s:
            lhs, rhs = s.split(':=', 1)
            lhs = lhs.strip()

            # 物理输出地址：%Q0.0 := x 必须写成写过程映像，不能当 Python 左值
            io_m = re.match(r'^%([IQM])([BWD]?)(\d+)(?:\.(\d))?$', lhs)
            if io_m:
                area, size, addr, bit = io_m.groups()
                if bit is not None:
                    self.emit(f"IO.write_bit('{area}', {addr}, {bit}, {self.expr(rhs)})")
                else:
                    self.emit(f"IO.write_word('{area}', '{size}', {addr}, {self.expr(rhs)})")
                return

            # DB 字段的位访问： "DB_Alarms".AlarmWord.0 := TRUE;
            # Python 没有 obj.field.0 这种语法，必须走读-改-写。
            bit_m = re.match(r'^"([^"]+)"\s*\.\s*([A-Za-z_]\w*)\s*\.\s*(?:%X)?(\d+)$', lhs)
            if bit_m:
                db, fld = bit_m.group(1), bit_m.group(2)
                w = _type_bits(DB_FIELD_TYPES.get(db.lower(), {}).get(fld.lower()))
                warg = f', {w}' if w else ''
                self.emit(f'_set_bit(g_{db}, {fld!r}, '
                          f'{bit_m.group(3)}, {self.expr(rhs)}{warg})')
                return

            # 块内变量的位访问： #Stw1.%X0 := TRUE;（Word 里拼控制字的标准写法）
            bit_l = re.match(r'^#([A-Za-z_]\w*)\s*\.\s*(?:%X)?(\d+)$', lhs)
            if bit_l:
                raw = bit_l.group(1)
                canonical = self.name_map.get(raw.lower(), raw)
                w = _type_bits(self.var_types.get(raw.lower()))
                warg = f', {w}' if w else ''
                self.emit(f'_set_bit(self, {canonical!r}, {bit_l.group(2)}, '
                          f'{self.expr(rhs)}{warg})')
                return

            self.emit(f'{self.expr(lhs)} = {self.expr(rhs)}')
            return

        # ---- 纯函数调用（无参数）：某些 FC 直接调用
        m = re.match(r'^#?([A-Za-z_]\w*)\s*\(\s*\)$', s)
        if m:
            self.emit(f'self.{m.group(1)}()')
            return

        raise UnsupportedSCL('无法识别的语句', lineno, s)

    def _named_args(self, args: str) -> tuple[str, list[tuple[str, str]]]:
        """把 SCL 命名参数拆成两部分。

        `a := 1` 是输入，直接变成 Python 关键字参数；
        `a => x` 是输出，语义是"调用完成后把端口 a 的值写到 x"，
        所以它不能进关键字参数，得由调用方生成一条赋值语句。

        返回 (关键字参数字符串, [(端口名, 目标变量名), ...])。
        """
        kw = []
        outs = []
        for part in split_top_level(args, ','):
            part = part.strip()
            if not part:
                continue
            m = re.match(r'^([A-Za-z_]\w*)\s*=>\s*(.+)$', part, re.DOTALL)
            if m:
                outs.append((m.group(1), m.group(2).strip()))
                continue
            m = re.match(r'^([A-Za-z_]\w*)\s*:=\s*(.+)$', part, re.DOTALL)
            if m:
                kw.append(f'{m.group(1)}={self.expr(m.group(2))}')
            else:
                kw.append(self.expr(part))
        return ', '.join(kw), outs

    # ---------------------------------------------------- 生成类
    def generate(self) -> str:
        body_code = self.translate()
        b = self.b
        cls = f'SCL_{b.name}'
        out = [f'class {cls}:', f'    """SCL {b.kind} {b.name}（自动转译）"""', '']

        # __init__
        out.append('    def __init__(self):')
        out.append('        self._dt = 0.1          # 默认扫描周期 0.1s，测试可改')
        out.append('        self._calls = 0')
        if self.is_fc:
            ret_t = (b.return_type or 'Void').lower()
            out.append(f'        self._ret = {PY_DEFAULT.get(ret_t, "None")}')
        for v in b.vars:
            if v.section == 'temp' or v.name in self.instances:
                continue          # 多重背景字段由 __getattr__ 延迟构造
            typ = v.type.lower()
            if typ in TIMER_TYPES:
                out.append(f'        self.{v.name} = {typ.upper()}Timer()')
            elif v.type in [x.name for x in []]:
                out.append(f'        self.{v.name} = None')
            else:
                init = self.expr(v.init) if v.init else PY_DEFAULT.get(typ, 'None')
                out.append(f'        self.{v.name} = {init}')
        out.append('')

        # 输入输出名清单
        ins = [v.name for v in b.vars if v.section == 'input']
        outs = [v.name for v in b.vars if v.section == 'output']
        out.append(f'    INPUTS = {ins!r}')
        out.append(f'    OUTPUTS = {outs!r}')
        out.append(f'    INSTANCE_TYPES = {self.instances!r}')
        out.append('')

        # execute
        out.append('    def execute(self, **inputs):')
        out.append('        """执行一个扫描周期。dt 由 self._dt 决定。"""')
        out.append('        for k, v in inputs.items():')
        out.append('            if k not in self.INPUTS:')
        out.append("                raise KeyError(f'{k} 不是该块的输入，可用：{self.INPUTS}')")
        out.append('            setattr(self, k, v)')
        out.append('        self._calls += 1')
        out.append('')
        out.append(body_code or '        pass')
        out.append('')
        if self.is_fc:
            # Void 类型 FC 没有返回值，块内也可能没有 RETURN。
            # 只 return self._ret 会让 execute() 返回 None，测试里再取输出就崩。
            out.append('        if self._ret is not None:')
            out.append('            return self._ret')
            out.append('        return {k: getattr(self, k) for k in self.OUTPUTS}')
        else:
            out.append('        return {k: getattr(self, k) for k in self.OUTPUTS}')
        out.append('')

        return '\n'.join(out)


# ============================================================ 运行时

RUNTIME_HEADER = '''# -*- coding: utf-8 -*-
"""自动生成的 SCL 测试运行时 —— 请勿手改，重新运行 scl2py.py 生成。"""

import math
from types import SimpleNamespace


class _Timer:
    """IEC 定时器基类。用扫描周期 dt 累加，不做真实计时。"""

    def __init__(self):
        self.IN = False
        self.PT = 0.0
        self.Q = False
        self.ET = 0.0
        self._acc = 0.0

    def reset(self):
        self.Q = False
        self.ET = 0.0
        self._acc = 0.0

    def call(self, IN=False, PT=0.0, dt=0.1):
        self.IN = IN
        self.PT = float(PT)
        self._step(dt)
        return self.Q

    def _step(self, dt):
        raise NotImplementedError


class TONTimer(_Timer):
    """接通延时：IN 持续为 1 达 PT 后 Q 置位。"""

    def _step(self, dt):
        if not self.IN:
            self.reset()
            return
        self._acc += dt
        self.ET = min(self._acc, self.PT)
        if self._acc >= self.PT:
            self.Q = True


class TOFTimer(_Timer):
    """断开延时：IN 变 0 后 Q 保持 PT 时长。"""

    def _step(self, dt):
        if self.IN:
            self._acc = 0.0
            self.ET = 0.0
            self.Q = True
            return
        if self.Q:
            self._acc += dt
            self.ET = min(self._acc, self.PT)
            if self._acc >= self.PT:
                self.Q = False


class TONRTimer(_Timer):
    """保持型接通延时：IN 变 0 不清零，需显式 reset。"""

    def _step(self, dt):
        if self.IN:
            self._acc += dt
            self.ET = min(self._acc, self.PT)
            if self._acc >= self.PT:
                self.Q = True


class TPTimer(_Timer):
    """脉冲定时器：IN 上升沿触发，Q 保持 PT 时长后自动断开。

    和 TON 的区别：TON 是"IN 一直为 1 就一直为 1"，TP 是"给个上升沿就
    输出固定宽度脉冲，之后无论 IN 是否还保持都会断"。设备里的"点动"、
    "单次动作触发"用它，误用 TON 会导致动作一直持续。
    """

    def __init__(self):
        super().__init__()
        self._was_in = False

    def reset(self):
        super().reset()
        self._was_in = False

    def _step(self, dt):
        rising = self.IN and not self._was_in
        self._was_in = self.IN
        if rising:
            self._acc = 0.0
            self.Q = True
            self.ET = 0.0
            return
        if self.Q:
            self._acc += dt
            self.ET = min(self._acc, self.PT)
            if self._acc >= self.PT:
                self.Q = False


def clamp(v, lo, hi):
    """限幅，对应 SCL 里常见的 IF v < lo THEN v := lo 写法。"""
    return max(lo, min(hi, v))


def _limit(mn, in_, mx):
    """SCL 的 LIMIT(MN, IN, MX)：先卡上限再卡下限。

    参数顺序和 Python 的 min/max 习惯相反，直接映射成 min(max()) 会静默出错，
    所以这里显式按 SCL 的语义实现。
    """
    return max(mn, min(mx, in_))


def _expt(base, exponent):
    """SCL 的 EXPT(a, b) = a 的 b 次方。"""
    return base ** exponent


def _sel(g, in0, in1):
    """SCL 的 SEL(G, IN0, IN1)：G=FALSE 取 IN0，G=TRUE 取 IN1。

    注意不是三元表达式的真假取反——SCL 的 SEL 是"选择器为 1 取第二个"。
    """
    return in1 if g else in0


def _round(v):
    """SCL 的 ROUND：四舍五入到整数，.5 远离零。

    Python 内置 round 是银行家舍入（round(0.5)=0，round(1.5)=2），
    和 PLC 不一致，这里手动处理。
    """
    return int(math.floor(v + 0.5)) if v >= 0 else int(math.ceil(v - 0.5))


def _sqr(v):
    """SCL 的 SQR = 平方。"""
    return v * v


def _frac(v):
    """SCL 的 FRAC：取小数部分，符号跟随原值。"""
    return v - int(v)


def _idiv(a, b):
    """SCL 的整数除法：向零截断，不是向下取整。

    `-7 / 2` 在 PLC 里是 -3（向零），Python 的 `//` 给 -4（向下）。
    两者对负数结果不同，所以不能用 //。
    """
    q = abs(int(a)) // abs(int(b))
    return q if (a >= 0) == (b >= 0) else -q


def _set_bit(obj, field, bit, on, width=None):
    """`"DB_X".Field.3 := TRUE` —— SCL 的字内位访问。

    Python 没有 `obj.field.3` 这种写法，只能读-改-写。
    掩码按字段实际位宽（Word 16 / DWord 32 / LWord 64）——一刀切 16 位
    会把 DWord 的高 16 位清零（实测 DWORD#16#FFFF0000 改第 20 位后变 0）。
    width=None（类型不明）时不做截断，宁可多留位也不静默砍数据；
    位号越界（bit >= width）时整次写入无效，与 TIA 编译期拒绝一致。
    """
    cur = getattr(obj, field, 0)
    cur = int(cur) if isinstance(cur, (int, bool)) else 0
    if width is not None and not (0 <= bit < width):
        return                                   # 越界位：不动数据
    if on:
        val = cur | (1 << bit)
    else:
        val = cur & ~(1 << bit)
    if width is not None:
        val &= (1 << width) - 1
    setattr(obj, field, val)


def _get_bit(obj, field, bit, width=None):
    """`#x := "DB_X".Field.3` —— 字内位读取。"""
    if width is not None and not (0 <= bit < width):
        return False
    cur = getattr(obj, field, 0)
    cur = int(cur) if isinstance(cur, (int, bool)) else 0
    return bool((cur >> bit) & 1)


class ProcessImage:
    """模拟 PLC 过程映像区，测试里可直接读写物理地址。

    有了它，测试就能这样写：

        IO.set_bit('I', 1, 4, True)        # 急停常闭点 %I1.4 给 1
        IO.set_word('I', 'W', 96, 16589)   # %IW96 给 16589（75.0℃）
        blk.execute()
        assert IO.read_bit('Q', 0, 0) is True
    """

    def __init__(self):
        self.bits = {}
        self.words = {}

    def read_bit(self, area, byte, bit):
        return self.bits.get((area, byte, bit), False)

    def write_bit(self, area, byte, bit, value):
        self.bits[(area, byte, bit)] = bool(value)

    def read_word(self, area, size, addr):
        return self.words.get((area, size, addr), 0)

    def write_word(self, area, size, addr, value):
        self.words[(area, size, addr)] = int(value)

    # 测试侧的便捷写法
    def set_bit(self, area, byte, bit, value=True):
        self.write_bit(area, byte, bit, value)

    def set_word(self, area, size, addr, value):
        self.write_word(area, size, addr, value)

    def reset(self):
        self.bits.clear()
        self.words.clear()


IO = ProcessImage()

'''

# 类型名 -> 定时器类
TIMER_CLASS = {
    'ton': 'TONTimer', 'tof': 'TOFTimer', 'tonr': 'TONRTimer',
    'ton_time': 'TONTimer', 'tof_time': 'TOFTimer', 'tonr_time': 'TONRTimer',
    'tp_time': 'TPTimer',
    # IEC_TIMER 是"通用定时器实例"类型，具体行为由调用时的指令决定。
    # 离线测试按接通延时建模（最常见用法），并在报告里注明这一点。
    'iec_timer': 'TONTimer',
}


# ============================================================ 主流程

def transpile_files(paths: list[Path], coverage: dict | None = None
                    ) -> tuple[str, list[str]]:
    """转译一批源文件，返回 (Python 源码, 警告列表)。

    coverage 若给一个 dict，会被填上覆盖度信息（total / transpiled / skipped）。
    用「传进来填」而不是改返回值，是为了不破坏 tests/ 下三个调用点的
    2-tuple 解包——它们的解包一行都不能动。
    """
    warnings: list[str] = []
    blocks: list[SclBlock] = []
    dbs: list[SclDB] = []
    inst_dbs: dict[str, str] = {}     # 实例 DB 名 -> FB 名

    for p in paths:
        try:
            text = p.read_text(encoding='utf-8-sig')
        except UnicodeDecodeError:
            text = p.read_text(encoding='gbk')
        # 声明行是注释，strip_comments 之后就没了，必须先抓。
        for dm in re.finditer(r'^\s*//@instance-db\s+"?([\w]+)"?\s*=\s*"?([\w]+)"?',
                              text, re.MULTILINE):
            inst_dbs[dm.group(1)] = dm.group(2)
        code = strip_comments(text)
        blocks.extend(parse_blocks(code))
        dbs.extend(parse_dbs(code))

    # DB 字段类型表要赶在任何 expr()/转译之前填好：整数除法判定和
    # 位访问掩码都查它。键全小写（SCL 大小写不敏感）。
    DB_FIELD_TYPES.clear()
    for db in dbs:
        DB_FIELD_TYPES[db.name.lower()] = {
            f.lower(): t.lower() for f, (t, _) in db.fields.items()
        }

    # 定时器类名替换：PY_DEFAULT 里没有的类型，用 TIMER_CLASS
    out = [RUNTIME_HEADER]
    out.append('\n# ============================================================ DB 实例\n')

    for db in dbs:
        out.append(f'class DB_{db.name}:')
        out.append('    def __init__(self):')
        if not db.fields:
            out.append('        pass')
        for fname, (ftype, finit) in db.fields.items():
            ft = ftype.strip()
            if ft.startswith('"') and ft.endswith('"'):
                # 多重背景：字段类型是另一个块（"FB_Motor"）。
                # 它不是数据，是行为对象，必须实例化成那个块本身，
                # 否则后面 "DB_Dev".M01(...) 调用的是一个 None。
                out.append(f'        self.{fname} = SCL_{ft.strip(chr(34))}()')
                continue
            default = PY_DEFAULT.get(ftype.lower(), 'None')
            if finit:
                try:
                    default = Transpiler(SclBlock('', '', None, [], '', 1)).expr(finit)
                except Exception:                      # noqa: BLE001
                    pass
            out.append(f'        self.{fname} = {default}')
        out.append('')

    # DB 实例放到文件末尾（所有块定义完之后）：
    # 多重背景字段要实例化 "FB_X"，此刻 SCL_FB_X 还未定义，提前构造会 NameError。
    out.append('')

    # 块
    out.append('\n# ============================================================ 程序块\n')
    ok_blocks: list[str] = []
    for blk in blocks:
        tp = Transpiler(blk)

        # 定时器变量需要正确的类
        for v in blk.vars:
            if v.type.lower() in TIMER_TYPES:
                tp.timers.add(v.name)

        try:
            code = tp.generate()
        except UnsupportedSCL as e:
            warnings.append(f'{blk.name}: {e}')
            continue
        ok_blocks.append(blk.name)

        # 替换定时器构造名
        for v in blk.vars:
            t = v.type.lower()
            if t in TIMER_TYPES:
                code = code.replace(f'self.{v.name} = {t.upper()}Timer()',
                                    f'self.{v.name} = {TIMER_CLASS[t]}()')
        out.append(code)

    # ---------------------------------------------------------------- 覆盖度
    # 「4 通过 / 0 失败」看着像全测完了，其实是只测了转译得出来的那几个块。
    # 跳过原因必须逐块落到产物旁边，run_tests 读它才不会把没测的说成测过。
    if coverage is not None:
        skipped_info = []
        for w in warnings:
            name, _, why = w.partition(':')
            skipped_info.append({'block': name.strip(), 'reason': ' '.join(why.split())})
        coverage.clear()
        coverage.update({
            'total': len(blocks),
            'transpiled': len(ok_blocks),
            'skipped': skipped_info,
            'dbs': len(dbs),
            'instance_dbs': dict(inst_dbs),
            'files': [p.name for p in paths],
        })

    # ---------------------------------------------------------------- 跨块调用
    # SCL 里写 "FC_X"(...)，转译成 self.c_FC_X(...)。但这个 c_ 方法一直没人生成，
    # 于是只要块调块就 AttributeError —— 早先的工程里都是单块独立测试，没暴露出来。
    # 这里补上：注册所有已转译的块，用 __getattr__ 动态接 c_<块名>。
    # 同一个调用点复用同一个被调块实例，这样 FB 的状态语义才接近真机。
    out.append('')
    out.append('# ============================================================ 块注册表\n')
    out.append('_BLOCKS = {')
    for name in ok_blocks:
        out.append(f'    {name!r}: SCL_{name},')
    out.append('}')
    out.append(f'_INSTANCE_DBS = {inst_dbs!r}')
    out.append('')
    out.append('''
def _bind_calls(self, name):
    """跨块调用 self.c_<块名>(...) 与多重背景字段 self.<实例名> 的延迟构造。"""
    if name.startswith('c_'):
        target = name[2:]
        # OB 里的 `"DB_Dev"();` 是带实例 DB 的 FB 调用，要复用那个全局实例
        if target in _INSTANCE_DBS:
            g = globals().get('g_' + target)
            if g is not None:
                self.__dict__[name] = g.execute
                return g.execute
        cls = _BLOCKS.get(_INSTANCE_DBS.get(target, target))
        if cls is not None:
            inst = cls()
            if hasattr(self, '_dt'):
                inst._dt = self._dt
            self.__dict__[name] = inst.execute   # 同一调用点复用实例
            return inst.execute
        raise AttributeError(
            f'块 {target} 不在已转译列表里（它可能被跳过或不存在）')
    fb = getattr(self.__class__, 'INSTANCE_TYPES', {}).get(name)
    if fb:
        cls = _BLOCKS.get(fb)
        if cls is None:
            raise AttributeError(f'实例 {name} 的类型 {fb} 没有被成功转译')
        inst = cls()
        if hasattr(self, '_dt'):
            inst._dt = self._dt
        self.__dict__[name] = inst
        return inst
    raise AttributeError(name)


for _cls in _BLOCKS.values():
    _cls.__getattr__ = _bind_calls
''')

    # 全局 DB 实例：必须在块定义之后，否则多重背景字段无法实例化
    out.append('\n# ============================================================ 全局实例\n')
    gnames: list[str] = []
    for db in dbs:
        out.append(f'g_{db.name} = DB_{db.name}()')
        gnames.append(f'g_{db.name}')
    # 实例 DB 在 SCL 源码里只是一个声明行（TIA 由 Openness API 建），
    # 离线测试里给它造一个对应 FB 的实例，这样 "DB_Dev".M01.xxx 也能读。
    for dbname, fbname in inst_dbs.items():
        out.append(f'g_{dbname} = _BLOCKS[{fbname!r}]()')
        gnames.append(f'g_{dbname}')
    out.append('')

    # run_tests 在每个用例之间调用它：全局 DB 是模块级单例，
    # 不重建的话上个用例的值会漏进下个用例（实测 Seen 残留）。
    if gnames:
        out.append('def _reset_globals():')
        out.append('    """重建全部全局 DB / 实例 DB，用例之间状态清零。"""')
        out.append('    global ' + ', '.join(gnames))
        for db in dbs:
            out.append(f'    g_{db.name} = DB_{db.name}()')
        for dbname, fbname in inst_dbs.items():
            out.append(f'    g_{dbname} = _BLOCKS[{fbname!r}]()')
        out.append('')

    return '\n'.join(out), warnings


def validate_python(code: str, blocks: list[SclBlock]) -> list[str]:
    """生成后立刻做语法校验。

    转译器输出的语法错误如果留到测试运行时才暴露，排查成本高得多；
    这里先编译一遍，把出错的块名和行号直接报出来。
    """
    try:
        compile(code, '<generated>', 'exec')
        return []
    except SyntaxError as e:
        # 定位到具体是哪个块：按行号找最近的 class 定义
        lines = code.split('\n')
        upto = lines[:max(0, (e.lineno or 1) - 1)]
        owner = ''
        for ln in reversed(upto):
            if ln.startswith('class '):
                owner = ln.split()[1].rstrip(':')
                break
        detail = f'{owner}（生成文件第 {e.lineno} 行）: {e.msg}'
        if e.text:
            detail += f'\n    生成代码: {e.text.strip()}'
        return [f'语法校验失败 — {detail}']


def main() -> int:
    ap = argparse.ArgumentParser(description='SCL → Python 转译器（用于离线单元测试）')
    ap.add_argument('path', help='SCL 源文件或目录')
    ap.add_argument('-o', '--output', default='_gen', help='输出目录（默认 _gen）')
    ap.add_argument('--show', metavar='BLOCK', help='只打印指定块的转译结果，不写文件')
    ap.add_argument('--no-exclude', action='store_true',
                    help='不做目录/文件排除，收下所有 .scl（工程就在 _bak/_gen 这类目录下时用）')
    args = ap.parse_args()

    root = Path(args.path).expanduser().resolve()
    if not root.exists():
        print(f'路径不存在：{root}', file=sys.stderr)
        return 2

    skipped: list[tuple[str, str]] = []
    if root.is_file():
        paths = [root]
    else:
        paths, skipped = _pathrules.iter_source(
            root, {'.scl'}, exclude=not args.no_exclude)
        report = _pathrules.skip_report(skipped)
        if report:
            print(f'[跳过] {report[0]}', file=sys.stderr)
            for line in report[1:]:
                print(line, file=sys.stderr)

    if not paths:
        if skipped:
            # 静默排除会把「目录规则吃掉了文件」伪装成「文件不存在」。
            # 上一次就是因此把 _simrt 下的工程判成"没生成"。
            print(f'没有可转译的 .scl 文件：{len(skipped)} 个文件被目录规则跳过（清单见上）。'
                  f'确认要找的就是它们，就把工程移出产物/备份目录，或用 --no-exclude 重跑。',
                  file=sys.stderr)
        else:
            print('没有找到 .scl 文件', file=sys.stderr)
        return 2

    coverage: dict = {}
    code, warnings = transpile_files(paths, coverage)

    # 语法自检：生成的文件必须能被 Python 解析，否则等于交了个坏产物
    syntax_errors = validate_python(code, blocks_holder := [])
    if syntax_errors:
        print('\n[严重] 生成的 Python 有语法错误：', file=sys.stderr)
        for e in syntax_errors:
            print(f'  {e}', file=sys.stderr)
        print('  这是转译器缺陷，请把上面的「生成代码」贴给维护者。', file=sys.stderr)
        return 1

    for w in warnings:
        print(f'[跳过] {w}', file=sys.stderr)

    if args.show:
        marker = f'class SCL_{args.show}'
        idx = code.find(marker)
        if idx < 0:
            print(f'未找到块 {args.show}', file=sys.stderr)
            return 1
        end = code.find('\nclass ', idx + 1)
        print(code[idx:end if end > 0 else None])
        return 0

    outdir = Path(args.output)
    outdir.mkdir(parents=True, exist_ok=True)
    target = outdir / 'scl_generated.py'
    target.write_text(code, encoding='utf-8')

    # 覆盖度声明：先说清「哪些块根本没进测试」，再说生成了多少行。
    cov_path = outdir / 'coverage.json'
    cov_path.write_text(json.dumps(coverage, ensure_ascii=False, indent=2),
                        encoding='utf-8')
    print(f'覆盖度：本工程 {coverage["total"]} 个块，转译 {coverage["transpiled"]} 个，'
          f'跳过 {len(coverage["skipped"])} 个')
    for s in coverage['skipped']:
        print(f'  - {s["block"]}：{s["reason"]}')
    if coverage['skipped']:
        print('  ↑ 这些块没有参与单元测试，别把「全部通过」读成「全部块都测过」')

    print(f'已生成 {target}  （{len(code.splitlines())} 行）')
    print(f'覆盖度清单：{cov_path}')
    if warnings:
        print(f'{len(warnings)} 个块无法转译，详见上方 [跳过] 说明', file=sys.stderr)
    return 0 if not warnings else 1


if __name__ == '__main__':
    sys.exit(main())
