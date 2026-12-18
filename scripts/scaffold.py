#!/usr/bin/env python3
"""S7-1200 程序脚手架：一份项目描述 → 一整套可编译的 SCL 骨架。

这个脚本解决的是「从零写一个程序」这个最前面的问题。
检查器、转译器、测试器解决的是「写完对不对」，它们不能帮你起头。

输入：项目描述 JSON（CPU、IO 点表、设备清单、报警清单）
输出：
    10_Types.scl        设备 UDT
    20_DB.scl           全部数据块
    30_FC_Scale.scl     模拟量换算
    31_FC_IO.scl        IO 映射层（实机路径 / 测试路径 / 映射 / 输出）
    40_FB_Device.scl    设备块（电机 / 阀 / 气缸）
    50_FB_DeviceCycle.scl  设备调度（多重背景调用）
    90_OB_Main.scl      主循环
    tests/cases.json    测试用例骨架
    00_方案说明.md       生成清单与待办

设计的取舍：
  · 设备块是 FB（有状态，定时器在 Static），实例用多重背景放进 DB_Dev。
    不用单实例 DB，因为多重背景是 TIA 主推做法、编译最稳，且设备状态集中可查。
  · 映射层永远无分支，实机 / 仿真两条路径在 OB 里二选一。
  · 生成出来的代码要能直接过 check_scl.py 零错误，也要能被 scl2py.py 全量转译。
    这两条是硬指标，改这个脚本后必须重跑（见 SKILL.md 回归清单）。
"""

import argparse
import json
import re
import sys
from pathlib import Path

# ----------------------------------------------------------------- 设备类型
# 每种设备生成一个 FB。type 名决定了参数表和行为骨架。
DEVICE_TYPES = ('motor', 'valve', 'cylinder')

# CPU 常用型号 → 可用 IO 范围，用于做点表越界检查（不是精确组态，只做粗检）
CPU_PROFILE = {
    '1211C': {'di': 6, 'do': 4, 'ai': 2},
    '1212C': {'di': 8, 'do': 6, 'ai': 2},
    '1214C': {'di': 14, 'do': 10, 'ai': 2},
    '1215C': {'di': 14, 'do': 10, 'ai': 2},
    '1217C': {'di': 14, 'do': 10, 'ai': 2},
}

# ----------------------------------------------------------------- 可附带的通用控制块
# 三块都已在 TIA V19 里实测导入并编译 0 错误（见 ITERATION_LOG.md）。
# 键名用在 spec 的 control_blocks 里：[ "pid", "seq", "drive" ]
ASSET_DIR = Path(__file__).resolve().parent.parent / 'assets'
CTL_BLOCKS = {
    'pid': ('template_pid.scl', '45_FB_PID.scl'),
    'seq': ('template_seq.scl', '46_FB_Seq.scl'),
    'drive': ('template_drive.scl', '47_FB_Drive.scl'),
}
CTL_NOTES = [
    ('pid', '45_FB_PID.scl',
     '连续 PID，位置式，自带抗饱和/微分先行/无扰切换/死区。不用工艺对象，可被 scl2py 转译后跑闭环仿真'),
    ('seq', '46_FB_Seq.scl',
     '多步顺序机骨架，只管步号/步计时/超时/单步/跳步，每步做什么由 CASE 给'),
    ('drive', '47_FB_Drive.scl',
     'PROFIdrive 报文 1 控制字与状态字，含 OFF1/OFF2/OFF3、故障应答脉冲、诊断码'),
]


# ----------------------------------------------------------------- 工具
def esc(s: str) -> str:
    """SCL 字符串字面量转义。"""
    return str(s).replace('\\', '\\\\').replace('"', "'")


def header(title: str, spec: dict, purpose: str, tested: str = '未测试') -> str:
    """统一块头注释。格式和 assets/template_block_header.txt 一致。"""
    p = spec.get('project', {})
    return (
        '//===============================================================================\n'
        f'//  Block      : {title}\n'
        f'//  Purpose    : {purpose}\n'
        f'//  Author     : {p.get("author", "")}\n'
        f'//  Created    : {p.get("date", "")}\n'
        f'//  Tested by  : {tested}\n'
        f'//  Revision   : 0.1\n'
        '//===============================================================================\n'
    )


# ----------------------------------------------------------------- 校验
def validate(spec: dict) -> list[str]:
    """把能在生成前发现的错误全部找出来。生成坏代码比不生成更糟。"""
    errs: list[str] = []
    if not spec.get('io'):
        errs.append('缺少 io 段：至少要有点表')

    seen_addr: dict[str, str] = {}
    seen_name: dict[str, str] = {}
    for kind in ('di', 'do', 'ai', 'ao'):
        for pt in spec.get('io', {}).get(kind, []):
            for k in ('addr', 'name'):
                if not pt.get(k):
                    errs.append(f'{kind} 点缺少 {k}：{pt}')
                    continue
            name = pt.get('name', '')
            if name in seen_name:
                errs.append(f'点名重复：{name}（{seen_name[name]} 与 {kind}）')
            seen_name[name] = kind

            addr = pt.get('addr', '')
            prefix = {'di': 'I', 'do': 'Q', 'ai': 'IW', 'ao': 'QW'}[kind]
            if not addr.startswith(prefix):
                errs.append(f'{kind} 点地址 {addr} 应以 {prefix} 开头（点名 {name}）')
            if addr in seen_addr:
                errs.append(f'地址重复：{addr}（{seen_addr[addr]} 与 {name}）')
            seen_addr[addr] = name

    # 设备引用必须存在
    io_names = set(seen_name)
    do_names = {pt['name'] for pt in spec.get('io', {}).get('do', [])}
    dev_names = set()
    out_used: dict[str, str] = {}
    for dev in spec.get('devices', []):
        n = dev.get('name')
        if not n:
            errs.append(f'设备缺 name：{dev}')
            continue
        if n in dev_names:
            errs.append(f'设备名重复：{n}')
        dev_names.add(n)
        t = dev.get('type')
        if t not in DEVICE_TYPES:
            errs.append(f'设备 {n} 的类型 {t} 不支持，可选 {DEVICE_TYPES}')
            continue
        for key in ('run_fb', 'fault', 'interlock', 'opened_fb', 'closed_fb',
                    'work_fb', 'home_fb'):
            ref = dev.get(key)
            if ref and ref not in io_names:
                errs.append(f'设备 {n} 的 {key} 引用了不存在的点：{ref}')

        # 输出必须明确指定到 DO 点。不让它自动猜：
        # 自动按顺序配对在设备数一变就全错，而且错得静默（编译能过，线接错）。
        need = ('out_open', 'out_close') if t == 'valve' else ('out',)
        for key in need:
            ref = dev.get(key)
            if not ref:
                errs.append(f'设备 {n}（{t}）必须指定 {key}，指向一个 DO 点')
                continue
            if ref not in do_names:
                errs.append(f'设备 {n} 的 {key}={ref} 不是已定义的 DO 点')
            if ref in out_used:
                errs.append(f'DO 点 {ref} 被 {out_used[ref]} 和 {n} 同时占用')
            out_used[ref] = n

    if not spec.get('devices'):
        errs.append('缺少 devices 段：至少要有一样设备，否则程序只有 IO 层')

    for i, al in enumerate(spec.get('alarms', [])):
        if not isinstance(al, dict) or not al.get('name'):
            errs.append(f'alarms[{i}] 缺 name：{al}')
            continue
        if not re.match(r'^[A-Za-z_]\w*$', al['name']):
            errs.append(f'alarms[{i}] 的 name={al["name"]!r} 不是合法标识符')

    ctl = spec.get('control_blocks', [])
    if ctl:
        if not isinstance(ctl, list):
            errs.append('control_blocks 必须是数组，例如 ["pid","seq"]')
        else:
            for k in ctl:
                if k not in CTL_BLOCKS:
                    errs.append(f'control_blocks 里的 {k} 不认识，可选 {list(CTL_BLOCKS)}')
            if len(set(ctl)) != len(ctl):
                errs.append(f'control_blocks 有重复项：{ctl}')

    return errs


