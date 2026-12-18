# AEW 对照审计销账状态（技能内可核对的版本）

## 这份表是什么、不是什么

ITERATION_LOG 第 34 条与 `references/online-debugging.md` 引用了一张「AEW 29 项销账表」（条目编号 #1–#29），
但**那张原表只存在于当时的豆包会话里，技能目录内没有任何副本**；`C:\Users\Administrator\Doubao\chats\`
下只留了工作产物（探针脚本、导出 XML、报告），没有会话文本。2026-12-17 已在这些目录里实查，未找到原表。

所以本表**只收录 ITERATION_LOG 正文里能逐条对上的内容**，不替原表补写没见过的条目。
凡是日志只给了编号、没给条名的，一律写「未知（原件不在技能内）」——不猜、不按编号顺序编。

被对照的开源项目：Czarnak/automation-engineering-workbench（AEW）v4.6.4，commit 6028df5。
AEW 源码副本在云主机 `/home/user/Doubao/chats/38460626675213058/aew-src`（日志第 31 条记载，本机无副本）。

## 一、按条目编号

| 编号 | 条目 | 状态 | 依据（ITERATION_LOG） |
|---|---|---|---|
| #19 | 在线 / 下载 / 监控 | **部分对齐（第一批）** | 第 34 条 |
| #10 | 回读比对规范化 | **未补（5 条表示差异）** | 第 33 条第 10 项 |
| #1–#15、#21、#23–#27 | 条名未在日志中出现 | **未知（原件不在技能内）**；日志只写「非排除项仍未补」 | 第 34 条第 9 项 |
| 其余编号（#16–#18、#20、#22、#28、#29） | — | **未知**：日志从未提及，无法判断是排除项还是未做项 | — |

## 二、#19 已交付与未交付（第一批，日志第 34 条）

已交付：`online_openness.ps1`（state / routes / connect / disconnect / watch-list / watch-create /
watch-export / watch-import / force-list / force-export）、`plc_s7.py`（纯标准库 S7 读写）、
`plc_watch_xml.py`（监控表 XML）、`plc_online.py`（统一入口，含 watch-set / watch-monitor /
s7-read / s7-write）、`references/online-debugging.md`、`tests/online_unit_test.py`。

未交付（明确写在本批范围外）：下载 / 上传（`OnlineDownloadTools` 完整链路）、OPC UA、
TraceTagCauseLive、PLCSIM 自动下载与仿真、符号行解析（`watch-monitor` 对符号行只报 unresolved）。

未在真机验证：`plc_s7` 读写与 `s7-write` 门禁只在 Mock S7 上跑过；`connect` 没连过真实 CPU；
监控表 `ModifyValue` 在 TIA 在线时是否自动触发未验证。

## 三、#10 未补的 5 条回读规范化

DB 初值被 TIA 重新导出时挪到 `BEGIN`：`DB_Params`、`DB_Sim`、`DB_Status`（3 条）。
未建符号表的硬件地址被导出成 `"tag__<数字>"`：`FC_IO_ReadRaw`、`FC_IO_Write`（2 条）。
后果：标准脚手架走 `deploy_scl.py` 默认参数会判 `READBACK: DIFFERS` → exit 6 → 不保存。

## 四、AEW 语义 lint（SCL001–SCL013）落地情况

| AEW 规则 | 技能内状态 | 依据 |
|---|---|---|
| stateful-on-temp | **已搬**：`check_scl.py` E6 第二类 | 第 32 条第 3 项 |
| multi-assign-coil | 未做 | 第 32 条 |
| cross-ob-shared-write | **已实现为 E10**（第 33 条）；但第 32 条仍写「不做」——日志自相矛盾，以代码为准 | 第 32 / 33 条 |
| state-machine-deadend | **已实现为 E9**（第 33 条）；第 32 条同样写「不做」 | 第 32 / 33 条 |
| SCL001–SCL013 其余注释类 lint | 未做 | 第 31、32 条 |

## 五、其它明确未搬 / 明确不做

| 项 | 状态 | 依据 |
|---|---|---|
| 注释表 Excel 交换 | 未做（`comment_table.py` 做的是 CSV，不是 Excel） | 第 32 / 33 条 |
| 配置 XML 增量编辑（`PlcDocumentEditing.Patch`） | 未做 | 第 31、32 条 |
| 通讯组态自动化（GSD / 设备名 / IP / 报文 / IO 地址） | **不做**（只能在 TIA 界面配） | SKILL.md「已知限制」 |
| F-CPU 安全块 | **不做**（F 签名、安全编译、法律责任） | SKILL.md「方向表」 |
| FBD / STL / GRAPH 生成 | **不做**（超出技能范围） | SKILL.md frontmatter |
| S7-200 SMART | **不做**（走 `s7-200smart-awl` 技能） | SKILL.md frontmatter |
| LAD 计数器与字符串指令 | 未做（77 条指令只做了常用子集） | SKILL.md「已知限制」 |
| AEW `LadTextRenderer.StructuredText.cs` 边界用例 | 未做（可作 `scl_from_xml.py` 的后续测试清单） | 第 31 条 |

## 六、要把这张表补全需要什么

原表在豆包会话里。补全方式：把那张 29 项表（或它的截图 / 导出）贴进来，按本表格式逐条对齐，
再把「未知」行换成真实条名与状态。在此之前，本表里的「未知」就是未知，不做推断。
