# 11 · LDO 落图与面板方案（草案 · 2026-12-10）

> 范围：路线图「阶段 5 · 第 7 项：**LDO 落图与面板** → LED / ADC 分压」的第一件。
> 状态（2026-12-11）：**六步全部完成**，版本 0.15.0（第 1–2 步 v0.15 前段，第 3–6 步同轮补齐；
> 实测输出见 [07 v0.15](07-实施记录-v0.1.md)）。本方案保留"当时怎么定的"，末尾 §6.1 是复盘。
> v0.16.1 欠账批补了本方案 §2.1 里"CIN 容值不判"与 §2.2 里"EN 固定常开"两条，
> 并把版式整理改成落图后自动执行（见 [07 v0.16.1](07-实施记录-v0.1.md)）。
> 作业顺序见 §6；§3.1/§3.2/§3.3 已按实测口径改写。开工前先看 §0——其中两条实测结论改写了路线图的前提。

## 0. 结论先行

三句话：

1. **「3 脚符号」这个前提不成立。** 实测 `TLV76733DRVT` 的符号是 **7 脚**
   （1=OUT、2=FB/SNS、3=GND、4=EN、5=GND、6=IN、7=EP），`AMS1117-3.3` 是 **4 脚**
   （1=ADJ(GND)、2=VOUT、3=VIN、4=VOUT/tab）。所以这一站不是「造一个 3 脚符号」，
   而是**把引脚归属做成全的**：7 个脚每个都要落到网络上，漏一个 EP 就是
   `floatingPins=1`，8 条对账判据直接失败。
2. **`symbolUuid` 不需要「放一颗再回读」。** `easyeda lib device get --uuid <deviceUuid>`
   只读返回 `association.symbolUuid`；`lib by-lcsc` 里 `symbolName: ""` 只说明
   **该字段没填**，不等于库里没有符号。v0.14 的两处记录——[05 §5.5](05-工具链与EDA协同.md)
   的「`symbolName` 为空 → `symbolUuid` 拿不到」与 README 的「缺 3 脚符号」——
   是**把 CLI 的一个空字段当成了库缺符号**。已于 2026-12-10 更正：05 §5.5 改写了该行，
   README / 03 的「缺 3 脚符号」表述同步修正，07 的 v0.14 历史段落保留原文并加更正注。
3. **LDO 没有 deck，所以没有 `assert_deck_matches`。** 落图仍要证明「要落的 ≡ 算的」，
   但这层证明必须换成**值同源 + 引脚映射同源**；证明不了的部分（无 AC 网表）
   要写在报告里，而不是把这一节删掉让它看起来都过了。

结论：**可行，是工程活，不是研究活**。预计 v0.15.0，测试 315 → 约 350（§7 有分解）。

---

## 1. 今天的实测（只读，可复现）

### 1.1 符号是存在的，且能读到引脚表

```bash
$ easyeda lib device get --uuid b39e4cfe53f34cf0a316d6faf56dbb1c
  result.device.association.symbolUuid = 4a0395eaa51d4cf5889d943ccc1f3c82
  result.device.association.footprintUuid = 3ab2fe9c9a344f30bf67c192e2a47231

$ easyeda lib symbol export-source --uuid 4a0395eaa51d4cf5889d943ccc1f3c82 \
      --library 0819f05c4eef4c71ace90d822a990e87
  → .elibz2（zip）→ ProLib_pc_2026-12-10.elibu（行式 JSON）
```

`.elibu` 里每个 `PIN` 后面跟三条 `ATTR`（`Pin Name` / `Pin Number` / `Pin Type`，
`parentId` 指回 PIN 的 id）。按这两类记录就能还原引脚表，**不需要在画布上放任何东西**。

> 这是**探测**，不是契约：`.elibu` 没有公开文档，格式随宿主版本改。
> 所以工具必须「解析失败就报错」，并且保留 v0.11 那条已走通的路
> （place → `sch list`/`sch read` 回读）作为兜底。

### 1.2 两颗 LDO 的真实引脚

**TLV76733DRVT（C2867572，WSON-6 + EP，7 脚）**

