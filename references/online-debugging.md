# 在线连接、监控表与 S7 只读/受控写入（第一批）

本文件对应 AEW 29 项销账表 **#19 在线/下载/监控** 的第一批交付（该表的技能内可核对版本见
`references/aew-audit-status.md`；原表本身只存在于当时的豆包会话里，技能内没有副本）。
目标不是照搬 AEW 的 MCP 宿主，而是把在线能力做成脚本包里的独立工具：

| 文件 | 作用 |
|---|---|
| `scripts/online_openness.ps1` | Openness：在线状态、路由枚举、一次性连接探测、监控表导出/导入、强制表离线只读导出（绝不激活强制） |
| `scripts/plc_online.py` | 统一命令行入口：状态/路由/连接、监控表读取/回读/写入配置、S7 只读监控、内部 DB 变量受控写入 |
| `scripts/plc_s7.py` | 纯 Python 标准库 S7 客户端（ISO-on-TCP，TCP 102），不依赖 snap7/Sharp7 DLL |
| `scripts/plc_watch_xml.py` | 纯 Python 监控表 SimaticML 编辑逻辑（可独立单元测试） |
| `tests/online_unit_test.py` | 19 项离线测试：地址解析、监控表 XML、Mock S7 读/写与安全门禁、watch-set 区域护栏、版本解析 |

## 一、先明确安全边界（与你的技能结构一致）

你的 A 技能把 IO 映射单独拆成 `FC_IO_ReadRaw / FC_IO_Map / FC_IO_Write`，`scaffold.py` 生成的 `FC_IO_Write` 带有：

```scl
"DB_Status".OutInhibited := "DB_Params".SimMode;
IF NOT "DB_Status".OutInhibited THEN
    %Q... := "DB_IO"...;
END_IF;
```

所以在 `SimMode = TRUE`、`OutInhibited = TRUE` 时，改 `DB_Sim / DB_Raw / DB_IO` 这类内部变量不会驱动现场执行器。工具没有把 AEW 的通用警告照搬成“禁止调试写值”，而是把这条门禁做成**写前硬检查**：

1. `s7-write` 写前通过 S7 读取两个门禁位（地址由调用者明确给出，必须为 DB 区 BOOL）：
   - `SimMode`（通常 `DB_Params.SimMode`）
   - `OutInhibited`（通常 `DB_Status.OutInhibited`）
   - 两个都为 TRUE 才允许写；任一非 TRUE 立即退出码 4，**一个字节都不写**。
2. 目标只允许 **绝对 DB 地址**（`%DBn.DBB/DBW/DBD/DBX`）；`%Q`、`%I`、`%M` 写入在第 2 步（解析阶段）直接拒绝。
3. 目标若落在两个门禁位所在的 DB 中，直接拒绝，防止绕过门禁。
4. **BOOL 值只接受 `TRUE/FALSE/1/0/ON/OFF/YES/NO`**（不分大小写）；其它写法直接报错退出码 2，
   不做静默强转 —— 早期实现会把任意字符串当成 FALSE，等于把写错的命令悄悄执行了。
5. 默认 **dry-run**，只读门禁位与旧值并给出 `plan_hash`；`--apply` 必须带同一 `plan_hash`。任何目标/值/门禁地址变化都会导致哈希不一致。
6. 写完逐项回读；回读不一致会尝试把旧值写回，报告 `rolled_back=true` 并返回失败。
   回滚本身也会回读验证，字段是 `rolled_back`（是否真的发过回写）/ `rollback_targets`（回写了几项）/
   `rollback_verified`（回写后是否读回旧值）。**一个字节都没写出去时 `rolled_back` 为 false**，
   不会用「已回滚」误导排障。
7. 监控表只写 `ModifyValue/ModifyTrigger` 配置，**不激活强制表**；`force-list/force-export` 只列/导出离线配置，不调用任何激活强制的 API（V19 Openness 也没有公开激活强制的方法）。

### watch-set 没有双门禁，只有区域护栏

`watch-set` 走 Openness 改**工程里的监控表配置**，全程不连 CPU，因此读不到 `SimMode/OutInhibited`，
它**不受上面那套门禁保护**。但 TIA 一旦在线并启用修改，配置里的 `ModifyValue` 就会真的写进 PLC。
所以它只有一道区域护栏：

- 目标在 `%Q`（过程映像输出）→ **默认拒绝**，退出码 2，且在碰工程之前就返回；
  确认后果后加 `--allow-output-area`；
- 目标在 `%I` / `%M` → 放行，但结果的 `warnings` 里会写明「本路径无双门禁」；
- 符号行（无法从地址判断区域）→ 放行并同样给警告；
- 所有输出都带 `write_path.gate = "none"`，让这条路径在记录里是看得见的。

