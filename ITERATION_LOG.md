# 技能迭代日志

记录本技能从 v0 到现在踩过的每一个坑，以及为什么这么设计。
看这份文件能省掉重踩一遍的时间。

---

## 版本历史

| 版本 | 日期 | 变更 |
|---|---|---|
| v0.1 | 2026-12-11 | 骨架 + `check_scl.py` 初版（24 条假错误） |
| v0.2 | 2026-12-11 | 检查器去噪：排除备份目录、改相对路径做键、W3 整条删除；错误降到 0 |
| v0.3 | 2026-12-11 | `scl2py.py` 打通，`FB_PI` 9 项行为测试通过 |
| v0.4 | 2026-12-11 | `run_tests.py` 表驱动 + JUnit；references 五篇文档 |
| v0.5 | 2026-12-11 | assets 四个模板；修复 W4 把块版本号当魔法数字 |
| v0.6 | 2026-12-11 | **加 LAD 能力**：`lang_plan.py` 语言选型 + `lad2xml.py` 生成器 + `lad_import.ps1` Openness 通道。探针块 7 网络编译 `Success` |
| v0.7 | 2026-12-11 | **修整数除法语义错**（手册抓到的真 bug）+ `chm_search.py` 手册检索器 + `references/scl-v5-vs-tia.md` |
| v0.8 | 2026-12-11 | **定时器打通**：从 TIA V19 模板库导出 269 个块 + 19 个 UDT，建成 77 条指令的端口库；`lad2xml.py` 支持 generic box + TON/TOF/TP，实测导入编译 0 错；新增 `references/standard-block-patterns.md` |
| v0.9 | 2026-12-11 | **方向修正**：从"审查工具链"改成"写程序技能"。新增 `scaffold.py`（描述 JSON → 完整骨架）、`references/project-scaffold.md`；回归基准改为技能自带示例工程；模板去项目化 |
| v1.0 | 2026-12-11 | **加控制类块 + 打通端到端导入**：参考 PID 手册与 S7-1200 入门手册，新增通用 PID / 顺序机 / 变频器三块及算法自测；`deploy_scl.py` + `scl_import.ps1` 打通「脚手架 → 真实 TIA 编译」；修正多重背景结构、FC 返回值、DB 位访问三处语法错。端到端实测 `errors=0` |
| v1.1 | 2026-12-11 | **审计修复 22 项**：整数除法大小写失效、_set_bit 16 位掩码毁 DWord、静默排除、Replace/ClearAll 无防护等 5 项严重 + 17 项中等；新增边缘语义回归用例（tests/fixtures/edge_cases） |
| v1.2 | 2026-12-13 | **审计 P0 三条**：① 目录排除规则抽成 `scripts/_pathrules.py`，三个脚本共用，**删掉「任意下划线开头」**（曾让 `_simrt`/`_dl` 下的工程静默失败）；② 新增 **E8 跨块双线圈** + `tests/fixtures/cross_coil` 哨兵 + `pathrules_unit_test.py` 39 项哨兵；③ `deploy_scl.py` 加副本路径校验（`--i-know` 才放行）、`--clear` 前自动快照到 `_snapshots/`、编译报告落盘 `_reports/<时间戳>/`。回归拆成 fast / full |
| v1.3 | 2026-12-13 | **审计 P1/P2 五条，全部真机验证**：④ `io_audit.py` + `io_audit.ps1` 点表↔组态比对（数字量按**通道数**而非分配位宽判合法，模拟量按通道均分判字/双字）；⑤ 转译**覆盖度声明**（`coverage.json` + `run_tests` 提示 + JUnit `<skipped>`，不再让「4 通过 0 失败」冒充全测完）；⑥ 工程状态 **S0/S1** 落 `状态.md`，S2 脚本永不写、状态只升不降；⑦ `diff_blocks.py` + `diff_blocks.ps1` 覆盖前三表 + **只读哈希自证**，`lad_import.ps1 -Replace` 强制先有差异报告；⑧ `--stamp-header` 编译通过后补修订记录 + **I5 改了没记账**提示 |
| v1.4 | 2026-12-13 | **补 E8 位区间盲区**（复审计第 4 轮发现）：E8 原只按**地址字符串**比对，`%QW64` 与 `%Q64.0` 被当成两个无关地址 —— 而 QW64 一次写掉 Q64.0–Q65.7，两块分写同一位运行时照样顶掉。改为先 `q_bit_range()` 把 `%QB/%QW/%QD/%Qx.y` 展开成位区间，再判重叠；`%Q64.8` 这类越界写法返回 None 不猜。新增 `tests/fixtures/overlap_write` 哨兵（字/双字/位/IO 豁免四类），回归 2f。回归 1–8 全过，`sample_project` 仍 0 错 0 警，脚手架自检 0 错 |
| v1.5 | 2026-12-13 | **真机回归 6 项通过后修掉 4 个缺陷**：① `looks_like_copy` 用子串匹配，`latest`/`copywriter` 这类正式工程会被判成副本（实测 `latest/mian` 命中 `test`，`--clear` 直接放行），改为「整段等于」或「段尾由 `_ - .` 引出」并向上看两级目录，放行时打 `[gate]` 行；② `warnings` 虚高 1 —— `r.Messages` 多个顶层条目各带 `WarningCount`，求和把汇总条目重复计入（V19 实测真 1 条、求和成 2），改为优先取 `Compiling finished` 汇总条目，并输出 `COUNT:` 溯源行；③ 编译 `errors=0` 但源码引用了组态不存在的 IO 点（如 1214C 写 `%QW80`）照样 PASS，现在报告与 `状态.md` 写「硬件点不存在=N 条」，新增 `--fail-on-hw-warning` 可判阻断（退出码 2、不升 S1）；④ `compile.txt` 中文路径按 GBK 解码成乱码（`F:\璞嗗寘…`），改为先 UTF-8 后回落 GBK |

---

## 踩过的坑

### 1. 同名备份文件静默覆盖正式文件 → 295 条假错误

**现象**：第一次跑检查器，报 295 条错误，全是"引用了不存在的字段"。

**根因**：`files` 字典用**文件名**做键。`scl_gbk/10_DB.scl` 和 `_bak_v0.1/10_DB.scl` 与正式文件同名，
后遍历到的把先遍历到的静默覆盖，于是 DB 定义是旧版、引用是新版，全部对不上。

**修复**：改用**相对路径**做键；同时排除 `TIA/`、`scl_gbk/`、`_bak*/`、`XRef.db`。

**教训**：只要做"多文件汇总"就必须先解决**文件身份**问题。文件名不是身份，路径才是。

---

### 2. 块定义正则行尾锚定 → 70 条假 E3

**现象**：所有 `FUNCTION "FC_X" : Word` 都被判成"调用未定义的块"。

**根因**：`BLOCK_DEF` 正则结尾写了 `\s*$`，只认不带返回类型的定义。
带返回类型的函数（`FUNCTION "FC_Eng2Raw" : Real`）一个都没识别到。

**修复**：改成 `(?:"([^"\n]+)"|([A-Za-z_\u4e00-\u9fff]\w*))`，并抽成 `iter_block_defs()` 生成器统一供各处使用。

**教训**：正则的**边界假设**是最大的 bug 来源。写 `$` 之前先问：真的所有情况都以这个结尾吗？

---

### 3. E6 把合法的同周期累积判成 bug → 13 条误报

**现象**：`#w := WORD#16#0000;` 之后 `#w := #w OR mask;` 被判成"TEMP 自引用"。

**根因**：判据太粗——只要出现 `#x := #x + ...` 就报。

**修复**：改成**首次出现即自引用且无外部初始化**才报。先赋初值再累积是同周期内的合法用法。

**教训**：报错规则要描述**意图**，不能只描述**形式**。

---

### 4. W3（未初始化变量）误报率 26/26 → 整条删除

**现象**：W3 报了 26 条，逐条核实全是误报。

**处理**：**整条规则删掉**。宁可少报，也不报假警告。

**教训**：假警告比漏报更伤。用户看三条假警告之后，就不再信任整个工具了。
一条规则的**精确率**低于 80% 就该删，不该调。

---

### 5. 转译器生成坏代码（4 轮）

| 生成结果 | 原因 | 修复 |
|---|---|---|
| `self.stLead = 1` | SCL 的 `=` 恒为比较（赋值用 `:=`） | `=` 一律转 `==` |
| `"FC_Eng2Raw" = 0` | FC 返回值用块名本身赋值 | 转 `self._ret = v` |
| `g_DB_IO.Circ1RunFB = %I0.0` | 物理地址没处理 | 建 `ProcessImage`，转 `IO.read_bit()` |
| `RD_SYS_T(OUT => self.dtlNow)` | 系统 FB 的 `=>` 参数没处理 | 正则识别，**明确拒绝并带行号** |

**教训**：转译器最危险的不是"转不出来"，而是"转出来能跑但语义错了"。
所以生成后立刻 `compile()` 自检，不支持的语法**直接报错不降级**。

---

### 6. `execute()` 返回 None → 测试全部 KeyError

**现象**：所有用例都在读 `out['Out']` 时崩。

**根因**：SCL 的 `RETURN;` 转成了裸 `return`，没返回输出字典。

**修复**：转成 `return {k: getattr(self, k) for k in self.OUTPUTS}`。

**教训**：跨语言转译时，**控制流语句的语义差异**最容易漏。`RETURN` 在 SCL 里不携带返回值，
但 Python 调用方需要结果——这个差异必须在转译层补上。

---

### 7. 测试用例本身写错 → 以为是程序 bug

**现象**：`Kp=0, Ti=10` 时断言输出递增，实际不增。我以为是 PI 实现错了。

**根因**：PI 公式 `Integ += Kp*Ts*Err/Ti`，`Kp=0` 本来就不积分。**用例错了，程序没错。**

**修复**：改成 `Kp=1.0`。

**教训**：**测试用例的期望值也是代码，也会错。**
测试失败时先手算一遍期望值，再怀疑被测代码。这一步能省掉一半的误判。

---

### 8. W4 把块版本号当魔法数字（模板自检时发现）

**现象**：用检查器扫自己的模板，报"魔法数字 0.1 出现 4 次"。
四处分别是 `FC_IO_ReadRaw` / `FC_SimRaw` / `FC_IO_Map` / `FC_IO_Write` 的 `VERSION : 0.1`。

**根因**：`VERSION : 0.1` 是块头属性，不是逻辑常量，W4 没排除。

**修复**：W4 跳过 `VERSION|TITLE|AUTHOR|FAMILY|NAME|COMMENT` 开头的属性行。

**教训**：**拿工具扫自己的产物**是最便宜的测试手段。
模板、示例、文档里的代码都要能被自己的检查器扫一遍——扫出来的问题往往就是用户会遇到的。

---

### 9. FlgNet 里 NameCon 的 UId 是引用，不是定义

**现象**：`lad2xml.py` 刚写完，第一个测试用例就报 `FlgNet 内 UId 重复：{'25','21','24','22'}`。

**根因**：FlgNet 里有两类 UId，我当成一类了：

```xml
<Part Name="Contact" UId="23">      <!-- 定义 -->
<Wire UId="28"><Powerrail/><NameCon UId="23" Name="in"/></Wire>
                              <!-- ↑ 引用，指向 Part 23 -->
```

每个 `NameCon` 都在重复它指向的 Part 的 UId。把引用也算定义，必然报重复。

**修复**：定义只统计 `Access` / `Part` / `Wire` 的 UId；`NameCon` / `IdentCon` 归入引用集，
单独检查"引用的 UId 是否真的存在"。

**教训**：数据模型里"定义"和"引用"必须分开建集合。
混在一起时，报出来的错误是"重复"，但真问题可能在别处——这会把人带偏。

---

### 10. Openness 的 Compile 不能用类型转换拿到

**现象**：导入成功（`IMPORT: ok`），编译报
`无法将 PlcSoftware 类型的值转换为 ICompilable 类型`。

**根因**：写了 `([Siemens.Engineering.Compiler.ICompilable]$plc).Compile()`。
PowerShell 的硬转换 `[Type]$x` 要求类型完全匹配，不匹配就抛异常；
而 `PlcSoftware` 是通过显式接口实现 `ICompilable` 的，硬转换过不去。

**修复**：走泛型服务：

```powershell
$comp = Get-ServiceOfType $plc ([Siemens.Engineering.Compiler.ICompilable])
$r = $comp.Compile()
```

**教训**：Openness 的大量能力挂在 `GetService<T>()` 后面，不在对象的公开方法上。
`$plc.Compile()` 看着能用，实际是 Openness 的扩展方法，PowerShell 反射调不到。

---

### 11. 备份目录要按前缀排除，不能精确匹配

**现象**：`lang_plan.py` 第一版，每个块在表里出现两次，行数还不一样（`FB_PI` 出现 59 行和 61 行各一次）。

**根因**：`EXCLUDE_DIRS` 里写的是 `_bak`，而实际目录叫 `_bak_v0.1_20261211`。
精确匹配排不掉，同一个块被扫两遍。

**修复**：改成前缀判断 `d.startswith('_bak')`。
这和 `check_scl.py` 里踩的第 1 个坑是同一类问题——**同一份代码里犯两次同样的错**，
说明"排除规则"该抽成公共函数，不要各写各的。

---

### 12. "行数少 → 推荐 LAD"把 OB 和报警块误判了

**现象**：`lang_plan.py` 建议 `Main`（OB1，13 行）和 `FC_Alarms`（24 行）用 LAD。

**根因**：规则 `score == 0 and lines <= 40 → LAD` 太粗。
- OB1 只有 8 条调用语句，没有任何逻辑，用 LAD 毫无意义
- `FC_Alarms` 是报警字逐位拼装，用 LAD 画出来是一串 MOVE 框，且位定义没法核对

**修复**：把判定改成有序命中，前面加两条硬规则：
OB 一律 SCL（调度块）；报警/镜像/参数类一律 SCL（位定义必须逐行可核对）。

