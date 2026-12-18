---
name: tia-scl-toolkit
description: 西门子 S7-1200 / S7-1500 程序编写工具链（TIA Portal V15~V20，博途）。主线是"从零写一个 PLC 程序"：给一份项目描述（CPU 型号、IO 点表、设备清单、报警清单），生成完整可编译的程序骨架（数据库、IO 映射层、设备块、报警汇总、主循环、测试用例），再逐层填工艺逻辑。同时提供质量门：SCL 源码静态检查（结构配对/字段引用/双线圈/TEMP 误用/大小写重复定义）、SCL 转 Python 做无硬件单元测试（表驱动用例 + JUnit）、LAD 梯形图程序块生成（JSON 回路描述 → SimaticML → Openness 导入 TIA，支持触点/线圈/比较/算术/定时器 TON/TOF/TP）、LAD 与 SCL 语言选型、导出解析 TIA 工程（块、UDT、指令端口库）、IO 映射层与 HMI 触摸屏接口层设计、四层程序架构规范、西门子 CHM 手册检索。适用于"写一个 S7-1200 程序""新建博途项目怎么搭框架""帮我生成 PLC 程序""IO 点表怎么映射""设备块怎么写""梯形图自动生成""博途程序检查""SCL 报错排查""没有 PLC 怎么测程序""这块该用 LAD 还是 SCL""LAD 和 SCL 能不能混着写""HMI 接口怎么设计""程序框架怎么搭""PLCSIM 仿真起不来""导出博途工程里的块""整数除法为什么算错"。还支持把现有工程的块经 Openness `GenerateSource` 读回成 `.scl/.db/.udt` 源（保留 Title/NON_RETAIN/注释，也保留离线 XML→SCL 转换），导入带 SimaticML 版本窗口与覆盖后回读自证。不用于 S7-200 SMART（用 s7-200smart-awl），不用于 FBD/STL/GRAPH 生成。
agent_created: true
---

# S7-1200 / S7-1500 程序编写

## 这个技能解决什么问题

**写一个新程序**，最难的从来不是某一行语法，而是先把结构立对：数据库怎么分、IO 怎么映射、设备块怎么切、报警往哪放。结构错了，后面每加一个功能都在还债。

所以这个技能的主线是**先立骨架，再填逻辑，最后过质量门**：

```
项目描述（JSON）
    ↓  scaffold.py
可编译的骨架（DB / IO 层 / 设备块 / 报警 / 主循环 / 测试用例）
    ↓  填工艺逻辑
你的程序
    ↓  check_scl.py → scl2py.py → run_tests.py
质量门（静态检查 / 离线单元测试）
    ↓  lad2xml.py + lad_import.ps1（需要 LAD 时）
导入 TIA 编译验证
```

## 主线：从零写一个程序

### 第 1 步：写项目描述

不用写代码，先填一份 JSON：CPU 型号、IO 点表、设备清单、报警清单。这份描述就是"需求"的机器可读形式。

```json
{
  "project": {"name": "示例产线单元", "cpu": "CPU 1214C DC/DC/DC"},
  "io": {
    "di": [{"addr": "I0.0", "name": "BtnStart", "desc": "启动按钮"},
           {"addr": "I0.2", "name": "EStop", "desc": "急停", "nc": true}],
    "do": [{"addr": "Q0.0", "name": "M01Out", "desc": "1号电机接触器"}],
    "ai": [{"addr": "IW64", "name": "TempRaw", "desc": "温度",
            "lo": 0.0, "hi": 100.0, "unit": "degC", "sim": 25.0}],
    "ao": [{"addr": "QW80", "name": "HeatOut", "desc": "加热功率",
            "lo": 0.0, "hi": 100.0, "unit": "%"}]
  },
  "devices": [
    {"name": "M01", "type": "motor", "desc": "1号输送电机",
     "out": "M01Out", "run_fb": "M01RunFB", "fault": "M01Fault",
     "interlock": "SysReady"}
  ],
  "alarms": [
    {"name": "M01FaultAlarm", "desc": "1号电机故障",
     "source": "\"DB_IO\".M01Alarm"}
  ]
}
```

字段说明：

| 字段 | 必填 | 说明 |
|---|---|---|
| `io.di/do/ai/ao` | 是 | 点表。`nc: true` 表示常闭（映射层取反一次） |
| `ai[].lo/hi` | 否 | 量程，默认 0~100。`sim` 是仿真注入的默认工程量 |
| `devices[].type` | 是 | `motor` / `valve` / `cylinder` |
| `devices[].out` | 是 | 输出接哪个 DO 点。**不能省**——自动按顺序配对在设备数一变就静默接错 |
| `devices[].*_fb` | 否 | 反馈点。省略则该输入接常量 `FALSE` |
| `alarms[].source` | 否 | SCL 表达式，省略则接 `FALSE`（待填） |
| `control_blocks` | 否 | 要哪些控制类块：`pid` / `seq` / `drive`。写了才生成，默认不生成 |

`control_blocks` 决定要不要把下面三个**通用**控制块复制进工程，都是自带闭环测试的：

| 值 | 生成文件 | 用途 | 配套测试 |
|---|---|---|---|
| `pid` | `45_FB_PID.scl` | 位置式 PID：死区/微分滤波/条件积分抗饱和/无扰切换/外部跟踪 | `tests/pid_closed_loop.py` |
| `seq` | `46_FB_Seq.scl` | 多步顺序机：步号/步计时/超时分支/暂停/单步/跳转 | `tests/seq_unit_test.py` |
| `drive` | `47_FB_Drive.scl` | PROFIdrive 报文 1：STW1 控制字、ZSW1 状态字、就绪超时、诊断码 | `tests/drive_unit_test.py` |

选用依据、参数整定、报文位定义见 `references/control-blocks.md`。
**这三块不含任何项目专属逻辑**，谁都能用；要不要用、怎么接线由你在工艺层决定。

完整示例见 `assets/project_spec_example.json`。

### 第 2 步：生成骨架

```bash
S=~/.workbuddy/skills/tia-scl-toolkit
python $S/scripts/scaffold.py 你的描述.json -o ./MyProject
```

生成 7 个基础 SCL 文件 +（可选）3 个控制类块 + 测试用例 + 说明文档：

| 文件 | 内容 |
|---|---|
| `20_DB.scl` | DB_Raw（原始值）/ DB_IO（逻辑层唯一数据源）/ DB_Params / DB_Sim / DB_Status / DB_Alarms。末尾一行 `//@instance-db` 声明设备实例 DB |
| `30_FC_Scale.scl` | 模拟量换算 `FC_AnalogToEng` / 有效性 `FC_AnalogOK` / 反算 `FC_EngToRaw` |
| `31_FC_IO.scl` | IO 映射层：实机路径 / 测试注入路径 / 无分支映射 / 输出唯一出口 |
| `40_FB_Device.scl` | 设备块：`FB_Motor` / `FB_Valve` / `FB_Cylinder`（按需生成），REGION 分区 |
| `50_FB_DeviceCycle.scl` | 设备调度 FB：Static 段放设备多重背景，`#实例名(...)` 调用，只接线不写逻辑 |
| `60_FC_Alarm.scl` | 报警汇总：逐位采集 / 任意报警 / 位压缩字 |
| `90_OB_Main.scl` | 主循环：输入 → 映射 → 设备 → 报警 → 输出 |
| `45/46/47_FB_*.scl` | 可选控制块，由 `control_blocks` 决定 |

**生成完会自己跑一遍静态检查**。检查不通过说明是脚手架缺陷，不是你的描述有问题——脚本会明确报出来。

设备实例 DB（`DB_Dev`）不是 SCL 能生成的东西：TIA 外部源不认 `DATA_BLOCK "X" "FB_Y"`，
必须由 Openness 的 `CreateInstanceDB` 建。骨架里只留一行声明，导入时用 `--inst` 兑现（见第 5 步）。

**非优化 DB 是默认值**：现场外接昆仑通态等第三方触摸屏，DB 必须使用绝对地址（`DB1.DBX0.0`）。
`scaffold.py` 生成的全局 DB 默认全部 `S7_Optimized_Access := 'FALSE'`；需要优化访问才加 `--optimized-access`。
但 S7-1200 的 **OB 必须优化访问**（V19 真编译实测：OB 写 FALSE 会报
`The property "Optimized block access" must be set for organization blocks on S7-1200 modules`），
所以 `90_OB_Main.scl` 保持 `TRUE`。DB 非优化后可用 `db_offsets.py` 生成地址表（见脚本清单）。

### 第 3 步：填工艺逻辑

骨架里**没有**工艺判断，这是故意的。骨架只保证：数据流对、IO 映射对、设备块接口对。你要补的是：

1. **工艺层**：联锁条件、顺序启停、自动/手动仲裁、状态机。建议一个工艺一个 FC。
2. **DB_IO 的命令位**：骨架里 `M01Cmd` 没人写，工艺层要负责置位/复位它。
3. **报警来源**：`DB_Alarms` 的 `source` 留空处。
4. **HMI 接口**：`assets/template_hmi_map.scl` 是现成的四区模板。
5. **控制块接线**：`control_blocks` 只把块放进工程，不会替你接 PV/SP/步条件/报文地址——
   工艺层要负责调用它们并接好输入输出。PID 参数（Kp/Ti/Td）必须现场整定，别照抄示例值。
6. **核对 IO 地址**：描述里的地址必须和 TIA 硬件组态一致。有工程就直接跑
   `python $S/scripts/io_audit.py --project <工程.ap19> --spec spec.json`，它会逐条比对并给出该 CPU 的实际可用范围
   （只读，不改工程）。没有工程时才退回人工核对——别再凭印象写地址。

### 第 4 步：过质量门

```bash
python $S/scripts/check_scl.py ./MyProject        # 静态检查，先清错误级
python $S/scripts/scl2py.py ./MyProject -o _gen   # 转译
python $S/scripts/run_tests.py ./MyProject/tests/cases.json --gen _gen
```

测试用例是 JSON，不用会 Python。`seq` 验证时序（定时器、状态机），`cycles` 连跑 N 周期，`--junit` 出 CI 报告。

### 第 5 步：进 TIA

一键导入 + 编译用 `deploy_scl.py`（它负责 GBK 转码、按依赖排序、外部源生成块、建实例 DB、编译并报错误数）。

**日常改现有工程 → 用这条（不删任何已有块）：**

