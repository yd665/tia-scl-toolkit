# -*- coding: utf-8 -*-
"""SCL 工具链共用的「哪些目录/文件不算源码」规则。

为什么单独成模块
----------------
以前 scl2py.py 和 check_scl.py 各写一套，结果互相打架：

* ``scl2py``：``part.startswith('_')`` 一刀切，``_simrt``/``_dl``/``_cabx`` 这类
  真实目录整段被剔除，而且没有任何提示，只打一句「没有找到 .scl 文件」；
* ``check_scl``：只排 ``_bak*`` / ``bak*`` 前缀，且把被跳过的文件写进报告的 I4。

同一台机器上两个脚本给出不同答案，属于最难查的那类不一致。

规则只留这一份，改这里就是改全部。

两条硬约束
----------
1. 判据基于 **相对 root 的路径**，不看盘符和 root 之上的祖先目录。
   工程放在 ``F:\\_work\\proj`` 时，``_work`` 不该导致整个工程被排除。
2. 被排除的必须能数出来、报出来。见工程踩坑图谱
   「校验器给自己开绿灯：排除逻辑与差集比较会漏真数据」——
   只报通过/失败、不报跳过了多少，就是假通过。
"""

from __future__ import annotations

from pathlib import Path

# 明确的非源码目录（导出件、备份、产物、依赖缓存）
EXCLUDE_DIRS = {
    # TIA / 转码 / 导出产物
    'tia', 'scl_gbk', 'gbk', 'utf8', 'export', 'exports', 'xref', 'vci',
    # 备份
    'backup', 'bak', 'old', 'archive',
    # 依赖与工具缓存
    '__pycache__', '.git', 'node_modules', '.venv', 'venv', 'dist', 'build',
    # 工具脚本（工程目录里放 scripts/ tools/ 是常态，里面没有 SCL 块）
    'tools', 'scripts',
    # 下载 / 临时
    'downloads', 'temp', 'tmp',
}

# 按前缀排除的目录名。**不要**用单个 '_' 做前缀——那会把 _simrt、_dl、_cabx
# 这类真实工作目录一起吃掉，而且用户看不到任何提示（2026-12-13 审计 P0-1）。
EXCLUDE_PREFIXES = ('_bak', 'bak', '_gen', '_snapshots', '_archive', '.', '~')

# 明显不是 SCL 源的文件
EXCLUDE_FILES = {'xref.db', 'vci.db', 'xcrossref.db'}
XREF_PREFIX = 'xref'
# 文件名里带这些片段的一律不要（导出的 .bak / 编辑器残留 .tmp / 旧版 _bak）
EXCLUDE_NAME_PARTS = ('.bak', '.tmp', '_bak')


def _rel_parts(p: Path, root: Path) -> tuple[str, ...]:
    """取 p 相对 root 的路径段。p 不在 root 下时退回绝对路径段。"""
    try:
        return p.relative_to(root).parts
    except ValueError:
        try:
            return p.resolve().relative_to(root.resolve()).parts
        except (ValueError, OSError):
            return p.parts


def rel_name(p: Path, root: Path) -> str:
    """给人看的相对路径，用来打清单。"""
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def dir_name_reason(dirname: str) -> str | None:
    """只按 **目录名** 判（不看完整路径）。给 os.walk 剪枝用。

    lang_plan.py 走 os.walk，手上只有目录名字符串，拿不到 Path；
    规则必须能在这两种调用方式下给出同一个答案。
    """
    low = dirname.lower()
    if low in EXCLUDE_DIRS:
        return f'目录名 {dirname} 属于产物/备份/导出目录'
    for pre in EXCLUDE_PREFIXES:
        if low.startswith(pre):
            return f'目录名 {dirname} 以 {pre} 开头（备份或产物目录）'
    return None


def dir_reason(p: Path, root: Path) -> str | None:
    """目录段命中排除规则就返回理由（中文，可直接打给用户），否则 None。

    只判 **目录** 段（不含文件名本身），因为文件名另有文件规则。
    """
    for part in _rel_parts(p, root)[:-1]:
        why = dir_name_reason(part)
        if why:
            return why
    return None


def file_reason(p: Path) -> str | None:
    """文件名命中排除规则就返回理由，否则 None。"""
    name = p.name.lower()
    if name in EXCLUDE_FILES:
        return f'文件名 {p.name} 是 TIA 交叉引用库，不是源码'
    if name.startswith(XREF_PREFIX):
        return f'文件名 {p.name} 以 {XREF_PREFIX} 开头，是交叉引用导出'
    for part in EXCLUDE_NAME_PARTS:
        if part in name:
            return f'文件名 {p.name} 含 {part}，是备份或编辑器残留'
    return None


def excluded(p: Path, root: Path) -> str | None:
    """p 是否被排除。返回排除理由字符串，未排除返回 None。"""
    return dir_reason(p, root) or file_reason(p)


def iter_source(root: Path, suffixes: set[str], exclude: bool = True):
    """递归收源码文件，同时把被排除的**逐个记下**。

    返回 ``(kept, skipped)``：
      * ``kept``    —— ``list[Path]``，可用的源文件（已排序）
      * ``skipped`` —— ``list[tuple[str, str]]``，``(相对路径, 排除理由)``

    ``exclude=False`` 时不做任何目录/文件排除（逃生口，供 ``--no-exclude``）。
    调用方**必须**把 ``skipped`` 打出来或写进报告，否则等于又回到静默排除。
    """
    kept: list[Path] = []
    skipped: list[tuple[str, str]] = []
    low_suffix = {s.lower() for s in suffixes}

    for p in sorted(root.rglob('*')):
        if not p.is_file() or p.suffix.lower() not in low_suffix:
            continue
        if exclude:
            why = excluded(p, root)
            if why:
                skipped.append((rel_name(p, root), why))
                continue
        kept.append(p)

    return kept, skipped


def skip_report(skipped: list[tuple[str, str]], limit: int = 20) -> list[str]:
    """把 skipped 转成若干行可直接打印的提示。空清单返回空列表。"""
    if not skipped:
        return []
    lines = [f'{len(skipped)} 个源文件因目录规则被跳过：']
    for rel, why in skipped[:limit]:
        lines.append(f'  {rel}  —— {why}')
    if len(skipped) > limit:
        lines.append(f'  …等 {len(skipped)} 个')
    lines.append('  若其中有需要处理的，把它移出产物/备份目录，或加 --no-exclude 强制包含。')
    return lines