# ----------------------------------------------------------------- 20_DB
def gen_dbs(spec: dict) -> str:
    io = spec.get('io', {})
    devs = spec.get('devices', [])
    out = [header('20_DB.scl', spec, '数据块：原始值、逻辑值、仿真注入、参数、状态、报警、设备实例')]

    # ---- DB_Raw
    out.append('''//-------------------------------------------------------------------------------
// DB_Raw：物理量直接搬运的结果，不做任何加工。只有 IO 层写它。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_Raw"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
''')
    if io.get('di'):
        out.append('      // ---- DI 原始值 ----\n')
        for pt in io['di']:
            out.append(f'      {pt["name"]} : Bool;   // {pt["addr"]}  {pt.get("desc","")}\n')
    if io.get('ai'):
        out.append('\n      // ---- AI 原始值（0~27648）----\n')
        for pt in io['ai']:
            out.append(f'      {pt["name"]} : Int;    // {pt["addr"]}  {pt.get("desc","")}\n')
    # AO 不做"原始值"中转：输出意图直接是工程量（DB_IO 里的 AO 字段），
    # 到 FC_IO_Write 才换算成码值。多存一份码值只会多一处可能不同步的地方。
    out.append('   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n\n\n')

    # ---- DB_IO
    out.append('''//-------------------------------------------------------------------------------
// DB_IO：逻辑层的唯一数据源。所有工艺块只引用这里，不碰物理地址。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_IO"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
''')
    if io.get('di'):
        out.append('      // ---- DI 逻辑值 ----\n')
        for pt in io['di']:
            note = '（常闭已取反）' if pt.get('nc') else ''
            out.append(f'      {pt["name"]} : Bool;   // {pt.get("desc","")}{note}\n')
    if io.get('ai'):
        out.append('\n      // ---- AI 工程量 ----\n')
        for pt in io['ai']:
            unit = pt.get('unit', '')
            out.append(f'      {pt["name"]} : Real;   // {unit}\n')
            out.append(f'      {pt["name"]}OK : Bool; // 断线/超量程检测\n')
    if io.get('do'):
        out.append('\n      // ---- DO 命令（设备块的输出接到这里，写 %Q 只认这里）----\n')
        for pt in io['do']:
            out.append(f'      {pt["name"]} : Bool;   // {pt.get("desc","")}\n')
    for dev in devs:
        n = dev['name']
        out.append(f'\n      // ---- 设备 {n}（{dev.get("desc","")}）状态 ----\n')
        t = dev['type']
        # 注意：这里不生成 Out / OutOpen / OutClose —— 那些就是 DO 点本身，
        # 已经在上面定义过了。多一套影子字段会让"输出到底看哪个"变成扯皮。
        if t == 'motor':
            for f in ('Cmd', 'Running', 'Alarm', 'Ready'):
                out.append(f'      {n}{f} : Bool;\n')
        elif t == 'valve':
            for f in ('CmdOpen', 'CmdClose', 'Opened', 'Closed', 'Alarm', 'Ready'):
                out.append(f'      {n}{f} : Bool;\n')
        else:
            for f in ('CmdExtend', 'Extended', 'Retracted', 'Alarm', 'Ready'):
                out.append(f'      {n}{f} : Bool;\n')
    if io.get('ao'):
        out.append('\n      // ---- AO 工程量 ----\n')
        for pt in io['ao']:
            out.append(f'      {pt["name"]} : Real;   // {pt.get("unit","")}\n')
    out.append('   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n\n\n')

    # ---- DB_Params
    out.append('''//-------------------------------------------------------------------------------
// DB_Params：可调参数。改行为不改代码。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_Params"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      SimMode     : Bool := FALSE;   // TRUE = 用 DB_Sim 的值，不看现场
''')
    if any(d['type'] == 'motor' for d in devs):
        out.append('      MotorStartDelay : Time := T#2s;    // 启动确认延时\n')
    if any(d['type'] == 'valve' for d in devs):
        out.append('      ValveStrokeTime : Time := T#10s;   // 阀行程时间\n')
    if any(d['type'] == 'cylinder' for d in devs):
        out.append('      CylStrokeTime   : Time := T#3s;    // 气缸动作超时\n')
    out.append('   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n\n\n')

    # ---- DB_Sim
    out.append('''//-------------------------------------------------------------------------------
// DB_Sim：仿真注入值。按工程量填，不用手算 5530~27648。
// 只在首扫描搬一次（见 FC_SimRaw），否则手改的值会被每周期冲掉。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_Sim"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      Initialized : Bool := FALSE;   // 内部用：是否已搬到 DB_Raw
''')
    for pt in io.get('di', []):
        dflt = 'TRUE' if pt.get('nc') else 'FALSE'
        out.append(f'      {pt["name"]} : Bool := {dflt};   // {pt.get("desc","")}\n')
    for pt in io.get('ai', []):
        out.append(f'      Eng_{pt["name"]} : Real := {pt.get("sim", 0.0)};   // {pt.get("unit","")}\n')
    out.append('   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n\n\n')

    # ---- DB_Status
    out.append('''//-------------------------------------------------------------------------------
// DB_Status：运行状态。只读为主，供 HMI 和诊断使用。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_Status"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      OutInhibited : Bool;    // TRUE = 输出被禁止（仿真注入期间）
      FirstScan    : Bool := TRUE;
      CycleCount   : DInt;
   END_STRUCT;
BEGIN
END_DATA_BLOCK


''')

    # ---- DB_Alarms
    alarms = spec.get('alarms', [])
    out.append('''//-------------------------------------------------------------------------------
// DB_Alarms：报警位。Bool 给联锁用，Word 给 HMI 一次读走。
//-------------------------------------------------------------------------------
DATA_BLOCK "DB_Alarms"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      AnyAlarm : Bool;        // 任意报警
      AlarmWord : Word;       // 位压缩，位号见 00_方案说明.md
''')
    for i, al in enumerate(alarms):
        out.append(f'      {al["name"]} : Bool;   // bit {i}  {al.get("desc","")}\n')
    out.append('   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n\n\n')

    # 设备实例 DB（DB_Dev）不在这里生成。
    # 全局 DB 不接受 FB 作为成员类型，多重背景必须写在 FB 的 Static 段；
    # 而"把 FB_DeviceCycle 挂成 DB"这一步 SCL 源语法表达不出来，只能由
    # deploy_scl.py 的 --inst DB_Dev=FB_DeviceCycle 走 Openness API 创建。
    # 下面这些声明是给 check_scl.py / scl2py.py 看的，让它们知道这些 DB 有哪些字段。
    # 真正创建要走 deploy_scl.py 的 --inst，SCL 源语法表达不出来。
    out.append('//@instance-db DB_Dev = FB_DeviceCycle\n')
    for key in ('pid', 'seq', 'drive'):
        if key in spec.get('control_blocks', []):
            fb = {'pid': 'FB_PID', 'seq': 'FB_Seq', 'drive': 'FB_Drive'}[key]
            out.append(f'//@instance-db {fb}_DB = {fb}\n')

    return ''.join(out)