```bash
python $S/scripts/deploy_scl.py --project <工程副本.ap19> --src ./MyProject \
    --merge --inst DB_Dev=FB_DeviceCycle
```

**整包重建 → 才用下面这条（`--clear` 会清空工程里所有块）：**

```bash
python $S/scripts/deploy_scl.py --project <工程副本.ap19> --src ./MyProject \
    --clear --yes --merge --inst DB_Dev=FB_DeviceCycle
```

`--clear` 有三道限制，不是随手加的开关：

1. 不给 `--yes` 直接中止，连工程都不打开，也不列清单；
2. `--project` 路径不像副本时**拒绝执行**，要动正式工程必须显式加 `--i-know`。
   副本特征只认两种写法：目录名/工程名**整段**等于 `副本 / 备份 / copy / _bak / bak / test /
   试验 / temp / tmp / scratch / demo / 演示`，或段尾用 `_ - .` 引出其中之一
   （`PLC_copy`、`Line1_bak`、`proj.test`）。向上再看两级目录，因为「副本统一放 `_copy` 目录」是常见做法。
   **不再用子串匹配**——`latest` 里也含 `test`、`copywriter` 里含 `copy`，
   子串匹配会把叫 `Latest`、`Fastest_Line` 的正式工程放过去，`--clear` 就清了真工程（实测 2026-12-13 复现）。
   放行时会打一行 `[gate] 副本判定：命中「…」 -> 允许 --clear`，为什么放行留在记录里；
3. 动手前自动把工程复一份到同级 `_snapshots/`，路径打在屏幕上。这是**文件级复制**，
   不是 TIA 归档（`.zap`）——需要能回导的归档，请在 TIA 里另做。

| 参数 | 作用 |
|---|---|
| `--clear` | 导入前清空工程里所有块（整包重建时用；须配 `--yes`，路径须像副本或加 `--i-know`，执行前自动留快照） |
| `--yes` | 确认 `--clear` 的删除 |
| `--i-know` | 绕过「路径不像副本」的拦截，只在确认要动正式工程时用 |
| `--merge` | 把多个 .scl 合成一个外部源，避免块间依赖导致的生成顺序问题 |
| `--inst DB名=FB名` | 用 Openness 建实例 DB，可重复给。脚手架固定要 `DB_Dev=FB_DeviceCycle` |
| `--no-compile` | 只导入不编译（调试通道时用） |
| `--fail-on-hw-warning` | 把「源码引用的 IO 点在组态里不存在」的编译警告当阻断：不判 PASS、不升 S1、退出码 2。默认只提醒 |
| `--force-open` | 目标工程已在 TIA 里打开时仍然执行。默认被连接前状态检查拦下（退出码 3，工程一点不碰） |
| `--i-know-version` | 工程版本低于本机 TIA 时仍然执行。默认被版本闸拦下（退出码 4）——跨版本打开会在保存时把工程升级，不可逆 |

`--force-open` / `--i-know-version` 分别对应两道**连接前闸门**（见硬规则第 11、12 条）。
两个开关都只在你确认过后果时加；不加时脚本在打开工程之前就退出，什么都不改。

启用了 `control_blocks` 就还要给每个块加 `--inst`（如 `--inst FB_PID_DB=FB_PID`），
`00_方案说明.md` 会直接生成这条完整命令。可重复给多个 `--inst`，脚本会自己拆开并递增分配 DB 编号。

脚本按 `UDT/FB → DB → FC → OB` 排序，末尾统一编译。**判成功以 `RESULT: PASS (0 errors)` 为准**，
`STATE` 会被工程历史警告污染，不作为依据。两条计数口径已经钉住：

- `warnings` 取 TIA 那条 `Compiling finished (errors: …; warnings: …)` 汇总条目。
  `r.Messages` 顶层可能有多个条目、每条都自带 `WarningCount`，求和会把汇总条目重复计一次
  （实测 V19：真 1 条警告，求和出来 2）。输出里另有一行
  `COUNT: top-entries=… sum=… used=… from=…`，计数从哪来是看得见的，不是猜的。
- 编译消息是嵌套的，脚本递归摊平再打印。

编译虽 `errors=0`，但出现 `Inputs or outputs are used that do not exist in the configured hardware`
（源码引用了组态里没有的 IO 点，如 1214C 上写 `%QW80`）时，报告和 `状态.md` 会写
`硬件点不存在=N 条`，只提醒、照旧升 S1——因为 S1 的定义就是「编译器受理」。
要把这类警告当阻断，加 `--fail-on-hw-warning`：不判 PASS、不升 S1、退出码 2。
理由很实在：编译通过只说明语法和类型成立，不说明那个点在真机上有输出。

**回读自证默认开着，可能拦下保存——先看这条再判「部署失败」**

`deploy_scl.py` 默认开启回读自证（`--no-verify-readback` 可关）：导入前后各把全工程块与 UDT
`GenerateSource` 一遍，用 `readback_verify.py` 按块名规范化比对，**先回读、后保存**——
一致才 `Save()`；有差异或无法回读就输出 `NOT SAVED`、退出码 6，磁盘上的 `.ap19` 原样不动。

脚手架标准产物目前有 5 条已知的 TIA 回读表示差异**尚未纳入规范化**（技能 v33 真机实测记载）：
DB 初值被 TIA 重新导出时挪到 `BEGIN`（`DB_Params` / `DB_Sim` / `DB_Status` 共 3 条）、
未建符号表的硬件地址被导出成 `"tag__<数字>"`（`FC_IO_ReadRaw` / `FC_IO_Write` 共 2 条）。
所以**标准脚手架走默认参数会判 `READBACK: DIFFERS` → exit 6 → 不保存，而编译本身是 `0 errors`**。

遇到 exit 6 的处置顺序：

1. 看报告 `summary.txt` 的 `readback:` 行和 `<report>/readback/before|after/` 差异清单；
2. 确认差异只属于上面这 5 类（不是块内容真的写坏）——属于就加 `--save-even-if-mismatch` 保存，证据保留；
3. 差异超出这 5 类，按真差异处理：改源或补规范化规则，**不要**无脑加开关。

**别把 exit 6 当成编译失败**：它一个字节都没写进工程，工程文件哈希与修改时间都不变。

需要 LAD 块时用 `lad2xml.py` 生成 XML，再用 Openness 导入。
**导入前必须在工程副本上验证**，见下文「LAD 生成」的安全约束。

---

## 场景路由

| 你手上有什么 | 走哪条 |
|---|---|
| 只有工艺描述和点表 | 主线五步，从 `scaffold.py` 开始 |
| 已有一个 SCL 工程要审 | `check_scl.py` → 按错误级逐条核实 |
| 有程序但没硬件，想验证逻辑 | `scl2py.py` + `run_tests.py` |
| 已有一个工程，想知道结构该怎么改 | `lad_import.ps1 -List` 读出真实块与语言，再 `lang_plan.py` 拿建议 |
| 要交付 LAD 给现场维护 | `lad2xml.py` 生成模板化的联锁回路，复杂逻辑仍写 SCL |
| 不确定某块用 LAD 还是 SCL | `lang_plan.py` |
| 想确认手册里某句话在 TIA 是否仍然成立 | `chm_search.py` + `references/scl-v5-vs-tia.md` |

---

## 程序结构规范

### 四层分层

| 层 | 职责 | 块 | 语言 |
|---|---|---|---|
| **IO 层** | 物理点 ↔ 内部变量，量程换算、断线检测 | `FC_IO_ReadRaw` / `FC_IO_Map` / `FC_IO_Write` | SCL，一行一个点 |
| **设备层** | 单台设备：电机、阀、气缸。命令进、状态出 | `FB_Motor` / `FB_Valve` / `FB_Cylinder` | SCL，REGION 分区 |
| **工艺层** | 联锁、时序、模式切换、状态机 | `FC_Process` | LAD 或 SCL |
| **运算层** | PID、曲线、统计 | `FB_PI` / `FB_Curve` | SCL |

**铁律：物理地址只出现在 IO 层。** 逻辑块一律引用 `DB_IO`。改点、换模块、换 CPU 只动一个文件。

### 设备实例用多重背景，不用单实例 DB

目标是下面这个结构，**但它不是能直接写进 .scl 外部源的代码**——照抄只会得到空 DB：

```scl
// 结构示意（不要写进 .scl 外部源）：
//   DB_Dev := FB_DeviceCycle 的实例 DB
//   M01 : "FB_Motor"      // 设备状态在这个实例里
//   V01 : "FB_Valve"
//   ...
```

原因见第 2 步与硬规则第 10 条：`DATA_BLOCK "X" "FB_Y"` 这种写法在外部源里
会得到一个**空** DB，接口根本不展开。真建实例 DB 只能走 Openness：

```bash
python $S/scripts/deploy_scl.py --project <工程副本.ap19> --src ./MyProject \
    --inst DB_Dev=FB_DeviceCycle
```

调用时写**变量访问**：`"DB_Dev".M01.Cmd := ...`。别写成 `"DB_Dev".M01(Cmd := ...)`——
「从全局 DB 里取实例再直接调用」TIA 编译器不接受（报 `Invalid function block call`
+ `Tag 'M01' is not declared`），见硬规则第 8 条。设备集中在一个块里，备份和对比不用在几十个 DB 里翻。

### REGION 就是「方法」

```scl
FUNCTION_BLOCK "FB_Motor"
BEGIN
   REGION ExecuteCommands      // 命令 → 内部输出
   REGION UpdateInternalState  // 内部状态推进（定时器在这里）
   REGION PublishStatus        // 内部状态 → 公开接口
END_FUNCTION_BLOCK
```

200 行平铺没人看得懂；分了 REGION 就能一眼看出块的结构。

### 块头注释

```scl
//===============================================================================
// Title:            FB_Motor —— 单向电机启停与联锁
// Comment/Function: 启停、运行反馈确认、故障报警。不做联锁判断。
// Library/Family:   Project / Device
// Author:           xxx
// Tested by:        单元测试 4/4；PLCSIM 空载验证启停
//-------------------------------------------------------------------------------
// Version  | Date       | Author | Changes applied
//----------|------------|--------|----------------------------------------------
// v1.0.0   | 2026-12-11 | xxx    | 初始版本
//===============================================================================
```

`Tested by` 必须写清验证到哪一步，不许写"已测试"。完整模板见 `assets/template_block_header.txt`。