| 脚 | 符号名 | 归属 | 依据 |
|---|---|---|---|
| 1 | OUT | `vout` | 输出 |
| 2 | FB/SNS | `sns` → 接 VOUT | 手册 p.4：「Connect the SNS pin to the OUT pin … **Do not float this pin.** For fixed-voltage version devices only」 |
| 3 | GND | `gnd` | 地 |
| 4 | EN | `en` → 接 VIN（默认） | 手册 p.4：「internal pullup and can be left floating … or connected to the input pin」 |
| 5 | GND | `gnd` | 地（第 2 个地脚） |
| 6 | IN | `vin` | 输入 |
| 7 | EP | `ep` → 接 GND | 散热焊盘 |

**AMS1117-3.3（C2891839，SOT-223-3L，4 脚）**

| 脚 | 符号名 | 归属 | 依据 |
|---|---|---|---|
| 1 | ADJ(GND) | `gnd` | 固定输出版本，ADJ 接地 |
| 2 | VOUT | `vout` | 输出 |
| 3 | VIN | `vin` | 输入 |
| 4 | VOUT | `vout` | SOT-223 的 tab，与 2 同电位 |

### 1.3 这条实测改了什么

| 原假设（v0.14 文档） | 实测 | 影响 |
|---|---|---|
| LDO 要「3 脚符号」 | 7 脚 / 4 脚，含 EP、EN、SNS、双地 | 网络规划与引脚归属规则全变（§2/§3） |
| `symbolUuid` 为空 → 落不了图 | 符号在，只读可取 | 「可能做不了」变成「照着做」（§4/§6） |
| `symbolName` 为空 = 没符号 | 只是该字段没填 | 05 §5.5 / README / 03 的相关句子已改（2026-12-10），写清是**字段缺失**不是**能力缺失**；07 历史段落加更正注 |

---

## 2. 设计网表：板上到底画什么

### 2.1 器件

按 [10-背景与经验 §4](10-背景与经验.md) 里那次 AMS1117 实测教训（「只有输出电容，没有输入滤波」
是已经踩过的坑），LDO 落图**至少要 4 颗**：

| 角色 | 是什么 | 是否必填 | 判据来源 |
|---|---|---|---|
| `U` | LDO（芯片库） | 必填 | 压差/结温/窗口 |
| `CIN` | 输入滤波电容 | **落图必填** | 只判耐压降额（工程判据）；容值不判（见 §8 非目标） |
| `COUT` | 输出电容 | 必填（否则窗口不可判） | 有效容值 + ESR 窗口 |
| `CBYP` | 100nF 旁路（与 COUT 并联） | 可选 | 不进模型，只落图；报告写明 |

`CIN` 为什么必须：v0.14 的 `solve` 只要求 `--cout-part`，那对「判定稳定性」是对的
（稳定性只看输出端），但对「落一张能用的图」不够——没有输入电容的 LDO 图，
就是 10 §4 里被记为失败的那种图。**判据的输入 ≠ 设计的输入**，这次把两者分开。

### 2.2 网络（两颗芯片各自的真实网络表）

**TLV76733（4 器件 / 3 网络 / 13 引脚）**

| 网络 | 类型 | 成员 |
|---|---|---|
| `VIN` | power | U.6(IN)、U.4(EN 绑到 VIN)、CIN.1 |
| `VOUT` | power | U.1(OUT)、U.2(SNS 绑到 VOUT)、COUT.1、CBYP.1 |
| `GND` | ground | U.3、U.5、U.7(EP)、CIN.2、COUT.2、CBYP.2 |

**AMS1117-3.3（4 器件 / 3 网络 / 10 引脚）**

| 网络 | 类型 | 成员 |
|---|---|---|
| `VIN` | power | U.3、CIN.1 |
| `VOUT` | power | U.2、U.4、COUT.1、CBYP.1 |
| `GND` | ground | U.1、CIN.2、COUT.2、CBYP.2 |

三个决定（都写进 ADR-031）：

