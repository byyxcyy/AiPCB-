---
name: trace
description: "用 Trace 把电路指标做成可采购的元件值、可复算的判据与可回读的落图：RC 低通 / 电阻分压 / Sallen-Key / LDO 稳定性。适用于求元件值、算容差与 Monte Carlo、跑 SPICE 对拍、落到 EasyEDA 画布并对账、查 LCSC 参数；不适用于 PCB 布线、采购，或没有数据支撑的选型。"
license: MIT
---

# Trace

把「指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账」串成一条可审计的链。
**数值只由求解器产出**：你负责问清需求、选拓扑、解释结果、调用命令；
不负责算数值、不写网表与坐标、不替数据缺口编一个数字。

## 0. 三条铁律（先读）

1. **写画布只有一个入口**：`layout --apply`（内部调 `easyeda sch apply`）。
   不手写 playbook、坐标、网表、引脚映射。
2. **unknown ≠ 0**：缺曲线、缺容差、超出有效域 = "不可评估"；
   不是 0、不是 1.0、不是"大概没问题"。
3. **判据通过 ≠ 整机正确**：报告里的"未覆盖项"必须原样转述；
   `match` 只说明那几条判据没超限。

## 1. 何时用 / 何时不用

**用**：

- 指标 → 元件值：`rc_lpf`、`divider`、`sallen_key`、`ldo_stability`；
- 容差包络、Monte Carlo、解析 vs ngspice 对拍；
- 把结果落到 EasyEDA 原理图，并回读对账（8 条判据）；
- 查 LCSC 料的偏压保持率、ESR(f)、参数表覆盖率与溯源。

**不用**：

- PCB 布局、布线、DRC、封装/焊盘 —— 用 `easyeda-agent` skill；
- 采购、价格、库存 —— 参数表没有这些字段，本工具不编；
- 拓扑库没有的电路，或超出 `validity` 的频率/阻抗/电压 ——
  工具会报错或降级并标注；绕过去只会得到假结论。

## 2. 开始前：`doctor --json`（每次会话第一条）

```bash
./bin/trace doctor --json
```

在 Trace 仓库根目录执行；若 `trace` 已在 PATH，可把 `./bin/trace` 换成 `trace`。
**Windows** 用 `bin\trace.cmd`（等价于 `PYTHONPATH=service` 下的 `python -m tracelab.cli`，
参数与退出码完全一样）；Windows 入口**未在 Windows 实测**，只做过审阅级验收。
入口都找不到时先问用户仓库位置，不要猜路径。

只读这些字段：

| 字段 | 判断 |
|---|---|
| `capabilities.compute` | 能否求解（false → 数据或仓库不完整） |
| `capabilities.simulate` | 能否扫频/对拍（false → 缺 ngspice） |
| `capabilities.canvas` | 能否落图（false → 缺 `easyeda` CLI） |
| `easyeda.path` / `easyeda.source` | 用的是哪份 CLI，**不要自己拼路径** |
| `easyeda.configured` | 只在失败时有意义：`true` = `EASYEDA_BIN` 指了坏路径（doctor 会 fail）；成功时恒为 `false` |
| `easyeda.daemon.ok` / `windows` | 画布桥是否就绪；`windows=0` = 没有可用窗口 |
| `params.known_pct` | 容差覆盖率（低于 0.80 会 fail） |

`ok:true` 只表示"没有 fail"（缺画布是 warn）。要落图看 `capabilities.canvas`，
不要从 `ok` 猜。缺项（`path:null`、`reason` 非空）按 §6 定位，
**不要重复重试同一条命令**。

需要直接调 `easyeda` 读画布时，用 `easyeda.path` 指向的那个程序
（它不一定在 PATH 上）；写画布仍只经 `layout --apply`。

`doctor.version` 是发布版本（当前 0.16.0）；设计文档里的 v0.16 是开发批号。
两者不一致时以 `doctor.version` 为准，不要照文档猜。

## 3. 任务配方

### 3.1 算元件值（solve）

