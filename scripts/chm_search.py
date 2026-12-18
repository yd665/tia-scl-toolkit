#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHM 手册检索器 —— 把 Siemens 的 .chm 手册变成可命令行查询的参考书。

为什么需要它：西门子手册动辄 300+ 页、十几万字，靠逐页翻是翻不完的，
而真正要查的往往只是"CONCAT 的参数是什么""整数除法怎么处理"这种一句话。

用法
----
    # 抽取（首次会自动解包到缓存目录）
    python chm_search.py extract "<手册>.chm"

    # 全文检索：列出命中页 + 片段
    python chm_search.py search "<手册>.chm" 整数除法
    python chm_search.py search "<手册>.chm" CONCAT REAL

    # 看某一页全文（按序号或页名片段）
    python chm_search.py show "<手册>.chm" 12
    python chm_search.py show "<手册>.chm" 两整数相除

    # 列目录
    python chm_search.py toc "<手册>.chm"

说明
----
只依赖 Windows 自带的 hh.exe（-decompile），不需要装 7-Zip。
解出的页面多为 GBK 编码，脚本会自动探测 GBK / GB18030 / UTF-8。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import os
import re
import shutil
import subprocess
import sys
import time

CACHE_ROOT = os.path.join(os.path.expanduser('~'), '.workbuddy', 'skill_cache', 'chm')


# ------------------------------------------------------------------ 解包
def _safe_name(path: str) -> str:
    h = hashlib.md5(os.path.abspath(path).encode('utf-8')).hexdigest()[:8]
    base = os.path.splitext(os.path.basename(path))[0]
    base = re.sub(r'[^\w\u4e00-\u9fff]+', '_', base)[:40]
    return f'{base}_{h}'


def decompile(chm: str, force: bool = False) -> str:
    """解包 CHM，返回解包目录。按 路径+大小+时间 做缓存键。"""
    chm = os.path.abspath(chm)
    if not os.path.isfile(chm):
        sys.exit(f'找不到 CHM 文件：{chm}')

    st = os.stat(chm)
    key = f'{_safe_name(chm)}_{st.st_size}_{int(st.st_mtime)}'
    out = os.path.join(CACHE_ROOT, key)

    marker = os.path.join(out, '.ok')
    if os.path.isfile(marker) and not force:
        return out

    if os.path.isdir(out):
        shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)

    hh = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'hh.exe')
    if not os.path.isfile(hh):
        sys.exit('本机没有 hh.exe，无法解包 CHM（非 Windows 环境请先用 7z 手动解包）')

    # hh.exe -decompile <目标目录> <源文件>
    # 注意：hh.exe 是 GUI 程序，-decompile 是批处理模式，退出码不可靠，
    # 所以用"数文件数量是否稳定"来判断完成，而不是看返回值。
    subprocess.run([hh, '-decompile', out, chm],
                   check=False,
                   stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)

    prev = -1
    for _ in range(40):                     # 最多等 20s
        n = sum(len(f) for _, _, f in os.walk(out))
        if n and n == prev:
            break
        prev = n
        time.sleep(0.5)

    pages = [p for p in _iter_pages(out)]
    if not pages:
        sys.exit(f'解包后没有找到 .htm 页面，可能不是有效的 CHM：{chm}')

    with open(marker, 'w', encoding='utf-8') as f:
        f.write(f'{len(pages)}\n')
    return out