1. **VOUT 用 `power` 标志，不用 `port_out`。** 分压的 VOUT 是信号端口；LDO 的输出是
   电源轨，画成端口符号语义不对。`sch connect --kind power --net VOUT` 与 SK 的 VCC 同一条路。
2. **EN 默认绑 VIN。** TLV767 的 EN 有内部上拉，悬空也能使能——但**悬空引脚在图上就是
   `floating`**，verify 会失败；而且「靠内部上拉」是芯片行为、不是图纸意图。
   绑 VIN 是显式的「常开」。外部使能控制本版不做（§8 非目标）。
3. **SNS 必须绑 VOUT（固定输出版本）。** 手册明写 "Do not float this pin"；
   AMS1117 没有 SNS 脚，这条对它不适用——所以「绑不绑」由芯片条的 `requiredStraps` 决定，
   不是设计层对所有 LDO 一刀切。

### 2.3 引脚归属规则（这一站的核心硬规则）

> **符号上的每一个脚，必须且只能属于一个角色。**

理由和 ADR-002 同源：漏掉的脚会被当成「不用管」，而它其实是悬空。
做成三条机械规则（即 §3.2 的 1/2/3 条）：

1. 一个脚号只能出现在一个角色里（含 `nc`，本版不允许 `nc`）；
2. **`pinCount` 必须等于所有角色脚号并集的大小** —— 这条专门用来抓「漏了 EP」：
   写 7 脚却只映射 6 个，加载即失败；
3. `pinNames` 必须覆盖全部脚号（回读对账要靠它认脚）。

---

## 3. 数据层改动

### 3.1 `data/chips/ldos.json` → schemaVersion 2

每条 LDO 新增（TLV767 为例）：

```json
"symbolUuid": "4a0395eaa51d4cf5889d943ccc1f3c82",
"pinCount": 7,
"pins": {
  "vin":  ["6"],
  "vout": ["1"],
  "gnd":  ["3", "5"],
  "en":   ["4"],
  "sns":  ["2"],
  "ep":   ["7"]
},
"pin_names": {"1": "OUT", "2": "FB/SNS", "3": "GND", "4": "EN",
              "5": "GND", "6": "IN", "7": "EP"},
"requiredStraps": {"sns": "vout", "ep": "gnd"},
"defaultStraps":  {"en": "vin"},
"pinSource": {
  "method": "lib device get → lib symbol export-source（.elibz2 → .elibu）",
  "deviceUuid": "b39e4cfe53f34cf0a316d6faf56dbb1c",
  "pinFingerprint": "c5a54e17…（只由脚号+名字决定）",
  "sourceSha256": "b5cf44fa…（导出快照，每次导出都会变）",
  "fetchedAt": "2026-12-11"
}
```

AMS1117：`pinCount: 4`，`pins` 无 `en`/`sns`/`ep`，`requiredStraps` 为空，
`defaultStraps` 为空。

### 3.2 `chips.py` 校验（7 条，全部「不合规就拒绝加载」）

| # | 规则 | 挡住的错误 |
|---|---|---|
| 1 | 角色 ⊆ `{vin,vout,gnd,en,sns,ep}`（本版不允许 `nc`）；`vin/vout/gnd` 非空 | 拼错角色名 / 用 nc 掩盖悬空 |
| 2 | 一个脚号只能属一个角色 | 把 5 脚同时写进 `gnd` 与 `ep` |
| 3 | `pinCount == len(所有脚号并集)` | **漏 EP / 漏第二个地脚** |
| 4 | `pin_names` 覆盖全部脚号 | 回读时认不出脚 |
| 5 | straps 的源与目标都必须是已定义角色，且不能绑自己 | 把 SNS 绑到不存在的网络 |
| 6 | `symbolUuid` 非空 | 落图没有库身份可比 |
| 7 | `pinSource.pinFingerprint` == 由 `pins`+`pin_names` 重算的指纹 | **引脚表被手改**（"看起来是工具产物"其实不是） |

第 3 条是这一站最值钱的一条：v0.11 的运放是 5 脚、少一个就接错；LDO 是 7 脚、
**多一个**，失败模式从「接错」变成「根本没接」。

