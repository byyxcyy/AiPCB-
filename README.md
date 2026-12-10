# AiPCB

给嘉立创 EDA 专业版加一层「**指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账**」的闭环。
数值全部由求解器产出，语言模型只负责问需求、选拓扑、解释结果、调用工具。

## 目录

| 路径 | 内容 |
|---|---|
| `aiPcb设计/` | 设计文档：总体架构、模型与判据、拓扑库、参数表、工具链、路线图、ADR |
| `eda-design/` | 可运行实现：求解器 + 容差/Monte Carlo + ngspice 对拍 + 落图对账 + 可审计报告 + 本地服务 + `.eext` 面板 |

## 现在做到哪了

- **阶段 0/1**：RC 低通与电阻分压求解；21 条真实料参数表（容差覆盖 81%，有容差语义的 17/17）；
  9 只电容的偏压曲线 8 只入库（厂商结构化数值，双源逐点比对）
- **阶段 2**：ngspice 对拍（AC / 瞬态 / 直流工作点），9 条判据
- **阶段 3**：设计网表 → playbook → `sch apply` → 回读对账，8 条判据；rc_lpf 与分压都在真实画布跑通
- **v0.6 补缺口**：偏压工作点接入求解（显式 `--bias-v`）、参数表容差分布（截断正态）、
  分压真实料绑定（`--r1-part/--r2-part`）、画布 connectivity → SPICE deck（平台 SPICE 导出实测不可用）
- **v0.7 面板**：`/panel/` 三栏 iframe（余量榜 / 曲线 / 候选 / 溯源），常驻 WS；
  改一个值 43–50 ms 更新（含 180 ms 去抖）
- **v0.9 `.eext`**：面板内联进最小扩展（同源，绕开宿主不绘制跨源 iframe），
  浮窗 + 版本门禁 + 只读通道；`./bin/eda-design eext` 生成确定性包；202 个测试通过
- **下一步**：拓扑扩充（Sallen-Key / LDO 稳定性 / LED / ADC 分压）

详见 [设计文档入口](aiPcb设计/README.md) 与 [路线图](aiPcb设计/08-路线图.md)。

## 快速开始

```bash
cd eda-design
./bin/eda-design doctor
./bin/eda-design solve  --topo rc_lpf --fc 1k --rs 100 --rl 1M
./bin/eda-design xcheck --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo

# 偏压工作点（查表乘子，需绑定电容料号；缺曲线直接报错）
./bin/eda-design simulate --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C19702 --bias-v 5 --mc 300 --report bias_demo

# 偏压曲线（厂商数值 → C/C0）
./bin/eda-design params bias C19702 --voltage 5

# 从画布 connectivity 生成 deck，并与模型 deck 结构核对
./bin/eda-design deck --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名>
./bin/eda-design xcheck --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --from-canvas

# 落图与对账（需要 EasyEDA 开着 + easyeda daemon 就绪）
./bin/eda-design layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --apply --report s3_rc
./bin/eda-design layout --topo divider --vin 5 --vout 3.4 --rl 1M \
    --r1-part C23162 --r2-part C25804 --page <页名> --apply --report s3_div
./bin/eda-design reconcile --plan out/layout/s3_rc/plan.json

# iframe 面板（阶段 4）
./bin/eda-design panel                     # 面板地址
./bin/eda-design panel --bench             # 延迟实测（p50/p95）

# 打包 EasyEDA 扩展（导入一次；浮窗 + 版本门禁）
./bin/eda-design eext

# 起服务（前台阻塞；扩展打开面板时要有它在跑）
./bin/eda-design panel --serve --port 8765
```

需要 ngspice 时（无需 root）：

```bash
cd eda-design
tools/fetch_ngspice.sh
```

依赖：Python 3.10+；画图需要 Pillow。求解与对拍本身只用标准库。

## 三条不能破的约定

1. **写画布只有一个入口**：`easyeda` CLI；面板与服务只发意图。
2. **参数 unknown ≠ 0**：缺容差就不参与容差分析，缺条件就标不可比。
3. **模型有有效域**：超出频率/阻抗/电压范围必须报错或降级，不能默认可信。

## 许可证

[MIT](LICENSE) © 2026 byyxcyy

代码、设计文档与参数表按同一许可发布。引用器件手册的数据在参数表 `source` 字段里
标注了出处；手册本身不随本仓库分发。
