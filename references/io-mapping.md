# IO 映射层设计

## 映射层要解决什么

四条目的，缺一条就不算做好：

| # | 目的 | 不做的后果 |
|---|---|---|
| 1 | **可移植**：换 CPU、换模块、改插槽、加点位，只改映射表 | 一台 1200 换 1500，所有 FC/FB 里的 `%I0.0` 全要重写 |
| 2 | **可读**：`M01RunFB` 一眼就懂，`%I0.0` 没人看得懂 | 现场调试和交接全靠翻点表 |
| 3 | **信号规整集中**：常闭取反、量程换算、断线检测、滤波、限幅只做一次 | 散在各处必然出现"某处忘了取反"，急停逻辑某天就失效 |
| 4 | **唯一写出口**：输出只能从一处写 | 双线圈，后写的覆盖先写的，行为取决于调用顺序 |

**第五条最实用，但常被忽略**：

| 5 | **唯一测试注入点**：让程序在没有现场硬件时也能完整验证 | 硬件没到货、没接线，逻辑一行都测不了 |

## 三层结构（映射层不能有 IF）

```
%I / %IW  →  [FC_IO_ReadRaw]  →  DB_Raw  →  [FC_IO_Map]  →  DB_IO  →  逻辑层
                  ↑
            测试时换成 [FC_SimRaw]
```

### 为什么不是两层

常见做法是「一个 `FC_IO_Read`，里面 `IF 仿真模式 THEN 读 DB_Sim ELSE 读 %I`」。这犯了映射层最忌讳的错：

- 映射层一旦有分支，就**不能对着点表逐行核对了**——这是它最大的价值。
- 分支越多，越容易在某个分支里漏一个点，而且漏了不会报错。

**正确做法是加一层**：`FC_IO_Map` 永远从 `DB_Raw` 搬到 `DB_IO`，无分支；谁填 `DB_Raw` 是可替换的。

### 三个 FC 的职责

```scl
// 1 实机路径：物理点 → DB_Raw（一行一个点，无分支）
FUNCTION "FC_IO_ReadRaw" : Void
BEGIN
   "DB_Raw".M01RunFB  := %I0.0;
   "DB_Raw".M01Fault  := %I0.1;
   "DB_Raw".AiOutdoor   := %IW96;
   // ...
END_FUNCTION

// 2 测试路径：测试值 → DB_Raw（只在首扫描搬一次）
FUNCTION "FC_SimRaw" : Void
BEGIN
   IF NOT "DB_Sim".Initialized THEN
      "DB_Raw".M01RunFB := "DB_Sim".M01RunFB;
      "DB_Raw".AiOutdoor  := "FC_Eng2Raw"(Eng := "DB_Sim".EngOutdoor, ...);
      "DB_Sim".Initialized := TRUE;      // 之后不再覆盖，手改的值才留得住
   END_IF;
END_FUNCTION

// 3 映射层：DB_Raw → DB_IO（永远无分支）
FUNCTION "FC_IO_Map" : Void
BEGIN
   "DB_IO".M01RunFB := "DB_Raw".M01RunFB;
   "DB_IO".AiOutdoor  := "FC_AnalogScale"(Raw := "DB_Raw".AiOutdoor, ...);
   // ...
END_FUNCTION
```

OB1 里切换：

```scl
IF "DB_Params".SimMode THEN
   "FC_SimRaw"();
ELSE
   "FC_IO_ReadRaw"();
END_IF;
"FC_IO_Map"();          // 永远执行，无分支
```

### 首扫描只搬一次是关键

如果 `FC_SimRaw` 每周期都把 `DB_Sim` 的值刷进 `DB_Raw`，你在监控表里手改的值**下一个扫描周期就被冲掉**，等于白写。

所以必须用 `Initialized` 标志，只搬一次。之后 `DB_Raw` 就由人（或测试脚本）自由改。

## 模拟量处理

### 量程换算

S7-1200/1500 的模拟量输入原始值范围：

| 信号 | 原始值范围 | 说明 |
|---|---|---|
| 4-20mA | 0 ~ 27648 | 5530 = 4mA，27648 = 20mA |
| 0-10V | 0 ~ 27648 | 0 = 0V，27648 = 10V |
| 断线 | < 1000 或 > 32767 | 低于 4mA 下限视为断线 |