### 3.3 新工具 `tools/symbol_pins.py`（只读，可复现）

```bash
python3 tools/symbol_pins.py --lcsc C2867572            # 人读的引脚表
python3 tools/symbol_pins.py --lcsc C2867572 --json     # 机读（喂 ldos.json）
python3 tools/symbol_pins.py --lcsc C2867572 --verify   # 与 ldos.json 比指纹
# 读 by-lcsc → device get → symbol export-source → 解 zip → 解析 PIN/ATTR
# 退出码：0 一致 / 2 漂移 / 3 工具不可用或导出失败（不当作通过）
```

两个实测结论（2026-12-11）改写了本节原来的写法：

1. **指纹不能取 zip 的 sha256**。同一符号两次导出，zip 字节与 `.elibu` 字节都不同
   （每次换随机 `client` id 和新 `updateTime`），所以字节哈希只能当**快照**。
   能当"引脚被改过"证据的是规范化指纹：只由「脚号 + 名字」决定。
   与参数表的 `curve_sha256`（数据指纹）/ `sha256_html`（页面快照）同一组分工。
2. **画布上的 `symbol.uuid` 不是库符号 uuid**。`sch list` 报的是工程内副本
   （TLV76733：`e2503094…`），拿它去 `lib symbol export-source` 会报
   "Official symbol file is missing"；库符号要经 `lib device get` 的
   `association.symbolUuid`（`4a0395ea…`）取。所以芯片库存**库符号 uuid**，
   落图前的身份核对比 **`lib by-lcsc` 的 deviceUuid**，永不比画布 symbol.uuid。

### 3.4 `solve` 的输入扩展

| 参数 | 必填 | 作用 |
|---|---|---|
| `--part` | 是 | LDO（不变） |
| `--vin/--iout/--ta` | 是 | 工作点（不变） |
| `--cout-part` | 是（不变） | 输出电容 |
| `--cin-part` | **否（`layout` 时必填）** | 输入电容：只进设计网表 + 耐压降额一条余量 |
| `--cbyp-part` | 否 | 旁路电容：只落图，不进模型 |

新增余量（`margins.for_ldo`）一条：**输入电容耐压 ≥ 2×Vin**（复用 `DERATING_FACTOR=2.0`，
标 `experience`，与 rc_lpf 的耐压降额同一口径）。容值不判——手册推荐值（TLV767 p.5 的
1µF）要进芯片库才算数据，本版不进（§8）。

---

## 4. 设计层与落图层改动

### 4.1 `design.py`：`ldo_design()`

```python
Part(ref="U1", role="U", kind="ldo", value=0.0, display="TLV76733DRVT",
     pins=("1","2","3","4","5","6","7"), lcsc=..., mpn=...,
     lib_uuid=..., device_uuid=..., model="ldo", model_param=None)
```

`model="ldo"` 是新的显式值，含义是「这个器件**没有** deck 表示」。
`assert_deck_matches` 遇到它直接抛错（不允许被当成 `value` 模型混过去）；
同源核对走 §4.3。

网络按芯片条的 `pins` + straps 生成，**不写死**——所以换成第 3 颗 LDO 只是改 JSON。

### 4.2 `cli._build_design` + 位号

新增分支：`roles = ["U", "CIN", "COUT", "CBYP"]`，`_REF_PREFIX` 增
`CIN/COUT/CBYP → C`、`U → U`。落图前核对库身份（与 SK 同一条，ADR-026）：
`lib by-lcsc` 的 `libraryUuid/uuid` 必须与 `ldos.json` 一致，否则拒绝。

### 4.3 无 deck 的同源核对

`design.assert_values_match(result, chip)`：

| 检查 | 为什么 |
|---|---|
| `COUT` 的数值 == `result["cout_uf"] × 1e-6` | 落的是判定用的那颗电容 |
| `CIN/CBYP` 的数值 == 参数表记录值 | 防止手改设计网表 |
| `U.mpn` == 芯片库 mpn；`U` 的 `vout` == `chip.vout_v` | 落的是判定用的那颗 LDO |

