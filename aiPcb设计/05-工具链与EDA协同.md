# 05 · 工具链与 EDA 协同

## 1. 角色划分

| 层 | 组件 | 职责 |
|---|---|---|
| 执行 | `easyeda` CLI/daemon | 读写画布、门禁、checkpoint、审计 |
| 通道 | EDA Agent Connector（`.eext`） | EDA 内极薄桥：WS ↔ `eda.*` |
| 计算 | design-service | 求解、仿真、判据 |
| 展示 | iframe 面板（`.eext` 内） | 余量、曲线、候选 |
| 大脑 | AI | 需求、取舍、解释、调工具 |

## 2. easyeda CLI 能力（本项目依赖的部分）

| 命令 | 用途 |
|---|---|
| `easyeda sch read` | 一次拿 components + nets + check（官方制造网表，权威） |
| `easyeda sch netlist --type spice` | 导出 SPICE 网表给外部仿真 |
| `easyeda sch geometry` | 器件/引脚/导线几何 |
| `easyeda sch check` / `bridge-check` / `drc` / `gate` | 四道门禁 |
| `easyeda sch apply <playbook>` | 从数据生成图元（带断言、可回滚） |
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

三条硬规则：

1. **写只有一个入口**（CLI），面板与 AI 只发意图；
2. **写后必须回读**，`ok:true` 不等于落地；
3. **几何/电气门禁不过不改下一步**。

> 阶段 2 的 deck 目前由求解结果本地生成（`netlist.py`），还没用
> `easyeda sch netlist --type spice` 的导出网表。接的时候必须让「仿真的网表」
> 与「要落的网表」是同一份；否则对拍通过也说明不了画布上的电路正确。

## 5. 面板通道

- 面板（iframe）↔ 服务：WebSocket，`127.0.0.1:8765`，`Authorization: Bearer <token>`；
- 不裸开 `0.0.0.0`；token 由 `EDA_DESIGN_TOKEN` 环境变量提供；
- 面板只读 + 发意图（`POST /solve`、`POST /simulate`），不直接调 `eda.*` 写接口。

## 6. 实操坑（来自 easyeda-agent 的现场经验）

| 坑 | 处理 |
|---|---|
| 多窗口同时连接 → 命令歧义 | 关多余窗口；或 `--project`/`--window` 显式指定 |
| 连接器版本落后 → 缺 handler | `daemon health` 看 `connectorVersionOk`；导入 GitHub Release 的 `.eext` |
| 未开「允许外部交互」 | 设置里打开，否则 WS 连不上 |
| 手摆件后想用 `autolayout --apply` | 页面一旦有 wire/flag 就拒绝；改用 `zone-arrange`/`layout-edit` |
| 标签重叠 | `layout-lint` 看不见；要 `clusters --strict` + `destagger` |
| 平台仿真 API 是 @beta | 先走自己的 `sch netlist --type spice` |

## 7. 落图（下一步要做的事）

1. 求解结果 → playbook（器件 + 坐标 + 网络 + 断言）；
2. `easyeda sch apply` 执行；
3. `sch read` 回读，与模型网表比对：器件数、连接关系、位号、值；
4. 差异 → 停止并报告，不自动“修正”成看起来对的样子。

这一步做完，“数学算出来的图”和“画布上的图”才是同一个对象。