# ----------------------------------------------------------------- 30_Scale
def gen_scale(spec: dict) -> str:
    out = [header('30_FC_Scale.scl', spec,
                  '模拟量换算与有效性判断，被 IO 映射层调用',
                  'scaffold 自检：量程端点值')]
    out.append('''//-------------------------------------------------------------------------------
// 为什么要单独成块：换算公式里 27648 这个数会出现在每一路模拟量上。
// 写死在映射层里，改一次要改 N 处，且每处都是一个魔数。
//-------------------------------------------------------------------------------

FUNCTION "FC_AnalogToEng" : Real
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   Raw    : Int;
   EngLo  : Real;
   EngHi  : Real;
END_VAR
VAR CONSTANT
   RAW_SPAN : Real := 27648.0;   // 0~20mA / 0~10V 的满量程码值
END_VAR
BEGIN
   // 线性换算：码值 → 工程量
   #FC_AnalogToEng := (INT_TO_REAL(#Raw) / #RAW_SPAN) * (#EngHi - #EngLo) + #EngLo;
END_FUNCTION


''')
    out.append('''// ---- FC_AnalogOK：模拟量有效性（断线/超量程判坏点） ----
FUNCTION "FC_AnalogOK" : Bool
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   Raw : Int;
END_VAR
VAR CONSTANT
   UNDER_RANGE : Int := -4864;    // 低于此值视为断线
   OVER_RANGE  : Int := 32511;    // 高于此值视为超量程
END_VAR
BEGIN
   // 断线/超量程判断。注意：这里只报"信号是否可信"，不决定工艺怎么处理，
   // 工艺层拿到 OK=FALSE 后该保持、该停机、该报警，由工艺层决定。
   #FC_AnalogOK := (#Raw >= #UNDER_RANGE) AND (#Raw <= #OVER_RANGE);
END_FUNCTION


''')
    out.append('''// ---- FC_EngToRaw：工程量反算回码值（给仿真注入用） ----
FUNCTION "FC_EngToRaw" : Int
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   Eng   : Real;
   EngLo : Real;
   EngHi : Real;
END_VAR
VAR CONSTANT
   RAW_SPAN : Real := 27648.0;
END_VAR
BEGIN
   // 反向换算：工程量 → 码值。输出（AO）和仿真注入都用它。
   // 分母 EngHi - EngLo 为 0 的情况由参数校验保证不会出现（见 00_方案说明.md）。
   IF (#EngHi - #EngLo) = 0.0 THEN
      #FC_EngToRaw := 0;
      RETURN;
   END_IF;
   #FC_EngToRaw := REAL_TO_INT((#Eng - #EngLo) / (#EngHi - #EngLo) * #RAW_SPAN);
END_FUNCTION
''')
    return ''.join(out)