`cmd_layout` 对 LDO **跳过** `_deck_cross_check`（并显式打印「本拓扑无 deck」），
改用上面三条；任一条不成立 → 拒绝写画布，退出码 2。报告里写清：

> LDO 的同源核对是**值同源 + 引脚映射同源**，不是网表对拍；
> 本拓扑没有 AC/瞬态网表，`xcheck` 与 `deck` 对它明确拒绝（v0.14 已有）。

### 4.4 对账

`reconcile.compare` 的 `part_value` 目前只对 `kind == "opamp"` 改按 MPN 比
（画布 Value 是 `={Manufacturer Part}`）。LDO 的 Value 同样是这个表达式 →
扩成 `kind in ("opamp", "ldo")`。其余 7 条判据不变。

### 4.5 playbook 版式

新增 `LAYOUT["ldo_stability"]` 起点坐标（**要按实测引脚坐标校正**，不照抄）：

```python
"ldo_stability": {
    "CIN":  (700.0, 330.0, 0.0),
    "U":    (520.0, 330.0, 0.0),
    "COUT": (340.0, 330.0, 0.0),
    "CBYP": (260.0, 430.0, 270.0),
}
```

TLV767 符号的 OUT/GND/SNS 在**左**、EN/GND/IN/EP 在**右**——和常见「左进右出」相反。
两个选择：镜像（会翻转引脚方位，v0.11 踩过）或不镜像、把 CIN 放右边。
**本方案选不镜像**：先把符号原样放下，用 `sch check` 的 `markerOverlaps` 与
`geometry` 两个数调坐标；桩线长度 `STUB_OFFSET=60` 是全局值，LDO 若压标就
升成**按拓扑取值**（这是版式参数，改完要重跑 `sch check`）。

![LDO 落图（真实画布 LDO_S6）](assets/ldo-layout.png)

**实测（2026-12-11）**：按上表坐标落完，`markerOverlaps=10`——13 个网络标记挤在
7 脚符号的 10 单位脚距旁，必然互压（重叠是 flag↔flag，不是压器件本体）。
`sch destagger --apply --max-rounds 3` 把 10 降到 **5**，电气项无恶化；
没有为了让数字好看去改电气判据（ADR-014）。若要更干净，下一步是按拓扑给
`STUB_OFFSET` 或按脚距错开桩长，但那属于版式，不阻塞本方案。

---

## 5. 面板第四栏（LDO 稳定性）

### 5.1 结构

| 区域 | 内容 |
|---|---|
| 左 | LDO（芯片库下拉，2 颗）、Vin、Iout、Ta、COUT（参数表电容下拉）、ESR 频点（默认 100k）、CIN/CBYP（面板里可选：判定不需要；落图时 CIN 必填） |
| 中 | **没有 Bode 图**：① ESR(f) 曲线 + 手册窗口带 + 判定频点竖线；② 两条工作点刻度：`Tj`（Ta→Tj_max，含 0.8 降额线）与压差（0→Vdo，当前 headroom） |
| 右 | 余量榜（`margins.for_ldo`，已实现）、候选（COUT 替换）、溯源（LDO 芯片 + 电容）、未覆盖项 |

统计栏替换为：`Tj / Pd / headroom / Cout_eff / ESR@f / 服务端耗时`。
`fidelity` 固定 `analytic`，并**禁用**「SPICE 对拍」按钮（LDO 没有网表，按钮存在即为误导）。

### 5.2 数据契约

`/api/analyze` 对 `topo=ldo_stability` 返回：

```json
{
  "result": { …现有 LdoResult… },
  "esr_curve": {
    "points": [[100.0, 0.062], …],          // ≤80 点，双对数等距降采样
    "conditions": "25℃ / 0Vdc / 0Vrms",
    "window_ohm": [0.002, 0.5],
    "marker_hz": 100000.0, "marker_ohm": 0.006407,
    "band": {"min_ohm": …, "min_at_hz": …, "max_ohm": …, "max_at_hz": …}
  },
  "sweep": null, "mc": null
}
```

