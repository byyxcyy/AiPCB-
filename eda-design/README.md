# eda-design

原理图设计求解器：**指标 → 数学模型 → 元件值 → 仿真曲线 → 可审计报告**。
数值全部来自求解器，不由语言模型估算；EDA 读写走 `easyeda` CLI 单一入口。

## 现在的形态（v0.4，可跑）

```
eda-design/
├─ bin/eda-design            启动器（纯 PYTHONPATH，无需安装）
├─ tools/fetch_ngspice.sh    解包 ngspice 到 .tools/（不需要 root）
├─ data/
│  ├─ topologies/*.json      拓扑契约：端口/变量/模型/有效域/已知问题/成熟度
│  └─ params/params.json     参数表：21 个常用料，值/条件/容差/来源/日期
├─ service/eda_design/
│  ├─ units.py               1k / 4k7 / 100n / 2.2u 解析与格式化
│  ├─ series.py              E12/E24/E96 取整与候选枚举
│  ├─ params.py              参数表：校验、溯源、条件可比、偏压曲线、审计
│  ├─ topologies/            每个拓扑一个求解器（纯函数）
│  ├─ simulate.py            AC 扫频 + 容差包络 + Monte Carlo + PNG
│  ├─ netlist.py             求解结果 → SPICE deck + 元件值读回核对
│  ├─ spice.py               ngspice 定位/批处理/ASCII rawfile 解析
│  ├─ xcheck.py              解析法 vs ngspice 对拍（AC/瞬态/工作点）
│  ├─ design.py              设计网表：板内器件 / 板外边界 / 网络类型
│  ├─ playbook.py            设计网表 → sch apply playbook（纯函数，可复现）
│  ├─ canvas.py              easyeda CLI 薄封装（防串页、工具失败≠通过）
│  ├─ reconcile.py           落图对账：8 条判据，画布 vs 设计网表
│  ├─ report.py              设计报告（每数字带公式/来源/对拍/对账结论）
│  ├─ server.py              本地 HTTP（/health /solve /simulate /xcheck）
│  └─ cli.py                 solve / simulate / xcheck / layout / reconcile / params / doctor / serve
└─ service/tests/            回归测试（88 个；无 ngspice/EDA 时相关集成测试自动跳过）
```

## 命令

```bash
bin/eda-design doctor

# 反解元件值（含源/负载阻抗，不用理想化模型）
bin/eda-design solve --topo rc_lpf --fc 1k --rs 1k --rl 10k
bin/eda-design solve --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 10k

# 绑定真实料号：值原样使用，容差从参数表取，报告里写明出处
bin/eda-design solve --topo rc_lpf --fc 1k --rs 100 --rl 1M --r-part C21190
bin/eda-design simulate --topo rc_lpf --fc 1k --rs 100 --rl 1M \
  --r-part C21190 --c-part C14663 --mc 300 --report bom_check

# 参数表：列表 / 单条溯源 / 覆盖率审计 / 偏压保持率
bin/eda-design params list --unknown
bin/eda-design params show C21190
bin/eda-design params audit          # 覆盖率 <80% 或来源缺失 → 退出码 1
bin/eda-design params bias C15850 --voltage 3.3

# AC 扫频 + 容差带 + Monte Carlo + 图
bin/eda-design simulate --topo rc_lpf --fc 1k --rs 1k --rl 10k \
  --fmin 10 --fmax 1M --points 61 --mc 200 --report rc_lpf

# 起服务（给 iframe 面板 / 外部工具）
bin/eda-design serve --port 8765
curl -s localhost:8765/health
curl -s -X POST localhost:8765/solve -d '{"topo":"rc_lpf","fc":"1k","rs":"1k","rl":"10k"}'

# 解析法 vs ngspice 对拍（阶段 2）：AC + 工作点 + 阶跃瞬态
tools/fetch_ngspice.sh        # 首次：解包 ngspice 到 .tools/（不需要 root）
bin/eda-design xcheck --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo
bin/eda-design xcheck --topo divider --vin 5 --vout 3.3 --i-ma 1 --rl 1M
# 二阶振铃演示（附加串联 ESL；不改解析模型，只把 L 同时放进两路）
bin/eda-design xcheck --topo rc_lpf --fc 10k --rs 10 --rl 1M \
  --r-min 10 --r-max 20 --esl 2m

# 落图与对账（阶段 3）：需要 EasyEDA 开着 + easyeda daemon 就绪
#   默认只出计划与 playbook，不写画布；--apply 才写，写完立刻回读对账
bin/eda-design layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
  --r-part C21190 --c-part C14663 --page RC_LPF_S3 --report s3_rc
bin/eda-design layout ... --page RC_LPF_S3 --apply --report s3_rc
bin/eda-design reconcile --plan out/layout/s3_rc/plan.json   # 随时重核对
```