**教训**：**结构比特征更可靠**。
块名和块类型里已经写着"这是什么"，比从代码内容反推准得多。

---

### 13. 裸 `AND` / `OR` 被当成字逻辑函数

**现象**：`FC_Alarms` 报"字逻辑运算×2"，`FB_PumpPair` 报×10，全是误报。

**根因**：正则 `\b(AND|OR|XOR)\s*\(` 想匹配函数调用，但 SCL 里布尔或写成
`("a" OR "b") OR ("c" OR "d")` ——`OR` 后面正好跟个括号，就匹配上了。

**修复**：字逻辑只认 `SHL|SHR|ROL|ROR|AND_W|OR_W|XOR_W`。
裸 `AND/OR/XOR` 在 SCL 里是布尔运算符，不该算特征。

**教训**：**运算符和同名函数在文本层面无法可靠区分**，除非语法分析。
正则做这种判断必须靠"命名约定"（`_W` 后缀）而不是靠"有没有括号"。

---

### 14. LAD 块永远不在源码里，扫源码扫不到

**现象**：`lang_plan.py` 跑完 14 个块，用户工程里明明有个 LAD 块 `FC_FlowControl`，表里一个字都没有。

**根因**：这不是 bug，是 LAD 的本质——**它没有文本源**。
`FC_FlowControl` 是 XML 导入生成的块，工程目录里没有对应的 `.scl` 文件。
任何"扫源码"的工具都看不见它。

**修复**：加 `--blocks-from`，把 Openness `-List` 读出的真实块清单融进来，
并把"工程里有、源码里没有的非 SCL 块"单独列成一栏。

**教训**：这个坑最值得记，因为它不是实现错误，是**认知错误**——
我一开始把"扫描源码"等同于"看工程全貌"，这两件事在 LAD 存在时根本不成立。
**工具的输出范围必须和它的输入范围匹配**，不匹配就要显式提示，不能沉默。

---

### 15. 整数除法被译成真除法 → 测试静默假通过

**发现方式**：翻《西门子 SCL 中文手册》的「技巧与秘诀」章节，看到"两整数相除结果是实数格式"，
回来写了 4 行 SCL 一测，果然翻车。

**现象**：

```scl
#naive := #a / #b;                        // a,b 是 Int，naive 是 Real
#fixed := INT_TO_REAL(#a) / INT_TO_REAL(#b);
```

`a=7, b=2` 时，转译产物给出 `naive=3.5`，而 PLC 是 **3.0**。

**根因**：SCL 的除法结果类型由**操作数**决定，不由目标变量决定。
编译器把 `a / b` 生成成 `INT_TO_REAL(a / b)` —— **先整除、再转 Real**。
Python 的 `/` 是真除法，直接照搬就对不上。

**为什么危险**：这不是崩溃，是给你一个"看起来很合理"的错值。
测试断言写成 `3.5` 就会通过——**错的东西被固化进测试基线**，比报错严重得多。

**修复**：加 `_int_div()`，识别两侧都是整数类型的 `/`，包成 `_idiv(a, b)`。

```python
def _idiv(a, b):                    # 向零截断，不是向下取整
    q = abs(int(a)) // abs(int(b))
    return q if (a >= 0) == (b >= 0) else -q
```

**注意不能用 `//`**：`-7 / 2` 在 PLC 里是 -3（向零截断），Python 的 `-7 // 2` 是 -4（向下取整）。

**验证**：`(7,2)→3.0` / `(9,3)→3.0` / `(-7,2)→-3.0` / `(1,3)→0.0` 四例全对；
真实工程里唯一那处 `#Ts / 3600.0` 含小数点，正确地没被改写，无假阳性。

**教训**：**转译器的每一个运算符都要问一次"SCL 和 Python 语义一样吗"**。
`+ - * /` 里只有 `/` 不同，但就是这一个不同会毁掉整条测试链的可信度。
另外——**翻手册是高效手段**，比自己逐条怀疑快得多。

### 16. Void 类型 FC 没有 `RETURN` 时 `execute()` 返回 `None`

**现象**：转译一个 `FUNCTION ... : Void` 且块内没有 `RETURN;` 的块，
`execute()` 返回 `None`，测试里写 `r['naive']` 直接 `TypeError: 'NoneType' object is not subscriptable`。

**根因**：结束处的返回逻辑只对 FC 写 `return self._ret`，而 `_ret` 只有 `RETURN;` 语句才会赋值。
FB 那条分支返回输出字典，所以 FB 不受影响——**只有 Void FC 踩到**。

**修复**：

```python
if self._ret is not None:
    return self._ret
return {k: getattr(self, k) for k in self.OUTPUTS}
```

**教训**：`return self._ret` 这种"路径依赖"的写法要检查所有分支。
默认行为应该是"返回全部输出"，而不是"返回一个可能为 None 的东西"。

---

## 关于西门子 CHM 手册

`references/scl-v5-vs-tia.md` 是配套的判定表，这里只说方法：

**《西门子 SCL 中文手册》是 V5.3 SP1（2006 年，STEP 7 + S7-300/400），不是 TIA 手册。**
但语言内核（语法 / 数据类型 / 标准函数 / 表达式语义）跨版本几乎没变，所以**语义层面的坑可以查它**，
硬件与平台层面的（定时器型号、AT、下载、编译选项）不能查它。

配套的 `chm_search.py` 是通用工具，任何 `.chm` 都能查：

```bash
python scripts/chm_search.py toc    "<手册>.chm"     # 382 项目录
python scripts/chm_search.py search "<手册>.chm" 整数除法
python scripts/chm_search.py show   "<手册>.chm" 两整数相除
```

**踩到的坑**：`hh.exe -decompile` 是 GUI 程序的批处理模式，**退出码不可靠**，
不能靠返回值判断解包完成。改成"数文件数量连续两次不变"才算完成。
另一个是页面解码——几百个页面是 GBK，必须先 `\r\n` 归一化再按行切，
否则整页会被切成"看起来是空行"的行，标题和检索片段全空。

**一句话结论**：手册最有价值的不是它写了什么，而是**它会让你去验证什么**。
这次就是看了它一句话，才发现自己工具里躺着一个静默错。

---

### 17. FB 不能有 `Return` 段，FC 不能有 `Static` 段

**现象**：加定时器支持后，导入报
`FB_LadTimerProbe: The Openness import failed: "Return"部分对此块无效。`
改掉 Return 之后，旧的 FC 探针又报 `"Static"部分对此块无效。`

**根因**：`build_interface()` 无论块类型都输出 `Return` 段（还额外给 FB 硬塞了个 `Static`）。
但三种块的接口段完全不同：

| 块 | Static | Return |
|---|---|---|
| FC | ❌ | ✅ |
| FB | ✅ | ❌ |
| OB | ❌ | ❌ |

**修复**：`build_interface(iface, btype)` 按块类型拼段落。

**教训**：**"复制一份能跑的样例"只对了一半**。我照 FC 样例做出了能编译的 FC，
就以为骨架对了，其实骨架里藏着"FC 专属"的段。换块类型必须重新对照真实导出，
不能假设结构通用。

### 18. 定时器的 `ET` 端口不能悬空

**现象**：导入报
`The connection with the name 'ET' is not connected to the object with the UID '24'.`

**根因**：我按"用不到的端口就不连"的直觉生成，但 TON 的 `ET` 是必须连的。
真实导出里它接的是 `<OpenCon UId="56"/>` —— 一个"悬空连接"元素。

**修复**：加 `Net.wire_open()`，`ET` 没指定变量时自动接 `OpenCon`；`Q` 无人接收时同理。

**教训**：LAD 和 SCL 不一样——**SCL 里不用的输出就是没用，LAD 里不用的输出端口是"断线"，TIA 不允许**。
凡是"盒子上有引脚"的东西，都得给个去处，哪怕是悬空端。

### 19. `Add` 缺 `Card`（基数）模板参数

**现象**：`The node 'TemplateValue' with the name 'Card' and the type 'cardinality' is missing
at the element 'Add' with UID '21'.`

**根因**：可变参数指令（Add/Sub/Mul/And/Or/Move/O…）必须显式声明输入个数。
端口库统计出了 `Card` 这个参数，但生成器没有自动填。

**修复**：`call()` 里若该指令的模板参数含 `Card`，按实际用到的 `in1..inN` 个数自动填（至少 2）。

**教训**：端口库不只用来查"端口名对不对"，它还告诉你**这条指令必填哪些模板参数**。
统计出来的东西要全部用上，只用来校验拼写是浪费。

### 20. Openness 的 Compile 结果消息是嵌套的

**现象**：编译明明有 14 条警告，脚本打印出来是两行 `  []`，还报"2 条消息"。

**根因**：`Compile()` 返回的 `CompilerResult.Messages` 是**每台设备一个子结果**，
真正的消息在子结果的 `Messages` 里。在顶层读 `Severity` / `Text` 全是空，
于是把"子结果个数"当成了警告数。

**修复**：`Flatten-Messages` 递归摊平；错误/警告总数直接取顶层每个子结果的
`ErrorCount` / `WarningCount` 求和（这两个字段才是准的）。

**教训**：**"能读到对象"不等于"读到了内容"**。打印出来是空的时候，
先 `Get-Member` 看它到底是什么类型，别急着当"没有消息"。

另外这条顺带纠正了一个判断标准：模板工程本身带十几条历史警告，
所以 `STATE` 永远是 `Warning`，**"编译成功"的判据是 `errors=0`，不是 `STATE=Success`**。

### 21. `box` 被 `coil` 抢走，指令整个丢失

**现象**：`{"box": {"name":"Eq",...}, "coil": "#Alarm"}` 生成的网络里只有线圈，
`Eq` 一个都没出现。生成器也不报错。

**根因**：`build_network` 的分支顺序是 `timer → coil → move → box`，
`coil` 排在 `box` 前面就先把 `out` 吃掉了。这和"LAD 块扫不到"是同一类错误：
**判定顺序 = 语义优先级**，顺序错了会静默丢功能。

**修复**：顺序改为 `timer → box → coil → move`，并把 `box` 的结果接到 `coil`。

**教训**：`if/elif` 链处理"可共存的键"时，**顺序就是语义**。
每加一种 tail 类型，都要回头检查它和已有类型的共存关系。
最好的防呆是"生成完把指令统计打出来"——这次就是看到 `Eq` 计数为 0 才发现的。

---

## 实测数据

### 换热站工程（`D:\搭子工作区\测试\换热站PLC`，9 个 SCL 文件 / 27 个块 / 13 个 DB）

```
静态检查    0 错误 / 19 警告 / 1 提示
转译        28 个类成功，2 个跳过（FC_TimeBase、FC_Compute，均因 => 参数）
表驱动测试  6 通过 / 0 失败
```

警告分布：W4 魔法数字 10 条（最多，优先级最低）、W7 缺 REGION 3 条、W1 除法 1 条、W5 命名 1 条、W8 硬编码下标 1 条。

其中 W7（`FB_PI` / `FB_ClimateCurve` / `FB_PumpPair` 未分区）是**真实的架构缺陷**，不是误报。

### 哨兵文件（`tests/fixtures/bad/bad_all.scl`，故意埋 6 个错）

| 编号 | 内容 | 抓到 |
|---|---|---|
| E1 | IF 缺 END_IF | ✓ 行号 74 |
| E2 | 引用不存在的 DB 字段 | ✓ 行号 55 |
| E4 | 双线圈 | ✓ 行号 61 |
| E5 | 数组下标越界 | ✓ 行号 58 |
| E6 | TEMP 自引用 | ✓ 行号 36 |
| E7 | 大小写不同的重复定义 | ✓ 行号 50 |

6/6 全中，行号准确。改检查器后必须回归这个文件。

### 模板自检（`assets/`）

38 条 E2/E3 —— 全部是"模板引用了你自己还没建的 DB"，属预期。
0 条 E1/E6/E7 —— 说明模板结构本身干净。

### LAD 生成通道（v0.6 新增，v0.6 实测）

**结构探针**：`tests/probes/probe_lad.json` → 7 个网络，只引用物理地址和字面量，不碰任何 DB 变量。
这样编译报错就一定是结构问题，不会是变量名问题。

| 网络 | 覆盖的语法 |
|---|---|
| N1 | 常开触点 → 线圈（Address access） |
| N2 | 常闭触点 → 线圈（Negated） |
| N3 | 两个比较并联 → 置位线圈（O 门 + Eq + Lt + SCoil） |
| N4 | 常开 → 复位线圈（RCoil） |
| N5 | 无条件 MOVE 字面量（LiteralConstant + Move + 电源轨直连 en） |
| N6 | 三触点串联（与门靠连线展开，不生成 A 指令） |
| N7 | 串联套并联 `(A 或 B) 且 C`（嵌套展开） |

**结果**：导入副本工程 `D:\tia_smoke\dryrun_20261201\换热站机组_V1`，
编译 `STATE: Success`，`ProgrammingLanguage` 读回为 `LAD`。

**语言规划实测**（换热站工程 14 个块）：建议 SCL 14 个、LAD 0 个。
——这个结论是对的：源码里那 14 个块确实都该 SCL。
唯一用 LAD 的 `FC_FlowControl` 不在源码内，由 `--blocks-from` 那一栏单独列出。

**Openness 探测**（副本工程）：读出 20 个块，含 `FC_FlowControl|FC|LAD|100`。
这是唯一能看到 LAD 块的途径。

### 指令端口库（v0.8，来源：TIA V19 商用模板库）

用的教材是「1000.博途标准程序模板（集各种块）」，一个 321 个块的真工程。
操作流程：复制到本地 → Openness `-Export` 全量导出 → 解析 269 个 XML 的 FlgNet。

