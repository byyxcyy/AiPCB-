# 05 · 工具链与 EDA 协同

## 1. 角色划分

| 层 | 组件 | 职责 |
|---|---|---|
| 执行 | `easyeda` CLI/daemon | 读写画布、门禁、checkpoint、审计 |
| 通道 | EDA Agent Connector（`.eext`） | EDA 内极薄桥：WS ↔ `eda.*` |
| 计算 | trace-service | 求解、仿真、判据 |
| 展示 | iframe 面板（`.eext` 内） | 余量、曲线、候选 |
| 大脑 | AI | 需求、取舍、解释、调工具 |

## 2. easyeda CLI 能力（本项目依赖的部分）

| 命令 | 用途 |
|---|---|
| `easyeda sch read` | 一次拿 components + nets + check（官方制造网表，权威）；`context.documentUuid` 用于防串页 |
| `easyeda sch check --json` | 结构化 findings；`summary` 里的电气/版式计数可直接进判据 |
| `easyeda sch pages` / `sch list --page` | 页 uuid 解析；跨页已用位号（逐页读，见 v0.11 坑） |
| `easyeda sch place` | 按 device uuid 放器件；`--designator` 原子定位号 |
| `easyeda sch connect` / `disconnect` | 引脚 → 桩线 + netflag/netport；带 `geometryGuard` |
| `easyeda lib by-lcsc` | LCSC → (libraryUuid, deviceUuid, 库里的值写法) |
| `easyeda lib datasheet --lcsc` | 取该器件手册 PDF 的**按页文本**（页码/页码区间/正则检索）；v0.14 起是 LDO 参数的来源 |
| `easyeda sch export-image` | 按图元渲染 PNG/SVG/PDF（不依赖视口，可截图存档） |
| `easyeda sch netlist --type spice` | ⚠️ 实测当前宿主（EasyEDA 4.1.128 / connector 1.25.2）对 spice/kicad/protel 都返回 `Netlist export returned no file`；默认 `.enet` 可用 |
| `easyeda sch connectivity --page` | 官方连接 IR（器件/引脚/网络，页级）；v0.6 起用它生成 SPICE deck |
| `easyeda sch geometry` | 器件/引脚/导线几何 |
| `easyeda sch check` / `bridge-check` / `drc` / `gate` | 四道门禁 |
| `easyeda sch apply <playbook>` | 从数据生成图元（带断言、可回滚）；`flags` 是 map，步里没有 `note` 字段（实测会被拒） |
| `easyeda sch block-apply <id>` | 模块实例化 + 端口绑定 + 内部连 |
| `easyeda sch destagger` | 批量消标签重叠 |
| `easyeda sch zones` / `zone-arrange` / `sheet tidy` | 功能区认领与整页排布 |
| `easyeda sch checkpoint list/restore` | 写前快照与回滚 |
| `easyeda daemon health` | 窗口、版本、writeHealth |

## 3. 平台事件与面板 API（已核实存在）

| API | 用途 |
|---|---|
| `eda.sys_IFrame.openIFrame(html, w, h, id, props)` | 浮窗/面板载体 |
| `eda.dmt_Panel.createPanel` | 面板 |
| `eda.dmt_Event.addEditorTabEventListener` | 标签页切换 |
| `eda.pcb_Event.addPrimitiveEventListener` / `addNetEventListener` | PCB 图元/网络变化 |
| `eda.pcb_Event.addRealTimeDrcResultEventListener` | 实时 DRC |
| `eda.sch_Event.addSimulationEnginePullEventListener` | 平台仿真内核拉数据 |
| `eda.sch_SimulationEngine.pushData` | 向仿真内核推数据 |
| `eda.sch_ManufactureData.getSimulationNetlistFile` | 取仿真网表（@beta） |

## 4. 读写契约

```
读：sch read（权威网表） ──> /solve ──> 元件值 + 规格要求
                          └> /simulate ──> 曲线
写：/solve 结果 → sch apply playbook（带断言）
验：sch read 回读 → 与模型网表比对（结构 + 参数 + 连接）→ 不一致即停
```

三条硬规则（v0.4 起全部由代码执行，不靠自觉）：

1. **写只有一个入口**（CLI），面板与 AI 只发意图 —— 落图只发 `sch apply`；
2. **写后必须回读**，`ok:true` 不等于落地 —— `layout --apply` 落完立即对账，不等下次；
3. **几何/电气门禁不过不改下一步** —— 电气类计数进判据；版式类单列，不冒充通过。

