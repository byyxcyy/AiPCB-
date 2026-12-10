# aiPcb 设计 —— 主入口（锚点层）

> 只用一屏回答两件事：**做到哪了**、**从哪开始**。细节全在下方文档地图里，本文件不重复。

## 一句话定位

给嘉立创 EDA 专业版加一层「**指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账**」的闭环：
数值全部由求解器产出，语言模型只负责问需求、选拓扑、解释结果、调用工具。

## 现在做到哪了（2026-12-10 · v0.13）

| 能力 | 状态 | 位置 |
|---|---|---|
| 求解骨架（RC 低通、电阻分压、Sallen-Key） | ✅ 可跑，274 个测试通过 | [实施记录（v0.1→v0.13）](07-实施记录-v0.1.md) |
| E12/E24/E96 取整 + 无解诊断 | ✅ | 同上 |
| 含源/负载阻抗的真实 fc 与增益 | ✅ | [模型与判据](02-模型与判据.md) |
| 容差包络 + Monte Carlo + 曲线 PNG | ✅ | 同上 |
| 可审计报告（结果/判据/假设/未覆盖项） | ✅ | 同上 |
| 参数表审计 / 溯源 / 偏压查询 | ✅ `params audit/list/show/bias` | [参数表与数据](04-参数表与数据.md) |
| 绑定真实料（`--r-part/--c-part`） | ✅ 值+容差+出处进报告 | [实施记录](07-实施记录-v0.1.md) |
| 本地 HTTP 服务（/health /solve /simulate /xcheck） | ✅ 已联调 | [工具链与 EDA 协同](05-工具链与EDA协同.md) |
| 参数表（带条件/容差/分布/来源） | ✅ 24 条，容差 83.3%（有语义 20/20），20 条声明分布 | [参数表与数据](04-参数表与数据.md) |
| 偏压曲线采集工具 | ✅ `tools/fetch_dc_bias.py`（规格核对 + 双源比对 + 坐标校验） | 同上 |
| 偏压曲线（11 只电容） | ✅ 10 只入库（厂商结构化数值，双源比对）；缺 1 只（C14663） | [参数表与数据](04-参数表与数据.md) |
| ngspice 通路（AC / 瞬态，线性拓扑） | ✅ 解析 vs SPICE 对拍 9 条判据；含 ESL 振铃演示 | [实施记录](07-实施记录-v0.1.md) |
| ngspice 非线性/开关（二极管/MOS） | ⬜ 需先扩拓扑库 | [仿真与浮窗](06-仿真与浮窗.md) |
| 平台 `sch netlist --type spice` 导出 | ⚠️ 实测仍返回 no file；已用画布 deck 替代 | [实施记录 v0.6](07-实施记录-v0.1.md) |
| 结果 → `sch apply` 落图 + 回读对账 | ✅ 8 条判据；rc_lpf / divider / sallen_key 真实画布验证 | [实施记录（v0.4/v0.6/v0.11）](07-实施记录-v0.1.md) |
| 偏压乘子接入求解（显式工作点 + 温度校验） | ✅ `--bias-v`；缺曲线/超范围/温度不符即报错 | [模型与判据](02-模型与判据.md) |
| 容差分布（参数表声明，截断正态） | ✅ MC 不再默认均匀 | [参数表与数据](04-参数表与数据.md) |
| 画布 connectivity → SPICE deck | ✅ 结构同构核对；`xcheck --from-canvas` | [工具链与 EDA 协同](05-工具链与EDA协同.md) |
| 设计网表 / 板外边界（Rs、Rl、Vin）显式化 | ✅ deck 与设计逐项同源 | [工具链与 EDA 协同](05-工具链与EDA协同.md) |
| 位号避让 / 防串页回读 / 电气-版式分开判 | ✅ | 同上 |
| iframe 面板：余量榜/曲线/候选/溯源 | ✅ `/panel/` + WS，43–50ms 更新 | [仿真与浮窗](06-仿真与浮窗.md) |
| 候选替换（只选真实料，不编价差） | ✅ 点一下换料重算 | 同上 |
| 面板打包成 `.eext` | ✅ `bin/trace eext`：面板内嵌（同源）+ 版本门禁 + 只读白名单 + 确定性 zip | [实施记录 v0.9](07-实施记录-v0.1.md) |
| Sallen-Key 二阶低通（求解/仿真/对拍） | ✅ `--topo sallen_key --q`；E96 阻 × E12 容反解，16 角包络 + fc/Q 双分布 | [实施记录 v0.10](07-实施记录-v0.1.md) |
| Sallen-Key 落图与对账（5 器件 / 6 网络 / 真实运放） | ✅ 8 条判据全过（pin_net 13/13）；四元件绑定 + 运放芯片库 + 逐颗容差 | [实施记录 v0.11](07-实施记录-v0.1.md) |
| `requirements` 通路（运放规格要求） | ✅ GBW/SR/Iout 带条件输出；缺 `--vout-pk` 标未评估；`--opamp-part` 用芯片库规格自动核对，`--opamp-*` 可覆盖 | [模型与判据](02-模型与判据.md) |
| 芯片库（厂商相关） | ✅ 首条：TLV9061IDBVR（库身份 + 角色→引脚号映射 + 库规格 + 来源） | [模块与拓扑库](03-模块与拓扑库.md) |
| Sallen-Key 面板接入 | ✅ 三栏扩到 5 器件：四元件+运放、fc/Q 双分布、运放 GBW/SR/Iout 余量、Q 门槛候选 | [实施记录 v0.12](07-实施记录-v0.1.md) |
| 产品更名 + 发布物入库 | ✅ 产品名 **Trace**（原 eda-design）；`releases/trace-panel-0.13.0.eext` + SHA256SUMS 随仓库推送；`bin/eda-design` shim 到 v1.0 | [实施记录 v0.13](07-实施记录-v0.1.md) |
| 拓扑扩充（LDO 稳定性/LED/ADC 分压） | ⬜ | [模块与拓扑库](03-模块与拓扑库.md) |

