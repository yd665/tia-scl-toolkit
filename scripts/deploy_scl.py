# -*- coding: utf-8 -*-
"""把 SCL 源文件转码后送进 TIA Portal 工程，并汇报编译结果。

为什么需要这一层：STEP 7 读外部源时按系统 ANSI 代码页解释，不认 UTF-8。
UTF-8 带中文注释的 .scl 直接喂进去会变乱码，注释里的字节甚至可能破坏块头生成。
所以这里先统一转成 GBK 落到临时目录，再交给 scl_import.ps1。

用法：
    python scripts/deploy_scl.py --project "D:\\x\\y.ap19" --src 20_DB.scl 30_FB.scl
    python scripts/deploy_scl.py --project "D:\\x\\y.ap19" --src <目录> [--no-compile] [--no-save]
    python scripts/deploy_scl.py --project "D:\\x\\y.ap19" --src <目录> --keep     # 保留外部源条目
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PS = HERE / 'scl_import.ps1'

# 导入顺序不是小事。多重背景 DB 里写着 `M01 : "FB_Motor";`，
# 如果这个 DB 比 FB_Motor 先导入，TIA 会报"不允许使用数据类型 FB_Motor"，
# 而且 GenerateBlocksFromSource 会对整个外部源回滚——一个文件里的所有块全丢。
# 依赖关系：UDT <- FB <- DB <- FC <- OB。
KIND_ORDER = {
    'TYPE': 0, 'FUNCTION_BLOCK': 1, 'DATA_BLOCK': 2,
    'FUNCTION': 3, 'ORGANIZATION_BLOCK': 4,
}


def block_kind(p: Path) -> int:
    """看文件里**最先出现**的块定义是什么类型，决定它在导入队列里的位置。

    不能按关键字优先级挨个试：一个文件里既有 FB 又有 DB 时（比如设备容器 FB +
    DB_Dev 的实例 DB），按优先级会把整份文件判成 FB，DB 就被排到错误的位置。
    """
    try:
        head = p.read_text(encoding='utf-8', errors='ignore')[:20000]
    except OSError:
        return 9
    best_pos, best_rank = 10 ** 9, 9
    for kw, rank in KIND_ORDER.items():
        m = re.search(rf'^\s*{kw}\b', head, re.MULTILINE)
        if m and m.start() < best_pos:
            best_pos, best_rank = m.start(), rank
    return best_rank


def collect(srcs):
    out = []
    for s in srcs:
        p = Path(s)
        if p.is_dir():
            # GenerateSource 把全局/实例 DB 导出为 .db，代码块导出为 .scl，UDT 导出为 .udt；
            # 三种都是 TIA 外部源
            out.extend(sorted(list(p.glob('*.scl')) + list(p.glob('*.db')) + list(p.glob('*.udt'))))
        elif p.is_file():
            out.append(p)
        else:
            raise SystemExit(f'找不到：{p}')
    # 同类型内部按文件名，保证每次跑的顺序一致
    out.sort(key=lambda q: (block_kind(q), q.name))
    return out


def to_gbk(src: Path, dest_dir: Path, prefix: str = '') -> Path:
    """按 GBK 重写一份。原文可能是 UTF-8 也可能是 GBK，两种都要能认。

    prefix 用来把导入顺序编进文件名：scl_import.ps1 按文件名排序遍历目录，
    而 UDT/FB/DB/FC/OB 之间有依赖，顺序错了 DB 会整个回滚。
    """
    raw = src.read_bytes()
    text = None
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SystemExit(f'{src.name} 的编码无法识别（不是 UTF-8 也不是 GBK）')
    dest = dest_dir / (prefix + src.name)
    # STEP 7 对 CRLF 更友好，统一换行。
    # encode 不用 errors='replace'：GBK 装不下的字符静默变 '?' 会污染注释和
    # 字符串，编译能过但内容错了。装不下就报出来，让人决定改哪个字符。
    try:
        gbk = text.replace('\r\n', '\n').replace('\n', '\r\n').encode('gbk')
    except UnicodeEncodeError as e:
        raise SystemExit(
            f'{src.name} 含 GBK 装不下的字符（{e.object[e.start:e.end]!r}，偏移 {e.start}）：'
            f'改用 GBK 能表达的写法，或把该字符移出源文件')
    dest.write_bytes(gbk)
    return dest


# 路径里带这些字样，才认为「这是在副本上做实验」，允许 --clear。
# 故意不认「正式」「生产」这类反向词——只给白名单式提示词，宁可多拦一次。
SAFE_COPY_HINTS = ('副本', '备份', 'copy', '_bak', 'bak', 'test', '试验',
                   'temp', 'tmp', 'scratch', 'demo', '演示')

# 只认两种命中：整段就是这个词，或段尾由分隔符引出这个词（_copy / -bak / .test）。
# 为什么不再用子串匹配：实测 "latest/mian" 会命中 test —— 任何叫 Latest、Fastest
# 的正式工程都会被判成副本，--clear 直接放行整包清块。判定要比提示词更保守。
_COPY_SUFFIX = re.compile(
    r'(?:^|[-_.])(' + '|'.join(re.escape(h) for h in SAFE_COPY_HINTS) + r')$',
    re.IGNORECASE,
)


def looks_like_copy(p: Path) -> str | None:
    """判断 --project 是否像工程副本。命中返回关键词，否则 None。

    看工程文件名与向上两层目录名，逐段判断：整段等于提示词，或段尾由分隔符
    引出提示词。祖先目录算进来，是因为「把副本统一放 _copy 目录」是最常见
    做法；但只向上看两层，避免磁盘根目录叫 temp 时全体放行。
    """
    segs = [p.stem]
    cur = p.parent
    for _ in range(2):
        if cur.name:
            segs.append(cur.name)
        if cur.parent == cur:
            break
        cur = cur.parent
    for seg in segs:
        low = seg.lower()
        for h in SAFE_COPY_HINTS:
            if low == h.lower():
                return h
        m = _COPY_SUFFIX.search(seg)
        if m:
            return m.group(1)
    return None


def looks_like_copy_reason(p: Path) -> str:
    """给拦截信息用：说明哪一段命中了什么，或为什么没命中。"""
    hit = looks_like_copy(p)
    if hit:
        return f'命中「{hit}」'
    segs = [p.stem, p.parent.name]
    return (f'路径段（{"/".join(x for x in segs if x)}）里没有整段的副本词，'
            f'也没有 _copy/_bak/-test 这种后缀')


def snapshot_project(project: Path) -> Path:
    """--clear 前给工程留一份文件级快照，返回快照路径。

    为什么要自己做：``--clear`` 删掉所有块之后，工程内部没有任何东西可以
    回滚，TIA 的撤销栈也覆盖不到这种批量删除。脚本能保证的只有
    "动手之前磁盘上还有一份原样文件"。

    这是**文件级复制**，不是 TIA 归档（.zap）：归档要启动 TIA Portal，
    几十秒起步，而导入本身马上就要启动它。需要正式归档时在 TIA 里手动做，
    或先单独跑 Archive。复制时如果工程正被 TIA 打开，文件被独占会抛
    OSError —— 那正好是要拦的情况，直接拒绝执行，不要带着已删除的块继续。
    """
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    # 每次快照单独一个时间戳目录，工程文件与它的伴随目录都放进去，
    # 这样「一次 --clear 前的状态」是一整个可搬走的目录，不是散在 _snapshots 下的几个文件。
    dest_dir = project.parent / '_snapshots' / stamp
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / project.name
    try:
        shutil.copy2(project, dest)
    except OSError as e:
        raise SystemExit(
            f'快照失败，--clear 拒绝执行：{e}\n'
            f'最常见原因是工程正被 TIA Portal 打开（文件独占）。'
            f'先在 TIA 里关掉该工程，或手动复制一份副本改在副本上跑。')

    # V15+ 的工程有时是 .ap19 + 同名伴随目录，源文件之外的东西也要带走
    side = project.parent / project.stem
    if side.is_dir():
        try:
            shutil.copytree(side, dest_dir / side.name, dirs_exist_ok=True)
        except OSError as e:
            raise SystemExit(f'伴随目录 {side.name}/ 快照失败，--clear 拒绝执行：{e}')
    return dest


# TIA 对「源码里引用了组态中不存在的 IO 点」只给警告，不给错误。实测 1214C
# 工程里写 %QW80（该 CPU 没有模拟量输出）编译照样 errors=0、照样 PASS。
# 这不是编译器的错，但「S1 = 编译器受理」因此变得太松，必须在报告里显性化，
# 并给一个能把它当阻断的开关。
HW_WARN_PAT = re.compile(
    r'(inputs or outputs are used that do not exist in the configured hardware|'
    r'do not exist in the configured hardware)',
    re.IGNORECASE,
)


def count_hw_warnings(text: str) -> int:
    """数「硬件组态里不存在」的警告条数。"""
    return len(HW_WARN_PAT.findall(text))


def decode_child(raw: bytes) -> str:
    """解子进程输出。

    不能写死 gbk：实测 Windows 上 powershell 子进程经管道吐的是 UTF-8，
    按 gbk 解会把中文路径变成「F:\\璞嗗寘椤圭洰...」，日志没法给人看。
    先试 UTF-8，解不开再回落 GBK——真按 GBK 输出时 UTF-8 解码会抛错，不会静默错判。
    """
    if not raw:
        return ''
    for enc in ('utf-8-sig', 'utf-8'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('gbk', 'replace')


def extract_counts(text: str) -> tuple[str, str]:
    """从 scl_import.ps1 的输出里取 errors / warnings 计数。

    取不到就返回「未知」，**不要填 0**——把"没解析到"写成 0 是在伪造证据，
    而这份报告的全部价值就在于它是证据。
    """
    m = re.search(r'RESULT:\s*\w+\s*\(\s*(\d+)\s+errors?\s*\)', text, re.IGNORECASE)
    if m:
        err = m.group(1)
    else:
        m = re.search(r'errors\s*=\s*(\d+)', text, re.IGNORECASE)
        err = m.group(1) if m else '未知'
    m = re.search(r'warnings\s*=\s*(\d+)', text, re.IGNORECASE)
    warn = m.group(1) if m else '未知'
    return err, warn


def write_report(out: str, err: str, *, project: Path, returncode: int,
                 report_arg: str, snapshot: Path | None, elapsed: float,
                 n_files: int, started: str, hw_warn: int = 0,
                 hw_blocked: bool = False, readback: str = '') -> Path:
    """把这次编译的原文与摘要落盘，返回报告目录。

    为什么要落盘：编译结果只打印在终端里，会话一关就没了，ChangeSet 拿不出
    「第几次编译、错几条」的证据。失败也要写——失败记录和成功记录同样是证据。
    """
    base = Path(report_arg) if report_arg else Path('_reports') / started
    base.mkdir(parents=True, exist_ok=True)

    body = (f'# deploy_scl.py 编译原文\n'
            f'# project : {project}\n'
            f'# started : {started}\n'
            f'# exit    : {returncode}\n'
            f'{"=" * 70}\n'
            f'{out}')
    if err.strip():
        body += f'\n{"-" * 70}\n# stderr\n{err}'
    (base / 'compile.txt').write_text(body, encoding='utf-8')

    e_cnt, w_cnt = extract_counts(out)
    summary = [
        f'project    : {project}',
        f'started    : {started}',
        f'elapsed    : {elapsed:.1f} s',
        f'returncode : {returncode}',
        f'errors     : {e_cnt}',
        f'warnings   : {w_cnt}',
        f'source files : {n_files}',
        f'snapshot   : {snapshot if snapshot else "（未做，本次没加 --clear）"}',
        (f'hw_warn    : {hw_warn} 处「源码引用的 IO 点在组态里不存在」的警告'
         + ('（本次按 --fail-on-hw-warning 判为阻断，未升 S1）' if hw_blocked
            else '（仅提醒，不影响 PASS；需要阻断请加 --fail-on-hw-warning）')
         if hw_warn else 'hw_warn    : 0 处（没有硬件点不存在的警告）'),
        f'compile.txt: {(base / "compile.txt").resolve()}',
    ]
    if readback:
        summary.append(f'readback   : {readback}')
    (base / 'summary.txt').write_text('\n'.join(summary) + '\n', encoding='utf-8')
    return base


REV_LINE = re.compile(r'(?i)^\s*//.*\b(revision|rev\.?)\b')
REV_VERSION = re.compile(r'(?i)\b(revision|rev\.?)\b\s*[:=]\s*([0-9]+(?:\.[0-9]+)*)')


def stamp_header(path: Path, summary: str, author: str) -> tuple[bool, str]:
    """在块头注释里补一行修订记录：版本 | 日期 | 作者 | 摘要。

    返回 (是否改动, 说明)。找不到 Revision 段的文件不动它——那是 W6 的事，
    在这里硬塞一行只会把「没有头注释」这个问题盖住。
    """
    try:
        text = path.read_text(encoding='utf-8-sig')
        enc = 'utf-8'
    except (UnicodeDecodeError, OSError):
        try:
            text = path.read_text(encoding='gbk')
            enc = 'gbk'
        except OSError as e:
            return False, f'读不了（{e}）'

    lines = text.splitlines()
    # 头注释 = 文件开头连续的 // 行
    head_end = 0
    for i, ln in enumerate(lines):
        if ln.strip().startswith('//') or ln.strip() == '':
            head_end = i
            if ln.strip().startswith('//'):
                continue
        else:
            break
    head = lines[:head_end + 1]
    rev_idx = [i for i, ln in enumerate(head) if REV_LINE.search(ln)]
    if not rev_idx:
        return False, '没有 Revision 段（W6 会管这个，这里不塞）'

    base = '0.1'
    for ln in head:
        m = REV_VERSION.search(ln)
        if m:
            base = m.group(2)
            break
    n = sum(1 for ln in head if re.search(r'(?i)^\s*//\s*rev\b', ln)) + 1
    tag = f'{base}.{n}'
    today = datetime.now().strftime('%Y-%m-%d')
    new_line = f'//  Rev      : {tag} | {today} | {author} | {summary}'

    insert_at = rev_idx[-1] + 1
    lines.insert(insert_at, new_line)
    try:
        path.write_text('\n'.join(lines) + ('\n' if text.endswith('\n') else ''),
                        encoding=enc)
    except OSError as e:
        return False, f'写入失败（{e}）'
    return True, f'{tag} | {today} | {author} | {summary}'


def main():
    ap = argparse.ArgumentParser(description='把 SCL 源码导入 TIA 工程并编译')
    ap.add_argument('--project', required=True, help='.ap19 工程文件路径')
    ap.add_argument('--src', nargs='+', required=True, help='.scl 文件或目录，可多个')
    ap.add_argument('--no-compile', action='store_true')
    ap.add_argument('--no-save', action='store_true', help='不保存，改完就丢')
    ap.add_argument('--keep', action='store_true', help='保留工程里的外部源条目')
    ap.add_argument('--merge', action='store_true', help='合并成一个外部源再导入')
    ap.add_argument('--clear', action='store_true',
                    help='导入前清空工程里的所有块（整包重建时用，须配 --yes；'
                         '脚本会先给工程留一份文件级快照）')
    ap.add_argument('--yes', action='store_true',
                    help='确认 --clear 的删除。不给 --yes 会直接中止，不打开工程、也不列清单')
    ap.add_argument('--i-know', dest='i_know', action='store_true',
                    help='--clear 时绕过「路径不像副本」的拦截。只在确认要动'
                         '正式工程、且已自己备份好时用——删掉的块脚本恢复不了')
    ap.add_argument('--force-open', dest='force_open', action='store_true',
                    help='目标工程已在 TIA 中打开时仍然执行。'
                         '默认由连接前状态检查拦下（exit 3，工程一点不碰）——'
                         '同一工程被 GUI 会话开着时再 Open，未保存的改动有丢的风险')
    ap.add_argument('--i-know-version', dest='i_know_version', action='store_true',
                    help='工程版本低于本机 TIA 时仍然执行。跨版本打开会在保存时把'
                         '工程升级，且不可逆（exit 4 拦下）。只在副本上确认后加这个开关')
    ap.add_argument('--inst', action='append', metavar='DB=FB',
                    help='创建实例 DB，可重复。例如 --inst DB_Dev=FB_DeviceCycle')
    ap.add_argument('--report', nargs='?', const='', default=None, metavar='目录',
                    help='把编译原文与摘要落盘（compile.txt + summary.txt）。'
                         '默认写到 ./_reports/<时间戳>/；给了目录就写到该目录')
    ap.add_argument('--no-report', action='store_true',
                    help='不落盘编译报告（默认会落盘）')
    ap.add_argument('--fail-on-hw-warning', action='store_true',
                    help='把「源码引用的 IO 点在组态里不存在」的编译警告当阻断：'
                         '有这类警告就不判 PASS、不升 S1、退出码 2。'
                         '默认只提醒。PLC 里写了组态没有的点，装上真机就是没有输出')
    ap.add_argument('--stamp-header', metavar='摘要',
                    help='编译通过后，给每个 .scl 的块头补一行修订记录'
                         '「版本 | 日期 | 作者 | 摘要」。编译没过就不写——'
                         '把失败的一版记成修订等于伪造账本')
    ap.add_argument('--stamp-author', default='', metavar='作者',
                    help='配合 --stamp-header 使用，默认取 spec 里的 author，取不到写「待填写」')
    ap.add_argument('--no-verify-readback', action='store_true',
                    help='跳过覆盖后的回读自证（默认开启：导入前后各用 GenerateSource 导出 '
                         'before/after，再与本次源文件规范化比对；不一致时放弃保存——工程文件保持原样，'
                         '保留证据，退出码 6）')
    ap.add_argument('--save-even-if-mismatch', action='store_true',
                    help='回读不一致时仍然保存工程（默认不保存，磁盘上的 .ap19 保持原样）')
    a = ap.parse_args()

    project = Path(a.project).resolve()
    snap: Path | None = None
    started = datetime.now().strftime('%Y%m%d_%H%M%S')
    verify_readback = not a.no_verify_readback
    rep_base = Path(a.report) if a.report not in (None, '') else Path('_reports') / started
    ev_dir = rep_base / 'readback'
    if verify_readback:
        shutil.rmtree(ev_dir, ignore_errors=True)

    # --clear 的两道闸必须在碰任何东西之前跑完：先前实现是先做 GBK 转码再拒绝，
    # 用户白等一轮；更糟的是转码失败会先报编码错，把真正原因盖住。
    if a.clear:
        if not a.yes:
            raise SystemExit(
                '--clear 会删除工程里的全部块，且无法自动恢复。'
                '确认请加 --yes。'
                '想先看将被删除的块清单，直接跑 '
                'scl_import.ps1 -ClearAll（不给 -ConfirmClear），它只列不删')

        # 第一道闸：路径像不像副本。防的是「手滑把正式工程填进 --project」——
        # 那种情况删完只剩空工程，脚本内部没有任何回滚手段。
        copy_hit = looks_like_copy(project)
        if not copy_hit and not a.i_know:
            raise SystemExit(
                f'拒绝 --clear：{project} {looks_like_copy_reason(project)}。\n'
                f'判定只认两种：目录名/工程名整段等于 {"、".join(SAFE_COPY_HINTS)}，'
                f'或段尾用 _ - . 引出其中之一（如 PLC_copy、Line1_bak、proj.test）。\n'
                f'整包重建请在副本上做：复制一份 .ap19，让路径带「副本」或 _bak，'
                f'改在副本上跑。\n'
                f'确实要动这个工程、且自己已经备份好了，加 --i-know 再跑。\n'
                f'只想先看清会删掉哪些块：scl_import.ps1 -ClearAll'
                f'（不加 -ConfirmClear），它只列不删。')
        if copy_hit:
            print(f'[gate] 副本判定：{looks_like_copy_reason(project)} -> 允许 --clear')

        # 第二道闸：动手前落一份快照，路径打在屏幕上，事后找得回来
        snap = snapshot_project(project)
        print(f'[snapshot] {snap}')
        print('[snapshot] 文件级复制，不是 TIA 归档（.zap）——'
              '需要可回导的归档请在 TIA 里另做')

    files = collect(a.src)
    if not files:
        raise SystemExit('没有找到 .scl/.db/.udt 文件')

    tmp = Path(tempfile.mkdtemp(prefix='scl_gbk_'))
    try:
        order = []
        for i, f in enumerate(files):
            to_gbk(f, tmp, prefix=f'{i:02d}_')
            order.append(f.name)
        print(f'[gbk] {len(files)} file(s) -> {tmp}')
        print('[order] ' + ' -> '.join(order))

        cmd = ['powershell', '-ExecutionPolicy', 'Bypass', '-File', str(PS),
               '-Path', str(tmp), '-Project', a.project]
        if a.no_compile:
            cmd.append('-NoCompile')
        if a.no_save:
            cmd.append('-NoSave')
        if a.keep:
            cmd.append('-KeepSource')
        if a.merge:
            cmd.append('-Merge')
        if a.clear:
            # 校验和快照已在 main 开头做完
            cmd.append('-ClearAll')
            cmd.append('-ConfirmClear')
        if a.inst:
            # PowerShell 的 [string[]] 参数不能重复给 -InstanceDB，
            # 否则报 ParameterAlreadyBound。用一次逗号分隔的数组语法传全部值。
            cmd.extend(['-InstanceDB', ','.join(a.inst)])
        if a.force_open:
            cmd.append('-ForceOpen')
        if a.i_know_version:
            cmd.append('-IKnowVersion')
        if verify_readback:
            cmd.extend(['-EvidenceDir', str(ev_dir)])
        if a.save_even_if_mismatch:
            cmd.append('-SaveEvenIfMismatch')

        t0 = time.time()
        r = subprocess.run(cmd, capture_output=True, timeout=1800)
        elapsed = time.time() - t0
        out = decode_child(r.stdout)
        err = decode_child(r.stderr)
        hw_warn = count_hw_warnings(out)
        hw_blocked = bool(a.fail_on_hw_warning and hw_warn > 0)
        if hw_warn:
            print(f'[hw] 有 {hw_warn} 条「源码引用的 IO 点在组态里不存在」的警告'
                  f'{"——按 --fail-on-hw-warning 判为阻断，不升 S1" if hw_blocked else "（只提醒；要阻断加 --fail-on-hw-warning）"}')
        print(out)
        if err.strip():
            print('--- stderr ---')
            print(err)

        # 退出码 3 = 连接前状态检查拦下：目标工程正被 TIA 开着，工程一点没碰。
        # 退出码 4 = 版本闸拦下：工程版本与本机 TIA 不匹配，同样一点没碰。
        # 都不是编译失败，别让用户去翻编译报告。
        if r.returncode == 3:
            print('[gate] 目标工程已在 TIA 中打开，本次未导入任何东西。'
                  '请先在博途里关闭它，或加 --force-open 强制继续。')
        elif r.returncode == 4:
            print('[gate] 工程版本与本机 TIA 不匹配，本次未打开任何工程。'
                  '工程更新版本需用对应 TIA 打开；工程更旧版本会在保存时被'
                  '不可逆升级，请先在副本上确认，再加 --i-know-version。')

        readback_status = '未验证（--no-verify-readback）'
        readback_failed = False
        if verify_readback and r.returncode not in (3, 4):
            after_dir = ev_dir / 'after'
            if after_dir.is_dir() and any(after_dir.iterdir()):
                print('[readback] 回读自证：比对本次源文件与导入后 GenerateSource 导出 ...')
                try:
                    vr = subprocess.run(
                        [sys.executable, str(HERE / 'readback_verify.py'),
                         '--src', *[str(f) for f in files],
                         '--after', str(after_dir)],
                        capture_output=True, timeout=300)
                    vout = decode_child(vr.stdout)
                    verr = decode_child(vr.stderr)
                    for ln in vout.splitlines():
                        print('[readback] ' + ln)
                    if verr.strip():
                        print('[readback] ' + verr.strip())
                    if vr.returncode == 0:
                        readback_status = '一致（证据：' + str(ev_dir.resolve()) + '）'
                    elif vr.returncode == 1:
                        if a.save_even_if_mismatch:
                            readback_status = '存在差异（按 --save-even-if-mismatch 已保存；证据：' + str(ev_dir.resolve()) + '）'
                        else:
                            readback_status = '存在差异（已放弃保存，工程文件保持原样；证据：' + str(ev_dir.resolve()) + '）'
                        readback_failed = True
                        print('[readback] 差异：保留候选/源、before、after 证据；'
                              + ('已保存（--save-even-if-mismatch）' if a.save_even_if_mismatch
                                 else '工程未保存，磁盘文件保持原样'))
                    else:
                        readback_status = '无法比较（证据：' + str(ev_dir.resolve()) + '）'
                        print('[readback] 无法比较，证据保留在 ' + str(ev_dir.resolve()))
                except Exception as e:  # noqa: BLE001
                    readback_status = f'比较失败：{e}'
                    print(f'[readback] 比较失败：{e}')
            else:
                readback_status = '未能回读（after 目录不存在或为空）'
                print('[readback] 未能回读：after 目录不存在或为空，未做回读自证')

        base = None
        if not a.no_report:
            try:
                base = write_report(
                    out, err, project=project, returncode=r.returncode,
                    report_arg=a.report if a.report is not None else '',
                    snapshot=snap, elapsed=elapsed, n_files=len(files),
                    started=started, hw_warn=hw_warn, hw_blocked=hw_blocked,
                    readback=readback_status)
                print(f'[report] {base.resolve()}')
                print(f'[report]   compile.txt / summary.txt'
                      f'（errors / warnings 计数见 summary.txt；'
                      f'取不到原文计数时写「未知」，不填 0）')
            except OSError as e:
                print(f'[report] 落盘失败：{e}（编译已执行，结果见上方输出）',
                      file=sys.stderr)

        # S1 状态：必须真编译过、且原文出现 RESULT: PASS (0 errors)。
        # --no-compile 不算编译器受理；解析不到结果也不算——宁可停 S0。
        # --fail-on-hw-warning 下出现硬件点不存在的警告，同样不算受理：
        # 编译通过只代表语法与类型成立，不代表这些点在真机上存在。
        compile_passed = bool(re.search(
            r'RESULT:\s*PASS\s*\(\s*0\s+errors?\s*\)', out, re.IGNORECASE))
        if hw_blocked:
            print('[hw] 判为阻断：RESULT 虽为 PASS，但源码引用了组态里不存在的 IO 点，'
                  '不升 S1', file=sys.stderr)
            return 2
        if not a.no_compile and compile_passed and not readback_failed:
            e_cnt, w_cnt = extract_counts(out)
            st_dir = Path(a.src[0]).resolve()
            if st_dir.is_file():
                st_dir = st_dir.parent
            try:
                import _status
                rep = str(base.resolve()) if base else ('未落盘' if a.no_report else '落盘失败')
                final = _status.compile_ok(st_dir, str(project), e_cnt, w_cnt,
                                           str(rep), str(snap) if snap else '',
                                           hw_warn=hw_warn)
                print(f'[status] {final} -> {st_dir / _status.STATUS_FILE}'
                      f'（S2 只能人工改，脚本不写）')
            except Exception as e:                      # noqa: BLE001
                print(f'[status] 状态文件写入失败：{e}', file=sys.stderr)

        # 修订记账：只认编译通过的那一版
        if a.stamp_header:
            if not compile_passed:
                print('[stamp] 跳过：编译没有通过（未出现 RESULT: PASS (0 errors)）。'
                      '失败的一版不记账。')
            else:
                author = a.stamp_author
                if not author:
                    author = '待填写'
                    for s in a.src:
                        sp = Path(s)
                        if sp.is_file():
                            sp = sp.parent
                        cand = sp / 'spec.json'
                        if cand.exists():
                            try:
                                author = json.loads(
                                    cand.read_text(encoding='utf-8')
                                ).get('project', {}).get('author', '') or author
                            except (OSError, ValueError):
                                pass
                            break
                done = skipped = 0
                for f in files:
                    ok, why = stamp_header(f, a.stamp_header, author)
                    if ok:
                        done += 1
                        print(f'[stamp] {f.name} -> {why}')
                    else:
                        skipped += 1
                        print(f'[stamp] 跳过 {f.name}：{why}')
                print(f'[stamp] 共补记 {done} 个文件，跳过 {skipped} 个')

        if readback_failed:
            print('[readback] 回读存在差异：本次不升 S1、退出码 6；'
                  + ('工程已保存（--save-even-if-mismatch），' if a.save_even_if_mismatch
                     else '工程未保存（磁盘上的 .ap19 保持原样），')
                  + '证据保留在 ' + str(ev_dir.resolve()), file=sys.stderr)
            return 6
        return r.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