- `sweep/mc` 显式 `null`，让前端与测试都能断言「没有假装仿真」；
- payload 带 `mc` 或 `bias_v` → **报错**（与 SK 的偏压口径一致，不静默忽略）；
- 曲线降采样到 80 点：300 点的原始曲线 ~7KB，80 点 ~2KB，一眼能看出自谐振点。

### 5.3 候选规则（COUT 替换）

只从参数表电容里选，必须同时满足（与判据同口径，不是「排序副产物」）：

1. ESR(f判定点) 落在手册窗口内（无窗口 → 该 LDO 不列候选，明说原因）；
2. 有效容值（乘 Vout 偏压保持率）≥ `cout_effective_min_uf`；
3. 额定电压 ≥ 2×Vout（工程降额）。

越线但接近的进 `excluded` 并写差多少；缺曲线的（如 100pF 的曲线从 100MHz 起）
进 `excluded` 且原因写「超频段，不可评估」，**不参与排序**。不编价差（ADR-020）。

### 5.4 未覆盖项（面板必须显示）

相位裕度（无 A0/极点，未计算）· ESR 的温度/偏压偏移 · ESR 判定频点是工程假设 ·
θJA 的板级差异 · 负载瞬态/纹波/PSRR · CIN 容值未判 · EN 外部控制未建模。

### 5.5 性能预算

`analyze` 服务端预计 **≈5ms**（与 rc_lpf 同量级；ESR 只是查表 + 插值 + 一次扫描），
WS 往返 10ms，去抖 180ms，仍在 300ms 预算内。实测数据在实施记录里补，
不先写一个「预计」当成结果。

**实测（2026-12-11）**：p50 **14.8ms** / p95 15.6ms（`panel --topo ldo_stability --bench`）。
比预计高一档，原因是参数表从 108KB 增到 145KB 后，一次 analyze 里仍会加载两次
（面板一次、`ldo.analyze` 一次）；已把 `ldo.analyze` 里的三次读表合成一次
（28.9ms → 14.8ms）。仍在 300ms 预算内，所以没加缓存层——没有测量依据的优化
只会多一层状态。

---

## 6. 实施顺序（每步可验收、可回滚）

| 步 | 做什么 | 验收 | 失败怎么办 |
|---|---|---|---|
| 1 | **探针**：在空页（建议 `LDO_S6`）place U → 读回引脚 → `sch checkpoint restore` | 读回脚数 == `pinCount`；引脚号/名与 §1.2 一致 | **停下**。不造符号、不按封装猜；先查 place 为什么失败 |
| 2 | 数据：`ldos.json` v2 + `chips.py` 5 条校验 + `tools/symbol_pins.py` | 两条 LDO 过校验；删掉 `ep` 的负例报错；工具 `--verify` 通过 | 回退 JSON，求解不受影响（纯新增字段） |
| 3 | 设计网表 + `assert_values_match` + `layout` 分支 | `layout` 出计划：4 器件 / 3 网络 / 13 引脚；无 deck 提示；值不一致负例退出 2 | 只影响新拓扑，rc/divider/SK 回归必须全绿 |
| 4 | 真实画布：`--apply` + 8 条判据 | `part_set 4/4`、`part_value 4/4`、`pin_net 13/13`、`net_members 3/3`、`floating 0`、`geometry 0` | 差异即停（ADR-012），不改坐标硬凑 |
| 5 | 面板第四栏 + `/api/catalog` 增 `ldos` + `.eext` 重建 | `panel --topo ldo_stability` 三栏有数；带 `mc`/`bias_v` 报错；包内页含 LDO 表单 | 先留着不发布，`eext` 不重建 |
| 6 | 文档：03/04/05/06/07/08/09/README + 发布物 | 文档数字与实测一致；`make_release.sh` 的 sha256 与 `SHA256SUMS` 一致 | 版本不升、不写「已完成」 |

第 1 步是**门禁**：place 不成，后面全部不做。这一条要写死在实施记录里，
防止「先写代码再发现放不下」——v0.11 的教训是「看起来全、看起来成功」，
所以门禁要放在写代码之前。