## 从哪开始（下一步只做一件）

**v0.12 完成 Sallen-Key 面板接入，v0.13 把产品正式定名 Trace**：面板第三个标签页，
输入是 fc / Q / Rs / Rl / Vout_pk + 四颗无源件 + 运放（芯片库）；中间是 16 角包络 +
四颗独立 MC，fc 与 f0 两条标线；右边是 10 条余量（含运放 GBW/SR/Iout 的"实测 / 要求"
与 fc、Q 两条容差带）、Q 门槛候选与逐器件溯源。默认值就是 v0.11 落到真实画布的那组料；
`panel --topo sallen_key --bench` 实测 p50 9.2ms。

更名不是换皮：`bin/trace`、Python 包 `tracelab`、`/health` 的 `service=trace`、
扩展包 `trace-panel-0.13.0.eext` 一起改；扩展 uuid 不变，所以重装是替换同一个菜单项。
`bin/eda-design` 留了一个 shim（提示后转发），v1.0 移除；旧环境变量
`EDA_DESIGN_*` 仍被读取。扩展包现在进 `releases/`，clone 下来直接可装。274 个测试通过。
细节与真实输出见 [实施记录 v0.13](07-实施记录-v0.1.md)。

下一步只做一件：**LDO 稳定性（ESR 窗口）**。SK 面板已经把"多器件拓扑怎么进面板"
这条路走通（逐颗容差、独立第二指标、器件规格余量）；LDO 需要新的数据
（ESR 随温度/频率、θja 条件）与新的判据（环路稳定窗口、结温、压差），
正好检验参数表的"条件"字段是不是真的够用。之后才是 LED / ADC 分压与画布事件联动。
（运放非理想性仍只在 requirements 里，不进仿真；VCC 只落图不入模型。）

~~并行补的数据洞~~（已完成）：偏压曲线。11 只电容里 **10 只**从厂商页面的结构化数据取到
（不是照图描点），唯一缺口 C14663 是跨厂商料，显式保留。
v0.6 起曲线按**显式工作点**乘进求解器（`--bias-v`）：缺曲线/超范围/温度不符即报错，
BOM 仍显示标称值；理由与边界见 ADR-017。C14663 没有曲线，因此不能做偏压评估。

## 5 分钟上手（现有代码）

