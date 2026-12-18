# -*- coding: utf-8 -*-
"""TIA Portal 版本解析（与 online_openness.ps1 / lad_import.ps1 的 Resolve-TiaApi 同源）。

为什么要有这个模块：SimaticML 文档头的 `<Engineering version="Vxx" />` 决定了导入窗口
（V19+ 只收 V(api-3)..V(api)；V18 及以下要求 API 版本 >= 文件版本）。写死成某一版，
换台机器就会被自己的导入窗口拒收（实测：V19 文件在 V15/V18 上退出码 5）。

硬规则：**不写死本机版本**。优先级：
1. 调用方显式给的版本（`--version Vxx`）；
2. 环境变量 `TIA_OPENNESS_ROOT` 指向的 Portal；
3. `D:\\Siemens\\Automation` / `C:\\Program Files\\Siemens\\Automation` 下带 `PublicAPI`
   的最高 `Portal V*` 目录。

探测不到就抛错，**不静默退回任何默认版本** —— 静默默认等于把「这台机器装的是 V19」
当成技能边界。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

BASES = (r"D:\Siemens\Automation", r"C:\Program Files\Siemens\Automation")

_PORTAL_DIR_RE = re.compile(r"^Portal\s+V(\d+)$", re.I)
_PORTAL_IN_PATH_RE = re.compile(r"Portal\s+V(\d+)", re.I)
_API_DIR_RE = re.compile(r"^V(\d+)")
_VERSION_TEXT_RE = re.compile(r"^V?(\d{1,2})(?:\.\d{1,2})?$", re.I)


def _api_version(root: Path) -> int | None:
    """从 <root>/PublicAPI 下带 Siemens.Engineering.dll 的最高 V* 目录取号。"""
    pub = root / "PublicAPI"
    if not pub.is_dir():
        return None
    best = None
    try:
        children = list(pub.iterdir())
    except OSError:
        return None
    for d in children:
        if not d.is_dir():
            continue
        m = _API_DIR_RE.match(d.name)
        if not m:
            continue
        if not (d / "Siemens.Engineering.dll").exists():
            continue
        n = int(m.group(1))
        if best is None or n > best:
            best = n
    return best


def _version_from_root(root: Path) -> int | None:
    m = _PORTAL_IN_PATH_RE.search(str(root))
    if m:
        return int(m.group(1))
    return _api_version(root)


def detect_portal_version() -> int | None:
    """返回本机已装 TIA Portal 的最高版本号；探测不到返回 None。"""
    env = os.environ.get("TIA_OPENNESS_ROOT")
    if env:
        p = Path(env)
        if (p / "PublicAPI").is_dir():
            v = _version_from_root(p)
            if v is not None:
                return v
    best = None
    for base in BASES:
        bp = Path(base)
        if not bp.is_dir():
            continue
        try:
            children = list(bp.iterdir())
        except OSError:
            continue
        for d in children:
            if not d.is_dir():
                continue
            m = _PORTAL_DIR_RE.match(d.name)
            if not m:
                continue
            if not (d / "PublicAPI").is_dir():
                continue
            n = int(m.group(1))
            if best is None or n > best:
                best = n
    return best


def normalize_version(text) -> int:
    """把 'V19' / '19' / 'v19.1' 归一成整数 19；不合法抛 ValueError。"""
    m = _VERSION_TEXT_RE.match(str(text).strip())
    if not m:
        raise ValueError(f"版本号不合法：{text!r}（应形如 V19 / 19）")
    n = int(m.group(1))
    if n < 10:
        raise ValueError(f"版本号不合法：{text!r}（TIA Portal 主版本应 >= 10）")
    return n


def resolve_engineering_version(explicit=None) -> int:
    """解析 SimaticML 头该写哪个版本。

    explicit 非空 → 用它；否则探测本机；探测不到抛 RuntimeError（调用方须转成可读报错）。
    """
    if explicit not in (None, ""):
        return normalize_version(explicit)
    v = detect_portal_version()
    if v is None:
        raise RuntimeError(
            "探测不到本机 TIA Portal 版本（未找到 D:\\Siemens\\Automation 或 "
            "C:\\Program Files\\Siemens\\Automation 下的 Portal V*，TIA_OPENNESS_ROOT 也没设）。\n"
            "SimaticML 的 <Engineering version> 不能写死，请显式指定目标版本：--version V19"
        )
    return v
