# -*- coding: utf-8 -*-
"""PID 闭环仿真验证。

把 assets/template_pid.scl 转译成 Python，接到一个一阶惯性 + 纯滞后对象上跑闭环，
量出超调、稳态误差、调节时间。这件事工艺对象 PID_Compact 做不到——
TO 只在 PLC 里跑，离线没法验；而自搭的 FB 可以在这里被证明是对的。

除了正向指标，还有两组反证：
  * 把抗饱和那个 IF 条件强行改成 TRUE，立刻能看到超调翻几倍；
  * 把 DOnPv 关掉，SP 阶跃时微分项立刻打出尖峰。
反证能通过，说明这几行代码确实在起作用，不是摆设。

用法：
    python tests/pid_closed_loop.py            # 打印指标
    python tests/pid_closed_loop.py --assert   # 指标越界则退出码 1
"""

import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))

import scl2py  # noqa: E402

PID_SRC = ROOT / 'assets' / 'template_pid.scl'

# 抗饱和那一行的原文，反证时整行替换
ANTIWINDUP = 'IF NOT (((#SatHi) AND (#Err > 0.0)) OR ((#SatLo) AND (#Err < 0.0))) THEN'


def _load(src_text, tag):
    """把 SCL 源码转译并加载成模块，返回 FB 类。"""
    tmpdir = Path(tempfile.mkdtemp())
    scl = tmpdir / f'{tag}.scl'
    scl.write_text(src_text, encoding='utf-8')
    code, skipped = scl2py.transpile_files([scl])
    if skipped:
        raise SystemExit(f'{tag} 转译被跳过：{skipped}')
    modfile = tmpdir / f'{tag}_mod.py'
    modfile.write_text(code, encoding='utf-8')
    spec = importlib.util.spec_from_file_location(f'{tag}_mod', modfile)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, 'SCL_FB_PID')


def load_pid():
    return _load(PID_SRC.read_text(encoding='utf-8'), 'pid')


def load_pid_no_antiwindup():
    """反证用：关掉条件积分，退化成最朴素的"只要 Ti>0 就积分"。"""
    src = PID_SRC.read_text(encoding='utf-8')
    if ANTIWINDUP not in src:
        raise SystemExit('找不到抗饱和那一行，模板被改过？')
    return _load(src.replace(ANTIWINDUP, 'IF TRUE THEN'), 'pid_noaw')


class PT1Delay:
    """一阶惯性 + 纯滞后对象。gain 把 0..100% 输出映射到工程量。"""

    def __init__(self, gain, tau, dead=0.0, dt=0.1, y0=0.0):
        self.gain = gain
        self.tau = tau
        self.n = max(0, int(round(dead / dt)))
        self.buf = [0.0] * (self.n + 1)
        self.y = y0

    def step(self, u, dt):
        self.buf.append(u)
        ud = self.buf.pop(0)
        self.y += (self.gain * ud - self.y) * dt / self.tau
        return self.y


def run_loop(pid_cls, *, sp, o, dt, t_end, kp, ti, td=0.0, tdl=2.0,
             out_min=0.0, out_max=100.0, deadband=0.0, pvfilt=0.0, donpv=True):
    """跑一次闭环。返回 (t, sp, pv, out) 四个等长列表。"""
    c = pid_cls()
    t, ys, ss, us = [], [], [], []
    for i in range(int(round(t_end / dt))):
        now = i * dt
        pv = o.y
        r = c.execute(Run=True, Auto=True, SP=sp, PV=pv, Kp=kp, Ti=ti, Td=td,
                      TdLag=tdl, Ts=dt, OutMax=out_max, OutMin=out_min,
                      DeadBand=deadband, PvFilt=pvfilt, DOnPv=donpv)
        o.step(r['Out'], dt)
        t.append(now)
        ss.append(sp)
        ys.append(pv)
        us.append(r['Out'])
    return t, ss, ys, us


