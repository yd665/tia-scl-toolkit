# -*- coding: utf-8 -*-
"""FB_Seq 顺序机单元测试。

顺序机的逻辑不依赖被控对象，纯时序行为，直接在 Python 里一拍一拍喂输入就能验。
比起上 PLCSIM 点按钮，这里能覆盖暂停/超时/单步/跳步这些平时很难手动试的分支。

用法： python tests/seq_unit_test.py
"""

import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))

import scl2py  # noqa: E402


def load_seq():
    src = ROOT / 'assets' / 'template_seq.scl'
    code, skipped = scl2py.transpile_files([src])
    if skipped:
        raise SystemExit(f'转译被跳过：{skipped}')
    tmp = Path(tempfile.mkdtemp()) / 'seq_mod.py'
    tmp.write_text(code, encoding='utf-8')
    spec = importlib.util.spec_from_file_location('seq_mod', tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SCL_FB_Seq


DT = 0.1


def make(cls, **fixed):
    """造一个顺序机实例。fixed 里的参数每一拍都生效（比如 SingleStep）。"""
    c = cls()
    c._dt = DT

    def call(**over):
        base = dict(Ts=DT, StartStep=10, TimeoutMode=0, FaultStep=999,
                    SingleStep=False, Pause=False, Stop=False, Reset=False,
                    Abort=False, StepNext=False, JumpTo=0,
                    CondNext=False, NextStep=0, Timeout=0.0)
        base.update(fixed)
        base.update(over)
        return c.execute(**base)

    return c, call


def test_start():
    c, call = make(load_seq())
    r = call(Start=True)
    assert r['StepNo'] == 10, f'启动应进 10 步，实际 {r["StepNo"]}'
    assert r['Running'] is True
    assert r['StepChanged'] is True
    r = call(Start=True)                     # 按住不放，不能反复重进第一步
    assert r['StepNo'] == 10 and r['StepChanged'] is False, '启动沿被重复触发'
    return '启动进 StartStep，按住不重复触发'


def test_advance():
    c, call = make(load_seq())
    call(Start=True)                          # 启动这一拍就进第一步并开始计时
    for i in range(9):                        # 再走 0.9s
        r = call(CondNext=False, NextStep=20)
    assert abs(r['StepTime'] - 1.0) < 1e-6, f'步计时 {r["StepTime"]} 应为 1.0'
    r = call(CondNext=True, NextStep=20)
    assert r['StepNo'] == 20, f'条件满足应跳到 20，实际 {r["StepNo"]}'
    assert r['StepTime'] == 0.0, '跳步后计时必须清零'
    r = call(CondNext=True, NextStep=30)      # 恒真条件，下一拍应能继续跳
    assert r['StepNo'] == 30, '新步条件为真应继续跳'
    return '转移条件跳步，计时清零'


def test_no_double_jump():
    """每拍最多跳一步：不能在同一拍里连跳两三步。"""
    c, call = make(load_seq())
    call(Start=True)
    for i in range(3):
        call(CondNext=False, NextStep=20)
    r = call(CondNext=True, NextStep=20)      # 上升沿
    assert r['StepNo'] == 20, f'第一次跳步失败：{r["StepNo"]}'
    # 条件恒真（模拟"计时到"这类持续信号），每拍应各走一步而不是停住
    seq = []
    nxt = 30
    for i in range(4):
        r = call(CondNext=True, NextStep=nxt)
        seq.append(r['StepNo'])
        nxt += 10
    assert seq == [30, 40, 50, 60], f'恒真条件每拍应各走一步，实际 {seq}'
    return '恒真条件下每拍走一步，不卡步也不冲步'


def test_pause_freezes_timer():
    c, call = make(load_seq())
    call(Start=True)
    for i in range(20):
        call(CondNext=False, NextStep=20)
    t1 = c.StepTime
    for i in range(50):                       # 暂停 5s
        r = call(CondNext=False, NextStep=20, Pause=True)
    assert abs(c.StepTime - t1) < 1e-9, f'暂停期间计时仍在走（{t1} → {c.StepTime}）'
    assert r['InPause'] is True
    for i in range(10):                       # 恢复 1s
        r = call(CondNext=False, NextStep=20, Pause=False)
    assert abs(c.StepTime - (t1 + 1.0)) < 1e-6, '恢复后没有接着走'
    return '暂停冻结计时，恢复续走'


def test_single_step():
    c, call = make(load_seq(), SingleStep=True)
    call(Start=True)
    for i in range(20):
        r = call(CondNext=True, NextStep=20)
    assert r['StepNo'] == 10, f'单步模式下条件满足也不该自动跳，实际到了 {r["StepNo"]}'
    r = call(CondNext=True, NextStep=20, StepNext=True)
    assert r['StepNo'] == 20, '单步模式下按 StepNext 应跳一步'
    return '单步模式：条件不自动跳，按钮才跳'


def test_jump():
    c, call = make(load_seq())
    call(Start=True)
    r = call(JumpTo=50, StepNext=True)
    assert r['StepNo'] == 50, f'直接跳到 50，实际 {r["StepNo"]}'
    r = call(JumpTo=50, StepNext=True)        # 按住不放不该连续跳
    assert r['StepNo'] == 50
    return '手动跳步到指定步号'


def test_timeout_alarm_only():
    c, call = make(load_seq(), TimeoutMode=0)
    call(Start=True)
    for i in range(25):                       # 2.5s，超时 2s
        r = call(CondNext=False, NextStep=20, Timeout=2.0)
    assert r['TimeoutAlarm'] is True, '超过 Timeout 没报警'
    assert r['StepNo'] == 10, 'Mode=0 只报警，不该跳步'
    return '超时只报警不跳步'


def test_timeout_fault():
    c, call = make(load_seq(), TimeoutMode=1, FaultStep=999)
    call(Start=True)
    for i in range(25):
        r = call(CondNext=False, NextStep=20, Timeout=2.0)
    assert r['StepNo'] == 999, f'Mode=1 应跳故障步，实际 {r["StepNo"]}'
    assert r['Fault'] is True and r['Running'] is False
    return '超时跳故障步并停机'


def test_finish():
    c, call = make(load_seq())
    call(Start=True)
    r = call(CondNext=True, NextStep=0)
    assert r['StepNo'] == 0, 'NextStep=0 应回到空闲'
    assert r['Done'] is True and r['Running'] is False
    return '走完置 Done'


def test_reset():
    c, call = make(load_seq())
    call(Start=True)
    call(CondNext=True, NextStep=20)
    r = call(Reset=True, CondNext=False)
    assert r['StepNo'] == 0 and r['StepTime'] == 0.0
    assert not r['Running'] and not r['Done'] and not r['Fault']
    return '复位清步号/计时/完成/故障'


def test_abort():
    c, call = make(load_seq())
    call(Start=True)
    call(CondNext=True, NextStep=20)
    r = call(Abort=True, CondNext=False)
    assert r['StepNo'] == 0 and not r['Running']
    return 'Abort 回 0 步'


def main():
    cases = [test_start, test_advance, test_no_double_jump, test_pause_freezes_timer,
             test_single_step, test_jump, test_timeout_alarm_only, test_timeout_fault,
             test_finish, test_reset, test_abort]
    ok = 0
    print('=' * 80)
    print('FB_Seq 顺序机单元测试')
    print('=' * 80)
    for fn in cases:
        try:
            note = fn()
            ok += 1
            print(f'  [OK] {fn.__name__:<26} {note}')
        except AssertionError as e:
            print(f'  [FAIL] {fn.__name__:<24} {e}')
        except Exception as e:                # noqa: BLE001
            print(f'  [ERR ] {fn.__name__:<24} {type(e).__name__}: {e}')
    print('=' * 80)
    print(f'{ok}/{len(cases)} 通过')
    return 0 if ok == len(cases) else 1


if __name__ == '__main__':
    raise SystemExit(main())
