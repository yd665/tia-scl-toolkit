# 语言选型：LAD 还是 SCL，能指定到哪一级

## 一句话结论

**TIA 允许每个块独立选语言，不允许一个块内混。**
想在"程序某部分"换语言，做法是把那部分抽成独立 FC/FB，主块里调用——不是切块内部的编辑器。

| 层级 | 能指定吗 | 说明 |
|---|---|---|
| 工程级 | ✅ | 全 SCL、全 LAD、随便混，TIA 不限制 |
| 块级（每个 OB/FB/FC 独立） | ✅ | 块属性 → 语言。这就是"指定哪块用什么" |
| 块内（前几行 LAD、后几行 SCL） | ❌ | 一个块只能一种语言，TIA 不给这个选项 |
| 网络级 | ❌ | 同一 LAD 块内所有网络都是 LAD |

## 五种语言

| 语言 | 形态 | 能自动生成 | 能自动测试 |
|---|---|---|---|
| **LAD**（梯形图） | 图形，无文本源 | 只能走 `lad2xml.py` + Openness | ❌ |
| **FBD**（功能块图） | 图形，无文本源 | ❌ 未实现 | ❌ |
| **SCL**（结构化控制语言） | 文本 `.scl` | ✅ 直接写文件 | ✅ `scl2py.py` 转 Python |
| **STL**（语句表） | TIA 内列表式 | ❌ 未实现 | ❌ |
| **GRAPH**（顺序功能图） | 图形 | ❌ 未实现 | ❌ |

**这张表的第三列和第四列是同一个权衡的两面**：能自动生成的只有 SCL，所以能自动测试的也只有 SCL。

## 改语言的硬限制

**已经写了代码的块不能改语言。** TIA 要求块里没有程序才能改。实际操作是：
新建一块选好语言 → 重新画/重写 → 删旧块。

所以语言决策要在**建块之前**做，不要等写了 200 行才想换。

## 选型：按层看

| 层 | 建议 | 理由 |
|---|---|---|
| IO 映射、HMI 映射 | **SCL** | 一行一个点，要能对着点表逐行核对；也要能测断线、超量程 |
| 报警汇总、状态镜像 | **SCL** | 位定义必须能逐行核对，画成图就没人对得出来 |
| 运算层（PI、标定、曲线） | **SCL** | 浮点公式在 LAD 里要串十几个数学框；且算法最需要测试 |
| 状态机、主备切换 | **SCL** | 时序逻辑在 LAD 里是一团乱麻，测试价值最高 |
| 设备层（单台泵/阀） | 看维护方 | 电工要改就 LAD，只有作者维护就 SCL |
| 工艺联锁、指示灯 | **LAD** | 现场看得懂，改动频率低，测不了也能接受 |
| OB 调度 | **SCL** | 一行一个调用最清楚；LAD 要点开每个框才知道顺序 |

## 用 LAD 的代价

`lang_plan.py` 会明确列出这个代价，这里说清原理：

```
SCL 块  →  scl2py.py  →  Python 类  →  run_tests.py  →  表驱动用例
LAD 块  →  （跳过）    →  无         →  无            →  只能 PLCSIM 手点
```

LAD 块在自动测试里**一律跳过**。它的验证只有两条路：

1. PLCSIM 人工点——覆盖不了边界值，也没法回归
2. 现场联调——问题暴露得最晚，代价最大

判断标准：**这块错了会不会出事？**
会出事（联锁、急停、故障切换、报警）→ 必须能测 → SCL。
不会出事（指示灯、手动按钮、显示刷新）→ LAD 可以接受。

## 混合方案的正确姿势

想让"某块的一部分用 LAD"，不是切编辑器，是**拆块**：

```scl
// 原：一个 300 行的 FC，前面联锁（想用 LAD），后面计算（必须 SCL）
// 改：拆成两个块

FUNCTION "FC_Interlock" : Void      // LAD，联锁，现场能看懂
FUNCTION "FC_Compute" : Void        // SCL，计算，能自动测试
```

主块里按顺序调用即可。拆块的判据不是行数，是**"这块要不要被测试"**——
一个块只要有一部分必须测，整块就该是 SCL，否则那部分也被拖下水。

## 工具用法

### 生成语言规划

