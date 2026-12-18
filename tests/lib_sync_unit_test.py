#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""组件库与模板同步的离线单测（不碰技能自带的 assets/，全部在临时目录里跑）。

覆盖：
  1. 干净状态 check 通过；
  2. 副本被改 → check 报「与模板不一致」；
  3. 模板被改 → check 报「与模板不一致」；
  4. sync 能把两种漂移都修回去，且修完后 check 通过；
  5. library.json 哈希与副本不一致 → check 报哈希问题；
  6. 副本缺失 → check 报缺失。

Run:  python tests/lib_sync_unit_test.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))

import lib_search  # noqa: E402


def _sandbox(tmp: Path) -> None:
    """把 assets/ 复制到临时目录并把模块路径指过去。"""
    shutil.copytree(SKILL / "assets", tmp / "assets")
    lib_search.TEMPLATE_DIR = tmp / "assets"
    lib_search.ASSETS_DIR = tmp / "assets" / "blocks"
    lib_search.LIB_JSON = lib_search.ASSETS_DIR / "library.json"


def main() -> int:
    results = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  —— {detail}" if detail and not ok else ""))

    with tempfile.TemporaryDirectory(prefix="tiascl_libsync_") as td:
        tmp = Path(td)
        _sandbox(tmp)
        blk = lib_search.ASSETS_DIR / "FB_PID.scl"
        tpl = lib_search.TEMPLATE_DIR / "template_pid.scl"

        # 1 干净
        problems = lib_search.verify_template_sync() + lib_search.verify_hashes(lib_search.load_library(False))
        check("干净状态无问题", problems == [], str(problems))

        # 2 副本被改
        original = blk.read_bytes()
        blk.write_bytes(original + b"\n// drift in copy\n")
        drift = lib_search.verify_template_sync()
        check("副本被改能报出来", any("FB_PID.scl" in p and "不一致" in p for p in drift), str(drift))
        check("副本被改后哈希也报", any("SHA256" in p for p in lib_search.verify_hashes(lib_search.load_library(False))))

        # 4a sync 修复副本漂移
        copied = lib_search.sync_from_templates()
        check("sync 修复副本漂移", any("FB_PID.scl" in c for c in copied), str(copied))
        check("sync 后字节一致", blk.read_bytes() == tpl.read_bytes())
        lib_search.rebuild()
        check("sync+rebuild 后无问题",
              lib_search.verify_template_sync() + lib_search.verify_hashes(lib_search.load_library(False)) == [])

        # 3 模板被改
        tpl_original = tpl.read_bytes()
        tpl.write_bytes(tpl_original + b"\n// drift in template\n")
        drift = lib_search.verify_template_sync()
        check("模板被改能报出来", any("FB_PID.scl" in p and "不一致" in p for p in drift), str(drift))

        # 4b sync 把模板改动带到副本
        copied = lib_search.sync_from_templates()
        check("sync 把模板改动同步到副本", any("FB_PID.scl" in c for c in copied), str(copied))
        check("同步后字节一致", blk.read_bytes() == tpl.read_bytes())
        tpl.write_bytes(tpl_original)
        lib_search.sync_from_templates()
        lib_search.rebuild()

        # 6 副本缺失
        blk.unlink()
        drift = lib_search.verify_template_sync()
        check("副本缺失能报出来", any("副本缺失" in p for p in drift), str(drift))
        lib_search.sync_from_templates()
        check("sync 能补回缺失副本", blk.exists() and blk.read_bytes() == tpl.read_bytes())
        lib_search.rebuild()

        # 5 library.json 记录被改（哈希与副本不符）
        import json
        lib = json.loads(lib_search.LIB_JSON.read_text(encoding="utf-8"))
        for e in lib["entries"]:
            if e["file"] == "FB_PID.scl":
                e["sha256"] = "0" * 64
        lib_search.LIB_JSON.write_text(json.dumps(lib, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        problems = lib_search.verify_hashes(lib_search.load_library(False))
        check("library.json 哈希不符能报出来", any("SHA256" in p for p in problems), str(problems))

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n结果：{len(results) - len(failed)} 通过 / {len(failed)} 失败")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