**一个操作前提**：`easyeda` CLI 没有「新建原理图页」命令（`sch` 子命令里没有
create-page，`doc` 只能打开/切换）。落图只写空页，所以 **`LDO_S6` 这一页需要先在
EasyEDA 里手工新建**。探针可以借用它：checkpoint → place → 读回 → restore，
恢复后页面仍是空的，正好接着给第 4 步用。

---

### 6.1 复盘（2026-12-11，六步跑完之后）

| 步 | 计划 | 实际 |
|---|---|---|
| 1 探针 | place 成功才继续 | ✅ 两颗 LDO 都放得下；7 脚/4 脚与手册一致；restore 后无痕 |
| 2 数据层 | `ldos.json` v2 + 5 条校验 + 工具 | ✅ 实际 **7 条**校验（补了 `pinCount` 与指纹自洽）；工具 `--verify` 正反例都有 |
| 3 设计网表 | 4 器件 / 3 网络 / 13 引脚 | ✅ 与计划一致；网络由 `pins+straps` 生成，AMS1117 自动是 10 引脚 |
| 4 真实画布 | 8 条判据全过 + SNS 负例 | ✅ `pin_net 13/13`；SNS→GND 后退出 2；版式 10→destagger→5 |
| 5 面板 | 第四栏 + catalog + eext | ✅ `sweep/mc=null`；`analyze` p50 14.8ms；`mc`/`bias_v` 报错 |
| 6 文档/发布 | 数字与实测一致 | ✅ 版本 0.15.0、`trace-panel-0.15.0.eext`、365 个测试 |

三点与计划不同（都是实测改的）：

1. **版式不会自动收敛**：计划里以为"用 sch check 调坐标"就够，实际 7 脚符号脚距只有
   10 单位，13 个标记必然互压；用 `destagger` 降到 5 并接受——版式不冒充电气。
2. **成熟度不升级**：计划没写 mature 怎么处理，复盘按 ADR-032 保持 `analytic`——
   `simulated`/`golden` 都要求 SPICE 对拍，LDO 没有网表。
3. **CIN 的判据只有一条**（耐压 ≥2×Vin）：计划里写"只进设计网表 + 一条耐压降额"，
   落地时确认这是对的——手册推荐容值（1µF）没进芯片库，就不能拿它当判据。

---

## 7. 验收标准（机械可核对）

1. **回归**：`PYTHONPATH=service python3 -m unittest discover -s service/tests` 315 条全过；
   新增约 34 条 → **约 349 条**。
   分解：chips 6 · symbol 工具 4 · design 6 · layout/cli 5 · reconcile 2 · report 2 · panel 6 · eext/server 3。
2. **求解不变**：v0.14 的三条 LDO 命令输出逐字不变（除新增 CIN 余量与面板字段）。
3. **落图**：TLV767 真实画布 8 条判据全过；`pin_net 13/13`、`net_members 3/3`、`floating 0`。
4. **对账能报错**：故意把 SNS 脚（`pins.sns`，TLV767 是 2 脚）接到 GND，`reconcile` 必须报
   「引脚网络不一致 U?.2: 画布 GND / 设计 VOUT」并退出 2（位号由避让决定，项目里很可能是 `U2`）。
5. **数据能拦错**：把 `pinCount` 改成 6、或删掉 `pins.ep`，`ldos.json` 加载失败。
6. **面板**：`POST /api/analyze {"topo":"ldo_stability"}` 返回 `sweep=null`、`mc=null`、
   `esr_curve.points` 非空；带 `mc` 返回 400；`panel --topo ldo_stability` 打开第四栏。
7. **打包**：`.eext` 重建，`test_artifact_name_and_release_copy` 通过（仓库包 == 源码构建）。

**实际结果（2026-12-11）**：

1. 回归：**365 条全过**（338 → 365，新增 27：设计/引脚/值同源/playbook/对账 17，
   面板 10；比计划的"约 349"多，因为对账正反例拆得更细）。
