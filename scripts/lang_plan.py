#!/usr/bin/env python3
"""lang_plan.py —— 给每个程序块判断该用 LAD 还是 SCL，并说清代价。

它回答的不是"能不能"，而是"该不该"：
  * 能不能  —— TIA 允许每个块独立选语言，块内不能混（见 references/language-plan.md）
  * 该不该  —— 本脚本。按块的实际内容打分，给出语言建议和"用 LAD 会失去什么"

核心判据只有一条：**这块要不要被自动测试？**
用 LAD 的块，scl2py.py 一律跳过，测试覆盖率归零。所以凡是需要验证的逻辑，
语言选择就不是审美问题，是能不能交付的问题。

用法
----
    python lang_plan.py <工程目录>
    python lang_plan.py <工程目录> --json > plan.json
    python lang_plan.py <工程目录> --blocks-from blocks.txt   # 对照 Openness 读出的真实语言

    blocks.txt 来自：powershell -File lad_import.ps1 -List -Project <ap19>
    格式：块名|类型|语言|块号
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from dataclasses import dataclass, field

# 同目录模块：目录/文件排除规则与 check_scl / scl2py 共用一份。
# 以前三个脚本各写一套（这里多排了 tools/scripts、那边 startswith('_') 一刀切），
# 同一个工程被不同工具扫出不同块数。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _pathrules  # noqa: E402

EXCLUDE_DIRS = _pathrules.EXCLUDE_DIRS   # 仅供报告文案引用，勿在本地加规则


def _excluded(dirname: str) -> bool:
    """目录名是否属于产物/备份/导出。规则在 _pathrules.py。

    踩过的坑：备份目录叫 `_bak_v0.1_20261211`，精确匹配 `_bak` 排不掉，
    结果同一个块被扫两遍，规划表里每块都出现两次、行数还不一样。
    """
    return _pathrules.dir_name_reason(dirname) is not None


SKIP_FILE_PATTERNS = _pathrules.EXCLUDE_NAME_PARTS + (_pathrules.XREF_PREFIX,)

BLOCK_DEF = re.compile(
    r'^\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK|TYPE)\s+'
    r'(?:"([^"\n]+)"|([A-Za-z_\u4e00-\u9fff]\w*))',
    re.IGNORECASE)


def iter_scl_files(root: str, skipped_dirs: list[str] | None = None):
    """遍历 .scl。被排除的目录/文件记进 skipped_dirs——排除必须说得出理由。"""
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in dirnames:
            why = _pathrules.dir_name_reason(d)
            if why:
                if skipped_dirs is not None:
                    rel = os.path.relpath(os.path.join(dirpath, d), root)
                    skipped_dirs.append(f'{rel}/（{why}）')
            else:
                keep.append(d)
        dirnames[:] = keep
        for fn in filenames:
            low = fn.lower()
            if not low.endswith('.scl'):
                continue
            if any(p in low for p in SKIP_FILE_PATTERNS):
                if skipped_dirs is not None:
                    rel = os.path.relpath(os.path.join(dirpath, fn), root)
                    skipped_dirs.append(f'{rel}（文件名命中备份/交叉引用规则）')
                continue
            yield os.path.join(dirpath, fn)


# ------------------------------------------------------------------ 特征识别
@dataclass
class Feature:
    name: str
    hits: int
    why: str          # 为什么这个特征偏向某语言
    weight: int       # 正=偏 SCL，负=偏 LAD（其实没有负，只有 0）
    sample: str = ''


def scan_features(code: str) -> list[Feature]:
    """在块体里找"LAD 表达起来很痛苦"的构造。

    LAD 是图形电路：一个网络一行，从左到右串并联。
    凡是需要"重复"（循环）、"多路分支"（CASE）、"算术推导"（浮点运算）、
    "按索引访问"（数组）的东西，在 LAD 里要么用间接寻址勉强凑，要么根本画不出来。
    """
    body = strip_comments(code)
    found: list[Feature] = []

    def add(name: str, hits: int, why: str, weight: int) -> None:
        if hits:
            found.append(Feature(name, hits, why, weight))

    hits = len(re.findall(r'\b(FOR|WHILE|REPEAT)\b', body, re.IGNORECASE))
    add('循环（FOR/WHILE/REPEAT）', hits,
        'LAD 没有循环结构，只能用间接寻址+跳转硬凑，可读性极差', 3)

    hits = len(re.findall(r'\bCASE\b', body, re.IGNORECASE))
    add('CASE 多路分支', hits,
        'LAD 里 CASE 要拆成一堆比较串联，分支一多就成蜘蛛网', 3)

    # 浮点算术：块里声明了 Real 且确实在做乘除，不是看单行有没有 Real 字样
    # （踩过的坑：气候补偿曲线全是 Real 运算，但每行都不出现 "Real" 这个词）
    has_real = re.search(r'^\s*\w+\s*:\s*(Real|LReal)\b', code, re.MULTILINE | re.IGNORECASE)
    arith = re.findall(r'[A-Za-z_#\d\)\]]\s*[\*/]\s*[A-Za-z_#\d\(]', body)
    if has_real and arith:
        add('浮点算术运算', len(arith),
            'LAD 的数学框一次只能算一步，公式一长就要串十几个框', 2)

    hits = len(re.findall(r'/\s*[A-Za-z_#\d\(]', body))
    add('除法', hits, 'LAD 除法没有零值保护，SCL 里至少能写 IF 判断分母', 1)

    hits = len(re.findall(r'\bARRAY\b', body, re.IGNORECASE))
    add('数组批量操作', hits,
        'LAD 处理数组要逐个下标写网络，改一处要改一片', 2)

    # 字逻辑只认移位和显式 _W 函数。裸 AND/OR/XOR 不能算——
    # 布尔运算 `A OR B` 后面跟个括号就会误匹配成函数调用
    hits = len(re.findall(r'\b(SHL|SHR|ROL|ROR|AND_W|OR_W|XOR_W)\s*\(', body, re.IGNORECASE))
    add('字逻辑/移位', hits, 'LAD 的字逻辑要占网络位置，SCL 一行搞定', 1)

    hits = len(re.findall(r'\b(RD_SYS_T|RD_LOC_T|WR_SYS_T|RDREC|WRREC)\b',
                          body, re.IGNORECASE))
    add('系统功能块', hits,
        '系统 FB 在 LAD 里输出参数连线繁琐，且本技能无法转译测试', 1)

    hits = len(re.findall(r'\b(CONCAT|LEFT|RIGHT|MID|LEN|FIND|REPLACE)\s*\(',
                          body, re.IGNORECASE))
    add('字符串处理', hits, 'LAD 的字符串指令支持有限', 2)

    return found


def strip_comments(code: str) -> str:
    code = re.sub(r'\(\*.*?\*\)', ' ', code, flags=re.DOTALL)
    out = []
    for line in code.split('\n'):
        idx = line.find('//')
        out.append(line[:idx] if idx >= 0 else line)
    return '\n'.join(out)


# ------------------------------------------------------------------ 块切分
@dataclass
class BlockInfo:
    name: str
    kind: str
    lines: int
    features: list[Feature]
    score: int = 0
    suggest: str = ''
    reason: str = ''
    actual_lang: str = ''
    has_timer: bool = False     # 含定时器/计数器实例（时序逻辑，LAD 测不了）

    @property
    def is_mapping(self) -> bool:
        """映射层：物理点 ↔ 内部变量的搬运与换算。"""
        n = self.name.lower()
        return any(k in n for k in ('io_map', 'iomap', 'io_read', 'io_write',
                                    'raw', 'hmi_map', 'hmimap', 'scale', 'conv',
                                    'eng2raw'))

    @property
    def is_aggregation(self) -> bool:
        """汇总/镜像层：报警字拼装、状态镜像、诊断。

        这类块天生是"一行一个赋值"的流水账，LAD 画出来是一串 MOVE 框，
        而且报警位定义必须能逐行核对——画成图就没人对得出来了。
        """
        n = self.name.lower()
        return any(k in n for k in ('alarm', 'mirror', 'param', 'diag', 'sum'))


def split_blocks(code: str) -> list[BlockInfo]:
    """按块定义切分，统计每个块的行数。"""
    lines = code.split('\n')
    marks = []          # (行号, 块名, 类型)
    for i, line in enumerate(lines):
        m = BLOCK_DEF.match(line)
        if m:
            kind = m.group(1).upper()
            name = m.group(2) or m.group(3)
            marks.append((i, name, kind))

    blocks = []
    for idx, (start, name, kind) in enumerate(marks):
        end = marks[idx + 1][0] if idx + 1 < len(marks) else len(lines)
        seg = '\n'.join(lines[start:end])
        if kind in ('DATA_BLOCK', 'TYPE'):
            continue
        body = strip_comments(seg)
        real_lines = len([l for l in body.split('\n') if l.strip()])
        has_timer = bool(re.search(
            r':\s*(TON|TOF|TP|TONR|TON_TIME|TOF_TIME|TP_TIME|TONR_TIME|IEC_TIMER'
            r'|CTU|CTD|CTUD|IEC_COUNTER)\b', body, re.IGNORECASE))
        blocks.append(BlockInfo(name=name, kind=kind, lines=real_lines,
                                features=scan_features(seg),
                                has_timer=has_timer))
    return blocks


# ------------------------------------------------------------------ 判定
def judge(b: BlockInfo) -> None:
    score = sum(f.weight * min(f.hits, 3) for f in b.features)

    # 0 OB：只做调度，没有逻辑，语言选择不影响可测性
    # （踩过的坑：OB1 只有 8 行调用，被"行数少→推荐 LAD"规则误判成 LAD）
    if b.kind == 'ORGANIZATION_BLOCK':
        b.score = 0
        b.suggest = 'SCL'
        b.reason = 'OB 只做调度，一行一个调用最清楚；LAD 要点开每个框才知道调用顺序'
        return

    # 1 映射层：无条件 SCL。不是因为它难画，而是因为它必须能逐行核对、能测断线
    if b.is_mapping:
        b.score = 99
        b.suggest = 'SCL'
        b.reason = '映射层：必须能对着点表逐行核对，且要能测断线/超量程'
        return

    # 2 汇总/镜像层：报警位定义必须能逐行核对，画成图就没人对得出来
    if b.is_aggregation:
        b.score = 98
        b.suggest = 'SCL'
        b.reason = '汇总层：报警位/状态镜像一行一个赋值，要能逐行核对位定义'
        return

    # 3 有强 SCL 特征
    hard = [f for f in b.features if f.weight >= 2]
    if hard:
        b.score = score
        b.suggest = 'SCL'
        tops = sorted(b.features, key=lambda f: -f.weight)[:2]
        b.reason = '、'.join(f.name for f in tops)
        return

    # 3.2 控制算法与顺序控制：PID、顺序机、驱动控制
    # 这类块的共同点是"状态 + 数学"，LAD 里要拆成几十个数学框和比较网络，
    # 而且没法被 scl2py 转译，闭环仿真和单步测试全部做不了。
    if re.search(r'(pid|_seq|seq_|sequencer|drive)', b.name, re.IGNORECASE):
        b.score = 95
        b.suggest = 'SCL'
        b.reason = '控制算法/顺序控制：LAD 里要拆成几十个数学框，且无法转译做闭环验证'
        return

    # 3.5 带定时器/计数器的块：时序逻辑，LAD 画得出来但测不了
    # （踩过的坑：FB_Motor 32 行纯布尔 + 一个 TON，被"行数少→LAD"规则判成 LAD，
    #   而它的启动延时恰恰是最需要被单元测试覆盖的部分）
    if b.has_timer:
        b.score = 90
        b.suggest = 'SCL'
        b.reason = '含定时器/计数器，时序逻辑必须能被自动测试覆盖'
        return

    # 3.6 数值处理块：换算、缩放、转换，LAD 的数学框只能一条指令
    if re.search(r'(analog|scale|conv|eng|raw2|2raw)', b.name, re.IGNORECASE):
        b.score = 89
        b.suggest = 'SCL'
        b.reason = '数值处理：换算/缩放要用公式表达，LAD 只能串一串数学框'
        return

    # 4 纯布尔/比较逻辑，且不长
    if score == 0 and b.lines <= 40:
        b.suggest = 'LAD'
        b.score = 0
        b.reason = '纯触点-线圈-比较逻辑，行数不多，LAD 更容易现场读懂'
        return

    # 4 其余偏 SCL
    b.suggest = 'SCL'
    b.score = score
    if score == 0:
        b.reason = f'逻辑较长（{b.lines} 行），LAD 摊开要几十个网络，改一处要翻半天'
    else:
        b.reason = '、'.join(f.name for f in b.features[:2])


def load_actual(path: str) -> dict[str, str]:
    """读取 Openness -List 的输出，拿到每块的真实语言。

    编码必须自动判：文档教的命令用 PS 5.1 的 `>` 重定向写 blocks.txt，
    那写出来的是 UTF-16LE，按 UTF-8 读直接 UnicodeDecodeError。
    """
    raw = Path(path).read_bytes()
    if raw.startswith((bytes([255, 254]), bytes([254, 255]))):
        text = raw.decode('utf-16')
    else:
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gbk', errors='replace')
    actual = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('-', 'OPEN', 'PLC', 'BLOCKS')):
            continue
        parts = line.split('|')
        if len(parts) >= 3:
            actual[parts[0].strip()] = parts[2].strip()
    return actual


# ------------------------------------------------------------------ 输出
def render(blocks: list[BlockInfo], actual: dict[str, str]) -> str:
    out = []
    out.append('=' * 78)
    out.append('程序块语言规划')
    out.append('=' * 78)
    out.append('')

    lad_blocks = [b for b in blocks if b.suggest == 'LAD']
    scl_blocks = [b for b in blocks if b.suggest == 'SCL']

    out.append(f'共 {len(blocks)} 个块：建议 SCL {len(scl_blocks)} 个，建议 LAD {len(lad_blocks)} 个')
    out.append('')

    out.append(f'{"块名":<24}{"行数":>5}  {"建议":<5}{"现状":<5} 理由')
    out.append('-' * 78)
    for b in sorted(blocks, key=lambda x: (x.suggest, x.name)):
        cur = actual.get(b.name, '—')
        flag = ''
        if actual and cur != '—' and cur != b.suggest:
            flag = '  ← 与建议不符'
        out.append(f'{b.name:<24}{b.lines:>5}  {b.suggest:<5}{cur:<5} {b.reason}{flag}')

    out.append('')

    if scl_blocks:
        out.append('【可自动测试的块 —— SCL，进 scl2py 的转译与测试链路】')
        for b in scl_blocks:
            if b.features:
                why = '、'.join(f'{f.name}×{f.hits}' for f in b.features)
            elif b.is_mapping:
                why = '映射层（结构决定，不看特征）'
            elif b.is_aggregation:
                why = '汇总层（结构决定，不看特征）'
            elif b.kind == 'ORGANIZATION_BLOCK':
                why = '调度块（一行一个调用）'
            else:
                why = f'篇幅较长（{b.lines} 行）'
            out.append(f'  · {b.name:<22} {why}')
        out.append('')

    if lad_blocks:
        out.append('【建议 LAD 的块 —— 这些块将失去自动测试覆盖】')
        for b in lad_blocks:
            out.append(f'  · {b.name:<22} {b.reason}')
        out.append('')
        out.append('  代价说明：')
        out.append('    scl2py.py 只能转 SCL，这些块在自动测试里一律跳过。')
        out.append('    它们只能靠 PLCSIM 人工点，或等现场联调才暴露问题。')
        out.append('    如果其中有联锁/故障切换这类"错了会出事"的逻辑，建议改回 SCL。')
        out.append('')

    # 混合提示
    if lad_blocks and scl_blocks:
        out.append('【混合方案】')
        out.append('  TIA 支持同一工程里不同块用不同语言，但一个块内不能混。')
        out.append('  想让某块"部分用 LAD"：把要换语言的部分抽成独立 FC，在主块里调用。')
        out.append('')

    orphans = [b for b in blocks if b.kind == '(仅工程)']
    if orphans:
        out.append('【工程里有、但源码里没有的块】')
        for b in orphans:
            out.append(f'  · {b.name:<22} {b.reason}')
        out.append('')
        out.append('  LAD/FBD/STL 块没有文本源，所以永远扫不到，只能靠 Openness 读出来。')
        out.append('  这些块要纳入测试，只有两条路：改写成 SCL，或用 lad2xml.py 重新生成一份。')
        out.append('')
    elif not actual:
        out.append('【提示】本表只覆盖有 .scl 源码的块。')
        out.append('  LAD 块没有文本源，扫不到。要看工程真实全貌，先跑：')
        out.append('    powershell -File lad_import.ps1 -List -Project <ap19> > blocks.txt')
        out.append('    python lang_plan.py <工程目录> --blocks-from blocks.txt')
        out.append('')

    return '\n'.join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description='程序块语言规划（LAD / SCL 选型）')
    ap.add_argument('path', help='工程目录（扫描其中的 .scl）')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--blocks-from', help='Openness -List 的输出文件，用于对照真实语言')
    args = ap.parse_args()

    if not os.path.isdir(args.path):
        print(f'目录不存在：{args.path}', file=sys.stderr)
        return 2

    blocks: list[BlockInfo] = []
    skipped_dirs: list[str] = []
    for f in iter_scl_files(args.path, skipped_dirs):
        with open(f, encoding='utf-8', errors='replace') as fh:
            code = fh.read()
        blocks.extend(split_blocks(code))

    if not blocks:
        for rel in skipped_dirs[:20]:
            print(f'[跳过] {rel}', file=sys.stderr)
        if skipped_dirs:
            print(f'共 {len(skipped_dirs)} 个路径被排除规则挡下（清单见上）；'
                  f'确认要用它们就移出产物/备份目录。', file=sys.stderr)
        print('没找到任何 FUNCTION/FUNCTION_BLOCK/ORGANIZATION_BLOCK 定义', file=sys.stderr)
        return 1

    for b in blocks:
        judge(b)

    actual = load_actual(args.blocks_from) if args.blocks_from else {}

    # LAD 块没有 .scl 源码，扫源码永远看不到它们。
    # 这里把"工程里有、源码里没有"的非 SCL 块补进来，否则规划表会漏掉最该关注的那几个。
    present = {b.name for b in blocks}
    for name, lang in actual.items():
        if name in present:
            continue
        if lang.upper() in ('LAD', 'FBD', 'STL', 'GRAPH'):
            blocks.append(BlockInfo(
                name=name, kind='(仅工程)', lines=0, features=[],
                suggest='待定', score=0,
                reason=f'工程中是 {lang} 块，没有 SCL 源码，自动测试覆盖为零'))

    if skipped_dirs:
        # 正常出表时也要交代跳过了什么，否则规划表少块而用户不知道为什么
        print(f'[跳过] {len(skipped_dirs)} 个路径被排除规则挡下：', file=sys.stderr)
        for rel in skipped_dirs[:20]:
            print(f'  {rel}', file=sys.stderr)
        if len(skipped_dirs) > 20:
            print(f'  …等 {len(skipped_dirs)} 个', file=sys.stderr)

    if args.json:
        data = [{
            'name': b.name, 'kind': b.kind, 'lines': b.lines,
            'suggest': b.suggest, 'score': b.score, 'reason': b.reason,
            'actual': actual.get(b.name, ''),
            'features': [{'name': f.name, 'hits': f.hits, 'weight': f.weight,
                          'sample': f.sample} for f in b.features],
        } for b in blocks]
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    print(render(blocks, actual))
    return 0


if __name__ == '__main__':
    sys.exit(main())
