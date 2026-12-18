# 程序架构规范

## 为什么要有分层

不分层的典型症状：改一个点位要翻十个块，换一台泵要复制两百行，出故障先花半小时找地址。
分层的价值只有一句话：**让变化被隔离在一个地方**。

## 四层架构

```
┌─────────────────────────────────────────────────────────┐
│  HMI 层    DB_HMI（触摸屏唯一访问的块）                    │
├─────────────────────────────────────────────────────────┤
│  工艺层    联锁、时序、模式切换、状态机                     │
│            FC_Process（LAD 或 SCL）                   │
├─────────────────────────────────────────────────────────┤
│  设备层    FB_Motor / FB_Valve / FB_Cylinder（命令进、状态出） │
├─────────────────────────────────────────────────────────┤
│  运算层    FB_PI / FB_Curve / 统计                 │
├─────────────────────────────────────────────────────────┤
│  IO 层     FC_IO_Read / FC_IO_Write（物理点唯一出口）      │
└─────────────────────────────────────────────────────────┘
                          ↕
                    %I / %IW / %Q / %QW
```

### 各层职责与边界

| 层 | 只做 | 绝不做 | 调用方向 |
|---|---|---|---|
| IO 层 | 物理点 ↔ 内部变量、量程换算、断线检测 | 任何工艺判断 | 被上层读，不调上层 |
| 设备层 | 单台设备的启停、故障、运行统计 | 跨设备联锁 | 只读 `DB_IO` 和参数 |
| 工艺层 | 设备之间的协调、时序、模式 | 具体设备动作细节 | 调设备层 |
| 运算层 | 纯计算，无副作用 | 写输出 | 被任何层调用 |
| HMI 层 | 屏 ↔ PLC 的地址映射、限幅、脉冲化 | 任何控制逻辑 | 双向但只碰 DB_HMI |

**判断某个逻辑该放哪层**：问"如果换一台泵，这段要不要改？"——要改就是设备层，"如果换一套工艺流程，这段要不要改？"——要改就是工艺层。

## 接口型 UDT

### 命令与状态分离

```scl
TYPE "UDT_IActCmd"
VERSION : 0.1
   STRUCT
      Enable : Bool;      // 总使能，FALSE 时忽略一切命令
      Start : Bool;       // 启动命令
      Stop : Bool;        // 停止命令
      Reset : Bool;       // 故障复位
      Auto : Bool;        // TRUE=自动，FALSE=手动
      ManualOut : Real;   // 手动输出值
   END_STRUCT;
END_TYPE

TYPE "UDT_IActStatus"
VERSION : 0.1
   STRUCT
      Ready : Bool;       // 就绪（无故障、无联锁）
      Running : Bool;     // 运行中
      Fault : Bool;       // 故障锁存
      FaultCode : Word;   // 故障码
      Out : Real;         // 实际输出
      RunHours : Real;    // 累计运行小时
   END_STRUCT;
END_TYPE
```

### 设备专属参数单独放

接口 UDT 只放**所有设备共有**的字段；某类设备特有的放自己的 UDT：

```scl
TYPE "UDT_PumpCfg"
VERSION : 0.1
   STRUCT
      RatedHz : Real;         // 额定频率
      MinHz : Real;           // 最低频率
      RunFbDelay : Time;      // 运行反馈确认延时
      SwitchHours : Real;     // 主备轮换周期
   END_STRUCT;
END_TYPE
```

### 数组化驱动

```scl
DATA_BLOCK "DB_Pumps"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      Cmd : Array[1..2] of "UDT_IActCmd";
      Sts : Array[1..2] of "UDT_IActStatus";
      Cfg : Array[1..2] of "UDT_PumpCfg";
   END_STRUCT;
BEGIN
END_DATA_BLOCK

// 调用侧
FOR #i := 1 TO 2 DO
   #inst[#i](Cmd := "DB_Pumps".Cmd[#i],
             Cfg := "DB_Pumps".Cfg[#i],
             Sts => "DB_Pumps".Sts[#i]);
END_FOR;
```