账本要能自动核：`check_scl.py` 的 **I5** 会比对「块头里最后一条日期」与「源文件修改时间」，
前者更早就提示**改了没记账**。`deploy_scl.py --stamp-header "摘要" --stamp-author 作者`
在编译通过后自动补一行 `//  Rev : 0.1.1 | 日期 | 作者 | 摘要`（编译没过不记账）。

刚生成的工程出现几条 I5 是**正常的**：脚手架的头注释日期取自 `spec.json` 的 `project.date`，
spec 里的日期比今天旧时，检查器就会说"这账比文件旧"。要消掉就更新 spec 的 date，
或者干脆让 `--stamp-header` 补一行今天的。

### 语言能指定到哪一级

| 层级 | 能指定 | 说明 |
|---|---|---|
| 工程级 | ✅ | 全 SCL、全 LAD、混合，TIA 都支持 |
| **块级**（每个 OB/FB/FC 独立） | ✅ | 块属性 → 语言。这就是"指定哪块用什么" |
| 块内（前几行 LAD、后几行 SCL） | ❌ | 一个块只能一种语言 |
| 网络级 | ❌ | 同一 LAD 块内所有网络都是 LAD |

**"程序某部分换语言"的正解是拆块**：把那部分抽成独立 FC/FB，主块里调用。判据不是行数，是"这部分要不要被测试"——只要有一部分必须测，整块就该是 SCL。

**已写代码的块不能改语言**，TIA 要求块里没有程序。实际操作是新建 → 重画 → 删旧。所以语言决策要在建块之前做。

---

## IO 映射层：唯一出口 + 唯一注入点

```
%I/%IW  →  [FC_IO_ReadRaw]  →  DB_Raw  →  [FC_IO_Map]  →  DB_IO  →  逻辑层
                ↑
          测试时换成 [FC_SimRaw]
```

- `FC_IO_Map` **永远无分支**，一行一个点，可对着点表逐行核对。
- 切换只发生在「谁填 `DB_Raw`」这一层，OB1 里换一个调用即可。
- 输出只有一个出口 `FC_IO_Write`，注入期间禁止接管输出（假输入配真输出是最危险的组合）。

### 为什么必须留测试注入点

| 逻辑层读什么 | 不接硬件能不能测 |
|---|---|
| 直接读 `%I0.0` | **不能**。必须给真实信号：接开关、短接、4-20mA 源 |
| 读 `DB_IO.M01RunFB` | **能**。改一个变量就测，可脚本批量驱动 |

强制表不是替代方案：S7-1200 强制表有点数上限，十几二十点就压不进去了；而且强制是临时手段，沉淀不成测试用例。

**注入开关的权限必须在工程师侧**，不能放触摸屏——屏上按一下就忽略全部真实传感器、拿假数据开真设备，是安全事故级缺陷。

---

## 脚本清单

1~4 管「写和验」，5 管语言决策，6 管 LAD，7 查手册，8 管进 TIA，9 管点表核对，10 管覆盖前看差异，11 管把现有工程读回成 `.scl/.db/.udt` 源，12 做导入后回读自证，
13 出非优化 DB 地址表，14 做离线关系/状态机分析，15 出项目文档，16 是轻量组件库，17 管注释表，18 预检 XML，19 管在线连接/监控表/S7 只读与受控写入。
另有几个辅助（一般用不到）：`diagnose_compile.ps1`（导出编译消息细节）、`probe_es.ps1`（Openness API 反射探针）、
`tests/probes/` 下的建工程/读地址探针（Openness 升级后用来确认 API 形状）、
`diff_blocks.ps1` 与 `io_audit.ps1`（对应 .py 版的手工 PowerShell 通道，调 Openness 时用）、
`scripts/_status.py`（工程状态 S0/S1 的内部模块，被 `deploy_scl.py` 引用，不要单独跑）。

```bash
S=~/.workbuddy/skills/tia-scl-toolkit/scripts

# 1 生成程序骨架（主线入口）
python $S/scaffold.py spec.json -o ./MyProject

# 2 静态检查（零依赖，随时可跑）
python $S/check_scl.py <工程目录>
python $S/check_scl.py <工程目录> --json > report.json

# 3 转译成 Python（需要 Python 3.10+）
python $S/scl2py.py <工程目录> -o _gen

# 4 表驱动测试
python $S/run_tests.py cases.json --gen _gen --junit junit.xml

# 5 语言选型：每块该用 LAD 还是 SCL
python $S/lang_plan.py <工程目录>
python $S/lang_plan.py <工程目录> --blocks-from blocks.txt

# 6 生成 LAD 块（JSON → SimaticML → 导入 TIA）
python $S/lad2xml.py recipe.json -o out.xml
#   文档头 <Engineering version> 不能写死：缺省从本机已装 Portal 探测，
#   探测不到就报错；要给别的版本用就显式 --version V16（V18 及以下机器只收 API>=文件版本）
python $S/lad2xml.py recipe.json -o out.xml --version V16
powershell -File $S/lad_import.ps1 -Xml out.xml -Project <xxx.ap19> -NoSave
powershell -File $S/lad_import.ps1 -Xml out.xml -Project <xxx.ap19> -Replace \
    -DiffReport ./_reports/diff_x     # 覆盖同名块。必须先跑 diff_blocks，否则拒绝
powershell -File $S/lad_import.ps1 -List -Project <xxx.ap19>            # 只读：列块与语言
powershell -File $S/lad_import.ps1 -Export <目录> -Project <xxx.ap19>   # 导出全部块为 XML
powershell -File $S/lad_import.ps1 -ExportTypes <目录> -Project <xxx.ap19>  # 导出 UDT

# 7 查西门子 CHM 手册（任何 .chm 都能查）
python $S/chm_search.py search "<手册>.chm" 整数除法
python $S/chm_search.py show   "<手册>.chm" 两整数相除

# 8 一键导入 SCL 工程并编译（主线出口；底层是 scl_import.ps1 + Openness 外部源）
#   日常改现有工程（不删块）：
python $S/deploy_scl.py --project <工程副本.ap19> --src ./MyProject --merge \
    --inst DB_Dev=FB_DeviceCycle
#   整包重建（会清空所有块；路径须像副本，执行前自动留快照）：
python $S/deploy_scl.py --project <工程副本.ap19> --src ./MyProject --clear --yes \
    --merge --inst DB_Dev=FB_DeviceCycle
#   编译通过后顺手补修订记录（失败的一版不记账）：
python $S/deploy_scl.py --project <工程副本.ap19> --src ./MyProject --merge \
    --stamp-header "修液位联锁" --stamp-author 张三

# 9 点表 ↔ 硬件组态比对（只读；有不存在的点就以 1 退出）
python $S/io_audit.py --project <工程.ap19> --spec ./spec.json --report ./_reports/io_x
python $S/io_audit.py --from-json io_export.json --spec ./spec.json   # 离线只验规则

# 10 覆盖前差异报告（只读；跑前跑后比对工程哈希自证）
python $S/diff_blocks.py --project <工程副本.ap19> --src ./MyProject --report ./_reports/diff_x

# 11 读回现有工程（只读导出 → 直接生成可编辑的 .scl/.db/.udt 源；LAD/FBD 块不支持）
powershell -File $S/scl_export.ps1 -Project <工程副本.ap19> -OutDir ./MyProject_from_tia
#    离线备用：导出 SimaticML XML 再用 scl_from_xml.py 转 SCL（保真度低于 GenerateSource）
powershell -File $S/lad_import.ps1 -Export ./_reports/xml_x -Project <工程.ap19>
python $S/scl_from_xml.py ./_reports/xml_x ./MyProject_from_xml

# 12 回读自证单独跑（导入时已自动执行；也可手工比对）
python $S/readback_verify.py --src ./MyProject --after ./_reports/<ts>/readback/after
python $S/readback_verify.py --xml candidate.xml --after after.xml

# 13 非优化 DB 绝对地址表（给昆仑通态等第三方屏 / Modbus 网关用；不给号时写 DB?）
python $S/db_offsets.py ./MyProject --out ./_reports/db_layout --db-number DB_IO=101
python $S/db_offsets.py ./MyProject --check-xml ./_reports/xml/DB_IO.xml
#   产出 db_layout.csv / .md / .json；优化访问 DB 直接拒绝（退出码 1/2）

# 14 离线关系/因果/状态机分析
python $S/analyze_refs.py ./MyProject --out ./_reports/refs
#   调用图、DB 成员多重背景调用、状态机（Mermaid）与 JSON blocks/calls

# 15 生成项目文档（Markdown + Mermaid，含 LAD XML 基本网络框图）
python $S/render_doc.py ./MyProject --out ./_reports/doc

# 16 轻量组件库（4 个通用块：FB_Drive / FB_PID / FB_Seq / HMI_Map）
python $S/lib_search.py list
python $S/lib_search.py search pid
python $S/lib_search.py card fb-pid
python $S/lib_search.py compare --project ./MyProject
python $S/lib_search.py check        # 哈希 + 模板同步校验，有问题退出码 1
python $S/lib_search.py sync         # 模板 -> assets/blocks/ 同步并重建 library.json
python $S/lib_extract.py --id fb-pid --out ./MyProject/_lib
#   **模板是唯一源**：assets/blocks/ 下的四个文件是 assets/template_{pid,seq,drive,hmi_map}.scl
#   的逐字节副本（scaffold.py 与 pid/seq/drive 三个单测读的都是模板）。
#   改了模板必须 sync；只改副本会让组件库与脚手架/单测跑的不是同一份代码。

# 17 注释表导出 / 回写（CSV；默认 dry-run，--apply 先备份）
python $S/comment_table.py export ./MyProject --out ./_reports/comments
python $S/comment_table.py apply ./_reports/comments/comments.csv --src ./MyProject
python $S/comment_table.py apply ./_reports/comments/comments.csv --src ./MyProject --apply

# 18 XML 预检：类型检查/编译前先验 XML 良构与 XSD（check_scl --xml 自动调用）
powershell -File $S/preflight_xml.ps1 -XmlPath candidate.xml

# 19 在线连接 / 监控表 / S7 只读 / 内部变量受控写入（详见 references/online-debugging.md）
python $S/plc_online.py state   --project "$P"
python $S/plc_online.py routes  --project "$P"
python $S/plc_online.py watch-list --project "$P"
python $S/plc_online.py watch-rows --project "$P" --table "TK_Monitor"
python $S/plc_online.py watch-set  --project "$P" --table "TK_Monitor" --address "%DB101.DBW0:INT" --value 123 --trigger OnceOnlyAtStart --save
python $S/plc_online.py watch-monitor --project "$P" --table "TK_Monitor" --ip 192.168.0.1 --rack 0 --slot 1
python $S/plc_online.py s7-read --ip 192.168.0.1 --address "%DB101.DBW0:INT"
python $S/plc_online.py s7-write --ip 192.168.0.1 --sim-mode-addr "%DB100.DBX0.0" --out-inhibited-addr "%DB102.DBX0.0" --set "%DB103.DBW0:INT=123"
python $S/plc_online.py force-list --project "$P"
```

