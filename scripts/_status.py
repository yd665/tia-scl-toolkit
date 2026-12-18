# -*- coding: utf-8 -*-
"""_status.py -- 工程状态（S0/S1/S2）的读写。

为什么要有这个文件：状态原本只活在外部规范文档里，靠人记。机器能判的只有两级——
「脚手架生成并通过静态自检」和「TIA 编译器受理（errors=0）」。第三级「现场验证」
必须有人在 PLCSIM 或真机上跑过才算，**脚本永远不写 S2**，这是唯一必须由人签的一级。

状态只升不降：脚手架在已有 S1 的目录上重跑，不会被写成 S0。
"""
import re
from datetime import datetime
from pathlib import Path

STATUS_FILE = '状态.md'

LEVELS = {'S0': 0, 'S1': 1, 'S2': 2}
LEVEL_TEXT = {
    'S0': 'S0 草稿',
    'S1': 'S1 编译器受理',
    'S2': 'S2 现场验证',
}

HEADER = """# 工程状态

> 本文件由脚本自动维护。**S2 只能由人改**——脚本不写 S2，也不许别的脚本替人签这一级。

| 级别 | 含义 | 谁写 |
|---|---|---|
| S0 草稿 | 脚手架生成、静态自检跑过，尚未被 TIA 编译器受理 | `scaffold.py` 自动 |
| S1 编译器受理 | TIA 编译 `errors=0` | `deploy_scl.py` 自动 |
| S2 现场验证 | PLCSIM 或真机跑过，附 `G3记录.md` | **人工**，脚本只读不写 |
"""


def _parse(text: str):
    m = re.search(r'当前状态：\*\*(S[012])', text)
    level = m.group(1) if m else 'S0'
    ev = []
    in_ev = False
    for line in text.splitlines():
        if line.strip().startswith('## 变更记录'):
            in_ev = True
            continue
        if in_ev and line.startswith('- '):
            ev.append(line)
    return level, ev


def read_level(outdir: Path) -> str:
    p = Path(outdir) / STATUS_FILE
    if not p.exists():
        return ''
    try:
        lvl, _ = _parse(p.read_text(encoding='utf-8'))
        return lvl
    except OSError:
        return ''


def update(outdir: Path, level: str, event: str, force_level: bool = False):
    """写入/升级状态，并追加一条变更记录。

    level 是本次事件能达到的级别；实际写到文件里的级别取「已有」与「本次」的较高者，
    除非 force_level=True（目前只有人工才能触发，脚本不传）。
    """
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / STATUS_FILE
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    if p.exists():
        try:
            old_text = p.read_text(encoding='utf-8')
        except OSError:
            old_text = ''
        cur, events = _parse(old_text)
    else:
        cur, events = '', []

    if not cur:
        cur = 'S0'
    final = level if force_level else (
        level if LEVELS.get(level, 0) > LEVELS.get(cur, 0) else cur)
    if final == 'S2' and not force_level:
        final = cur                                   # 脚本无权升 S2

    events.append(f'- {now} {event}')
    body = [HEADER, '', f'当前状态：**{LEVEL_TEXT.get(final, final)}**']
    note = ''
    if LEVELS.get(level, 0) < LEVELS.get(cur, 0):
        note = (f'（本次事件只到 {LEVEL_TEXT.get(level, level)}，'
                f'但已有更高级别 {LEVEL_TEXT.get(cur, cur)}，状态不降级）')
        body.append(f'注：{note}')
    body.append('')
    body.append('## 变更记录')
    body.append('')
    body.extend(events)
    body.append('')
    if final in ('S0', 'S1'):
        body.append('> 下一步：' + ('在 TIA 里编译，`errors=0` 后由 `deploy_scl.py` 自动升到 S1'
                                   if final == 'S0'
                                   else '在 PLCSIM 或真机上跑测试，人工附 `G3记录.md` 后改 S2'))
        body.append('')
    p.write_text('\n'.join(body), encoding='utf-8')
    return final


def scaffold_done(outdir: Path, spec_path: str, spec_name: str,
                  conclusion: str, files: list[str]):
    return update(
        outdir, 'S0',
        f'scaffold 生成：{spec_name}（spec={spec_path}），{len(files)} 个文件；'
        f'静态自检 {conclusion}')


def compile_ok(outdir: Path, project: str, errors: int, warnings: int,
               report_dir: str, snapshot: str, hw_warn: int = 0):
    note = (f'；硬件点不存在={hw_warn} 条（编译受理不等于点在真机上存在）'
            if hw_warn else '')
    return update(
        outdir, 'S1',
        f'TIA 编译：errors={errors} warnings={warnings}{note}；工程={project}；'
        f'报告={report_dir or "未落盘"}；快照={snapshot or "无"}')