加第三台泵：把 `Array[1..2]` 改成 `Array[1..3]`，逻辑代码一行不动。

**边界**：差异超过 30%、动作序列画不出同一张流程图时，硬套模板反而更糟。两台完全不同的设备不要强行合并。

## REGION 即「方法」

PLC 没有方法，但 REGION 能起到同样的组织作用。

### 设备 FB 的标准分区

```scl
FUNCTION_BLOCK "FB_Motor"
BEGIN
   REGION Constructor
      // firstScan 时初始化内部状态，等价于构造函数
      IF #firstScan THEN
         #state := #STATE_IDLE;
         #firstScan := FALSE;
      END_IF;
   END_REGION

   REGION SafetyCheck
      // 所有导致停机的条件集中在这里，只算一次
      #permitOk := #Cmd.Enable AND NOT #faultLatched AND #Cfg.RatedHz > 0.0;
   END_REGION

   REGION ExecuteCommands
      // 命令 → 内部输出。这里是唯一决定"要不要动"的地方
   END_REGION

   REGION UpdateInternalState
      // 定时器、计数器、运行小时。只依赖本周期输入，不依赖上周期输出
   END_REGION

   REGION PublishStatus
      // 内部状态 → 公开接口。状态是派生的，不反向读取
   END_REGION
END_FUNCTION_BLOCK
```

### 三个原则

1. **安全条件集中在 SafetyCheck**，不要散落在各个分支里——散落必然出现"某处忘了判断"。
2. **PublishStatus 只写不读**：`Status.Running := #isRunning`，绝不用 `Status.Running` 当内部状态。
3. **UpdateInternalState 不依赖输出**：定时器、计数器的输入应该是命令和反馈，不是自己的输出（否则形成代数环）。

## 命名规范

| 对象 | 规范 | 示例 |
|---|---|---|
| 块 | PascalCase，前缀标类型 | `FB_Motor` / `FC_IO_Read` / `DB_IO` |
| UDT | `UDT_` + PascalCase | `UDT_IActCmd` / `UDT_PumpCfg` |
| 变量 | PascalCase 或 camelCase（全项目统一） | `RunFeedback` / `runFeedback` |
| 常量 | SCREAMING_SNAKE | `MAX_PUMPS` / `RAW_MIN` |
| 接口型 UDT | `UDT_I` 前缀，`I` = Interface | `UDT_IActCmd` |

**不要用匈牙利前缀**（`bFlag`、`nCount`、`rTemp`）——类型信息在声明里已经有了，重复一遍只会增加改类型的成本。

## 块头注释

每个块必须有，缺了检查器报 W6：

```scl
//===============================================================================
// Title:            FB_Motor —— 电机启停控制
// Comment/Function: 启停、故障切换、运行小时统计、主备轮换
// Library/Family:   ProcessLib
// Author:           xxx
// Tested with:      S7-1200 FW4.5 / TIA V19
//-------------------------------------------------------------------------------
// Version  | Date       | Author | Changes applied
//----------|------------|--------|----------------------------------------------
// v1.0.0   | 2026-12-11 | xxx    | 初始版本
// v1.1.0   | 2026-12-15 | xxx    | 修正积分抗饱和（P1-4）
//===============================================================================
```

## 数据块保持性

| 类型 | 用途 | 断电行为 |
|---|---|---|
| `RETAIN` | 工艺参数（PID 参数、设定值、曲线断点） | 保持 |
| `NON_RETAIN` | 运行状态、中间变量、测试开关 | 复位为初值 |

**常见错误**：把参数 DB 设成 `NON_RETAIN`，现场调好的 PID 参数一停电就全丢。参数块必须 `RETAIN`。

反过来，**测试开关必须 `NON_RETAIN`**——忘了关，下次上电自动退出测试模式，这是安全设计。
