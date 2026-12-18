# -*- coding: utf-8 -*-
"""FB_Drive 单元测试：控制字拼装、状态字解析、故障应答、转速折算。

变频器的状态字是外部设备给的，这里直接按 PROFIdrive 标准位定义造状态字喂进去，
验的是"同样的状态字，块给出的控制字和诊断码对不对"。

用法： python tests/drive_unit_test.py
"""

import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))

import scl2py  # noqa: E402

DT = 0.1

# PROFIdrive 标准位组合
STW_OFF1 = 0x047E          # 就绪待机（位 1-6、10 置位，位 0 清零）
STW_RUN = 0x047F           # 上面 + 位 0
STW_RESET = 0x04FE         # 待机 + 位 7 故障应答


def load_drive():
    code, skipped = scl2py.transpile_files([ROOT / 'assets' / 'template_drive.scl'])
    if skipped:
        raise SystemExit(f'转译被跳过：{skipped}')
    tmp = Path(tempfile.mkdtemp()) / 'drive_mod.py'
    tmp.write_text(code, encoding='utf-8')
    spec = importlib.util.spec_from_file_location('drive_mod', tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SCL_FB_Drive


def make(cls, **fixed):
    c = cls()
    c._dt = DT

    def call(**over):
        base = dict(Ts=DT, Run=False, StopMode=0, ResetFault=False, SpeedSp=0.0,
                    Reverse=False, RefSpeed=1500.0, Zsw1In=0, Zsw2In=0,
                    NistIn=0, ReadyTimeout=10.0, Reset=False)
        base.update(fixed)
        base.update(over)
        return c.execute(**base)

    return c, call


def zsw(**bits):
    """按位号造状态字，zsw(**{0: True, 1: True}) 不好写，用整数小工具。"""
    v = 0
    for b in bits.get('on', []):
        v |= (1 << b)
    return v


READY_ZSW = (1 << 0) | (1 << 1) | (1 << 4) | (1 << 5)     # 就绪，OFF2/3 正常
RUN_ZSW = READY_ZSW | (1 << 2)                            # 再 + 运行使能
FAULT_ZSW = READY_ZSW | (1 << 3)                          # 再 + 故障


def test_idle_word():
    c, call = make(load_drive())
    r = call(Zsw1In=READY_ZSW)
    assert r['Stw1'] == STW_OFF1, f'待机应发 16#047E，实际 {r["Stw1"]:#06X}'
    return '待机控制字 = 16#047E（不是 0）'


def test_run_word():
    c, call = make(load_drive())
    r = call(Run=True, SpeedSp=750.0, Zsw1In=READY_ZSW)
    assert r['Stw1'] == STW_RUN, f'运行应发 16#047F，实际 {r["Stw1"]:#06X}'
    return '运行控制字 = 16#047F'


def test_off2():
    c, call = make(load_drive())
    r = call(Run=True, StopMode=1, Zsw1In=READY_ZSW)
    assert (r['Stw1'] & 0x0002) == 0, 'OFF2 应清位 1'
    assert (r['Stw1'] & 0x0001) == 0, 'OFF2 时不应给 ON 位'
    return 'OFF2 清位 1，同时不给 ON'


def test_off3():
    c, call = make(load_drive())
    r = call(Run=True, StopMode=2, Zsw1In=READY_ZSW)
    assert (r['Stw1'] & 0x0004) == 0, 'OFF3 应清位 2'
    assert (r['Stw1'] & 0x0001) == 0
    return 'OFF3 清位 2'


def test_reverse():
    c, call = make(load_drive())
    r = call(Run=True, Reverse=True, SpeedSp=750.0, Zsw1In=READY_ZSW)
    assert (r['Stw1'] & 0x0800) != 0, '反向应置位 11'
    assert r['Nsoll'] == 8192, f'反向时设定值仍取绝对值 8192，实际 {r["Nsoll"]}'
    return '反向靠位 11，设定值取绝对值'


def test_reset_pulse():
    c, call = make(load_drive())
    words = []
    for i in range(8):
        r = call(ResetFault=(i < 1), Run=False, Zsw1In=FAULT_ZSW)
        words.append(r['Stw1'])
    assert (words[0] & 0x0080) != 0, f'复位首拍应置位 7，实际 {words[0]:#06X}'
    assert (words[5] & 0x0080) == 0, '复位脉冲应在 5 拍后自动撤掉（边沿，不是电平）'
    return '故障应答是 5 拍脉冲，不是长按电平'


def test_fault_blocks_run():
    c, call = make(load_drive())
    r = call(Run=True, Zsw1In=FAULT_ZSW)
    assert (r['Stw1'] & 0x0001) == 0, '故障未复位时不该给 ON 命令'
    assert r['InFault'] is True
    assert r['ErrMsg'] == 1, f'故障诊断码应为 1，实际 {r["ErrMsg"]}'
    return '故障锁定：不给 ON，诊断码 1'


def test_speed_scaling():
    c, call = make(load_drive())
    r = call(Run=True, SpeedSp=1500.0, RefSpeed=1500.0, Zsw1In=READY_ZSW)
    assert r['Nsoll'] == 16384, f'参考转速应折算成 16384，实际 {r["Nsoll"]}'
    r = call(Run=True, SpeedSp=99999.0, RefSpeed=1500.0, Zsw1In=READY_ZSW)
    assert r['Nsoll'] == 16384, '超量程要削顶'
    r = call(Run=True, SpeedSp=750.0, RefSpeed=1500.0, Zsw1In=READY_ZSW)
    assert abs(r['Nsoll'] - 8192) <= 1, f'750rpm 应约 8192，实际 {r["Nsoll"]}'
    return '16#4000 = p2000 参考转速，超量程削顶'


def test_actual_speed():
    c, call = make(load_drive())
    r = call(NistIn=8192, RefSpeed=1500.0, Zsw1In=RUN_ZSW)
    assert abs(r['SpeedAct'] - 750.0) < 0.5, f'8192 应还原成 750rpm，实际 {r["SpeedAct"]}'
    return '实际转速按 p2000 还原'


def test_state_and_diag():
    c, call = make(load_drive())
    r = call(Zsw1In=RUN_ZSW)
    assert r['State'] == 2 and r['OperEnabled'] is True
    r = call(Zsw1In=READY_ZSW)
    assert r['State'] == 1 and r['Ready'] is True
    # OFF2 被断开（位 4 = 0）——急停链没闭合
    r = call(Zsw1In=(1 << 0) | (1 << 1) | (1 << 5))
    assert r['ErrMsg'] == 5, f'OFF2 断开诊断码应为 5，实际 {r["ErrMsg"]}'
    # 禁止合闸（位 6 = 1）
    r = call(Zsw1In=READY_ZSW | (1 << 6))
    assert r['ErrMsg'] == 2, f'禁止合闸诊断码应为 2，实际 {r["ErrMsg"]}'
    return '状态分级 + 诊断码 1/2/5'


def test_ready_timeout():
    c, call = make(load_drive())
    for i in range(120):                      # 12s，超时 10s，始终没就绪
        r = call(Zsw1In=0, ReadyTimeout=10.0)
    assert r['ErrMsg'] == 4, f'等就绪超时诊断码应为 4，实际 {r["ErrMsg"]}'
    return '等就绪超时诊断码 4'


def main():
    cases = [test_idle_word, test_run_word, test_off2, test_off3, test_reverse,
             test_reset_pulse, test_fault_blocks_run, test_speed_scaling,
             test_actual_speed, test_state_and_diag, test_ready_timeout]
    ok = 0
    print('=' * 80)
    print('FB_Drive 变频器控制块单元测试（PROFIdrive 报文 1）')
    print('=' * 80)
    for fn in cases:
        try:
            note = fn()
            ok += 1
            print(f'  [OK] {fn.__name__:<24} {note}')
        except AssertionError as e:
            print(f'  [FAIL] {fn.__name__:<22} {e}')
        except Exception as e:                # noqa: BLE001
            print(f'  [ERR ] {fn.__name__:<22} {type(e).__name__}: {e}')
    print('=' * 80)
    print(f'{ok}/{len(cases)} 通过')
    return 0 if ok == len(cases) else 1


if __name__ == '__main__':
    raise SystemExit(main())