| 拓扑 | 必填 | 常用可选 | 一条命令 |
|---|---|---|---|
| `rc_lpf` | `--fc` | `--rs`/`--rl`、`--r-part`/`--c-part`、`--bias-v` | `./bin/trace solve --topo rc_lpf --fc 1k --rs 100 --rl 1M` |
| `divider` | `--vin --vout`，且 `--i-ma` 或 `--r-total`（或两颗料都绑） | `--rl`、`--r1-part`/`--r2-part` | `./bin/trace solve --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M` |
| `sallen_key` | `--fc --q` | `--vout-pk`、四颗无源件、`--opamp-part` | `./bin/trace solve --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M --vout-pk 1` |
| `ldo_stability` | `--part --vin --iout --ta --cout-part` | `--esr-freq`（默认 100k，属工程假设）、`--cin-part`/`--cbyp-part`（落图用）、`--en-mode vin\|ext`（常开 / 外部使能） | `./bin/trace solve --topo ldo_stability --part C2867572 --vin 5 --iout 0.5 --ta 25 --cout-part C15850` |

读结果：

- `feasibility`：`ok` / `warn` / `infeasible`；`infeasible` 退出码 2，`errors` 写卡在哪。
- `warnings` 不是"建议"，是判据触发（负载旁路、源阻抗、取整偏差…），要转述。
- 绑定真实料（`--r-part` 等）后值**原样使用**：偏离指标只报警，不自动换值（ADR-010）。
- `--bias-v` 必须配 `--c-part`，且温度与曲线条件一致；
  缺曲线、超范围、温度不符都会报错，不退化成 1.0（ADR-017）。

### 3.2 仿真 / 对拍

```bash
./bin/trace simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M --mc 300 --points 81 --report rc_mc
./bin/trace xcheck   --topo rc_lpf --fc 1k --rs 100 --rl 1M --report rc_x
./bin/trace xcheck   --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M --report sk_x
./bin/trace deck     --topo rc_lpf --fc 1k --rs 100 --rl 1M --page <页名>
```

- `simulate` 只支持 `rc_lpf` / `sallen_key`。
  分压是 DC 问题，用 `xcheck`；LDO 没有网表，用 `solve`。
- `xcheck` 判据按拓扑取适用项（RC / SK 是 9 条；分压是 DC 工作点 1 条），
  结论只有 `match` / `mismatch`，退出码 2 / 3。
- SK 的 `xcheck` 要给 `--rs` / `--rl`：`Rl=∞` 时浪涌电流趋于 0，
  相对误差会报 100%（不是模型错，是判据没有分母）。
- `xcheck --from-canvas --page <页>` 仿真"画布上实际那张图"；
  与 `--bias-v` 互斥：工作点修正不能混进画布事实（ADR-019）。
- `deck --page` 把画布 connectivity 生成 deck，与模型 deck 做结构同构核对。

### 3.3 出报告

任何 `solve` / `simulate` / `xcheck` / `layout` / `reconcile` 加 `--report <stem>`：

- 报告：`out/<stem>.json`（机读）+ `out/<stem>.md`（人读）；
- `simulate` 另出 `out/<stem>_ac.csv` / `_ac.png`；
- 报告含 `result`；**绑料时**还有 `params` / `tolerances`（未绑料为空），
  `audit` 是参数审计；
- 回答"这个数从哪来"要引用报告里的 `params` 与 `audit`，不要复述成"我算的"；
- `solve --json` 会提前返回：同时给 `--json` 和 `--report` 时**报告不会写**。
  要报告就只加 `--report`（或分两条命令）。

### 3.4 落图三步（写画布的唯一路径）

```bash
# 1) 只出计划，不写画布
./bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
  --r-part C21190 --c-part C1591 --page <空页> --report s3_rc

# 2) 看过计划再写；写完立即回读对账
./bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
  --r-part C21190 --c-part C1591 --page <空页> --apply --report s3_rc

# 3) 之后随时重核对（不重新求解，用计划里的设计网表）
./bin/trace reconcile --plan out/layout/s3_rc/plan.json
```

这对料（1kΩ + 100nF）配 100Ω 源阻抗时就是 1.45 kHz；
拿它配 1 kHz 目标会偏 +45%——绑料后值不是自由变量，改目标而不是改料的值。

