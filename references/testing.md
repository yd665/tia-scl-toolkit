# 自动化测试

## 能做到什么，做不到什么

**能做到**：给定一组输入，验证块在一个或 N 个扫描周期后的输出是否符合预期。
**做不到**：发现你没想到的情况。自动化测试只能验证**你写下的断言**。

所以"自动找出程序中的问题"准确说法是：**自动找出"和你预期不符"的地方**。预期得你给。

## 三种技术路线

| 路线 | 工具 | 前提 | 能测什么 | 代价 |
|---|---|---|---|---|
| **A 静态检查** | `check_scl.py` | 无 | 形式缺陷：结构、引用、双线圈、TEMP 误用 | 零 |
| **B SCL→Python** | `scl2py.py` + `run_tests.py` | 无（只要源码） | 纯逻辑：PI 抗饱和、主备切换、报警时序 | 转译不支持的结构要跳过 |
| **C PLCSIM API** | PLCSIM Advanced Runtime API | 许可证 + PLCSIM 运行中 | 真实运行行为、扫描周期 | 重，且 PLCSIM 经典版无公开 API |

本技能实现 A 和 B。C 需要 PLCSIM **Advanced**（经典版 S7-PLCSIM V19 不提供公开 API）。

## B 的原理

```
.scl 源码
   ↓ 词法：剥注释、按 ; 和结构关键字切分
   ↓ 解析：抽 VAR 区、BEGIN 后的语句体
   ↓ 转译：IF→if、CASE→if/elif、FOR→range、#x→self.X
   ↓ 生成：class SCL_<块名>，带 execute(**inputs)
Python 类
```

### 关键转换规则

| SCL | Python | 说明 |
|---|---|---|
| `#x` | `self.X` | **按声明时的大小写归一化**（SCL 大小写不敏感） |
| `"DB_X".F` | `g_DB_X.F` | DB 全局实例 |
| `%I0.0` | `IO.read_bit('I', 0, 0)` | 过程映像 |
| `%Q0.0 := x` | `IO.write_bit('Q', 0, 0, x)` | 左值不能是函数调用 |
| `"FC_X"(...)` | `self.c_FC_X(...)` | FC 调用 |
| `"FC_X" := v` | `self._ret = v` | FC 返回值用块名赋值 |
| `x := (a = b)` | `x = (a == b)` | SCL 赋值用 `:=`，所以单独的 `=` 永远是比较 |
| `RETURN;` | `return {输出字典}` | SCL 的 RETURN 不丢输出 |
| `T#1s` | `1.0` | 秒 |
| `16#FF` | `255` | 十六进制 |

### 明确不支持

| 结构 | 原因 | 报错方式 |
|---|---|---|
| `RD_SYS_T` / `WR_SYS_T` / `R_TRIG` 等系统 FB | 依赖真实运行时 | 整块跳过，说明原因 |
| `=>` 输出参数 | 需要额外的临时变量机制 | 整块跳过 |
| 字符串函数、位切片、VARIANT | 转译复杂度高，收益低 | 整块跳过 |

**跳过不是静默失败**：`scl2py.py` 会打印 `[跳过] 块名: [第 N 行] 原因`，并且生成的文件仍会做 `compile()` 自检。

## 用例编写

### 单点用例

```json
{
  "name": "纯比例 Err=10 Kp=2 输出 20",
  "inputs": {"Enable": true, "PVOK": true, "SP": 50.0, "PV": 40.0,
             "Kp": 2.0, "Ti": 0.0, "Ts": 0.1, "OutMin": 0.0, "OutMax": 100.0},
  "expect": {"Out": 20.0}
}
```

`cycles` 可指定连跑几个周期（默认 1），用于验证积分累积。

### 时序用例（seq）

```json
{
  "name": "运行反馈 10s 超时后报故障",
  "seq": [
    {"inputs": {"Start": true, "RunFB": false}, "expect": {"Fault": false}},
    {"inputs": {"Start": true, "RunFB": false}, "expect": {"Fault": false}},
    {"inputs": {"Start": true, "RunFB": false}, "expect": {"Fault": true}}
  ]
}
```

每个 step 是一次扫描（`dt` 由文件级 `dt` 决定）。适合验证定时器、状态机、主备切换。

### 故障注入

```json
{"name": "1 号设备故障切备用",
 "seq": [
   {"inputs": {"M01Fault": false}, "expect": {"M01Cmd": true}},
   {"inputs": {"M01Fault": true},  "expect": {"M01Cmd": false, "M02Cmd": true}}
 ]}
```

### 过程映像

```json
{"block": "FC_IO_Read", "io": {"I1.4": true, "IW96": 16589}}
```

文件级 `io` 对所有用例生效，用例级 `io` 只对该用例生效（会先 reset）。

## 写用例的三条经验

### 1. 期望值自己先算一遍

实测教训：`Kp=0, Ti=10` 时输出不增，我以为是 bug，其实是 PI 公式 `Integ += Kp*Ts*Err/Ti` 里 Kp=0 本来就不积分。

**测试用例的期望值也是代码，也会错。** 失败时先怀疑用例。

### 2. 边界比正常值更能发现问题

| 类型 | 例子 |
|---|---|
| 限幅边界 | `Out` 刚好等于 `OutMax`、刚好超一点 |
| 零值/负值 | `Ti = 0`（取消积分）、`PV > SP`（反作用） |
| 故障注入 | 反馈丢失、传感器断线、通信超时 |
| 模式切换 | 手动→自动瞬间、启停瞬间 |

### 3. 一个用例只验一件事

失败时能立刻知道是哪个行为坏了。把"未使能"和"饱和"写在一个用例里，失败了还要猜。

## CI 集成

```bash
# 生成 + 测试 + 报告
python $S/scl2py.py . -o _gen || exit 1
python $S/run_tests.py cases/ --gen _gen --junit _gen/junit.xml
```

JUnit XML 可被 Jenkins / GitLab CI / GitHub Actions 直接消费：

```yaml
- name: PLC 单元测试
  run: |
    python scripts/scl2py.py . -o _gen
    python scripts/run_tests.py cases/ --gen _gen --junit junit.xml
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: plc-test-results
    path: junit.xml
```

**建议的退出码约定**（照 PLCSIM.UnitTest 的做法）：

| 退出码 | 含义 |
|---|---|
| 0 | 全部通过 |
| 1 | 有断言失败 |
| 2 | 基础设施错误（转译失败、模块加载不了） |

区分"代码错"和"环境错"很重要——CI 里环境问题不该报成代码 bug。

## 与 PLCSIM 的关系

| | Python 转译 | PLCSIM 仿真 |
|---|---|---|
| 速度 | 毫秒级 | 秒级 |
| 需要许可证 | 否 | 是 |
| 能测扫描周期 | 否（固定 dt） | 是 |
| 能测通信 | 否 | 是 |
| 能测硬件组态 | 否 | 是 |
| 可信度 | 中（验证的是转译后的模型） | 高 |

**建议**：日常回归用 Python（快、无依赖），里程碑用 PLCSIM 做整机验证。两者不互相替代。

**一个诚实的边界**：转译验证的是"翻译后的模型"，不是真实编译的块。如果转译器和 TIA 编译器对某条语句理解不一致，测试会通过但实际不对。所以转译器必须"不支持就报错"，绝不静默降级——这是它可信度的唯一来源。