## 已实现的判据（不是建议，是会报错的）

| 判据 | 行为 |
|---|---|
| 负载 `Rl < 10(Rs+R)` | `warn`：直流增益与 fc 被拉偏，并给出实际增益 |
| 源阻抗 `Rs > R/10` | `warn`：源阻抗参与决定 fc |
| 标称取整后 fc 偏移 >10% | `warn` |
| 参数范围内无解 | `infeasible` + 说清卡在哪个范围（需要多大 R/C） |
| 分压负载电流 >10% 分压电流 | `warn`：R2 被旁路 |
| 参数表缺容差 | `known=false`，不参与容差分析（`--r-part`/`--c-part` 时报错，不猜） |
| 绑定真实料后 fc 偏离目标 >2% | `warn`：R/C 不是自由变量，需换料或改指标 |
| 电容缺偏压曲线 | 报告写“偏压降容未评估”，`params bias` 返回“不可评估”，不当作 1.0 |
| 解析 vs SPICE 通带偏差 >5% / dB >0.5 / 相位 >2° | `mismatch`，退出码 2 |
| 解析 vs SPICE fc / 增益 / 上升时间 / 波形 >5% | `mismatch`；网表元件值先读回核对 |
| ngspice 缺失或运行失败 | 退出码 3，报告不出现 `match`（工具不可用 ≠ 一致） |
| 画布器件集合 / LCSC / Value / 引脚号与设计不符 | `mismatch`，退出码 2，逐条列出差异 |
| 引脚网络、网络成员与设计不符 | 同上；差异精确到 `R2.2: 画布 OUT_TYPO / 设计 OUT` |
| 悬空引脚 ≠ 0 | `mismatch`（`pit_net` 之外的单列判据） |
| `sch check` 电气类计数非 0 | `mismatch`；marker-overlap 等版式项只提示，不判失败 |
| 回读文档 ≠ 目标页 / 无料号 / 工具失败 | 退出码 3 或 2，**不写成通过** |

## 与 EDA 的接线（v0.4 已打通落图→对账）

```
求解结果 ──> 设计网表(plan.json) ──> playbook.json ──> easyeda sch apply ──> sch read/check ──> 8 条判据
     │                                                                                          │
     └────────── assert_deck_matches：deck 里的 R/C/Rs/Rl ≡ 设计网表（同一组数）────────────────┘
```

- 板外边界（Rs 源阻抗、Rl 负载、Vin 激励）进 deck 不落图，报告单列；
- 位号落图前分配（避让项目其他页），避免平台自动改名；
- 回读校验 `context.documentUuid`，防串页；
- 写画布只有 `easyeda` 一条路，本仓库不直接调 `eda.*`，也不自己写坐标。

## 路线

- [x] v0.1 RC 低通 + 分压：反解、取整、有效域、容差、MC、报告
- [x] v0.2 参数表 21 条真实料：容差/条件/来源/日期/审计；`--r-part`/`--c-part` 绑定与溯源
- [x] v0.3 阶段 2：ngspice 通路 + 解析对拍（AC/瞬态/工作点，9 条判据，含 ESL 振铃）
- [ ] 偏压曲线采集（当前 5 只 ≥1uF 电容缺曲线，已在审计中显式列为缺口）
- [ ] 分压落图（`--r1-part/--r2-part` 绑定）；导线级路由（当前用网络标签连接）
- [ ] `easyeda sch netlist --type spice` 真实导出接入（与落图共用同一份网表）
- [ ] 非线性/开关拓扑（二极管、MOS、LDO）——扩库后复用同一套对拍
- [ ] iframe 面板：余量榜 + 曲线 + 候选替换
- [x] v0.4 阶段 3：设计网表 → playbook → `sch apply` → 回读对账（8 条判据，88 测试）
- [ ] 拓扑扩展：Sallen-Key / LDO 稳定性 / LED 限流 / 分压 ADC 版

## 许可

MIT，见仓库根目录 [LICENSE](../LICENSE)。