> v0.6 起有两条 deck 路径：
> ① 模型 deck（`netlist.py`，求解值与设计网表用 `assert_deck_matches` 逐项对死）；
> ② 画布 deck（`sch connectivity` + 器件 Value → `netlist.from_connectivity`），
> 再用节点/元件改名后的**结构同构**判据与模型 deck 比对。
> 两条路径都能喂 ngspice；`xcheck --from-canvas` 直接仿真画布 deck。
> 平台自带的 `sch netlist --type spice` 仍不可用（三种格式都 no file），
> 所以"导出路径"没有接上，但"仿真的是画布那张图"这一目标已经用 ② 达到。

## 5. 面板通道（v0.7 面板 / v0.9 `.eext`）

```
[iframe /panel/] ──WS /ws?token=…──> [trace-service] ──> 求解器 / 参数表 / ngspice
       │                └── POST /api/analyze|catalog|xcheck
       └── 只读 + 发意图；没有任何 eda.* 调用
```

- 面板是静态资源，由同一个服务在 `/panel/` 提供；服务只绑 `127.0.0.1`；
- 数据端点要 `Authorization: Bearer <token>`（`TRACE_TOKEN`）；**WS 用 `?token=`**，
  因为浏览器 `new WebSocket()` 不能设 header（静态资源本身不含数据，不鉴权）；
- 一条常驻 WS 承载"改参数 → 回状态"，带请求 id；SPICE 对拍走 `POST /api/xcheck`，
  不占住 WS（对拍 46ms，但拓扑变大后可能到秒级）；
- 面板只读 + 发意图，**不直接调 `eda.*` 写接口**（ADR-001/ADR-020）；
- 宿主接线（v0.9）：`bin/trace eext` 生成 `dist/trace-panel-<版本>.eext`。
  入口只做三件事：读 `/health`、校验扩展与服务同版、`openIFrame("/iframe/panel.html", 1180, 760, …)`。
- 面板前端**内联**在 `iframe/panel.html` 里（宿主的 iframe 页是 blob，与编辑器同源）：
  实测目标宿主**不绘制跨源 iframe**（同源 srcdoc 正常、127.0.0.1 与 https 跨源都空白，
  但 WS/fetch 仍通），所以不能把服务页面当 iframe 嵌，必须内联（ADR-023）。
  数据仍走 `ws://127.0.0.1:8765/ws` 与绝对地址的 `/api/*`；服务对编辑器源开 CORS 预检。
- 宿主的 `openIFrame(htmlFileName, …)` **只接受扩展包内的 HTML 文件**，不能传
  `<iframe src=…>` 字符串或远程 URL；v0.7 时 `panel` 命令打印的片段就是错的，v0.8 起改成指向 `.eext`。
- 导入后宿主默认**关闭**「允许外部交互」：不勾选时 `sys_ClientUrl` 抛错，门禁会直接给出这条提示。
- 版本门禁是硬拒绝：版本不一致/服务没起都不开窗，并说明“服务比扩展新 → 重新 eext 导入”
  还是“扩展比服务新 → 重启 serve”。
- 包内只有 `extension.json` / `dist/index.js` / `iframe/panel.html`；构建做只读白名单扫描，
  出现 `sch_*`/`pcb_*` 等写接口即失败；zip 固定时间戳与顺序，同源码 → 同 sha256（ADR-022）。

实测：服务端 analyze p50 5.0ms / p95 5.4ms；WS 往返 9.7–11ms；浏览器内更新 43–50ms（去抖 180ms）；
`.eext` 为 23019 字节，sha256 `bf6616de…`（v0.13.0，见实施记录；发布物在 `trace/releases/`）。

## 5.5 LDO 数据从哪来（v0.14 电学/热学 / v0.15 引脚表）

LDO 的压差/热阻/ESR 窗口不在 EasyEDA 器件库的结构化字段里，得读手册：

```
easyeda lib by-lcsc  --lcsc C2867572          # 确认器件身份（libraryUuid/deviceUuid）
easyeda lib datasheet --lcsc C2867572         # 页码索引（第一页/摘要）
easyeda lib datasheet --lcsc C2867572 --pages 5-6   # 推荐工作条件、热阻、电气特性

# 引脚表（落图用）：库符号只读导出，不靠手抄
python3 tools/symbol_pins.py --lcsc C2867572 --verify
```