| 项 | 数字 |
|---|---|
| 工程块总数 | 321 |
| 导出成功 | 269 |
| 导出跳过 | 52（系统块 / 无法导出，见下） |
| 语言分布 | LAD 188 / SCL 93 / STL 24 / DB 11 / FBD 5 |
| 提取到的指令种类 | **77** |
| TON 出现次数 | 94（另有 TOF 11、TP 6、CoilTON 6） |

导出的 52 个跳过项里，大部分是 `诊断PLC`、`检查Profinet设备是否正常` 这类
引用了系统/库块的块。这些不影响端口库——77 条指令已经覆盖了日常回路的绝大多数。

**端口库的价值不只是"能生成定时器"**，而是：
1. 端口名拼错在生成阶段就报错，不用等 TIA
2. 知道每条指令必填哪些模板参数（`Card` / `SrcType` / `time_type`）
3. 新指令不用改代码，`out.box` 直接写就行

**定时器探针实测**（`tests/probes/probe_timer.json`，6 个网络）：
TON×2 + TP×1 + Add + Div + Eq，导入模板工程副本后
`IMPORT: ok`、`STATE: Warning errors=0 warnings=15`、`RESULT: PASS (0 errors)`。
15 条警告是模板工程自带的历史警告，与本块无关。

---

## 已知限制（明确不做，别指望）

| 限制 | 原因 |
|---|---|
| 不检查 LAD 块 | 导出的 XML 能读，但没有做 LAD 的静态检查规则 |
| 不能把 LAD 转成 SCL | 没有可靠的 LAD→SCL 反向翻译，只能人工重写 |
| 不能改已有块的语言 | TIA 限制：块里有程序就不能改语言，Openness 也绕不过 |
| 不生成 FBD / STL / GRAPH | 只有 FlgNet（LAD）的结构样例 |
| LAD 支持 77 条指令中的常用子集 | 触点/线圈/比较/算术/定时器/转换/数据搬运已实测；计数器与字符串指令未做 |
| LAD 只能模板级拼接 | 复杂逻辑靠 JSON 嵌套表达，但不能表达"多线圈共享中间结果"这类任意图 |
| 不替代 TIA 编译 | 编译器才是权威，本工具只拦"一眼就知道错"的 |
| 不转译系统 FB | `RD_SYS_T` / `RD_LOC_T` 等依赖 PLC 时钟，转出来是假的 |
| ~~不转译 `=>` 输出参数~~ | **v0.9 已修**：`_named_args` 拆出输出端口，用临时变量接返回值再逐个回写。v1.0 骨架里大量使用并实测通过 |
| 不处理字符串函数 | SCL 的 `CONCAT` / `LEFT` 与 Python 语义不同 |
| 不处理位切片 | `%IW96.X0` 这类物理地址访问需要额外的位寻址模型；**DB 字段的 `.%Xn` 位访问已支持** |
| 不碰安全功能 | F-CPU 的 F 块有独立的编译与校验规则，且涉及授权与法律责任，详见 `references/control-blocks.md` 第 5 节 |
| 不做通讯组态自动化 | GSD/设备名/IP/报文/IO 地址依赖现场硬件与固件版本，只能在 TIA 图形界面配 |

**LAD 生成的一个隐藏风险**：`lad2xml.py` 的 `validate_xml()` 只能保证 XML 良构、
UId 不重复、引用不悬空。它**保证不了 TIA 认这个结构**。
所以改了 FlgNet 相关代码，必须在 TIA 副本工程上真编译一次，
判据是 `RESULT: PASS (0 errors)`——**不是 `STATE: Success`**，
因为工程自带历史警告时 `STATE` 永远是 `Warning`。

---

## 方向修正（v0.9）

**问题**：这个技能原来是围绕"审查一个已有工程"建的——description 首位是静态检查，
标题是"SCL 工程化工具链"，回归基准指向某个具体项目。用它写一个新程序，还得自己从模板里手抄。

**真正的定位应该是"写 S7-1200 程序"**：用户要的是从需求到能编译的工程，
检查与测试是保证质量的环节，不是技能的全部。

### 改了什么

1. **新增 `scaffold.py`**：一份项目描述 JSON（CPU、IO 点表、设备清单、报警清单）→
   7 个 SCL 文件 + 测试用例 + 方案说明。生成完自动跑一遍静态检查自检。
2. **SKILL.md 重写**：主线是"描述 → 骨架 → 填逻辑 → 过质量门 → 进 TIA"五步；
   六个脚本降级为流程中的工具，不再是并列的功能清单。
3. **回归基准自洽**：`tests/fixtures/sample_project` 是脚手架生成的示例工程，
   不再指向任何用户项目。换台机器、换个用户都能跑。
4. **模板去项目化**：原模板里是某个特定工艺的位号（供水温度、循环泵 1/2…），
   现在换成通用设备命名（M01/V01/C01）。删除 `template_io_map.scl`——
   它和脚手架生成的 `31_FC_IO.scl` 重复，两份实现必然分叉。

### 教训

**工具的输出范围必须匹配它的输入范围。** 技能只认 `.scl` 文本，
但用户的工程里有 LAD 块（没有文本源），于是"扫描"看不见一部分程序。
同理，技能如果只做"审查"，用户拿着它就没法"写"。

**回归基准不能依赖外部项目。** 指向某个用户工程意味着：那个工程一改，基准就漂；
换个用户，基准直接不存在。基准必须是技能自带的、可重复生成的。

---

## v0.9 踩的坑（全部是写脚手架时被自己的工具抓出来的）

### 坑 1：`=>` 输出参数一直是被拒绝的

`scl2py.py` 里有一句 `if '=>' in s: raise UnsupportedSCL(...)`，理由是"参数绑定语义复杂"。

实际写设备块时才发现：**`=>` 是西门子推荐的输出接法**，不用它就得给每个输出加一行赋值。
设备块 `Out => "DB_IO".M01Out` 是标准写法，拒绝它等于把所有正常代码判死。

改法：`_named_args` 拆成两部分——`a := 1` 进关键字参数，`a => x` 生成一条赋值语句。
FC 的返回是输出字典，取 `_r0['a']` 赋给目标；FB 实例的输出就是实例属性，直接搬。

### 坑 2：跨块调用从来没有被实现过

生成的代码里一直有 `self.c_<块名>(...)`，但类里**没有这个方法**。
之前的工程全是单块独立测试，从没触发过，所以一直没暴露。

改法：注册所有成功转译的块到 `_BLOCKS`，用 `__getattr__` 动态接 `c_` 前缀。
同一个调用点复用同一个实例，FB 的状态语义才接近真机。

**第一次做这个改动时把被跳过的块也注册了**，于是 `SCL_FC_TimeBase` 未定义 → NameError。
只注册 `ok_blocks`。固化下来的教训：**注册表只登记真的存在的东西**。

### 坑 3：`_split_struct` 遇到 REGION 就崩

模式表里有一条 `r'^(REGION\b.*)$'`——只有一个捕获组，而代码取 `m.group(2)`。
于是只要源码里出现 `REGION`（正是我们推荐的写法），转译器直接 IndexError。

REGION 是整条语句，本来就不该进"头+体"拆分函数。删掉这条。

### 坑 4：`TON_TIME` 不被认成定时器

`TIMER_TYPES` 只有 `{'ton','tof','tonr'}`。而 TIA 里声明定时器实例写的是
`StartTimer : TON_TIME;`，类型名是 `ton_time`，不在集合里。

后果：定时器调用被当成普通函数，生成 `self.StartTimer(IN = ..., PT := ...)`——
Python 语法错，第二次 `:=` 根本没转。报错信息是 "positional argument follows keyword argument"，
和真正的原因差得很远。

补 `ton_time / tof_time / tonr_time / tp_time / iec_timer`，并新写 `TPTimer`
（脉冲定时器：上升沿触发、固定宽度输出，和 TON 的"IN 一直为 1 就为 1"完全不同）。

### 坑 5：多重背景的 DB 字段被判"不存在"

检查器的 `FIELD_DEF` 正则只接受不带引号的类型，于是 `M01 : "FB_Motor";` 匹配失败，
`DB_Dev.M01` 被报 E2"字段不存在"。

这类误报最伤：它会让用户去改本来正确的代码。正则的类型部分改成允许 `"..."`。

### 坑 6：全局 DB 实例化早于块定义

`g_DB_Dev = DB_Dev()` 原来紧跟在 DB 类定义后面，而 `DB_Dev.__init__` 里要
`self.M01 = SCL_FB_Motor()`——那时 FB 类还没定义，NameError。

把全局实例统一挪到文件末尾（块定义 + `_BLOCKS` 注册之后）。

### 坑 7：位访问 `Word.0` 在 Python 里不存在

`"DB_Alarms".AlarmWord.0 := TRUE;` 是合法 SCL，转成 `g_DB_Alarms.AlarmWord.0 = True` 直接语法错。

补 `_set_bit(obj, field, bit, on)` 和 `_get_bit`，做读-改-写并掩到 16 位。

### 坑 8：`VAR CONSTANT` 的常量保护从来没生效

`_constant_vars` 里的正则是 `VAR_CONSTANT`（带下划线），而 SCL 写的是 `VAR CONSTANT`（空格）。
**这条保护从写下来那天起就没匹配到任何东西**，所以"常量做分母"一直被报 W1。

同时 W4 把常量定义行（`RAW_SPAN : Real := 27648.0`）当魔数。把 `VAR CONSTANT` 区也纳入
`_is_logic_line` 的掩码范围。

这两个坑合起来说明一件事：**检查器的"已修"必须用生成物去验证**。
改完拿脚手架生成的骨架一跑，0 错误 0 警告；之前拿着别的工程跑，这些都被别的噪音盖住了。

### 坑 9：脚手架自己拼出语法垃圾

设备没给反馈点时，代码写成 `f'"DB_IO".{dev.get("run_fb") or ("NOT FALSE")}'`，
拼出来是 `"DB_IO".NOT FALSE`——TIA 只会报"未知变量"，看不出是脚手架拼错了。

改成 `bind()` 函数：有点名就 `"DB_IO".<点名>`，没有就落一个明确的常量 `FALSE`。

### 坑 10：DO 点与设备输出字段重复

一开始 `DB_IO` 里既有 DO 点 `M01Out`，又有设备字段 `M01Out`（由 `<Dev>Out` 生成），
两套影子字段——"输出到底看哪个"变成扯皮，且总有一套没人写（W2 报告）。

改成：**只有 DO 点，设备块的输出直连 DO 点**，不再生成 `Out/OutOpen/OutClose` 影子字段。

### 坑 11：语言规划把设备块判成 LAD

`lang_plan.py` 拿示例工程跑，`FB_Motor`（32 行）被建议 **LAD**，理由是"纯布尔逻辑、行数少"。

但它是设备块，里面有一个 `TON_TIME` 做启动延时确认，而**启动延时恰恰是最需要被
单元测试覆盖的部分**。这个建议等于让用户把最该测的块变成测不了的块。

根因：判定规则只看"有没有循环/CASE/浮点/数组"，没看"有没有定时器"。
时序逻辑在 LAD 里画得出来，但画出来就进不了 `scl2py` 的测试链路。

补两条规则（优先级在"纯布尔→LAD"之前）：

1. 块内含定时器/计数器实例（`TON/TOF/TP/TONR/*_TIME/IEC_TIMER/CTU/CTD/CTUD`）→ SCL
2. 块名含 `analog/scale/conv/eng` → SCL（数值处理，LAD 只能串一串数学框）

修完示例工程 13 个块全建议 SCL，理由都对；另写一个 6 行纯布尔灯控块验证，仍正确建议 LAD。

**教训**：判定规则里的"纯布尔"不等于"适合 LAD"。
**要问的是"这块要不要被测试"，不是"这块画不画得出来"。**

---

## v1.0：控制类块 + 端到端导入通道

### 两份 PDF 用到哪里

| 文档 | 页数 | 实际用上的内容 |
|---|---|---|
| `s71500_pid_control_function_manual_zh-CHS.pdf` | 约 470 | 第 4 章控制原理、`CONT_C` 参数语义、脉冲控制器 FB43、参数整定步骤；第 390 页起的参数说明用来对齐 `FB_PID` 的端口命名 |
| `s71200_getting_started_zh-CHS.pdf` | — | 硬件组态/通讯入门，主要用来确认**哪些事情必须在 TIA 图形界面做**，从而划清技能边界 |

结论：PID 手册值得抄的是**算法语义**（偏差处理、积分项、抗饱和、无扰切换、死区），
不是 `PID_Compact` 的用法——技能里要的是能被离线转译和闭环测试的纯 SCL 块，
系统块转不出来也测不了。入门手册反过来证明了通讯组态不该自动化。

### 用户问的五个方向，怎么取舍

| 方向 | 做不做 | 理由 |
|---|---|---|
| 变频器通讯控制 | **做** | 控制字/状态字/轮询/超时/诊断码都是纯逻辑，可转译可测试 → `template_drive.scl` |
| 连续调节（PID 自己搭） | **做** | 位置式 PID，和 CONT_C 语义对齐但用纯 SCL 写 → `template_pid.scl` |
| 多步顺序机 | **做** | 步号/步计时/超时分支/暂停/单步都是通用状态机 → `template_seq.scl` |
| 通讯组态 | **不做** | GSD、设备名、IP、报文、IO 地址依赖硬件与固件，只能在 TIA 点；改成给"要填什么"清单 |
| F-CPU 安全块 | **不做** | F 块只能 FBD/LAD 在安全编辑器写，带 F 签名；Openness 导不进未经安全编译的 F 块；还涉及授权、风险评估与法律责任 |

三块都是**通用块**，不含任何项目词汇，接不接线由工艺层决定。
`scaffold.py` 用 `control_blocks: ["pid","seq","drive"]` 按需复制进工程。

### 端到端导入：8 轮失败才通

