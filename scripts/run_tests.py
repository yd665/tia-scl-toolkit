#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SCL 表驱动测试运行器  v1.0

用 JSON 描述测试用例，运行 scl2py 转译出的块，输出文本报告与 JUnit XML。
写测试不需要会 Python——这是这个工具存在的全部理由。

用例文件格式
------------
{
  "block": "FB_PI",              // 必填：被测块名（对应 SCL_FB_PI 类）
  "dt": 0.1,                     // 可选：扫描周期，默认 0.1s
  "io": {"I1.4": true},          // 可选：过程映像初值
  "cases": [
    {
      "name": "未使能时输出压到下限",
      "inputs": {"Enable": false, "SP": 50, "PV": 40, "Kp": 2, "Ti": 0,
                 "Ts": 0.1, "OutMin": 0, "OutMax": 100},
      "cycles": 1,               // 可选：连续执行几个周期（默认 1）
      "expect": {"Out": 0.0},    // 期望输出
      "tolerance": 1e-6          // 可选：浮点容差，默认 1e-6
    },
    {
      "name": "输入序列：先启动再超时",
      "seq": [                    // seq 与 inputs 二选一
        {"inputs": {"IN": true},  "expect": {"Q": false}},
        {"inputs": {"IN": true},  "expect": {"Q": false}},
        {"inputs": {"IN": true},  "expect": {"Q": true}}
      ]
    }
  ]
}

用法
----
    python run_tests.py cases.json --gen _gen --junit report.xml
    python run_tests.py cases/ --gen _gen

退出码：0 全部通过；1 有失败；2 无法运行
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

DEFAULT_TOL = 1e-6


# ============================================================ 工具

def load_module(gen_dir: Path):
    """导入 scl2py 生成的模块。"""
    target = gen_dir / 'scl_generated.py'
    if not target.exists():
        raise FileNotFoundError(
            f'找不到 {target}\n请先运行：python scl2py.py <源码目录> -o {gen_dir}')

    spec = importlib.util.spec_from_file_location('scl_generated', target)
    mod = importlib.util.module_from_spec(spec)
    sys.modules['scl_generated'] = mod
    spec.loader.exec_module(mod)
    return mod


def apply_io(mod, io_spec: dict) -> None:
    """把 {"I1.4": true, "IW96": 16589} 写进过程映像。"""
    io = getattr(mod, 'IO', None)
    if io is None:
        return

    for addr, value in io_spec.items():
        a = addr.strip().upper().lstrip('%')
        # 位地址 I1.4 / Q0.7
        if '.' in a:
            area_bit = a.split('.')
            area = area_bit[0][0]
            byte = int(area_bit[0][1:])
            bit = int(area_bit[1])
            io.set_bit(area, byte, bit, bool(value))
        else:
            # 字地址 IW96 / MW100
            area = a[0]
            size = a[1] if len(a) > 1 and a[1].isalpha() else ''
            num = int(a[len(area) + len(size):])
            io.set_word(area, size, num, int(value))


def close(a, b, tol) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol
    return a == b


# ============================================================ 执行

def as_out(got):
    """FC 的 execute 直接返回标量（return self._ret），统一包成 {输出名: 值}。

    不包的话 `key not in got` 会对 float 抛 TypeError，
    用例想断言 FC 返回值（expect: {"_ret": 4.0}）根本写不了。
    """
    return got if isinstance(got, dict) else {'_ret': got}