`plc_online.py` 只是统一入口，底下三个模块可单独调用、也各有单测：

| 模块 | 作用 |
|---|---|
| `scripts/plc_s7.py` | 纯标准库 S7 客户端（ISO-on-TCP / TCP 102），不依赖 snap7/Sharp7；自带 `read` 子命令，只读 |
| `scripts/plc_watch_xml.py` | 监控表 SimaticML 解析/增改行/属性排序的纯 Python 逻辑（无 Openness 依赖，可离线单测） |
| `scripts/online_openness.ps1` | Openness 在线通道：state/routes/connect/watch-*/force-*；**必须纯 ASCII**，只能跑 Windows PowerShell 5.1 |
| `scripts/_tiaver.py` | TIA Portal 版本解析（`lad2xml.py` 与 `plc_online.py` 共用）：显式 `--version` > `TIA_OPENNESS_ROOT` > 本机最高 `Portal V*`；探测不到就报错，不静默兜底 |
| `tests/online_unit_test.py` | 上述三者的离线单测（地址解析、监控表 XML、Mock S7 读写与 `s7-write` 门禁、watch-set 区域护栏），19 项 |

改这四个文件中的任何一个，都要跑回归 12（见「回归-fast」）。

**两条写路径的安全等级不一样，别混用**：

- `s7-write`（直连 CPU）：写前读 `SimMode` + `OutInhibited` 两个门禁位，都为 TRUE 才写；
  目标只允许 DB 区、且不能落在门禁所在 DB；BOOL 值只接受 `TRUE/FALSE/1/0/ON/OFF/YES/NO`，
  其它写法直接报错（不做静默强转）；默认 dry-run，`--apply` 必须带同一 `plan_hash`；
  写后逐项回读，不一致就回滚并回读验证（`rolled_back` / `rollback_targets` / `rollback_verified`，
  一个字节都没写出去时 `rolled_back` 为 false）。
- `watch-set`（改工程里的监控表配置，**不连 CPU**）：**没有** `SimMode/OutInhibited` 门禁。
  所以默认拒绝给 `%Q` 输出映像配 `ModifyValue`（TIA 在线启用修改时会直接改写过程映像输出）；
  `%I` / `%M` / 符号行放行但会在结果里给 `warnings`，且结果恒带 `write_path.gate = "none"`。
  真要动 `%Q`，先想清楚再 `--allow-output-area`。

**注意扩展名**：`GenerateSource` 的原生扩展名按对象类型写死 —— 代码块 `.scl`、全局/实例 DB `.db`、
UDT `.udt`（V19 Update 4 实测：UDT 给 `.scl/.db/.txt` 都报
`Sources from UDT can only be exported when the target file has the extension '.udt'.`）。
`check_scl.py`、`diff_blocks.py`、`deploy_scl.py`、`scl_import.ps1`、`readback_verify.py` 都认这三种扩展名；
`.db` 只被当作源码读入当且仅当文本里有 `DATA_BLOCK` 定义（普通 SQLite `.db` 会被忽略）。
UDT 也走外部源（`.udt`）导入，`deploy_scl.py` 的排序把 `TYPE` 排在最前（UDT ← FB ← DB ← FC ← OB）。

第 6、8 步依赖本机 TIA Portal + Openness（`Siemens.Engineering.dll`）。
脚本自动在 `D:\Siemens\Automation` / `C:\Program Files\Siemens\Automation` 下找最新的 `Portal V*`，
也可用环境变量 `TIA_OPENNESS_ROOT` 指定。找不到就报错，不会静默失败。

PowerShell 通道（`lad_import.ps1` / `scl_import.ps1`）**必须纯 ASCII**：
PS 5.1 按 GBK 解码无 BOM 的 UTF-8 文件，一个中文注释就能让整个脚本语法崩掉。
`deploy_scl.py` 会自动把 `.scl` 转成 GBK + CRLF 再交给它，不用手工处理编码。

### 静态检查查什么

| 级别 | 编号 | 查什么 |
|---|---|---|
| 错误 | E0 | 源文件无法读取 / 目录无源文件 |
| 错误 | E1 | 块结构不配对（IF/FOR/CASE/REGION/VAR/STRUCT） |
| 错误 | E2 | 引用未定义的 DB，或 DB 中不存在的字段 |
| 错误 | E3 | 调用未定义的块 |
| 错误 | E4 | 双线圈：同一 %Q **顺序**赋值多次（分支内互斥只提示） |
| 错误 | E5 | 数组常量下标越界 |
| 错误 | E6 | **TEMP 被当跨周期状态用**：①首次出现即自引用（计数器永不进位）；②`VAR_TEMP` 里声明了 `TON/TOF/TP/TONR/CTU/CTD/CTUD/R_TRIG/F_TRIG/IEC_*` 或项目内 FB 实例（含其数组）——TEMP 每周期重置，状态永远丢（规则思路搬自 AEW `stateful-on-temp`） |
| 错误 | E7 | 同一块内变量重复定义，**含仅大小写不同** |
| 错误 | E8 | **跨块双线圈 / 跨块重叠写**：同一 %Q 被 ≥2 个块写入；或地址不同但**覆盖到同一位**（`%QW64` 与 `%Q64.0`）——块内都合法，现场互相顶掉 |
| 错误 | E9 | **状态机死路**：CASE 里给选择器赋值的分支存在无法到达的分支/没有出口（普通 CASE 不误报） |
| 错误 | E10 | **跨 OB 共享写**：ProgramCycle（OB1/OB_Main/Main）与 CyclicInterrupt（OB30–38）共写同一 DB 成员/%Q/%M（含位区间重叠）；`@allow-dual-coil` 与 `_IO` 块豁免 |
| 错误 | E11 | 块号重复（`//@block-number N` 声明同号） |
| 警告 | W0 | 同一 %Q 在**分支中**赋值多次（互斥提示；顺序多次是 E4） |
| 警告 | W1 | 除法分母未见零值保护 |
| 警告 | W2 | 声明但从未引用的 DB 字段 |
| 警告 | W4 | 魔法数字（出现 ≥3 次逐个列，2 次汇总） |
| 警告 | W5 | 命名不符合 PascalCase / camelCase |
| 警告 | W6 | 块缺头注释（Title/版本/变更记录） |
| 警告 | W7 | 块体 >40 行却未用 REGION 分区 |
| 警告 | W8 | 同一数组硬编码下标 ≥5 处 |
| 提示 | I1 | LAD 块（源文件无文本形式，无法静态检查） |
| 提示 | I2 | REAL 用 `=` 比较（浮点相等不可靠） |
| 提示 | I3 | GBK 编码（STEP 7 外部源按 ANSI 读，GBK 是安全编码，勿转 UTF-8） |
| 提示 | I4 | 有源文件被排除规则跳过，报告里显式列清单 |
| 提示 | I6 | 跨块双线圈检查豁免了哪些块，及豁免理由（`_IO` 命名 / `@allow-dual-coil`） |
| 提示 | I5 | 块头有 Revision 段，但最后一条日期早于文件修改时间 → **改了没记账** |
| 提示 | I7 | OB 类别汇总（ProgramCycle / CyclicInterrupt 等），供 E10 核对 |

**关键设计**：排除规则只有一份，在 `scripts/_pathrules.py`，`check_scl.py` 与 `scl2py.py` 共用——
两个脚本各写一套时曾出现「同一目录，一个扫得到、一个扫不到」。

排除的是产物/备份/导出类目录：`tia/ scl_gbk/ gbk/ utf8/ export(s)/ backup/ bak/ old/ archive/
xref/ vci/ __pycache__/ node_modules/ .venv/`，以及 `_bak* / bak* / _gen* / _snapshots* / _archive*`
开头的目录。**不是**「任何下划线开头的目录」——`_simrt/ _dl/ _cabx` 这类真实工作目录照常扫。

判据只看**相对 root 的路径**：工程放在 `F:\_work\proj` 时，`_work` 不会把整个工程排除掉。
按相对路径而非文件名做键——同名备份文件会静默覆盖正式文件，实测导致 295 条假错误。

**被跳过的源文件必须报出来**（`check_scl` 报 I4，`scl2py` 报 `[跳过]` 清单），
并给守恒数「候选 = 检查 + 跳过」。静默排除曾把坏文件藏出"0 错 0 警告"的假通过。
工程本身就在被排除目录里时，两个脚本都支持 `--no-exclude` 强制全收。

### 写进工程之前先看差异

覆盖一个块 = 先删再导入，**没有撤销**。原来这条路上没有任何视图能看清「要动哪些块」。
`diff_blocks.py` 补的就是这一步（只读，不写工程）：

```bash
# 三张表：新增块 / 将被覆盖的块 / 工程里有但源目录没有的块
python $S/diff_blocks.py --project <工程副本.ap19> --src ./MyProject --report ./_reports/diff_x
python $S/diff_blocks.py --project <工程> --src ./MyProject --strict   # 有覆盖就以退出码 3 退出
```

报告末尾带**只读自证**：跑前跑后各算一次工程文件哈希（`.ap19` + 同名目录全部文件）。
哈希一致才写「确实没改」，不一致就明说「这次只读这句话不算数」——不假装。

`lad_import.ps1 -Replace` 现在**强制**先有差异报告：

```bash
powershell -File $S/lad_import.ps1 -Xml out.xml -Project <ap19> -Replace -DiffReport <报告目录>
powershell -File $S/lad_import.ps1 -Xml out.xml -Project <ap19> -Replace -NoDiffChecked  # 跳过的书面记录
```

三条拒绝路径：没给 `-DiffReport`、报告目录里没有 `diff_blocks.txt`、报告压根没提到这个块名
（说明报告是旧的或给错了工程）。`-NoDiffChecked` 是唯一的逃生口，且会在输出里留一行 WARNING。