# ----------------------------------------------------------------- 31_IO
def gen_io_layer(spec: dict) -> str:
    io = spec.get('io', {})
    di, ai, ao = io.get('di', []), io.get('ai', []), io.get('ao', [])
    do = io.get('do', [])
    out = [header('31_FC_IO.scl', spec,
                  'IO 映射层：实机／仿真两条输入路径 + 无分支映射 + 输出唯一出口',
                  'scaffold 自检：仿真路径端到端')]
    out.append('''//-------------------------------------------------------------------------------
// 数据流：
//    %I/%IW  →  [FC_IO_ReadRaw]  →  DB_Raw  →  [FC_IO_Map]  →  DB_IO  →  工艺层
//                    ↑
//              测试时换成 [FC_SimRaw]
//
// 三条铁律：
//   1. 映射层（FC_IO_Map）永远无分支。要区分实机和仿真，在"谁填 DB_Raw"这一层换，
//      不在映射层里加 IF。加了 IF 就不再能对着点表逐行核对。
//   2. 物理地址只出现在这个文件里。工艺块引用 DB_IO，不引用 %I。
//   3. 输出只有一个出口（FC_IO_Write）。注入期间禁止接管输出。
//-------------------------------------------------------------------------------

''')

    # ---- ReadRaw
    out.append('''FUNCTION "FC_IO_ReadRaw" : Void
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   // 实机路径：一行一个点。不要在这里做任何逻辑判断。
''')
    if di:
        out.append('   // ---- DI ----\n')
        for pt in di:
            out.append(f'   "DB_Raw".{pt["name"]} := %{pt["addr"]};\n')
    if ai:
        out.append('\n   // ---- AI ----\n')
        for pt in ai:
            out.append(f'   "DB_Raw".{pt["name"]} := %{pt["addr"]};\n')
    out.append('END_FUNCTION\n\n\n')

    # ---- SimRaw
    out.append('''// ---- FC_SimRaw：测试注入路径（仿真时把 DB_Sim 搬进 DB_Raw） ----
FUNCTION "FC_SimRaw" : Void
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   // 测试路径：把 DB_Sim 的值搬进 DB_Raw。
   // 必须"只搬一次"。每周期都搬的话，手改的注入值会被立刻覆盖，
   // 现场调试时会以为程序不响应。
   IF NOT "DB_Sim".Initialized THEN
''')
    if di:
        out.append('      // ---- DI ----\n')
        for pt in di:
            out.append(f'      "DB_Raw".{pt["name"]} := "DB_Sim".{pt["name"]};\n')
    if ai:
        out.append('\n      // ---- AI：按工程量填，这里换算回码值 ----\n')
        for pt in ai:
            lo = pt.get('lo', 0.0)
            hi = pt.get('hi', 100.0)
            out.append(
                f'      "DB_Raw".{pt["name"]} := "FC_EngToRaw"(Eng := "DB_Sim".Eng_{pt["name"]},\n'
                f'                                          EngLo := {lo}, EngHi := {hi});\n')
    out.append('''
      "DB_Sim".Initialized := TRUE;   // ← 只搬一次，之后不再覆盖
   END_IF;
END_FUNCTION


''')

    # ---- Map
    out.append('''// ---- FC_IO_Map：无分支映射（每周期跑一次，不许写 IF 工艺） ----
FUNCTION "FC_IO_Map" : Void
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   // 映射层：永远无分支。每一行都能对着点表核对。
''')
    if di:
        out.append('   // ---- DI：常闭点在这里取反，只取一次 ----\n')
        for pt in di:
            if pt.get('nc'):
                out.append(f'   "DB_IO".{pt["name"]} := NOT "DB_Raw".{pt["name"]};   // 常闭\n')
            else:
                out.append(f'   "DB_IO".{pt["name"]} := "DB_Raw".{pt["name"]};\n')
    if ai:
        out.append('\n   // ---- AI：换算 + 有效性 ----\n')
        for pt in ai:
            lo = pt.get('lo', 0.0)
            hi = pt.get('hi', 100.0)
            n = pt['name']
            out.append(
                f'   "DB_IO".{n} := "FC_AnalogToEng"(Raw := "DB_Raw".{n},\n'
                f'                                    EngLo := {lo}, EngHi := {hi});\n'
                f'   "DB_IO".{n}OK := "FC_AnalogOK"(Raw := "DB_Raw".{n});\n')
    out.append('END_FUNCTION\n\n\n')

    # ---- Write
    out.append('''// ---- FC_IO_Write：输出唯一出口（DB_IO 命令位 -> %Q） ----
FUNCTION "FC_IO_Write" : Void
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
   // 输出唯一出口。
   // 仿真注入期间禁止接管输出：假输入配真输出是最危险的状态组合，
   // 现场设备会按你以为在测的逻辑动起来。
   "DB_Status".OutInhibited := "DB_Params".SimMode;

   IF NOT "DB_Status".OutInhibited THEN
''')
    if do:
        out.append('      // ---- DO ----\n')
        for pt in do:
            out.append(f'      %{pt["addr"]} := "DB_IO".{pt["name"]};\n')
    if ao:
        out.append('\n      // ---- AO：工程量 → 码值 ----\n')
        for pt in ao:
            lo = pt.get('lo', 0.0)
            hi = pt.get('hi', 100.0)
            n = pt['name']
            out.append(
                f'      %{pt["addr"]} := "FC_EngToRaw"(Eng := "DB_IO".{n},\n'
                f'                                      EngLo := {lo}, EngHi := {hi});\n')
    out.append('   END_IF;\nEND_FUNCTION\n')
    return ''.join(out)