def run_case(mod, block_cls, case: dict, default_dt: float) -> tuple[bool, str]:
    """执行一个用例，返回 (是否通过, 失败说明)。"""
    tol = case.get('tolerance', DEFAULT_TOL)

    if 'seq' in case:
        # 序列模式：每个周期给一组输入、验一次输出
        inst = block_cls()
        inst._dt = default_dt
        for idx, step in enumerate(case['seq'], 1):
            got = as_out(inst.execute(**step.get('inputs', {})))
            for key, want in step.get('expect', {}).items():
                if key not in got:
                    return False, f'第 {idx} 周期：块没有输出 {key}（可用：{list(got)}）'
                if not close(got[key], want, tol):
                    return False, (f'第 {idx} 周期 {key}：期望 {want!r}，'
                                   f'实际 {got[key]!r}')
        return True, ''

    # 单点模式：可选连跑 N 个周期
    inst = block_cls()
    inst._dt = default_dt
    cycles = max(1, int(case.get('cycles', 1)))
    got = {}
    for _ in range(cycles):
        got = as_out(inst.execute(**case.get('inputs', {})))

    for key, want in case.get('expect', {}).items():
        if key not in got:
            return False, f'块没有输出 {key}（可用：{list(got)}）'
        if not close(got[key], want, tol):
            return False, f'{key}：期望 {want!r}，实际 {got[key]!r}'

    return True, ''


def run_file(mod, path: Path) -> list[dict]:
    """跑一个用例文件，返回结果列表。"""
    spec = json.loads(path.read_text(encoding='utf-8-sig'))
    block = spec.get('block')
    if not block:
        raise ValueError(f'{path.name}: 缺少 "block" 字段')

    cls_name = f'SCL_{block}'
    block_cls = getattr(mod, cls_name, None)
    if block_cls is None:
        avail = [n[4:] for n in dir(mod) if n.startswith('SCL_')]
        raise ValueError(f'{path.name}: 找不到块 {block}（已转译：{avail}）')

    default_dt = float(spec.get('dt', 0.1))
    results = []

    for case in spec.get('cases', []):
        name = case.get('name') or '未命名用例'

        # 每个用例重置过程映像和全局 DB，避免用例之间互相污染
        # （只 reset 过程映像不够：g_DB_* 是模块级单例，状态会跨用例残留）
        io = getattr(mod, 'IO', None)
        if io is not None:
            io.reset()
        reset = getattr(mod, '_reset_globals', None)
        if reset is not None:
            reset()
        apply_io(mod, case.get('io', spec.get('io', {})))

        try:
            passed, detail = run_case(mod, block_cls, case, default_dt)
        except Exception as e:                          # noqa: BLE001
            passed, detail = False, f'执行异常：{type(e).__name__}: {e}'

        results.append({
            'file': path.name,
            'block': block,
            'name': name,
            'passed': passed,
            'detail': detail,
        })

    return results


# ============================================================ 报告

def report_text(all_results: list[dict], coverage: dict | None = None) -> int:
    total = len(all_results)
    passed = sum(1 for r in all_results if r['passed'])
    failed = total - passed

    print('=' * 74)
    print(f'SCL 单元测试报告    共 {total} 个用例')
    print('=' * 74)

    cur_file = None
    for r in all_results:
        if r['file'] != cur_file:
            cur_file = r['file']
            print(f'\n{cur_file}   [{r["block"]}]')
        mark = 'PASS' if r['passed'] else 'FAIL'
        print(f'  [{mark}] {r["name"]}')
        if not r['passed']:
            print(f'         {r["detail"]}')

    print('\n' + '=' * 74)
    print(f'结果：{passed} 通过 / {failed} 失败' + ('' if failed else '   ✓ 全部通过'))
    if coverage and coverage.get('skipped'):
        sk = coverage['skipped']
        print(f'覆盖度：本工程 {coverage.get("total", "?")} 个块，'
              f'转译 {coverage.get("transpiled", "?")} 个，跳过 {len(sk)} 个')
        print(f'注意：{len(sk)} 个块未参与测试'
              f'（{ "、".join(s.get("block", "?") for s in sk) }）')
        print('      「全部通过」只覆盖已转译的块，别读成全工程都测过')
    elif coverage is None:
        print('覆盖度：没有 coverage.json（该目录不是 scl2py 生成的？）'
              '——无法确认是否有块被跳过')
    print('=' * 74)
    return 0 if failed == 0 else 1