### 改别人的工程：先把现有块读回成 `.scl`

**首选：Openness `GenerateSource` 直接生成 `.scl/.db/.udt` 源**（V19 反射 + 真机实测，2026-12-16）。

> 更正（2026-12-16）：此前这里写过「V19 Openness 没有从块生成源的 API」，**不完整**。
> `PlcExternalSourceSystemGroup` 上有
> `GenerateSource(IEnumerable<IGenerateSource>, FileInfo[, GenerateOptions])`，
> `PlcBlock` 和 `PlcType`（UDT / PlcStruct）都实现 `IGenerateSource`，`GenerateOptions` 有 `None` / `WithDependencies`。
> 规则（实测 V19 Update 4）：代码块目标文件必须 `.scl`（给 `.txt/.awl` 报错），
> DB 目标文件必须 `.db`（给 `.scl` 报错），UDT 目标文件必须 `.udt`（给 `.scl/.db/.txt` 都报错），
> 目标文件已存在会报错（`scl_export.ps1` 默认拒绝覆盖，`-Force` 才删旧重导）。
> 生成内容是 UTF-8 带 BOM，导入前仍要由 `deploy_scl.py` 转 GBK。

```bash
# 1) 只读导出全部块与 UDT（自动按类型给 .scl / .db / .udt；不打开界面、不保存）
powershell -File $S/scl_export.ps1 -Project <工程副本.ap19> -OutDir ./MyProject_from_tia
# 2) 改源码 → 静态检查 → 差异报告 → 照第 5 步导入（同名块覆盖，别的块不动）
python $S/check_scl.py ./MyProject_from_tia
python $S/diff_blocks.py --project <工程副本.ap19> --src ./MyProject_from_tia --report ./_reports/diff_x
python $S/deploy_scl.py --project <工程副本.ap19> --src ./MyProject_from_tia --merge --inst DB_Dev=FB_DeviceCycle
```

- 真机往返（V19 Update 4，2026-12-16，副本工程）：23 块（16 个 SCL 代码块 + 6 个全局 DB + 1 个实例 DB）
  全部 `GenerateSource` 成功；逐文件导入和 `--merge` 合并导入均编译 `0 errors`；回读比对 23/23 一致。
- **UDT 已实测**（2026-12-16，同工程副本里用 SCL 外部源 `TYPE "UDT_Tank" ... END_TYPE` 建了 1 个 UDT）：
  `scl_export.ps1` 导出 24/24（23 块 + `UDT_Tank.udt` 129 字节，`PlcStruct` 实现 `IGenerateSource`）；
  在没 UDT 的新副本上 `deploy_scl.py --merge` 与逐文件模式（不加 `--merge`，`TYPE` 排第 0 先导）各跑一次：
  均编译 `0 errors`，回读 `[MATCH] UDT_Tank (TYPE) <- UDT_Tank.udt == UDT_Tank.udt`，24/24 一致，
  `READBACK: MATCH` + `SAVED`。
- 保真度高于 XML 转换：块 Title、`NON_RETAIN`、系统 FB 实例 `LibVersion`、块头/行内注释与缩进
  都保留。
- 实测唯一回读差异：全局 DB 里显式写的默认赋值 `字段 := FALSE;` 重新导入后 TIA 重新导出会省掉
  （`DB_Params`、`DB_Sim`），语义等价；`readback_verify.py` 对这种写法做了规范化。
- 实例 DB（如 `DB_Dev`）导出为 `.db`，内容是 `DATA_BLOCK "DB_Dev" ... "FB_DeviceCycle" ...`，
  可直接作外部源再导入（`deploy_scl.py` 逐文件模式已验证）；`--inst` 仍用于从零创建实例 DB。
- **离线备用**：`lad_import.ps1 -Export` 导 SimaticML XML → `scl_from_xml.py` 转 `.scl`，不连 TIA 也能跑；
  但它丢 Title/NON_RETAIN/`VERSION` 等，**有 TIA 时优先用 `scl_export.ps1`**。
  旧转换器实测记录保留：22 块往返 0 errors，16 个 SCL 代码 token 流一致，已知损耗见 `scl_from_xml.py` 文件头。

### SimaticML 导入窗口、回读自证与导出目录预检（搬自 AEW 源码并按 V19 实测调整）

1. **导入窗口**（`lad_import.ps1 -Xml ...`，模型来自 AEW `SimaticMlImportWindow.cs`）：
   - 版本规则：V18 及以下要求 本机 TIA 版本 ≥ 文件 `<Engineering version="…">`；**V19+ 要求文件版本落在
     `V本机-3 .. V本机`**（V19 只收 V16~V19）。`V14 SP1` 按 14.1 排序。
   - 拒绝条件（退出码 5，**在打开工程前/删除旧块前**，不改写 XML 头）：无单一 Engineering 头、
     版本不是 TIA 版本、超出窗口；另外 V14/V14SP1 的 SCL XML 可能只有接口（`interface-only`）、
     生产者版本未知的 SCL XML 标 `unverified`，都不许替换完整程序。
   - 离线自测：`powershell -File lad_import.ps1 -Xml x.xml -Project x.ap19 -CheckXmlOnly`。
   - 2026-12-16 实测 V19 离线：V19 通过；V15 / V22 / 无头 / V14 SP1 均退出码 5。
2. **覆盖后回读自证**（`deploy_scl.py` 默认开启；`--no-verify-readback` 可关）：
   - 导入前把工程所有块与 UDT `GenerateSource` 到 `<report>/readback/before/`，导入+编译后再导出到
     `.../readback/after/`，`readback_verify.py --src <本次源文件> --after after/` 按块名规范化比对。
   - 规范化：去注释、去 `{…}` 属性、去 `VERSION` 行、压空白、忽略 TIA 丢掉的 DB 默认 `:= FALSE;` 赋值。
   - **先回读、后保存**（`scl_import.ps1` 自己跑比对再决定保存）：一致才 `Save()`；
     **有差异或无法回读就 `NOT SAVED`，磁盘上的 `.ap19` 保持原样**（2026-12-16 实测：不一致 exit 6，
     `.ap19` 的 SHA256 与修改时间均不变）；结果写进报告 `summary.txt` 的 `readback:` 行。
     不要“不保存”时加 `-SaveEvenIfMismatch`（`deploy_scl.py --save-even-if-mismatch`）。
     有差异时退出码 6、不升 S1、保留 before/after 证据、不自动修复；回读导出失败（例如块编译错误导致
     不一致）报「未能回读/无法比较」，不谎称一致。
   - XML/LAD 路径：`lad_import.ps1 -EvidenceDir <dir>` 自动存 `candidate.xml`、`before.xml`、`after.xml`
     并做 XML 规范化比对（忽略 `DocumentInfo/Created` 导出时间戳）；不一致或 UNVERIFIABLE 时同样
     `NOT SAVED`（exit 6，磁盘工程不变；`-SaveEvenIfMismatch` 才保存），证据保留。
   - 2026-12-16 实测：SCL 路径 23/23 一致（保存）；含 UDT 24/24 一致（保存）；人为不一致时
     `一致 23 / 差异 1` → `NOT SAVED`、exit 6、工程 SHA256 与 mtime 不变；XML 路径覆盖 FC_Alarm 回读一致、
     退出码 0；改坏字段的 XML 编译报错 → 回读导出报「Inconsistent blocks ... cannot be exported」→
     判 UNVERIFIABLE → `NOT SAVED`、exit 6、工程 SHA256 与 mtime 不变。
3. **导出目录写权限预检**（`scl_export.ps1`）：开 TIA 前先写 `.write-probe-<guid>`，只有
   `UnauthorizedAccessException` 判为「没有权限」并点名目录（退出码 5），磁盘满/IO 错误不算；
   已存在同名导出文件默认拒绝（`-Force` 才覆盖），不静默覆盖。

### 点表 ↔ 硬件组态，别再靠人肉核对

一直写着「地址必须和硬件组态一致，**这个技能无法替你确认**」——那是句免责声明，不是事实。
Openness 读得到模块的起始地址与通道数，`io_audit.py` 就把它对上了：

```bash
python $S/io_audit.py --project <工程.ap19> --spec ./spec.json --report ./_reports/io_x
python $S/io_audit.py --from-json io_export.json --spec ./spec.json   # 离线：只验比对规则
```

判定规则（与 TIA 组态语义一致，不是猜的）：

- **数字量**：模块 `Address.Length` 只说明分配范围，**通道数**才是真能用的点数。
  1214C 的 `DI 14/DQ 10` 分配了 16 位，但只有 14 个输入通道 → `I1.6/I1.7` 判为**不存在**。
- **模拟量**：范围按通道数均分得到元素位宽，`AI 2_1` 的 32 位 / 2 通道 = 每通道 16 位 → `IW64`、`IW66`；
  写 `ID64`（32 位）判**类型不匹配**。
- DI/DO 写成字地址、AI 写成位地址、区域写错（DI 落到 Q 区）都判**类型不匹配**。

三类结果（命中 / 地址不存在 / 类型不匹配）逐条列出，并打印**该 CPU 实际可用范围**。
有任何一条「不存在」或「不匹配」→ 退出码 1，可直接卡流水线。

### AEW 对照补齐的 P0–P2 能力（2026-12-16）

| 能力 | 入口 | 说明与边界 |
|---|---|---|
| 非优化 DB 地址表 | `db_offsets.py` | 支持 Bool 打包、Byte/字对齐、String/WString、Struct/UDT；输出 CSV/MD/JSON。优化 DB 拒绝。`--check-xml` 对真实 V19 导出：XML 只有 `MemoryLayout=Standard`、不含 Offset 属性，因此确认布局类型但不做逐成员数值交叉核对 |
| 离线关系/因果 | `analyze_refs.py` | 块调用图（含 `"DB_Dev".M01(...)` 多重背景成员调用）、DB 引用、状态机检测与 Mermaid；`--json` 含 `blocks/calls` |
| 静态预检补强 | `check_scl.py` | E9 状态机死路、E10 跨 OB 共享写、E11 块号重复、I7 OB 类别；`--xml/--xsd-dir` 调 preflight_xml.ps1 |
| XML 预检 | `preflight_xml.ps1` | 纯 ASCII；良构检查 + 按 XML 根元素匹配 TIA V19 片段 XSD（无 namespace、全局元素重名，故逐 schema 独立验证）；根元素不在片段 schema 时只报 well-formed PASS |
| 块内容差异 | `diff_blocks.py` | 同名块规范化 SCL 内容 diff（去注释/空白/大小写、保留字符串），支持 `--project-src` 或 `--from-json`，报告【2b】与 `--diff-lines` |
| 项目文档 | `render_doc.py` | 生成 project_doc.md / call_graph.mmd / render_summary.json；含块清单、调用图、DB 布局 classDiagram、UDT、LAD XML 基本网络框图 |
| 轻量组件库 | `lib_search.py` / `lib_extract.py` | `assets/blocks/` 4 个组件（FB_Drive/FB_PID/FB_Seq/HMI_Map）+ library.json（SHA256/字节/行数）；依赖闭包提取写 `_lib_manifest.json` |
| IO 审计导出 | `io_audit.py --xlsx` | 纯标准库生成 io-list.xlsx（IOList/AddressConflicts/TagsWithoutHardware/HardwareWithoutTags/Summary）与三份 CSV |
| 注释表 | `comment_table.py` | export 生成 comments.csv/report.json；apply 默认 dry-run，`--apply` 写入前备份 `_comment_backup_<ts>/` |