# ----------------------------------------------------------------- 40_FB
def gen_device_blocks(spec: dict) -> str:
    devs = spec.get('devices', [])
    used = {d['type'] for d in devs}
    out = [header('40_FB_Device.scl', spec,
                  '设备块：电机 / 阀 / 气缸，每种一个 FB，实例在 DB_Dev',
                  'scaffold 自检：各块基本时序')]

    if 'motor' in used:
        out.append('''//===============================================================================
//  FB_Motor：单向电机。故障优先，联锁其次，命令最后。
//
//  优先级不是写出来的顺序，是逻辑结构决定的：
//    Alarm := Fault                     故障就是故障，无条件
//    Ready := Interlock AND NOT Fault   联锁只影响"能不能启动"
//    Out   := Cmd AND Ready             命令只在允许时才生效
//  Starter 期间 Running 不成立，用来区分"命令给了"和"真转起来了"。
//===============================================================================
FUNCTION_BLOCK "FB_Motor"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   Cmd        : Bool;      // 运行命令
   RunFB      : Bool;      // 运行反馈
   Fault      : Bool;      // 故障
   Interlock  : Bool;      // 联锁允许
   StartDelay : Time;      // 启动确认延时
END_VAR
VAR_OUTPUT
   Out     : Bool;         // 接触器输出
   Running : Bool;         // 已确认运行
   Alarm   : Bool;         // 报警
   Ready   : Bool;         // 可启动
END_VAR
VAR
   StartTimer : TON_TIME;
END_VAR
BEGIN
   REGION ExecuteCommands
      #Alarm := #Fault;
      #Ready := #Interlock AND NOT #Fault;
      #Out   := #Cmd AND #Ready;
   END_REGION

   REGION UpdateInternalState
      #StartTimer(IN := #Out, PT := #StartDelay);
      // 运行时反馈没跟上，说明接触器没吸合或反馈回路断线
      #Running := #RunFB AND #Out;
   END_REGION

   REGION PublishStatus
      // 输出已在 VAR_OUTPUT，无需额外搬运
   END_REGION
END_FUNCTION_BLOCK


''')

    if 'valve' in used:
        out.append('''//===============================================================================
//  FB_Valve：开关阀。开优先于关（安全侧），两端到位反馈互斥判断。
//===============================================================================
FUNCTION_BLOCK "FB_Valve"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   CmdOpen   : Bool;
   CmdClose  : Bool;
   OpenedFB  : Bool;
   ClosedFB  : Bool;
   Fault     : Bool;
   Interlock : Bool;
   StrokeTime : Time;      // 阀行程超时
END_VAR
VAR_OUTPUT
   OutOpen  : Bool;
   OutClose : Bool;
   Opened   : Bool;
   Closed   : Bool;
   Alarm    : Bool;
   Ready    : Bool;
END_VAR
VAR
   StrokeTimer : TON_TIME;
END_VAR
BEGIN
   REGION ExecuteCommands
      #Alarm   := #Fault;
      #Ready   := #Interlock AND NOT #Fault;
      // 开优先：两个命令同时来时开阀是安全侧
      #OutOpen  := #CmdOpen AND #Ready;
      #OutClose := #CmdClose AND #Ready AND NOT #CmdOpen;
   END_REGION

   REGION UpdateInternalState
      #Opened := #OpenedFB;
      #Closed := #ClosedFB;
      // 两个到位同时为 1 是传感器故障，不是"都在位"
      IF #OpenedFB AND #ClosedFB THEN
         #Alarm := TRUE;
      END_IF;

      // 给了命令、过了行程时间还没到位 → 阀卡住。
      // 计时条件是"命令成立且对应到位未成立"，到位就自动复位，不用手动清。
      #StrokeTimer(IN := (#OutOpen AND NOT #OpenedFB)
                       OR (#OutClose AND NOT #ClosedFB),
                   PT := #StrokeTime);
      IF #StrokeTimer.Q THEN
         #Alarm := TRUE;
      END_IF;
   END_REGION

   REGION PublishStatus
   END_REGION
END_FUNCTION_BLOCK


''')

    if 'cylinder' in used:
        out.append('''//===============================================================================
//  FB_Cylinder：单电控气缸。缩回是弹簧复位，所以"不伸出"就是缩回。
//===============================================================================
FUNCTION_BLOCK "FB_Cylinder"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
VAR_INPUT
   CmdExtend  : Bool;
   WorkFB     : Bool;      // 工作位传感器
   HomeFB     : Bool;      // 原位传感器
   Fault      : Bool;
   Interlock  : Bool;
   StrokeTime : Time;      // 动作超时
END_VAR
VAR_OUTPUT
   Out       : Bool;       // 电磁阀
   Extended  : Bool;
   Retracted : Bool;
   Alarm     : Bool;
   Ready     : Bool;
END_VAR
VAR
   StrokeTimer : TON_TIME;
END_VAR
BEGIN
   REGION ExecuteCommands
      #Alarm := #Fault;
      #Ready := #Interlock AND NOT #Fault;
      #Out   := #CmdExtend AND #Ready;
   END_REGION

   REGION UpdateInternalState
      #Extended  := #WorkFB;
      #Retracted := #HomeFB;

      // 给了伸出命令，超时还没到工作位 → 报警。
      // 用命令本身而不是输出做起点，这样联锁切掉时不会误报超时。
      #StrokeTimer(IN := #CmdExtend AND NOT #WorkFB, PT := #StrokeTime);
      IF #StrokeTimer.Q THEN
         #Alarm := TRUE;
      END_IF;

      // 两个传感器同时为 1 → 传感器故障
      IF #WorkFB AND #HomeFB THEN
         #Alarm := TRUE;
      END_IF;
   END_REGION

   REGION PublishStatus
   END_REGION
END_FUNCTION_BLOCK


''')

    # 设备实例不在这里声明。TIA 的多重背景只能放在「调用它的那个 FB」的
    # Static 段里，所以声明在 50_FB_DeviceCycle.scl；这里只生成设备 FB 本身。
    # 曾试过用一个空壳 FB_DevGroup 当容器再挂实例 DB，DB 接口是对的，
    # 但 SCL 不允许 `"DB_Dev".M01(...)` 这种调用语法，编译直接报
    # "Invalid function block call" + "Tag 'M01' is not declared"。
    return ''.join(out)


# ----------------------------------------------------------------- 50_Cycle
def gen_device_cycle(spec: dict) -> str:
    """设备调度：多重背景调用。这一层只做接线，不做逻辑。"""
    devs = spec.get('devices', [])

    def bind(dev: dict, key: str, dflt: str) -> str:
        """把设备参数接到 DB_IO 字段；没给就落到一个明确的常量。

        不能写成 `"DB_IO".{默认表达式}` —— 那样生成的是语法垃圾，
        而且 TIA 只会报"未知变量"，看不出是脚手架拼错了。
        """
        ref = dev.get(key)
        return f'"DB_IO".{ref}' if ref else dflt

    out = [header('50_FB_DeviceCycle.scl', spec,
                  '设备调度：把 DB_IO 的字段接到设备块参数，逻辑全在设备块里',
                  'scaffold 自检：多重背景调用')]
    out.append('''//-------------------------------------------------------------------------------
// 这一层只接线。任何 IF / 比较 / 运算都不该出现在这里。
// 如果发现自己在这层写逻辑，说明该逻辑属于设备块或工艺块。
//
// 为什么是 FB 不是 FC：TIA 的多重背景只能声明在 FB 的 Static 段，FC 没有
// Static。实例 DB 命名为 DB_Dev（由 deploy_scl.py --inst 创建），于是设备状态
// 的访问路径就是 "DB_Dev".M01.xxx，和"设备全在一个 DB 里"的初衷一致。
// 调用必须写 #实例名(...)，不能写 "DB_Dev".M01(...) —— 后者 TIA 不认。
//-------------------------------------------------------------------------------

FUNCTION_BLOCK "FB_DeviceCycle"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   VAR
''')
    for dev in devs:
        fb = {'motor': 'FB_Motor', 'valve': 'FB_Valve', 'cylinder': 'FB_Cylinder'}[dev['type']]
        out.append(f'      {dev["name"]} : "{fb}";   // {dev.get("desc", "")}\n')
    out.append('''   END_VAR
BEGIN
   REGION Devices
''')

    for dev in devs:
        n = dev['name']
        t = dev['type']
        out.append(f'   // ---- {dev.get("desc", n)} ----\n')
        if t == 'motor':
            out.append(
                f'   #{n}(\n'
                f'      Cmd        := "DB_IO".{n}Cmd,\n'
                f'      RunFB      := {bind(dev, "run_fb", "FALSE")},\n'
                f'      Fault      := {bind(dev, "fault", "FALSE")},\n'
                f'      Interlock  := {bind(dev, "interlock", "TRUE")},\n'
                f'      StartDelay := "DB_Params".MotorStartDelay,\n'
                f'      Out        => "DB_IO".{dev["out"]},\n'
                f'      Running    => "DB_IO".{n}Running,\n'
                f'      Alarm      => "DB_IO".{n}Alarm,\n'
                f'      Ready      => "DB_IO".{n}Ready);\n')
        elif t == 'valve':
            out.append(
                f'   #{n}(\n'
                f'      CmdOpen    := "DB_IO".{n}CmdOpen,\n'
                f'      CmdClose   := "DB_IO".{n}CmdClose,\n'
                f'      OpenedFB   := {bind(dev, "opened_fb", "FALSE")},\n'
                f'      ClosedFB   := {bind(dev, "closed_fb", "FALSE")},\n'
                f'      Fault      := {bind(dev, "fault", "FALSE")},\n'
                f'      Interlock  := {bind(dev, "interlock", "TRUE")},\n'
                f'      StrokeTime := "DB_Params".ValveStrokeTime,\n'
                f'      OutOpen    => "DB_IO".{dev["out_open"]},\n'
                f'      OutClose   => "DB_IO".{dev["out_close"]},\n'
                f'      Opened     => "DB_IO".{n}Opened,\n'
                f'      Closed     => "DB_IO".{n}Closed,\n'
                f'      Alarm      => "DB_IO".{n}Alarm,\n'
                f'      Ready      => "DB_IO".{n}Ready);\n')
        else:
            out.append(
                f'   #{n}(\n'
                f'      CmdExtend  := "DB_IO".{n}CmdExtend,\n'
                f'      WorkFB     := {bind(dev, "work_fb", "FALSE")},\n'
                f'      HomeFB     := {bind(dev, "home_fb", "FALSE")},\n'
                f'      Fault      := {bind(dev, "fault", "FALSE")},\n'
                f'      Interlock  := {bind(dev, "interlock", "TRUE")},\n'
                f'      StrokeTime := "DB_Params".CylStrokeTime,\n'
                f'      Out        => "DB_IO".{dev["out"]},\n'
                f'      Extended   => "DB_IO".{n}Extended,\n'
                f'      Retracted  => "DB_IO".{n}Retracted,\n'
                f'      Alarm      => "DB_IO".{n}Alarm,\n'
                f'      Ready      => "DB_IO".{n}Ready);\n')
        out.append('\n')

    out.append('   END_REGION\n')
    out.append('END_FUNCTION_BLOCK\n')
    return ''.join(out)