新建监控表时还要写 `<Engineering version>`：缺省从本机已装 Portal 探测（`scripts/_tiaver.py`），
探测不到就报错并要求显式 `--version Vxx`，**不静默退回某个默认版本**（写死会在别的版本机器上被导入窗口拒收）。

> 注意：这套门禁成立的前提是项目里的 `FC_IO_Write` 确实按上述方式用 `OutInhibited` 挡住输出。如果某个旧工程没有这个互锁，`s7-write` 的门禁位地址仍然必须由你先核对；不能把它的“通过”当成对任意工程的万能安全证明。

## 二、命令用法

下面 `$S` 代表技能脚本目录（如 `C:\Users\Administrator\.workbuddy\skills\tia-scl-toolkit\scripts`），`$P` 代表 `.ap19` 工程路径（**先用副本**）。

### 1. Openness 在线状态 / 路由 / 连接

```powershell
python $S\plc_online.py state      --project "$P"
python $S\plc_online.py routes     --project "$P"
python $S\plc_online.py connect    --project "$P" --pc-interface "Realtek PCIe GbE Family Controller" --target-interface "PROFINET interface_1" --target-address "192.168.0.1" --timeout 30
python $S\plc_online.py disconnect --project "$P"
```

- `state` 用 CPU 的 `OnlineProvider.State` 报告 `Offline/Online/...`，不会私自把 PLC 上下线。
- `routes` 枚举 `ConnectionConfiguration.Modes -> PcInterfaces -> TargetInterfaces -> Addresses`，便于确认网卡/目标接口/地址名字。
- `connect` 是**一次性探测**：打开无界面 TIA→应用路由→`GoOnline()`→轮询直到 `Online` 或超时→脚本结束前自动下线。它证明工程、路由和 CPU 可达性；退出后 TIA 进程关闭，连接不会跨命令保持。需要长时间在线并在 TIA 界面里看监控时，仍用 TIA 界面连接；S7 实时读值由下文的只读客户端直接完成。
- `connect` 在设备已在线时不会改路由（`ApplyConfiguration` 在线时会抛异常，AEW 源码同样处理）。

### 2. 监控表读取与 XML 往返配置

```powershell
python $S\plc_online.py watch-list   --project "$P"
python $S\plc_online.py watch-rows   --project "$P" --table "TK_Monitor"
python $S\plc_online.py watch-export --project "$P" --table "TK_Monitor" --out-file ".\TK_Monitor.xml"
```

V19 的 typed API 里 `Entries.Create()` 只能建注释行，不能建带地址的行（AEW 的 `WatchTableEntryXml.cs` 已证实，本机反射复核一致）。因此增改行采用与 AEW 相同的 **SimaticML 导出 → Upsert 行 → `ImportOptions.Override` → 再导出回读**：

```powershell
# 第一步：预演（只读，不写工程），记下 plan_hash
python $S\plc_online.py watch-set --project "$P" --table "TK_Monitor" --address "%DB101.DBW0:INT" --value 123 --trigger OnceOnlyAtStart --save

# 第二步：带同一 plan_hash 应用；--save 才会保存工程
python $S\plc_online.py watch-set --project "$P" --table "TK_Monitor" --address "%DB101.DBW0:INT" --value 123 --trigger OnceOnlyAtStart --save --apply --plan-hash "<上一步的plan_hash>"
```

说明：

- 写进 TIA 监控表 XML 的 `Address` 会去掉本工具的 `:TYPE` 后缀（如 `:INT`），保留纯 TIA 地址 `%DB101.DBW0`；`DisplayFormat` 由 TIA 识别/保留。
- 更新已有行时保留 TIA 原有地址拼写、`DisplayFormat` 与其它字段；只改 `ModifyTrigger/ModifyValue`，按字母顺序排列属性，并删除只读属性 `ModifyIntention`（V19/V21 导入带它会被拒绝，AEW 源码与实测一致）。
- 支持的触发：`Permanent`、`PermanentAtStart`、`OnceOnlyAtStart`、`PermanentAtEnd`、`OnceOnlyAtEnd`、`OnceOnlyAtStop`。
- V19 导出时等于默认值的属性可能被省略：`ModifyTrigger`/`MonitorTrigger` 缺省即 `Permanent`，回读比较已按此规范化。
- 导入后脚本会先检查 `IsConsistent`；如果地址引用了工程里不存在的 DB（实测用 `%DB1.DBW0` 在无 DB1 的工程里导入），TIA 会把表标成不一致。脚本此时**不保存**，返回失败，避免把坏表存进工程。请改成实际 DB 号/符号行，或先用 `db_offsets.py` 查 DB 号。
- `watch-set` 只配置监控表的修改值。它是否在 TIA 在线时真正触发写入，取决于 TIA 界面是否处于在线监视/启用修改状态；本工具不会用强制表替代，也不会在无 TIA 在线时声称已经写了 PLC。

