# aiPcb 设计 —— 主入口（锚点层）

> 只用一屏回答两件事：**做到哪了**、**从哪开始**。细节全在下方文档地图里，本文件不重复。

## 一句话定位

给嘉立创 EDA 专业版加一层「**指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账**」的闭环：
数值全部由求解器产出，语言模型只负责问需求、选拓扑、解释结果、调用工具。

## 现在做到哪了（2026-12-10 · v0.4）

| 能力 | 状态 | 位置 |
|---|---|---|
| 求解骨架（RC 低通、电阻分压） | ✅ 可跑，88 个测试通过 | [实施记录（v0.1→v0.4）](07-实施记录-v0.1.md) |
| E12/E24/E96 取整 + 无解诊断 | ✅ | 同上 |
| 含源/负载阻抗的真实 fc 与增益 | ✅ | [模型与判据](02-模型与判据.md) |
| 容差包络 + Monte Carlo + 曲线 PNG | ✅ | 同上 |
| 可审计报告（结果/判据/假设/未覆盖项） | ✅ | 同上 |
| 参数表审计 / 溯源 / 偏压查询 | ✅ `params audit/list/show/bias` | [参数表与数据](04-参数表与数据.md) |
| 绑定真实料（`--r-part/--c-part`） | ✅ 值+容差+出处进报告 | [实施记录](07-实施记录-v0.1.md) |
| 本地 HTTP 服务（/health /solve /simulate /xcheck） | ✅ 已联调 | [工具链与 EDA 协同](05-工具链与EDA协同.md) |
| 参数表（带条件/容差/来源） | ✅ 21 条，容差 81%（有容差语义的 17/17） | [参数表与数据](04-参数表与数据.md) |
| 偏压曲线（5 只 ≥1uF 电容） | 🟡 结构就绪，数据待采集 | [参数表与数据](04-参数表与数据.md) |
| ngspice 通路（AC / 瞬态，线性拓扑） | ✅ 解析 vs SPICE 对拍 9 条判据；含 ESL 振铃演示 | [实施记录](07-实施记录-v0.1.md) |
| ngspice 非线性/开关（二极管/MOS） | ⬜ 需先扩拓扑库 | [仿真与浮窗](06-仿真与浮窗.md) |
| 结果 → `sch apply` 落图 + 回读对账 | ✅ 8 条判据；真实画布验证 | [实施记录（v0.4）](07-实施记录-v0.1.md) |
| 设计网表 / 板外边界（Rs、Rl、Vin）显式化 | ✅ deck 与设计逐项同源 | [工具链与 EDA 协同](05-工具链与EDA协同.md) |
| 位号避让 / 防串页回读 / 电气-版式分开判 | ✅ | 同上 |
| EDA 内 iframe 面板（余量榜/曲线） | ⬜ | [仿真与浮窗](06-仿真与浮窗.md) |
| 拓扑扩充（Sallen-Key/LDO 稳定性/LED/ADC 分压） | ⬜ | [模块与拓扑库](03-模块与拓扑库.md) |

## 从哪开始（下一步只做一件）

**阶段 3（落图与对账）已完成**：设计网表 → playbook → `sch apply` → 回读 8 条判据，
在真实 EasyEDA 画布上跑通；故意接错一根引脚，对账能准确报出并退出码 2。
下一步进入**阶段 4：iframe 面板**（余量榜 / 曲线 / 候选替换 / 溯源）。

并行补的只有一个数据洞：5 只 ≥1uF X5R 电容的**偏压曲线**（手册只有通用示例曲线，不能冒充）。
在曲线补上之前，报告会显式写“偏压降容未评估”，不会把未知当 0/1。理由见 [路线图](08-路线图.md)。

## 5 分钟上手（现有代码）

```bash
cd ~/PCB/test/eda-design
./bin/eda-design doctor
./bin/eda-design solve   --topo rc_lpf --fc 1k --rs 1k --rl 10k
./bin/eda-design solve   --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M
./bin/eda-design simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M --mc 300 --report demo
./bin/eda-design params audit
./bin/eda-design simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --mc 300 --report bom_check
./bin/eda-design xcheck  --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo
./bin/eda-design xcheck  --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M
./bin/eda-design serve   --port 8765

# 阶段 3：落图与对账（需要 EasyEDA 开着 + daemon 就绪；默认只出计划不写画布）
./bin/eda-design layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page RC_LPF_S3 --report s3_rc
./bin/eda-design layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page RC_LPF_S3 --apply --report s3_rc   # 加 --apply 才写
./bin/eda-design reconcile --plan out/layout/s3_rc/plan.json   # 随时重核对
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
| [07-实施记录-v0.1](07-实施记录-v0.1.md) | v0.2 参数表、v0.3 ngspice 对拍、v0.4 落图对账；真实输出、判据、已知限制 | 交接/复现 |
| [08-路线图](08-路线图.md) | 阶段划分、验收标准、优先级与风险 | 排期 |
| [09-决策记录](09-决策记录.md) | 10 条关键决策的背景/决定/后果 | 想改方向时 |
| [10-背景与经验](10-背景与经验.md) | 技能/工具/数据的区别、踩过的坑、与 easyeda-agent 的分工 | 新人接手时 |

## 三条不能破的约定

1. **写画布只有一个入口**：`easyeda` CLI；面板与服务只发意图。
2. **参数 unknown ≠ 0**：缺容差就不参与容差分析，缺条件就标不可比。
3. **模型有有效域**：超出频率/阻抗/电压范围必须报错或降级，不能默认可信。