| 轮次 | 现象 | 根因 |
|---|---|---|
| 1 | `lad_import.ps1 -Xml` 导 .scl 无反应 | 它是 SimaticML XML 通道，SCL 源码必须走"外部源"→ 生成块 |
| 2 | `scl_import.ps1` 首版 `ExternalSourceGroup` 取错 | 用反射探针 `probe_es.ps1` 查到正确的 `PlcSoftware.ExternalSourceGroup.ExternalSources` |
| 3 | 导入顺序导致块生成失败 | 加 `block_kind()` 按 `FB → DB → FC → OB` 排序 |
| 4 | `DATA_BLOCK "X" "FB_Y"` 生成空 DB | 外部源不认实例 DB 语法，改走 `CreateInstanceDB` |
| 5 | `CreateInstanceDB` 报语法错 | PS 5.1 按 GBK 解码无 BOM 文件，中文注释把脚本弄崩 → 全 ASCII |
| 6 | 建 DB 时 FB 还没接口 | 改成生成后**先预编译**再建实例 DB，并手动给编号 |
| 7 | 50 个错：`Invalid function block call '"DB_Dev".M01'` | **骨架结构错**：多重背景只能在 FB Static 段用 `#实例名(...)` 调用，FC 装不了实例 |
| 8 | 11 个错 | `FC` 返回值要用 `#FC名 :=`，DB 位访问要用 `.%X0`（V5 手册的写法在 TIA 不成立） |

第 9 轮：`STATE: Warning errors=0 RESULT: PASS`。
顶层 `STATE` 是 Warning 是因为工程历史里有硬件 IO 警告，**判成功只看 `errors=0`**。

补一轮：一次建 4 个实例 DB 时又踩两个坑——PowerShell `-File` 方式下
`[string[]]` 参数不能重复给（报 `ParameterAlreadyBound`），改成逗号拼接后
又被当成**单个**字符串（`-File` 不拆逗号）；同时 `CreateInstanceDB` 的编号写死 100，
第二个就撞号。最终在 `scl_import.ps1` 里自己 `-split ','` 并递增找空号，
实测 `DB100 / DB101 / DB102 / DB103` 四个都建成，编译仍 `errors=0`。

### 工具链因此修掉的缺陷

1. `scl2py.py` 数学函数缺 `ABS/LIMIT/SQRT/LN/EXPT` → 补齐并加 `_limit`、`_scl_abs` 等运行时辅助
2. `=>` 输出参数（本轮之前已修，这次在骨架里大规模使用，验证有效）
3. `REGION` 使转译器崩溃（旧坑，回归守住）
4. `self.instances` 是**从未被赋值的死集合** → 改成 `dict[变量名, FB名]`，配合 `__getattr__` 延迟实例化
5. `#实例名(...)` 多重背景调用掉进赋值分支生成语法垃圾 → 新增专用分支，走 `execute()` + 输出回写
6. `#FC名 :=` 返回值赋值不认 → `expr()` 加规则映射到 `self._ret`
7. `//@instance-db` 声明在 `strip_comments` 后丢失 → 转译前先抓，生成 `_INSTANCE_DBS` 和 `g_<DB>`
8. `check_scl.py` 不认实例 DB 成员 → 解析声明行，把 FB Static 字段并入 `db_fields`
9. `check_scl.py` E3 把实例 DB 调用当未定义块 → 用 `block_kind` 放行
10. `deploy_scl.py` 不处理编码/顺序 → 加 GBK+CRLF 转码、依赖排序、`--inst`
11. PowerShell 中文注释 → 全 ASCII
12. 多实例 DB：`-InstanceDB` 重复传报 `ParameterAlreadyBound`，逗号拼接在 `-File` 下不拆数组 →
    `deploy_scl.py` 一次传逗号串、`scl_import.ps1` 自己 split；编号写死 100 → 递增找空号

### 实测数据（v1.0）

| 项目 | 结果 |
|---|---|
| 端到端导入（10 个 .scl + 实例 DB） | `errors=0  warnings=2`，`RESULT: PASS` |
| 脚手架本地检查 | 0 错 / 2 警（仅 W4 跨块魔法数字；给三个模板补 REGION 后 W7 已消除） |
| 脚手架转译 | 1245 行 Python，无跳过块 |
| 表驱动用例 | 4/4 通过 |
| PID 闭环自测 | 7 项通过；抗饱和把超调 11.27% 压到 0.00%，无扰切换跳变 0.0000% |
| 顺序机单测 | 11/11 |
| 变频器单测 | 11/11 |
| 回归 1~8 | 全部符合期望 |

---

## 下一步可以做的

1. **S7-1500 优化访问的 DB 结构解析**：目前 `parse_dbs` 对 `{ S7_Optimized_Access := 'TRUE' }` 只做透传，
   嵌套 STRUCT 的字段路径没展开成 `DB.Field.Sub`。
2. **LAD 的 SCL 等价改写建议**：把 LAD 块导出成 SCL 后能测，但自动改写不可靠，只能人工。
3. **用例生成器**：从 DB 的边界值（量程上下限、报警阈值）自动生成测试用例骨架。
4. **报警字的位冲突检查**：`AlmWord1.0` 与 `AlmWord1.1` 若在同一 IF 里被覆盖写，目前查不出来。

---

## v1.2（2026-12-13）审计修复：三个坑的真身

### 13. `scl2py` 用 `startswith('_')` 排除「任意下划线目录」→ 工程放在 `_xxx` 下静默失败

**现象**：同一批 10 个 `.scl` 换目录名跑转译，`chkascii` / `核查二` / `tiacheck` 都出 1271 行，
而 `_skill核查_tia-scl` / `_undercheck` 一律报「没有找到 .scl 文件」，不报错、不列被跳过的文件。
**根因**：`scl2py.py:1435` 的排除条件是 `not any(x.lower() in {'_bak','tia','scl_gbk'} or x.startswith('_') for x in p.parts)`
—— `startswith('_')` 作用在**路径的每一段**上，目录名以 `_` 开头就整段剔除。不是中文路径问题。
**加重**：同一技能里 `check_scl.py` 是另一套规则（`EXCLUDE_DIRS` + 仅 `_bak*` 前缀），且会把被跳过的文件列成 I4
—— 即这个技能自己在 `check_scl.py` 注释里写过「静默排除曾把坏文件藏起来，报出 0 错 0 警告的假通过」，然后另一处照犯了。
而 `lang_plan.py` 还有第三套（多排了 `tools`/`scripts`）。三个脚本对同一目录给出不同答案。
**修法**：规则抽到 `scripts/_pathrules.py`：`EXCLUDE_DIRS` 精确名单 + `EXCLUDE_PREFIXES`（`_bak/bak/_gen/_snapshots/_archive/. /~`），
判据只看**相对 root 的路径**（工程放在 `F:\_work\proj` 时 `_work` 不该让整个工程失效）。
`iter_source()` 返回 `(kept, skipped)`，`skipped` 带理由；两个脚本都打清单，并给守恒数「候选 = 检查 + 跳过」。
`check_scl` 的 E0 早退分支也补上了清单——否则「N 个被跳过」会被「没有找到源文件」吃掉。
**哨兵**：`tests/pathrules_unit_test.py` 39 项，含正反成对（`_simrt` 必须保留 / `_bak_x` 必须排除）、
祖先目录不影响判断、`kept+skipped == 磁盘总数`、两种扫描方式（`os.walk` 与 `iter_source`）结果必须一致。
实测把规则临时改回 `startswith('_')`，哨兵立刻红 11 条 —— 哨兵本身被验证过会失败。

### 14. `check_scl` 只查块内双线圈，跨块抢同一个 `%Q` 完全没人管

两个 FB 各写 `%Q0.0`，块内都合法、编译也过，现场表现为「一个动作把另一个顶掉」。
E4 只管块内顺序双写、W0 只管块内分支互斥，跨块这一层此前是空的。
**修法**：新增 E8，块级 `%Q` 写入索引 → 同一 `Q` 命中 ≥2 个块即报错，消息列出全部块名与行号。
豁免两类并**在 I6 里列出**（豁免不许静默）：块名以 `_IO` 结尾或含 `_IO_`（`FC_IO_Map`/`FC_IO_Write` 这类真实命名），
以及块体内显式 `//@allow-dual-coil`。
**坑**：分别按 `endswith('_IO')` 判会漏掉 `FC_IO_Write` 这种最常见的写法，样例工程里正是它——所以放宽成「含 `_IO_`」。
**哨兵**：`tests/fixtures/cross_coil/` 四个块（A/B 抢 `Q0.0`、C 带豁免标记、`FC_IO_Write` 按命名豁免），
期望恰好 1 条 E8（两块、行号各为 8）+ I6 列 2 个豁免。

### 15. `--clear` 只有文字提醒 + 编译结果不落盘

`--clear` 原来只要求 `--yes`，而 `SKILL.md` 把 `--clear --yes --merge` 写成常驻组合示例，
等于把最危险的操作摆成默认姿势；「务必先复制工程副本」只是文档里的一句话，脚本不校验、不快照。
编译结果只打印，会话一关就没，ChangeSet 拿不出证据。
**修法**：三道闸 —— ① 不给 `--yes` 直接 `SystemExit`（不启动 PowerShell、不打开工程）；
② 路径不含 `副本/备份/copy/_bak/bak/test/试验/temp/tmp/scratch/demo/演示` 时拒绝，须 `--i-know` 强行；
③ 动手前把工程复到同级 `_snapshots/<原名>_<时间戳>.ap19` 并打印绝对路径（**文件级复制，不是 `.zap` 归档**，
归档要启 TIA，几十秒；要可回导的归档仍在 TIA 里做）。
另加 `--report [目录]`（默认 `./_reports/<时间戳>/`）：`compile.txt` 存编译原文，`summary.txt` 存
errors / warnings / 耗时 / 工程路径 / 快照路径。**取不到计数写「未知」，不填 0** —— 把「没解析到」写成 0 是伪造证据。
**顺序坑**：校验必须放在 GBK 转码之前，否则拒绝前先白转一遍码，且转码失败会先报编码错把真因盖住。
**已验证**：正式工程名 → 立即拒绝（无 gbk 输出）；副本 → 快照落盘 + 报告落盘（含失败时的 `errors: 未知`）。
`<真编译 RESULT: PASS>` 需真 TIA 工程副本，本机只有占位文件，未验证。

---

## v1.3（2026-12-13）P1/P2 五条：把「无法确认」变成「已比对」

前提：本机原来的 `.ap19` 备份只剩头文件、载荷目录（`System/`、`IM/`）已丢，任何 Openness 都打不开
（报「指定的路径无效」）。所以这轮先用 Openness **自己建了一个 1214C 探针工程**
（`Projects.Create(DirectoryInfo, String)` + `Devices.CreateWithItem(type, name, deviceName)`
—— V19 的第 3 个参数是**字符串设备名**，不是老版本文档里的 `DeviceUserRole` 枚举，按文档写会报找不到类型），
P1-4 / P2-8 才有真工程可验，不是只写代码。

### 16. 点表核对被写成「这个技能无法替你确认」

`SKILL.md` 第 3 步明明写着「地址必须和硬件组态一致，这个技能无法替你确认」，把最贵的人工核对留给用户。
可 Openness 的 `DeviceItem.Addresses` / `.Channels` 是读得到的。
**修法**：`io_audit.ps1` 只读导出（`io` / `start` / `length` / 通道 `io+number+type`）→ `io_audit.py` 判规则。
**两个真坑**：
① 根设备项（`System:Device.S71200`）没有地址，子项才有。第一版在「无地址就 `return`」，
把整个 `DeviceItems` 子树吞掉，导出结果 0 个设备项 —— 导出成功但内容空，比报错更危险。
② 合法性不能用 `Address.Length` 判。1214C 的 `DI 14/DQ 10` 分配了 16 位，**却只有 14 个输入通道**，
`I1.6/I1.7` 在长度范围内但并不存在。必须按**通道数**算实际可用位；模拟量则按通道数均分得到元素位宽
（`AI 2_1`：32 位 / 2 通道 = 每通道 16 位 → `IW64`、`IW66`，`ID64` 判类型不匹配）。
**真机结果**：示例点表 16 条 → 15 命中、`QW80` 判「地址不存在」（1214C 确实没有模拟量输出），退出码 1。
负向夹具 13 条植入缺陷全抓到（`I5.7`、`I1.6`、`Q1.7`、`IW70`、`QW80` 不存在；`IW64`当DI、`ID64`、`I0.0`当AI 类型不匹配）。

### 17. 「4 通过 0 失败」被读成「全都测过了」

`scl2py` 遇到系统 FB 是整块跳过的，`run_tests` 照样报通过数，没人知道少了块。
**修法**：`transpile_files()` 加**可选出参** `coverage`（不改返回值，`tests/` 三处 2-tuple 解包一行没动），
`scl2py` 写 `_gen/coverage.json` 并打印「本工程 N 个块，转译 M 个，跳过 K 个」+ 逐块原因；
`run_tests` 读它，总结行追加「注意：K 个块未参与测试（…）」；JUnit 里被跳过的块挂 `<skipped>`。
读不到 `coverage.json` 时明说「无法确认」，不默认全测过。
**顺带发现的漏检（未修，记录在此）**：`SYS_FB` 正则匹配 `RD_LOC_T\s*\(`，**带引号**的 `"RD_LOC_T"(...)` 匹配不到，
会被当成普通块调用转译出去，跑测试时才 `AttributeError`。这是转译器的漏判，不是本轮范围，别当成已修。

### 18. 状态 S0/S1/S2 只活在文档里

**修法**：新增 `scripts/_status.py`，产物目录写 `状态.md`：`scaffold.py` 落 S0（含 spec 路径、自检结论），
`deploy_scl.py` 在**真的**出现 `RESULT: PASS (0 errors)` 时升 S1（附编译时间、报告、快照路径）。
**S2 脚本永不写**——`_status.update()` 里 `final == 'S2' and not force_level` 直接回落到当前级别，
这是唯一必须由人签的一级。状态**只升不降**：在已有 S1 的目录重跑 scaffold 只追加记录，不写回 S0。
`--no-compile` 不算编译器受理；解析不到结果也不升。

