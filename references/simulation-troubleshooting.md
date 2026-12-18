# PLCSIM 仿真排障

## 先分清三套 PLCSIM

同一台机器上可以同时装三套，它们互不兼容，混用是仿真故障的头号原因。

| 产品 | 支持 CPU | 通信方式 | 能否代码驱动 |
|---|---|---|---|
| **S7-PLCSIM**（经典版，V13~V19） | S7-1200 / 1500 | **Softbus（进程间共享内存）** | 无公开 API |
| **S7-PLCSIM Advanced**（V3~V7） | **只支持 S7-1500 / ET200SP** | 虚拟网卡 TCP/IP | 有 Runtime API |
| **S7-PLCSIM V5.4**（老版） | 只支持 S7-300 / 400 | MPI / Softbus | 无 |

**关键结论**：**S7-1200 只能走经典版 PLCSIM 的 Softbus**。它不经过 Windows 网络协议栈，所以给虚拟网卡配 IP、ping、看 ARP 全是无用功。

## 报错码对照

| 现象 | 原因 | 处理 |
|---|---|---|
| `0265:000009` | 仿真启动失败，PLCSIM 未能创建实例 | 见下方排查顺序 |
| "所选择的接口无网络连接" | PG/PC 接口选错，或 PLCSIM 里没有已上电的实例 | 接口选 `PLCSIM`，不是虚拟网卡 |
| 能搜到设备但连不上 | 选了虚拟网卡接口（Advanced 的路径），1214C 不支持 | 改回 `PLCSIM` 接口 |
| 下载对话框里设备列表全空 | PLCSIM 里没有实例在运行 | 用「开始仿真」而非「下载到设备」 |

## 正确操作顺序

### 第 0 步：检查一个开关

项目树顶端右键项目名 → **属性** → **保护** → 勾选 **"支持在块编译过程中进行仿真"** → 确定 → **重新编译全部**。

这一步经常被跳过，但它不勾，仿真一定起不来。

### 第 1 步：启动仿真

项目树选中 `PLC_1` → 菜单 **在线 → 仿真 → 启动**（`Ctrl+Shift+X`）。

PLCSIM 会自动弹出并创建实例，CPU 处于 STOP。

### 第 2 步：下载设置

弹出的「扩展的下载到设备」里：

| 项 | 选什么 |
|---|---|
| PG/PC 接口类型 | `PN/IE` |
| PG/PC 接口 | **`PLCSIM`**（不要选 `Siemens PLCSIM Virtual Ethernet Adapter`，也不要选 Intel/Realtek） |
| 接口/子网的连接 | `PLC_1.PROFINET 接口_1`（X1） |

### 第 3 步：搜索并下载

点「开始搜索」→ 列表出现设备 → 选中 → 「下载」→ 勾「全部下载」→「装载」→「启动模块」→「完成」。

### 第 4 步：确认

PLCSIM 窗口里 CPU 变 **RUN**（绿色）。

## 一个必须知道的坑

> **第一次下载时，程序会装载到最先上电的那个未组态实例；之后的下载才会按 IP 匹配。**

意思是：同一台 PLC 如果按两次「启动仿真」，会生成两个实例，第二次下载可能装到另一个实例上，看起来就像"下载了但没反应"。

**处理**：先关掉 PLCSIM 里多余的实例，再重新开始。

## 判断"真在跑"还是"只是窗口开着"

这是最容易误判的地方。窗口开着 ≠ 仿真在跑。

| 检查项 | 真在跑 | 假象 |
|---|---|---|
| 进程 | `Siemens.Simatic.PlcSim.VplcHost.exe` 存在 | 只有 `S7PLCSIMV19.exe` 外壳 |
| **CPU 占用** | **持续 60% 以上**（虚拟 CPU 在执行扫描周期） | 接近 0（STOP 或未装载） |
| 内存 | 几百 MB（有程序装载） | 几十 MB（空实例） |
| 控制通道 | VplcHost `0.0.0.0:9090` ↔ plcsim `127.0.0.1:9091` Established | 无连接 |

用 PowerShell 采样：

```powershell
$a = (Get-Process -Name Siemens.Simatic.PlcSim.VplcHost).CPU
Start-Sleep -Seconds 5
$b = (Get-Process -Name Siemens.Simatic.PlcSim.VplcHost).CPU
"5 秒内消耗 $([math]::Round($b-$a,2)) 秒"
```

接近 5 秒 = 满负荷运行；接近 0 = STOP 或空跑。

## 事件日志里的关键记录

```powershell
# 应用错误
Get-WinEvent -FilterHashtable @{LogName='Application'; Level=1,2,3; StartTime=(Get-Date).AddHours(-2)} |
  Where-Object {$_.ProviderName -match 'Application Error|\.NET Runtime'} |
  Select-Object TimeCreated, Id, @{n='Msg';e={($_.Message -split "`n")[0..2] -join ' | '}}
```

| 异常代码 | 含义 |
|---|---|
| `0x80000003` | 断点异常（通常是安全软件拦截） |
| `0xe0434352` | .NET 未处理异常，看 `.NET Runtime` 的 1026 事件拿堆栈 |
| `0x80131621` | `FileLoadException`，DLL 加载失败（PATH 缺目录、位数不匹配） |
| `0x80070005` | 拒绝访问（沙箱 / EDR 拦截） |

## 常见根因

### 1. 主程序文件缺失

安装器返回成功，但 `S7PLCSIMV19.exe` 没落盘。检查文件大小（V19 约 156 MB）。

### 2. PATH 缺 PLCSIMADV 目录

`LoadRuntimeApiDll()` 抛 `FileLoadException` 时，检查 `C:\Program Files (x86)\Common Files\Siemens\PLCSIMADV` 是否在系统 PATH 里。

### 3. 安全软件拦截

360、深信服 aES、Windows Defender 的应用控制策略会拒绝 Chromium 沙箱。表现是 GPU 进程 `exit_code=5`（Access Denied）。

处理：给快捷方式加 `--no-sandbox` 参数，或把安装目录加进白名单。

### 4. 多版本共存干扰

卸载列表里同时有 V5.4、Advanced V6.0、V19 三套时，PG/PC 接口下拉框会出现多个选项，极易选错。

**建议**：只保留实际需要的那一套。

### 5. 配置被改偏

`%APPDATA%\Siemens\Automation\PLCSIM V19\Settings\SettingsData.JSON` 里的 `UseAdvanced` 被设成 `true` 时，会去连 Advanced 的虚拟网卡，而那块网卡往往拿不到有效 IP。

正常应该是 `false`（S7-1200 走 Softbus）。

## 排查顺序（从便宜到贵）

1. 项目属性里"支持仿真"勾了吗
2. PG/PC 接口选的是 `PLCSIM` 吗
3. PLCSIM 里有实例吗（VplcHost 进程 + CPU 占用）
4. 事件日志有崩溃记录吗
5. 主程序文件完整吗（大小、版本）
6. PATH 里有 PLCSIMADV 吗
7. 安全软件日志有拦截吗
8. 多版本冲突吗

**不要**做的事：给虚拟网卡配 IP、ping PLC 地址、改网络适配器设置——S7-1200 不走网卡，这些全是无用功，而且可能破坏原本能用的状态。