落图成功后工具会自动跑 `sch destagger --apply` 收标记（换方向/桩长、逐轮复验电气、
恶化回滚），结果写进 `layout_fix`；版式与电气分开记，不用手工再跑一遍。

落图前必须绑真实料（`assert_placeable` 会拒绝没有 LCSC/库身份的器件）：

| 拓扑 | 必须绑 |
|---|---|
| `rc_lpf` | `--r-part` + `--c-part` |
| `divider` | `--r1-part` + `--r2-part` |
| `sallen_key` | `--r1/r2/c1/c2-part` 四颗 + `--opamp-part` |
| `ldo_stability` | `--part` + `--cout-part` + `--cin-part`（CIN 落图必填；容值按手册 NOM 判 warn，耐压按 ≥2×Vin 判经验项） |

硬规则：

- `--page` 必须是**当前工程里已存在、且为空**的页；Trace 不能新建页。
  空页不用另找命令判定：`layout` 不加 `--apply` 时会在生成计划前检查——
  页不存在会列出当前工程的页，页非空会列出已有器件；两种情况都不写画布。
  报错后先让用户建/清一页，不要反复猜页名。
- 写后回读是强制步骤：`--apply` 内部调 `reconcile`，返回 `verdict`；
  不要只看命令的 `ok`。
- 位号由画布避让决定（设计里的 R1 可能落成 R5）；以回读对账为准（ADR-027）。
- 8 条判据：`part_set` / `part_lcsc` / `part_value` / `pin_set` /
  `pin_net` / `net_members` / `floating` / `geometry`。
- `markerOverlaps` 等版式项只提示，不进电气判据；
  不要为了让数字好看去改坐标硬凑（ADR-014）。
- 失败或 `mismatch`：**停下报告差异**，不改 `plan.json`、不重跑碰运气、
  不手动"修成看起来对"（ADR-012）。

### 3.5 查参数

```bash
./bin/trace params list --json                  # 全部料号（可 --kind capacitor）
./bin/trace params show C19702                  # 单条详情 + 溯源（直接输出 JSON）
./bin/trace params audit --json                 # 覆盖率/缺口；硬门禁失败退出 1
./bin/trace params bias C19702 --voltage 5      # 偏压保持率（文本）
./bin/trace params esr C15850 --freq 100k       # ESR(f)（文本）
```

`params bias` / `params esr` 目前是文本输出（没有 `--json`）：
从文本里取数值；出现"不可评估"就当作 unknown，不要拿同系列/同封装的数字顶上。

## 4. 契约：JSON 与退出码

| 命令 | `--json` | 关键字段 |
|---|---|---|
| `doctor` | ✅ | `schema`（`trace.doctor/1`）、`ok`、`capabilities`、六段数据 |
| `solve` | ✅ | 未绑料 = 结果对象；绑料 = `{result, parts}` → 读 `d.get("result", d)` |
| `simulate` | ✅ | `solve` / `sweep` / `monte_carlo` / `tolerances` / `artifacts` |
| `xcheck` | ✅ | `verdict`、`criteria[]`、`engine`、`deck` |
| `layout` | ✅ | 未 `--apply` = `{plan, playbook, applied:false}`；`--apply` = 对账 payload |
| `reconcile` | ✅ | `verdict`、`criteria[]`、`canvas`、`diff`、`advisories` |
| `params list` / `audit` | ✅ | 料号列表 / 覆盖率审计 |
| `params show` | 默认 | 单条记录（含 `source` / `fetched_at`） |
| `params bias` / `esr` | ❌ | 文本；"不可评估" = unknown |

退出码：

- `0` 通过（可含 warn）；
- `2` 判据失败 / 无解 / 对账不一致 —— 读 `errors` 或 `criteria`，不要说"差不多"；
- `3` 工具不可用（画布读不到、ngspice 缺失、串页）—— **不是通过**，不要写成"已验证"；
- `1` 门禁失败或程序错误：`params audit` 硬阈值不过、`doctor` 的 `EASYEDA_BIN` 配错、
  未捕获的 `ValueError`/数据损坏都落在这一类 —— 读输出再判断，不要当成通过。