def report_junit(all_results: list[dict], out: Path,
                 coverage: dict | None = None) -> None:
    """输出 JUnit XML，可直接被 Jenkins / GitLab / GitHub Actions 消费。

    被跳过的块挂 <skipped> —— 伪装成 passed 的「跳过」是最坏的一种假绿。
    """
    suites = ET.Element('testsuites', name='SCL UnitTests')

    by_block: dict[str, list[dict]] = {}
    for r in all_results:
        by_block.setdefault(f'{r["file"]}::{r["block"]}', []).append(r)

    for key, items in by_block.items():
        fname, block = key.split('::', 1)
        suite = ET.SubElement(suites, 'testsuite', {
            'name': block,
            'tests': str(len(items)),
            'failures': str(sum(1 for i in items if not i['passed'])),
            'errors': '0',
            'skipped': '0',
            'file': fname,
        })
        for it in items:
            case = ET.SubElement(suite, 'testcase', {
                'classname': block,
                'name': it['name'],
            })
            if not it['passed']:
                fail = ET.SubElement(case, 'failure', {'message': it['detail']})
                fail.text = it['detail']

    skipped_blocks = (coverage or {}).get('skipped') or []
    if skipped_blocks:
        cov = ET.SubElement(suites, 'testsuite', {
            'name': 'coverage（未参与测试的块）',
            'tests': str(len(skipped_blocks)),
            'failures': '0',
            'errors': '0',
            'skipped': str(len(skipped_blocks)),
        })
        for s in skipped_blocks:
            name = s.get('block', '?') if isinstance(s, dict) else str(s)
            why = s.get('reason', '') if isinstance(s, dict) else ''
            case = ET.SubElement(cov, 'testcase', {
                'classname': 'coverage', 'name': name})
            ET.SubElement(case, 'skipped', {'message': why})

    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suites).write(out, encoding='utf-8', xml_declaration=True)
    print(f'JUnit 报告已写入 {out}')


# ============================================================ 入口

def main() -> int:
    ap = argparse.ArgumentParser(description='SCL 表驱动测试运行器')
    ap.add_argument('cases', help='用例文件或目录（.json）')
    ap.add_argument('--gen', default='_gen', help='scl2py 输出目录（默认 _gen）')
    ap.add_argument('--junit', metavar='FILE', help='输出 JUnit XML')
    args = ap.parse_args()

    root = Path(args.cases).expanduser().resolve()
    if not root.exists():
        print(f'用例路径不存在：{root}', file=sys.stderr)
        return 2

    files = [root] if root.is_file() else sorted(root.rglob('*.json'))
    if not files:
        print('没有找到 .json 用例文件', file=sys.stderr)
        return 2

    try:
        mod = load_module(Path(args.gen).expanduser().resolve())
    except Exception as e:                              # noqa: BLE001
        print(f'无法加载转译模块：{e}', file=sys.stderr)
        return 2

    # scl2py 把覆盖度写在产物旁边的 coverage.json；读不到就明说读不到，
    # 而不是默认「全部测过了」。
    coverage = None
    cov_path = Path(args.gen).expanduser().resolve() / 'coverage.json'
    if cov_path.exists():
        try:
            coverage = json.loads(cov_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as e:
            print(f'覆盖度文件损坏：{cov_path}（{e}）', file=sys.stderr)
    else:
        print(f'[提示] 没有 {cov_path.name}：无法确认哪些块被跳过（可能是旧产物）',
              file=sys.stderr)

    all_results: list[dict] = []
    for f in files:
        try:
            all_results.extend(run_file(mod, f))
        except Exception as e:                          # noqa: BLE001
            print(f'[{f.name}] 无法运行：{e}', file=sys.stderr)
            all_results.append({
                'file': f.name, 'block': '-', 'name': '文件加载',
                'passed': False, 'detail': str(e),
            })

    code = report_text(all_results, coverage)
    if args.junit:
        report_junit(all_results, Path(args.junit), coverage)
    return code


if __name__ == '__main__':
    sys.exit(main())