def metrics(t, sp, y, u):
    """超调、稳态误差、调节时间、末段振荡幅度。"""
    sp_f = sp[-1]
    overshoot = max(0.0, (max(y) - sp_f) / max(abs(sp_f), 1e-9) * 100.0)
    tail = max(1, int(len(y) * 0.1))
    last = y[-tail:]
    ss_err = sum(abs(v - sp_f) for v in last) / len(last)
    band = 0.02 * max(abs(sp_f), 1e-9)
    ts = None
    for i in range(len(y)):
        if all(abs(v - sp_f) <= band for v in y[i:]):
            ts = t[i]
            break
    return dict(overshoot=overshoot, ss_err=ss_err, ts=ts,
                ripple=max(last) - min(last), ymax=max(y),
                umax=max(u), umin=min(u))


def dump(name, m):
    ts = m['ts'] if m['ts'] is not None else float('nan')
    print(f'  {name:<26} 超调 {m["overshoot"]:6.2f}%  稳态误差 {m["ss_err"]:7.4f}  '
          f'调节 {ts:6.1f}s  末段波动 {m["ripple"]:.4f}  u∈[{m["umin"]:.1f},{m["umax"]:.1f}]')


def main():
    check = '--assert' in sys.argv
    PID = load_pid()
    dt = 0.1
    fails = []

    print('=' * 100)
    print('对象：一阶惯性 + 纯滞后  gain=2.0 °C/%  tau=30s  dead=5s（100% → 200 °C）')
    print('=' * 100)

    def obj():
        return PT1Delay(gain=2.0, tau=30.0, dead=5.0, dt=dt)

    # --- 1. 纯 P：按公式必然留稳态误差 y = Kp*K*(SP-y) ---
    t, s, y, u = run_loop(PID, sp=80.0, o=obj(), dt=dt, t_end=300, kp=4.0, ti=0.0)
    m1 = metrics(t, s, y, u)
    dump('P   (Kp=4, Ti=0)', m1)
    expect = 80.0 * 4 * 2 / (1 + 4 * 2)          # 理论稳态值 71.1
    if abs(y[-1] - expect) > 0.5:
        fails.append(f'纯 P 稳态值 {y[-1]:.2f} 与理论 {expect:.2f} 不符，P 增益或限幅有问题')
    if not (m1['ss_err'] > 1.0):
        fails.append('纯 P 应当留下明显稳态误差，实测却很小 —— 积分没关掉？')

    # --- 2. PI：稳态误差消除 ---
    t, s, y, u = run_loop(PID, sp=80.0, o=obj(), dt=dt, t_end=600, kp=2.0, ti=40.0)
    m2 = metrics(t, s, y, u)
    dump('PI  (Kp=2, Ti=40)', m2)
    if m2['ss_err'] > 0.5:
        fails.append(f'PI 稳态误差 {m2["ss_err"]:.3f} 超标（应 < 0.5）')

    # --- 3. PID：加入微分后响应更快，代价是允许一点点超调 ---
    t, s, y, u = run_loop(PID, sp=80.0, o=obj(), dt=dt, t_end=600,
                          kp=2.0, ti=40.0, td=6.0, tdl=3.0)
    m3 = metrics(t, s, y, u)
    dump('PID (Kp=2, Ti=40, Td=6)', m3)
    if m3['ss_err'] > 0.5:
        fails.append(f'PID 稳态误差 {m3["ss_err"]:.3f} 超标')
    if m3['ts'] is None:
        fails.append('PID 在 600s 内没有进入 ±2% 带')
    elif m2['ts'] is not None and m3['ts'] > m2['ts'] * 0.75:
        fails.append(f'PID 调节时间 {m3["ts"]:.1f}s 没有明显快于 PI {m2["ts"]:.1f}s')
    if m3['overshoot'] > 5.0:
        fails.append(f'PID 超调 {m3["overshoot"]:.1f}% 超过 5%')

    # --- 4. 抗饱和正向：从 0 冷启动，输出长时间顶在 100% ---
    # 这里刻意用 Kp=2 这种正常增益——饱和不是靠放大增益硬造出来的，
    # 而是"设定值 80 而 PV 还是 0"这一条就足够让输出顶满二十秒。
    PARAMS = dict(sp=80.0, dt=dt, t_end=600, kp=2.0, ti=40.0)
    t, s, y, u = run_loop(PID, o=obj(), **PARAMS)
    m4 = metrics(t, s, y, u)
    dump('抗饱和开', m4)

    # --- 5. 抗饱和反证：同一组参数，只把那行条件去掉 ---
    NOAW = load_pid_no_antiwindup()
    t, s, y, u = run_loop(NOAW, o=obj(), **PARAMS)
    m5 = metrics(t, s, y, u)
    dump('抗饱和关（对照组）', m5)

    print(f'  {"→ 超调对比":<26} {m4["overshoot"]:.1f}%  vs  {m5["overshoot"]:.1f}%'
          f'（同一组 Kp/Ti，只差抗饱和那一行）')
    if m4['overshoot'] > 5.0:
        fails.append(f'抗饱和打开时超调仍有 {m4["overshoot"]:.1f}%')
    if m5['overshoot'] < 8.0:
        fails.append(f'对照组超调只有 {m5["overshoot"]:.1f}%，说明该工况没真正触发积分饱和，用例无效')

    # --- 6. 无扰切换：自动跑稳 → 切手动（ManOut 取当前输出）→ 切回自动 ---
    o, c = obj(), PID()
    kw = dict(Run=True, SP=80.0, Kp=2.0, Ti=40.0, Ts=dt, OutMin=0.0, OutMax=100.0)
    for i in range(6000):                        # 600s 自动，彻底稳住
        r = c.execute(Auto=True, PV=o.y, **kw)
        o.step(r['Out'], dt)
    u_auto = r['Out']
    for i in range(500):                         # 50s 手动，ManOut 就是刚才的输出
        r = c.execute(Auto=False, ManOut=u_auto, PV=o.y, **kw)
        o.step(r['Out'], dt)
    before = r['Out']
    for i in range(5):                           # 切回自动，看前几拍
        r = c.execute(Auto=True, PV=o.y, **kw)
        o.step(r['Out'], dt)
        if i == 0:
            first = r['Out']
    jump = abs(first - before)
    print(f'  {"无扰切换 自动→手动→自动":<26} 切前 {before:.3f}%  首拍 {first:.3f}%  '
          f'跳变 {jump:.4f}%')
    if jump > 0.5:
        fails.append(f'手动→自动输出跳变 {jump:.2f}%，超过 0.5% 无扰要求')

    # --- 7. 死区：偏差落在死区内，输出不漂 ---
    c = PID()
    r0 = c.execute(Run=True, Auto=True, SP=50.0, PV=50.0, Kp=2.0, Ti=40.0,
                   Ts=dt, DeadBand=1.0, OutMin=0.0, OutMax=100.0)
    drift = 0.0
    for i in range(200):
        r = c.execute(Run=True, Auto=True, SP=50.0, PV=50.4, Kp=2.0, Ti=40.0,
                      Ts=dt, DeadBand=1.0, OutMin=0.0, OutMax=100.0)
        drift = max(drift, abs(r['Out'] - r0['Out']))
    print(f'  {"死区 (偏差0.4 < 死区1.0)":<26} 输出漂移 {drift:.6f}%')
    if drift > 1e-6:
        fails.append(f'死区未生效，输出漂移 {drift:.6f}%')

    # --- 8. 微分先行：SP 阶跃，PV 不动，D 必须不响应 ---
    def d_peak(donpv):
        c = PID()
        peak = 0.0
        for i in range(100):
            sp = 80.0 if i < 10 else 90.0        # 第 10 拍 SP 阶跃 +10
            r = c.execute(Run=True, Auto=True, SP=sp, PV=80.0, Kp=2.0, Ti=40.0,
                          Td=6.0, TdLag=3.0, Ts=dt, DOnPv=donpv,
                          OutMin=-100.0, OutMax=100.0)
            peak = max(peak, abs(r['D']))
        return peak
    p_on, p_off = d_peak(True), d_peak(False)
    print(f'  {"微分先行 (SP 阶跃 +10)":<26} D 峰值 {p_on:.4f}    关闭后 {p_off:.4f}')
    if p_on > 0.1:
        fails.append(f'微分先行失效：SP 阶跃时 D 仍有 {p_on:.2f}')
    if p_off < 5.0:
        fails.append(f'对照组 D 峰值只有 {p_off:.2f}，说明 SP 阶跃没被微分看到，用例无效')

    print('=' * 100)
    if fails:
        print('未通过：')
        for f in fails:
            print('  - ' + f)
        return 1 if check else 0
    print('全部通过：纯P静差符合理论 / PI 消差 / PID 更快 / 抗饱和有效 / 无扰 / 死区 / 微分先行')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