**full 真编译边界（V19 Update 4 实测）**：scaffold 含控制块时 22 个块编译 `RESULT: PASS (0 errors)`、1 条硬件点不存在警告；OB 必须是优化访问（已改回 TRUE），DB 保持非优化。
回读按多块源文件切片比较（`20_DB.scl` 6 个 DB、`40_FB_Device.scl` 3 个 FB），已从 4/22 提升到 17/22；
剩余 5 条是 TIA 回读表示差异：DB 初值被移到 BEGIN（DB_Params/DB_Sim/DB_Status 3 条）与未建符号表的硬件地址被导出成 `"tag__<数字>"`（FC_IO_ReadRaw/FC_IO_Write 2 条）。标准导入会因这 5 条判 `READBACK: DIFFERS` 而 `NOT SAVED`（exit 6）；已在副本上用 `--save-even-if-mismatch` 保存并核对 DB XML 为 `MemoryLayout=Standard`。这 5 条规范化规则尚未补入，属于已知边界。

### 工程状态 S0 / S1 / S2

状态原来只活在规范文档里靠人记，等于没有。现在落在产物目录的 `状态.md`：

| 级别 | 含义 | 谁写 |
|---|---|---|
| S0 草稿 | 脚手架生成、静态自检跑过 | `scaffold.py` 自动 |
| S1 编译器受理 | TIA 编译 `errors=0` | `deploy_scl.py` 自动 |
| S2 现场验证 | PLCSIM/真机跑过，附 `G3记录.md` | **只能人工改，脚本永不写** |

状态**只升不降**：在已有 S1 的目录上重跑 scaffold，不会被写回 S0。
`deploy_scl.py` 只在输出里真的出现 `RESULT: PASS (0 errors)` 时才升 S1；
`--no-compile` 不算编译器受理，解析不到结果也不算。
升 S1 的记录里会写 `硬件点不存在=N 条`——编译受理不等于那个点在真机上存在，
加了 `--fail-on-hw-warning` 时这类警告直接阻断，不升 S1、退出码 2。

### 转译覆盖度：4 通过 0 失败不等于全测过

`scl2py.py` 遇到系统 FB 这类结构是**整块跳过**的。原来 `run_tests.py` 照样报「4 通过 / 0 失败」，
读起来像全测完了。现在：

```bash
python $S/scl2py.py <工程目录> -o _gen
# 覆盖度：本工程 7 个块，转译 5 个，跳过 2 个
#   - FB_X：系统 FB RD_LOC_T 未建模，无法离线测试
python $S/run_tests.py cases.json --gen _gen --junit junit.xml
# 结果：4 通过 / 0 失败
# 覆盖度：本工程 7 个块，转译 5 个，跳过 2 个
# 注意：2 个块未参与测试（FB_X、FC_Y）
```

`scl2py` 把清单写进产物旁边的 `coverage.json`，`run_tests` 读它；
JUnit 里被跳过的块挂 `<skipped>`，**不伪装成 passed**。没有 `coverage.json` 时报告会直说「无法确认」。

### 转译支持范围

`FUNCTION_BLOCK` / `FUNCTION` → `SCL_<块名>` 类，DB → `DB_<名>` 类 + 全局实例 `g_<名>`，物理地址走 `IO` 过程映像，跨块调用自动绑定。

```python
from scl_generated import SCL_FB_Motor

blk = SCL_FB_Motor()
out = blk.execute(Cmd=True, RunFB=True, Fault=False, Interlock=True, StartDelay=0.0)
assert out['Out'] is True
```

**支持**：IF/ELSIF/ELSE、CASE、FOR、WHILE、REPEAT、RETURN、赋值、FC 调用、多重背景调用、`=>` 输出参数、TON/TOF/TONR/TP、类型转换、位访问。
**明确拒绝并带行号报错**：系统 FB（`RD_SYS_T` 等）、字符串函数、位切片。宁可整块跳过，也不生成"看起来能跑"的假结果。

### LAD 生成

> FlgNet 结构不是猜的：先照真实导出的 XML 复现（该文件导入后编译 `E=0 W=0`），
> 再用 TIA V19 商用模板库（321 个块）导出的 269 个 XML 把指令端口补全。改结构前先跑回归。

**指令覆盖由实测端口库驱动**：`assets/lad_instruction_schema.json` 收录 77 条指令的
Part 名 / 端口名 / 模板参数。端口名拼错在生成阶段就报，不用等 TIA 说"未知参数"。

| 类别 | 支持 |
|---|---|
| 触点 / 线圈 / 逻辑门 | Contact（含常闭）、Coil / SCoil / RCoil、A / O / Not |
| 比较 / 区间 | Eq Ne Lt Le Gt Ge、InRange / OutRange |
| 算术 | Add / Sub / Mul / Div / Mod / Calc |
| **定时器** | **TON / TOF / TP**（实例与 `TON_TIME` 声明自动补，`ET` 自动接悬空端） |
| 转换 / 缩放 | Convert / Scale_X / Normalize / Round / Floor |
| 数据 / 位 | Move / S_Move / MoveBlockI / FILL / BLKMOV、Shr / Swap / Inc |

**仍未支持**：计数器（CTU/CTD/CTUD）、字符串指令、通讯类（GET/PUT/DPRD_DAT）、Jump、STL 专有指令。
原因都是"参数依赖上下文，猜不准"。

扩展方式：

```bash
# 1 从真实 XML 里提取该指令的 Part 名、端口名、TemplateValue
python lad2xml.py export-skeleton <导出的.xml>
# 2 补进 assets/lad_instruction_schema.json，之后就能用 out.box 直接写
```

**三种块的接口段不一样，弄错 TIA 直接拒绝**（实测）：
FC 只有 `Return`、FB 只有 `Static`、OB 两者都没有。

**安全约束**：导入会修改工程。第一次用某份 XML 时，务必：
1. 指向**工程副本**
2. 加 `-NoSave`
3. 看 `RESULT: PASS (0 errors)` 再去动真工程。
   **别看 `STATE`** —— 工程本身带历史警告时 `STATE` 永远是 `Warning`，判据是 `errors=0`。

---

## 硬规则（每条都是实际踩过的坑）

### 1. SCL 大小写不敏感，`Kp` 和 `kp` 是同一个名字

同一块里 `VAR_INPUT Kp : Real` 和 `VAR_TEMP kp : Real` 会编译报错。检查器 E7 按小写比对才能抓到。

### 2. TEMP 变量不能跨周期保存状态

```scl
VAR_TEMP
   bitNo : Int := 0;        // ← 每周期重置
END_VAR
#bitNo := #bitNo + 1;      // ← 永远是 1，不是 2、3、4...
```

判据：**首次出现即自引用，且没有外部初始化**。合法用法是从 DB 读入 → 处理 → 写回，或先 `#w := 0` 再 `#w := #w OR mask` 同周期累积。

另外，`VAR_TEMP` 里声明了定时器/计数器/边沿检测实例（`TON/TOF/TP/TONR/CTU/CTD/CTUD/R_TRIG/F_TRIG/IEC_*`，
含其数组）或项目内 FB 实例，检查器 E6 直接报错：这些实例自带跨调用状态，放 TEMP 每周期都从零开始。
（规则搬自 AEW `PlcSemanticHazardAnalyzer` 的 `stateful-on-temp`，哨兵 `tests/fixtures/temp_stateful`：5 错 0 警。）
合法写法是移到 `VAR`（Static）或多重背景，或用全局 DB 里的实例。

### 3. 映射层出现 IF 就不再是映射层

一旦有分支，"可对着点表逐行核对"这个最大价值就没了。要区分实机/仿真，加一层，不要加分支。

### 4. 整数除法结果由操作数决定，不由目标变量决定

```scl
#Fraction := #Dividend / #Divisor;   // 都是 Int → 先整除再转 Real，3/2 = 1
```

转译器按 SCL 语义算（向零截断），不是 Python 的真除法。写成 `INT_TO_REAL(a) / INT_TO_REAL(b)` 才是真除法。

### 5. 转译不支持就报错，绝不静默降级

生成坏代码比不生成更糟——测试会给出"通过"的假象。`scl2py.py` 生成后立刻 `compile()` 自检。

### 6. 测试失败先怀疑用例本身

实测：`Kp=0, Ti=10` 时输出不增，我以为是 bug，其实是 PI 公式 `Integ += Kp*Ts*Err/Ti` 中 Kp=0 本来就不积分。**测试用例的期望值也是代码，也会错。**

### 7. 静态检查通过 ≠ 能编译

TIA 的编译器才是权威。本工具只拦"一眼就知道错"的问题，不替代编译。
实测：骨架本地检查 0 错，导入 TIA 报 50 个错，全是语法层面本地检查器看不出来的。

### 8. 多重背景只能在 FB 的 Static 段，调用必须写 `#实例名(...)`

```scl
FUNCTION_BLOCK "FB_DeviceCycle"
   VAR                       // FB 的 VAR 段就是 Static
      M01 : "FB_Motor";      // 多重背景
   END_VAR
BEGIN
   #M01(Cmd := ..., Out => ...);   // 正确
END_FUNCTION_BLOCK
```