### 19. 覆盖块没有「先看差异」的中间态

**修法**：`diff_blocks.ps1` 只读导出块表（名字/类名/块号/`ModifiedDate`/`ProgrammingLanguage`），
`diff_blocks.py` 出三张表。**块表导出和源目录扫描共用同一个块定义正则**（从 `lang_plan` import，不抄第四份）。
工程侧没有「源码行数」这个概念（TIA 编译后不留文本行号），所以覆盖表只给源行数 + 工程侧块号/类型/修改时间，
并在报告里写清这一点——不编一个假的「行数变化」。
**只读自证**：跑前跑后各算一次工程哈希（`.ap19` + 同名目录全部文件）。实测真工程前后一致（`759577de…`），
才敢写「确实没改」；不一致时会明说「只读这句话这次不算数」。
`lad_import.ps1 -Replace` 改为**强制**先有差异报告（`-DiffReport <dir>`），三条拒绝路径：
没给报告 / 目录里没 `diff_blocks.txt` / 报告根本没提到这个块名（报告是旧的或给错工程）。
`-NoDiffChecked` 是唯一逃生口且留 WARNING。
**真机实测**：首次导入 ok → 再导 `BLOCK EXISTS` → `-Replace` 无报告 `OVERWRITE REFUSED` →
配匹配报告放行（`DIFF REPORT … (mentions FC_InterlockDemo)` → `DELETED` → `IMPORT: ok`）→
配另一个工程的报告 `DIFF REPORT DOES NOT MENTION`。

### 20. 块头 Revision 靠手写，等于没有

**修法**：`deploy_scl.py --stamp-header/--stamp-author` 在**编译通过后**给每个 `.scl` 的块头补一行
`//  Rev      : <版本>.<n> | <日期> | <作者> | <摘要>`，版本取现有 `Revision` 值再追加序号；
**没有 Revision 段的文件不塞**（那是 W6 的事，硬塞只会把「没有头注释」盖住）。
编译没过就不记账——把失败的一版写成修订等于伪造账本。
`check_scl.py` 新增 **I5**：块头有 Revision 但最后一条日期早于文件 mtime → 「改了没记账」；
有 Revision 却一个日期都没有 → 「无法核对」。**踩坑**：第一版把 `m.start()`（字符偏移）当行号，
报出「第 307 行」，实际第 7 行；改成 `raw[:m.start()].count('\n') + 1`。
**真机实测**：第二次整包重建带 `--stamp-header`，7 个文件补记、3 个跳过（`45_FB_PID/46_FB_Seq/47_FB_Drive`
是原样拷来的模板，头里没有 Revision 段）。

### v1.3 遗留（明确未做）

- P1-5 的 `--junit` 只覆盖「跳过块」这一层；按块拆分用例的粒度仍是文件级。
- `scl_import.ps1` 的 `warnings` 计数会把 TIA 的汇总消息也算进去（`STATE: … warnings=2` 而同屏
  `Compiling finished (warnings: 1)`）。这是既有的 ps1 计数口径问题，不在本单范围，**未修**。
- `tests/probes/` 三个探针进库了，但它们绑定本机 TIA V19 的 API 形状；Openness 升级后要重跑核对。

---

## v1.4（2026-12-13）E8 的位区间盲区（第 4 轮复审计）

### 21. `%QW64` 与 `%Q64.0` 被当成两个无关地址

**现象**：按 v1.3 交付后做反向复审计，构造两个文件 —— A 块 `%QW64 := 100;`、B 块 `%Q64.0 := TRUE;`
—— `check_scl` 报 **`结论：通过 0 个错误`**。同一时刻，两块的地址都写 `%Q64.0` 时 E8 报得准，
两块都写 `%QW64` 也报得准，**只有「字写 vs 位写」这一种组合静默通过**。

**根因**：`Q_WRITE` 抓出的是地址**字符串**，`owners` 以字符串为键。`%QW64` 与 `%Q64.0` 是两个不同键，
各自只被 1 个块写，`len(blocks) < 2` 直接 `continue`。
但 S7 里 `%QW64 := 100` 一次写掉 Q64.0–Q65.7 共 16 位，`%Q64.0 := TRUE` 写其中第 1 位 ——
**两块覆盖同一位，运行时后执行的把先执行的顶掉**，正是 E8 要抓的那件事，只是粒度没到。

**现场为什么会撞上**：一组阀 / 一排指示灯打包用一个字一次写下去很常见；同时又有「手动单点强制」
块单独置某一位，也很常见。两块分开看都合法，编译都过。

**修法**：新增 `q_bit_range()`，把地址展开成覆盖的**位**区间（位号 = 字节号 × 8 + 位号）：

| 地址 | 位区间 | 宽度 |
|---|---|---|
| `%Q0.0` | (0, 0) | 1 |
| `%QB64` | (512, 519) | 8 |
| `%QW64` | (512, 527) | 16 |
| `%QD64` | (512, 543) | 32 |

E8 保留原来「同地址被 ≥2 块写」那一轮（消息不变，避免打断既有判据），**再加一轮区间重叠**：
两两比位区间，相交且 `blocks_a != blocks_b` 才报。`blocks_a == blocks_b` 时跳过 ——
那种情况两个地址都被同一批块写，同地址那轮已经各报过一条，不重复。
`%Q64.8` 这种越界写法 `q_bit_range` 返回 `None`，**不猜、不报**，留给别的规则。

消息带重叠位与两边宽度，例如：
`跨块重叠写 %Q64.0（FB_BitWrite 第 5 行）与 %QW64（FB_WordWrite 第 5 行）覆盖到同一位 Q64.0——%Q64.0 一次写 1 位、%QW64 写 16 位…`

**哨兵**：`tests/fixtures/overlap_write/` 六个块，覆盖四类：
字写 vs 位写（`%QW64` / `%Q64.0`）、双字写 vs 位写（`%QD68` / `%Q69.3`）、
IO 层字写（`FC_IO_Word` 的 `%QW72`）与被它覆盖的 `%Q72.1` —— 后者**必须不报**，证明 `_IO` 豁免在新区间路径里同样生效。
期望恰好 **2 条 E8 + 1 条 I6**（只豁免 1 块）。

**回归**（全部实跑，未接 TIA）：

| 项 | 结果 |
|---|---|
| 1 哨兵 `bad` | 6 错 3 警（不变） |
| 2 `sample_project` | 0 错 0 警 1 提示（I6，不变） |
| 2b `cross_coil` | 1 错 1 提示（不变） |
| 2c 路径规则 | 39/39（不变） |
| 2e `revision` | 2 条 I5（不变） |
| **2f `overlap_write`** | **2 错 1 提示（新增）** |
| 3 `sample_project` 转译+用例 | 4 通过（不变） |
| 3b `edge_cases` | 3 通过（不变） |
| 4 脚手架自检 | 0 错 2 警 7 提示（不变，生成物未被新规则误杀） |
| 5 LAD 生成 | 7 网络（不变） |
| 6 语言规划 | 正常（不变） |
| 7 控制块自测 | PID 全过 / 11/11 / 11/11（不变） |
| 8 脚手架产物转译+用例 | 15/15 转译，4 通过（不变） |

**未做**：`deploy_scl.py` 真编译仍无 TIA 工程副本，`full` 回归本机未跑（与本轮改动无关，改动只在 `check_scl`）。

> **2026-12-13 补记**：上面这条「未做」已过时。本机 TIA V19 + Openness V19 可用（用户在
> `Siemens TIA Openness` 组、无前台会话），`tests/probes/probe_create.ps1` 无界面新建 1214C
> 工程 56.2s 成功。full-9 / full-10 / full-11 / full-9b 与 `-Replace` 拦截 + 放行双证全部实跑通过。
> 真机回归同时暴露 4 个缺陷，见 22–25 节，v1.5 已修。

### 22. 副本判定靠子串匹配，正式工程会被判成副本

现象：`looks_like_copy` 把 `目录名/工程名` 拼成字符串做**子串**匹配。实测
`hay = "latest/mian"` 命中 `test` —— 也就是说任何叫 `Latest`、`Latest_Main`、`Fastest_Line`
的目录或工程都被判成副本，`--clear --yes` 放行整包清块。`copywriter` 同理命中 `copy`。
更糟的是这种放行是**静默**的，日志里看不出为什么过闸。

改法：判定收紧成两条之一 —— 目录名/工程名**整段**等于提示词，或段尾用 `_ - .` 引出提示词；
向上看两级目录（副本统一放 `_copy` 目录是常见做法）；放行时打
`[gate] 副本判定：命中「…」 -> 允许 --clear`，为什么过闸进记录。

证据（10 组正反例全过）：`Latest` / `Fastest_Line` / `AITest` / `copywriter` → None（拒）；
`PLC_copy` / `Line1_bak` / `proj.test` / `备份` / `Demo` / 祖先含 `copy_test` → 命中（放）。
真机反例：`F:\...\Latest\Mian.ap19 --clear --yes` → `拒绝 --clear：…路径段（Mian/Latest）里没有整段的副本词，也没有 _copy/_bak/-test 这种后缀`。

### 23. `warnings` 计数虚高 1：顶层条目各自带计数，求和重复计入汇总条目

现象：V19 上真只有 1 条警告，`summary.txt` 却写 `warnings: 2`。
根因不是数行，而是 `$r.Messages` 的**结构**。用 `probes/probe_msgs.ps1` 逐条 dump 得到：

```
TOP: Warning | (no text)                                  | ErrorCount=0 WarningCount=1
TOP: Warning | Compiling finished (errors: 0; warnings: 1) | ErrorCount=0 WarningCount=1
flattened: 3 条  → Warning=2
```

两个顶层条目**各带 `WarningCount=1`**，`foreach ($dev in $r.Messages) { $warnTotal += ... }` 得 2；
而 TIA 自己的汇总条目里写的是 `warnings: 1`，且实质警告只有「硬件点不存在」那 1 条。

改法：优先取文本以 `Compiling finished` 开头的汇总条目，取它的 `ErrorCount/WarningCount`；
没有该条目才回落求和。并输出溯源行
`COUNT: top-entries=2  sum=0E/2W  used=0E/1W  from=summary entry` —— 计数从哪来是可见的。

证据：`scl_import.ps1` 与 `lad_import.ps1` 同改；真机重跑得到
`STATE: Warning   errors=0  warnings=1`，`summary.txt` 的 `warnings : 1`。

### 24. 编译 `errors=0` 放过了「源码引用的 IO 点在组态里不存在」

现象：示例工程在 1214C 上写了 `%QW80`（该 CPU 没有模拟量输出），TIA 只给

```
[Warning] Inputs or outputs are used that do not exist in the configured hardware.
```

`RESULT` 照样 `PASS (0 errors)`，`状态.md` 照样升 S1。按定义没错（S1 = 编译器受理），
但含金量说不清：一个点了不存在硬件的工程也拿到了 S1。

改法：`deploy_scl.py` 数这类警告，报告写 `hw_warn: N 处…`，`状态.md` 记录写
`硬件点不存在=N 条（编译受理不等于点在真机上存在）`；新增 `--fail-on-hw-warning`，
有这类警告就**不判 PASS、不升 S1、退出码 2**。默认仍是提醒——升不升由人定，不由脚本替他降级。

证据：默认跑 → `[hw] 有 1 条…（只提醒；要阻断加 --fail-on-hw-warning）`，S1 照升；
加 `--fail-on-hw-warning` → `[hw] 判为阻断`、退出码 2、`状态.md` 记录条数 4 → 4（未新增）。

### 25. `compile.txt` 里的中文路径是乱码

现象：`OPEN: F:\璞嗗寘椤圭洰鏂囦欢澶筡_tia瀹炴祴\...` —— UTF-8 字节被按 GBK 解。
功能没坏（产物确实落在中文路径下），但报告是给人看的，读不了就等于没有。

改法：`decode_child()` 先试 `utf-8-sig` / `utf-8`，解不开再回落 `gbk`（真按 GBK 输出时
UTF-8 解码会抛错，不会静默错判）。stdout 与 stderr 都走它。

证据：修后 `compile.txt` 的 `OPEN:` 行是 `OPEN: F:\豆包项目文件夹\_tia实测\copy_test\AITest\AITest.ap19`。



### 26. Open 之前不看「工程是不是已经被开着」，改了正在编辑的那份就丢改动

现象：`scl_import.ps1` 一直是 `New TiaPortal(WithoutUserInterface)` + `Projects.Open(目标路径)`，
从不过问这个工程是不是已经被某个 TIA 实例打开。同一份 `.ap19` 在博途里开着时再 Open，
会与正在编辑的会话撞车，用户没保存的改动有丢的风险。原门禁只判「`--clear` 的路径像不像副本」，
对「当前会话状态」一无所知。

改法：Open 之前用 `TiaPortal.GetProcesses()` 枚举实例，逐个读 `TiaPortalProcess.ProjectPath`
比对 `FileInfo.FullName`；命中同一个工程就在**打开之前**退出（退出码 3），工程一点不碰。
`-ForceOpen` / `--force-open` 放行。

三条实测事实：

- **只拦同一个工程**。开着别的工程不拦——Openness 允许另一个实例打开另一个工程，
  拿「有没有工程开着」当判据只会误伤。桩测试 5 例覆盖：空列表→放行、命中→3、
  命中+ForceOpen→放行、大小写差异→仍命中、别的工程→放行（2026-12-15）。
- **真机可用**：后台用 Openness 打开 `AITest.ap19` 后，5.1 探针看到 1 个进程，
  `ProjectPath` 精确等于目标路径；此时 `deploy_scl.py` 输出
  `[gate] target project is ALREADY OPEN in TIA:` 并退出 3，日志里没有 `OPEN:` 行。