# ------------------------------------------------------------------ 取文本
def _decode(raw: bytes) -> str:
    for enc in ('utf-8-sig', 'gb18030', 'gbk', 'utf-16'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('gb18030', errors='replace')


def _iter_pages(root: str):
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if fn.lower().endswith(('.htm', '.html')):
                yield os.path.join(dirpath, fn)


def page_text(path: str) -> str:
    """把一页 HTML 变成纯文本。表格按行拆，尽量保留可读性。"""
    raw = open(path, 'rb').read()
    t = _decode(raw)
    t = re.sub(r'<(script|style)\b.*?</\1>', ' ', t, flags=re.S | re.I)
    t = re.sub(r'<br\s*/?>', '\n', t, flags=re.I)
    t = re.sub(r'</(p|div|h[1-6]|li|tr|table)\s*>', '\n', t, flags=re.I)
    t = re.sub(r'</t[dh]\s*>', ' | ', t, flags=re.I)
    t = re.sub(r'<[^>]+>', ' ', t)
    t = html.unescape(t)
    t = t.replace('\u00a0', ' ')

    lines = []
    t = t.replace('\r\n', '\n').replace('\r', '\n')
    for line in t.split('\n'):
        # 先清所有空白（含 \r、\t、全角空格），再削掉表格竖线残留。
        # 早先只 strip(' |') 漏了 \r，导致整页被切成"看起来是空行"的行，
        # 标题和检索片段全是空的。
        line = re.sub(r'[ \t\u3000]+', ' ', line).strip()
        line = line.strip('|').strip()
        if line:
            lines.append(line)

    # 去掉整页重复的导航（"参见:"之类不会重复，但标题行会重复两次）
    if len(lines) >= 2 and lines[0] == lines[1]:
        lines.pop(0)
    return '\n'.join(lines)


def page_title(path: str) -> str:
    t = page_text(path).split('\n')
    return t[0] if t else os.path.basename(path)


# ------------------------------------------------------------------ 检索
def build_index(root: str) -> list[dict]:
    pages = []
    for p in sorted(_iter_pages(root)):
        rel = os.path.relpath(p, root).replace('\\', '/')
        try:
            text = page_text(p)
        except Exception:                   # noqa: BLE001
            continue
        if not text.strip():
            continue
        pages.append({'path': p, 'rel': rel, 'title': page_title(p), 'text': text})
    return pages


def cmd_search(root: str, keywords: list[str], limit: int, context: int) -> None:
    pages = build_index(root)
    pats = [re.compile(re.escape(k), re.I) for k in keywords]

    hits = []
    for pg in pages:
        # 多关键词要求全部命中（AND），这样 "CONCAT REAL" 能收敛
        counts = [len(p.findall(pg['text'])) for p in pats]
        if all(c > 0 for c in counts):
            hits.append((sum(counts), pg, counts))

    if not hits:
        print(f'没有页面同时命中 {keywords}。试试只搜一个词，或用 toc 看目录。')
        return

    hits.sort(key=lambda x: -x[0])
    print(f'命中 {len(hits)} 页（共 {len(pages)} 页），按相关度排序：\n')

    for rank, (score, pg, counts) in enumerate(hits[:limit], 1):
        detail = '  '.join(f'{k}×{c}' for k, c in zip(keywords, counts))
        print(f'[{rank}] {pg["rel"]}')
        print(f'    标题：{pg["title"]}    命中：{detail}')

        # 摘出第一处命中的上下文
        first = min(pats[0].search(pg['text']), *(p.search(pg['text']) for p in pats),
                    key=lambda m: m.start())
        lines = pg['text'].split('\n')
        upto = pg['text'][:first.start()].count('\n')
        lo, hi = max(0, upto - context), min(len(lines), upto + context + 1)
        for line in lines[lo:hi]:
            mark = '>' if line is lines[upto] else ' '
            print(f'    {mark} {line[:110]}')
        print()


def cmd_show(root: str, target: str, maxchars: int) -> None:
    pages = build_index(root)

    pg = None
    if target.isdigit():
        idx = int(target) - 1
        if 0 <= idx < len(pages):
            pg = pages[idx]
    else:
        cand = [p for p in pages if target.lower() in p['rel'].lower()
                or target.lower() in p['title'].lower()]
        if cand:
            pg = min(cand, key=lambda p: len(p['rel']))

    if not pg:
        sys.exit(f'找不到页面：{target}（用 toc 或 search 定位）')

    print(f'===== {pg["rel"]} =====\n')
    text = pg['text']
    if len(text) > maxchars:
        print(text[:maxchars])
        print(f'\n…（已截断，全文 {len(text)} 字，可加 --max 调大）')
    else:
        print(text)


def cmd_toc(root: str) -> None:
    # 优先用 .hhc 目录文件，它保留了手册的章节层级
    for fn in os.listdir(root):
        if fn.lower().endswith('.hhc'):
            raw = open(os.path.join(root, fn), 'rb').read()
            t = _decode(raw)
            items = re.findall(r'<param\s+name="Name"\s+value="([^"]*)"', t, re.I)
            depth_mark = re.findall(r'Sitemap\s*\(\s*(\d+)\s*,\s*(\d+)', t, re.I)
            print(f'目录（{len(items)} 项）\n')
            for i, name in enumerate(items):
                lvl = 0
                if i < len(depth_mark):
                    lvl = max(0, int(depth_mark[i][0]) - 1)
                print('  ' * lvl + f'- {name}')
            return

    print('没有 .hhc 目录文件，改为列出全部页面：\n')
    for p in sorted(_iter_pages(root)):
        print(' ', os.path.relpath(p, root).replace('\\', '/'))


# ------------------------------------------------------------------ 入口
def main() -> None:
    ap = argparse.ArgumentParser(
        description='CHM 手册检索器（解包 / 检索 / 看单页 / 列目录）')
    ap.add_argument('cmd', choices=['extract', 'search', 'show', 'toc'])
    ap.add_argument('chm', help='.chm 文件路径，或已解包的目录')
    ap.add_argument('words', nargs='*', help='search: 关键词（多个为 AND）；show: 序号或页名片段')
    ap.add_argument('--force', action='store_true', help='强制重新解包')
    ap.add_argument('--limit', type=int, default=8, help='search 最多列几页（默认 8）')
    ap.add_argument('--context', type=int, default=2, help='search 片段上下文行数（默认 2）')
    ap.add_argument('--max', type=int, default=6000, help='show 最多输出多少字（默认 6000）')
    args = ap.parse_args()

    root = args.chm if os.path.isdir(args.chm) else decompile(args.chm, args.force)

    if args.cmd == 'extract':
        n = sum(1 for _ in _iter_pages(root))
        print(f'已解包到：{root}')
        print(f'页面数：{n}')
    elif args.cmd == 'toc':
        cmd_toc(root)
    elif args.cmd == 'search':
        if not args.words:
            sys.exit('search 需要至少一个关键词')
        cmd_search(root, args.words, args.limit, args.context)
    elif args.cmd == 'show':
        if not args.words:
            sys.exit('show 需要一个序号或页名片段')
        cmd_show(root, args.words[0], args.max)


if __name__ == '__main__':
    main()
