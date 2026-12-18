#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCL 静态检查器  v2.0

在导入 TIA Portal 之前离线发现结构性缺陷。设计原则来自两个开源项目：
  * core-engineering/siemens-plc-tools —— 先剥注释再数关键字、规则可执行化、
    "不支持就带行号报错，绝不静默降级"
  * 西门子编程风格指南 —— 命名、块头注释、REGION 分区

检查项
------
错误级（必须修，否则导入/运行出问题）
  E0  源文件无法读取 / 目录里没有源文件
  E1  块结构不配对（FUNCTION/DATA_BLOCK/VAR/IF/FOR/WHILE/CASE/REGION/STRUCT）
  E2  引用未定义的 DB，或 DB 中不存在的字段
  E3  调用未定义的块
  E4  双线圈：同一 %Q / 同一 DB 输出位被多处赋值
  E5  数组常量下标越界
  E6  TEMP 变量被当跨周期状态用（自增/自赋值，或 VAR_TEMP 里声明了定时器/计数器/
      边沿检测实例/项目内 FB 实例）—— 必为 bug
  E7  同一块内重复定义变量名

警告级（需人工确认）
  W0  同一 %Q 在分支中赋值多次（互斥分支提示，区别于 E4 的顺序双线圈）
  W1  除法，分母未见零值保护
  W2  声明但从未被引用的 DB 字段（嵌套路径 "DB".M01.F 也算引用）
  W4  魔法数字（同一字面量出现 >=2 次且不在白名单）
  W5  命名不符合规范（块 PascalCase、变量 camelCase 或 PascalCase 一致）
  W6  块缺头注释（Title / 版本 / 变更记录）
  W7  块体未使用 REGION 分区
  W8  数组下标硬编码

提示级
  I1  LAD 块（源文件无文本形式，无法静态检查）
  I2  REAL 用 = 比较（浮点相等不可靠）
  I3  文件为 GBK 编码（STEP 7 外部源按 ANSI 读，GBK 是安全编码，勿转 UTF-8）
  I4  有源文件被排除规则跳过（清单在报告里显式列出，不静默）

用法
----
    python check_scl.py <目录或文件> [--json] [--quiet]
    python check_scl.py . --json > report.json