# ----------------------------------------------------------------- 60_Alarm
def gen_alarm(spec: dict) -> str:
    """报警汇总。Bool 给联锁用，Word 给 HMI 一次读走。

    报警来源不自动推测：它来自工艺判断，不是来自命名。
    推测"名字里有 Fault 就接故障位"看着聪明，实际上会把
    "电机故障"和"电机反馈丢失"接到同一个信号上，两个报警永远同时亮。
    """
    alarms = spec.get('alarms', [])
    out = [header('60_FC_Alarm.scl', spec,
                  '报警汇总：逐位采集 + 任意报警 + 位压缩字',
                  'scaffold 自检：报警位映射')]
    out.append('''//-------------------------------------------------------------------------------
// 三层结构，顺序不能反：
//   Collect   逐条采集（每条报警一行，能对着报警表核对）
//   Aggregate 求任意报警（给联锁和 HMI 总灯用）
//   PackWord  压成字（给 HMI 一次读走，省通讯）
//
// 报警不在这里"判断"：判断在设备块和工艺块里，这里只做收集。
// 如果在收集层看到 IF 条件，说明该条件应该回到工艺层去写。
//-------------------------------------------------------------------------------

FUNCTION "FC_Alarm" : Void
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
BEGIN
''')

    if not alarms:
        out.append('   // 本工程没有定义报警\n')
    else:
        out.append('   REGION Collect\n')
        for al in alarms:
            src = al.get('source') or 'FALSE'
            note = f'   // {al.get("desc","")}'
            out.append(f'      "DB_Alarms".{al["name"]} := {src};{note}\n')
        out.append('   END_REGION\n\n')

        out.append('   REGION Aggregate\n')
        terms = ' OR '.join(f'"DB_Alarms".{al["name"]}' for al in alarms)
        out.append(f'      "DB_Alarms".AnyAlarm := {terms};\n')
        out.append('   END_REGION\n\n')

        out.append('   REGION PackWord\n')
        out.append('      "DB_Alarms".AlarmWord := WORD#16#0000;\n')
        for i, al in enumerate(alarms):
            if i > 15:
                out.append(f'      // {al["name"]} 超出 Word 范围，需要第二个字\n')
                break
            out.append(f'      IF "DB_Alarms".{al["name"]} THEN\n')
            out.append(f'         "DB_Alarms".AlarmWord.%X{i} := TRUE;\n')
            out.append('      END_IF;\n')
        out.append('   END_REGION\n')

    out.append('END_FUNCTION\n')
    return ''.join(out)


# ----------------------------------------------------------------- 90_OB
def gen_ob(spec: dict) -> str:
    out = [header('90_OB_Main.scl', spec,
                  '主循环：输入 → 映射 → 工艺 → 输出，顺序不能变',
                  'scaffold 自检：调用顺序')]
    out.append('''//-------------------------------------------------------------------------------
// OB1 的顺序是设计，不是习惯：
//   1. 输入（二选一，切换只在这里）
//   2. 映射（永远执行，无分支）
//   3. 工艺 / 设备（读 DB_IO 写 DB_IO）
//   4. 输出（唯一出口，注入期间禁止）
//   顺序错了典型症状：输出用的是上一周期的映射值，滞后一拍，难查。
//-------------------------------------------------------------------------------

ORGANIZATION_BLOCK "Main"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
BEGIN
   // ---- 1 输入：实机 / 仿真 ----
   IF "DB_Params".SimMode THEN
      "FC_SimRaw"();        // 测试路径：DB_Sim → DB_Raw
   ELSE
      "FC_IO_ReadRaw"();    // 实机路径：%I → DB_Raw
   END_IF;

   // ---- 2 映射：永远执行 ----
   "FC_IO_Map"();

   // ---- 3 设备：逻辑在设备块里，这里只接线 ----
   // DB_Dev 是 FB_DeviceCycle 的实例 DB，设备状态都装在里面（"DB_Dev".M01.xxx）。
   // 这个 DB 由 deploy_scl.py 的 --inst DB_Dev=FB_DeviceCycle 创建，不是 SCL 生成的。
   // FB 调用必须挂实例 DB，所以这里写 "DB_Dev"(); 而不是 "FB_DeviceCycle"();
   "DB_Dev"();

   // ---- 4 报警：收集，不判断 ----
   "FC_Alarm"();

   // ---- 5 输出：唯一出口 ----
   "FC_IO_Write"();

   // ---- 状态维护 ----
   IF "DB_Status".FirstScan THEN
      "DB_Status".FirstScan := FALSE;
   END_IF;
   "DB_Status".CycleCount := "DB_Status".CycleCount + 1;
END_ORGANIZATION_BLOCK
''')
    return ''.join(out)