连接器给的是**按页提取的文本**，多栏表格会被打散（一行的数字可能跑到另一段）。
需要精确表格时，对缓存 PDF 跑一次 `pdftotext -f 5 -l 6 -layout`：
同一页能还原成 `RθJA … 77.7` 与 `VDO … 0.9 / 1.4` 这种可引用的行。
PDF 缓存在 `~/.easyeda-agent/datasheets/<LCSC>.pdf`，它的 sha256 写进芯片库条目，
方便以后核对"读的是不是同一份文档"。

两个现场发现的坑：

| 坑 | 现象 | 处理 |
|---|---|---|
| 器件记录挂错手册 | `C7068840 TLV1117-33CDCYRG3` 的 datasheet 链接指向 **TLV767** 的 PDF（首行型号不一致） | 用首页型号核对 MPN，不一致就不入库；不做"型号差不多"的推断 |
| 器件有记录但 `symbolName` 为空 | 两颗 LDO 的 `symbolName` 是空串，一度被读成"库里没有符号" | **字段缺失 ≠ 能力缺失**（2026-12-10 更正，见 [11 §1](11-LDO落图方案.md)）：`easyeda lib device get --uuid <deviceUuid>` 的 `association.symbolUuid` 只读可取得，符号存在。v0.14 没落图的真实原因是引脚归属与网络规划未做，不是缺符号 |

## 6. 实操坑（来自 easyeda-agent 的现场经验）

| 坑 | 处理 |
|---|---|
| 多窗口同时连接 → 命令歧义 | 关多余窗口；或 `--project`/`--window` 显式指定 |
| 连接器版本落后 → 缺 handler | `daemon health` 看 `connectorVersionOk`；导入 GitHub Release 的 `.eext` |
| 未开「允许外部交互」 | 设置里打开，否则 WS 连不上 |
| 手摆件后想用 `autolayout --apply` | 页面一旦有 wire/flag 就拒绝；改用 `zone-arrange`/`layout-edit` |
| 标签重叠 | `layout-lint` 看不见；要 `clusters --strict` + `destagger` |
| `sch list --all-pages` 漏未打开页 | 位号避让把 R1/C1/U1 当空闲，平台保存时改名 → playbook verify 报 floating | 逐页 `sch list --page` 取并集；落图后仍以对账为准 |
| 平台仿真 API 是 @beta | 先走自己的 `sch netlist --type spice` |

## 7. 落图（v0.4 已实现）

闭环由两段组成，中间是一份可审计的文件，不是一个黑盒命令：

```
求解结果 ──> 设计网表(design.json) ──> playbook.json ──> sch apply ──> sch read/check ──> 对账
                │                                                                        │
                └──────────────── 同源核对：deck 里的数 ≡ 设计里的数 ────────────────────┘
```

| 环节 | 谁做 | 产物 |
|---|---|---|
| 设计网表 | `trace layout`（rc_lpf / divider / sallen_key） | `out/layout/<名>/plan.json`（求解结果/器件/网络/板外边界/位号避让） |
| playbook | 同上（纯函数） | `playbook.json`（guard → place → connect → save → verify） |
| 执行 | `easyeda sch apply` | checkpoint + 每步 geometryGuard |
| 对账 | `trace reconcile --plan` | 8 条判据 + 差异列表 + 报告节 |

```bash
# 只出计划，不写画布（默认）
bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page RC_LPF_S3 --report s3_rc

# 分压：两颗电阻都要绑定真实料，值原样使用
bin/trace layout --topo divider --vin 5 --vout 3.4 --rl 1M \
    --r1-part C23162 --r2-part C25804 --page <空页> --apply --report s3_div

# Sallen-Key：5 器件 / 6 网络（四颗无源件 + 运放芯片库条目）
bin/trace layout --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M \
    --vout-pk 1 --r1-part C23008 --r2-part C23008 \
    --c1-part C84723 --c2-part C1613 --opamp-part C398358 \
    --page <空页> --apply --report sk_s5

# LDO：4 器件 / 3 网络 / 13 引脚；CIN 落图必填、CBYP 可选（都不进稳定性判据）
bin/trace layout --topo ldo_stability --part C2867572 --vin 5 --iout 0.5 --ta 25 \
    --cout-part C15850 --cin-part C15849 --cbyp-part C1525 \
    --page <空页> --apply --report ldo_s6

# 写画布 + 立刻回读对账（写后必须回读）
bin/trace layout ... --page RC_LPF_S3 --apply --report s3_rc

# 之后随时可重核对（不重新求解，用计划里的设计网表）
bin/trace reconcile --plan out/layout/s3_rc/plan.json
```

