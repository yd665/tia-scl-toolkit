# HMI 接口设计

## 核心原则：屏只访问一个块

触摸屏**只连 `DB_HMI`**，不直接访问 `DB_Status`、`DB_IO`、`DB_Params`。

理由：

| 屏直连各处 | 屏只连 DB_HMI |
|---|---|
| 换屏要重建全部变量表 | 换屏只改 DB_HMI 的地址映射 |
| 屏能改到不该改的内部变量 | 权限边界在 PLC 侧 |
| 工程量换算在屏上做，换屏要重做 | 换算在 PLC 侧，屏只显示数字 |
| 屏上按钮是置位型，换屏行为就变 | PLC 侧统一转脉冲 |

## 四个区

```scl
DATA_BLOCK "DB_HMI"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   NON_RETAIN
   STRUCT
      // ===== 1 命令区（屏 → PLC，PLC 侧转脉冲）=====
      CmdMode : Int;                  // 0=停 1=自动 2=手动
      CmdStart : Bool;
      CmdStop : Bool;
      CmdReset : Bool;
      CmdPump1Man : Bool;
      CmdPump2Man : Bool;
      CmdValveMan : Real;             // 手动开度 0~100%

      // ===== 2 设定值区（屏 → PLC，PLC 侧限幅）=====
      SetTempSP : Real;               // 目标温度 35~65℃
      SetDP : Real;                   // 压差目标 0.02~0.25MPa
      SetSwitchHours : Real;          // 主备轮换 1~720h

      // ===== 3 状态区（PLC → 屏，只读）=====
      StsMode : Int;
      StsTempSP : Real;
      StsTemp : Real;                // 实测温度
      StsPress : Real;                // 实测压力
      StsDP : Real;                   // 压差
      StsValveOut : Real;             // 阀开度 %
      StsM01Run : Bool;
      StsM02Run : Bool;
      StsLead     : Int;              // 当前主用设备序号 1/2（主备切换用）
      StsIoSource : Int;              // 0=实机 1=测试注入

      // ===== 4 报警区 =====
      AlmAny : Bool;                  // 任一报警
      AlmEStop : Bool;
      AlmSensorFault : Bool;
      AlmT2High : Bool;
      AlmNoPump : Bool;
      AlmWord1 : Word;                // 报警汇总字 1（第三方屏按位读）
      AlmWord2 : Word;
   END_STRUCT;
BEGIN
END_DATA_BLOCK
```

### 为什么分四区

- **命令区**：屏写、PLC 读。需要脉冲化和互锁。
- **设定值区**：屏写、PLC 读。需要限幅和回差。
- **状态区**：PLC 写、屏读。只读，屏上不做运算。
- **报警区**：PLC 写、屏读。同时提供 Bool（新屏）和 Word（老屏/第三方屏）。

## 命令必须转脉冲

屏按钮如果是"置位型"（按一下变 1、再按变 0），手自动状态就会跟着屏的写法走，换个屏行为就变。

```scl
FUNCTION "FC_HMI_Map" : Void
   VAR_TEMP
      modePrev : Int;
   END_VAR
BEGIN
   // 模式切换：只在变化时动作，不跟随屏的写法
   IF "DB_HMI".CmdMode <> #modePrev THEN
      #modePrev := "DB_HMI".CmdMode;
      "DB_Params".Mode := "DB_HMI".CmdMode;
   END_IF;

   // 启动命令：转成单周期脉冲
   "DB_Params".StartPulse := "DB_HMI".CmdStart AND NOT "DB_Status".StartPrev;
   "DB_Status".StartPrev := "DB_HMI".CmdStart;
END_FUNCTION
```

或者更简单：约定屏侧用"按下/释放"型（WinCC 的"按下时置位、释放时复位"），PLC 侧直接取上升沿。

**两种都可以，但必须在 HMI 契约表里写清楚是哪一种**，否则换屏必踩。

## 设定值必须在 PLC 侧限幅

屏上能输入任何值，包括负数、超量程、空值。

```scl
// 限幅 + 回差，参数永远在合理范围内
"DB_Params".TempSP := LIMIT(MN := 35.0, IN := "DB_HMI".SetTempSP, MX := 65.0);

// 启停压力必须留回差，否则泵会频繁启停
"DB_Params".PStart := LIMIT(MN := 0.20, IN := "DB_HMI".SetPStart, MX := 0.44);
"DB_Params".PStop  := LIMIT(MN := "DB_Params".PStart + 0.01,
                            IN := "DB_HMI".SetPStop, MX := 0.45);
```

**回差是硬要求**：`PStop` 至少比 `PStart` 高 0.01MPa，否则泵在设定点附近高频启停，几天就坏。

## 报警区的两种形态

```scl
// 汇总成字，给老屏/第三方屏按位读
#w := WORD#16#0000;
IF "DB_Alarms".EStop       THEN #w := #w OR WORD#16#0001; END_IF;
IF "DB_Alarms".SensorFault THEN #w := #w OR WORD#16#0002; END_IF;
IF "DB_Alarms".T2High      THEN #w := #w OR WORD#16#0004; END_IF;
IF "DB_Alarms".NoPump      THEN #w := #w OR WORD#16#0008; END_IF;
"DB_HMI".AlmWord1 := #w;

// 同时保留 Bool，新屏直接绑定位
"DB_HMI".AlmEStop := "DB_Alarms".EStop;
```

**注意**：`#w` 是 `VAR_TEMP`，先 `:= WORD#16#0000` 再累积，同周期内合法。检查器 E6 只在"首次出现即自引用"时报错，所以这种写法不会被误报。

## HMI 契约表

新建项目时**先写这张表**，再动手：

| 变量 | 地址 | 类型 | 方向 | 权限 | 范围 | 缩放 | 默认值 | 说明 |
|---|---|---|---|---|---|---|---|---|
| CmdMode | DB_HMI.CmdMode | Int | 屏→PLC | 操作员 | 0/1/2 | — | 0 | 0=停 1=自动 2=手动 |
| SetTempSP | DB_HMI.SetTempSP | Real | 屏→PLC | 工程师 | 35~65 | — | 50.0 | 目标温度 |
| StsTemp | DB_HMI.StsTemp | Real | PLC→屏 | 只读 | — | ×1 | — | ℃ |
| AlmWord1 | DB_HMI.AlmWord1 | Word | PLC→屏 | 只读 | — | — | — | 报警位见下表 |

这张表的价值：换屏、换项目、交接时，**所有差异都在这张表里**，不用翻程序。

## 常见错误

| 错误 | 后果 | 正确做法 |
|---|---|---|
| 屏直接绑 `DB_Status.DoM01` | 屏能改到输出，绕过所有联锁 | 屏只绑 `DB_HMI` 的只读状态 |
| 设定值不限幅 | 屏上输错一个数，泵跑飞 | PLC 侧 `LIMIT` |
| 启停压力没回差 | 泵高频启停 | `PStop >= PStart + 0.01` |
| 命令不转脉冲 | 换屏后行为变化 | PLC 侧统一处理 |
| 工程量换算在屏上做 | 换屏要重做一遍 | PLC 侧换算，屏只显示 |
| 报警只有 Bool | 第三方屏接不了 | 同时提供 Word 汇总 |