- **`GetProcesses()` 在 PowerShell 7 下会抛** `Could not load type
  'System.Runtime.Remoting.RemotingException' from assembly 'mscorlib'`（.NET Core 无 Remoting），
  在 **5.1 下正常**。`deploy_scl.py` 调的是 `powershell`（本机 5.1.19041），所以生产路径没问题；
  但调用点仍包了 `catch`——探测失败只打印、不阻断，不能因为探不到就把自动化卡死。

### 27. 版本期望写死成 `.ap19`，等于把「这台机器是 V19」当成技能边界

现象：补版本闸时一开始写成 `ext != '.ap19'` 就拦。这是错的：技能本身就是
「自动找最新 `Portal V*`」，V15~V21 都能用；写死扩展名换台机器就误判。

改法：期望版本从 `Resolve-TiaApi` 返回的目录名推导（`Portal V19` → 19），
工程号从扩展名取（`.ap19` → 19），**只比数值**：

| 情况 | 处理 |
|---|---|
| 工程版本 > 本机 TIA | 硬停，退出码 4，无逃生开关——本来就打不开 |
| 工程版本 < 本机 TIA | 停，退出码 4，提示保存即不可逆升级；副本上确认后 `-IKnowVersion` / `--i-know-version` 放行 |

两边都取不到版本号时打印 `version gate skipped`，不猜着拦。

证据（2026-12-15，本机 V19）：`.ap20` → `project is NEWER than this TIA: V19 cannot open .ap20`，退出 4；
`.ap16` → `gets UPGRADED on save, and that cannot be undone`，退出 4；
`.ap16 --i-know-version` → `upgrading .ap16 -> V19 (irreversible) on -IKnowVersion` 后进入 `OPEN:`；
真实 `.ap19` 工程 → 只打印 `[gate] openness V19  project .ap19`，照常 OPEN、`PLC: ok`。

### 28. 往 PowerShell 通道里写中文注释，等于给自己埋雷

现象：给 `scl_import.ps1` 加连接前检查时顺手写了中文注释，文件非 ASCII 字节 657。
该文件开头明写 `ASCII only -- PowerShell 5.1 misreads UTF-8 without BOM`，
而 `deploy_scl.py` 调用的是 `powershell`（5.1），一跑就会整段解析崩掉。

改法：全部改回纯 ASCII 英文注释与提示语。复核手段固化下来：
`[IO.File]::ReadAllBytes()` 数 >127 的字节必须为 0，再用 **5.1 的解析器**
（`powershell -Command 'Parser::ParseFile'`）而不是 7 的解析器过一遍——
7 能过不代表 5.1 能过，而真正执行的是 5.1。

证据：改后非 ASCII 字节 0，PS7 与 PS5.1 双解析器均 `OK`。

### 29. 「改老程序」缺的那条路：Openness 没有 SCL 文本导出，只有 SimaticML

起因：用户问 A 能不能改现有程序。答案原来是「把你手上的 .scl 源整块覆盖进去」——
别人给的工程、早年手画的工程，手头没有源就改不了（只能导 XML 人工读，或重写）。

调研（2026-12-16，V19 Update 4，反射探针 `_research\probe_api.ps1` → `probe_api.txt`）：

- `Siemens.Engineering.SW.Blocks.PlcBlock` 只有 `Export(FileInfo, ExportOptions[, DocumentInfoOptions])`
  ——**没有** "GenerateSource" 之类的反向 API；
- `PlcExternalSource` 只有 `GenerateBlocksFromSource(...)`（导入方向），也没有读回文本的接口。
- 结论：唯一通道是导出的 SimaticML XML。SCL 块/DB 的 XML 结构：
  `SW.Blocks.FB|FC|OB|GlobalDB` → `AttributeList`（`Interface/Sections` 带 Member：Datatype、Comment、
  StartValue、嵌套 Struct；`MemoryLayout`、`Name`、`Number`、`ProgrammingLanguage`、`SecondaryType`）
  + `ObjectList`（`MultilingualText` Comment/Title、`SW.Blocks.CompileUnit/NetworkSource/StructuredText(v4)`）。
- StructuredText 是一串 token 元素：`Blank/NewLine`（`Num`=个数，决定排版）、`Token@Text`、`Text`（REGION 名）、
  `LineComment/Text`、`Access@Scope`（LocalVariable/GlobalVariable/LocalConstant/LiteralConstant/TypedConstant/Call）、
  `Symbol/Component`（`HasQuotes` 布尔子元素；**数组下标是 Component 的子元素**：`Token "["` + `Access` + `Token "]"`）、
  `Constant/ConstantValue`、`CallInfo@BlockType@Name`、`Instance@Scope`、`Parameter@Name`、`NamelessParameter`、
  `Instruction@Name`（无名 Instruction = 多重背景调用：前一个 Access 是实例名，后面是 `(...)`）。
- 新增 `scripts/scl_from_xml.py`：XML 目录/单文件 → 一个块一个 `.scl`（FC/FB/OB/GlobalDB）。
  `SW.Blocks.InstanceDB`（`InstanceOfName`）只写一份 `//@instance-db 实例DB = FB` 声明——
  check_scl 靠它识别实例 DB（否则报 E3），导入仍要走 `--inst`（硬规则 10）。

### 30. `scl_from_xml.py` 往返实测：16/16 代码一致；踩到的坑与转不回去的东西

实测步骤（都只动副本 `_research\rt_proj\AITest_rtcopy`、`stress_proj\AITest_stresscopy`）：
`lad_import.ps1 -Export` → `scl_from_xml.py` → `check_scl.py`（0 错）→ `deploy_scl.py --merge` →
导出 → `compare_xml.py`（去掉 Blank/NewLine 的 token 流 + 接口 + 属性 + 注释 逐块对比）。

结果（2026-12-16）：

- 22 块（16 个 SCL 代码块 + 6 个全局 DB；另 1 个实例 DB `DB_Dev` 只出 `//@instance-db` 声明）读回再导入：
  **编译 0 errors；16 个 SCL 的代码 token 流 16/16 与原始一致**，接口 21/22 一致
  （仅 OB1 差异：Title `Main Program Sweep (Cycle)` 丢、Input 两个 informative 成员被 TIA 补了注释）。
  块注释因前加 `// ` 前缀重导后多 1~2 个空格缩进（不影响编译）。
- 压力块 FB_Stress（IF/CASE...ELSE/范围 `1..5`、FOR..BY、WHILE、REPEAT..UNTIL、数组下标 `#ArrIn[#i]`、
  字符串 `'abc'`、`T#1s`、多重背景 `#T1(IN:=..,PT:=..)`、`#T1.Q`）与 DB_Stress（嵌套 Struct、Array、初值）：
  往返后 XML 规范形 **same=1 diff=0**。
- 坑 1：**FC 的返回值在 SCL 源里必须写 `#FC名`**。第一版写成带引号 `"FC_AnalogOK" := ...`，
  3 个 FC 报 4 条 `Invalid assignment.`（Line = FC 体内的赋值行）。改成 `#` 后 PASS。
  ——样例目录 `tests\fixtures\sample_project\30_FC_Scale.scl` 里还是带引号的旧写法，别照它抄。
- 坑 2：数组下标藏在 `Component` 的子元素里；第一版只取 `Name` 属性把 `[#i]` 丢了（压力块抓到）。
- 坑 3：压力块里把输入变量起名 `En`，TIA 报 `Tag #En not defined`（与 EN 保留字冲突），改名 `Run` 即可——
  与转换器无关，记下来免得下次再踩。
- 转不回去（导出 XML 本来就没有）：块 Title、DB 的 `NON_RETAIN`、`VERSION`（固定 0.1）、
  系统 FB 实例的 `Version`（TON_TIME 1.0）；LAD/FBD 块 `[SKIP] ... not SCL`；受保护块只能拿接口。

文档同步：SKILL.md 加「改别人的工程：先把现有块读回成 .scl」一节、脚本清单 #11、边界表 LAD 行改写、
frontmatter 加一句；本日志追加 29/30。

证据目录：`C:\Users\Administrator\Doubao\chats\2026-12-16\new-chat-2\_research\`
（`probe_api.txt`、`exp_all\`、`exp_rt\`、`stress_exp\`、`stress_exp_rt\`、`stress_db_exp\`、`stress_db_exp_rt\`、
`compare_xml.py`、`_reports\20261216_071732\`）。

### 31. 更正「无 SCL 文本导出」：GenerateSource 真机往返 23/23；搬入导入窗口、覆盖后回读自证、导出目录预检

起因：读 AEW（Czarnak/automation-engineering-workbench v4.6.4，commit 6028df5）源码后发现
`PlcExternalSourceSystemGroup.GenerateSource`。此前第 29 条结论「V19 没有从块生成源 API」不完整，
本条更正。真机在副本上（`gs_test\AITest_gs\AITest.ap19`、`gs_rt1`~`gs_rt4` 副本，原件未动）实测：

1. **GenerateSource 实测（V19 Update 4）**：`GenerateSource(IGenerateSource[], FileInfo[, GenerateOptions])`；
   `PlcBlock : IGenerateSource`；`PlcExternalSourceSystemGroup` 就是 `plc.ExternalSourceGroup`。
   - 代码块目标扩展名必须 `.scl`（`.txt/.awl` 报错）；DB 必须 `.db`（给 `.scl` 报 `Sources from DB can only be exported when the target file has the extension '.db'.`）；
     目标文件已存在报 `The specified file '...' already exists.`。
   - 23 块（16 SCL + 6 全局 DB + 1 实例 DB）逐块导出 **23/23 OK**；合并 `WithDependencies` 也可。
   - 输出 UTF-8 **带 BOM**；保留 Title、`NON_RETAIN`、`LibVersion`、块头/行内注释与缩进（优于 scl_from_xml）。
   - 导入往返：逐文件（含 `.db` 单独 CreateFromFile）与 `--merge` 两种方式均编译 `0 errors`、保存；
     回读比对 21/23 字节一致，2 个差异是 `DB_Params`、`DB_Sim` 显式默认赋值 `字段 := FALSE;` 被 TIA
     重新导出省掉（语义等价）→ `readback_verify.py` 规范化该写法。
   - UDT 未实测（测试工程 UDT 数 0）。
2. **.db 支持**：`check_scl.py` 把 `.db` 纳入源码后缀（仅当文本含 `DATA_BLOCK` 才算，普通 SQLite .db 忽略），
   并支持 GenerateSource 的 `DATA_BLOCK ... VAR ... END_VAR`（原来只认 `STRUCT`/实例 DB，改前 137 个 E2 假错，改后 0 错）；
   `diff_blocks.py` 扫 `.scl+.db` 且按 `utf-8-sig` 读 BOM；`deploy_scl.py` collect 与 `scl_import.ps1` 目录过滤均收 `.db`。
3. **新脚本 `scripts/scl_export.ps1`**（纯 ASCII）：只读导出全部块为 `.scl/.db`；带版本闸(exit 4)、
   连接前状态检查(exit 3)、导出目录写权限 `.write-probe-<guid>` 预检(exit 5，仅 UnauthorizedAccessException 判无权限)、
   已存在文件默认拒绝(`-Force` 才覆盖)、`-Only` 过滤。实测 23 文件 OK；已存在退出码 2；`.ap20` 退出码 4。
4. **导入窗口**（`lad_import.ps1`，移植 AEW `SimaticMlImportWindow.cs`）：V18 及以下 `API>=文件`；
   V19+ 窗口 `V(api-3)..V(api)`；不改写头；V14/V14SP1 SCL XML 判 interface-only、未知生产者 SCL 判 unverified；
   新增 `-CheckXmlOnly` 离线自测。实测 V19 文件通过，V15/V22/无头/V14 SP1 均退出码 5。
5. **覆盖后回读自证**：
   - `readback_verify.py` 新增：XML 模式（规范化忽略属性序/空白/`DocumentInfo` 时间戳）与 SCL 模式
     （按块名比对，规范化去注释/{} 属性/VERSION 行/空白/默认 `:= FALSE;`）。
   - `lad_import.ps1 -EvidenceDir`：存 candidate/before/after.xml + sha256，调用 readback_verify；
     实测覆盖 FC_Alarm：compile PASS、`READBACK: MATCH`、退出码 0；编译报错的错误 XML：
     回读导出报 `Inconsistent blocks ... cannot be exported` → UNVERIFIABLE、证据保留、退出码 6。
   - `deploy_scl.py` 默认开启回读自证（`--no-verify-readback` 关闭）：`scl_import.ps1 -EvidenceDir` 导入前后
     各 GenerateSource 全工程块到 `readback/before|after`，再用 readback_verify 比对；差异退出码 6、不升 S1、
     保留证据、不自动修复/不回滚；结果写入 `summary.txt` 的 `readback:` 行。
     实测两份新副本（合并/逐文件）：均 PASS 0 errors，回读 23/23 一致，退出码 0。
6. 回归：回归-fast 全部离线项结果与 SKILL 期望一致（bad 6错3警；sample 0/0；cross_coil 1 E8；pathrules 39/39；
   overlap 2 E8；revision 2 I5；tests 4/0 与 3/0；scaffold 通过；控制块 11/11、11/11；io_audit 5 不存在 3 不匹配；
   diff 新增1/覆盖1）。回归-full 未重跑全部项，但真编译见第 1、5 条的新副本实测。
7. 未搬：AEW 的 SCL001–SCL013 注释/语义 lint（stateful-on-temp、multi-assign-coil、cross-ob-shared-write、
   state-machine-deadend）、注释表 Excel 交换、配置 XML 增量编辑（PlcDocumentEditing.Patch）。
   AEW `LadTextRenderer.StructuredText.cs` 的边界用例可作后续 `scl_from_xml.py` 测试清单。

证据目录：`C:\Users\Administrator\Doubao\chats\2026-12-16\new-chat-6\`
（`gs_probe.txt`、`gs_probe2.txt`、`gs_all.txt`、`gs_rt_src\`、`gs_rt1_report\`、`gs_rt2_report\`、
`gs_rt3_report\`、`gs_rt4_report\`、`gs_rt2_readback\`、`gs_export_test\`、`gs_lad_ev2\`、`gs_lad_ev3\`、`regress\`）。
AEW 源码：云主机 `/home/user/Doubao/chats/38460626675213058/aew-src`（commit 6028df5）。

### 32. 回读不一致即不保存 + UDT 走 GenerateSource 实测 + check_scl.py 增加 stateful-on-temp (E6)

用户裁定「按建议执行」：(1) 改保存时机，(2) 补 UDT 真机实测，(3) 语义检查只搬 stateful-on-temp；
其余（SCL001–013、multi-assign-coil、cross-ob-shared-write、state-machine-deadend、注释表 Excel、XML 增量 Patch）仍不做。

1. **回读不一致即不保存（先回读、后保存）**：
   - `scl_import.ps1`：新增 `-VerifySrc <目录或文件>`（默认取合并前的 `-Path`）与 `-SaveEvenIfMismatch`；
     导出 `after` 后自己调用 `readback_verify.py --src <VerifySrc> --after <证据>\after`；
     MATCH 才 `Save()`，DIFFERS/UNVERIFIABLE 输出 `NOT SAVED: readback failed, project file on disk is unchanged`
     并且不保存，退出码 6（优先于编译 exit 2）。
   - `lad_import.ps1`：新增 `-SaveEvenIfMismatch`；`ReadbackOk=false` 时不 `Save()`，打印同一句 NOT SAVED；
     回读在 Save 之前执行，证据保留；顺手修了第 384–403 行缩进。
   - `deploy_scl.py`：新增 `--save-even-if-mismatch`（传给 `scl_import.ps1 -SaveEvenIfMismatch`）；
     差异文案与 `summary.txt` 的 `readback:` 行改为「已放弃保存，工程文件保持原样」。
   - 真机实测（V19 Update 4，均用 `F:\豆包项目文件夹\_tia实测\copy_test\AITest` 的新副本）：
     * 成功路径（含 UDT，merge 与逐文件）：`READBACK: MATCH` → `SAVED`，exit 0。
     * SCL 路径不一致：`scl_import.ps1 -Path alt_bad -VerifySrc exp_udt -EvidenceDir …`
       → `一致 23 / 差异 1`、`READBACK: DIFFERS`、`NOT SAVED`、exit 6；工程 `.ap19` SHA256 与 mtime 均不变（151366 字节）。
     * XML 路径无法回读：`lad_import.ps1` 导入字段改坏的 FC_Alarm XML（编译 errors=3）
       → `Inconsistent blocks and PLC data types (UDT) cannot be exported` → `READBACK: UNVERIFIABLE` +
       `NOT SAVED`、exit 6；工程 SHA256 与 mtime 均不变；加 `-SaveEvenIfMismatch` 则 `SAVED`。
     * 已知边界：只是「回读」决定是否保存；编译失败但回读一致（例如引用未定义变量 `#noSuchVar`）
       仍会保存并 exit 2（与改前相同），本轮未改。