退出码：0 = 无错误；1 = 有错误；2 = 无法检查（目录无源文件等）
"""

from __future__ import annotations

import argparse
import codecs
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

# 同目录模块：目录/文件排除规则与 scl2py.py 共用一份
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pathrules  # noqa: E402

# ============================================================ 常量与正则

# .db：TIA Openness GenerateSource 导出全局/实例 DB 时的原生扩展名。
# .udt：GenerateSource 导出 UDT (PlcStruct) 时的原生扩展名（V19 实测：给 .scl/.db 都会被拒）。
# 只收文本里真有 DATA_BLOCK 的 .db（目录里其他 .db 如 SQLite 数据库不算源码）。
SRC_SUFFIX = {".scl", ".s7dcl", ".db", ".udt"}

# 这些目录不是源码，扫进来只会互相覆盖（实测教训：scl_gbk/ 与 _bak/ 下的
# 同名旧版把正式文件盖掉，导致 295 条假错误）
#
# 规则本身搬到了 _pathrules.py，与 scl2py.py 共用一份：以前两边各写一套
# （这边只排 _bak 前缀，那边 startswith('_') 一刀切），同一台机器上给出
# 不同答案。这里保留两个别名只为报告文案能引用名单，不要再往本地加规则。
EXCLUDE_DIRS = _pathrules.EXCLUDE_DIRS
EXCLUDE_FILES = _pathrules.EXCLUDE_FILES

BLOCK_DEF = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|ORGANIZATION_BLOCK|TYPE)\s+'
    r'(?:"([^"\n]+)"|([A-Za-z_\u4e00-\u9fff]\w*))',
    re.MULTILINE,
)

# 这些词不是块名（TYPE 后可能跟基础类型）
NON_BLOCK_NAMES = {'VOID', 'INT', 'DINT', 'REAL', 'LREAL', 'BOOL', 'WORD', 'DWORD', 'BYTE'}


def iter_block_defs(code: str):
    """遍历块定义，产出 (类型, 块名)。

    FUNCTION 可以带返回类型（`FUNCTION "FC_X" : Word`），所以不能用行尾锚定；
    同时要支持不带引号的写法。
    """
    for m in BLOCK_DEF.finditer(code):
        kind = m.group(1)
        name = (m.group(2) or m.group(3) or '').strip()
        if name and name.upper() not in NON_BLOCK_NAMES:
            yield kind, name
FIELD_DEF = re.compile(
    # 类型部分允许两种写法：
    #   M01      : "FB_Motor";     多重背景（FB 实例）
    #   TempRaw  : Int;            普通类型
    # 早先只接受不带引号的类型，于是 DB_Dev 里所有多重背景实例都被判"字段不存在"。
    r'^[ \t]+([A-Za-z_]\w*)\s*:\s*("[^"]+"|[A-Za-z_][\w\.\[\]\s]*?)\s*(?::=|;)',
    re.MULTILINE,
)
DB_REF = re.compile(r'"([A-Za-z_]\w*)"\s*\.\s*([A-Za-z_]\w*)')
CALL_REF = re.compile(r'"([A-Za-z_]\w*)"\s*\(')
Q_WRITE = re.compile(r'(%Q[BWD]?\d+(?:\.\d+)?)\s*:=', re.IGNORECASE)
# 把 %Q 地址拆成「字节 + 可选位 + 宽度」，供 E8 做位区间展开
# （2026-12-13 复审计：只按地址字符串比对，%QW64 与 %Q64.0 被当成两个无关地址，
#  而 QW64 一次写掉 Q64.0–Q65.7，两块分写同一位运行时照样互相顶掉）
Q_ADDR = re.compile(r'%Q([BWD]?)(\d+)(?:\.(\d+))?', re.IGNORECASE)
_Q_WIDTH = {'B': 8, 'W': 16, 'D': 32, '': 1}


def q_bit_range(addr: str) -> tuple[int, int] | None:
    """把 %Q 地址展开成它覆盖的**位**区间 [lo, hi]（位号 = 字节号*8 + 位号）。

    %Q0.0 -> (0,0)；%QB64 -> (512,519)；%QW64 -> (512,527)；%QD64 -> (512,543)。
    %Q64.8 这种越界写法、或解析不出来的写法，返回 None（交给别的规则，不在这里猜）。
    """
    m = Q_ADDR.fullmatch(addr.strip())
    if not m:
        return None
    kind = m.group(1).upper()
    base = int(m.group(2)) * 8
    if m.group(3) is not None:
        bit = int(m.group(3))
        if bit > 7:
            return None
        return (base + bit, base + bit)
    return (base, base + _Q_WIDTH[kind] - 1)


# E10 用：Q/M 区的字/位地址都能展开成位区间
AREA_ADDR = re.compile(r'%([IQM])([BWD]?)(\d+)(?:\.(\d+))?', re.IGNORECASE)


def area_bit_range(addr: str) -> tuple[str, int, int] | None:
    """'%QW64' -> ('Q', 512, 527)；不认识的写法返回 None。"""
    m = AREA_ADDR.fullmatch(addr.strip())
    if not m:
        return None
    area = m.group(1).upper()
    kind = (m.group(2) or '').upper()
    base = int(m.group(3)) * 8
    if m.group(4) is not None:
        bit = int(m.group(4))
        if bit > 7:
            return None
        return area, base + bit, base + bit
    return area, base, base + _Q_WIDTH[kind] - 1


# 跨 OB 共写：写全局 DB 成员（"DB".字段 := ...）与 %M/%Q 地址
DB_WRITE = re.compile(
    r'"([A-Za-z_]\w*)"\s*\.\s*([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*:=')
AREA_WRITE = re.compile(
    r'(%(?:[QM])[BWD]?\d+(?:\.\d+)?)\s*:=', re.IGNORECASE)


def ob_class(name: str, raw_segment: str = '') -> str:
    """判断 OB 属于哪一类：ProgramCycle / CyclicInterrupt / Other。

    优先读源码里显式写的 `//@ob-type ProgramCycle` / `//@ob-type CyclicInterrupt`；
    没写时按常见命名判断（Main/OB1/主循环 = ProgramCycle；OB30..OB38/循环中断 = CyclicInterrupt）。
    其他 OB 归 Other，不参与跨 OB 共写比较（未知类别不猜）。
    """
    m = re.search(r'//@ob-type\s+([A-Za-z_]+)', raw_segment)
    if m:
        v = m.group(1).lower()
        if 'cyclic' in v or 'interrupt' in v or '循环中断' in v:
            return 'CyclicInterrupt'
        if 'program' in v or 'cycle' in v or '主循环' in v:
            return 'ProgramCycle'
    low = name.lower()
    if (low in ('main', 'ob1', 'ob_main', 'obmain', 'programcycle', '主循环', '主程序')
            or re.match(r'^(ob_?)?main(?:_|$)', low)
            or re.match(r'^ob1(?:\b|_)', low)):
        return 'ProgramCycle'
    if re.search(r'ob3[0-8]\b', low) or 'cyclic' in low or '循环中断' in low \
            or 'interrupt' in low:
        return 'CyclicInterrupt'
    return 'Other'

# 块头注释里的日期，I5 用它判断「账记到哪一天」
RE_HEADER_DATE = re.compile(r'\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b')
# 切出单个块体（块头到 END_xxx）。flags 必须写在 compile 里 ——
# Pattern.search(str, pos) 的第二个位置参数是 pos 不是 flags（踩过的坑）。
BODY_BLOCK = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+"?([^"\n:]+?)"?\s*'
    r'(?::\s*\w+)?\s*$(.*?)^\s*END_(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)',
    re.MULTILINE | re.DOTALL)
# 跨块双线圈的豁免标记（写在块体任意位置的注释里）
ALLOW_DUAL_COIL = '@allow-dual-coil'
ARRAY_DEF = re.compile(r'(\w+)\s*:\s*Array\s*\[\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*\]', re.IGNORECASE)

# TEMP 变量自引用赋值：#x := ... #x ...（TEMP 每周期清零，自引用必为 bug）
TEMP_SELF_REF = re.compile(r'#(\w+)\s*:=\s*[^;\n]*#\1\b')
# stateful-on-temp（思路搬自 AEW PlcSemanticHazardAnalyzer）：定时器/计数器/边沿检测
# 实例和 FB 实例自带跨调用状态，放进 VAR_TEMP 每个周期都会重新初始化。
STATE_TEMP_TYPE = re.compile(
    r'^(?:TON|TOF|TP|TONR|CTU|CTD|CTUD|[RF]_TRIG|IEC_\w*(?:TIMER|COUNTER))'
    r'(?:_(?:L?TIME|U?[SDL]?INT))?$', re.IGNORECASE)
ARRAY_PREFIX = re.compile(r'^(?:Array\s*\[[^\]]*\]\s*of\s*)+', re.IGNORECASE)

# 数值字面量（排除 16# 十六进制、T#/S5T# 时间、数组下标、注释）
NUM_LITERAL = re.compile(r'(?<![\w#.$])(-?\d+\.?\d*)(?![\w#.])')

# 魔法数字白名单：这些值无需抽常量
MAGIC_OK = {"0", "1", "-1", "2", "0.0", "1.0", "0.5", "2.0", "10", "100", "1000", "100.0"}

# 块头注释应包含的关键词（任一命中即算有头注释）
HEADER_KEYS = ("title:", "title：", "标题", "版本", "version", "change log", "变更", "author", "作者")

# LAD 块：源文件里只有调用、没有文本定义，所以"找不到定义"是正常的。
# 不设默认值——不同工程的 LAD 块不同，写死一个块名等于给某个工程开后门。
# 需要时用 --lad 传入，或读 lad_import.ps1 -List 的输出。
DEFAULT_LAD: set[str] = set()

# 命名规范
RE_PASCAL = re.compile(r'^[A-Z][A-Za-z0-9]*$')
RE_CAMEL = re.compile(r'^[a-z][A-Za-z0-9]*$')
RE_PREFIX_TYPE = re.compile(r'^(UDT_|type)[A-Za-z0-9]')
# 允许的例外：全大写下划线常量、含中文
RE_SCREAMING = re.compile(r'^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$')


# ============================================================ 预处理

def strip_comments(text: str) -> str:
    """去掉 // 行注释和 (* *) 块注释，保留字符串内容。

    顺序很重要：先剥块注释（可能跨行），再逐行剥行注释。
    开源项目 siemens-plc-tools 的教训：不剥注释就数关键字会大量误报。
    """
    # (* ... *) 块注释，可跨行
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


def read_source(p: Path) -> tuple[str, str]:
    """读取源码，自动探测编码。返回 (文本, 编码名)。

    TIA 导出的 .scl 在中文 Windows 上常被存成 GBK；同一份工程的 utf8/gbk
    副本混放在不同目录时，用固定 utf-8 硬读会得到乱码并让解析静默失败。
    """
    raw = p.read_bytes()

    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode('utf-8-sig'), 'utf-8-sig'
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode('utf-16'), 'utf-16'

    for enc in ('utf-8', 'gbk'):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue

    return raw.decode('utf-8', errors='replace'), 'utf-8(replace)'


def is_source(p: Path, root: Path, use_exclude: bool = True) -> bool:
    """判断是否为待检查的源码文件，跳过备份、导出、交叉引用。

    排除规则在 _pathrules.py，与 scl2py.py 同一份。``use_exclude=False`` 时
    只按后缀收，用于工程本身就在 _bak/_gen 这类目录下的情况。
    """
    # 纯数字结尾的 .db（如 Vci.db 之外）仍需保留，但 TIA 目录已整体排除
    if p.suffix.lower() not in SRC_SUFFIX:
        return False
    return not use_exclude or _pathrules.excluded(p, root) is None


def norm_number(s: str) -> str:
    """数值归一化，用于魔法数字分组（1 和 1.0 视为不同）。"""
    return s.strip()


# ============================================================ 检查器

class Checker:
    def __init__(self, root: Path, lad_blocks: set[str] | None = None,
                 use_exclude: bool = True):
        self.root = root
        self.files: dict[str, dict] = {}
        self.errors: list[tuple[str, str, int, str]] = []
        self.warnings: list[tuple[str, str, int, str]] = []
        self.infos: list[tuple[str, str, int, str]] = []
        # 被 EXCLUDE_DIRS/FILES 挡掉的源文件。必须在报告里明说——
        # 静默排除曾把坏文件藏起来，报出"0 错 0 警告"的假通过。
        self.skipped: list[str] = []
        # 每个被跳过文件的理由，键与 self.skipped 一致
        self.skip_reasons: dict[str, str] = {}
        self.use_exclude = use_exclude

        self.db_fields: dict[str, set[str]] = defaultdict(set)
        self.udt_fields: dict[str, set[str]] = defaultdict(set)
        self.blocks: set[str] = set()
        self.block_kind: dict[str, str] = {}
        self.fb_interface: dict[str, set[str]] = defaultdict(set)
        self.lad_blocks = DEFAULT_LAD | (lad_blocks or set())
        self.ob_classes: dict[str, list[str]] = {}
        self.block_numbers: dict[str, int] = {}

    # -------------------------------------------------------- 载入
    def load(self) -> None:
        if self.root.is_file():
            base = self.root.parent
            paths = [self.root]
        else:
            base = self.root
            paths = []
            for p in sorted(self.root.rglob('*')):
                if not p.is_file():
                    continue
                if is_source(p, self.root, self.use_exclude):
                    paths.append(p)
                elif p.suffix.lower() in SRC_SUFFIX:
                    # 后缀像源码但被排除规则挡下：路径和**理由**都要记。
                    # 只记路径的话，用户看不出是哪个目录名把文件挡了。
                    rel = str(p.relative_to(base))
                    self.skipped.append(rel)
                    self.skip_reasons[rel] = (
                        _pathrules.excluded(p, self.root) or '未知原因')

        for p in paths:
            try:
                text, enc = read_source(p)
            except OSError as e:
                self.errors.append(('E0', p.name, 0, f'无法读取：{e}'))
                continue
            if p.suffix.lower() == '.db' and not re.search(r'^\s*DATA_BLOCK\b', text, re.MULTILINE):
                continue  # 普通 .db 数据库文件，不是 TIA 导出的 DB 源码

            # 用相对路径做键：不同目录下的同名文件必须各自保留，
            # 否则后读的会静默覆盖先读的
            try:
                key = str(p.relative_to(base))
            except ValueError:
                key = p.name

            self.files[key] = {
                'raw': text,
                'code': strip_comments(text),
                'path': p,
                'encoding': enc,
            }

        if self.skipped:
            # 只报"跳过 N 个"不够——必须让用户看到**为什么**被跳过。
            detail = '；'.join(
                f'{k}（{self.skip_reasons.get(k, "未知原因")}）'
                for k in self.skipped[:10])
            more = f'…等 {len(self.skipped)} 个' if len(self.skipped) > 10 else ''
            # 守恒：收到的候选文件数 = 本次检查数 + 跳过数，两个数都要给，
            # 单独出现一个数字时用户无从核对漏没漏。
            self.infos.append(
                ('I4', '-', 0,
                 f'已跳过 {len(self.skipped)} 个被排除目录/规则挡下的源文件'
                 f'（候选 {len(self.files) + len(self.skipped)} 个 = 检查 {len(self.files)} + 跳过 {len(self.skipped)}）：'
                 f'{detail}{more}。若其中有需要检查的，把它移出排除目录（'
                 f'{ "、".join(sorted(EXCLUDE_DIRS)) }），或加 --no-exclude 重跑'))

        if not self.files:
            self.errors.append(
                ('E0', '-', 0, f'没有找到 SCL 源文件（.scl/.s7dcl/.db）：{self.root}'))
            return

        # 编码提示：GBK 文件在 TIA 里导入可能乱码
        gbk = [k for k, f in self.files.items() if f['encoding'] == 'gbk']
        for k in gbk:
            self.infos.append(
                ('I3', k, 0, '文件为 GBK 编码 —— STEP 7 外部源按 ANSI 读取，'
                     'GBK 正是安全编码，直接导入即可，不要转 UTF-8（会乱码）'))

    # -------------------------------------------------------- 符号表
    def build_symbols(self) -> None:
        # 第一遍：块定义 + FB 接口字段（供实例 DB 继承）
        for f in self.files.values():
            code = f['code']
            for kind, name in iter_block_defs(code):
                name = name.strip()
                self.blocks.add(name)
                self.block_kind[name] = kind

            for m in re.finditer(
                r'^\s*FUNCTION_BLOCK\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_FUNCTION_BLOCK',
                code, re.MULTILINE | re.DOTALL,
            ):
                fb, body = m.group(1).strip(), m.group(2)
                # 只有 INPUT/OUTPUT/IN_OUT/STAT/INST 会成为实例 DB 的字段，TEMP 不会。
                # `VAR` 也必须算进来：FB 里的 VAR 就是 Static，多重背景正是写在 VAR 段。
                # （踩过的坑：漏了 VAR，DB_Dev 这个实例 DB 的字段就查不到，
                #   引用 "DB_Dev".M01 被误报成"字段不存在"）
                for vm in re.finditer(
                    r'^\s*(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_STAT|VAR_INST|VAR)\b(.*?)^\s*END_VAR',
                    body, re.MULTILINE | re.DOTALL,
                ):
                    for fm in FIELD_DEF.finditer(vm.group(2)):
                        self.fb_interface[fb].add(fm.group(1))

        # 第二遍：UDT 与 DATA_BLOCK
        for f in self.files.values():
            code = f['code']

            for m in re.finditer(r'^\s*TYPE\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_TYPE',
                                 code, re.MULTILINE | re.DOTALL):
                udt, body = m.group(1).strip(), m.group(2)
                for fm in FIELD_DEF.finditer(body):
                    self.udt_fields[udt].add(fm.group(1))

            for m in re.finditer(r'^\s*DATA_BLOCK\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_DATA_BLOCK',
                                 code, re.MULTILINE | re.DOTALL):
                db, body = m.group(1).strip(), m.group(2)

                if re.search(r'^\s*STRUCT\s*$', body, re.MULTILINE):
                    for fm in FIELD_DEF.finditer(body):
                        self.db_fields[db].add(fm.group(1))
                    # DB 里若含 UDT 类型字段，把 UDT 字段也并入（供 "DB.X.Y" 两级引用）
                    for fm in FIELD_DEF.finditer(body):
                        t = fm.group(2).strip().strip('"')
                        if t in self.udt_fields:
                            self.db_fields[db] |= self.udt_fields[t]
                elif re.search(r'^\s*VAR\b', body, re.MULTILINE):
                    # TIA GenerateSource 导出的全局 DB：字段写在 VAR ... END_VAR 里（不是 STRUCT）
                    for fm in FIELD_DEF.finditer(body):
                        self.db_fields[db].add(fm.group(1))
                    for fm in FIELD_DEF.finditer(body):
                        t = fm.group(2).strip().strip('"')
                        if t in self.udt_fields:
                            self.db_fields[db] |= self.udt_fields[t]
                else:
                    # 实例 DB：字段继承自 FB 接口
                    refs = re.findall(r'"([^"]+)"', body)
                    if refs:
                        fb = refs[-1].strip()
                        self.db_fields[db] |= self.fb_interface.get(fb, set())
                        self.block_kind[db] = 'INSTANCE_DB'
                    else:
                        self.db_fields[db]  # 建键占位

        # 实例 DB 的显式声明：//@instance-db DB_Dev = FB_DeviceCycle
        # 这种 DB 的接口由 FB 决定，SCL 源里写不出来（TIA 不认
        # `DATA_BLOCK "X" "FB_Y"`，会生成一个空 DB），只能由
        # deploy_scl.py 走 Openness 的 CreateInstanceDB 创建。
        # 必须放在所有文件扫完之后：声明可能写在 20_DB.scl 里，而它引用的
        # FB 定义在 40_FB_Device.scl，按文件顺序 FK 会拿到空的接口表。
        for f in self.files.values():
            for m in re.finditer(r'^\s*//@instance-db\s+"?([\w]+)"?\s*=\s*"?([\w]+)"?',
                                 f['raw'], re.MULTILINE):
                db, fb = m.group(1), m.group(2)
                self.db_fields[db] |= self.fb_interface.get(fb, set())
                self.block_kind[db] = 'INSTANCE_DB'

    # -------------------------------------------------------- E1 结构配对
    def check_structure(self) -> None:
        """逐行追踪嵌套深度，能定位到具体行号；不用总数相减。

        总数相减只能报"不配对"，说不出在哪一行。逐行深度追踪还能发现
        "先多一个 END_IF 再多一个 IF"这种总数相等但实际错乱的情况。
        """
        pairs = [
            ('FUNCTION_BLOCK', r'\bFUNCTION_BLOCK\b', r'\bEND_FUNCTION_BLOCK\b'),
            ('DATA_BLOCK', r'\bDATA_BLOCK\b', r'\bEND_DATA_BLOCK\b'),
            ('ORGANIZATION_BLOCK', r'\bORGANIZATION_BLOCK\b', r'\bEND_ORGANIZATION_BLOCK\b'),
            ('TYPE', r'^\s*TYPE\s', r'^\s*END_TYPE\b'),
            ('IF', r'\bIF\b[^;\n]*?\bTHEN\b', r'\bEND_IF\b'),
            ('CASE', r'\bCASE\b', r'\bEND_CASE\b'),
            ('FOR', r'\bFOR\b', r'\bEND_FOR\b'),
            ('WHILE', r'\bWHILE\b', r'\bEND_WHILE\b'),
            ('REPEAT', r'\bREPEAT\b', r'\bEND_REPEAT\b'),
            ('REGION', r'\bREGION\b', r'\bEND_REGION\b'),
        ]

        for fname, f in self.files.items():
            # 字符串字面量里的 IF/VAR 不是块结构，先摘掉再计数
            # （'IF something THEN' 曾被报"IF 未闭合"）
            code_ns = re.sub(r"'[^']*'", "''", f['code'])
            lines = code_ns.split('\n')

            for label, popen, pclose in pairs:
                # FUNCTION 要单独处理：FUNCTION_BLOCK 也含 "FUNCTION"
                depth, opened_at, reported = 0, 0, False
                for lineno, line in enumerate(lines, 1):
                    n_open = len(re.findall(popen, line, re.IGNORECASE))
                    n_close = len(re.findall(pclose, line, re.IGNORECASE))

                    if n_open and depth == 0:
                        opened_at = lineno
                    depth += n_open - n_close

                    if depth < 0 and not reported:
                        self.errors.append(
                            ('E1', fname, lineno, f'{label} 多出一个 END_{label}（无对应开头）'))
                        reported = True
                        depth = 0
                if depth > 0 and not reported:
                    self.errors.append(
                        ('E1', fname, opened_at, f'{label} 未闭合：第 {opened_at} 行开始，缺 {depth} 个 END_{label}'))

            # FUNCTION（排除 FUNCTION_BLOCK）
            n_fun = len(re.findall(
                r'^\s*FUNCTION\s+(?:"[^"\n]+"|[A-Za-z_]\w*)', f['code'], re.MULTILINE))
            n_endfun = len(re.findall(r'\bEND_FUNCTION\b(?!_BLOCK)', f['code']))
            if n_fun != n_endfun:
                self.errors.append(('E1', fname, 0, f'FUNCTION/END_FUNCTION 不配对：{n_fun} / {n_endfun}'))

            # VAR / END_VAR
            n_var = len(re.findall(r'^\s*VAR(?:_[A-Z_]+)?\b', f['code'], re.MULTILINE))
            n_endvar = len(re.findall(r'^\s*END_VAR\b', f['code'], re.MULTILINE))
            if n_var != n_endvar:
                self.errors.append(('E1', fname, 0, f'VAR/END_VAR 不配对：{n_var} / {n_endvar}'))

            # STRUCT / END_STRUCT
            n_st = len(re.findall(r'^\s*STRUCT\s*$', f['code'], re.MULTILINE))
            n_endst = len(re.findall(r'^\s*END_STRUCT\b', f['code'], re.MULTILINE))
            if n_st != n_endst:
                self.errors.append(('E1', fname, 0, f'STRUCT/END_STRUCT 不配对：{n_st} / {n_endst}'))

    # -------------------------------------------------------- E2 字段引用
    def check_references(self) -> None:
        for fname, f in self.files.items():
            for lineno, line in enumerate(f['code'].split('\n'), 1):
                for db, field in DB_REF.findall(line):
                    if db in self.udt_fields:
                        continue          # UDT 类型名被当限定符用
                    if db not in self.db_fields:
                        if db.startswith('DB_') or db.startswith('DB'):
                            self.errors.append(
                                ('E2', fname, lineno, f'引用了未定义的 {db}.{field}'))
                        continue
                    if field not in self.db_fields[db]:
                        self.errors.append(
                            ('E2', fname, lineno, f'{db} 中不存在字段 {field}'))

    # -------------------------------------------------------- E3 调用
    def check_calls(self) -> None:
        for fname, f in self.files.items():
            for lineno, line in enumerate(f['code'].split('\n'), 1):
                for name in CALL_REF.findall(line):
                    if name in self.db_fields or name in self.udt_fields:
                        continue          # "DB_X"(...) 不是调用
                    if name in self.lad_blocks:
                        self.infos.append(
                            ('I1', fname, lineno, f'{name} 是 LAD 块，源文件无文本形式，需在 TIA 内确认'))
                        continue
                    if name not in self.blocks:
                        # 实例 DB 是"调用时由 TIA 自动创建"的，源文件里没有它的定义。
                        # `"FB_X_DB"();` 这种写法合法：X_DB 是 FB_X 的实例 DB。
                        owner = name[:-3] if name.endswith('_DB') else ''
                        if owner and owner in self.blocks:
                            continue
                        self.errors.append(('E3', fname, lineno, f'调用了未定义的块 {name}'))

    # -------------------------------------------------------- E4 双线圈
    def check_double_coil(self) -> None:
        """区分"互斥分支里各赋一次"（合法）和"顺序执行两次"（真 bug）。

        判据：两次赋值之间若出现 IF/ELSIF/ELSE/CASE 等分支关键字，视为互斥；
        否则就是顺序执行两遍，后写的必然覆盖先写的。
        """
        for fname, f in self.files.items():
            lines = f['code'].split('\n')
            writes: dict[str, list[int]] = defaultdict(list)

            for lineno, line in enumerate(lines, 1):
                for q in Q_WRITE.findall(line):
                    writes[q.upper()].append(lineno)

            for q, lns in writes.items():
                if len(lns) < 2:
                    continue

                hard = []      # 顺序执行两次 -> 真双线圈
                soft = []      # 分支/条件互斥，只提示
                # 按 IF/CASE 嵌套深度判定。早先"中间出现过 IF 就算互斥"太粗：
                # 无关的 IF 开完就关，两次顶层赋值照样被降级成 W0，真双线圈被放过。
                depths = []
                d = 0
                for line in lines:
                    depths.append(d)
                    d += len(re.findall(r'\bIF\b|\bCASE\b', line, re.IGNORECASE))
                    d -= len(re.findall(r'\bEND_(?:IF|CASE)\b', line, re.IGNORECASE))

                def is_branch(line: str) -> bool:
                    if re.search(r'\b(ELSE|ELSIF)\b', line, re.IGNORECASE):
                        return True
                    # CASE 分支标签：`1 :` / `'A' :`（赋值的 `x :=` 不会命中）
                    return re.match(r'^\s*[^:\s]+\s*:\s*(?![:=])', line) is not None

                for a, b in zip(lns, lns[1:]):
                    da, db = depths[a - 1], depths[b - 1]
                    if db != da:
                        soft.append((a, b))          # 一侧嵌套更深 = 条件覆盖
                        continue
                    between = lines[a:b - 1]
                    dips = any(depths[k] < da for k in range(a, b - 1))
                    branch = any(depths[k] == da and is_branch(lines[k])
                                 for k in range(a, b - 1))
                    if dips or branch:
                        soft.append((a, b))
                    else:
                        hard.append((a, b))

                if hard:
                    pairs = ', '.join(f'{a}→{b}' for a, b in hard)
                    self.errors.append(
                        ('E4', fname, hard[0][0],
                         f'{q} 顺序赋值 {len(lns)} 次（相邻对 {pairs}），'
                         f'后写的会覆盖先写的'))
                elif soft:
                    self.warnings.append(
                        ('W0', fname, soft[0][0],
                         f'{q} 在分支中赋值 {len(lns)} 次（行 {",".join(map(str, lns))}），'
                         f'确认分支是否互斥'))

    # -------------------------------------------------------- E5 数组越界
    def check_array_bounds(self) -> None:
        # 键必须带文件名：两个块里的同名数组（Arr[0..3] 与 Arr[1..10]）
        # 早先按名字全局索引，后声明的把先声明的顶掉，越界检查张冠李戴。
        arrays: dict[tuple[str, str], tuple[int, int]] = {}
        for fname, f in self.files.items():
            for m in ARRAY_DEF.finditer(f['code']):
                arrays[(fname, m.group(1))] = (int(m.group(2)), int(m.group(3)))

        for fname, f in self.files.items():
            for lineno, line in enumerate(f['code'].split('\n'), 1):
                for (afname, name), (lo, hi) in arrays.items():
                    if afname != fname:
                        continue          # 数组是块内声明，只查本文件的用法
                    for idx in re.findall(rf'\b{re.escape(name)}\s*\[\s*(-?\d+)\s*\]', line):
                        i = int(idx)
                        if i < lo or i > hi:
                            self.errors.append(
                                ('E5', fname, lineno, f'{name}[{i}] 越界（合法范围 {lo}..{hi}）'))

    # -------------------------------------------------------- E6 TEMP 当状态用
    def check_temp_misuse(self) -> None:
        """TEMP 变量每个扫描周期重新初始化。

        判据（v2.0 修正）：**第一次出现就自引用赋值，且没有外部来源**才算 bug。

        合法用法（不报）：
          * `#w := WORD#16#0000;` 先清零，之后 `#w := #w OR mask` 同周期累积
          * `#bitNo := "DB_Status".TestBitNo;` 从 DB 读入 → 处理 → 写回 DB
          * `#acc := #acc + #x;` 但 #acc 在同一块内先被赋了初值

        真 bug（报）：
          * VAR_TEMP 里 `bitNo : Int := 0;` 然后 `#bitNo := #bitNo + 1;`
            —— 声明处的初值每个周期都会重置，计数器永远回到 0

        实测案例：FC_TestMirror 的 bitNo/wordNo 曾经如此，导致 18 个字的测试
        镜像一个字都发不出去，只反复发帧头。
        """
        for fname, f in self.files.items():
            code = f['code']

            for bm in re.finditer(
                r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+"?([^"\n:]+?)"?\s*(?::\s*\w+)?\s*$'
                r'(.*?)^\s*END_(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)',
                code, re.MULTILINE | re.DOTALL,
            ):
                kind, block, body = bm.group(1), bm.group(2).strip(), bm.group(3)
                base_line = code[:bm.start(3)].count('\n') + 1
                body_lines = body.split('\n')

                # 收集 VAR_TEMP 变量；声明成定时器/计数器/边沿检测/FB 实例的直接判 E6
                temp_vars: set[str] = set()
                for tm in re.finditer(r'^\s*VAR_TEMP\b(.*?)^\s*END_VAR',
                                      body, re.MULTILINE | re.DOTALL):
                    for fm in FIELD_DEF.finditer(tm.group(1)):
                        var = fm.group(1)
                        temp_vars.add(var)
                        raw_t = fm.group(2).strip()
                        tname = ARRAY_PREFIX.sub('', raw_t).strip()
                        quoted = len(tname) >= 2 and tname[0] == '"' and tname[-1] == '"'
                        base = tname[1:-1].strip() if quoted else tname
                        is_fb = quoted and self.block_kind.get(base, '').upper() == 'FUNCTION_BLOCK'
                        if STATE_TEMP_TYPE.match(base) or is_fb:
                            decl_line = base_line + body[:tm.start(1) + fm.start()].count('\n')
                            why = '项目内 FB 实例' if is_fb else '定时器/计数器/边沿检测实例'
                            self.errors.append(
                                ('E6', fname, decl_line,
                                 f'{block} 的 VAR_TEMP 里声明了 #{var} : {raw_t}（{why}）——'
                                 f'TEMP 不跨调用/扫描周期保持，每个周期都从零开始，状态永远丢。'
                                 f'应移到 VAR（Static）或多重背景，或改用全局 DB 里的实例'))

                if not temp_vars:
                    continue

                for var in sorted(temp_vars):
                    ref = re.compile(rf'#\b{re.escape(var)}\b')

                    # 该变量在块内第一次出现的行
                    first_idx = None
                    for i, line in enumerate(body_lines):
                        if ref.search(line):
                            first_idx = i
                            break
                    if first_idx is None:
                        continue

                    first_line = body_lines[first_idx]
                    self_assign = re.search(
                        rf'#\b{re.escape(var)}\b\s*:=\s*[^;\n]*#\b{re.escape(var)}\b', first_line)

                    if not self_assign:
                        continue      # 首次出现是普通赋值或读取，合法

                    self.errors.append(
                        ('E6', fname, base_line + first_idx,
                         f'{block} 中 TEMP 变量 #{var} 首次出现即自引用赋值'
                         f'（{first_line.strip()[:56]}）—— TEMP 每周期重置，'
                         f'该值永远回到初值。应改为 STAT 变量或存进 DB'))

    # -------------------------------------------------------- E8 跨块双线圈
    def check_cross_coil(self) -> None:
        """同一个 %Q 被 **两个以上块** 写入 —— 块内都合法，编译也过，现场互相顶掉。

        E4 只管块内顺序双写，W0 只管块内分支互斥。两个 FB 各写 Q0.4 时
        前面两者都沉默：这是最常见的隐形事故，也是最该由静态检查兜住的一类。

        **两种情形都查**（2026-12-13 复审计补第二种）：
          1. 同一地址被 ≥2 个块写（`%Q0.4` 与 `%Q0.4`）；
          2. 地址不同但位区间重叠（`%QW64` 覆盖 Q64.0–Q65.7，另一块写 `%Q64.0`）。
             只按地址字符串比对会漏掉第 2 种 —— 而现场「一组阀打包写字 + 单独
             强制某一位」正是这种写法，运行时同样互相顶掉。

        豁免两类（豁免的**必须列出来**，不能静默放行）：
          * 块名是 IO 映射层：以 `_IO` 结尾，或含 `_IO_`（FC_IO_Map / FC_IO_Write…）
            —— 这一层本来就该独占输出点；
          * 块体里显式写了 `//@allow-dual-coil` 注释。
        """
        owners: dict[str, list[tuple[str, int]]] = defaultdict(list)
        spans: dict[str, tuple[int, int] | None] = {}
        exempt: dict[str, str] = {}

        for _fname, f in self.files.items():
            code = f['code']
            raw_lines = f['raw'].split('\n')

            for bm in BODY_BLOCK.finditer(code):
                block = bm.group(2).strip()
                body = bm.group(3)
                # code 是剥注释后的文本，行结构保留，可与 raw 逐行对应
                start_line = code[:bm.start(3)].count('\n') + 1
                end_line = start_line + body.count('\n')

                up = block.upper()
                if up.endswith('_IO') or '_IO_' in up:
                    exempt[block] = 'IO 映射层（块名含 _IO）'
                    continue
                seg_raw = '\n'.join(raw_lines[start_line - 1:end_line])
                if ALLOW_DUAL_COIL in seg_raw:
                    exempt[block] = f'显式声明 {ALLOW_DUAL_COIL}'
                    continue

                for i, line in enumerate(body.split('\n')):
                    for q in Q_WRITE.findall(line):
                        key = q.upper()
                        owners[key].append((block, start_line + i))
                        if key not in spans:
                            spans[key] = q_bit_range(key)

        for q, hits in sorted(owners.items()):
            blocks = {b for b, _ in hits}
            if len(blocks) < 2:
                continue
            detail = '、'.join(f'{b} 第 {ln} 行' for b, ln in hits)
            self.errors.append(
                ('E8', '-', hits[0][1],
                 f'跨块双线圈 {q}：被 {len(blocks)} 个块同时写入（{detail}）——'
                 f'各自块内合法、编译也能过，但运行时后执行的会把先执行的顶掉。'
                 f'输出应集中到一个块，其余块改读中间标志；'
                 f'IO 映射层用 _IO 命名，或用 //@allow-dual-coil 显式豁免'))

        # ---- 位区间重叠：地址不同但覆盖到同一位（%QW64 vs %Q64.0 这类）
        # 只按地址字符串比对会漏掉这一类：字/双字写一次覆盖 16/32 位，
        # 另一块单独置其中一位，运行时后执行的照样把先执行的顶掉。
        addr_list = sorted(owners)
        for i, a in enumerate(addr_list):
            for b in addr_list[i + 1:]:
                ra, rb = spans.get(a), spans.get(b)
                if not ra or not rb:
                    continue
                if ra[1] < rb[0] or rb[1] < ra[0]:
                    continue                      # 位区间不相交
                blocks_a = {x[0] for x in owners[a]}
                blocks_b = {x[0] for x in owners[b]}
                if blocks_a == blocks_b:
                    # 两个地址都被同一批块写 —— 同地址那轮已经报过，别重复
                    continue
                hit_a = owners[a][0]
                hit_b = owners[b][0]
                lo, hi = max(ra[0], rb[0]), min(ra[1], rb[1])
                where = (f'Q{lo // 8}.{lo % 8}' if lo == hi
                         else f'Q{lo // 8}.{lo % 8}–Q{hi // 8}.{hi % 8}')
                wide_a = ra[1] - ra[0] + 1
                wide_b = rb[1] - rb[0] + 1
                self.errors.append(
                    ('E8', '-', min(hit_a[1], hit_b[1]),
                     f'跨块重叠写 {a}（{hit_a[0]} 第 {hit_a[1]} 行）与 '
                     f'{b}（{hit_b[0]} 第 {hit_b[1]} 行）覆盖到同一位 {where}——'
                     f'{a} 一次写 {wide_a} 位、{b} 写 {wide_b} 位，'
                     f'块内都合法、编译也能过，但运行时后执行的会把先执行的顶掉。'
                     f'输出集中到一处写；IO 映射层用 _IO 命名，'
                     f'或用 //@allow-dual-coil 显式豁免'))

        if exempt:
            detail = '、'.join(f'{k}（{v}）' for k, v in sorted(exempt.items()))
            self.infos.append(
                ('I6', '-', 0,
                 f'跨块双线圈检查已豁免 {len(exempt)} 个块：{detail}'))

    # -------------------------------------------------------- E9 CASE 状态机死端
    def check_state_machine_deadend(self) -> None:
        """CASE 状态机分支没有任何给状态变量的赋值，也不是 RETURN —— 可能出不去。

        只对“状态机 CASE”生效：至少一个分支给选择器变量赋了值（例如 #Step := 20）。
        普通的 CASE 选择/译码（分支里不改选择器）不报。
        """
        case_re = re.compile(r'\bCASE\s+([#"]?[A-Za-z_][\w."\[\]]*)\s+OF\b', re.IGNORECASE)
        label_re = re.compile(r'^\s*([0-9A-Za-z_#."]+(?:\s*,\s*[0-9A-Za-z_#."]+)*)\s*:(?![ \t]*=)')
        for fname, f in self.files.items():
            code = f['code']
            for bm in BODY_BLOCK.finditer(code):
                if bm.group(1).upper() != 'FUNCTION_BLOCK' and bm.group(1).upper() != 'FUNCTION':
                    continue
                block = bm.group(2).strip()
                body = bm.group(3)
                base_line = code[:bm.start(3)].count('\n') + 1
                lines = body.split('\n')
                for idx, line in enumerate(lines):
                    cm = case_re.search(line)
                    if not cm:
                        continue
                    sel = re.sub(r'\s+', '', cm.group(1))
                    # 找匹配 END_CASE
                    depth, end_idx = 0, None
                    for j in range(idx, len(lines)):
                        depth += len(re.findall(r'\bCASE\b', lines[j], re.I))
                        depth -= len(re.findall(r'\bEND_CASE\b', lines[j], re.I))
                        if j > idx and depth <= 0:
                            end_idx = j
                            break
                    if end_idx is None:
                        continue
                    # 深度 0 的分支
                    branches, cur, d = [], None, 0
                    for j in range(idx + 1, end_idx):
                        ln = lines[j]
                        inc = len(re.findall(r'\b(IF|FOR|WHILE|CASE|REPEAT|REGION)\b', ln, re.I))
                        dec = len(re.findall(r'\bEND_(?:IF|FOR|WHILE|CASE|REPEAT|REGION)\b', ln, re.I))
                        if d == 0:
                            lm = label_re.match(ln)
                            if lm:
                                cur = {'label': lm.group(1).strip(), 'line': base_line + j,
                                       'lines': []}
                                branches.append(cur)
                                rest = ln[lm.end():]
                                if rest.strip():
                                    cur['lines'].append(rest)
                                d += inc - dec
                                continue
                        if cur is not None:
                            cur['lines'].append(ln)
                        d += inc - dec
                    real = [b for b in branches if b['label'].upper() != 'ELSE']
                    if not real:
                        continue
                    sel_pat = re.compile(re.escape(sel) + r'\s*:=\s*[^;]+;', re.IGNORECASE)
                    any_assign = any(sel_pat.search('\n'.join(b['lines'])) for b in real)
                    if not any_assign:
                        continue          # 普通 CASE，不是状态机
                    for b in real:
                        txt = '\n'.join(b['lines'])
                        has_assign = bool(sel_pat.search(txt))
                        has_return = bool(re.search(r'\bRETURN\b', txt, re.I))
                        if not has_assign and not has_return:
                            self.errors.append(
                                ('E9', fname, b['line'],
                                 f'{block} 的 CASE 状态机（{sel}）分支 {b["label"]} 没有给状态变量赋新值，'
                                 f'也不是 RETURN —— 进入该状态后出不来。补状态转移或显式 RETURN，'
                                 f'或（外部会改状态时）加 //@allow-state-deadend 豁免'))

    # -------------------------------------------------------- E10 跨 OB 共写
    def check_cross_ob_shared_write(self) -> None:
        """ProgramCycle OB 与 CyclicInterrupt OB 共写同一个全局点 / 同一位区间。

        两个 OB 都写 "DB".X 或 %Q/%M 的同一位时，执行顺序交错，值会互相顶掉。
        只比较 ProgramCycle 与 CyclicInterrupt 两类 OB；其它 OB 类别不猜（列进汇总）。
        """
        writes: dict[str, list[tuple[str, str, int]]] = defaultdict(list)  # key -> (cls, block, line)
        ranges: dict[str, tuple] = {}
        ob_map: dict[str, str] = {}
        exempt: dict[str, str] = {}
        for _fname, f in self.files.items():
            code = f['code']
            raw_lines = f['raw'].split('\n')
            for bm in BODY_BLOCK.finditer(code):
                if bm.group(1).upper() != 'ORGANIZATION_BLOCK':
                    continue
                block = bm.group(2).strip()
                body = bm.group(3)
                start_line = code[:bm.start(3)].count('\n') + 1
                end_line = start_line + body.count('\n')
                seg_raw = '\n'.join(raw_lines[start_line - 1:end_line])
                cls = ob_class(block, seg_raw)
                ob_map.setdefault(cls, []).append(block)
                if cls == 'Other':
                    continue
                up = block.upper()
                if up.endswith('_IO') or '_IO_' in up:
                    exempt[block] = 'IO 映射层（块名含 _IO）'
                    continue
                if ALLOW_DUAL_COIL in seg_raw:
                    exempt[block] = f'显式声明 {ALLOW_DUAL_COIL}'
                    continue
                for i, line in enumerate(body.split('\n')):
                    ln = start_line + i
                    for db, field in DB_WRITE.findall(line):
                        field = re.sub(r'\s+', '', field)
                        key = f'DB:{db.lower()}.{field.lower()}'
                        writes[key].append((cls, block, ln))
                        ranges.setdefault(key, ('DB', db, field))
                    for addr in AREA_WRITE.findall(line):
                        r = area_bit_range(addr)
                        if not r:
                            continue
                        key = f'AREA:{r[0]}:{r[1]}:{r[2]}'
                        writes[key].append((cls, block, ln))
                        ranges.setdefault(key, ('AREA', r[0], r[1], r[2]))
        reported = set()
        keys = sorted(writes)
        for key in keys:
            hits = writes[key]
            pcyc = [h for h in hits if h[0] == 'ProgramCycle']
            cint = [h for h in hits if h[0] == 'CyclicInterrupt']
            if pcyc and cint:
                detail = '；'.join(f'{b}（{c} 第 {ln} 行）' for c, b, ln in hits)
                self.errors.append(
                    ('E10', '-', min(h[2] for h in hits),
                     f'跨 OB 共写 {key.split(":", 1)[1]}：ProgramCycle 与 CyclicInterrupt 都写它（{detail}）。'
                     f'两个 OB 会交错执行，后写的把先写的顶掉。改成由一个 OB 写（或加握手/互锁），'
                     f'或 //@allow-dual-coil 显式豁免'))
                reported.add(key)
        # 位区间重叠（%QW 与 %Q 位、%MW 与 %M 位）
        area_keys = [k for k in keys if k.startswith('AREA:') and k not in reported]
        for i, ka in enumerate(area_keys):
            for kb in area_keys[i + 1:]:
                ra, rb = ranges[ka], ranges[kb]
                if ra[1] != rb[1]:
                    continue
                if ra[3] < rb[2] or rb[3] < ra[2]:
                    continue
                classes_a = {h[0] for h in writes[ka]}
                classes_b = {h[0] for h in writes[kb]}
                if not (('ProgramCycle' in classes_a and 'CyclicInterrupt' in classes_b) or
                        ('CyclicInterrupt' in classes_a and 'ProgramCycle' in classes_b)):
                    continue
                ha, hb = writes[ka][0], writes[kb][0]
                self.errors.append(
                    ('E10', '-', min(ha[2], hb[2]),
                     f'跨 OB 重叠写：{ka.split(":", 1)[1]}（{ha[1]} 第 {ha[2]} 行）与 '
                     f'{kb.split(":", 1)[1]}（{hb[1]} 第 {hb[2]} 行）覆盖到同一位。'
                     f'ProgramCycle 与 CyclicInterrupt 交错写会互相顶掉，应集中到一个 OB 写'))
        # 汇总写进 I7（JSON 里也能读到）
        self.ob_classes = {k: sorted(set(v)) for k, v in sorted(ob_map.items())}
        if ob_map:
            detail = '；'.join(f'{k}: {", ".join(sorted(set(v)))}' for k, v in sorted(ob_map.items()))
            self.infos.append(('I7', '-', 0, f'OB 类别汇总：{detail}'))
        if exempt:
            self.infos.append(
                ('I6', '-', 0,
                 f'跨 OB 共写检查已豁免 {len(exempt)} 个块：' +
                 '、'.join(f'{k}（{v}）' for k, v in sorted(exempt.items()))))

    # -------------------------------------------------------- E11 块号重复
    def check_block_numbers(self) -> None:
        """源码里显式标注的块号重复（//@block-number N）。

        SCL 文本本身通常不带块号（TIA 编译时分配）；加显式标注后可离线查重复。
        """
        num_re = re.compile(
            r'//@block-number\s+(\d+)\s*\n(?:\s*//[^\n]*\n)*\s*'
            r'(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK|TYPE)\s+'
            r'(?:"([^"\n]+)"|([A-Za-z_]\w*))')
        seen: dict[int, tuple[str, str, int]] = {}
        self.block_numbers = {}
        for fname, f in self.files.items():
            raw = f['raw']
            for m in num_re.finditer(raw):
                num = int(m.group(1))
                name = (m.group(2) or m.group(3)).strip()
                ln = raw[:m.start()].count('\n') + 1
                self.block_numbers[name] = num
                if num in seen and seen[num][0].lower() != name.lower():
                    pname, pf, pln = seen[num]
                    self.errors.append(
                        ('E11', fname, ln,
                         f'块号 {num} 重复：{name} 与 {pname}（{pf}:{pln}）用了同一个块号，'
                         f'导入 TIA 会冲突。改其中一块的编号或删除 //@block-number 标注'))
                else:
                    seen[num] = (name, fname, ln)

    # -------------------------------------------------------- E7 重复定义
    def check_duplicate_defs(self) -> None:
        # 块级重复：同一块名在多个文件里定义，TIA 导入会冲突
        block_home: dict[str, str] = {}
        for fname, f in self.files.items():
            for kind, name in iter_block_defs(f['code']):
                name = name.strip()
                if name in block_home and block_home[name] != fname:
                    self.errors.append(
                        ('E7', fname, 0,
                         f'块 {name} 重复定义（另一处在 {block_home[name]}），导入 TIA 会冲突'))
                else:
                    block_home[name] = fname

        # 变量级重复：同一块内两个 VAR 区声明了同名变量
        # SCL 大小写不敏感，`Kp` 与 `kp` 是同一个名字，必须按小写比对
        for fname, f in self.files.items():
            code = f['code']
            for m in re.finditer(
                r'^\s*FUNCTION_BLOCK\s+"?([^"\n]+?)"?\s*$(.*?)^\s*END_FUNCTION_BLOCK',
                code, re.MULTILINE | re.DOTALL,
            ):
                block, body = m.group(1).strip(), m.group(2)
                body_start = m.start(2)          # body 在全文中的字符位置

                seen: dict[str, tuple[int, str]] = {}     # 小写名 -> (行号, 原始名)
                for vm in re.finditer(r'^\s*VAR(?:_[A-Z_]+)?\b(.*?)^\s*END_VAR',
                                      body, re.MULTILINE | re.DOTALL):
                    for fm in FIELD_DEF.finditer(vm.group(1)):
                        name = fm.group(1)
                        # 字符位置 -> 行号，避免多层偏移累加出错
                        char_pos = body_start + vm.start(1) + fm.start()
                        line = code[:char_pos].count('\n') + 1

                        key = name.lower()
                        if key in seen:
                            prev_line, prev_name = seen[key]
                            if prev_name != name:
                                msg = (f'块 {block} 中变量 {name} 与 {prev_name} '
                                       f'仅大小写不同（第 {prev_line} 行）——'
                                       f'SCL 大小写不敏感，视为重复定义')
                            else:
                                msg = (f'块 {block} 中变量 {name} 重复定义'
                                       f'（首次在第 {prev_line} 行）')
                            self.errors.append(('E7', fname, line, msg))
                        else:
                            seen[key] = (line, name)

    # -------------------------------------------------------- 辅助：常量与逻辑区
    def _constant_vars(self, code: str) -> set[str]:
        """收集 VAR CONSTANT 里声明的常量名——它们是具名常量，不是魔法数字，
        做分母时也不需要零值保护。"""
        consts: set[str] = set()
        # 注意是 "VAR CONSTANT"（空格），不是 VAR_CONSTANT。
        # 早先写成下划线，于是这条保护从来没生效过 —— 常量做分母一直被误报。
        for m in re.finditer(r'^\s*VAR[ _]CONSTANT\b(.*?)^\s*END_VAR',
                             code, re.MULTILINE | re.DOTALL):
            for fm in FIELD_DEF.finditer(m.group(1)):
                consts.add(fm.group(1))
        return consts

    @staticmethod
    def _is_logic_line(code: str) -> list[bool]:
        """标记每行是否属于逻辑代码。

        DATA_BLOCK / TYPE 里的字段默认值（`T1 : Real := -10.0`）是参数表，
        VAR CONSTANT 里的常量定义（`RAW_SPAN : Real := 27648.0`）是具名常量，
        两者都不是魔法数字；把整块排除掉，否则警告里全是参数默认值。
        """
        lines = code.split('\n')
        mask = [True] * len(lines)
        for m in re.finditer(r'^\s*(?:(DATA_BLOCK|TYPE)\s+.*?^\s*END_(?:DATA_BLOCK|TYPE)'
                             r'|VAR[ _]CONSTANT\b.*?^\s*END_VAR)',
                             code, re.MULTILINE | re.DOTALL):
            start = code[:m.start()].count('\n')
            end = code[:m.end()].count('\n')
            for i in range(start, min(end + 1, len(lines))):
                mask[i] = False
        return mask

    # -------------------------------------------------------- W1 除法
    def check_division(self) -> None:
        """只报"分母看不到保护"的除法。

        以下情形不报：
          * 分母是数字常量（22118、3600.0）
          * 分母是 VAR CONSTANT 具名常量（本身就是固定值，不可能为 0）
          * 同一行或前 3 行内有该分母的零值判断 / IF 判断
        """
        for fname, f in self.files.items():
            lines = f['code'].split('\n')
            consts = self._constant_vars(f['code'])

            for lineno, line in enumerate(lines, 1):
                if '/' not in line or ':=' not in line:
                    continue
                for m in re.finditer(r'/\s*([A-Za-z_#][\w\.\[\]"]*)', line):
                    denom = m.group(1)
                    key = denom.lstrip('#').split('.')[-1]

                    if re.fullmatch(r'-?\d+\.?\d*', denom):
                        continue                      # 数字常量
                    if key in consts:
                        continue                      # VAR CONSTANT 具名常量

                    ctx = '\n'.join(lines[max(0, lineno - 4):lineno])
                    guarded = (
                        re.search(rf'\b{re.escape(key)}\b\s*(>|>=|<|<=|<>|!=)\s*-?\d*\.?\d+', ctx)
                        or re.search(rf'\b{re.escape(key)}\b\s*(=|==)\s*0', ctx)
                        or re.search(r'IF\s+[^;]*\b' + re.escape(key) + r'\b', ctx, re.IGNORECASE)
                    )
                    if not guarded:
                        self.warnings.append(
                            ('W1', fname, lineno, f'除法分母 {denom} 未见零值保护'))

    # -------------------------------------------------------- W2 未使用字段
    def check_unused_fields(self) -> None:
        all_code = '\n'.join(f['code'] for f in self.files.values())
        for db, fields in self.db_fields.items():
            if self.block_kind.get(db) == 'INSTANCE_DB':
                continue          # 实例 DB 字段在 FB 内用 #Field 访问，检测不到是正常的
            for fld in sorted(fields):
                # 两级/多级访问（"DB".M01.Run）也算引用：UDT 展开字段只以
                # 嵌套路径出现，只匹配 "DB".fld 会把它们全误报成未使用。
                pat = (rf'"\s*{re.escape(db)}\s*"\s*\.\s*'
                       rf'(?:[A-Za-z_]\w*\.)*{re.escape(fld)}\b')
                if not re.search(pat, all_code):
                    self.warnings.append(('W2', '-', 0, f'{db}.{fld} 定义但从未被引用'))

    # -------------------------------------------------------- W4 魔法数字
    def check_magic_numbers(self) -> None:
        """按数值聚合，只报出现 >=2 次的。

        两个关键排除（实测教训，否则警告里 80% 是噪音）：
          * DATA_BLOCK / TYPE 里的字段默认值是参数表，不是魔法数字
          * VAR CONSTANT 里的具名常量本身就是"已抽好的常量"
        """
        occurrences: dict[str, list[tuple[str, int]]] = defaultdict(list)

        for fname, f in self.files.items():
            code = f['code']
            is_logic = self._is_logic_line(code)
            consts = self._constant_vars(code)

            for idx, line in enumerate(code.split('\n')):
                if idx < len(is_logic) and not is_logic[idx]:
                    continue                                  # DB/TYPE 区
                if line.strip().startswith(('{', '}')):
                    continue                                  # 块属性行
                if re.match(r'^\s*(VERSION|TITLE|AUTHOR|FAMILY|NAME|COMMENT)\s*[:=]',
                            line, re.IGNORECASE):
                    continue                                  # 块头属性行（VERSION : 0.1 不是常量）

                clean = re.sub(
                    r'(16#[0-9A-Fa-f_]+|(?:T|S5T|LT|TIME|WORD|DWORD|BYTE)#[0-9A-Za-z_.]+)', ' ', line)
                clean = re.sub(r'\[\s*-?\d+\s*\]', ' ', clean)     # 数组下标

                # 跳过 VAR CONSTANT 声明行本身
                if re.search(r'^\s*[A-Za-z_]\w*\s*:\s*\w+\s*:=', clean) and any(
                        re.search(rf'\b{re.escape(c)}\b', clean) for c in consts):
                    continue

                for m in NUM_LITERAL.finditer(clean):
                    num = norm_number(m.group(1))
                    if num in MAGIC_OK:
                        continue
                    occurrences[num].append((fname, idx + 1))

        # 分级输出：出现 >=3 次的逐个列，只出现 2 次的汇总成一条
        frequent = [(n, l) for n, l in occurrences.items() if len(l) >= 3]
        rare = [(n, l) for n, l in occurrences.items() if len(l) == 2]

        for num, locs in sorted(frequent, key=lambda kv: -len(kv[1])):
            where = ', '.join(f'{fn}:{ln}' for fn, ln in locs[:5])
            more = f' 等 {len(locs)} 处' if len(locs) > 5 else ''
            self.warnings.append(
                ('W4', locs[0][0], locs[0][1],
                 f'魔法数字 {num} 出现 {len(locs)} 次 -> {where}{more}；建议抽成 VAR CONSTANT'))

        if rare:
            names = ', '.join(sorted(n for n, _ in rare))
            self.warnings.append(
                ('W4', '-', 0,
                 f'另有 {len(rare)} 个数值各出现 2 次（{names}），可一并抽成常量'))

    # -------------------------------------------------------- W5 命名
    def check_naming(self) -> None:
        def valid_block_name(name: str) -> bool:
            """块名去掉类型前缀后，每段应是 PascalCase 或全大写缩写。

            `FC_IO_Read` -> IO / Read，都是合法段，不算违规。
            """
            bare = re.sub(r'^(UDT_|FC_|FB_|DB_|OB_)', '', name.strip())
            if not bare:
                return False
            for seg in bare.split('_'):
                if not seg:
                    return False
                if not (RE_PASCAL.match(seg) or RE_SCREAMING.match(seg)):
                    return False
            return True

        for fname, f in self.files.items():
            code = f['code']

            for kind, name in iter_block_defs(code):
                if re.search(r'[\u4e00-\u9fff]', name):      # 中文名不判
                    continue
                if not valid_block_name(name):
                    self.warnings.append(
                        ('W5', fname, 0, f'块名 {name} 不符合 PascalCase（段间用下划线分隔）'))

            # 变量名：camelCase 或 PascalCase 之一，全大写常量放行
            for vm in re.finditer(r'^\s*VAR(?:_[A-Z_]+)?\b(.*?)^\s*END_VAR',
                                  code, re.MULTILINE | re.DOTALL):
                for fm in FIELD_DEF.finditer(vm.group(1)):
                    name = fm.group(1)
                    if re.search(r'[\u4e00-\u9fff]', name):
                        continue
                    if RE_CAMEL.match(name) or RE_PASCAL.match(name) or RE_SCREAMING.match(name):
                        continue
                    self.warnings.append(('W5', fname, 0, f'变量名 {name} 不符合 camelCase/PascalCase'))

    # -------------------------------------------------------- W6 块头注释
    def check_block_header(self) -> None:
        for fname, f in self.files.items():
            raw = f['raw']
            for m in re.finditer(
                r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+'
                r'(?:"([^"\n]+)"|([A-Za-z_]\w*))(?:\s*:\s*[A-Za-z_]\w*)?\s*$',
                raw, re.MULTILINE,
            ):
                kind, name = m.group(1), (m.group(2) or m.group(3)).strip()
                head = raw[m.end():m.end() + 1600].lower()
                # 块属性行不是注释。TIA 导出的块都带 VERSION : x.y，
                # 不摘掉的话每个块都被"version"短路，W6 名存实亡。
                head = re.sub(r'^\s*\{[^}]*\}\s*$', '', head, flags=re.MULTILINE)
                head = re.sub(
                    r'^\s*(version|title|author|family|name|comment)\s*[:=].*$',
                    '', head, flags=re.MULTILINE)
                # 头注释有两种放法，都认：
                #   1) 块定义之前（文件级头注释 / 块间说明）—— 任意 // 注释行即可
                #   2) 块定义之后、VAR 之前（模板常用）—— 任意 // 注释行即可
                # 关键字只用于更靠后的区域兜底；VAR 体内的行内注释不算头注释。
                anchor = raw.rfind('END_', 0, m.start())
                pre = raw[(anchor + 4) if anchor != -1 else 0:m.start()]
                pre_ok = any(ln.strip().startswith('//') for ln in pre.splitlines())
                after_prop = re.sub(
                    r'^\s*\{[^}]*\}\s*$', '', raw[m.end():m.end() + 1600],
                    flags=re.MULTILINE)
                after_prop = re.sub(
                    r'^\s*(version|title|author|family|name|comment)\s*[:=].*$',
                    '', after_prop, flags=re.MULTILINE)
                mvar = re.search(r'^\s*(VAR|BEGIN|STRUCT)\b', after_prop,
                                 re.MULTILINE | re.IGNORECASE)
                lead = after_prop[:mvar.start()] if mvar else after_prop[:400]
                head_ok = any(ln.strip().startswith('//') for ln in lead.splitlines())
                if not (pre_ok or head_ok or any(k in head for k in HEADER_KEYS)):
                    self.warnings.append(
                        ('W6', fname, 0, f'{kind} {name} 缺头注释（Title/版本/变更记录）'))

    # -------------------------------------------------------- W7 REGION
    def check_region_usage(self) -> None:
        for fname, f in self.files.items():
            code = f['code']
            for m in re.finditer(
                r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+'
                r'(?:"([^"\n]+)"|([A-Za-z_]\w*))(?:\s*:\s*[A-Za-z_]\w*)?\s*$'
                r'(.*?)^\s*END_(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)',
                code, re.MULTILINE | re.DOTALL,
            ):
                kind, name, body = m.group(1), (m.group(2) or m.group(3)).strip(), m.group(4)
                n_lines = body.count('\n')
                n_region = len(re.findall(r'\bREGION\b', body))
                if n_lines > 40 and n_region == 0:
                    self.warnings.append(
                        ('W7', fname, 0,
                         f'{kind} {name} 有 {n_lines} 行但未用 REGION 分区，可读性差'))

    # -------------------------------------------------------- W8 硬编码下标
    def check_hardcoded_index(self) -> None:
        """按数组聚合：同一数组硬编码下标 >=5 次才提示改用 FOR 循环。

        逐个下标报（values[0]..values[17] 报 17 条）只会淹没真正的问题。
        """
        for fname, f in self.files.items():
            code = f['code']
            arrays = set(re.findall(r'^\s*([A-Za-z_]\w*)\s*:\s*Array\s*\[', code, re.MULTILINE))
            hits: dict[str, list[int]] = defaultdict(list)

            for lineno, line in enumerate(code.split('\n'), 1):
                for m in re.finditer(r'\b([A-Za-z_]\w*)\s*\[\s*\d+\s*\]', line):
                    if m.group(1) in arrays:
                        hits[m.group(1)].append(lineno)

            for arr, lns in hits.items():
                if len(lns) >= 5:
                    self.warnings.append(
                        ('W8', fname, lns[0],
                         f'{arr} 有 {len(lns)} 处硬编码下标（行 {lns[0]}..{lns[-1]}）；'
                         f'建议改 FOR 循环或具名常量'))

    # -------------------------------------------------------- I2 REAL 相等
    def check_real_equality(self) -> None:
        """只在参与比较的变量确实是 Real/LReal 时才提示。

        不判类型地报，会把 `#bitNo = 0`、`#stLead = 1` 这类整数比较全算进来。
        """
        for fname, f in self.files.items():
            code = f['code']
            real_vars = {
                m.group(1)
                for m in re.finditer(r'^\s*([A-Za-z_]\w*)\s*:\s*(?:Real|LReal)\b',
                                     code, re.MULTILINE | re.IGNORECASE)
            }
            if not real_vars:
                continue

            for lineno, line in enumerate(code.split('\n'), 1):
                m = re.search(r'IF\b[^;\n]*?\b([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\b',
                              line, re.IGNORECASE)
                if not m:
                    continue
                a, b = m.group(1), m.group(2)
                if a in real_vars or b in real_vars:
                    self.infos.append(
                        ('I2', fname, lineno,
                         f'用 = 比较 REAL 变量 {a} 与 {b}；浮点相等不可靠，'
                         f'建议改 ABS({a}-{b}) < eps'))

    # -------------------------------------------------------- 汇总
    # -------------------------------------------------------- I5 变更未记账
    def check_revision_lag(self) -> None:
        """块头写了 Revision，但最后一条日期早于文件修改时间 → 改了没记账。

        W6 只查「有没有头」，查不出「头里的账记没记」。而现场最难受的情况是：
        头注释写得漂漂亮亮，版本号三个月没动，实际代码昨天改过。
        """
        for fname, f in self.files.items():
            raw = f['raw']
            path = f.get('path')
            if path is None:
                continue
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime).date()
            except OSError:
                continue
            for m in re.finditer(
                r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)\s+'
                r'(?:"([^"\n]+)"|([A-Za-z_]\w*))(?:\s*:\s*[A-Za-z_]\w*)?\s*$',
                raw, re.MULTILINE,
            ):
                name = (m.group(2) or m.group(3)).strip()
                # 块头 = 块定义之前连续的 // 注释行（与 W6 的判据一致）
                before = raw[:m.start()].splitlines()
                head_lines = []
                for ln in reversed(before):
                    if ln.strip().startswith('//'):
                        head_lines.append(ln)
                    elif ln.strip() == '':
                        continue
                    else:
                        break
                if not head_lines:
                    continue
                header = '\n'.join(reversed(head_lines))
                if not re.search(r'(?i)\b(revision|rev\.?|变更|修订)\b', header):
                    continue
                dates = []
                for y, mo, d in RE_HEADER_DATE.findall(header):
                    try:
                        dates.append(date(int(y), int(mo), int(d)))
                    except ValueError:
                        continue
                if not dates:
                    self.infos.append(
                        ('I5', fname, raw[:m.start()].count('\n') + 1, 
                         f'{name} 的头注释有 Revision 段但没有日期 —— '
                         f'无法核对变更记没记账；补一行「版本 | 日期 | 作者 | 摘要」'))
                    continue
                last = max(dates)
                if last < mtime:
                    self.infos.append(
                        ('I5', fname, raw[:m.start()].count('\n') + 1,
                         f'{name} 的变更记录最后日期是 {last}，而源文件修改日期是 {mtime} —— '
                         f'改了没记账（或记账没写日期）。'
                         f'补一行「版本 | {mtime} | 作者 | 变更摘要」，或把修订记录补齐'))

    # -------------------------------------------------------- I5 结束

    def run_all(self) -> None:
        self.load()
        self.build_symbols()
        self.check_structure()
        self.check_references()
        self.check_calls()
        self.check_double_coil()
        self.check_cross_coil()
        self.check_state_machine_deadend()
        self.check_cross_ob_shared_write()
        self.check_block_numbers()
        self.check_array_bounds()
        self.check_temp_misuse()
        self.check_duplicate_defs()
        self.check_division()
        self.check_unused_fields()
        self.check_magic_numbers()
        self.check_naming()
        self.check_block_header()
        self.check_revision_lag()
        self.check_region_usage()
        self.check_hardcoded_index()
        self.check_real_equality()

    # -------------------------------------------------------- 输出
    def report_text(self, quiet: bool = False) -> int:
        errs = sorted(self.errors, key=lambda x: (x[0], x[1], x[2]))
        warns = sorted(self.warnings, key=lambda x: (x[0], x[1], x[2]))
        infos = sorted(self.infos, key=lambda x: (x[0], x[1], x[2]))

        print('=' * 78)
        print(f'SCL 静态检查报告   {self.root}')
        print(f'文件 {len(self.files)} 个 | 块 {len(self.blocks)} 个 | DB {len(self.db_fields)} 个 | UDT {len(self.udt_fields)} 个')
        if self.skipped:
            print(f'⚠ 已跳过 {len(self.skipped)} 个源文件（排除规则）：'
                  + '、'.join(self.skipped[:20])
                  + (' …' if len(self.skipped) > 20 else ''))
        print('=' * 78)

        def dump(title: str, items, empty_hint: str):
            print(f'\n【{title}】{len(items)} 项  {empty_hint}\n')
            if not items:
                print('  无')
                return
            for lvl, fn, ln, msg in items:
                loc = f'{fn}:{ln}' if ln else (fn if fn != '-' else '-')
                print(f'  [{lvl}] {loc:<26} {msg}')

        dump('错误', errs, '—— 必须修，否则导入或运行会出问题')
        if not quiet:
            dump('警告', warns, '—— 需要人工确认')
            dump('提示', infos, '—— 供参考')

        print('\n' + '=' * 78)
        verdict = '通过' if not errs else '不通过'
        print(f'结论：{verdict}    {len(errs)} 个错误 / {len(warns)} 个警告 / {len(infos)} 条提示')
        print('=' * 78)
        return 1 if errs else 0

    def report_json(self) -> int:
        def pack(items):
            return [{'level': l, 'file': f, 'line': n, 'message': m} for l, f, n, m in
                    sorted(items, key=lambda x: (x[0], x[1], x[2]))]

        payload = {
            'root': str(self.root),
            'stats': {
                'files': len(self.files),
                'blocks': len(self.blocks),
                'dbs': len(self.db_fields),
                'udts': len(self.udt_fields),
                'skipped': len(self.skipped),
            },
            'errors': pack(self.errors),
            'warnings': pack(self.warnings),
            'infos': pack(self.infos),
            'skipped': self.skipped,
            'ob_classes': self.ob_classes,
            'block_numbers': self.block_numbers,
            'passed': not self.errors,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1 if self.errors else 0


# ============================================================ 入口

def main() -> int:
    ap = argparse.ArgumentParser(
        description='SCL 静态检查器 v2.0 —— 导入 TIA Portal 前离线发现结构性缺陷')
    ap.add_argument('path', nargs='?', default='.', help='SCL 源文件所在目录，或单个文件')
    ap.add_argument('--json', action='store_true', help='输出 JSON（便于 CI 消费）')
    ap.add_argument('--quiet', action='store_true', help='只显示错误，不显示警告')
    ap.add_argument('--lad', action='append', default=[],
                    metavar='BLOCK', help='指定 LAD 块名（可重复），源文件无文本形式')
    ap.add_argument('--no-exclude', action='store_true',
                    help='不做目录/文件排除，扫所有 .scl（工程就在 _bak/_gen 这类目录下时用）')
    ap.add_argument('--xml', default=None,
                    help='可选：额外对 SimaticML XML 文件/目录做结构预检（well-formed + 可选 XSD）')
    ap.add_argument('--xsd-dir', default=None,
                    help='配合 --xml：指定 TIA 安装的 Schemas XSD 目录；省略时自动找最新 Portal 版本')
    args = ap.parse_args()

    root = Path(args.path).expanduser().resolve()
    if not root.exists():
        print(f'路径不存在：{root}', file=sys.stderr)
        return 2

    c = Checker(root, lad_blocks=set(args.lad), use_exclude=not args.no_exclude)
    c.run_all()

    if c.errors and c.errors[0][0] == 'E0':
        # 早退也要交代跳过了什么：E0 最常见的成因就是源文件全被目录规则挡在门外，
        # 只说「没有找到」会让用户去查文件在不在，方向就错了。
        for info in c.infos:
            if info[0] == 'I4':
                print(info[3], file=sys.stderr)
        print(c.errors[0][3], file=sys.stderr)
        if c.skipped and not args.no_exclude:
            print('↑ 大概率是被上面的排除规则挡住了；确认要找的就是它们，'
                  '加 --no-exclude 重跑。', file=sys.stderr)
        return 2

    rc = c.report_json() if args.json else c.report_text(quiet=args.quiet)

    if args.xml:
        import shutil
        import subprocess
        xml_path = Path(args.xml).expanduser().resolve()
        ps = shutil.which('powershell') or shutil.which('pwsh')
        helper = Path(__file__).with_name('preflight_xml.ps1')
        if not xml_path.exists():
            print(f'\n[XML 预检] 路径不存在：{xml_path}', file=sys.stderr)
            return 2 if rc == 0 else rc
        if not ps or not helper.exists():
            print('\n[XML 预检] 找不到 PowerShell 或 preflight_xml.ps1，跳过 XSD 校验。',
                  file=sys.stderr)
            return rc or 2
        cmd = [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(helper),
               '-XmlPath', str(xml_path)]
        if args.xsd_dir:
            cmd += ['-XsdDir', str(Path(args.xsd_dir).expanduser().resolve())]
        print('\n' + '=' * 78)
        print('SimaticML XML 预检')
        print('=' * 78)
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                              errors='replace')
        print(proc.stdout.rstrip())
        if proc.stderr.strip():
            print(proc.stderr.rstrip(), file=sys.stderr)
        if proc.returncode != 0:
            rc = rc or 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