`FC` 没有 Static，装不了实例；`"DB_Dev".M01(...)` 这种「从全局 DB 里取实例再调用」
的写法 TIA 编译器**不接受**，报 `Invalid function block call` + `Tag 'M01' is not declared`。
正确结构是：实例声明在调用它的 FB 里，再给这个 FB 挂一个名为 `DB_Dev` 的实例 DB，
于是 `"DB_Dev".M01.xxx` 作为**变量访问**依然成立（变量访问合法，调用不合法）。

### 9. FC 返回值赋值用 `#函数名`，DB 位访问用 `%Xn`

```scl
#FC_AnalogToEng := ...;                    // 不是 "FC_AnalogToEng" := ...
"DB_Alarms".AlarmWord.%X0 := TRUE;         // 不是 .0
```

老 V5 手册写 `FC31 := VALUE;`，TIA 里写 `"FC31" :=` 报 `Invalid assignment`；
DB 字段写 `.0` 报 `Invalid tag definition in STRUCT... Identifier expected`。
V5 手册的用法差异统一记在 `references/scl-v5-vs-tia.md`。

### 10. 实例 DB 不能靠 SCL 源生成

`DATA_BLOCK "X" "FB_Y"` 在外部源里会得到一个**空** DB，接口不展开。
只有 Openness 的 `CreateInstanceDB(name, isAutoNumbered, number, instanceOfName)`
会按 FB 接口展开成员，且必须在 FB 生成并预编译之后调用。
`deploy_scl.py --inst` 就是干这个的。

### 11. 打开工程之前先看「它是不是已经被开着」

同一份 `.ap19` 已经被 TIA GUI 开着时再 `Projects.Open`，会与那个正在编辑的会话撞车，
**用户没保存的改动可能丢**。`scl_import.ps1` 因此在 Open 之前用
`TiaPortal.GetProcesses()` 枚举实例，读 `TiaPortalProcess.ProjectPath` 逐个比对；
命中同一个工程就**在打开之前退出（退出码 3）**，工程一点不碰。加 `-ForceOpen`（Python 侧 `--force-open`）放行。

三条边界是有意这么定的：

- **只拦「同一个工程文件」**，不拦「开着别的工程」。Openness 允许另一个实例打开另一个工程，
  拿「有没有工程开着」这种粗判据去拦只会误伤正常流程。
- **探测失败不阻断**。`GetProcesses()` 在 PowerShell 7 下会抛
  `Could not load type 'System.Runtime.Remoting.RemotingException'`（.NET Core 没有 Remoting），
  在 5.1 下正常。所以调用点包了 `catch`：探不到就打印一行、照常继续，
  绝不因为「探测不到」而把自动化卡死。
- **多进程、大小写、路径规范化**都按 `FileInfo.FullName` 比对；`-contains` 默认不区分大小写，
  实测 `c:\users\...` 与 `C:\Users\...` 命中同一条。

### 12. 工程版本与 TIA 版本不匹配时，别一上手就 Open

TIA 只能打开**自己这一版及更旧**的工程。旧工程被打开后**一旦保存就升级，不可逆**；
新工程根本打不开。所以期望的扩展名（`.ap19` 之类）**必须从已解析到的 Portal 版本推导**，
不能写死——写死等于把「这台机器装的是 V19」当成技能的边界，换台机器（V15/V20/V21）就错。
实测换机器只要 `Portal V*` 目录在，同一份脚本自动跟着变。

判据只有两条：

| 情况 | 处理 |
|---|---|
| 工程版本 **>** 本机 TIA | 硬停，退出码 4，**没有逃生开关**——它本来就打不开 |
| 工程版本 **<** 本机 TIA | 停，退出码 4，提示不可逆升级；**在副本上**确认后加 `--i-know-version` 放行 |

版本号从 `Resolve-TiaApi` 返回的目录名取（`Portal V19` → 19），工程号从扩展名取（`.ap19` → 19），
两者都取不到就打印 `version gate skipped` 而不是瞎猜着拦。

---

## 边界：这个技能不做什么

| 不做 | 原因 |
|---|---|
| 生成 FBD / STL / GRAPH | 没有文本源，只能走 Openness XML，收益远低于成本 |
| LAD/FBD 转 SCL | 没有可靠的图形→文本反向翻译。只能导出 XML 人工读，或重写。**SCL 块与全局 DB 的读回**由 `scl_from_xml.py` 支持（实测往返一致）；只对 LAD/FBD 不行 |
| 自动分配 IO 地址 | 地址取决于硬件组态和模块插槽，必须由 TIA 决定 |
| 替代 PLCSIM 整机验证 | 离线测试验证的是逻辑，不是硬件时序和通讯 |
| 处理 F-CPU 安全块 | F 块只能用 FBD/LAD 在安全编辑器里写，带 F 签名和校验和；Openness 不能导入未经安全编译的 F 块。还涉及 Safety 授权、风险评估与法律责任，详见 `references/control-blocks.md` 第 5 节 |
| 自动化通讯组态（Modbus/PROFINET） | GSD/设备名/IP/报文/IO 地址必须在 TIA 图形界面点，且随订货号与固件版本变。技能只把"要填什么"列成清单，代码侧的控制字/状态字/轮询状态机照做，详见 `references/control-blocks.md` 第 4 节 |

明确做了的三件事（用户问过要不要做）：**变频器通讯控制**（PROFIdrive 报文 1 的
控制字/状态字/诊断，`template_drive.scl`）、**连续调节**（自己搭的位置式 PID，
`template_pid.scl`，不套 `PID_Compact`）、**多步顺序机**（`template_seq.scl`）。
**F-CPU 安全块与通讯组态不做**，理由如上。

---

## 参考文档

| 文档 | 内容 |
|---|---|
| `references/project-scaffold.md` | **建工程第一步必看**：CPU/模块选型、地址规划、点表怎么填、设备类型怎么选、描述字段到代码的映射表 |
| `references/architecture.md` | 四层架构详解、REGION 规范、命名规范 |
| `references/standard-block-patterns.md` | **商用模板库怎么组织程序**：设备 UDT、映射块接口、变体族、命名体系。含三条推翻我原结论的实证 |
| `references/control-blocks.md` | **控制类块专项**：PID 算法与整定、顺序机状态转移、PROFIdrive STW1/ZSW1 位定义、通讯组态清单、F-CPU 为什么不做的完整理由 |
| `references/language-plan.md` | **LAD/SCL 选型**：能指定到哪一级、用 LAD 的代价、混合的正确做法 |
| `references/io-mapping.md` | IO 映射三层结构、量程换算、断线检测、注入点设计 |
| `references/hmi-mapping.md` | HMI 接口契约、命令区/设定区/状态区/报警区 |
| `references/testing.md` | 转译原理、用例编写、时序验证、CI 集成 |
| `references/scl-v5-vs-tia.md` | **查西门子手册之前必看**：V5 手册用在 TIA 上哪块能用、哪块照抄会错 |
| `references/simulation-troubleshooting.md` | PLCSIM 仿真排障（S7-1200 只能走 Softbus 等） |
| `references/online-debugging.md` | **在线第一批**：Openness 在线状态/路由/一次性连接、监控表 XML 导出/改值/回读、S7 只读监控（纯 Python）、`SimMode+OutInhibited` 双门禁的内部 DB 写入、强制表只读导出 |
| `references/aew-audit-status.md` | AEW 对照审计的销账状态：哪些已搬、哪些未补、哪些明确不做、哪些**原件不在技能内所以未知**（#19 第一批范围、#10 的 5 条回读规范化都在这） |
| `ITERATION_LOG.md` | 踩过的坑、实测数据、已知限制。**改脚本前先看这份** |

## 模板与示例

| 资产 | 用途 |
|---|---|
| `assets/project_spec_example.json` | **项目描述示例**：3 台设备（电机/阀/气缸）+ 模拟量 + 报警。脚手架入口 |
| `assets/template_udt.scl` | 接口型 UDT + 设备 UDT（用于 `ARRAY[1..N] OF UDT` 批量驱动） |
| `assets/template_hmi_map.scl` | HMI 接口层：DB_HMI 四区 + FC_HMI_Map + 契约表 |
| `assets/template_pid.scl` | 通用位置式 PID（FB_PID），含抗饱和/无扰切换/跟踪 |
| `assets/template_seq.scl` | 通用多步顺序机（FB_Seq），步号+步计时+超时分支 |
| `assets/template_drive.scl` | 通用 PROFIdrive 报文 1 驱动块（FB_Drive） |
| `assets/template_block_header.txt` | 块头注释（含填写说明与完整示例） |
| `assets/lad_recipes.json` | **LAD 回路描述示例**：触点/线圈/比较/并联/串联嵌套/Move |
| `assets/lad_recipes_timer.json` | **LAD 定时器示例**：TON/TP + Add/Div + Eq |
| `assets/lad_instruction_schema.json` | **指令端口库**：77 条指令的端口名与模板参数 |
| `assets/example_cases_FB_PI.json` | 测试用例示例（6 个用例，含时序） |

模板是**片段**不是完整工程：直接对模板跑 `check_scl.py` 会报 E2（引用未定义 DB），这是预期行为。
要完整工程用 `scaffold.py` 生成。

## 改脚本后必须回归

脚本之间互相咬合（脚手架产物要过检查器、检查器字段表要认实例 DB、转译器要认脚手架生成的语法），
改任何一处都要跑回归，否则会静默退化。

**改脚本后至少跑 fast（约 10 秒，不碰 TIA）；改生成语法后必须跑 full（含真编译，分钟级）。**
换机器或 CI 上只跑 fast 时，要明确说"full 未跑"，别当成全过。

### 回归-fast —— 不需要 TIA（约 10 秒）