2. **UDT 走 GenerateSource（此前未实测，现已实测）**：
   - 在副本 `udt\AITest_udt` 用 SCL 外部源 `TYPE "UDT_Tank" ... END_TYPE` 创建 1 个 UDT（生成 ok、编译 0 errors、SAVED）。
   - 反射：`PlcType` 实现 `IGenerateSource`，`PlcTypeComposition` 有 `Import(FileInfo, ImportOptions)`；
     目标扩展名实测：`.udt` OK（129 字节），`.scl/.db/.txt` 全部报
     `Sources from UDT can only be exported when the target file has the extension '.udt'.`
   - 导出内容 UTF-8 带 BOM：`TYPE "UDT_Tank" / VERSION : 0.1 / STRUCT ... END_STRUCT; / END_TYPE`。
   - 脚本支持：`scl_export.ps1` 遍历 `plc.TypeGroup`（含子组）导 `.udt`（`EXPORTED: ok=24 (UDT 1) fail=0`）；
     `scl_import.ps1` 收 `.udt` 且前后证据导出也含 UDT；`deploy_scl.py` collect 收 `.udt`（`KIND_ORDER` 里 TYPE 已排第 0）；
     `diff_blocks.py` 扫 `.udt`；`check_scl.py` `SRC_SUFFIX` 加 `.udt`；`readback_verify.py` 两模式都认 `.udt`。
   - 真机往返：`exp_udt`（24 文件）在新副本上 `deploy_scl.py --merge` 与逐文件各一次：
     编译 0 errors / 1 warning，回读 24/24 一致（`[MATCH] UDT_Tank (TYPE) <- UDT_Tank.udt == UDT_Tank.udt`），exit 0。
3. **check_scl.py E6 增加 stateful-on-temp**（思路搬自 AEW `PlcSemanticHazardAnalyzer.cs`）：
   - `VAR_TEMP` 里声明 `TON/TOF/TP/TONR/CTU/CTD/CTUD/R_TRIG/F_TRIG/IEC_*（TIMER|COUNTER）`（带 `_TIME/_INT/_DINT/_UDINT/...` 后缀）、
     其数组（`Array[..] of TOF`），或引号类型是项目内已定义的 `FUNCTION_BLOCK` 实例 → 报 E6（带声明行号），
     提示移到 VAR(Static)/多重背景/全局 DB 实例。未定义的外部引号类型（可能是库 FB 或 UDT）不报，避免误报。
   - 新哨兵 `tests/fixtures/temp_stateful/`（`FB_TempHazard.scl` + `FB_Helper.scl`）：5 条 E6、0 警，
     `okFlag` 与普通 FB 不误报；SKILL.md 回归-fast 增加「回归 2g」。
   - 回归：bad 6错3警、sample 0/0、cross_coil 1 E8、overlap 2 E8、revision 2 提示、pathrules 39/39 均与改前一致；
     7 个 `.ps1` 纯 ASCII、5.1 解析 0 错；`py_compile` 通过。

证据目录：`C:\Users\Administrator\Doubao\chats\2026-12-16\new-chat-8\`
（`probe_udt.txt`、`udt\udt_probe.txt`、`udt\exp_udt\`、`udt\rt_report\`、`udt\rt2_report\`、`udt\ev_diff\`、`udt\ev_bad\`、`lad\ev3\`、`lad\bad2.xml`）。
### 33. AEW 对照审计 P0–P2 落地（非优化 DB 默认 / 离线关系 / 预检 / 文档 / 组件库 / 注释表 / IO xlsx）

按用户指令只执行 P0–P2，P3 明确不做。全部改动已跑 fast 回归与 V19 真编译。

1. **P0 非优化 DB 默认**：`scaffold.py` 全局 DB 默认 `S7_Optimized_Access := 'FALSE'`，新增 `--optimized-access` 开关；模板同步 FALSE。
   - 新建 `scripts/db_offsets.py`：非优化 DB 绝对地址表（CSV/MD/JSON）、`--db-number`、`--check-xml`；优化 DB 拒绝（退出码 1/2）。
   - 真实 V19 编译发现并修正：**S7-1200 的 OB 必须优化访问**（`scaffold.py` 90_OB_Main 改回 TRUE，否则报 `The property "Optimized block access" must be set for organization blocks`）；FB/FC 的 FALSE 编译器接受。
   - `--check-xml` 真实导出（Openness PlcBlock.Export）只有 `<MemoryLayout>Standard</MemoryLayout>`、**没有 Offset 属性**（合成 XML 带 Offset）；已改为接受 Standard 并明确输出“布局类型已确认、逐成员数值未交叉核对”。
2. **P0 analyze_refs.py**：解析 `"DB_Dev".M01(...)` 多重背景成员调用（按 DB 字段类型→FB）；修复 CASE 标签正则把 `#Step := 20;` 误判分支；`--json` 增加 blocks/calls；状态机检测输出 Mermaid。
3. **P1 check_scl.py**：新增 E9 state-machine-deadend、E10 cross-ob-shared-write、E11 块号重复、I7 OB 类别；`ob_class` 识别 Main/OB1/OB_Main/ProgramCycle 与 OB30–38/CyclicInterrupt，支持 `//@ob-type`；JSON 增 ob_classes/block_numbers；新增 `--xml/--xsd-dir` 调 preflight_xml.ps1。
   - 新建 `scripts/preflight_xml.ps1`（纯 ASCII）：well-formed + 按根元素匹配 TIA V19 fragment XSD（18 个无 namespace 片段 schema，顶层 14，全局元素重名故逐 schema 独立验证）；`<FlgNet>` 缺 UId 被真实 XSD 抓到。
