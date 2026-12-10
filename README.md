# AiPCB

给嘉立创 EDA 专业版加一层「**指标 → 数学模型 → 元件值 → 仿真 → 落图 → 对账**」的闭环。
数值全部由求解器产出，语言模型只负责问需求、选拓扑、解释结果、调用工具。

## 目录

| 路径 | 内容 |
|---|---|
| `aiPcb设计/` | 设计文档：总体架构、模型与判据、拓扑库、参数表、工具链、路线图、ADR |
| `trace/` | 可运行实现（产品名 **Trace**）：求解器 + 容差/Monte Carlo + ngspice 对拍 + 落图对账 + 可审计报告 + 本地服务 + `.eext` 面板 |
| `trace/releases/` | 随仓库发布的扩展包 `trace-panel-<版本>.eext` + `SHA256SUMS` |

## 现在做到哪了（v0.13）

- **求解**：RC 低通、电阻分压、Sallen-Key（含 `--q`、四元件/运放真实料绑定），
  E12/E24/E96 取整、无解诊断、含源/负载阻抗的真实 fc/增益
- **数据**：24 条参数表（容差 20/20 有语义；20 条声明分布），11 只电容中 10 只有厂商偏压曲线
- **仿真**：解析 vs ngspice 对拍（AC/OP/瞬态 9 条判据）；16 角包络 + MC（fc/Q 双分布）
- **落图**：设计网表 → playbook → `sch apply` → 回读对账（8 条判据）；
  rc_lpf / divider / sallen_key 均在真实画布跑通
- **面板**：`/panel/` 三栏（输入/曲线/余量榜+候选+溯源），覆盖三个拓扑；
  Sallen-Key 页含运放 GBW/SR/Iout 余量与 fc/Q 双容差带
- **扩展**：最小 `.eext`（面板内嵌同源 + 版本门禁 + 只读白名单 + 确定性 zip），
  发布物进 `releases/`
- **测试**：274 个；`./tools/panel_smoke.js` 做无浏览器渲染回归

v0.13 把产品名从 `eda-design` 改为 **Trace**（`./bin/eda-design` 保留兼容 shim 到 v1.0）。

详见 [设计文档入口](aiPcb设计/README.md) 与 [路线图](aiPcb设计/08-路线图.md)。

## 快速开始

```bash
cd trace
./bin/trace doctor
./bin/trace solve  --topo rc_lpf --fc 1k --rs 100 --rl 1M
./bin/trace xcheck --topo rc_lpf --fc 1k --rs 100 --rl 1M --report phase2_demo

# 偏压工作点（查表乘子，需绑定电容料号；缺曲线直接报错）
./bin/trace simulate --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C19702 --bias-v 5 --mc 300 --report bias_demo

# 偏压曲线（厂商数值 → C/C0）
./bin/trace params bias C19702 --voltage 5

# 从画布 connectivity 生成 deck，并与模型 deck 结构核对
./bin/trace deck --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名>
./bin/trace xcheck --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --from-canvas

# 落图与对账（需要 EasyEDA 开着 + easyeda daemon 就绪）
./bin/trace layout --topo rc_lpf --fc 1.45k --rs 100 --rl 1M \
    --r-part C21190 --c-part C14663 --page <页名> --apply --report s3_rc
./bin/trace layout --topo divider --vin 5 --vout 3.4 --rl 1M \
    --r1-part C23162 --r2-part C25804 --page <页名> --apply --report s3_div
./bin/trace reconcile --plan out/layout/s3_rc/plan.json

# iframe 面板（阶段 4）
./bin/trace panel                     # 面板地址
./bin/trace panel --bench             # 延迟实测（p50/p95）

# 打包 EasyEDA 扩展（导入一次；浮窗 + 版本门禁）
./bin/trace eext

# 起服务（前台阻塞；扩展打开面板时要有它在跑）
./bin/trace panel --serve --port 8765
```

需要 ngspice 时（无需 root）：

```bash
cd trace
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