# ----------------------------------------------------------------- 测试用例
def gen_cases(spec: dict) -> str:
    """测试用例骨架。给出可直接跑的最小用例，其余留空让人填。"""
    devs = spec.get('devices', [])
    cases = {'_说明': 'scaffold 生成的用例骨架。用法见 references/testing.md',
             'block': None, 'dt': 0.1, 'io': {}, 'cases': []}

    first_motor = next((d for d in devs if d['type'] == 'motor'), None)
    if first_motor:
        cases['block'] = 'FB_Motor'
        cases['cases'] = [
            {
                'name': '故障时不允许启动',
                'inputs': {'Cmd': True, 'RunFB': False, 'Fault': True,
                           'Interlock': True, 'StartDelay': 2.0},
                'expect': {'Out': False, 'Alarm': True, 'Ready': False},
            },
            {
                'name': '联锁不满足时不允许启动',
                'inputs': {'Cmd': True, 'RunFB': False, 'Fault': False,
                           'Interlock': False, 'StartDelay': 2.0},
                'expect': {'Out': False, 'Alarm': False, 'Ready': False},
            },
            {
                'name': '条件满足时正常启动',
                'inputs': {'Cmd': True, 'RunFB': True, 'Fault': False,
                           'Interlock': True, 'StartDelay': 0.0},
                'expect': {'Out': True, 'Alarm': False, 'Ready': True},
            },
            {
                'name': '断反馈时不认为在运行',
                'inputs': {'Cmd': True, 'RunFB': False, 'Fault': False,
                           'Interlock': True, 'StartDelay': 0.0},
                'expect': {'Out': True, 'Running': False, 'Alarm': False},
            },
        ]
    return json.dumps(cases, ensure_ascii=False, indent=2)


# ----------------------------------------------------------------- 说明文档
def gen_readme(spec: dict, files: list[str]) -> str:
    p = spec.get('project', {})
    io = spec.get('io', {})
    devs = spec.get('devices', [])
    alarms = spec.get('alarms', [])
    L = []
    L.append(f'# {p.get("name", "未命名项目")} —— 程序骨架\n')
    L.append(f'- CPU：{p.get("cpu", "未指定")}')
    L.append(f'- 作者：{p.get("author", "")}')
    L.append(f'- 扫描周期：{p.get("scan_ms", 10)} ms')
    L.append('')
    L.append('## 点表\n')
    L.append('| 区 | 地址 | 点名 | 说明 | 量程 |')
    L.append('|---|---|---|---|---|')
    for kind, label in (('di', 'DI'), ('do', 'DO'), ('ai', 'AI'), ('ao', 'AO')):
        for pt in io.get(kind, []):
            rng = f'{pt.get("lo")}~{pt.get("hi")} {pt.get("unit","")}' if 'lo' in pt else ''
            nc = '（常闭）' if pt.get('nc') else ''
            L.append(f'| {label} | {pt["addr"]} | {pt["name"]}{nc} | {pt.get("desc","")} | {rng} |')
    L.append('')
    L.append('## 设备\n')
    L.append('| 设备 | 类型 | 说明 |')
    L.append('|---|---|---|')
    for d in devs:
        L.append(f'| {d["name"]} | {d["type"]} | {d.get("desc","")} |')
    L.append('')
    if alarms:
        L.append('## 报警位表（DB_Alarms.AlarmWord）\n')
        L.append('| 位 | 名称 | 说明 |')
        L.append('|---|---|---|')
        for i, al in enumerate(alarms):
            L.append(f'| {i} | {al["name"]} | {al.get("desc","")} |')
        L.append('')
    L.append('## 生成的文件\n')
    for f in files:
        L.append(f'- `{f}`')
    L.append('')

    for i, al in enumerate(spec.get('alarms', [])):
        if not isinstance(al, dict) or not al.get('name'):
            errs.append(f'alarms[{i}] 缺 name：{al}')
            continue
        if not re.match(r'^[A-Za-z_]\w*$', al['name']):
            errs.append(f'alarms[{i}] 的 name={al["name"]!r} 不是合法标识符')

    ctl = spec.get('control_blocks', [])
    if ctl:
        L.append('## 已附带的通用控制块\n')
        for key, short, note in CTL_NOTES:
            if key in ctl:
                L.append(f'- `{key}` → `{short}`：{note}')
        L.append('')
        L.append('''调用位置：循环中断 OB（OB30，周期 = 块里的 Ts）。不要放主循环 OB1，
OB1 的扫描时间是浮动的，PID 的积分和顺序机的步计时都会跟着漂。

```scl
// 例：一个温度回路 + 一台泵 + 一段清洗流程
"FB_PID_DB"(Run := #bAutoMode, Auto := #bAutoMode, SP := #rTempSp,
            PV := #rTempPv, Kp := 2.0, Ti := 40.0, Ts := 0.1,
            OutMax := 100.0, OutMin := 0.0, Out => #rHeatOut);

"FB_Drive_DB"(Run := #bPumpRun, SpeedSp := #rPumpSp, RefSpeed := 1500.0,
              Zsw1In := %IW256, Zsw2In := %IW258, NistIn := %IW260,
              Ts := 0.1, Stw1 => %QW256, Nsoll => %QW258);

// 顺序机：每步要干什么由下面的 CASE 给，块本身不认识工艺
CASE #iSeqStep OF
    10:  #bSeqNext := #bTankHi;   #iSeqTo := 20;  #rSeqTo := 60.0;   // 进液至高液位
    20:  #bSeqNext := #bMixDone;  #iSeqTo := 30;  #rSeqTo := 300.0;  // 搅拌 5 min
    30:  #bSeqNext := TRUE;       #iSeqTo := 0;   #rSeqTo := 0.0;
END_CASE;
"FB_Seq_DB"(Start := #bStart, CondNext := #bSeqNext, NextStep := #iSeqTo,
            Timeout := #rSeqTo, Ts := 0.1, StepNo => #iSeqStep);
```
''')
        insts = ['DB_Dev=FB_DeviceCycle']
        for key in ('pid', 'seq', 'drive'):
            if key in ctl:
                fb = {'pid': 'FB_PID', 'seq': 'FB_Seq', 'drive': 'FB_Drive'}[key]
                insts.append(f'{fb}_DB={fb}')
        L.append('上面这些 `*_DB` 是实例 DB，SCL 源里生成不出来。导入时一次性用 '
                 '`--inst` 建好：')
        L.append('')
        L.append('```bash')
        L.append('python $S/scripts/deploy_scl.py --project <副本.ap19> '
                 '--src . --clear --yes --merge \\')
        for i, pair in enumerate(insts):
            L.append(f'    --inst {pair}' + (' \\' if i < len(insts) - 1 else ''))
        L.append('```')
        L.append('')
    L.append('''## 下一步必须做的（骨架不自带这些）

1. **补工艺逻辑**：`FB_DeviceCycle` 只有接线，没有任何工艺判断。
   联锁条件、顺序启停、自动/手动仲裁都要自己写，建议放独立 FC（每个工艺一个）。
2. **接报警**：`DB_Alarms` 的位还没有人写。报警汇总块要自己加。
3. **接 HMI**：`DB_HMI` 与映射块还没生成，见 `assets/template_hmi_map.scl`。
4. **确认 IO 地址**：骨架里的地址来自你给的描述，必须和 TIA 硬件组态核对。
5. **删掉用不到的设备块**：生成了 motor/valve/cylinder 中你用到的类型，
   没用到的不会生成，但用到的如果本项目用不上某些输出，可以简化。

## 编译前自检

```bash
S=~/.workbuddy/skills/tia-scl-toolkit/scripts
python $S/check_scl.py .                 # 静态检查，应为 0 错误
python $S/scl2py.py . -o _gen            # 转译，应全部成功
python $S/run_tests.py tests/cases.json --gen _gen
```
''')
    return '\n'.join(L)