### 3. S7 协议只读监控（不依赖 TIA Portal）

前置条件（AEW 的 S7LiveReader 同样要求）：

- S7-1200/1500 CPU 属性里已允许 **PUT/GET 通信**；
- 被读 DB 为**非优化访问**（你的 `scaffold.py` 默认已生成 `S7_Optimized_Access := 'FALSE'`）；
- 网络可达，S7-1200 默认 rack=0 / slot=1（可在命令行覆盖）。

```powershell
# 直接读绝对地址（只读）
python $S\plc_online.py s7-read --ip 192.168.0.1 --rack 0 --slot 1 --address "%DB101.DBW0:INT" --address "%DB101.DBD2:REAL" --address "%M0.0"

# 按监控表行读取（只取 Address 为绝对地址的行；符号行会明确列为 unresolved）
python $S\plc_online.py watch-monitor --project "$P" --table "TK_Monitor" --ip 192.168.0.1 --rack 0 --slot 1 --count 5 --interval 1
```

- 支持地址：`%DBn.DBX/DBB/DBW/DBD`、`%M`、`%I`、`%Q`，可选 `:BOOL/:BYTE/:SINT/:USINT/:WORD/:INT/:UINT/:DWORD/:DINT/:UDINT/:REAL`。
- `watch-monitor` 同时支持 `DisplayFormat`（如 `Float/Real` 把 DWORD 当 REAL，`Signed` 把 WORD 当 INT）。`--count > 1` 会输出每次采样和数值型统计 `min/max/avg`。
- 符号行（监控表里只有 `Name` 没有绝对 `Address`）目前列为 `unresolved`，不会猜测 DB 号/偏移。需要读符号时，先在监控表里放绝对地址（可用 `db_offsets.py` 生成），或改用 OPC UA（不在本批范围）。
- S7 只读客户端不发送写请求，也不改 CPU 运行模式。

### 4. 内部变量受控写入（s7-write）

示例：假设 `DB_Params.SimMode` 位于 `%DB100.DBX0.0`，`DB_Status.OutInhibited` 位于 `%DB102.DBX0.0`，要写 `DB_Sim` 的一个内部整数 `%DB103.DBW0`：

```powershell
# 第一步：预演（会先读两个门禁位；门禁不满足直接拒绝，不写）
python $S\plc_online.py s7-write --ip 192.168.0.1 --rack 0 --slot 1 `
  --sim-mode-addr "%DB100.DBX0.0" --out-inhibited-addr "%DB102.DBX0.0" `
  --set "%DB103.DBW0:INT=123"

# 第二步：使用预演输出的 plan_hash 才真正写
python $S\plc_online.py s7-write --ip 192.168.0.1 --rack 0 --slot 1 `
  --sim-mode-addr "%DB100.DBX0.0" --out-inhibited-addr "%DB102.DBX0.0" `
  --set "%DB103.DBW0:INT=123" --apply --plan-hash "<plan_hash>"
```

输出字段：`gate.sim_mode/out_inhibited`（实际读到的 BOOL）、`gate.passed`、`written[].value_readback`、`written[].matches`、`rolled_back`、`rollback_targets`、`rollback_verified`。退出码：

| 退出码 | 含义 |
|---|---|
| 0 | 成功（预演通过或写入+回读一致） |
| 1 | 写入/回读失败（必要时已尝试回滚） |
| 2 | 参数/地址/连接/门禁读取错误（未写） |
| 3 | plan_hash 不匹配（未写） |
| 4 | 门禁未满足（SimMode 或 OutInhibited 非 TRUE，未写） |

### 5. 强制表（只读离线配置）

```powershell
python $S\plc_online.py force-list   --project "$P"
python $S\plc_online.py force-export --project "$P" --table "<强制表名>" --out-file ".\force_table.xml"
```

只列出/导出工程里的离线强制表配置，**不激活、不修改、不导入强制表**。

## 三、本批测试证据与边界

### 已实测（Windows 本机，Python 3.13，TIA V19 Update 4）