```bash
S=~/.workbuddy/skills/tia-scl-toolkit
T=${TMPDIR:-/tmp}/tia_regress          # Windows Git Bash 下请换 F:/tmp，/tmp 会被 MSYS 改写

# 回归 1：哨兵文件，6 个故意埋的错必须全部抓到、行号准确    【0.3s】
python $S/scripts/check_scl.py $S/tests/fixtures/bad

# 回归 2：示例工程（技能自带，不依赖任何外部工程），应为 0 错误 0 警告   【0.5s】
python $S/scripts/check_scl.py $S/tests/fixtures/sample_project

# 回归 2b：E8 跨块双线圈哨兵 —— 必须报 1 条 E8（两块各写 %Q0.0，行号 8），
#          并豁免 FB_CoilC（@allow-dual-coil）与 FC_IO_Write（_IO 命名）  【0.3s】
python $S/scripts/check_scl.py $S/tests/fixtures/cross_coil

# 回归 2g：E6 TEMP 有状态实例哨兵 —— 必须报 5 条 E6（TON_TIME/CTU/R_TRIG/FB 实例/Array of TOF），
#          okFlag 与 FB_Helper 自身不得误报                                     【0.3s】
python $S/scripts/check_scl.py $S/tests/fixtures/temp_stateful

# 回归 2c：排除规则哨兵（39 项，正反成对 + 跨工具一致性）              【0.2s】
python $S/tests/pathrules_unit_test.py

# 回归 2f：E8 位区间重叠哨兵 —— 必须报 2 条 E8（%QW64 vs %Q64.0、%QD68 vs %Q69.3），
#          且 FC_IO_Word 的 %QW72 与被它覆盖的 %Q72.1 不得报错（_IO 豁免）  【0.3s】
python $S/scripts/check_scl.py $S/tests/fixtures/overlap_write

# 回归 3：示例工程转译 + 测试，应为 4 通过 0 失败                       【1s】
python $S/scripts/scl2py.py $S/tests/fixtures/sample_project -o $T/sp
python $S/scripts/run_tests.py $S/tests/fixtures/sample_project/tests/cases.json --gen $T/sp

# 回归 3b：边缘语义（审计回归盲区：整数除法 / DWord 位宽 / FC 返回值断言）  【1s】
python $S/scripts/scl2py.py $S/tests/fixtures/edge_cases -o $T/edge
python $S/scripts/run_tests.py $S/tests/fixtures/edge_cases/cases --gen $T/edge

# 回归 4：脚手架自检（生成物必须过自己的检查器）                        【1s】
python $S/scripts/scaffold.py $S/assets/project_spec_example.json -o $T/scaffold_check --force

# 回归 5：LAD 生成器结构自检（不碰 TIA）                                【0.5s】
python $S/scripts/lad2xml.py $S/assets/lad_recipes.json -o $T/lad.xml

# 回归 6：语言规划（对示例工程应有结论、无重复块）                      【0.3s】
python $S/scripts/lang_plan.py $S/tests/fixtures/sample_project

# 回归 7：三个控制块的算法自测（改模板或转译器后必跑）                  【2s】
python $S/tests/pid_closed_loop.py --assert     # 闭环：静差/抗饱和/无扰/死区/微分先行
python $S/tests/seq_unit_test.py               # 顺序机 11/11
python $S/tests/drive_unit_test.py             # 变频器 11/11

# 回归 8：脚手架产物转译 + 用例（覆盖多重背景、=>、实例DB声明）         【1s】
python $S/scripts/scl2py.py $T/scaffold_check -o $T/scaffold_check/_gen
python $S/scripts/run_tests.py $T/scaffold_check/tests/cases.json --gen $T/scaffold_check/_gen

# 回归 2d：覆盖度声明 —— 含 1 个系统 FB 块，必须报「跳过 1 个」且 JUnit 里是 skipped  【0.5s】
python $S/scripts/scl2py.py $S/tests/fixtures/coverage -o $T/cov
python $S/scripts/run_tests.py $S/tests/fixtures/coverage/cases.json --gen $T/cov --junit $T/cov.xml
#   期望：2 通过 且 出现「注意：1 个块未参与测试（FB_SysTime）」；XML 里有 <skipped>

# 回归 2e：I5 变更未记账 —— 必须报 2 条 I5（日期停在 2020 / 有 Revision 无日期）  【0.3s】
python $S/scripts/check_scl.py $S/tests/fixtures/revision

# 回归 9：IO 点表审计（离线规则，不连 TIA）—— 13 条应 5 命中 / 5 不存在 / 3 类型不匹配  【0.2s】
python $S/scripts/io_audit.py --from-json $S/tests/fixtures/io_spec/probe1214c.json \
    --spec $S/tests/fixtures/io_spec/bad_spec.json --report $T/io
#   期望退出码 1，且 QW80 / I5.7 / I1.6 / Q1.7 / IW70 判「不存在」，
#   IW64(DI) / ID64(AI) / I0.0(AI) 判「类型不匹配」

# 回归 11：P0–P2 新增能力（7 项断言，约 3 秒）                         【3s】
python $S/tests/p012_unit_test.py
#   期望：结果：7 通过 / 0 失败（scaffold 非优化默认 + db_offsets / analyze_refs / check_scl E9-E11 / diff+render_doc / 组件库 / comment_table / io_audit xlsx）

# 回归 10：差异报告（离线）—— 2 个源块对 1 个工程块：新增 1 / 覆盖 1 / 仅工程有 0  【0.2s】
python $S/scripts/diff_blocks.py --from-json $S/tests/fixtures/diff/blocks_1214c.json \
    --src $S/tests/fixtures/diff/src_small --report $T/diff
#   期望：块头表「新增 1 / 覆盖 1 / 仅工程有 0」，且写明是离线模式、不做只读自证

# 回归 12：在线层离线单测（改 plc_s7.py / plc_watch_xml.py / online_openness.ps1 / plc_online.py 后必跑）  【8s】
python $S/tests/online_unit_test.py
#   期望：Ran 19 tests … OK（地址解析/类型/范围、监控表 XML 11 类断言、Mock S7 读写、
#         s7-write 门禁 FALSE 零写入、dry-run 不写、错误 plan_hash 拒绝、门禁 DB 与 %Q/%M 拒绝、
#         回读失败回滚、非法 BOOL 字面量拒绝且零写入、无写入时 rolled_back=false、
#         watch-set 对 %Q 在碰工程前就拒、版本探测不静默兜底）
#   注意：这是 Mock S7，**不等于真机验证**；真机读写仍未实测，别把 19/19 说成「现场可用」

# 回归 13：组件库与模板同步（改 assets/template_*.scl 或 assets/blocks/ 后必跑）  【1s】
python $S/tests/lib_sync_unit_test.py
python $S/scripts/lib_search.py check
#   期望：单测「12 通过 / 0 失败」；check 输出「[check] 通过：4 个条目哈希一致，
#         4 个副本与模板逐字节一致」，退出码 0。check 非 0 说明模板与副本漂移，跑 sync 修。
```

### 回归-full —— 需要 TIA Portal + 工程副本（分钟级）

```bash
# 回归 full-9：真编译 + S0→S1
# --project 必须指向副本（路径带「副本」/ _bak），否则 --clear 会被拒绝；
# 脚本会自动在副本同级 _snapshots/ 留快照，并在 ./_reports/<时间戳>/ 写
# compile.txt（编译原文）与 summary.txt（errors / warnings / 耗时 / 快照路径）。
python $S/scripts/deploy_scl.py --project <工程副本.ap19> --src $T/scaffold_check \
    --clear --yes --merge --inst DB_Dev=FB_DeviceCycle   # 必须 RESULT: PASS (0 errors)
#   之后 $T/scaffold_check/状态.md 应升到 S1，且记录里带编译时间/报告/快照路径/硬件点不存在条数
#   summary.txt 的 warnings 必须等于 TIA 汇总条目那个数（示例工程：1，不是 2）；
#   输出里应有 COUNT: top-entries=2 sum=0E/2W used=0E/1W from=summary entry
#   hw_warn 应为 1 处（示例工程写了 1214C 没有的 %QW80）

# 回归 full-9b：同样的部署再加 --fail-on-hw-warning
#   期望：退出码 2、打印「判为阻断」、状态.md 的记录条数不变（不升 S1）

# 回归 full-10：差异报告（真工程，验只读自证）
python $S/scripts/diff_blocks.py --project <工程副本.ap19> --src $T/scaffold_check \
    --report $T/diff_real
#   期望：跑前/跑后哈希一致；「仅工程有」里出现 DB_Dev（实例 DB 不在源码目录）

# 回归 full-11：IO 点表审计（真工程）
python $S/scripts/io_audit.py --project <工程副本.ap19> --spec $S/assets/project_spec_example.json \
    --report $T/io_real
#   示例点表的 QW80 在 1214C 上没有模拟量输出 → 必须判「地址不存在」、退出码 1
```

### 期望输出（任一不符即视为退化，别急着交付）

| # | 期望 |
|---|---|
| 1 | E1/E2/E4/E5/E6/E7 各一条（另有 I4 提示跳过清单） |
| 2 | `0 个错误 / 0 个警告`（提示数会随新检查项变化，不算退化） |
| 2b | `1 个错误`，那条 E8 写明两个块名与行号；I6 里列出 2 个豁免块 |
| 2f | `2 个错误`，两条 E8 都写明两个块名、行号与重叠位（`Q64.0` / `Q69.3`）；I6 只列 1 个豁免块 |
| 2c | `全部通过 39/39` |
| 3 | `4 通过 / 0 失败` |
| 3b | `3 通过 / 0 失败` |
| 4 | `自检（静态检查）：结论：通过` |
| 5 | 7 个网络 |
| 6 | 每块只出现一次 |
| 7 | 三份全 `通过`（11/11、11/11） |
| 8 | `4 通过 / 0 失败` |
| 2d | `2 通过 / 0 失败` 且带「注意：1 个块未参与测试（FB_SysTime）」；JUnit 里 FB_SysTime 是 `<skipped>` |
| 2e | `0 个错误 / 0 个警告 / 2 条提示`，两条都是 I5 |
| fast-9 | 退出码 1；命中 5 / 地址不存在 5 / 类型不匹配 3 |
| fast-10 | 新增 1 / 覆盖 1 / 仅工程有 0，并注明「离线模式」 |
| full-9 | `RESULT: PASS (0 errors)`；`_snapshots/` 与 `_reports/` 各有本次产物；`状态.md` 升到 S1；`summary.txt` 的 `warnings` 等于 TIA 汇总条目的数（示例工程 1，不是 2）；`hw_warn` 写出条数（示例 1） |
| full-9b | 加 `--fail-on-hw-warning`：退出码 2、打印「判为阻断」、`状态.md` 不新增记录（不升 S1） |
| full-10 | 三张表齐全（`DB_Dev` 会出现在「仅工程有」——实例 DB 不在源码里） |
| full-11 | 只读自证「前后一致」；`QW80` 判地址不存在 |

`lad2xml.py` 改了 FlgNet 结构的话，还要在 TIA 副本工程上跑一次真编译（`-NoSave`），
`errors=0` 才算过——结构自检只能保证 XML 良构，保证不了 TIA 认。