四条实现上的硬规则：

1. **板外边界显式化**：Rs（源阻抗）、Rl（负载）、Vin（激励）进 deck 不落图，
   报告里单列。它们不是"忘了画"，是假设。LDO 没有板外边界（三张网络都在板上），
   也没有 deck——它的同源核对是**值 + 引脚映射**（见 §7.1）。
2. **位号先分配再落**：平台在项目内位号冲突时会自动改名（实测 R1→R2）。
   落图前读全项目位号、避让、写进报告，否则设计网表与画布永远差一位。
3. **回读要验页**：`sch read` 的 `context.documentUuid` 必须等于目标页；
   不一致重试一次，仍不一致报错（退出码 3）。串页的 `ok:true` 是最危险的返回。
4. **版式不冒充电气**：`sch check` 的电气类计数（悬空/几何-网表/多网线/交叉/压脚）
   进判据；marker-overlap、titleblock 只进"版式提示"。

连接方式：每条网络用同名 flag（`net_port_in` / `net_port_out` / `ground`，
电源轨用 `power`），电气等价性由官方制造网表背书（`pin_net` 直接读它）。
逐条导线的视觉路由属阶段 4，不自研排布——版式优化用 `layout-lint` / `destagger` /
`autoconnect`。LDO 落完首轮有 10 处 marker 重叠（13 个标记挤在 7 脚符号旁），
`sch destagger --apply --max-rounds 3` 降到 5；版式只进提示，不进电气判据（ADR-014）。

### 7.0 落图后的版式整理（v0.16.1）

`layout --apply` 落完先跑 `sch destagger --apply --json`（换方向/桩长，逐轮
`sch check` 复验、电气恶化整批回滚），再回读对账。整理结果写进 `plan`/报告
（`overlapsBefore` / `overlapsAfter` / `rounds`）。

实测（`LDO_S6`）：旧几何首轮 **10** 处 marker-overlap、跑 5 轮只到 4；
把两颗水平电容抬到 U 上方、CBYP 放 U 下方后首轮 **3** 处、2 轮收敛到 **0**。
destagger 在旧几何上失败过一次（把标记挪到碰外网导线的位置，回滚没恢复干净，
出现 GND/VOUT wire-bridge）——所以工具层加了一道：整理后复核
`reconcile.GEOMETRY_BLOCKING`，任何电气项非 0 就**清页 + 按同一份 playbook 重落**
（位号固定在 playbook 里，重落不换名）。版式可以留到下一轮，短路不行。

### 7.1 无 deck 的拓扑：LDO（v0.15）

LDO 没有 AC/瞬态网表，所以 `assert_deck_matches` 这条"仿的 ≡ 落的"证明不适用。
换成 `design.assert_values_match()` 三条：

| 检查 | 防的错误 |
|---|---|
| `COUT` 数值 ≡ 判定用的那颗（`result["cout_uf"]`） | 落一颗、判另一颗 |
| `CIN`/`CBYP` 数值 ≡ 参数表**当前**记录 | 手改设计网表 / 计划里的旧料 |
| `U` 的 MPN、脚数、引脚集合、vout ≡ 芯片库条目 | 漏脚（EP/第二个 GND）或换错档位 |

`Part.model="ldo"` 是显式声明"这个器件没有 deck 表示"：`assert_deck_matches`
遇到它直接抛错，不允许因为"没有数值可比"就默认同源。证明不了的部分
（没有网表对拍）写进报告，而不是把这一节删掉。

落图前还会用 `lib by-lcsc` 复核 `deviceUuid`：与芯片库不一致就拒绝，
因为引脚映射是"当时导出过的"，symbol 换脚后旧映射不再可信（与 SK 同一条，ADR-026）。

> v0.6 的"画布 deck"补上了另一条路：读 `sch connectivity` 与器件 Value，
> 生成"画布上实际是什么"的 SPICE 网表，再与模型 deck 做结构同构核对。
> 平台导出仍然不可用，但"仿的"与"落的"已经不是两份互不相干的数据：
> 模型 deck 管"该是什么"，画布 deck 管"实际是什么"，同构即一致。
>
> 已知边界：加 `--bias-v` 时画布 deck 不参与——画布存的是标称值，
> 偏压是工作点修正；两者混用会把"修正"藏进"事实"里，所以直接拒绝。