```scl
FUNCTION "FC_AnalogScale" : Void
   VAR_INPUT
      Raw : Int;
      EngLo : Real;
      EngHi : Real;
   END_VAR
   VAR_OUTPUT
      Eng : Real;
      OK : Bool;
   END_VAR
   VAR_TEMP
      kSpan : Real;
   END_VAR
BEGIN
   #kSpan := 22118.0;                    // 27648 - 5530
   #OK := (#Raw >= 1000) AND (#Raw <= 32767);
   IF #OK THEN
      #Eng := #EngLo + (INT_TO_REAL(#Raw) - 5530.0) * (#EngHi - #EngLo) / #kSpan;
   ELSE
      #Eng := #EngLo;                    // 坏值时给下限，由报警逻辑处理
   END_IF;
END_FUNCTION
```

**这些数字必须抽成 VAR CONSTANT**：`5530.0`、`22118.0`、`27648.0`、`1000`。检查器 W4 会报。

### 断线检测不能只看原始值

工程量换算后的最小值（4mA → `EngLo`）永远高于断线阈值，所以**靠工程量判断不出断线**。必须用原始值判断，或在测试里加一个"全部断线"开关。

## 数字量处理

### 常闭点必须在这里取反

急停、热继电器、液位开关现场接常闭，程序里要取反：

```scl
"DB_IO".EStopNC := %I1.4;        // 原始值
"DB_IO".EStop := NOT %I1.4;      // 逻辑值（TRUE = 急停按下）
```

**取反只做一次，只在映射层做。** 散在各处必然出现"某处忘了取反"。

### 命名区分原始值和逻辑值

| 后缀 | 含义 |
|---|---|
| `xxxNC` | 常闭点原始值（TRUE = 正常） |
| `xxx` | 逻辑值（TRUE = 动作） |
| `xxxFB` | 运行反馈 |
| `xxxCmd` | 命令输出 |

## 输出方向

```scl
FUNCTION "FC_IO_Write" : Void
BEGIN
   %Q0.0 := "DB_IO".DoM01;
   %Q0.1 := "DB_IO".DoM02;
   %QW128 := "DB_IO".AoValve;
   // ...
END_FUNCTION
```

**只有这一处写 `%Q`。** 如果 LAD 里也写同一个点，就是双线圈，后执行的覆盖先执行的。检查器 E4 会报。

### 切换期的处理

从「LAD 直接写 %Q」迁移到「FC_IO_Write 统一写」时，不能两个都开着。要么改完，要么不改。

如果确实需要过渡，用一个**默认 FALSE** 的开关，且必须在注释里写明这是临时状态：

```scl
IF "DB_Params".IoWriteEnable THEN
   // 新路径：统一出口
   %Q0.0 := "DB_IO".DoM01;
ELSE
   // 过渡：LAD 仍在写，这里只回读，供 HMI 显示
   "DB_IO".DoM01 := %Q0.0;
END_IF;
```

## 测试注入点

### 权限必须在工程师侧

注入模式绝不能让触摸屏控制。屏上按一下就忽略全部真实传感器、拿假数据开真泵，是安全事故级缺陷。

| 开关 | 放哪 | 谁改 |
|---|---|---|
| `SimMode` | `DB_Params`（工程师参数块） | 监控表 / 下载时置位 |
| 具体测试值 | `DB_Sim` | 监控表 / 测试脚本 |
| 当前输入源（只读） | `DB_HMI.StsIoSource` | 屏上只显示 |

### 断电自动退出

`DB_Params` 用 `NON_RETAIN`，`SimMode` 断电复位为 FALSE。忘了关也不会留在现场。

### 输出联锁

注入期间必须禁止输出接管，否则「假输入 + 真输出」是最危险的组合：

```scl
IF "DB_Params".SimMode THEN
   "DB_Status".OutInhibited := TRUE;
END_IF;

IF NOT "DB_Status".OutInhibited THEN
   %Q0.0 := "DB_IO".DoM01;
END_IF;
```

## 检查清单

写完映射层，逐条核对：

- [ ] 物理地址 `%I` / `%Q` / `%IW` / `%QW` 只出现在 `FC_IO_*` 里，逻辑块一处都没有
- [ ] `FC_IO_Map` 里没有任何 `IF`
- [ ] 每个点位都能对着硬件点表逐行核对
- [ ] 常闭取反只做了一次
- [ ] 模拟量原始值范围、断线阈值抽成了常量
- [ ] 输出只有一个写出口
- [ ] 注入模式开关在工程师侧，且 `NON_RETAIN`
- [ ] 注入期间输出被联锁禁止