2. 求解不变：v0.14 的三条 LDO 命令输出不变（除新增 `cin` 余量与 `cin_part`/`cbyp_part` 字段）。
3. 落图：`LDO_S6` 上 8 条判据全过；`pin_net 13/13`、`net_members 3/3`、`floating 0`。
4. 对账报错：SNS 接 GND → 「引脚网络不一致 U3.2: 画布 'GND' / 设计 'VOUT'」，退出码 2。
5. 数据拦截：删 `pins.ep`（保留 pinCount=7）→ 加载失败，报"漏了 EP 或第二个地脚"。
6. 面板：`sweep=null`、`mc=null`、`esr_curve.points` 80 点；带 `mc` 返回 400；
   `panel --topo ldo_stability` 打开第四栏。
7. 打包：`trace-panel-0.15.0.eext`，sha256 `f8efc582…`，测试比对通过。

---

## 8. 风险与非目标

| 风险 | 影响 | 缓解 |
|---|---|---|
| `sch place` 对 LCSC 库器件可能失败/挂起（未实测） | 第 1 步就卡住 | 探针放最前；失败即停，不造符号；有 checkpoint 可回滚 |
| 7 脚符号坐标拥挤，`markerOverlaps` 上升 | 版式不收敛 | 版式提示单列（ADR-014）；`STUB_OFFSET` 按拓扑取值；不拿版式冒充电气 |
| EP 脚接 GND 与 PCB 散热焊盘是两件事 | 原理图对了不等于散热对了 | 报告写明「EP 的 PCB 铜面积/过孔未评估」 |
| AMS1117 无 ESR 窗口 | 落图通过 ≠ 稳定通过 | 两条结论分开写；`stability=not_evaluated` 时报告置顶 |
| 100pF 的 ESR 曲线不覆盖 100kHz | 候选里出现「不可评估」 | 进 `excluded` 并写超频段，不外推 |
| 把「落图 match」读成「整机 OK」 | 误用 | 报告未覆盖项 + 保真度徽标；面板禁用 SPICE 按钮 |
| `.elibu` 格式随宿主改版 | 工具解析失败 | 失败即非零退出；place 回读兜底 |

**非目标（本版不做，写进未覆盖项）**：

- PCB 布局/散热（EP 铜面积、过孔、热阻实测）；
- EN 的外部使能控制（默认绑 VIN，本版不建控制网络）；
- CIN 容值判定（手册推荐值要进芯片库才算数据，本版不进）；
- 相位裕度模型（ADR-030 不变）；
- 负载瞬态/纹波/PSRR；
- 多路 LDO / 电源树（组合问题属 v2）。

---

## 9. ADR-031（2026-12-10 已落盘）

权威文本在 [09-决策记录](09-决策记录.md) 的 ADR-031，本节不再复制一份（单一真源）：
它把「每个脚必须有归属」的引脚校验、`symbolUuid` 只读取值、straps 归芯片库、
无 deck 改值同源核对，以及 §10 的三件拍板一起写成了决定。

ADR-031 的要点与本文一致：7 脚/4 脚的引脚表见 §1.2，网络表见 §2.2，
同源核对见 §4.3，验收见 §7；`stability=not_evaluated` 时允许落图但报告置顶
（§5.4 与 §8 的非目标同样写明「窗口内 ≠ 整机稳定」）。

---

## 10. 已拍板的三件事（2026-12-10）

| # | 问题 | 决定 | 理由 |
|---|---|---|---|
| 1 | `CIN` 是否落图必填？ | **必填** | 10 §4 的失败模式就是缺输入滤波；判据的输入 ≠ 设计的输入 |
| 2 | `EN` 默认绑 VIN？ | **绑 VIN**（常开、显式、能过 floating） | 靠内部上拉是芯片行为，不是图纸意图；外部使能本版不做 |
| 3 | 稳定性「不可评估」时允许落图吗？ | **允许**，报告置顶标注 | 拒绝会让 AMS1117 永远落不了图，而它的压差/结温仍有效；落图 ≠ 稳定通过 |

三条已并入 [ADR-031](09-决策记录.md)，都不影响第 1 步探针。