- `tests/online_unit_test.py`：19/19 通过（2026-12-17 实跑）。覆盖：
  - 地址解析/类型覆盖/范围检查/Bool 位编解码；
  - 监控表 XML 解析、缺省触发规范化、Upsert 更新/追加、ID 十六进制递增、删除 `ModifyIntention`、属性字母排序、符号按段加引号；
  - 本地 Mock S7 服务器：COTP CC、S7 setup、读多个区域/类型、写 DB 字/位、拒绝写 `%Q/%I`；
  - `s7-write`：门禁 FALSE 时退出码 4 且零写入；预演不给 plan_hash；错误哈希/增加目标导致哈希不匹配；正确哈希写入并回读；目标落入门禁 DB 拒绝；`%Q`/`%M` 拒绝；设备丢写时回读不一致并尝试回滚；
  - 2026-12-17 新增：非法 BOOL 字面量（`garbage`/`maybe`/`2`/`T`/`truee`）一律退出码 2 且零写入，白名单 8 种写法照常可用；
  - 2026-12-17 新增：设备直接拒绝第一个写请求时 `rolled_back=false`、`rollback_targets=0`、`rollback_verified=null`（旧实现会误报 `rolled_back=true`）；
  - 2026-12-17 新增：`watch-set` 对 `%Q` 在碰工程之前就拒（退出码 2、`stage=area-guard`）；
  - 2026-12-17 新增：`_tiaver` 版本归一化与「探测不到就报错、不静默兜底」。
- V19 Openness 真机（工程副本 `F:\豆包项目文件夹\西门子AI工具审计\_online_test\AITest_online\AITest.ap19`）：
  - `watch-list`、`watch-create`、`watch-export`、`watch-import` 往返成功；
  - `plc_online watch-set`：空表追加 `%M0.0=TRUE / OnceOnlyAtStart`→导入保存→再导出回读 `matches=true`；
  - `watch-set` 更新已有 `%M0.0` 为 `FALSE / Permanent`→回读 `matches=true`（缺省触发按 `Permanent` 规范化）；
  - 发现问题并修复：不存在的 DB 地址导入会让 TIA 表 `IsConsistent=false` 且导出报 “table is inconsistent”；`watch-import` 增加一致性检查，发现不一致拒绝保存；
  - `state` 实测返回 `Offline`；`routes` 枚举到 1 个模式、`Realtek PCIe GbE Family Controller` / `Siemens PLCSIM Virtual Ethernet Adapter` 两个 PC 接口。
- `force-list` 在副本上实测返回 1 张离线强制表 `Force table`；`force-export` 成功导出 `force_table.xml`（1682 字节），仅提升离线配置，未激活强制。

### 未实测/已知边界

1. **没有现场 S7-1200/PLCSIM 可连接**：`plc_s7.py` 的读/写与 `s7-write` 安全门禁目前只在 Mock S7 服务器上验证，未在真实 PLC 上跑过。首次现场使用请先在允许 PUT/GET 的非优化测试 DB 上读取核对字节序/偏移，再执行写操作。
2. **`connect` 未在真实 CPU 上验证可达**：本机只在离线工程上验证了 `state/routes` 和路由枚举；`connect` 的 `GoOnline + 轮询` 逻辑照 V19 AEW/西门子在线示例实现，但无实际 PLC 未实跑。
3. **监控表 `ModifyValue` 自动触发未在真实 PLC 上验证**：Openness 可以写入配置并回读，但在 TIA 在线时是否自动触发需要 TIA 界面启用监视/修改；本工具不承诺替代 TIA 在线监视，也绝不激活强制表。
4. **下载/上传、OPC UA、TraceTagCauseLive 未包含在本批**：`OnlineDownloadTools` 的完整下载/上传、OPC UA、Trace 属于 #19 后续范围；本批只完成用户指定的“在线连接 + 监控表 + S7 只读 + 内部变量受控写入”。
5. **经典 PLCSIM V19 对 S7-1200**：没有公开的 Openness/运行时 API 供本脚本自动启停；本批未实现 PLCSIM 自动下载/仿真，S7-1200 仍走真实 PLC 或手工 PLCSIM。
6. **符号解析**：`watch-monitor` 对符号行不做猜测解析；需绝对地址或后续扩展符号表解析。
7. 本批不修改 `scaffold.py` 的 `DB_Params/DB_Status` 定义；调用 `s7-write` 时门禁地址必须由你按工程实际 DB 号/偏移填入（可用 `db_offsets.py` 生成地址表核对）。
8. **`watch-set` 的区域护栏只挡 `%Q`**：`%I` / `%M` / 符号行仍可配置 `ModifyValue`，只有警告没有门禁——因为这条路径不连 CPU，读不到门禁位。要更严就在工程侧用 `OutInhibited` 互锁兜住输出（见第一节的 `FC_IO_Write` 写法）。