4. **P1 diff_blocks.py**：规范化 SCL 内容 diff（去注释/空白/大小写、保留字符串），支持 `--project-src`（配 scl_export.ps1）与 `--from-json` 源字段，报告新增【2b】，summary 增 content_changed/same/unavailable，`--diff-lines`。
5. **P1 render_doc.py（新）**：复用 analyze_refs.Project + db_offsets.compute，输出 project_doc.md / call_graph.mmd / render_summary.json；含块清单、调用图 Mermaid、块接口+SCL 源码+状态机 Mermaid、DB 布局与 UDT classDiagram、LAD XML 基本网络框图（Parts/Access/Wires）。
6. **P1 轻量组件库**：新建 `assets/blocks/`（FB_PID/FB_Seq/FB_Drive/HMI_Map 4 个 .scl + library.json，含 id/version/kind/pins/deps/sha256/bytes/lines/description）；`lib_search.py`（list/search/card/compare --project/rebuild，SHA256 校验）与 `lib_extract.py`（依赖闭包、写 `_lib_manifest.json`、缺依赖退出码 1）。
7. **P2 comment_table.py（新）**：export 生成 comments.csv（File,Block,Kind,Line,Symbol,Signature,Comment）+ comment_report.json；apply 默认 dry-run，精确匹配 File+Block+Line+Signature，回退 Block+Symbol+Signature 唯一匹配；`--apply` 先备份 `_comment_backup_<时间戳>/`。
8. **P2 io_audit.py**：新增 `--xlsx`，纯标准库生成 io-list.xlsx（IOList/AddressConflicts/TagsWithoutHardware/HardwareWithoutTags/Summary 5 sheets）+ address-conflicts.csv / tags-without-hardware.csv / hardware-without-tags.csv；离线 bad_spec 实测 rc=1，命中5/缺失5/类型3，冲突5、无硬件标签8、无标签硬件21。
9. **doc：SKILL.md** 已更新脚本清单/静态检查表/P0–P2 能力表/fast 回归 11。**ITERATION_LOG.md** 本条。
10. **测试证据（真机 Windows / Python 3.13）**：
    - `tests/p012_unit_test.py`：7/7 通过（`tests/_tmp_p012` 临时目录跑前清理）。
    - fast 回归：26/26 通过（`C:\Users\Administrator\Doubao\chats\2026-12-16\new-chat-13\_work\fast_summary.json`、`fast_logs\`）。
    - full 真编译（V19 Update 4，`_work\full_test\AITest_copy` 副本）：scaffold + control pid/seq/drive，`--clear --yes --merge --inst DB_Dev=FB_DeviceCycle`，编译 **RESULT: PASS (0 errors)**、1 条硬件点不存在警告；`--save-even-if-mismatch` 已保存；导出 DB XML 均 `MemoryLayout=Standard`（DB_IO 7282 字节等 6 个）。
    - 回读自证：修复 `readback_verify.py` **多块源文件按声明切片**（此前拿整份多块源比单个回读块，18 差异）并修正规范化误吃 `Bool` 类型、hex 前导零、TITLE 默认行后，**17/22 一致**；剩余 5 条已定位为 V19 表示差异（DB 初值移到 BEGIN：DB_Params/DB_Sim/DB_Status；未建符号表硬件地址被导出成 `"tag__<数字>"`：FC_IO_ReadRaw/FC_IO_Write）。标准导入因这 5 条 exit 6 不保存，为已知边界（尚未把这 5 类写法纳入规范化）。
11. **未做/边界**：P3 不做；`db_offsets --check-xml` 对真实 XML 只能确认 MemoryLayout，不能逐成员数值核对；io-list.xlsx 仅 ZIP/XML 结构校验，未用 Excel/openpyxl 打开；模板 HMI_Map 与 scaffold 合并可能块名冲突（未合并真编译）。

证据目录：`C:\Users\Administrator\Doubao\chats\2026-12-16\new-chat-13\_work\`（`fast_summary.json`、`run_fast.py`、`full_test\deploy2.log`/`deploy3.log`、`full_test\report_scaffold2/3\`、`full_test\db_xml\`）。

### 34. 在线监控第一批（2026-12-17）：Openness 在线/监控表 + 纯 Python S7 只读 + 内部 DB 双门禁写入

按 2026-12-17 确认的第一批范围实施（#19 在线部分），新增文件：

1. `scripts/online_openness.ps1`（纯 ASCII，Windows PowerShell 5.1）：加载 V19 Openness，支持 `state`、`routes`、`connect`、`disconnect`、`watch-list`、`watch-create`、`watch-export`、`watch-import`、`force-list`、`force-export`。
   - `OnlineProvider` 取自 CPU `DeviceItem` 的 `GetService`；`connect` 枚举 `Modes→PcInterfaces→TargetInterfaces→Addresses`，按 `-PcInterface/-TargetInterface/-TargetAddress` 匹配并 `ApplyConfiguration`，随后 `GoOnline()` 并轮询 `State` 到 `Online`（超时返回失败）；退出前若由本脚本连接则自动 `GoOffline`。`state/routes` 只读不改连接。
   - 监控表通过 `plc.WatchAndForceTableGroup.WatchTables` 导出/导入（`ImportOptions.Override`，`-Save` 才保存工程）；强制表只做 `force-list/force-export`，不调用激活。
   - **V19 实测踩坑**：不存在 DB 的监控行（如无 DB1 工程的 `%DB1.DBW0`）导入后 TIA 把表标记为不一致，导出报 “The table is inconsistent and cannot be exported”。`watch-import` 现在导入后检查每个表 `IsConsistent`，不一致则拒绝保存。
2. `scripts/plc_s7.py`：纯标准库 S7 客户端（COTP CR/CC、S7 setup、Read Var、Write Var），支持 `DBX/DBB/DBW/DBD`、`M/I/Q` 绝对地址与 `:TYPE` 覆盖，支持 `DisplayFormat` 的 Float/Signed 推断；`write_bytes` 仅允许 DB/M，`write_address` 拒绝 Q/I，供上层门禁调用。
3. `scripts/plc_watch_xml.py`：纯 Python 监控表 XML 处理：`attribute_for`（绝对地址→Address，符号→Name）、`QuoteSymbol`（符号按段加引号）、`find_entry`（绝对地址忽略大小写与 `%`）、`upsert`（新增/更新行、设 `ModifyTrigger/ModifyValue`、缺省 `MonitorTrigger=Permanent`、删除只读 `ModifyIntention`、按字母顺序排属性、十六进制递增 ID）；`load_rows` 把 V19 导出省略的默认触发规范化为 `Permanent`。
4. `scripts/plc_online.py`：统一入口：
   - `state/routes/connect/disconnect/watch-list/watch-rows/watch-export/force-list/force-export` 调 `online_openness.ps1`；
   - `watch-set`：先导出当前表（不存在则用 V19 新表 XML），`upsert` 后输出 plan 与 `plan_hash`；不带 `--apply` 是预演；`--apply --plan-hash` 才导入，导入后再导出回读，校验地址/`ModifyValue`/`ModifyTrigger`；去掉本工具 `:TYPE` 后缀再写 TIA 地址；
   - `watch-monitor`：读取监控表绝对地址行，经 `plc_s7` 只读采样（支持 `--count/--interval`，输出 min/max/avg；符号行明确列 `unresolved`）；
   - `s7-read`：只读读取绝对地址；`s7-write`：默认 dry-run，写前读取两个 BOOL 门禁位（`--sim-mode-addr`、`--out-inhibited-addr`），两者必须 TRUE（否则退出码 4），目标仅允许 DB 区（`%Q/%I/%M` 在第 2 步拒绝），禁止写入门禁位所在 DB，`--apply` 要求匹配 plan_hash，写后逐项回读，不一致尝试回滚。
5. `references/online-debugging.md`：命令、退出码、安全契约、实测结果与边界。`SKILL.md` 脚本清单补 #19 与参考文档行。
6. `tests/online_unit_test.py`：14/14 通过（Python 3.13，Windows 本机）：地址解析/类型/范围、监控表 XML 11 项断言类、Mock S7 读/写、CLI `s7-read`、`s7-write` 门禁 FALSE 拒绝且零写入、dry-run 无写入、错误/变更目标 plan_hash 拒绝、正确哈希写入并回读一致、门禁 DB/`%Q`/`%M` 拒绝、设备丢写时回读失败并尝试回滚。
7. V19 Update 4 真机（工程副本 `F:\豆包项目文件夹\西门子AI工具审计\_online_test\AITest_online\AITest.ap19`）：
   - `watch-list` 成功；`watch-create TK_OnlineTest -Save` 成功；
   - `plc_online watch-set` 追加 `%M0.0=TRUE/OnceOnlyAtStart`：预演→`--apply`→回读 `matches=true`；
   - 更新 `%M0.0=FALSE/Permanent`：回读 `matches=true`；
   - `state` 返回 `Offline`；`routes` 返回 1 个模式、2 个 PC 接口（Realtek PCIe GbE / Siemens PLCSIM Virtual Ethernet Adapter）；
   - `force-list` 返回 1 张离线表 `Force table`；`force-export` 导出 1682 字节 XML，未激活强制。
8. **未实测/边界**：无现场 S7-1200/PLCSIM 可连，`plc_s7` 读写与 `s7-write` 门禁仅经 Mock S7 验证，未在真实 PLC 上实跑；Openness `connect` 未连真实 CPU 实测；监控表 `ModifyValue` 在 TIA 在线时是否自动触发未在真机验证（依赖 TIA 在线监视/修改开关）；下载/上传、OPC UA、TraceTagCauseLive 未包含在本批；不激活强制表。
9. **整体销账**：#19 由“未做”改为“部分对齐（第一批）”；其余非排除项 #1–#15、#21、#23–#27 与 #10 5 条规范化仍未补，整体未达 100%。

### 35. 文档一致性修复（2026-12-17，审定后）：P0-1 路径错、P0-2 在线层未进文档与回归、P1-4 主线缺回读提示

依据 2026-12-17 对本技能的审定（只读实跑 fast 回归全绿后定位），只改 `SKILL.md`，未动任何脚本：

1. **P0-1 路径错**（第 3 步第 6 条）：原写 `python $S/io_audit.py …`，而该节 `$S` 是技能根目录
   （第 2 步 `S=~/.workbuddy/skills/tia-scl-toolkit`），`io_audit.py` 只在 `scripts/` 下 —— 照抄必报
   「找不到文件」。改为 `python $S/scripts/io_audit.py …`（已实测该路径可用，离线跑通 rc=1）。
2. **P0-2 在线层未进文档与回归**：第 34 条新增的 `scripts/plc_s7.py`、`scripts/plc_watch_xml.py`、
   `scripts/online_openness.ps1`、`tests/online_unit_test.py` 在 SKILL.md 全文一次都没出现，
   回归-fast 里也没有在线测试项 —— 违反本技能自己「改脚本后必须回归」的规定。已补：
   - 脚本清单引言补 13~19 的一句话职责说明；
   - 第 19 条后新增模块表（三个实现模块 + 单测文件），并写明「改这四个文件必须跑回归 12」；
   - 回归-fast 新增 **回归 12**（`python $S/tests/online_unit_test.py`，期望 `Ran 14 tests … OK`），
     并显式标注「Mock S7 ≠ 真机验证」，避免把 14/14 说成现场可用。
3. **P1-4 主线第 5 步缺回读提示**：`deploy_scl.py` 回读自证默认开启，标准脚手架有 5 条已知
   TIA 回读表示差异未规范化（DB 初值被挪到 `BEGIN` 3 条、未建符号表的硬件地址被导出成
   `"tag__<数字>"` 2 条，见第 33 条），默认参数会判 `READBACK: DIFFERS` → exit 6 → **不保存**，
   而编译本身 `0 errors`。该坑原先只写在「full 真编译边界」段落，主线五步无任何提示。
   已在第 5 步补「回读自证默认开着，可能拦下保存」小节：说明先回读后保存的语义、
   5 类已知差异、exit 6 的三步处置顺序（看 `summary.txt` 的 `readback:` 行 → 确认只属这 5 类 →
   `--save-even-if-mismatch` 或补规范化），并强调 **exit 6 不是编译失败、工程文件一个字节都没动**。

验证（2026-12-17 本机，Python 3.13）：按新文档实跑 `python $S/tests/online_unit_test.py` → `Ran 14 tests … OK`；
`python $S/scripts/io_audit.py --from-json … --spec …` → rc=1；全文引用自检「引用但不存在」为 0。
SKILL.md 仍为 UTF-8 无 BOM、CRLF（1073 行）。**未做**：P0-3（`lad2xml.py` 硬编码 V19 与 V15~V18 窗口冲突）、
P1-5（`s7-write` BOOL 静默强转 / `rolled_back` 空写入误报）、P1-6（`watch-set` 无门禁无区域限制）、
P2-7（模板与 `assets/blocks/` 四对字节重复）、P2-8（AEW 29 项销账表编号悬空）—— 均待裁定，本次不碰。

### 36. 审定遗留项全部落地（2026-12-17）：版本不写死、BOOL 白名单、回滚自证、watch-set 区域护栏、模板同步、销账状态表

接第 35 条，按主人指令把审定出的 P0-3 / P1-5 / P1-6 / P2-7 / P2-8 与三个未列脚本一并处理。全部实跑验证。

1. **P0-3 版本不写死**（`scripts/_tiaver.py` 新增）：
   - `lad2xml.py` 原先硬编码 `<Engineering version="V19" />` 且无参数，而 `lad_import.ps1` 的
     `Test-ImportWindow` 对 V18 及以下机器要求 `API >= 文件版本` —— V19 文件在 V15~V18 上会被自己的
     导入窗口拒收（exit 5），与 frontmatter「V15~V20」和硬规则 12「版本不能写死」自相矛盾。
   - 新增 `scripts/_tiaver.py`：`--version` 显式 > `TIA_OPENNESS_ROOT` > `D://Siemens//Automation` /
     `C://Program Files\Siemens\Automation` 下带 `PublicAPI` 的最高 `Portal V*`；**探测不到就报错，
     不静默退回任何默认版本**。`lad2xml.py` 与 `plc_online.py`（新建监控表）共用。
   - 实测：本机自动探测 → `Engineering 版本：V19（本机探测）`；`--version V16` → V16；
     `--version V9` → 退出码 2；把 BASES 置空模拟无 TIA → RuntimeError 要求显式版本。

2. **P1-5 `s7-write` 两处实现瑕疵**：
   - BOOL 值原先 `v.strip().upper() in ("TRUE","1","ON","YES")`，任意非法字符串（如 `garbage`）
     被静默写成 FALSE 且不报错。改为白名单 `TRUE/FALSE/1/0/ON/OFF/YES/NO`，非法字面量退出码 2、零写入。
   - 回滚原先只要 `failed_at` 非空就置 `rolled_back=true`，**一个字节都没写出去时也报「已回滚」**。
     改为 `rolled_back`（是否真的发过回写）+ `rollback_targets`（回写项数）+ `rollback_verified`
     （回写后回读是否等于旧值）；无写入时 `rolled_back=false`、`rollback_verified=null`。

3. **P1-6 `watch-set` 区域护栏**：
   - `watch-set` 走 Openness 改工程配置、全程不连 CPU，读不到 `SimMode/OutInhibited`，
     与 `s7-write` 的双门禁不对称，但 TIA 在线启用修改时 `ModifyValue` 会真的写进 PLC。
   - 护栏放在 `_export_table` **之前**：目标在 `%Q` 默认拒绝（退出码 2、`stage=area-guard`），
     确认后果加 `--allow-output-area`；`%I`/`%M`/符号行放行但在 `warnings` 里写明「本路径无双门禁」；
     所有输出恒带 `write_path.gate = "none"`。`plan_hash` 增加 `area` 与 `allow_output_area` 两项。
   - 边界如实写进 `references/online-debugging.md`：这道护栏只挡 `%Q`，不是门禁。

4. **P2-7 模板与 blocks 同源副本**：
   - `assets/template_{pid,seq,drive,hmi_map}.scl` 是唯一源（`scaffold.py` 与
     `tests/{pid_closed_loop,seq_unit_test,drive_unit_test}.py` 读的都是它），
     `assets/blocks/` 下四个是逐字节副本，`library.json` 哈希只覆盖副本 —— 改一份另一份不会同步。
   - `lib_search.py` 新增 `check`（library.json 哈希 + 副本与模板逐字节比对，有问题退出码 1）
     与 `sync`（模板 → blocks 复制并重建索引）；`list` 也会提示漂移。
   - 新增 `tests/lib_sync_unit_test.py`：12 项（干净/副本被改/模板被改/副本缺失/哈希不符 + sync 修复），
     全部在临时目录里跑，不碰技能自带 assets。实测 12/12；`lib_search.py check` 退出码 0。

5. **P2-8 AEW 销账表编号悬空**：
   - 新增 `references/aew-audit-status.md`。原表只存在于豆包会话，技能内无副本；
     2026-12-17 实查 `C://Users//Administrator//Doubao//chats//`（只有探针/导出/报告产物，无会话文本）未找到。
   - 因此该表**只收录 ITERATION_LOG 正文能对上的条目**：#19 部分对齐、#10 的 5 条回读规范化未补、
     SCL001–SCL013 的落地情况、明确不做项；#1–#15/#21/#23–#27 只有编号没有条名，一律写
     「未知（原件不在技能内）」，不按编号顺序编。
   - 顺带记录一处日志自相矛盾：第 32 条写 cross-ob-shared-write / state-machine-deadend「仍不做」，
     第 33 条实际已实现为 E10 / E9（已核 `check_scl.py` 第 833/904 行），以代码为准。

6. **SKILL.md / references 同步**：脚本清单补 `diff_blocks.ps1`、`io_audit.ps1`、`_status.py`；
   第 6 条补 `--version`；第 16 条补 `check`/`sync` 与「模板是唯一源」；第 19 条后补两条写路径的安全等级对比；
   回归-fast 的回归 12 期望改 19 项、新增回归 13；参考文档表加 `aew-audit-status.md`；
   `online-debugging.md` 补 BOOL 白名单、回滚三字段、watch-set 护栏与 `--version`。

7. **回归（2026-12-17 本机实跑，Python 3.13，TIA V19）**：fast 全绿 ——
   bad 6错3警 / sample 0错0警 / cross_coil 1×E8 / temp_stateful 5×E6 / overlap 2×E8 / revision 2×I5 /
   pathrules 39/39 / 转译测试 4+0 与 3+0 / 覆盖度 2 通过且 JUnit 有 `<skipped>` / scaffold 自检通过 /
   lad2xml 7 网络（V19 自动探测）/ lang_plan 13 块 / 控制块 PID 全过 + 11/11 + 11/11 /
   io_audit rc=1 / p012 7/7 / diff 新增1覆盖1 / **online 19/19** / **lib_sync 12/12** / lib_search check rc=0。
   full（真编译）本轮未跑：本机有 TIA V19，但本轮改动不涉及导入链路，未重跑真编译。

8. **仍未做**：#10 的 5 条回读规范化（标准脚手架默认参数仍会 exit 6 不保存，已在 SKILL.md 第 5 步写明处置）；
   `watch-set` 护栏只挡 `%Q`；AEW 原表未找回；下载/上传、OPC UA、Trace 仍不在范围。
