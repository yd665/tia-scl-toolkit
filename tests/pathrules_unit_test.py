# -*- coding: utf-8 -*-
"""_pathrules 哨兵：正反成对，防「排除逻辑把真数据也排掉」。

背景（2026-12-13 审计）：``scl2py.py`` 曾用 ``part.startswith('_')`` 一刀切，
把 ``_simrt`` / ``_dl`` / ``_cabx`` 这类真实工作目录整段排除，而且失败时只打
一句「没有找到 .scl 文件」——用户会去查文件在不在，方向全错。
同一技能里的 ``check_scl.py`` 却是另一套规则（只排 ``_bak*``），且会把跳过的
文件列进报告。两个脚本对同一个目录给出不同答案。

哨兵按「正反成对 → 按位置各测 → 按形态各测」三层写：
  * 该排除的必须排除，并且**说得出理由**；
  * 不该排除的必须收下（旧实现正是在这一侧出错）；
  * 理由要能落到具体目录名，不是一句「被排除」。

跑法：``python tests/pathrules_unit_test.py``
退出码：0 全通过 / 1 有失败。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / 'scripts'))
import _pathrules as pr  # noqa: E402


# (相对路径, 应被排除吗, 理由里应出现的关键词)
CASES = [
    # ---- 正例：不该排除的必须收下（旧 startswith('_') 在这里全错）
    ('20_DB.scl',                 False, None),
    ('_simrt/20_DB.scl',          False, None),
    ('_dl/20_DB.scl',             False, None),
    ('_cabx/20_DB.scl',           False, None),
    ('_tmp_chm/20_DB.scl',        False, None),
    ('_path_backup/20_DB.scl',    False, None),
    ('_lnk_backup/20_DB.scl',     False, None),
    ('_sia_run/20_DB.scl',        False, None),
    ('_skill核查_tia-scl/20_DB.scl', False, None),
    ('子目录/深层/20_DB.scl',      False, None),

    # ---- 反例：真产物/备份目录必须排除，且理由要指向目录名
    ('_bak/20_DB.scl',            True,  '_bak'),
    ('_bak_2024/20_DB.scl',       True,  '_bak'),
    ('bak_old/20_DB.scl',         True,  'bak'),
    ('_gen/20_DB.scl',            True,  '_gen'),
    ('_snapshots/20_DB.scl',      True,  '_snapshots'),
    ('scl_gbk/20_DB.scl',         True,  'scl_gbk'),
    ('tia/20_DB.scl',             True,  'tia'),
    ('export/20_DB.scl',          True,  'export'),
    ('__pycache__/20_DB.scl',     True,  '__pycache__'),
    ('tools/20_DB.scl',           True,  'tools'),
    ('scripts/20_DB.scl',         True,  'scripts'),
    ('downloads/20_DB.scl',       True,  'downloads'),
    ('.hidden/20_DB.scl',         True,  '.'),
    ('~tmp/20_DB.scl',            True,  '~'),
    # 嵌套：排除目录在下层也要命中
    ('规范版/_bak/20_DB.scl',      True,  '_bak'),
    ('a/b/_gen/c/20_DB.scl',      True,  '_gen'),
]


# 文件名规则单独测（这些后缀进不了 iter_source 的 .scl 过滤，但 file_reason 要判对）
FILE_CASES = [
    ('20_DB.scl',        None),
    ('20_DB.scl.bak',    '.bak'),
    ('20_DB.scl.tmp',    '.tmp'),
    ('20_DB_bak.scl',    '_bak'),
    ('xref_export.db',   'xref'),
    ('vci.db',           'vci'),
]


def build_tree(base: Path, rels) -> None:
    for rel in rels:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('FUNCTION_BLOCK "X"\nBEGIN\nEND_FUNCTION_BLOCK\n', encoding='utf-8')


def main() -> int:
    fails: list[str] = []
    checks = 0

    with tempfile.TemporaryDirectory(prefix='pathrules_') as td:
        root = Path(td) / 'proj'
        root.mkdir()
        rels = [c[0] for c in CASES]
        build_tree(root, rels)

        # ---- 第一层：逐条判据（正反成对）
        for rel, want_excluded, kw in CASES:
            checks += 1
            why = pr.excluded(root / rel, root)
            got = why is not None
            if got != want_excluded:
                fails.append(
                    f'{rel}: 期望{"排除" if want_excluded else "保留"}，'
                    f'实际{"排除" if got else "保留"}（理由={why!r}）')
            elif want_excluded and kw and kw.lower() not in (why or '').lower():
                fails.append(f'{rel}: 理由里没有关键词 {kw!r}，实际={why!r}')

        # ---- 第二层：root 之上的祖先目录名不该影响判断
        # 工程放在 C:\...\Temp\tmpXXXX\_parent_dir\proj 这类路径下时，
        # 祖先里的 temp / 下划线目录与「这份源码要不要检查」无关。
        nested_root = Path(td) / '_parent_dir' / 'proj'
        nested_root.mkdir(parents=True)
        build_tree(nested_root, ['20_DB.scl'])
        checks += 1
        if pr.excluded(nested_root / '20_DB.scl', nested_root) is not None:
            fails.append('祖先目录 _parent_dir 导致文件被排除——判据必须只看相对 root 的路径')

        # ---- 第三层：守恒。kept + skipped 必须等于磁盘上的 .scl 总数
        kept, skipped = pr.iter_source(root, {'.scl'})
        on_disk = sorted(p for p in root.rglob('*.scl') if p.is_file())
        checks += 1
        if len(kept) + len(skipped) != len(on_disk):
            fails.append(
                f'守恒失败：kept {len(kept)} + skipped {len(skipped)} '
                f'!= 磁盘 {len(on_disk)} 个 .scl')
        want_excluded_n = sum(1 for c in CASES if c[1])
        checks += 1
        if len(skipped) != want_excluded_n:
            fails.append(
                f'skipped 数量 {len(skipped)} != 期望 {want_excluded_n}')

        # ---- 第四层：--no-exclude 逃生口必须真的全收
        kept_all, skipped_all = pr.iter_source(root, {'.scl'}, exclude=False)
        checks += 1
        if skipped_all or len(kept_all) != len(on_disk):
            fails.append(
                f'--no-exclude 未全收：kept {len(kept_all)} / '
                f'skipped {len(skipped_all)} / 磁盘 {len(on_disk)}')

        # ---- 第五层：清单文案必须带上数量与理由，别只给一行「已跳过」
        report = pr.skip_report(skipped)
        checks += 1
        if not report or str(len(skipped)) not in report[0]:
            fails.append(f'skip_report 开头没带数量：{report[:1]}')
        checks += 1
        if not any('_bak' in line for line in report):
            fails.append('skip_report 没有体现具体目录名，用户无法定位该改哪个目录')

        # ---- 第六层：文件名规则（后缀不是 .scl 的也要判对）
        for name, kw in FILE_CASES:
            checks += 1
            why = pr.file_reason(Path('/x') / name)
            if kw is None:
                if why is not None:
                    fails.append(f'文件名 {name} 不该被排除，实际={why!r}')
            elif why is None or kw.lower() not in why.lower():
                fails.append(f'文件名 {name} 应命中 {kw!r}，实际={why!r}')

        # ---- 第七层：跨工具一致性。lang_plan 走 os.walk + dir_name_reason，
        # check_scl / scl2py 走 iter_source + excluded。两条路径必须给出同一批文件，
        # 否则「统一规则」只是文档里的一句话。
        import os
        walk_kept = set()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if pr.dir_name_reason(d) is None]
            for fn in filenames:
                low = fn.lower()
                if not low.endswith('.scl'):
                    continue
                if any(p in low for p in pr.EXCLUDE_NAME_PARTS + (pr.XREF_PREFIX,)):
                    continue
                walk_kept.add(Path(dirpath) / fn)
        checks += 1
        if walk_kept != set(kept):
            only_walk = sorted(str(p.relative_to(root)) for p in walk_kept - set(kept))
            only_iter = sorted(str(p.relative_to(root)) for p in set(kept) - walk_kept)
            fails.append(
                f'两种扫描方式结果不一致：仅 os.walk 有 {only_walk}，'
                f'仅 iter_source 有 {only_iter}')

    total = checks
    if fails:
        print(f'失败 {len(fails)} / {total}')
        for f in fails:
            print(f'  [FAIL] {f}')
        return 1

    print(f'全部通过 {total}/{total}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
