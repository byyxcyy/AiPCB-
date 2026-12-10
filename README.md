# AiPCB

给嘉立创 EDA 专业版加一层「**指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账**」的闭环。
数值全部由求解器产出，语言模型只负责问需求、选拓扑、解释结果、调用工具。

## 目录

| 路径 | 内容 |
|---|---|
| `aiPcb设计/` | 设计文档：总体架构、模型与判据、拓扑库、参数表、工具链、路线图、ADR |
| `eda-design/` | 可运行实现：求解器 + 容差/Monte Carlo + ngspice 对拍 + 落图对账 + 可审计报告 + 本地服务 |

## 现在做到哪了

- **阶段 0/1**：RC 低通与电阻分压求解；21 条真实料参数表（容差覆盖 81%，有容差语义的 17/17）
- **阶段 2**：ngspice 对拍（AC / 瞬态 / 直流工作点），9 条判据
- **阶段 3**：设计网表 → playbook → `sch apply` → 回读对账，8 条判据；88 个测试通过
- **下一步**：阶段 4 iframe 面板（余量榜 / 曲线 / 候选替换）

详见 [设计文档入口](aiPcb设计/README.md) 与 [路线图](aiPcb设计/08-路线图.md)。

## 快速开始

```bash
cd eda-design
./bin/eda-design doctor
./bin/eda-design solve  --topo rc_lpf --fc 1k --rs 100 --rl 1M
./bin/eda-design xcheck --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo

# 落图与对账（需要 EasyEDA 开着 + easyeda daemon 就绪）
./bin/eda-design layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --apply --report s3_rc
./bin/eda-design reconcile --plan out/layout/s3_rc/plan.json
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