```bash
S=~/.workbuddy/skills/tia-scl-toolkit/scripts

# 只看源码（LAD 块扫不到，会有提示）
python $S/lang_plan.py <工程目录>

# 融合工程真实状态（推荐）——先导出块清单
powershell -File $S/lad_import.ps1 -List -Project <xxx.ap19> > blocks.txt
python $S/lang_plan.py <工程目录> --blocks-from blocks.txt
```

输出会给每块一个建议 + 理由，并单独列出：

- 可自动测试的块（SCL）
- 建议 LAD 的块 + 失去什么
- **工程里有、源码里没有的块**（LAD 块必然在这里，因为 LAD 没有文本源）

### 生成 LAD 块

```bash
python $S/lad2xml.py recipe.json -o out.xml
powershell -File $S/lad_import.ps1 -Xml out.xml -Project <xxx.ap19>
```

`recipe.json` 的写法见 `assets/lad_recipes.json`（基础回路）和
`assets/lad_recipes_timer.json`（定时器 + 算术 + 比较）。

**指令覆盖由一个实测得到的端口库驱动**：`assets/lad_instruction_schema.json`，77 条指令的
Part 名、端口名、模板参数全部来自真实工程导出统计（TIA V19 商用模板库，269 个块）。
所以端口名拼错会在生成阶段就报错，不用等 TIA 说"未知参数"。

| 类别 | 已支持 | 形态 |
|---|---|---|
| 触点 / 线圈 | Contact（含常闭）、Coil / SCoil / RCoil | `logic` + `out.coil` |
| 逻辑门 | A / O / Not | JSON 里 `and` / `or` / `not` 嵌套 |
| 比较 | Eq Ne Lt Le Gt Ge | `CMP_OPS` |
| 区间 | InRange / OutRange | `out.box` |
| 算术 | Add / Sub / Mul / Div / Mod / Calc | `out.box`（`Card` 基数按输入个数自动填） |
| 定时器 | **TON / TOF / TP** | `out.timer`，实例与 `TON_TIME` 声明自动补 |
| 转换 / 缩放 | Convert / Scale_X / Normalize / Round / Floor | `out.box` |
| 数据 | Move / S_Move / MoveBlockI / FILL / BLKMOV | `out.move` 或 `out.box` |
| 位操作 | Shr / Shl / Swap / Inc / And / Or / Xor | `out.box` |

**仍未支持**：计数器 CTU/CTD/CTUD（端口库里有，但没做实例声明校验）、
字符串指令（CONCAT/REPLACE/DELETE 参数多，容易出错）、
通讯类（GET/PUT/DPRD_DAT/DPWR_DAT，需要硬件标识符）、
跳转 Jump、STL 专有指令。

要加新指令不用改代码：端口库里已经有了的直接用 `out.box` 写指令名 + 端口就行。
库里没有的，先导出一个含该指令的真实 XML，跑
`python lad2xml.py export-skeleton <该 XML>` 拿端口名，再补进端口库。

## 常见错误

| 错误 | 后果 | 正确做法 |
|---|---|---|
| 以为块内能混语言 | 白花时间找选项 | 拆成独立 FC |
| 写完 200 行才想换语言 | TIA 拒绝，要重画 | 建块前定语言 |
| 联锁逻辑写成 LAD | 进不了测试，错了只能现场发现 | 联锁用 SCL，指示灯用 LAD |
| 映射层写成 LAD | 逐行核对点表变成"点网络"，且进不了测试链路 | **默认 SCL**；团队只能现场维护、不跑回归时才选 LAD（商用模板库 7 个映射块里 6 个是 LAD，取舍见 `standard-block-patterns.md`） |
| 为"好看"把算法画成 LAD | 十几个数学框串起来，改一次错一次 | 算法固定 SCL |
| 直接对 LAD 块跑 scl2py | 静默跳过，以为测了 | 看输出里的"跳过"列表 |

## 技能的能力边界

| 能力 | 状态 |
|---|---|
| 判断某块该用什么语言 | ✅ `lang_plan.py` |
| 生成 SCL 源码 | ✅ 直接写 `.scl` |
| 生成 LAD 块 | ✅ `lad2xml.py`，覆盖触点/线圈/比较/算术/定时器/转换/数据搬运等常见回路 |
| 生成 FBD / STL / GRAPH | ❌ 未实现 |
| 把已有 LAD 块转成 SCL | ❌ 不自动做。可以导出 XML 人工读，但没有可靠的反向翻译 |
| 改已有块的编程语言 | ❌ Openness 也做不到（TIA 限制），只能重建 |