`plan.json` 是落图的单一真源（设计网表 + 结果 + playbook 路径），可离线复核对；
报告是交付物，不要另造一份"结果摘要"。

## 5. 三条禁忌（违反即结论作废）

1. **不手写坐标/网表/playbook/引脚映射**：写画布只经 `layout --apply`；
   符号、引脚、库身份只从芯片库取。
2. **unknown ≠ 0**：缺容差 → 不参与容差分析；缺偏压/ESR 曲线 → "未评估"；
   超有效域 → 报错或降级并标注；不要默认 1.0 / 0Ω / ±0%。
3. **不跨厂商借数据、不按封装猜引脚、不造符号**：
   手册没有的窗口就判"不可评估"；库身份/引脚表变了就停（ADR-015/026/030）。

## 6. 排障：按安装面定位（不要反复重试）

| # | 装什么 | 缺了会怎样 | 怎么确认 | 去哪补 |
|---|---|---|---|---|
| 1 | Trace 仓库 + Python 3 | 所有命令不可用 | `./bin/trace --version`（Windows：`bin\trace.cmd --version`） | 本仓库 README |
| 2 | skill（本文件） | AI 不知道用哪条命令 | 客户端技能目录里有 `trace` | 仓库根的 `install.sh` / `install.ps1`（幂等；`--dry-run` 先看计划，`--uninstall` 回滚） |
| 3 | `easyeda` CLI + daemon | 落图/对账不可用（退出码 3） | `doctor` 的 `easyeda.path` / `daemon.ok` | easyeda-agent 安装说明 |
| 4 | EDA Agent Connector `.eext` | 画布桥不通：`daemon.windows=0`、找不到窗口 | `doctor` 的 `easyeda.daemon` 段 | easyeda-agent 的 `references/environment-setup.md` |
| 5 | trace-panel `.eext` | 只是没有面板；CLI 与求解不受影响 | 扩展管理器里有没有 Trace | 本仓库 `releases/`，导入一次 |
| 6 | ngspice | `xcheck` 退出 3 | `doctor` 的 `ngspice.path` | `tools/fetch_ngspice.sh` |

两个 `.eext` **不是一回事**：

- **EDA Agent Connector**（easyeda-agent 提供）：`eda.*` 画布桥；
  缺了不能落图/对账。
- **trace-panel**（Trace 提供）：只读浮窗面板；缺了只是没有图形界面，
  数值与落图仍可用。

两者都要与各自的服务/CLI 同版；`trace-panel` 与服务版本不一致时会拒绝开窗。

常见错误对照：

| 现象 | 含义 | 处理 |
|---|---|---|
| `找不到原理图页` | 页名不存在或工程没开 | 用 `layout` 报错里列出的现有页选页，不要猜页名 |
| daemon 连不上 / `windows=0` | EDA 没开、daemon 没起，或没勾「允许外部交互」 | 按 #3/#4 定位，不反复重试 |
| `xcheck` 退出 3 | ngspice 缺失或跑失败 | 装 ngspice（#6）；报告不会出现 `match` |
| `--bias-v` 报错 | 缺 `--c-part`、缺曲线、超范围或温度不符 | 这是正确行为；改数据或去掉工作点 |
| 绑定料后 fc 偏离 >2% | 真实料值不是自由变量 | 换料或改指标，不要换回理想值掩盖 |
| LDO `stability=not_evaluated` | 手册没给 ESR 窗口，或曲线不覆盖频点 | 如实报告；压差/结温仍有效，落图仍可做 |

安装步骤的单一真源是 easyeda-agent 的 `references/environment-setup.md`；
本 skill 只给定位表，不复述安装命令。

## 7. 明确不做

- 不造符号、不猜引脚、不按封装或同系列推断；
- 不自动改画布纠正差异（差异只报告，ADR-012）；
- 不做 PCB 布局/布线/DRC、热设计、采购与价格；
- 不把"判据通过"包装成"整机正确"；报告的未覆盖项必须转述；
- 不在没有数据时编一条判据（缺窗口/缺曲线就写"不可评估"）。