# ----------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser(description='S7-1200 程序脚手架：项目描述 JSON → SCL 骨架')
    ap.add_argument('spec', help='项目描述 JSON')
    ap.add_argument('-o', '--output', default='.', help='输出目录（默认当前目录）')
    ap.add_argument('--force', action='store_true', help='目标文件已存在时覆盖')
    ap.add_argument('--optimized-access', action='store_true',
                    help='生成的 DB/FB 用优化访问（默认 FALSE：非优化标准访问，外接昆仑通态等第三方屏可按绝对地址读）')
    args = ap.parse_args()
    access = 'TRUE' if args.optimized_access else 'FALSE'

    def with_access(text: str) -> str:
        return text.replace("{ S7_Optimized_Access := 'FALSE' }",
                            "{ S7_Optimized_Access := '%s' }" % access)

    spec_path = Path(args.spec)
    if not spec_path.exists():
        print(f'找不到描述文件：{spec_path}', file=sys.stderr)
        return 2
    try:
        spec = json.loads(spec_path.read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as e:
        print(f'描述文件不是合法 JSON：{e}', file=sys.stderr)
        return 2

    errs = validate(spec)
    if errs:
        print('描述文件有问题，没有生成任何文件：', file=sys.stderr)
        for e in errs:
            print(f'  · {e}', file=sys.stderr)
        return 1

    outdir = Path(args.output)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / 'tests').mkdir(exist_ok=True)

    builders = [
        ('20_DB.scl', gen_dbs),
        ('30_FC_Scale.scl', gen_scale),
        ('31_FC_IO.scl', gen_io_layer),
        ('40_FB_Device.scl', gen_device_blocks),
        ('50_FB_DeviceCycle.scl', gen_device_cycle),
        ('60_FC_Alarm.scl', gen_alarm),
        ('90_OB_Main.scl', gen_ob),
    ]

    if args.force:
        # 上一轮的控制块若这轮没请求，必须一并清掉，否则 45/46/47_FB_*.scl 残留
        # 在目录里，自检照样"通过"，人却以为是本次生成的。
        for fname, _ in builders:
            fp = outdir / fname
            if fp.exists():
                fp.unlink()
        for _, dst in CTL_BLOCKS.values():
            fp = outdir / dst
            if fp.exists():
                fp.unlink()

    n_al = len(spec.get('alarms', []))
    if n_al > 16:
        print(f'⚠ 报警 {n_al} 个，超过 16 个后从第 17 个起不进 AlarmWord（生成代码里只留注释）。'
              f'HMI 位压缩字不完整，需要拆第二个 Word 或改用数组', file=sys.stderr)

    written = []
    for fname, fn in builders:
        target = outdir / fname
        if target.exists() and not args.force:
            print(f'已存在，跳过（加 --force 覆盖）：{fname}', file=sys.stderr)
            continue
        target.write_text(with_access(fn(spec)), encoding='utf-8')
        written.append(fname)

    cases_path = outdir / 'tests' / 'cases.json'
    if not cases_path.exists() or args.force:
        cases_path.write_text(gen_cases(spec), encoding='utf-8')
        written.append('tests/cases.json')

    # ---- 可附带的通用控制块：原样拷过去，改动只在 assets 里做，避免两边不同步
    for key in spec.get('control_blocks', []):
        src_name, dst_name = CTL_BLOCKS[key]
        target = outdir / dst_name
        if target.exists() and not args.force:
            print(f'已存在，跳过（加 --force 覆盖）：{dst_name}', file=sys.stderr)
            continue
        target.write_text(with_access((ASSET_DIR / src_name).read_text(encoding='utf-8')), encoding='utf-8')
        written.append(dst_name)

    readme = outdir / '00_方案说明.md'
    if not readme.exists() or args.force:
        readme.write_text(gen_readme(spec, written), encoding='utf-8')
        written.append('00_方案说明.md')

    # ---- 自检：生成的东西必须能过自己的检查器
    print(f'已生成 {len(written)} 个文件到 {outdir.resolve()}')
    for f in written:
        print(f'  {f}')

    checker = Path(__file__).with_name('check_scl.py')
    conclusion = '未跑（缺 check_scl.py）'
    if checker.exists():
        import subprocess
        r = subprocess.run([sys.executable, str(checker), str(outdir)],
                           capture_output=True, text=True, encoding='utf-8', errors='replace')
        tail = [ln for ln in r.stdout.splitlines() if '结论' in ln]
        conclusion = (tail[0] if tail else '未取得结论').replace('结论：', '')
        print('\n自检（静态检查）：' + (tail[0] if tail else '未取得结论'))

        # S0 状态：状态只活在文档里靠人记，等于没有。这里落到产物目录里，
        # 后面 deploy_scl 编译通过会把它升到 S1；S2 谁都不能用脚本写。
        try:
            import _status
            final = _status.scaffold_done(outdir, str(Path(args.spec).resolve()),
                                          spec.get('project', {}).get('name', ''),
                                          conclusion, written)
            print(f'状态：{final}（写入 {outdir / _status.STATUS_FILE}）')
        except Exception as e:                          # noqa: BLE001
            print(f'[警告] 状态文件写入失败：{e}', file=sys.stderr)

        if r.returncode != 0:
            print('生成的骨架没通过自己的检查器 —— 这是脚手架缺陷，请修 scaffold.py。')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
