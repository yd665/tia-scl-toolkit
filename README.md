# tia-scl-toolkit

西门子 S7-1200 / S7-1500 程序编写工具链（TIA Portal V15~V20，博途）。

## 定位

主线是「从零写一个 PLC 程序」：给一份项目描述（CPU 型号、IO 点表、设备清单、报警清单），生成完整可编译的程序骨架（数据块、IO 映射层、设备块、报警汇总、主循环、测试用例），再逐层填工艺逻辑，最后过质量门。

不适用于 S7-200 SMART（见 s7-200smart-awl 仓库），不用于 FBD/STL/GRAPH 生成。

## 能力

- 项目骨架生成（`scaffold.py`）：描述 JSON → DB / IO 层 / 设备块 / 报警 / 主循环 / 测试用例
- SCL 静态检查（`check_scl.py`）：结构配对、字段引用、双线圈、TEMP 误用、大小写重复定义
- SCL 转 Python（`scl2py.py`）+ 表驱动单元测试（`run_tests.py`，JUnit 输出）——无硬件离线测试
- LAD 梯形图生成（`lad2xml.py` + `lad_import.ps1`）：JSON 回路描述 → SimaticML → Openness 导入 TIA
- LAD / SCL 语言选型、IO 映射层与 HMI 接口层设计、四层程序架构规范
- 导出解析 TIA 工程（块、UDT、指令端口库）、西门子 CHM 手册检索

## 目录

- `SKILL.md` —— 技能主文档
- `references/` —— SCL 语法、架构、块模式、IO/HMI 映射、测试、调试等专题
- `scripts/` —— 检查器、转换器、生成器、手册检索
- `assets/` —— SCL 模板、LAD 指令 schema、示例工程
- `ITERATION_LOG.md` —— 迭代踩坑记录（为什么这么设计）

## 实测基线

转换器往返实测：22 块编译 0 错误、16 个 SCL 代码 token 流与原始一致（详见 `ITERATION_LOG.md`）。

## 边界与许可

仅生成程序文本与离线检查；导入 TIA、编译、下载由人在博途中完成，离线检查通过不等于真机可用。供学习与工程参考，上线前须在 TIA Portal / 真机验证。