```bash
cd ~/PCB/test/trace
./bin/trace doctor
./bin/trace solve   --topo rc_lpf --fc 1k --rs 1k --rl 10k
./bin/trace solve   --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M
# Sallen-Key：四颗无源件 + 运放都绑真实料（芯片库 C398358 TLV9061IDBVR）
./bin/trace solve   --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M \
    --vout-pk 1 --r1-part C23008 --r2-part C23008 --c1-part C84723 --c2-part C1613 \
    --opamp-part C398358
./bin/trace simulate --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M \
    --vout-pk 1 --mc 300 --points 81 --report sk_demo
./bin/trace xcheck  --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M --report sk_x
./bin/trace simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M --mc 300 --report demo
./bin/trace params audit
./bin/trace params bias C19702 --voltage 5      # 10µF/10V 在 5V 下只剩 28.3%
python3 tools/fetch_dc_bias.py --refresh             # 重取偏压曲线（dry-run，加 --apply 才写）
./bin/trace simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --mc 300 --report bom_check
./bin/trace xcheck  --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo
./bin/trace xcheck  --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M
./bin/trace simulate --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C19702 --bias-v 5 --mc 300 --report bias_demo
./bin/trace deck    --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名>     # 画布 deck vs 模型 deck
./bin/trace xcheck  --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --from-canvas
./bin/trace serve   --port 8765
./bin/trace panel                     # 面板 URL + 宿主片段
./bin/trace panel --topo sallen_key   # 直接打开 SK 标签页
./bin/trace panel --bench             # 延迟实测（p50/p95）
./bin/trace panel --serve --port 8765 # 起服务
./bin/trace eext                      # 构建扩展包（releases/ 里是发布物）

# 阶段 3：落图与对账（需要 EasyEDA 开着 + daemon 就绪；默认只出计划不写画布）
./bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page RC_LPF_S3 --report s3_rc
./bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page RC_LPF_S3 --apply --report s3_rc   # 加 --apply 才写
./bin/trace layout --topo divider --vin 5 --vout 3.4 --rl 1M \
    --r1-part C23162 --r2-part C25804 --page <空页> --apply --report s3_div
# Sallen-Key（5 器件 / 6 网络）：四颗无源件 + 运放，默认只出计划
./bin/trace layout --topo sallen_key --fc 1k --q 0.707 --rs 100 --rl 1M \
    --vout-pk 1 --r1-part C23008 --r2-part C23008 --c1-part C84723 --c2-part C1613 \
    --opamp-part C398358 --page <空页> --report sk_s5
./bin/trace reconcile --plan out/layout/s3_rc/plan.json   # 随时重核对
```

## 文档地图

| 文件 | 讲什么 | 什么时候读 |
|---|---|---|
| [01-总体架构](01-总体架构.md) | 五层分层、四件套部署、接口契约、单一写入口 | 动手改架构前 |
| [02-模型与判据](02-模型与判据.md) | 有效域、器件规格接口、判据清单、容差与角分析、偏好带 | 写/改求解器与判据时 |
| [03-模块与拓扑库](03-模块与拓扑库.md) | 拓扑库 vs 芯片库、三件套 schema、覆盖矩阵、组合策略 | 扩库、选型逻辑 |
| [04-参数表与数据](04-参数表与数据.md) | 参数 schema、unknown 策略、曲线存法、维护流水线 | 接手册/嘉立创数据 |
| [05-工具链与EDA协同](05-工具链与EDA协同.md) | easyeda CLI/连接器/事件 API、读写契约、面板通道 | 接 EDA、写落图 |
| [06-仿真与浮窗](06-仿真与浮窗.md) | 三条仿真路径、面板信息设计、性能与降级 | 做面板与仿真 |
| [07-实施记录-v0.1](07-实施记录-v0.1.md) | v0.2 参数表、v0.3 ngspice 对拍、v0.4 落图对账、v0.5 偏压曲线、v0.6 补缺口、v0.7 面板、v0.8/v0.9 .eext、v0.10 Sallen-Key + requirements、v0.11 SK 落图与对账、v0.12 SK 面板、v0.13 更名与发布物；真实输出、判据、已知限制 | 交接/复现 |
| [08-路线图](08-路线图.md) | 阶段划分、验收标准、优先级与风险 | 排期 |
| [09-决策记录](09-决策记录.md) | 29 条关键决策的背景/决定/后果 | 想改方向时 |
| [10-背景与经验](10-背景与经验.md) | 技能/工具/数据的区别、踩过的坑、与 easyeda-agent 的分工 | 新人接手时 |

## 三条不能破的约定

1. **写画布只有一个入口**：`easyeda` CLI；面板与服务只发意图。
2. **参数 unknown ≠ 0**：缺容差就不参与容差分析，缺条件就标不可比。
3. **模型有有效域**：超出频率/阻抗/电压范围必须报错或降级，不能默认可信。
